# CLI `alm` (alertmanager) — thiết kế + cách CLI thật hoạt động (cập nhật 2026-12-07)

**CLI ĐÃ ĐƯỢC CODE** (`alm/cli.py` đọc/điều khiển, `alm/cli_write.py` lệnh ghi; cả hai chỉ gọi `alm/service.py`). Phần 0 dưới đây là mô tả THỰC TẾ, đã đối chiếu với `build_parser()` và `docs/17-cli-alm.md` (tài liệu người dùng, có đầu ra mẫu thật). Phần từ "Mindset" trở xuống là THIẾT KẾ GỐC 2026-12-05 giữ lại làm tham chiếu ý đồ và đầu ra mẫu; chỗ nào khác phần 0 thì phần 0 đúng (khác biệt chính: tên env là `ALM_*` chứ không phải `TGALERT_*`; `db migrate` đã gỡ; `rule simulate` không có `--series/--labels/--send` công khai; có thêm toàn bộ lệnh GHI).

## 0. Hiện trạng (nguồn: code)

### 0.1 Cách gọi và cờ chung
`alm [-p PROJECT] [-c CONFIG_DIR] [--json] [--no-color] [-v] COMMAND [SUB] [opts]` — chạy bằng `bin/alm` (launcher đặt `ALM_HOME`/`PYTHONPATH`, dùng `venv/bin/python` hoặc `$ALM_PYTHON`) hoặc `python -m alm`.
- Cờ chung đặt TRƯỚC hoặc SAU lệnh được (parser con dùng `argument_default=SUPPRESS`; `alm -p vng status` = `alm status -p vng`).
- `-p/--project NAME` (env `ALM_PROJECT`, còn đọc `TGALERT_PROJECT` cũ; không có thì project `default` của `config/projects.yml`; không có luôn -> `not_found` "no project selected"). **Tên project lạ -> `not_found` (exit 2), CLI KHÔNG tạo file DB cho project không tồn tại.** Không có cờ `--project-dir` trong CLI: chỉ lớp `service.Context(project_dir=...)` (dùng cho test và nhúng) có; khi dùng thư mục project ngoài layout chuẩn thì tên project/DB là `<basename>-<6 hex sha1(realpath)>` trừ khi `db/<basename>.sqlite` đã tồn tại (giữ DB cũ, không bao giờ chuyển sang DB rỗng; chi tiết `alm/paths.py:project_name`, docs/14).
- `-c/--config-dir DIR` (env `ALM_CONFIG`; mặc định `<base>/config`, `<base>` = `$ALM_HOME` hoặc thư mục chứa package `alm`). Supervisor truyền `ALM_CONFIG` cho engine con.
- `--json`: UTF-8, thụt 2 dấu cách, không màu/emoji. Màu chỉ khi stdout là TTY và không `--no-color`/`NO_COLOR`; emoji chỉ khi TTY hoặc `ALM_EMOJI=1`. `-v`: khi lỗi dịch vụ in thêm `  - <chi tiết>`; khi crash in traceback.
- Bí danh: `alm -s` = `status`, `alm -w` = `watch` (chỉ khi đứng trước từ lệnh), `alm ds` = `alm endpoint`, `alm user delete` = `del`.
- Lệnh `version` không tạo Context. Cờ ẩn `--timeout SEC` (watch, logs) và `rule simulate --send` (không công bố) dành cho test.

### 0.2 Exit code (đã đối chiếu `cli.py: EXIT_*` và `main()`)
| Mã | Khi nào |
|---|---|
| 0 | OK |
| 1 | WARN: `health` = HEALTH_WARN; `config check` có WARN (không FAIL); `rule lint` chỉ có cảnh báo; `target coverage` có job chắc chắn không ai giám sát ("unknown" KHÔNG tính) |
| 2 | ERR/CRIT hoặc yêu cầu thất bại: HEALTH_ERR (kể cả engine chết), `config check` có FAIL, `rule lint` có lỗi, không tìm thấy (`not_found`), xung đột (`conflict`: trùng id, group còn rule trỏ tới, rule thay đổi trên đĩa giữa lúc `rule edit`, last endpoint...), `forbidden`/`unavailable`/`internal`, bất kỳ receiver nào gửi lỗi (`notify test`, `rule send-test`), crash không lường (in `alm: unexpected error: <Type>: <msg>`) |
| 3 | usage / dữ liệu không hợp lệ: lỗi argparse (`_Parser.error`), `UsageError`, `ServiceError.code == 'invalid'` (sai giá trị, lint từ chối khi add/import/set, `rule find ""`, thiếu `--values`, `--for/--until` thừa hoặc thiếu, password vi phạm policy, `$EDITOR` không có, file không đọc được) |
| 130 | Ctrl+C (`KeyboardInterrupt`); `BrokenPipeError` -> 0 |
Quy ước: dữ liệu không hợp lệ = 3; xung đột / không áp dụng được = 2. Lỗi dịch vụ in 1 dòng `alm: <message>` ra stderr; với `--json` in `{"error":{"code","message","details"}}` ra stdout.

### 0.3 Cây lệnh thật
```
status|-s [--watch SEC]            health [detail]            watch|-w [--group --rule --kind --severity --loops --tail N]
top [--once] [--interval SEC]      version                    logs [engine|web|supervisor] [-f] [-n N] [--level L] [--grep TEXT]
config   check [--no-network] | show | diff | get [KEY] | set KEY=VALUE... [--str] | unset KEY... | console [--title T --language en|vi --theme auto|light|dark]
rule     list | show ID | find TEXT | lint [FILE] | test ID [--group G --all --limit N] | simulate ID --values "..." [--interval S --hold H]
         add -f FILE|- | edit ID [--force] | set ID KEY=VALUE... [--unset KEY]... [--str] | rm ID [--yes] | enable ID | disable ID
         copy ID NEW_ID [--enable] | import FILE|- [--overwrite] | export [ID...] [-o FILE] [--force]
         send-test ID [--to NAME] [--band KEY] [--kind alert|resolved] [--preview]
sim FILE                           (kịch bản nhiều rule/series, vd depends_on)
alert    list [--firing --pending --nodata --silenced --inhibited --closed --group --rule --severity --limit N(500)] | show ID   (ID = rule~skey~group)
endpoint|ds  list | show GROUP | check [GROUP] | history [--since 7d --group G --limit N] | stats [--since 30d]
             maintenance GROUP EP --until WHEN | clear GROUP EP | add GROUP HOST:PORT [--priority N --note T] | set GROUP HOST:PORT [--priority --note --rename NEW] | rm GROUP HOST:PORT [--yes]
             group add NAME HOST:PORT... [--canary Q]... | group set NAME [--rename NEW --canary Q... --no-canary --force] | group rm NAME [--yes --force]
target   summary|list|coverage [--group G --cached] (list thêm --job J --down --host H) | show HOST [--group --cached]
notify   list | show NAME | test NAME [--message T] | add KIND NAME [--token-stdin --proxy P --bot B --chat-id ID --topic-id N --members N... --value @h]
         set KIND NAME [cùng opts, --rename NEW] | rm KIND NAME [--yes] | check BOT        (KIND = bot|receiver|group|contact)
silence  list [--all] | add [--rule R --match L=RE... (--for DUR | --until WHEN) --reason T --by W] | set ID [...] | rm ID | expire ID | preview [--rule R --match L=RE...]
state    orphans [--older D] | prune [--older 24h --yes --wait] | reset [--rule ID --yes --wait]
engine   run | reload | pause | resume [--wait]        supervisor        web [--host 127.0.0.1] [--port 8080]
project  list | enable N | disable N | default N | create N [--copy-from S] | delete N [--yes]
user     list | add N [--role admin|viewer --password-stdin --must-change] | passwd N [--password-stdin --must-change] | del N [--yes] | lock N | unlock N
db       backup [--dest F] | info | vacuum [--yes] | prune-history (--older AGE | --before DATE) [--yes]
```
Cố ý KHÔNG có: `user add --password` (mật khẩu chỉ qua prompt 2 lần hoặc `--password-stdin`), `db migrate`/`config migrate` (đã gỡ 2026-12-05), `rule simulate --series/--labels` công khai.

### 0.4 Quy ước ghi và an toàn
- Lệnh ĐỌC mở SQLite chỉ-đọc. Lệnh GHI chỉ đụng `control`, `silences`, `users` hoặc file YAML qua `alm.config` (có `.backup/` theo hash đường dẫn, lock, hot reload). State alert/events chỉ engine ghi.
- Phá huỷ = **dry-run mặc định**, cần `--yes`: `state prune|reset`, `user del`, `db vacuum`, `db prune-history`, `rule rm`, `notify rm`, `endpoint rm`, `endpoint group rm`, `project delete` (chuyển vào `config/.trash`). Dry-run in `DRY RUN - ... Re-run with --yes.` và vẫn kiểm tra y như chạy thật (vd `notify rm` báo "will be refused" nếu đang được dùng).
- Lệnh điều khiển engine (`engine reload|pause|resume`, `state prune|reset --yes`) ghi một dòng vào bảng `control`; engine xử lý ở tick kế; không có engine thì yêu cầu chờ; `--wait` chờ xác nhận tới `control_timeout` (30 s).
- Lệnh sửa config chạy đúng hàm `service.*` mà web dùng: lint trước khi ghi; lỗi lint = KHÔNG ghi gì (thêm `-v` xem từng lỗi); sau khi ghi báo engine nạp lại. Project không load được thì `config set/unset`, `rule enable/disable/set`, `notify set` vẫn chạy để sửa lỗi (chỉ từ chối thay đổi làm xấu thêm).
- Bí mật: bot token chỉ nhập qua stdin (`notify add bot ... --token-stdin`; không có thì hỏi trên TTY; `set bot` không có `--token-stdin` giữ token cũ); hiển thị luôn che `123456...UVWX`; `config diff` che mọi giá trị giống bí mật (`*token*`, `*password*`, `*secret*`, `*key*`, `user:pass@` trong URL, kể cả block scalar và `key=value`); bí mật đổi giá trị hiện `<hidden (changed)>`; `config diff` so với backup gần nhất CỦA ĐÚNG FILE đó và với config engine đang chạy.

### 0.5 Quy tắc parse giá trị: `KEY=VALUE`, `--str`, `KEY:=RAW` (`cli_write._parse_pairs`)
- `rule set`, `config set`: mỗi đối số `KEY=VALUE`. VALUE được `yaml.safe_load` (YAML **1.1**: `yes/no/on/off` -> bool, `10:30` -> 630, `0123` -> 83) nên số, list, map đều dùng được: `for=5m`, `groups='CEPH.*'`, `notify.default=escalate`, `'levels={75: warning, 95: critical}'`, `depends_on='[]'`, `msg.send_msg=true`.
- `KEY:=RAW` (dấu `:` ngay trước `=`) và cờ `--str` (mọi VALUE là chuỗi) = KHÔNG parse, giữ chuỗi.
- VALUE không phải YAML hợp lệ (`unit=%`, `message={{ rule }}`, `contacts=@alice`) được giữ nguyên là chuỗi kèm dòng `note:` (không báo lỗi).
- **Chuỗi trông như số** (`10:30` sexagesimal, số có số 0 đứng đầu, `0x1f`, `1_000`, `2026-12-07`, `+84901`, `1.10`) cũng được giữ là CHUỖI kèm `note:` ("kept as a string (YAML would read it as ...)"); muốn ép chuỗi cho chắc thì dùng `KEY:=RAW` hoặc `--str`. Số thường (`5`, `0.5`) vẫn là số. File rule/notify đọc lại theo YAML **1.2** (`on`, `no`, `NO` là chuỗi) nên `rule set/edit/copy/import` không làm hỏng khoá `on:`/`no:` không liên quan.
- Sau khi ghi, lệnh in lại kết quả parse: `for=3m (str)`, `flapping.max_reopens=5 (int)`.
- Khoá lồng dùng dấu chấm; ngưỡng thập phân: `levels.95.5=warning` hoặc `'levels."95.5"=warning'`, `\.` giữ dấu chấm; `--unset levels.70`; ghi `a.b=...` khi `a` là giá trị đơn -> exit 3. `config unset` khoá không tồn tại -> exit 2 và không ghi file.
- `set/edit/copy` làm việc trên đúng các khoá đang có trong YAML của rule (không ghim default như `when`, `hysteresis`, `groups` vào file) nên diff chỉ có chỗ bạn đổi. Đổi `id` bằng `rule set ID id=NEW`; rule đang được rule khác `depends_on` thì không đổi tên/xoá được.

### 0.6 Các lệnh đáng chú ý
- **`rule send-test ID [--to NAME] [--band KEY] [--kind alert|resolved] [--preview]`**: render alert mẫu thật của rule (host mẫu `test-host-01`, giá trị nằm trong band; toán tử `>`/`<` dùng giá trị vượt ngưỡng một chút) qua `Notifier.render` rồi gửi THẬT bằng `send_test` (tiền tố `[TEST]`), **bỏ qua `msg.send_msg: false`**. Mặc định band nặng nhất; `--to` mặc định là route của rule; `--kind resolved` gắn Duration mẫu 3h25m (rule `states` chỉ có state xấu dùng giá trị nằm ngoài mọi khoảng); `--preview` chỉ in tin. Exit 2 nếu BẤT KỲ receiver gửi lỗi hoặc `--to` không tồn tại; exit 3 nếu band/kind sai. Tương đương web `POST /api/rules/<id>/send-test`. Chưa có Reminder/No-data (backlog).
- **`rule edit ID`**: mở `$EDITOR`/`$VISUAL` (không có -> exit 3) với YAML ĐÚNG như trong file (không điền default); sau khi lưu: lint -> ghi. Kiểm xung đột: nếu rule đổi trên đĩa trong lúc đang sửa thì exit 2 và không ghi, trừ khi `--force`.
- **`rule add -f FILE|-`**: một rule, một list hoặc khoá `rules:`; exit 3 nếu mọi rule bị lint từ chối, exit 2 nếu có id trùng. **`rule import`**: id đã có bị bỏ qua trừ `--overwrite`; mỗi mục `errors` có `code` `invalid|conflict`; có lỗi lint -> exit 3; chỉ xung đột -> exit 2. `rule export` ra `rules:` mà import đọc lại được; file đích đã có cần `--force`.
- **`rule copy`** tạo bản sao TẮT (trừ `--enable`) để không báo trùng.
- **`rule simulate`**: `--values` = số cách nhau dấu phẩy/khoảng trắng, `NxK` lặp K lần, `-` series vắng, `DOWN` datasource down; `--hold inhibited|parent_pending|3-5:parent_pending`; chạy `statemachine.step()` thật, không cần Prometheus, không gửi.
- **`rule test`**: query LIVE một lần trên leader, không đổi state, không gửi; mặc định chỉ liệt kê series không OK (`--limit` 30), `--all` thêm OK; exit 2 nếu group không truy cập được.
- **`endpoint group rm NAME`** (và `group set --rename`): nếu còn rule trỏ tới group qua `groups:` (regex hẹp hơn catch-all `.*`/`.+`; rule vẫn khớp group khác hoặc khớp tên mới thì không tính) thì dry-run liệt kê rule, lệnh thật bị từ chối (exit 2, kèm danh sách) trừ khi `--force`. Xoá group đóng alert của nó IM LẶNG. `endpoint rm` không xoá được endpoint cuối của group.
- **`endpoint maintenance GROUP EP --until WHEN`**: `WHEN` = `2h` | ISO | epoch | `forever` (ghi `maintenance_until` vào main.yml, tối đa 2099-12-31); `clear` kết thúc. Sai tên -> exit 2; `--until` sai -> exit 3.
- **`silence add`**: đúng một trong `--for DUR` / `--until WHEN`; thiếu/thừa, `--match` sai dạng, regex hỏng -> exit 3; `rm`/`expire` id lạ -> exit 2; in số series đang khớp (preview).
- **`state reset`** quên cả baseline (lần sau là "lần đầu": series đang xấu được ghi im lặng nếu `silence_existing`); **`state prune`** chỉ đóng entry `nodata` cũ hơn `--older`, im lặng.
- **`user`**: password policy giống web (12+, hoa/thường/số, không phải `admin`/tên); `unlock` chỉ xoá bộ đếm trong tiến trình CLI (web giữ bộ đếm riêng trong RAM, tự hết ≤60 s hoặc restart web); không xoá/khoá được admin cuối.
- **`alert show ID`**: ID sai định dạng -> exit 3, không tồn tại -> exit 2. **`target show HOST`**: không có -> exit 2.
- **`config check`**: kiểm projects.yml, main.yml, rule (lint), notify (mọi `notify` của rule phân giải được), DB, đĩa; không `--no-network` thì thêm getMe từng bot và từng endpoint Prometheus. Exit 0/1/2 theo FAIL/WARN. Không gửi tin.
- **`engine run`** chạy foreground (SIGTERM/SIGINT dừng êm; `engine.lock` -> exit 75 nếu đã có engine cùng project); **không chạy song song với supervisor cùng project**. `supervisor`: 1 engine con/ project enabled, hot reload projects.yml, restart backoff 5->60 s (reset sau 120 s ổn định), kill khi heartbeat DB quá cũ (> max(120 s, 5×interval) sau ân hạn 90 s), SIGTERM->SIGKILL sau 15 s; log `supervisor.log`, heartbeat `db/supervisor.json`.

### 0.7 Khác biệt thiết kế gốc <-> code (đã kiểm)
`db migrate --from json|mongo` không tồn tại (SQLite-only từ đầu); env là `ALM_PROJECT`/`ALM_CONFIG` (còn đọc `TGALERT_PROJECT`); `rule simulate --series/--labels/--send` công bố trong thiết kế nhưng `--send` ẩn và chưa có `--series/--labels`; `alm user add` không có `--password`; có thêm `sim`, `top`, `rule add|edit|set|rm|enable|disable|copy|import|export|send-test`, `notify add|set|rm|check`, `endpoint add|set|rm|group ...|history|stats`, `config get|set|unset|console`, `silence set|expire|preview`, `project delete`, `db prune-history`, `engine run`, `supervisor`, `web`.

---
# Thiết kế gốc (2026-12-05) — giữ làm tham chiếu ý đồ và đầu ra mẫu

Mindset lấy từ dailybackup (`new/dailybackup_ver1/cli.py` + `tool.py`):
- Một lệnh, nhiều lệnh con (argparse). `-c` config, `-p` project (env `TGALERT_CONFIG`, `TGALERT_PROJECT` trong thiết kế gốc; code dùng `ALM_CONFIG`, `ALM_PROJECT`).
- **Lệnh đọc** mở SQLite `mode=ro`, không bao giờ ghi, chạy được khi engine đang chạy.
- **Lệnh thay đổi** không đụng trực tiếp state: ghi một yêu cầu vào bảng `control`, engine áp dụng ở loop kế tiếp (≤ interval). `--wait` chờ engine xác nhận.
- Thao tác nguy hiểm mặc định **dry-run**, cần `--yes` mới làm (như `dbk snaps cleanup --yes`).
- Mọi lệnh đọc có `--json` (cho script, Zabbix…). Màu chỉ khi TTY; `--no-color`.
- Exit code: 0 OK · 1 WARN · 2 ERR/CRIT · 3 lỗi dùng lệnh (để cron/Nagios dùng được).
- Bí mật (bot token, password) luôn che `123456:AAH…kE8`.
- Alias kiểu ceph: `alm -s` = `status`, `alm -w` = `watch`.

## Cây lệnh

```
alm
├─ status | -s                    tổng quan kiểu `ceph -s`         [--watch N]
├─ health [detail]                danh sách vấn đề có mã kiểu `ceph health detail`
├─ watch  | -w                    luồng sự kiện live kiểu `ceph -w` [--rule --group --kind --severity --loops]
├─ top                            bảng live: loop time, queue, top rule tốn thời gian
├─ config  check | show | diff    kiểm tra / xem (che secret) / so file vs đang chạy
├─ rule    list | show ID | find TEXT | lint [FILE]
│          test ID                chạy query thật 1 lần, in phân loại + "sẽ làm gì" (không đổi state, không gửi)
│          simulate ID            metric GIẢ, không cần Prometheus; in timeline quyết định [--values --series --send]
├─ sim     FILE.yml               kịch bản nhiều rule/series (vd node-down + depends_on), không cần Prometheus
├─ alert   list | show ID         [--firing --pending --nodata --silenced --inhibited --group]
├─ endpoint (alias ds)  list | show GROUP | check [GROUP] | maintenance GROUP EP --until | clear GROUP EP
│                       = các Prometheus mà engine hỏi (active/standby/cooldown/maint, latency, version, lý do chọn)
├─ target  summary | list [--group --job --down --host] | show HOST | coverage
│                       = scrape target của Prometheus (/api/v1/targets): node_exporter, ceph exporter… up/down,
│                         lỗi scrape, rule cha nào đang canh host đó; coverage = job không có rule cha
├─ notify  list | show NAME | test NAME [--message]
├─ silence list | add | rm ID
├─ state   orphans | prune --older 24h | reset [--rule ID]          (dry-run, --yes)
├─ engine  reload | pause | resume                                     (pause = không gửi tin, vẫn đánh giá)
├─ project list | enable | disable | default | create
├─ user    list | add | passwd | del | lock | unlock
├─ db      backup | migrate --from json|mongo | vacuum | info
├─ logs    [engine|web|supervisor] [-f]
└─ version
```

## Mã health (dùng cho `status`, `health detail`, web, `/metrics`)
| Mã | Mức | Khi nào |
|---|---|---|
| ENGINE_DOWN / ENGINE_STALLED | ERR | process không chạy / loop cuối quá 3×interval |
| LOOP_OVERRUN | WRN | loop chạy lâu hơn interval |
| STATE_DB_ERROR | ERR | không đọc/ghi được SQLite |
| DS_GROUP_DOWN | ERR | group không còn endpoint nào trả lời |
| DS_GROUP_DEGRADED | WRN | group có endpoint cooldown |
| DS_MAINTENANCE | INF | endpoint đang bảo trì |
| RULE_QUERY_FAILING | WRN | query bị từ chối ≥ N loop |
| RULE_SERIES_CAPPED | WRN | query vượt `max_series` |
| TG_QUEUE_BACKLOG | WRN | queue > 50% |
| TG_SEND_FAILING | ERR | gửi lỗi liên tục / bị 429 |
| CONFIG_RELOAD_FAILED | WRN | file trên đĩa lỗi, engine đang chạy config cũ |
| ALERTS_NODATA | INF | có alert ở trạng thái No data |
| ENGINE_PAUSED | WRN | đang pause gửi tin |

## Output mẫu

### `alm -s`
```
$ alm -s
  project : vng   engine pid 21877, up 3d 4h 12m   v1.1.0
  health  : HEALTH_WARN
            CEPH-HCM03: 1/3 endpoints down (cooldown)
            rule osd-latency: query rejected for 12 loops

  engine  : loop 30s · last 4s ago · took 1.87s (p95 2.31s, max 3.02s)
  sender  : telegram 8 workers · queue 0/1000 · sent 1h 37 · failed 1h 0 · 429 1h 0
  data    : 10 groups · 30 endpoints (10 active, 19 standby, 1 cooldown, 0 maint)
  targets : 812/820 up · 8 down (6 node, 1 blackbox, 1 ceph) · 1 job unwatched
  rules   : 64 enabled, 2 disabled · 412 queries/loop · 86,410 series
  alerts  : 7 firing (2 crit, 5 warn) · 2 pending · 1 nodata · 3 inhibited · 3 silenced
```

### `alm health detail`
```
HEALTH_WARN 2 problems
[WRN] DS_GROUP_DEGRADED: CEPH-HCM03 has 1/3 endpoints down
      10.166.30.13:9095  cooldown until 14:32:10  (3 fails, last: connect timeout 5s)
      active: 10.166.30.11:9095 (priority 10)
[WRN] RULE_QUERY_FAILING: osd-latency rejected by 10/10 groups for 12 loops (6m)
      HTTP 400: parse error at char 41: unexpected ")"
      file: config/vng/ceph.yml:88   fix then: alm rule lint config/vng/ceph.yml
```

### `alm -w`
```
$ alm -w --group CEPH-HCM01
-- watching vng (Ctrl+C to stop) --
14:20:31 CEPH-HCM01 🔥 ALERT     disk-used    ceph-hcm01-12 /var/lib/ceph   Disk used 91% (crit, band 90)   → ceph-team
14:21:01 CEPH-HCM01 ⚠️ PENDING   disk-used    ceph-hcm01-07 /               82% band 80 (1/4)
14:22:31 CEPH-HCM01 ⚠️ ALERT     disk-used    ceph-hcm01-07 /               Disk used 82% (warn, band 80)   → ceph-team
14:25:00 CEPH-HCM01 🔴 ALERT     node-down    ceph-hcm01-20                 Node is down (crit)             → ceph-team
14:25:00 CEPH-HCM01 ⛔ INHIBITED disk-used    ceph-hcm01-20 /               by node-down (no message)
14:25:00 CEPH-HCM01 ⛔ INHIBITED osd-up       ceph-hcm01-20 osd.161         by node-down (no message)
14:31:30 CEPH-HCM01 ✅ RESOLVED  node-down    ceph-hcm01-20                 Node is up · duration 6m 30s    → ceph-team
14:40:02 CEPH-HCM01 ❔ NODATA    osd-up       ceph-hcm01-05 osd.42          metric stopped, last value 0     → ceph-team
```
`--loops` thêm 1 dòng tóm tắt mỗi loop: `14:20:30 loop 8812 1.84s · 412q · 86,410 series · 1 sent`.

### `alm rule list`
```
ID              TITLE                     TYPE    GROUPS     EVERY  FIRING PEND NODATA  FILE
node-down       Node down                 state   .*         30s    0      0    0       common.yml:3
disk-used       Disk used                 levels  .*         30s    2      1    0       common.yml:21
ceph-health     Ceph health status        state   CEPH-.*    30s    1      0    0       ceph.yml:5
osd-up          Ceph OSD up               state   CEPH-.*    30s    0      0    1       ceph.yml:30
osd-latency     Ceph OSD write latency    levels  CEPH-.*    1m     -      -    -       ceph.yml:88  ⚠ query failing
pool-used       Ceph pool used            levels  CEPH-.*    5m     0      0    0       ceph.yml:120
...
64 rules (62 enabled) · 3 firing · 1 pending · 1 nodata
```

### `alm rule show disk-used`
```
rule disk-used  (config/vng/common.yml:21)
  title      : Disk used
  query      : 100 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"} * 100 / node_filesystem_size_bytes
  levels     : ≥70 warning · ≥80 warning · ≥85 warning · ≥90 critical   unit %
  hysteresis : 3   (leave band X below X-3, resolve below 67)
  for        : 2m  (= verify 4 at interval 30s)
  repeat     : 6h        band change: up_only     on_absent: nodata (expire 24h, silent)
  depends_on : node-down  match_on: [hostname]
  notify     : warning → ceph-team · critical → escalate (ops-ceph, boss)
  groups     : .*  (10 groups)        labels dropped: job, instance
  effective defaults from main.yml: contacts=[hoanghd3]

  state now  : 3,920 series · 2 firing · 1 pending · 0 nodata · 1 inhibited
    🔥 CEPH-HCM01 ceph-hcm01-12 /var/lib/ceph  91%  band 90  since 13:02 (1h 18m)  notified 13:04
    ⚠️ CEPH-HCM01 ceph-hcm01-07 /              82%  band 80  since 14:21
    …  CEPH-HCM05 ceph-hcm05-33 /              80%  pending 2/4
    ⛔ CEPH-HCM01 ceph-hcm01-20 /              -    inhibited by node-down
  last events: 14:22:31 ALERT ceph-hcm01-07 · 13:04:01 ALERT ceph-hcm01-12 · 09:10 RESOLVED ceph-hcm02-01
```

### `alm rule find osd`
```
ID            MATCHED IN                    TEXT
osd-up        id, title, query              ceph_osd_up
osd-latency   id, title                     Ceph OSD write latency
pool-used     -                             (no match)
disk-used     label value (firing series)   mountpoint=/var/lib/ceph/osd/ceph-161
3 rules match "osd" (search: id, title, query, file, labels of current series)
```

### `alm rule test disk-used --group CEPH-HCM01`  (Prometheus thật, không đổi state, không gửi)
```
rule   : disk-used
group  : CEPH-HCM01 via 10.166.10.11:9095 (active, priority 10)
query  : took 84 ms · 412 series · 3 labels dropped
result : 409 ok · 2 warning · 1 critical

  SERIES                                         VALUE  BAND  NOW (state)                 WOULD DO
  hostname=ceph-hcm01-12 mountpoint=/var/lib/ceph 91.4   90   firing since 13:02          nothing (already notified)
  hostname=ceph-hcm01-07 mountpoint=/             82.0   80   firing since 14:21          nothing
  hostname=ceph-hcm01-33 mountpoint=/             80.3   80   new                         alert after 4 loops (2m)
  … 409 ok series hidden (--all to show)
no state changed, nothing sent
```

### `alm rule simulate disk-used --values "60, 76x4, 74, 91x4, -x4, 60x4"`  (metric giả)
```
rule   : disk-used  levels 70/80/85/90  hysteresis 3  for 2m (verify 4 @30s)  on_absent nodata
series : hostname=sim-node mountpoint=/   (fake, no Prometheus, nothing sent; --send to deliver as [TEST])

LOOP  T+     VALUE  BAND  STATE          MESSAGE
  1   0:00     60    -    ok             -
  2   0:30     76   70    pending 1/4    -
  3   1:00     76   70    pending 2/4    -
  4   1:30     76   70    pending 3/4    -
  5   2:00     76   70    firing         ⚠️ Warning: Disk used 76%            → ceph-team
  6   2:30     74   70    firing         - (still band 70)
  7   3:00     91   90    band 90 1/4    -
  8   3:30     91   90    band 90 2/4    -
  9   4:00     91   90    band 90 3/4    -
 10   4:30     91   90    firing         🔥 Critical: Disk used 91%           → escalate (ops-ceph, boss)
 11   5:00      -    -    absent 1/4     -
 12   5:30      -    -    absent 2/4     -
 13   6:00      -    -    absent 3/4     -
 14   6:30      -    -    nodata         ❔ No data: metric stopped, last 91% → ceph-team, ops-ceph, boss
 15   7:00     60    -    recover 1/4    -
 16   7:30     60    -    recover 2/4    -
 17   8:00     60    -    recover 3/4    -
 18   8:30     60    -    resolved       ✅ Resolved: Disk used 60% · 8m 0s → ceph-team, ops-ceph, boss
summary: 4 messages (Warning, Critical, No data, Resolved), 0 suppressed
```
Cú pháp `--values`: số · `NxK` lặp K lần · `-` series vắng · `DOWN` datasource chết. `--series 3` sinh 3 series; `--labels hostname=a`; `--interval 30`; `--send` gửi thật (gắn `[TEST]`, receiver lấy theo rule hoặc `--receiver`).

### `alm sim scenarios/node-down.yml`  (nhiều rule, kiểm `depends_on`)
```yaml
# scenarios/node-down.yml
interval: 30
override: {node-down: {for: 1m}, disk-used: {for: 1m}}     # verify 2 for a short demo
series:
  - {rule: node-down, labels: {hostname: n1}, values: "1x2, 0x6, 1x4"}
  - {rule: disk-used, labels: {hostname: n1, mountpoint: /}, values: "92x2, -x6, 92x4"}
```
```
LOOP  T+    node-down n1        disk-used n1 /                    MESSAGES
  1   0:00  ok                  pending 1/2                       -
  2   0:30  ok                  🔥 firing                          ⚠️ Disk used 92% n1 → ceph-team
  3   1:00  pending 1/2         absent, held (parent pending)      -
  4   1:30  🔴 firing           inhibited by node-down             🔴 Node down n1 → ceph-team
  5-8       firing              inhibited                          -
  9   4:00  recover 1/2         92% back, same episode             -
 10   4:30  ✅ resolved          firing (already notified)          ✅ Node up n1 · 3m 0s → ceph-team
 11-12      ok                  firing                             -
summary: 3 messages · suppressed by depends_on: 1 (No data for disk-used n1)
```
Rule con vắng data trong lúc rule cha đang **pending** thì bị "giữ" (không đếm No data) để tránh tranh nhau khi cả hai cùng `for`.

### `alm alert list --firing`
```
SEV   RULE         GROUP       SERIES                              VALUE  SINCE     NOTIFIED  RECEIVERS
🔥    disk-used    CEPH-HCM01  ceph-hcm01-12 /var/lib/ceph          91%   13:02     13:04     escalate
🔥    ceph-health  CEPH-HCM04  -                                    ERR   12:40     12:41     ceph-team
⚠️    disk-used    CEPH-HCM01  ceph-hcm01-07 /                      82%   14:21     14:22     ceph-team
...
7 firing
```

### `alm ds list`
```
GROUP       ENDPOINT             ROLE      PRIO  LAST OK   LATENCY  FAILS  NOTE
CEPH-HCM01  10.166.10.11:9095    active     10   2s ago     84 ms   0      primary
CEPH-HCM01  10.166.10.12:9095    standby     0   5m ago      -      0
CEPH-HCM01  10.166.10.13:9095    standby     0   5m ago      -      0
CEPH-HCM03  10.166.30.11:9095    active     10   2s ago    120 ms   0
CEPH-HCM03  10.166.30.13:9095    cooldown    0   16m ago     -      3      until 14:32:10 (connect timeout)
CEPH-HCM07  10.166.70.12:9095    maint       0   -           -      -      until 2026-12-06 06:00 "upgrade"
...
10 groups · 30 endpoints · 10 active · 1 cooldown · 1 maintenance
```

### `alm endpoint show CEPH-HCM03`
```
group CEPH-HCM03  (3 endpoints, active_per_group 1)
  ENDPOINT            ROLE      PRIO  READY  VERSION  HEAD SERIES  LATENCY p50/p95  FAILS 24h  LAST ERROR
  10.166.30.11:9095   active     10   yes    2.53.1   1.92M        88 / 140 ms      0          -
  10.166.30.12:9095   standby     0   yes    2.53.1   1.92M        - (not queried)  1          13:02 timeout 5s
  10.166.30.13:9095   cooldown    0   no     -        -            -                14         14:27 connect timeout 5s
  why active: highest priority, not in cooldown
  failovers 24h: 2  (13:02 .11→.12 for 1 loop, 14:27 .13 cooldown)
  next retry of .13: 14:32:10 (cooldown 300s)
```
`alm endpoint check` = probe ngay mọi endpoint (`/-/ready`, `/api/v1/status/buildinfo`, query `1`), không đổi health.

### `alm target summary`
```
GROUP        JOB            UP / TOTAL   DOWN  WATCHED BY (parent rule)
CEPH-HCM01   node           40 / 40       0    node-down
CEPH-HCM01   ceph           3 / 3         0    ceph-mgr-down
CEPH-HCM03   node           38 / 40       2    node-down  (2 firing)
CEPH-HCM03   ceph           3 / 3         0    ceph-mgr-down
CEPH-HCM05   node           40 / 40       0    node-down
CEPH-HCM05   blackbox       11 / 12       1    -  ⚠ no parent rule
...
total 812 / 820 up · 8 down (6 node, 1 blackbox, 1 ceph) · source: active endpoint of each group, 14:30:02
```

### `alm target list --down`
```
GROUP        JOB       INSTANCE              HOSTNAME        DOWN SINCE   LAST ERROR
CEPH-HCM03   node      10.166.31.20:9100     ceph-hcm03-20   14:25:00     context deadline exceeded
CEPH-HCM03   node      10.166.31.21:9100     ceph-hcm03-21   14:25:30     connection refused
CEPH-HCM05   blackbox  https://s3.hcm05/     -               2026-12-04   server returned HTTP 503
8 targets down
```

### `alm target show ceph-hcm03-20`
```
host ceph-hcm03-20  (group CEPH-HCM03, matched by label hostname)
  targets:
    node   10.166.31.20:9100   DOWN since 14:25:00 (5m 2s)   context deadline exceeded   scrape 15s
    ceph   via mgr             n/a (cluster-level exporter)
  parent rules: node-down 🔴 firing since 14:26:00 (notified)
  child alerts held/inhibited: disk-used (/), osd-up (osd.160, osd.161, osd.162)  → no message while node-down is open
```

### `alm target coverage`
```
JOB         GROUPS  TARGETS  PARENT RULE    NOTE
node        10      400      node-down      ok
ceph        10      30       ceph-mgr-down  ok
blackbox    3       36       -              ⚠ targets can die silently: add a rule on probe_success / up{job="blackbox"}
```
Nguồn: `/api/v1/targets` của endpoint active mỗi group. CLI gọi live; `status`/web dùng bản cache engine lấy mỗi `targets_refresh` (mặc định 5m, tắt được) — không gọi mỗi loop vì nặng.
Thêm vào `status`: dòng `targets : 812/820 up · 8 down (6 node, 1 blackbox, 1 ceph)`; mã health `TARGETS_DOWN` (INF), `TARGET_JOB_UNWATCHED` (WRN, từ coverage).

### `alm config check`
```
[PASS] config/projects.yml           3 projects, 1 enabled (vng)
[PASS] config/vng/main.yml           loaded, interval 30s
[PASS] rules                          64 rules, 0 errors
[WARN] rules                          ceph-health ('!='): values outside threshold_warn/info are treated as OK ("Null")
[PASS] notify                         2 channels, 5 receivers, 3 groups; every rule's notify resolves
[PASS] bot tg-main                    getMe OK (@vng_alert_bot) via proxy 10.10.16.199:3128
[PASS] datasources                    29/30 endpoints answer /-/ready (avg 72 ms)
[FAIL] datasource CEPH-HCM03          10.166.30.13:9095 connect timeout 5s
[PASS] state db                       db/vng.sqlite  WAL  18.2 MB  integrity ok
[PASS] disk                           log/ 41 MB, db/ 18 MB, free 62 GB
result: 1 FAIL, 1 WARN  (exit 2)
```
`config check` không gửi tin nào (bot chỉ gọi `getMe`). `notify test` mới gửi.

### `alm notify test ops-ceph`
```
sending test message to ops-ceph (tg-main → chat -1001234…, topic 12)
  ✔ delivered in 412 ms (message_id 88213)
```

### Lệnh thay đổi: `alm state prune --older 24h`
```
DRY RUN — nothing changed. 3 nodata entries older than 24h:
  osd-up     CEPH-HCM02 ceph-hcm02-14 osd.88   nodata since 2026-12-03 10:12 (2d 4h)
  osd-up     CEPH-HCM02 ceph-hcm02-14 osd.89   nodata since 2026-12-03 10:12 (2d 4h)
  disk-used  CEPH-HCM09 ceph-hcm09-02 /data    nodata since 2026-12-04 08:00 (1d 6h)
closing is silent (on_absent.expire silent). Re-run with --yes to apply.

$ alm state prune --older 24h --yes --wait
request #57 queued · applied by engine at 14:45:30 (loop 8862): 3 entries closed silently
```

### `alm user add`
```
$ alm user add linhnt --role viewer
password for linhnt: ********   (again): ********
user linhnt created (viewer). Must change password at first login: no
```

## Bổ sung 2026-12-05 (lượt 6): chọn endpoint theo sức khoẻ + latency, lịch sử đổi endpoint

### `alm endpoint show CEPH-HCM03` (bản mới)
```
group CEPH-HCM03  mode: health+latency   leader: 10.166.30.11:9095 (since 2026-12-01 08:12, 4d 6h)
  ENDPOINT            STATE      READY  CANARY      LATENCY ewma/p95  OK STREAK  ERR 1h  SCORE
  10.166.30.11:9095   leader     yes    3/3 ✔       82 / 130 ms       2,104      0%      leader (sticky)
  10.166.30.12:9095   eligible   yes    3/3 ✔       95 / 160 ms       2,098      0%      next
  10.166.30.13:9095   no-data    yes    0/3 ✘       40 / 60 ms        0          0%      up but no ceph metrics
  canaries: count(up{job="node"}) · count(ceph_health_status) · count(ceph_osd_up)
  switch rules: unhealthy 2 probes · no-data 2 probes · latency ×2 and +200ms for 5m · hold 10m · failback after 3 OK / 2m
```

### `alm endpoint history --since 7d`
```
TIME              GROUP       FROM               TO                 REASON                         DOWNTIME  ALERTED
2026-12-05 14:27  CEPH-HCM03  10.166.30.13:9095  -                  marked down (connect timeout)  -         yes
2026-12-04 03:10  CEPH-HCM07  10.166.70.11:9095  10.166.70.12:9095  no data (canary 0/3: ceph mgr failover)  0 loops  yes
2026-12-02 22:41  CEPH-HCM01  10.166.10.12:9095  10.166.10.11:9095  failback (.11 ok 3/3 for 2m)  -         yes
2026-12-02 22:30  CEPH-HCM01  10.166.10.11:9095  10.166.10.12:9095  latency 610ms vs 90ms for 5m   -         yes
4 events · stored in db, never pruned automatically (alm db prune-history --before DATE --yes)
```

### `alm endpoint stats --since 30d`
```
GROUP       ENDPOINT           LEADER %  AVAIL %  SWITCHES  NO-DATA  LAT p50/p95   VERDICT
CEPH-HCM01  10.166.10.11:9095   97.9      99.98    2         0        80/130 ms     stable
CEPH-HCM01  10.166.10.12:9095    2.1      99.95    -         0        92/150 ms     stable
CEPH-HCM07  10.166.70.11:9095   61.0      99.90    9         7        85/140 ms     ⚠ data moves (ceph mgr failover)
CEPH-HCM03  10.166.30.13:9095    0.0      93.10    -         -        -             ✘ flapping (41 down events)
```

### Tin Telegram khi đổi endpoint (gửi NGAY, không chờ verify)
```
---- Datasource switched ----
Group: CEPH-HCM07
From: 10.166.70.11:9095
To: 10.166.70.12:9095
Reason: no data (canary 0/3: count(ceph_health_status)=0)
Severity: Warning ⚠️
```
Cả group không còn endpoint dùng được → `Datasource group down 🔥` ngay lập tức. Nhiều group đổi cùng 1 loop → digest 1 tin.
