# 17 · CLI `alm`

`alm` là một lớp trình bày mỏng trên `alm/service.py` (cùng lớp mà web console dùng). Nguồn: `alm/cli.py`.
Cờ và exit code dưới đây lấy từ `alm --help`, `alm <lệnh> --help` và từ code; **đầu ra mẫu là đầu ra thật** của
CLI chạy trên một project tạm dựng như `tests/helpers.py` (engine thật + SQLite thật + datasource giả + đồng hồ giả).

> **Đọc đầu ra mẫu thế nào.** Project mẫu có 3 rule (`disk` levels 70/90, `node-down` states, `child` phụ thuộc `node-down`),
> 2 group, đồng hồ giả đặt ở năm 2027 nên mọi mốc thời gian là `2027-01-15 ...`; pid và đường dẫn (`/srv/alm-demo`) là
> của môi trường thử, không phải của máy bạn. Hai cột `LAST OK` / `since 1970-...` của `alm endpoint list|show` có giá trị
> vô nghĩa (`20792d ago`) vì datasource giả trả mốc thời gian cố định; trên hệ thống thật các cột này là thời gian thật.

## 1. Cách gọi

```
alm [-p PROJECT] [-c CONFIG_DIR] [--json] [--no-color] [-v] COMMAND [SUB] [tuỳ chọn]
```

| Cờ chung | Ý nghĩa |
|---|---|
| `-p`, `--project` | tên project (env `ALM_PROJECT`; không có thì project `default` của `projects.yml`) |
| `-c`, `--config-dir` | thư mục config (env `ALM_CONFIG`; mặc định `<base>/config`, `<base>` = `$ALM_HOME` hoặc thư mục chứa package `alm`) |
| `--json` | đầu ra máy đọc được (UTF-8, thụt 2 dấu cách); không màu, không emoji |
| `--no-color` | không bao giờ tô màu (cũng tắt khi stdout không phải TTY hoặc có `NO_COLOR`) |
| `-v`, `--verbose` | khi lỗi dịch vụ: in thêm các dòng chi tiết (`  - ...`) |

Các cờ chung đặt được **trước hoặc sau** lệnh (`alm -p vng status` = `alm status -p vng`). Bí danh: `alm -s` = `alm status`,
`alm -w ...` = `alm watch ...` (chỉ khi `-s`/`-w` đứng trước từ lệnh), `alm ds` = `alm endpoint`, `alm user delete` = `alm user del`.
Emoji chỉ hiện khi stdout là TTY hoặc `ALM_EMOJI=1`.

Launcher `bin/alm` chạy `python -m alm` từ thư mục cài đặt (đặt `ALM_HOME`, `PYTHONPATH`; dùng `venv/bin/python` nếu có,
hoặc `$ALM_PYTHON`). Tương đương: `python -m alm ...`.

### Exit code

| Mã | Nghĩa |
|---|---|
| 0 | OK |
| 1 | WARN (health `HEALTH_WARN`, `config check` có WARN, `rule lint` có cảnh báo, `target coverage` có job không ai giám sát) |
| 2 | ERR / CRIT, hoặc yêu cầu thất bại (không tìm thấy, xung đột, engine chết, DB hỏng...) |
| 3 | lỗi cách dùng / dữ liệu không hợp lệ (sai tham số, giá trị không hợp lệ, rule không qua lint, project không nạp được) |
| 130 | Ctrl+C |

Lỗi ngoài dự kiến (crash) cũng in một dòng `alm: unexpected error: ...` và exit 2; thêm `-v` để có traceback. `-p` sai tên project ⇒ `not_found`, không tạo file DB. `config diff` ẩn mọi giá trị bí mật (kể cả block scalar, `key=value`); secret đổi giá trị hiện `<hidden (changed)>`.

Lỗi dịch vụ in một dòng `alm: <thông báo>` ra stderr; với `--json` in `{"error": {"code", "message", "details"}}` ra stdout. Mã lỗi
`invalid` ⇒ exit 3, các mã khác ⇒ exit 2. Quy ước chung: **dữ liệu không hợp lệ = 3** (kể cả `rule add/import` có rule bị lint từ chối, `rule set` sai giá trị), **xung đột / không áp dụng được = 2** (trùng id, group còn rule trỏ tới, rule đổi giữa lúc `rule edit`, không tìm thấy).

### Quy ước ghi

- Lệnh **đọc** mở SQLite chỉ-đọc. Lệnh **ghi** chỉ ghi các bảng `control`, `silences`, `users` hoặc file YAML qua `alm.config`;
  trạng thái alert/events chỉ engine ghi.
- Lệnh phá huỷ (`state prune`, `state reset`, `user del`, `db vacuum`, `rule rm`, `notify rm`, `endpoint rm`, `endpoint group rm`) mặc định là **dry-run**, cần `--yes` mới làm thật.
- Lệnh sửa config (`rule add|set|edit|...`, `notify add|set|...`, `endpoint add|...`, `config set|...`) gọi đúng hàm của lớp `service` mà web console dùng: kiểm lint trước khi ghi, ghi file YAML có `.backup/`, rồi báo engine nạp lại. Lỗi lint thì **không ghi gì** (thêm `-v` để xem từng lỗi).
- Lệnh điều khiển engine (`engine reload|pause|resume`, `state prune|reset --yes`) đặt một dòng vào bảng `control`; engine
  xử lý ở tick kế tiếp. Không có engine chạy thì yêu cầu nằm chờ và được xử lý khi engine khởi động. Thêm `--wait` để chờ
  engine xác nhận (tối đa `control_timeout`, mặc định 30 s).

## 2. Bảng lệnh

| Nhóm | Lệnh |
|---|---|
| Trạng thái | `status`, `health [detail]`, `watch`, `top` |
| Config | `config check|show|diff|get|set|unset|console` |
| Rule | `rule list|show|find|lint|test|simulate|add|edit|set|rm|enable|disable|copy|import|export`, `sim FILE` |
| Alert | `alert list|show` |
| Datasource | `endpoint list|show|check|history|stats|maintenance|clear|add|set|rm`, `endpoint group add|set|rm` (bí danh `ds`), `target summary|list|coverage|show` |
| Gửi tin | `notify list|show|test|add|set|rm|check`, `silence list|add|set|rm|expire|preview` |
| State | `state orphans|prune|reset` |
| Điều khiển | `engine run|reload|pause|resume`, `supervisor`, `web` |
| Quản trị | `project list|enable|disable|default|create`, `user list|add|passwd|del|lock|unlock`, `db backup|info|vacuum`, `logs`, `version` |

Cũng có: `alm project delete NAME [--yes]` (chạy thử mặc định, kiểm tra như bản thật: phải tồn tại, đã disable, không phải project cuối; chuyển vào `config/.trash`; chạy thử hỗ trợ `--json`) và `alm db prune-history (--older AGE | --before DATE) [--yes]`.
Không có trong CLI cố ý: `user add --password` (cố ý không có: mật khẩu qua prompt hoặc `--password-stdin`).

## 3. Trạng thái

### `alm status [--watch SEC]`

Tổng quan một project. Exit code theo health (0/1/2). `--watch SEC` làm mới mỗi SEC giây (tối thiểu 0,5).

```text
$ alm status
  project : p   engine pid 74323, up 3m   v2.0.0
  health  : HEALTH_OK

  engine  : loop 30s · last 30s ago · took 0.00s, p95 0.00s, max 0.00s
  sender  : queue 0 · sent 0 · failed 0 · dropped 0 · 429 0
  data    : 2 groups · 2 endpoints (2 active, 0 standby, 0 cooldown, 0 maint)
  rules   : 3 enabled, 0 disabled · 6 queries/loop · 4 series
  alerts  : 3 firing (2 crit, 1 warn) · 1 pending · 0 nodata · 1 inhibited · 0 silenced
```

Khi engine dừng (heartbeat quá cũ), exit 2:

```text
$ alm status
  project : p   engine NOT RUNNING  (last heartbeat 2h 47m 10s ago)
  health  : HEALTH_ERR
            engine heartbeat is 10030s old (limit 90s)

  engine  : loop 30s · last 2h 47m 10s ago · took 0.00s, p95 0.00s, max 0.00s
  ...
(exit 2)
```

`alm --json status` trả object `{project, engine{alive,pid,up_s,version,paused,heartbeat_age_s,interval,cfg_error},
loop{rules,queries,series,failed_q,dur,firing,sent,lag,p95_s,max_s,n}, sender{...}, data{...}, rules{...}, alerts{firing,critical,
warning,pending,nodata,inhibited,silenced,quiet}, targets{...}, health{status,checks[]}}`.
"Engine còn sống" = heartbeat < `HEARTBEAT_FACTOR` (3) × `interval` ([14 §1](14-van-hanh.md#1-giám-sát-engine)).

### `alm health [detail]`

Danh sách vấn đề kèm mã. Không có `detail` thì ẩn các mục mức `INF`. Exit: `HEALTH_OK` 0, `HEALTH_WARN` 1, `HEALTH_ERR` 2.
Bảng mã: [14 §1](14-van-hanh.md#1-giám-sát-engine).

```text
$ alm health
HEALTH_OK
(exit 0)

$ alm health detail        # engine đang pause
HEALTH_WARN 1 problem
[WRN] ENGINE_PAUSED: sending is paused (rules still evaluate)
      resume: alm engine resume
(exit 1)

$ alm health               # engine không còn heartbeat
HEALTH_ERR 1 problem
[ERR] ENGINE_STALLED: engine heartbeat is 10030s old (limit 90s)
(exit 2)
```

### `alm watch [--group G] [--rule R] [--kind K] [--severity S] [--loops] [--tail N]`

Theo dõi `events` trực tiếp (poll SQLite, Ctrl+C để dừng). In `N` (mặc định 10) sự kiện gần nhất rồi sự kiện mới. `--loops` in thêm một
dòng tóm tắt mỗi loop. `--kind` lọc theo loại (`alert`, `band_up`, `resolved`, `nodata`, `silenced`, `inhibited`, `rule_error`,
`config_error`...). Với `--json` mỗi dòng là một object JSON. Cờ ẩn `--timeout SEC` (dùng trong test) dừng sau SEC giây.

```text
$ alm watch --tail 5 --timeout 0.3
-- watching p (Ctrl+C to stop) --
15:01:30 G1           ALERT     node-down      n1                           alert down -> ops
15:02:30 G1           ALERT     disk           a                            alert 95% -> ops, boss
15:02:30 G1           ALERT     disk           b                            alert 75% -> ops
```

### `alm top [--once] [--interval SEC]`

Như `status` cộng bảng 10 loop gần nhất; mặc định làm mới mỗi 2 s (xoá màn hình khi là TTY). `--once` in một lần rồi thoát.

```text
$ alm top --once
  project : p   engine pid 74323, up 3m   v2.0.0
  ...
LOOP  TIME      DUR    RULES  QUERIES  SERIES  FIRING  SENT  FAILED_Q  LAG
1     15:00:00  0.00s  3      6        0       0       0     0         0.0s
...
7     15:03:00  0.00s  3      6        4       3       0     0         0.0s
```

## 4. Config

### `alm config check [--no-network]`

Kiểm `projects.yml`, `main.yml`, rule (lỗi lint chặn; cảnh báo hiện `[WARN]`), notify (mọi `notify` của rule phân giải được),
DB trạng thái, đĩa; không có `--no-network` thì còn thăm dò bot Telegram (`getMe`) và từng endpoint Prometheus. Exit 0 nếu không có FAIL/WARN, 1 nếu có
WARN, 2 nếu có FAIL. Dùng thay cho đoạn Python kiểm config ở [02 §3](02-cai-dat-va-chay.md#3-kiểm-tra-cấu-hình-trước-khi-chạy).

```text
$ alm config check --no-network
[PASS] projects.yml           1 projects, 1 enabled (p)
[PASS] main.yml               loaded, interval 30s
[PASS] rules                  3 rules (3 enabled), 0 errors
[PASS] notify                 1 channels, 2 receivers, 2 groups; every rule's notify resolves
[PASS] state db               /srv/alm-demo/db/p.sqlite  WAL  0.0 MB  integrity ok
[PASS] disk                   log dir /srv/alm-demo/log, free 54.8 GB
result: 0 FAIL, 0 WARN  (exit 0)
```

Chạy trên `tests/fixtures/proj_ok` (có 3 cảnh báo cố ý, DB chưa tồn tại) cho exit 1:

```text
[WARN] lint                   channel 'slack1': type 'slack' is not implemented yet; receivers using it will not deliver
[WARN] lint                   rule 'shared-latency': on_absent=resolve: a vanished series is reported as RESOLVED, ... [../shared/extra.yml:2]
[WARN] state db               database not found: .../db/demo.sqlite (engine never ran, or wrong --project)
result: 0 FAIL, 3 WARN  (exit 1)
```

### `alm config show`

Cấu hình hiệu lực: toàn bộ `default:` (đã điền mặc định), datasource, notify (**token bị che**: `123456...UVWX`, `has_token: true`),
danh sách id rule. Có `--json`. Dài (hơn 100 dòng) nên không chép hết; phần notify trông như sau:

```text
notify:
  channels:
    tg:
      type: telegram
      bot_token: 123456...UVWX
      has_token: true
  receivers:
    ops:
      channel: tg
      chat_id: -1001
```

### `alm config diff`

Giá trị giống bí mật (`*token*`, `*password*`, `*secret*`, `*key*`, `user:pass@` trong URL) luôn bị che trong đầu ra, cho cả `main.yml` và `notify.yml`. Khi project không load được, `config set/unset`, `rule enable/disable/set` (quét thẳng `rules/*.yml` khi `main.yml` không parse được; id trùng ở nhiều file hoặc không thấy thì từ chối), `notify set` vẫn chạy để sửa lỗi (chỉ từ chối thay đổi làm xấu thêm). `endpoint group rename/rm` chỉ từ chối khi một regex `groups:` của rule khớp tên cũ mà không còn khớp tên mới (rename) hoặc không còn khớp group nào khác (rm).

So config trên đĩa với bản backup gần nhất **của đúng file đó** (`config/<project>/.backup/`, chọn theo hash đường dẫn tương đối nên file trùng tên ở thư mục khác không lẫn) và với config engine đang chạy. Chỉ đọc, token không hiện.

```text
$ alm config diff
disk   : 3 rules, loads fine
running: 3 rules
no differences against the last backup
```


### Ghi cấu hình: `config get | set | unset | console`

```
alm config get [KEY]              in một giá trị (khoá lồng nhau dùng dấu chấm, tính từ khối `default:` của main.yml) hoặc tất cả
alm config set KEY=VALUE... [--str]   đổi giá trị (VALUE là YAML; KEY:=RAW / --str giữ chuỗi), ví dụ msg.send_msg=true flapping.max_reopens=5
alm config unset KEY...               bỏ khoá (quay về mặc định có sẵn); khoá không tồn tại ⇒ exit 2, không ghi file
alm config console [--title T] [--language en|vi] [--theme auto|light|dark]    tuỳ chọn web console; không tham số = in ra
```

Các khoá nằm ở `default:` của `main.yml` ([04](04-cau-hinh.md)); `datasources` và `rules` không phải setting (dùng `endpoint ...` và `rule ...`).
Khoá sai kiểu hoặc không hợp lệ bị từ chối trước khi ghi. Các khoá không hot reload (cột "Nóng" ở [04](04-cau-hinh.md)) cần restart engine.

```text
$ alm config get msg.send_msg
False
$ alm config set msg.send_msg=true flapping.max_reopens=5
settings updated: msg.send_msg, flapping.max_reopens
$ alm config unset flapping.max_reopens
settings removed (built-in default applies): flapping.max_reopens
$ alm config console --title "Ops Alerts"
console options: title=Ops Alerts, language=en, theme=auto
```

## 5. Rule

| Lệnh | Việc |
|---|---|
| `alm rule list` | mọi rule: loại, `groups`, `every`, số firing/pending/nodata, `file:dòng` |
| `alm rule show ID` | một rule (levels/states, `for` quy ra số mẫu, notify) và trạng thái hiện tại |
| `alm rule find TEXT` | tìm trong id/title/query/label |
| `alm rule lint [FILE]` | lint ngữ nghĩa project, hoặc một file rule (`rules:`) bất kỳ |
| `alm rule test ID [--group G] [--all] [--limit N]` | chạy query **một lần** trên Prometheus thật; không đổi state, không gửi |
| `alm rule simulate ID --values "..." [--interval S] [--hold ...]` | giá trị giả qua state machine thật |
| `alm sim FILE` | kịch bản nhiều rule/series (`depends_on`) |

```text
$ alm rule list
ID         TITLE      TYPE    GROUPS  EVERY  FIRING  PEND  NODATA  FILE
disk       Disk used  levels  .*      30s    2       0     0       rules/r.yml:3
node-down  Node down  state   .*      30s    1       0     0       rules/r.yml:10
child      Child      levels  .*      30s    0       1     0       rules/r.yml:16
3 rules (3 enabled) · 3 firing · 1 pending · 0 nodata

$ alm rule show disk
rule disk  (rules/r.yml:3)
  title      : Disk used
  query      : disk_used
  levels     : ≥70 warning  ·  ≥90 critical   unit %
  for        : 2m  (= verify 4 at every 30s)
  repeat     : 0     band change: default     on_absent: nodata (expire 1d)
  notify     : default -> team · critical -> escalate
  groups     : .*  (2 groups)   labels dropped: job, instance

  state now  : 2 series · 2 firing · 0 pending · 0 nodata · 0 inhibited
    firing   G1           a                                  95  band 90     since 2027-01-15 15:01
    firing   G1           b                                  75  band 70     since 2027-01-15 15:01
  last events: 2027-01-15 15:02 ALERT · 2027-01-15 15:02 ALERT

$ alm rule find disk
ID         MATCHED IN        TEXT
disk       id, title, query  disk
child      -                 (no match)
node-down  -                 (no match)
1 rules match "disk"
```

`rule find` với chuỗi rỗng ⇒ exit 3.

### `alm rule lint [FILE]`

Exit 0 sạch, 1 chỉ có cảnh báo, 2 có lỗi, 3 không đọc được file / project không nạp được. Danh sách kiểm: [05 §13](05-viet-rule.md#13-lint-kiểm-gì).

```text
$ alm rule lint
0 error(s), 0 warning(s)

$ alm rule lint /srv/alm-demo/none.yml
alm: cannot read /srv/alm-demo/none.yml: [Errno 2] No such file or directory: '/srv/alm-demo/none.yml'
(exit 3)
```

### `alm rule test ID [--group G]`

Cần Prometheus truy cập được. Không chọn `--group` thì thử mọi group khớp `groups` của rule. Mặc định chỉ liệt kê series **không OK** (tối đa
`--limit`, 30); `--all` thêm series OK. Cột `WOULD DO` cho biết engine sẽ làm gì với series đó (so với state hiện có).
Exit 2 nếu group không truy cập được / query bị từ chối.

```text
$ alm rule test disk --group G1
rule   : disk
group  : G1 via 127.0.0.1:64969
query  : took 0 ms · 3 series · 2 labels dropped
result : 1 70 · 1 90 · 1 ok

SERIES  VALUE  BAND  NOW     WOULD DO
host=a  95     90    firing  nothing (already notified)
host=b  75     70    firing  nothing (already notified)
... 1 series hidden (--all shows OK ones, --limit more)
no state changed, nothing sent
```

(Prometheus ở đây là `tests/fake_prometheus.py`; địa chỉ là cổng ngẫu nhiên.)

### `alm rule simulate ID --values "..." [--interval S] [--hold HOLD]`

Chạy đúng `statemachine.step()` của engine trên chuỗi giá trị; **không** cần Prometheus, **không** gửi gì. Cú pháp `--values`: số
cách nhau bằng dấu phẩy hoặc dấu cách; `NxK` = lặp K lần (`76x4`); `-` = series vắng (`-x4`); `DOWN` = datasource down ở loop đó.
`--interval` (mặc định 30) là giây giữa hai loop. `--hold` giả lập rule cha: `inhibited`, `parent_pending`, hoặc theo khoảng
`3-5:parent_pending`. Giá trị sai ⇒ exit 3. Thiếu `--values` ⇒ exit 3.

```text
$ alm rule simulate disk --values "60, 76x4, 91x4, -x4, 60x4"
rule   : disk  for 2m  every 30s  on_absent nodata
series : sim (fake values, no Prometheus, nothing sent)

LOOP  T+    VALUE  BAND  STATE                 MESSAGE
1     0:00  60     -     ok                    -
2     0:30  76     70    pending 1/4           -
3     1:00  76     70    pending 2/4           -
4     1:30  76     70    pending 3/4           -
5     2:00  76     70    firing                ⚠️ Warning: Disk used 76% -> ops
6     2:30  91     70    firing (band 90 1/4)  -
7     3:00  91     70    firing (band 90 2/4)  -
8     3:30  91     70    firing (band 90 3/4)  -
9     4:00  91     90    firing                🔥 Critical: Disk used 91% -> ops, boss
10    4:30  -      90    absent 1/4            -
11    5:00  -      90    absent 2/4            -
12    5:30  -      90    absent 3/4            -
13    6:00  -      90    nodata                ❓ No data: Disk used (last value 91 %) -> ops, boss
14    6:30  60     90    nodata                -
15    7:00  60     90    nodata                -
16    7:30  60     90    nodata                -
17    8:00  60     -     resolved              ✅ Resolved: Disk used · 7m 30s -> ops, boss
summary: 4 message(s) in 17 loops
```

### `alm sim FILE`

Kịch bản nhiều series trên nhiều rule, dùng để thử `depends_on`. File YAML:

```yaml
interval: 30
override: {node-down: {for: 1m}, child: {for: 1m}}      # ghi đè thuộc tính rule chỉ trong mô phỏng
series:
  - {rule: node-down, labels: {host: n1}, values: '1x2, 0x6, 1x4'}
  - {rule: child, labels: {host: n1}, values: '20x2, -x6, 20x4'}
```

```text
$ alm sim /srv/alm-demo/sc.yml
LOOP  T+    node-down n1  child n1                       MESSAGES
1     0:00  ok            pending 1/2                    -
2     0:30  ok            firing                         ⚠️ Warning: Child 20x n1
3     1:00  pending 1/2   firing [held: parent pending]  -
4     1:30  firing        firing [inhibited by parent]   🔥 Critical: Node down [down] n1
5     2:00  firing        firing [inhibited by parent]   -
...
10    4:30  resolved      firing                         ✅ Resolved: Node down · 3m 30s n1
11    5:00  resolved      firing                         -
12    5:30  resolved      firing                         -
summary: 3 message(s) · held/suppressed absent samples: 6
```

Exit 0; 2 nếu một `rule:` trong kịch bản không có trong project; 3 nếu không đọc được file, YAML hỏng hoặc thiếu danh sách `series:`.

### Ghi rule: `add | edit | set | rm | enable | disable | copy | import | export`

```
alm rule add -f FILE|-                       tạo rule từ YAML (một rule, danh sách, hoặc khoá `rules:`)
alm rule edit ID [--force]                   mở $EDITOR với YAML của rule (đúng như trong file, không điền default), kiểm lint rồi lưu; rule đổi trên đĩa trong lúc sửa ⇒ exit 2, trừ khi --force
alm rule set ID KEY=VALUE... [--str] [--unset KEY]   đổi từng trường (VALUE là YAML; khoá lồng nhau dùng dấu chấm; KEY:=RAW hoặc --str giữ chuỗi)
alm rule rm ID [--yes] [--purge-history]     xoá (dry-run mặc định); --purge-history xoá luôn events/baseline/silence của rule (không hoàn tác)
alm rule enable ID | disable ID              bật / tắt
alm rule copy ID NEW_ID [--enable]           nhân bản (bản sao TẮT trừ khi có --enable, tránh báo trùng)
alm rule import FILE|- [--overwrite]         nhập nhiều rule từ YAML (id đã có bị bỏ qua)
alm rule export [ID...] [-o FILE] [--force]  in YAML (tất cả hoặc theo id); đích đã có (hoặc là symlink) thì cần --force; ghi nguyên tử (file tạm `mkstemp` cùng thư mục + rename; `--force` giữ nguyên quyền file cũ). `alm rule lint FILE` nhận cả một rule đơn (mapping có `id`), `alm sim`: `override:` phải là mapping (sai = exit 3), danh sách giá trị nhận `DOWN`
alm rule send-test ID [--to NAME] [--band KEY] [--kind alert|resolved] [--preview]   gửi THẬT một alert mẫu của rule tới receiver/group (bỏ qua send_msg=false); mặc định band nặng nhất theo thứ hạng severity (toán tử `>`/`<` dùng giá trị mẫu vượt ngưỡng một chút; `--kind resolved` với rule `states` chỉ có state xấu dùng giá trị nằm ngoài mọi khoảng); exit 2 nếu BẤT KỲ receiver nào gửi lỗi
```

`set` đọc rule hiện tại, áp các cặp `KEY=VALUE`, rồi lưu qua đúng đường kiểm lint của web. `VALUE` được parse như YAML nên số, danh sách và map đều
được: `for=5m`, `groups='CEPH.*'`, `notify.default=escalate`, `'levels={75: warning, 95: critical}'`, `depends_on='[]'`. `--unset KEY` bỏ một khoá.
`set`, `edit` và `copy` làm việc trên đúng các khoá đang có trong file YAML của rule (không ghim default như `when`, `hysteresis`, `groups`... vào file), nên diff chỉ có đúng chỗ bạn đổi.

Giá trị theo YAML 1.1 có vài bẫy (`10:30` thành 630, `0123` thành 83, `yes/no/on/off` thành bool). `10:30` và số có số 0 đứng đầu được giữ là **chuỗi** (kèm `note:`); muốn ép chuỗi dùng `KEY:=RAW` (không parse) hoặc `--str` (mọi VALUE là chuỗi). Giá trị không phải YAML hợp lệ (`unit=%`, `message={{ rule }}`, `contacts=@alice`) được giữ nguyên là chuỗi kèm `note:` thay vì báo lỗi; các chuỗi giống số (`0x1f`, `1_000`, `2026-12-07`, `+84901`, `1.10`) cũng được giữ là chuỗi kèm `note:`. File rule/notify đọc lại theo YAML 1.2 (`on`, `no`, `NO` là chuỗi, không phải bool) nên `rule set/edit/copy/import` không làm hỏng khoá `on:`/`no:` không liên quan. Sau khi ghi, lệnh in lại kết quả parse, ví dụ `for=3m (str)`, `flapping.max_reopens=5 (int)`.

Khoá `levels`/`states`/`bad` nhận số: `levels.90=warning` (đổi/thêm một ngưỡng; khớp khoá số đang có), `levels.95.5=warning` hoặc `'levels."95.5"=warning'` (ngưỡng thập phân), `--unset levels.70`, hoặc thay cả map `'levels={75: warning, 95: critical}'`. Không thể ghi `a.b=...` khi `a` đang là giá trị đơn (báo lỗi, exit 3).

Đổi `id` bằng `rule set ID id=NEW_ID` (hoặc sửa dòng `id:` trong `rule edit`). Rule đang được rule khác `depends_on` thì không đổi tên và không xoá được.

```text
$ alm rule add -f rule.yml
rule mem-used created in rules/r.yml
(exit 0)

$ alm rule set mem-used for=5m notify.default=escalate
rule mem-used updated (for, notify.default)
(exit 0)

$ alm rule copy disk disk-copy
rule disk copied to disk-copy (disabled: use `alm rule enable disk-copy` when ready)
(exit 0)

$ alm rule rm node-down
DRY RUN - rule node-down would be deleted (rules/r.yml); 1 open alert(s) would close silently; rules depending on it: child. Re-run with --yes.
(exit 0)

$ alm rule rm node-down --yes
alm: rules child depend on 'node-down'; change them first
(exit 2)

$ alm rule rm mem-used --yes
rule mem-used deleted; 0 open alert(s) closed silently
(exit 0)

$ alm rule import rules.yml
imported 0, skipped 1 (already exist: use --overwrite), errors 0
(exit 0)
```

`add` exit 3 nếu mọi rule bị từ chối vì lint, exit 2 nếu có rule trùng id; `import` exit 3 nếu có rule bị lint từ chối (mỗi mục `errors` có `code`: `invalid` hoặc `conflict`; chỉ có xung đột ⇒ exit 2); `edit` cần `$EDITOR` hoặc `$VISUAL` (không có ⇒ exit 3). `export` ra YAML `rules:` mà `import` đọc lại được.

## 6. Alert

### `alm alert list [--firing --pending --nodata --silenced --inhibited --closed] [--group G] [--rule R] [--severity S] [--limit N]`

Không cờ trạng thái = các alert đang mở. `--limit` mặc định 500. Mỗi dòng là một series (không phải một rule).

```text
$ alm alert list
SEV   RULE       GROUP  SERIES  VALUE  STATE      SINCE             NOTIFIED          RECEIVERS
crit  disk       G1     a       95     firing     2027-01-15 15:01  2027-01-15 15:02  ops,boss
crit  node-down  G1     n1      0      firing     2027-01-15 15:01  2027-01-15 15:01  ops
warn  disk       G1     b       75     firing     2027-01-15 15:01  2027-01-15 15:02  ops
warn  child      G1     n1      20     inhibited  2027-01-15 15:01  -                 -
4 alert(s)
```

### `alm alert ack ID --reason LÝ_DO [--for 24h] [--by TÊN]` / `alm alert unack ID`

Đánh dấu **đã biết** (acknowledge) một alert đang mở: nó rời danh sách Alerts/Firing (xem ở chip **Acknowledged**) cho tới khi hồi phục, hết `--for`, hoặc `unack`. Chỉ là dấu hiển thị: **không đổi việc gửi tin** (muốn dừng tin dùng `silence`). Ack gắn với một đợt (episode) của series: sau khi alert đóng rồi mở lại, đó là alert mới và không còn ack. Ack lưu trong bảng `acks` của DB (không có trong file config nên không nằm trong Export config).

### `alm alert reset ID [--yes]`

Quên **một** alert (hàng trạng thái của series), giữ rule và baseline; dry-run mặc định, cần `--yes` mới xếp hàng. Engine thực hiện ở vòng lặp kế tiếp, không gửi tin
nào (không có Resolved). Nếu metric vẫn xấu và rule còn bật, series quay lại như alert mới và được gửi sau thời gian `for` của rule: một cách để test cảnh báo.
Khác `alm state reset` (xoá cả baseline, alert đang xấu lại bị ghi im lặng).

### `alm alert show ID`

`ID` có dạng `rule~skey~group` (lấy từ `--json` hoặc `alert list`). ID sai định dạng ⇒ exit 3, không tồn tại ⇒ exit 2.

```text
$ alm alert show disk~402cca47c84fae65~G1
alert disk~402cca47c84fae65~G1
  rule     : disk (Disk used)
  group    : G1   labels: host=a
  state    : firing   severity critical   band 90   value 95
  since    : 2027-01-15 15:01:00   notified 2027-01-15 15:02:30   receivers ops, boss
  timeline :
    15:02:30 G1           ALERT     disk           a                            alert 95% -> ops, boss
```

## 7. Datasource và target

Khái niệm: [09](09-nguon-du-lieu.md).

| Lệnh | Việc |
|---|---|
| `alm endpoint list` | mọi endpoint: role (active/standby/cooldown/maint), ưu tiên, latency, số lần lỗi |
| `alm endpoint show GROUP` | một group chi tiết (leader từ khi nào, canary, ewma, chuỗi OK, lỗi cuối) |
| `alm endpoint check [GROUP]` | thăm dò **ngay** (live), không đổi state engine. Exit 2 nếu có endpoint lỗi |
| `alm endpoint history [--since 7d] [--group G] [--limit N]` | lịch sử đổi leader (`endpoint_events`, không tự xoá) |
| `alm endpoint stats [--since 30d]` (số ngày nguyên: `7d`, `48h`; `12h` bị từ chối vì số liệu lưu theo ngày UTC) | khả dụng %, tỉ lệ làm leader, số lần đổi, no-data, latency p50/p95, verdict |
| `alm endpoint maintenance GROUP ENDPOINT --until WHEN` | bảo trì; `WHEN` = `2h`, `2026-12-06T06:00:00` hoặc `forever` |
| `alm endpoint clear GROUP ENDPOINT` | kết thúc bảo trì |
| `alm target summary|list|coverage|show` | scrape target của Prometheus (xem dưới) |

`maintenance`/`clear` sửa `maintenance_until` trong `main.yml` (qua writer YAML, có backup); engine hot reload trong một loop. Endpoint
sai tên ⇒ exit 2; `--until` sai ⇒ exit 3.

```text
$ alm endpoint list
GROUP  ENDPOINT         ROLE    PRIO  LAST OK            LATENCY  FAILS  NOTE
G1     127.0.0.1:64969  active  0     20792d 7h 57m ago  10 ms    0
G2     127.0.0.1:1      active  0     20792d 7h 57m ago  10 ms    0
2 groups · 2 endpoints · 2 active · 0 cooldown · 0 maintenance

$ alm endpoint check G1
GROUP  ENDPOINT         RESULT  LATENCY  CANARY  ELECTED  ERROR
G1     127.0.0.1:64969  ok      0 ms     -       leader
1 endpoint(s) checked, 0 failing (live probe; engine state unchanged)

$ alm endpoint maintenance G1 127.0.0.1:64969 --until 2h
G1/127.0.0.1:64969 in maintenance until 2027-01-15 17:03:30 (engine reloads within one loop)

$ alm endpoint clear G1 127.0.0.1:64969
maintenance of G1/127.0.0.1:64969 cleared (engine reloads within one loop)
```

`endpoint history` / `stats` trên project chưa có sự kiện thì chỉ in tiêu đề và dòng `0 event(s) - stored in the database, never pruned automatically`.

### `alm target ...`

`summary`, `list`, `coverage` nhận `--group G` và `--cached` (dùng bản cache của engine thay vì gọi live); `list` thêm `--job J`, `--down`, `--host H`;
`show HOST` nhận `--group`, `--cached`. `coverage` exit 1 chỉ khi có job chắc chắn không có rule cha (target có thể chết mà không ai biết); job mà rule của nó không có matcher `job` thì coverage là **unknown** (liệt kê các rule đó, in ghi chú, không tính là chưa giám sát); `show` host không có ⇒ exit 2.

```text
$ alm target summary --group G1
GROUP  JOB       UP / TOTAL  DOWN  WATCHED BY
G1     blackbox  1 / 1       0     - unknown: rule(s) without a job matcher may apply: node-down, disk
G1     node      1 / 2       1     node-down  (1 firing)
total 2 / 3 up · 1 down · source: live

$ alm target list --group G1 --down
GROUP  JOB   INSTANCE       HOSTNAME  HEALTH  LAST ERROR
G1     node  10.1.1.2:9100  h2        down    refused
1 target(s)

$ alm target coverage --group G1
JOB       GROUPS  TARGETS  PARENT RULE  NOTE
blackbox  1       1        -            targets can die silently: add a rule on up{job="blackbox"}
node      1       2        node-down    ok
(exit 1; job "unknown" không làm exit 1)

$ alm target show h2 --group G1
host h2
  targets:
    node       10.1.1.2:9100          DOWN  refused
  parent rules: node-down
```

### Ghi datasource: `endpoint add | set | rm`, `endpoint group add | set | rm`

Xoá hoặc đổi tên group mà còn rule trỏ tới nó qua `groups:` (regex hẹp hơn `.*`): dry-run liệt kê các rule đó, lệnh thật bị từ chối (exit 2, kèm danh sách) trừ khi thêm `--force`.

```
alm endpoint group add NAME HOST:PORT... [--canary QUERY]...   tạo group (1 đến N replica Prometheus)
alm endpoint group set NAME [--rename NEW] [--canary Q]... [--no-canary] [--force]
alm endpoint group rm NAME [--yes] [--force]                            xoá group (alert của nó đóng IM LẶNG; dry-run mặc định)
alm endpoint add GROUP HOST:PORT [--priority N] [--note TEXT]
alm endpoint set GROUP HOST:PORT [--priority N] [--note TEXT] [--rename NEW_HOST:PORT]
alm endpoint rm GROUP HOST:PORT [--yes]                         không xoá được endpoint cuối cùng của group
```

`group set --rename` giữ nguyên canary của group. `endpoint set` chỉ đổi các trường được nêu (ghi chú và ưu tiên còn lại giữ nguyên).
Bảo trì một endpoint vẫn dùng `endpoint maintenance` / `endpoint clear`.

```text
$ alm endpoint group add G3 10.0.3.1:9090 10.0.3.2:9090 --canary 'count(up)'
group G3 created with 2 endpoint(s)
$ alm endpoint add G3 10.0.3.3:9090 --priority 5 --note spare
endpoint 10.0.3.3:9090 added to group G3
$ alm endpoint rm G3 10.0.3.3:9090
DRY RUN - endpoint 10.0.3.3:9090 would be removed from group G3 (the group has 3 endpoint(s)). Re-run with --yes.
$ alm endpoint group rm G3
DRY RUN - group G3 would be deleted; its alerts close silently and rules matching only this group stop evaluating. Re-run with --yes.
```

## 8. Notify và silence

### `alm notify list|show NAME|test NAME [--message TEXT]`

`test` gửi `[TEST] <text>` thật tới receiver hoặc group, **kể cả khi `msg.send_msg: false`** (công tắc đó chỉ chặn cảnh báo của engine). Exit 2 nếu có receiver gửi
lỗi hoặc tên không tồn tại. Token không bao giờ hiện (chỉ `123456...UVWX`).

```text
$ alm notify list
bots:
  tg             telegram  token 123456...UVWX  proxy default
receivers:
  ops            channel tg         chat -1001
  boss           channel tg         chat -1002
groups:
  team           ops
  escalate       ops, boss
contacts: -

$ alm notify show escalate
kind: group
name: escalate
members:
- ops
- boss
receivers:
- ops
- boss
used_by:
- rule:disk

$ alm notify test ops --message hi
sending test message to ops
  ok   ops: ok
```

### `alm silence list [--all] | add ... | rm ID`

`add`: `--rule REGEX` (khớp toàn phần với id rule, mặc định `.*`), `--match LABEL=REGEX` (lặp được), **đúng một** trong `--for DUR` / `--until WHEN`
(ISO hoặc epoch), `--reason`, `--by` (mặc định `$USER`). Thiếu/thừa thời hạn, `--match` sai dạng, regex hỏng ⇒ exit 3. In số series đang khớp
(preview). `rm` id lạ ⇒ exit 2. `list` mặc định chỉ silence còn hiệu lực. Ngữ nghĩa: [08 §3](08-chong-spam.md#3-silence).

```text
$ alm silence add --rule disk --match host=a --for 2h --reason maint --by tester
silence s-1 created until 2027-01-15 17:03:30; matches 1 current series

$ alm silence list
ID   RULE  MATCH   UNTIL             LEFT  HITS  BY      REASON
s-1  disk  host=a  2027-01-15 17:03  2h    0     tester  maint
1 silence(s)

$ alm silence rm s-1
silence s-1 deleted

$ alm silence add
alm: give exactly one of --for and --until
(exit 3)
```

### Ghi notify: `add | set | rm | check`

```
alm notify add bot NAME --token-stdin [--proxy default|none|URL]
alm notify add receiver NAME --bot BOT --chat-id ID [--topic-id N]
alm notify add group NAME --members NAME...
alm notify add contact NAME --value @handle
alm notify set KIND NAME [cùng các tuỳ chọn] [--rename NEW]    chỉ trường được nêu thay đổi
alm notify rm KIND NAME [--yes]                                 dry-run mặc định (kiểm tra y như chạy thật, kể cả contact đang được rule dùng); từ chối khi đang được dùng
alm notify check BOT                                            gọi getMe: token còn dùng được không
```

`KIND` là `bot`, `receiver`, `group` hoặc `contact`. **Token bot chỉ đọc từ stdin** (`--token-stdin`, một dòng; không nhập được trên dòng lệnh để khỏi lọt vào
shell history); không có `--token-stdin` khi `add bot` thì hỏi trên TTY. `set bot` không có `--token-stdin` thì giữ token cũ. Tên receiver/group không được trùng nhau (cùng không gian tên, rule
trỏ bằng tên). Đổi tên receiver tự cập nhật các group chứa nó. Tin `notify test` luôn gửi thật, kể cả khi `msg.send_msg: false`.

```text
$ echo '222222:EXAMPLE-TOKEN' | alm notify add bot tg2 --token-stdin
bot tg2 created
$ alm notify add receiver dev --bot tg2 --chat-id -1003 --topic-id 7
receiver dev created
$ alm notify add group devs --members dev ops
group devs created
$ alm notify set receiver dev --chat-id -1004
receiver dev updated
$ alm notify rm receiver dev
DRY RUN - receiver dev would be deleted; in use by group:devs (the delete will be refused). Re-run with --yes.
$ alm notify rm group team --yes
alm: group 'team' is in use by rule:disk, rule:node-down, rule:child, setting:rule_defaults
(exit 2)
```

### Ghi silence: `set | expire | preview`

```
alm silence set ID [--rule R] [--match LABEL=REGEX]... [--for D | --until T] [--reason TEXT] [--by WHO]   chỉ trường được nêu thay đổi (--match thay cả bộ lọc)
alm silence expire ID                                                                                      kết thúc ngay (vẫn còn trong danh sách ở dạng hết hạn)
alm silence preview [--rule R] [--match LABEL=REGEX]...                                                     bộ lọc này khớp bao nhiêu series đang có
```

```text
$ alm silence preview --rule disk --match host=a
matches 1 current series
  disk  G1  a
$ alm silence set s-1 --reason maintenance --for 4h
silence s-1 updated, until 2026-12-06 04:00:00
$ alm silence expire s-1
silence s-1 expired
```

## 9. State

Dọn state alert (mặc định dry-run; `--yes` để làm; `--wait` chờ engine). Chi tiết: [12 §6](12-log-va-luu-tru.md#6-dọn-tay).

| Lệnh | Việc |
|---|---|
| `alm state orphans [--older DUR]` | entry không rule/group nào còn đánh giá (mặc định `--older 0`) |
| `alm state prune [--older 24h] [--yes] [--wait]` | đóng **im lặng** entry `nodata` cũ hơn DUR |
| `alm state reset [--rule ID] [--yes] [--wait]` | quên state (một rule hoặc tất cả), kể cả baseline: lần sau là "lần đầu" (series đang xấu được ghi im lặng nếu `silence_existing`) |

```text
$ alm state orphans --older 1d
RULE  GROUP  SERIES  STATE  AGE  WHY

$ alm state prune --older 1d
DRY RUN - nothing changed. 0 nodata entries older than 1d:
RULE  GROUP  SERIES  STATE  AGE  WHY
closing is silent. Re-run with --yes to apply (add --wait to wait for the engine).

$ alm state reset --rule disk
DRY RUN - nothing changed. state reset would forget 2 entries of rule disk; existing alerts are then recorded silently again (baseline), so no re-alert storm. Re-run with --yes to apply.
```

## 10. Điều khiển engine

### `alm engine run`

Chạy engine **ở foreground** cho project đã chọn (`runtime.run_engine`: nạp config, mở DB, chạy tới khi SIGTERM/SIGINT; dừng êm, flush state
và queue). Dùng để thử hoặc chạy dưới systemd/supervisor. **Không** chạy song song với supervisor đã bật cùng project (gửi tin trùng).

### `alm engine reload|pause|resume [--wait]`

Gửi yêu cầu `control` cho engine đang chạy: nạp lại config ngay / ngừng gửi (vẫn đánh giá, tin bị nuốt, xem [07 §11](07-co-che-canh-bao.md#11-silence-pause-lớp-engine)) / gửi lại.

```text
$ alm engine pause
request #5 queued (engine pause): not applied yet (use --wait to wait)
```

(Trong ví dụ không có engine thật chạy ở nền nên lệnh chỉ xếp hàng; với engine chạy và `--wait` bạn thấy `request #N done - applied by engine at ...`.)

### `alm supervisor`

Chạy một tiến trình con `alm engine run -p NAME` cho **mỗi project `enabled`**: hot reload `projects.yml` (project mới bật được khởi động, project tắt được dừng),
tiến trình chết được khởi động lại với backoff 5 s → 60 s (reset sau khi chạy ổn định 120 s), tiến trình treo (heartbeat DB quá cũ:
lớn hơn `max(120 s, 5 × interval)` sau thời gian ân hạn 90 s) bị kill rồi khởi động lại; SIGTERM/SIGINT gửi SIGTERM cho mọi con rồi SIGKILL sau 15 s. Ghi
`log/supervisor.log` (xoay 10 MB × 7) và heartbeat `db/supervisor.json`.

### `alm web [--host H] [--port P]`

Chạy web console ([11](11-giao-dien-web.md)); mặc định `127.0.0.1:8080`, dùng `waitress` nếu cài (không thì máy chủ threaded của werkzeug, chỉ hợp tải nhẹ).
Tạo tài khoản `admin/admin` (bắt đổi mật khẩu lần đầu) nếu bảng `users` rỗng. Cần `flask`; thiếu module web ⇒ lỗi `unavailable`.

## 11. Quản trị

### `alm project list|enable NAME|disable NAME|default NAME|create NAME [--copy-from SRC]`

Tên project phải khớp `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` (sai ⇒ exit 3; trùng tên ⇒ exit 2). `create` tạo thư mục ở trạng thái **tắt**
(`--copy-from` sao chép project khác, kể cả `notify.yml` có token). Quy tắc: [03](03-project.md).

```text
$ alm project list
PROJECT  ENABLED  DEFAULT
p        yes      *

$ alm project create q
project q: created (disabled; edit its main.yml and notify.yml, then enable)
```

### `alm user list|add NAME|passwd NAME|del NAME|lock NAME|unlock NAME`

Tài khoản web console (lưu trong DB của project mặc định). `add`: `--role admin|viewer` (mặc định `viewer`), `--password-stdin` (đọc một dòng từ stdin; không
có thì hỏi hai lần trên TTY), `--must-change` (bắt đổi ở lần đăng nhập đầu). `passwd` cùng `--password-stdin` / `--must-change`. `del` là dry-run trừ khi có `--yes`.
Mật khẩu phải ≥ 12 ký tự, có chữ hoa, chữ thường và chữ số, không được là `admin` hoặc tên user (vi phạm ⇒ exit 3). Mật khẩu không bao giờ nằm trong tham số dòng lệnh.
`unlock` chỉ xoá bộ đếm đăng nhập sai trong **tiến trình CLI**; web đang chạy giữ bộ đếm riêng trong RAM và tự hết hạn (≤ 60 giây), hoặc restart web.

```text
$ echo 'Abcdefghij12' | alm user add linh --role viewer --password-stdin
user linh created (viewer). Must change password at first login: no

$ alm user list
USER  ROLE    MUST CHANGE  LOCKED  LAST LOGIN
linh  viewer  no           no      never

$ alm user del linh
DRY RUN - user linh would be deleted. Re-run with --yes.
```

### `alm db backup [--dest FILE] | info | vacuum [--yes]`

`backup`: sao lưu trực tuyến bằng SQLite backup API (an toàn khi engine chạy); không có `--dest` thì ghi `db/backup/<project>-<yyyymmdd-hhmmss>.sqlite`; đích đã
tồn tại ⇒ exit 2. File backup chứa hash mật khẩu nên được tạo với quyền 0600 (thư mục 0700). `info`: đường dẫn, journal mode, kích thước, schema, `integrity_check`, số dòng mỗi bảng (exit 2 nếu integrity khác `ok` hoặc DB không có). `vacuum`: dry-run
trừ khi `--yes`; chặn ghi của engine trong giây lát. Quy trình sao lưu/khôi phục: [12 §5](12-log-va-luu-tru.md#5-sao-lưu-và-khôi-phục).

```text
$ alm db info
/srv/alm-demo/db/p.sqlite  WAL  0.0 MB (wal 0.5 MB)  schema 5  integrity ok
  series 4 · events 3 · loops 7 · endpoint_events 0 · endpoint_state 0 · endpoint_stats 0 · silences 0 · control 6 · users 0

$ alm db vacuum
DRY RUN - VACUUM rewrites the whole database and blocks the engine's writes for a moment. Re-run with --yes.
```

### `alm logs [engine|web|supervisor] [-f] [-n N] [--level L] [--grep TEXT]`

Đọc file log (`log/<project>.log` cho `engine`; `log/web.log`, `log/supervisor.log`). Mặc định `engine`, 50 dòng cuối. `--level` lọc từ mức đó trở lên
(`debug|info|warning|error|critical`), `--grep` lọc theo nội dung (không phân biệt hoa thường), `-f` theo dõi tiếp (Ctrl+C dừng). `--json` (không `-f`) trả mảng
`{time, level, logger, msg}`. Nguồn lạ ⇒ exit 3; file chưa có ⇒ in rỗng, exit 0.

> `alm supervisor` ghi `supervisor.log`, `alm web` ghi `web.log` (xoay vòng) cùng với stderr.

### `alm version`

```text
$ alm version
alm 2.0.0
```

## 12. Dùng trong script

- Kiểm trước khi deploy: `alm config check --no-network && alm rule lint` (dừng ở exit ≠ 0; exit 1 là WARN, tuỳ chính sách có chấp nhận hay không).
- Giám sát bằng cron/Nagios: `alm health` (exit 0/1/2 khớp OK/WARN/CRIT); `alm --json status | jq .alerts`.
- Đừng parse đầu ra bảng; dùng `--json`. Trường JSON có thể thêm mới giữa các phiên bản, không bị đổi tên (chưa kiểm chứng: chưa có bộ test khoá schema).
