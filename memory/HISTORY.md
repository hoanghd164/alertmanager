# HISTORY — lịch sử gọn của dự án `alm` (tới 2026-12-07)

Dành cho chat mới: hiểu dự án đã đi qua gì, vì sao các quyết định được chốt, cái gì CHƯA kiểm chứng, và chỗ nào tài liệu cũ lệch code.
Nhật ký chi tiết từng ngày: `MEMORY.md`. Mã lỗi: `REVIEW.md`. Hành vi hiện tại: `ARCH.md`, `LOGIC.md`.

## 1. Các giai đoạn

| Ngày | Mốc |
|---|---|
| 2026-10-06/07 | Engine legacy `run.py` (v2 rule format, web Flask, projects, supervisor, anti-spam, gói `.deb` `tgalert`, state JSON/Mongo). Đã chạy thật. |
| 2026-12-05 sáng | Review toàn bộ legacy (mã A-D: Telegram không timeout, state không atomic, baseline mất sau restart, absent -> Resolved giả, ...). Người dùng chốt: ổn định + hiệu năng trước; SQLite thay JSON/Mongo; chỉ phát triển rule v2; CLI tên `alm`; leader election theo health+latency+canary; "No data" thay Resolved giả; `depends_on`+`match_on`; hysteresis. Snapshot trước khi viết lại. |
| 2026-12-05 | **Engine legacy bị gỡ, package `alm/` mới được viết** (agent chia theo module: statemachine/db/engine (lõi), config+projects, datasource, notify+channels, rồi service+cli+supervisor, web, bench, docs). 183 -> 303 -> 376 test. Commit đầu của repo git mới: 2026-12-05 18:21 (`alm: new alert engine`). |
| 2026-12-05 tối | Bench trên lab (engine thật + Prometheus/Telegram giả): 50k series/loop ~2 s, 200k series (20 group, 200 rule) ~9,9 s/loop, RSS ~284 MB; tối ưu theo số đo (`trust_env=False`, cache skey, N tính 1 lần/rule, `gc.freeze`). `bench/e2e_lab.py` 21/21 (supervisor thật + web thật + kill -9). Test chạy được cả Mac py3.12 và lab py3.10. |
| 2026-12-05 khuya | Opus verify (V1-V16) -> sửa hết (outbox + at-least-once, flap Resolved nợ, grace sau failover, truncation không thành nodata...). Codex review 7 vòng (vòng 1 VOID do script gửi thiếu file; vòng 3 có venv; vòng 4 bật socket: 0 finding; vòng 5 tấn công: 0; vòng 6: Throttle O(n^2) viết lại; vòng 7: 0). 405 test. |
| 2026-12-05 cuối | Deploy lab 248 (DEPLOY.md, systemd `alm-supervisor` + `alm-web`; web 8780 vì 8080 bị chiếm); `alm web` bắt lỗi bind; `send_test` luôn gửi thật; CLI ghi đầy đủ (parity với web: `rule/notify/endpoint/config/silence`), gỡ `config migrate`; 427-428 test. |
| 2026-12-05/06 | Web: ô tra host (Targets), sửa `since=24h`, docs/19 hướng dẫn theo việc; nút "?" + dòng key YAML cho Settings/Rule/Notify/Endpoints (Test lab, popover); favicon; chữ sidebar; padding chống popup select. |
| 2026-12-07 sáng | `rule send-test` (service + `POST /api/rules/<id>/send-test` + `alm rule send-test --kind alert|resolved --preview`); Contacts chỉ in tên; 433 test. |
| 2026-12-07 | **Review A->Z 5 vòng** (mục 2) và sửa hết: 433 -> 795 -> 811 test. Smoke Chrome headless 10 trang console: 0 lỗi JS. |
| 2026-12-07 16:07 | Commit cuối (HEAD `7d1446c`). Chưa deploy bản này lên 248. |

Số test theo thời gian: 65 (legacy `demo/test_rules.py`) -> 183 -> 303 -> 376 -> 401 -> 405 -> 408 -> 427 -> 428 -> 433 -> 795 (sau vòng 5) -> **811**.

## 2. Review A->Z ngày 2026-12-07 (cách chạy và loại lỗi)

**Cách chạy** (lặp 5 vòng + chốt): (1) 6 reviewer ĐỌC-CHỈ chạy song song, mỗi người một vùng code (engine/state machine, datasource+db+runtime+supervisor, notify+channels, config+projects, service+CLI, web+auth+JS), mỗi người trả báo cáo mã lỗi có file:dòng;
(2) lead tự kiểm lại một số mục (đánh dấu ✔ trong REVIEW.md) rồi gộp, đánh mã; (3) agent SỬA chia theo SỞ HỮU FILE (không hai agent cùng ghi một file), mỗi lỗi kèm test hồi quy trong `tests/test_fix*.py`; (4) chạy full test, rồi vòng review kế (số reviewer giảm dần 6 -> 6 -> 3 -> 3 -> 2 vì lỗi ngày càng ít/nhỏ);
(5) khi hết lỗi nghiêm trọng thì "chốt": fuzz writer + dọn các hạn chế đã biết. Mỗi vòng sau chỉ review diff + vùng liên quan.

| Vòng | Reviewer | Mã | Lớp lỗi tiêu biểu |
|---|---|---|---|
| 1 | 6 | R1-R38 | **Cao**: `db_prune_history` cutoff ở tương lai (xoá hết endpoint history); `parse_when` bỏ "Z" lệch múi giờ; `_find_rule` bỏ qua file rule dạng list; `default:` có section rỗng làm engine crash; `_transaction` bỏ lint khi project đang hỏng; thiếu single-instance guard (2 engine = tin trùng); flap counter không decay (3 sự cố cách nhau hàng giờ bị "muted"); silence/pause nuốt alert vĩnh viễn; chunk resume sai (trùng/mất); shutdown làm rơi tin; Telegram HTTP 200 body không JSON coi là thành công; queue đầy rơi Resolved/critical; lost update giữa web và CLI. **Trung bình**: reload half-applied; `datasource_policy` không áp khi reload; failover latency bỏ sót ứng viên; control cũ replay sau restart; wall clock; supervisor load config mỗi giây; `projects.yml` rỗng một lần SIGTERM tất cả; `atomic_write` đổi mode; lint thiếu; login throttle khoá admin từ xa; import mỗi rule một backup; `KEY=VALUE` YAML 1.1 (`10:30` -> 630); viewer kích probe ra ngoài; `bool("false")`. **Thấp**: digest header, token bucket, scrub log, ident DB dùng chung theo basename, `.web_secret` rỗng sau crash. |
| 2 | 6 | ~50 (H1-H6) | supervisor giết engine khi config lỗi; `fetch_fail_n` làm leader flap; ident DB lệch giữa tiến trình; `_quote_unsafe` phá `off/no`; ReDoS log search; khoá admin từ xa; outbox `sent_sig`; migration race; endpoint_events retention; YAML 1.2 raw reads; repair project hỏng. |
| 3 | 3 | K1-K32 | reload datasource atomic (snapshot/rollback); `ok is False` không còn im lặng (rule_error 1/10/100); backup secret 0600; `notify_plain` round-trip; merge-key YAML; project ma khi gõ sai `-p`; mask secret trong diff; byte-preservation (CRLF/BOM/indent); comment theo item. |
| 4 | 3 | M1-M15 | `--copy-from` neutralise sai chỗ (`default.database.path`); `rule_errors` theo (rule, group); UNKNOWN heartbeat không kill; `delete_rule` báo thành công giả; làm rỗng list; symlink; editor mất route severity; `has_masked` với list; `_PATH_RE` phá URL. |
| 5 | 2 | N1-N7 | `_db_owner` fail-open (giữ DB cũ); `_sample_indent` bare-list; editor notify `warning`; trailing newline khi xoá rule cuối; `create` notes; mkdir nguyên tử; snapshot datasource. Một lỗi MEDIUM: editor web collapse notify map thành string làm mất merge `rule_defaults`. |
| Chốt | fuzz | P1-P8 | editor notify map round trip; hash name khi lỗi đọc; comment cuối file đúng chỗ; repair rule khi `main.yml` hỏng; bare cred chỉ che dưới khoá endpoint-like; live tail DST; merge-key override null + warning; (P8 không làm: file trộn nhiều kiểu thụt lề, ghi docs/04). |

## 3. Quyết định đã chốt và LÝ DO

| Quyết định | Lý do |
|---|---|
| Ổn định + hiệu năng trước, tính năng sau (2026-12-05) | alert engine mất tin/tin trùng nặng hơn thiếu tính năng |
| SQLite WAL, bỏ JSON/Mongo | một writer (engine), transaction mỗi tick, không còn file JSON cụt; người dùng muốn bỏ vấn đề Mongo URI |
| Chỉ rule v2 (`levels`/`states`), `when: ==/!=` bị bỏ | người dùng viết lại toàn bộ rule; `states` + `bad` biểu diễn "khác X" rõ hơn; `!=` giá trị lạ từng gây "Null" |
| "No data" thay Resolved giả khi series biến mất (`on_absent: nodata`, `expire` 24h) | exporter/node chết trông như hết lỗi là nguy hiểm; hết `expire` đóng im lặng để không treo mãi |
| Pending đếm mẫu xấu liên tiếp bất kể band | dao động 84<->86 trước đây không bao giờ báo |
| Resolved chỉ gửi khi đã announced (pairing) | không Resolved mồ côi |
| `notify_band_change: up_only` mặc định | hạ band im lặng, tránh ồn (2026-10-06) |
| Leader election sticky + canary + failover trong cùng tick | cephadm: chỉ một replica có metric ceph; không flap leader; group down/grace tránh nodata giả |
| Baseline lưu DB (không ở RAM) | A3: restart không được làm sự cố xuất hiện lúc tắt bị nuốt |
| **UNKNOWN heartbeat không bao giờ giết engine** | lỗi đọc heartbeat (quyền/khoá) nói về người đọc, không phải engine; tránh bão restart engine khoẻ |
| **`notify` dạng chuỗi KHÔNG merge `rule_defaults.notify`** | chuỗi là đích duy nhất người dùng chọn; merge làm tin đi thêm chỗ không ngờ (+ `notify_plain` để round-trip) |
| **YAML 1.1 cho `KEY=VALUE` (CLI) nhưng 1.2 cho file rule thô** | engine đọc bằng PyYAML (1.1) nên `yes` là true; nhưng file người dùng/ruamel là 1.2; `10:30`, `0123` giữ chuỗi kèm note để không âm thầm thành số |
| **API kiểu nghiêm (bool thật, list thật)** | `bool("false") == True` và chuỗi `"a,b"` làm hỏng cấu hình mà không báo |
| **Exit code: invalid=3, các lỗi service khác (conflict, not_found...)=2, WARN=1** | script phân biệt lỗi cú pháp lệnh với lỗi thao tác; `alm health` dùng 0/1/2 giống Ceph |
| **`project_name` fail-open cho DB đã có** | không bao giờ bỏ DB cũ để chuyển sang DB mới rỗng khi đọc lỗi tạm thời (mất state/baseline) |
| **Queue eviction**: đầy thì bỏ tin ưu tiên thấp cũ nhất (reminder/improving/flapping/info), không bỏ Resolved/critical mới | ghi outbox TRƯỚC khi quyết định bỏ; thứ tự ưu tiên theo giá trị thông tin |
| At-least-once (flush notifier trước persist) | mất cảnh báo tệ hơn lặp; resume chunk theo `sent_parts` + `sent_sig`, đổi cách chia => gửi lại từ đầu |
| `send_test` luôn gửi thật | `send_msg=false` chỉ để chặn cảnh báo (dry-run lúc deploy); nút Test phải kiểm tra được bot/chat |
| Web fail-closed, CSRF, throttle theo (user, ip) + bộ đếm spraying không khoá | C1 legacy API mở khi lỗi; không để kẻ ngoài khoá admin |
| Users chỉ quản lý bằng CLI | giảm bề mặt tấn công web; admin/admin mặc định phải đổi |
| Config writer: lock + validate trong RAM + backup + rollback, chỉ chặn lỗi MỚI | sửa dần dự án đang hỏng; không bao giờ ghi file làm hỏng project |
| Không đưa dữ liệu thật vào repo/prompt review | `config/` git-ignored; script gửi Codex che token/IP/user |

## 4. Sự cố trong quá trình làm

- **`alm/supervisor.py` bị agent sửa làm rỗng** (2026-12-07, lúc fix review). Dựng lại 306 dòng từ bản đã đọc trước đó, đối chiếu `docs/14`, `tests/test_supervisor.py` (+H2/K1/M1); 795 test pass. Repo git (HEAD `7d1446c`) giờ có lịch sử để so lại. Bài học: sửa bằng Edit, không ghi đè cả file; chia việc theo sở hữu file.
- **Sự cố classifier/harness** (nhiều lần trong phiên): lệnh bị chặn/từ chối không rõ lý do (vd. rsync lên 248 hai lần đầu bị từ chối; một lần ghi bị chặn vì lỡ có bot token thật trong dữ liệu mock-up -> đã thay token giả; bật `network_access` cho Codex phải được người dùng duyệt). Chi tiết lần "classifier outage" gần nhất không được ghi lại trong memory (chưa xác minh).
- Codex vòng 1 VOID: script gửi lỗi exclude làm mất `alm/projects.py` và `alm/web/` -> thêm kiểm tra file bắt buộc.
- Lỗi chỉ lab e2e mới thấy: `alm web` crash lúc khởi động (UnboundLocalError do patch `web.log`) -> sửa + test `MainEntry`.
- `AppleDouble` (`._*`) từng làm hỏng pybabel ở dự án khác -> `COPYFILE_DISABLE=1`, `.gitignore` chặn `._*`.

## 5. CHƯA được kiểm chứng

- Telegram thật (chỉ fake Telegram): chưa gửi thật bằng bot/chat production; hành vi 429/migrate/topic thật chưa thấy.
- Prometheus thật (chỉ fake farm của bench + replica giả): cephadm canary thật, failover trên 3 replica thật, query nặng.
- **Bản code mới nhất (811 test) chưa được deploy lên lab 248**: user cần push, `git pull`, restart `alm-supervisor` + `alm-web`, chạy thử với `send_msg: false`; chưa thử UI mới (nút `?`, send-test, host lookup, coverage unknown, group `--force` dialog, silence edit).
- UI trên trình duyệt thật: chỉ có smoke Chrome headless 10 trang không lỗi JS; chưa kiểm hình ảnh/tương tác bằng mắt (popup select, mobile, dark theme).
- Hiệu năng sau các sửa vòng 1-5 chưa đo lại; số bench ở `docs/14 §5`, `docs/18` là TRƯỚC review. Chưa có shard nhiều process.
- systemd unit (DEPLOY bước 7) và truy cập web qua SSH tunnel/nginx chưa kiểm chứng trên máy thật theo bản mới. Chưa đóng gói `.deb` (người dùng bảo chưa làm).
- Phần cần socket trong sandbox Codex chỉ kiểm sau khi bật `network_access` (vòng 4+); các vòng sau là review của agent, không phải verify độc lập.

## 6. Hạn chế đã biết (chấp nhận)

- Ghi lại YAML: **anchor không dùng và khoảng trắng cuối dòng bị bỏ**; file **trộn nhiều kiểu thụt lề bị chuẩn hoá**; `|` có thể thành `|-` ở **rule cuối không có newline** (dữ liệu tương đương); merge-key không xoá được khoá thừa kế.
- Live tail log so sánh theo `ts` giây (đã dùng `>=` + dedupe phía client; DST có xử lý nhưng thô).
- Viewer: chuỗi dạng `job:node@host` chỉ bị che khi nằm dưới khoá giống endpoint (`proxy|url|host|addr|dsn...`) hoặc dạng `scheme://user:pass@`; ở khoá khác hiển thị nguyên.
- `REVOKED` (logout) nằm trong RAM: restart web quên (idle 12 h vẫn giới hạn).
- `rename_labels` chỉ ảnh hưởng dòng `Labels:` (không dùng khi có `Hostname:`); placeholder `{{ endpoint }}` luôn rỗng; không có override `flapping` theo rule; settings `telegram_workers`/`logging`/`database` cần restart.
- K19 fallback ("rule enable khi `main.yml` hỏng") chỉ làm một phần (repair P4); `notify show` chưa phân trang.
- At-least-once: tin có thể lặp sau crash/restart; chunk đã gửi một phần có thể lặp từ đầu nếu cách chia đổi.
- Tin chờ trong queue bị mất nếu `outbox` ghi lỗi (log "kept in memory only"); queue đầy có thể bỏ tin cũ.

## 7. Backlog / ý tưởng mở

- Deploy bản mới lên 248, chạy `send_msg:false` vài ngày rồi bật gửi thật; đo lại bench sau review (loop time, RSS) để xác nhận không hồi quy.
- Kiểm UI bằng trình duyệt thật (desktop/mobile/dark); thêm test e2e UI nếu cần.
- Chia shard nhiều process theo group (GIL) nếu quy mô > 200k series; `/metrics` của engine; kênh khác ngoài Telegram (plugin `channels/` sẵn khung, `CHANNEL_TYPES` đã liệt kê slack/email/webhook).
- `.deb` / đóng gói offline (wheel py3.8-3.12) khi người dùng yêu cầu; `docs` giữ ví dụ được test (`test_docs_examples.py`).
- Dọn tài liệu lệch (mục 8) và thống nhất MEMORY.md/PLAN.md/CLI_DESIGN/WEB_DESIGN theo code hiện tại.

## 8. Known doc drift (CODE thắng; sửa docs khi có dịp)

| Tài liệu | Nói | Code thật |
|---|---|---|
| `docs/14 §7` mục 1 | `is_worse` không theo override levels | `is_worse` dùng levels của series (override) — đã sửa |
| `docs/14 §7` mục 2 | states gộp "giá trị lớn nhất", `1` che `0` | gộp theo severity xấu nhất (`_evaluate`) — đã sửa |
| `docs/14 §7` mục 4, 14 | `max_series` theo rule không dùng; N theo `every` | rule `max_series` được dùng (`_evaluate`); N theo `loop_s = max(every, interval)` |
| `docs/14 §7` mục 5, 6, 7, 8, 9 | placeholder rỗng; Improving luôn `≥`; `group_policy` không truyền; `rotate: daily` bị từ chối; `chat_id @channel` bị từ chối | placeholder `title/severity/band/duration/flaps` đã render; `when` đặt trong event; `build_engine` truyền `group_policy`; `daily` hợp lệ; `@channelname` hợp lệ. (`{{ endpoint }}` vẫn rỗng; `rename_labels` chỉ cho dòng Labels) |
| `docs/14 §7` mục 13, `§3` ("hết silence chỉ band_up mới báo") | alert bị nuốt không báo lại | R8: `swallowed` + `_unswallow` báo lại khi hết mute (`docs/07 §11` đã đúng) |
| `docs/14 §2` | `datasource_policy` cần restart | hot reload từ R15 (`update_groups(settings=)`); `telegram_workers`, `logging`, `database` vẫn restart |
| `docs/04` dòng ~67, ~105 | `datasource_policy` restart (trừ `max_series`); `logging.rotate` từ chối `daily` | policy nóng; validate nhận `size|daily|none` |
| `docs/14 §4`, `docs/12` dòng ~43 | schema version 1, chưa có migration | `SCHEMA_VERSION = 5`, `_MIGRATIONS` 3-5, bản cũ từ chối DB mới hơn |
| `docs/12` dòng ~52 | `endpoint_events` không bao giờ tự xoá | giữ 50 000 dòng mới nhất (`ENDPOINT_EVENTS_KEEP`) |
| `docs/14` "Supervisor và khoá" | cần 2 lần đọc liên tiếp mới dừng engine | project phải vắng/disabled liên tục >= 10 s (`STOP_CONFIRM_SECONDS`) |
| `docs/16 §4-5`, `docs/08` dòng ~136 | Telegram thử tối đa 3 lần rồi bỏ; queue RAM mất khi kill; ghi state trước rồi mới gửi (at-most-once) | retry tới hết TTL (backoff 5-60 s), outbox bền, flush notifier TRƯỚC persist (at-least-once), resume chunk |
| `memory/MEMORY.md` §1-3, 7 | `run.py`, `rulefmt.py`, `.deb tgalert`, "KHÔNG phải git repo", `~/.venvs/...` | legacy đã gỡ; repo là git; gói `.deb` chưa làm |
| `memory/ARCH.md` bản cũ | Python 3.8+; `control.kind` thiếu `db_vacuum/db_backup`; schema thiếu `outbox` | đã viết lại 2026-12-07 theo code |
| `memory/PLAN.md`, `CLI_DESIGN.md` (tên `tgalert`), `WEB_DESIGN.md`/`API.md` (`web-mockup/`) | kế hoạch/thiết kế gốc | CLI tên `alm`; thư mục `web-mockup/`, `review/` (OPUS_REPORT, `run_codex.sh`), `.snapshots/` KHÔNG có trong repo hiện tại |
| `memory/REVIEW.md` mục A-D | lỗi `run.py`/`web.py`/`.deb` | thuộc legacy; xem bảng "Trạng thái sau khi viết lại" trong file |
| `DEPLOY.md` | web `--port 8780` | mặc định của `alm web` là 8080 (DEPLOY đặt 8780 vì 8080 bị chiếm trên 248) |
Chưa soát: `docs/01-03, 05, 06, 09-11, 13, 15, 17-19` (tuân theo bộ test ví dụ nhưng không đối chiếu từng câu với vòng review 2026-12-07).
