# REVIEW — lịch sử review và lỗi còn mở

Trạng thái: `open` · `planned` (đã vào PLAN) · `fixed (ngày)` · `wontfix (lý do)`.

## Review 2026-12-05 (toàn bộ code, baseline test 65/65 pass)
Engine do model chính đọc trực tiếp `run.py`; web/store/projects/packaging do subagent review, model chính xác minh lại C1, C2, C4 trên code.

### A. Engine — có thể mất cảnh báo
| Mã | Vấn đề | Vị trí | Trạng thái |
|---|---|---|---|
| A1 | `requests.get(url)` gửi Telegram không timeout → worker treo, queue đầy, tin bị bỏ; GET với text trong URL; retry cả HTTP 400 | `send_request_with_retry` | planned GĐ1 |
| A2 | `write_db` ghi file state không atomic → JSON cụt → mọi loop fail, không có tin tự báo | `write_db` | planned GĐ2 (SQLite) |
| A3 | `BASELINE_DONE` ở RAM → sau mọi restart, sự cố xuất hiện lúc engine tắt bị `silenced` | `run_alertmanager` | planned GĐ1 |
| A4 | Series biến mất (exporter/node chết) → gửi RESOLVED "metric is no longer returned" → trông như đã hết lỗi | `process_absent_entries` | planned GĐ1, chờ chốt "No data" |
| A5 | Verify reset khi band đổi trước khi bắn → dao động 84↔86 (verify 5) không bao giờ báo | `update_db` | planned GĐ1, chờ chốt |
| A6 | Query HTTP 4xx (PromQL sai) chỉ ghi log → rule chết im lặng | `_fetch_all` | planned GĐ1 |
| A7 | `!=` giá trị không có trong warn/info = OK, hiện "Null" | `get_threshold_values` | planned: chỉ thêm lint WARNING (người dùng chốt giữ hành vi) |
| A8 | `active_per_group > 1` → cùng series (id không chứa endpoint) bị `main()` gọi nhiều lần/loop → verify đếm gấp đôi, tin trùng | `run_alertmanager` fetch_jobs | planned GĐ1 |

### B. Engine — trung bình/thấp (người dùng cho phép sửa)
- B1 html mode không escape `<`/`&` → Telegram 400, mất tin. B2 tin > 4096 ký tự (digest) bị từ chối. B3 heartbeat chỉ khớp đúng phút (lỡ khi interval ≥ 60), luôn "RUNNING" dù mọi datasource chết; không có dead-man. B4 supervisor không phát hiện engine treo (chỉ phát hiện thoát). B5 state ghi "announced" trước khi tin thật sự gửi. B6 Mongo URI không escape password (biến mất khi bỏ Mongo). B7 `maybe_send_healthcheck` nuốt mọi exception. → planned GĐ1/GĐ2.

### C. Web / bảo mật (làm cùng web mới, GĐ6)
| Mã | Vấn đề | Vị trí |
|---|---|---|
| C1 | `auth_required()` trả False khi đọc projects.yml lỗi → API mở không login (đã xác minh) | web.py:408-412 |
| C2 | Ghi YAML không lock, tên tmp cố định; Settings ghi đè cả `default` → mất silence/maintenance người khác vừa thêm (đã xác minh) | web.py:130-158, projects.py:73-78 |
| C3 | `/api/settings` trả raw YAML có bot token, Mongo password; `/api/rules` trả bot_id | web.py:976 |
| C4 | Path check `startswith(ROOT/config)` → sửa file project khác (đã xác minh) | web.py:72-76; projects.create copy_from |
| C5 | Không CSRF (`get_json(force=True)`), không check Host; deploy.sh không tạo login, chạy root + Werkzeug dev server | web.py, deploy.sh |
| C6 | Session không thu hồi khi đổi pass/xoá user; khoá login theo IP sai sau Nginx; `login_fails` không giới hạn | web.py:395-454 |
| C7 | MongoClient mới mỗi request | store.py:40-45 |
| C8 | Thấp: overview đếm silence lẫn project (global), 404/405 thành 500, `/api/stats?days=` không giới hạn, test lab jobs không dọn + stderr deadlock, file rule mới thêm vào config_files trước khi tạo | web.py |

### D. Đóng gói / quy trình (làm sau cùng)
- D1 `.gitignore` không loại `config/*/main.yml` trong khi `git.sh` làm `git add .` + `push --force` → token lên git.
- D2 `.deb` chỉ có wheel cp310 → Ubuntu 24.04 fail; postinst fail giữa chừng để service dừng; `abort-upgrade` không bật lại.
- D3 deploy.sh `update` ghi lại unit từ env mặc định (mất WEB_HOST đã chọn).
- D4 release.sh không xoá stage tmp, tar thiếu `COPYFILE_DISABLE=1`; build_deb dùng lại wheel cũ.
- D6 Kiểm tra release.sh / build_deb.py không đóng kèm `memory/` và `CLAUDE.md` (thêm 2026-12-05, chưa kiểm).
- D5 postinst in password admin ra stdout (vào apt term.log); `admin-password.txt` không xoá.

### Điểm tốt (giữ nguyên)
Hot reload từ chối config lỗi; failover trong loop; digest/flapping/pairing; YAML ghi atomic + 20 backup; xoá project vào `.trash`; deb chạy user riêng + hardening; event store có trim.


## Trạng thái các lỗi review 2026-12-05 sau khi viết lại `alm/` (cập nhật 2026-12-05)
A1 timeout Telegram → fixed (channels/telegram.py POST timeout 5/10, 400 không retry) · A2 state atomic → fixed (SQLite WAL, 1 transaction/loop) · A3 baseline sau restart → fixed (bảng `baseline`, test `Cold`) · A4 absent→Resolved → fixed (on_absent nodata mặc định) · A5 verify reset khi đổi band → fixed (pending đếm bất kỳ band xấu) · A6 query bị từ chối → fixed (event rule_error + health RULE_QUERY_FAILING) · A7 `!=` → removed (states không khớp = OK; lint) · A8 active_per_group>1 → fixed (mỗi group 1 leader, 1 lần đánh giá).
B1–B7: html escape/split/heartbeat/digest/Mongo gone → fixed trong notify/engine; B4 supervisor phát hiện treo → SERVICE agent (supervisor.py).
C1–C8, D1–D5: giao cho WEB agent / bước đóng gói (chưa xong).

## Opus verification round 1 (2026-12-05) — review/OPUS_REPORT_1.md — ALL FIXED same day (401 tests pass on Mac + lab py3.10)
V1 failover inside fetch_all bypassed grace → fixed (engine re-checks `ds.in_grace` after fetch) · V2/V3 flap: owed Resolved forgotten / second alert without Resolved → fixed (carry_resolved; flush before reopen; randomized invariant test 4000 seqs) · V4 messages lost on 3 s outage (B5) → fixed (retry with backoff until TTL; persistent `outbox` table; notifier flush BEFORE state persist = at-least-once) · V5 clock backwards freezes → fixed (reschedule) · V6 max_series truncation → false No data → fixed (absence ignored when answer incomplete) · V7 cephadm leader failing canary → fixed (`ds.data_ok`) · V8 receiver-level token/proxy password visible → fixed (_mask_secrets) · V9 log regex ReDoS → fixed (no quantified groups/backrefs, ≤64 chars) · V10 disabled rule / groups regex change left entries firing → fixed (silent prune) · V11 DB lock aborted tick; web vacuum wrote DB → fixed (tolerant tick; vacuum via engine control) · V12 healthcheck exact minute (B3) → fixed (1 h catch-up window) · V13 logout didn't revoke → fixed (server-side revoked sid, in memory) · V14 skey cache 1.2 GB → cap 250k · V15 throttle never forgets → fixed · V16 ARCH rule 9 vs code → ARCH aligned. NITs: pymongo removed, URI-quote ro path. Telegram 4096 counted in UTF-16 units → fixed.
Also found by the lab e2e run (not by unit tests): `alm web` crashed at start (UnboundLocalError from my web.log patch) → fixed + `MainEntry` tests.
