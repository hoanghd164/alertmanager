# REVIEW — lịch sử review và lỗi còn mở

Trạng thái: `open` · `planned` (đã vào PLAN) · `fixed (ngày)` · `wontfix (lý do)`.

> **Cách đọc file này (cập nhật 2026-12-07).** File là NHẬT KÝ theo thời gian, đọc từ trên xuống: (1) review 2026-12-05 của engine legacy `run.py` (mã A-D, đa số đã "fixed" khi viết lại thành `alm/`);
> (2) vòng Opus verify 2026-12-05 (mã V1-V16, đã sửa cùng ngày); (3) review A->Z 2026-12-07 (mã R1-R38) + các vòng 2-5 (H*, K*, M*, N*) + chốt (P*), tất cả đã sửa (811 test pass, 2026-12-07).
> Mã trong test: `tests/test_fix*.py` (A-G = R1-R38; H1-H6 = vòng 2; K1-K5 = vòng 3; M1-M3 = vòng 4; N1 = vòng 5; P1 = chốt). **Hiện KHÔNG còn mục `open` nào**; việc còn lại là các hạn chế đã biết (mục "Đã biết còn lại" và "Chốt") và
> phần chưa kiểm chứng (Telegram/Prometheus thật, deploy 248 bản mới, UI trên trình duyệt thật ngoài smoke headless). Cách chạy review, quyết định, sự cố và "Known doc drift": xem `HISTORY.md`.
> Mô tả hành vi hiện tại: `ARCH.md`, `LOGIC.md` (khi mô tả cũ ở đây mâu thuẫn, ARCH/LOGIC/code thắng; vd. mục A-D nói tới `run.py`, `web.py`, `.deb` không còn trong repo).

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

## Review 2026-12-07 (6 agent đọc code A->Z, CHƯA SỬA, chờ user chọn) — nguồn: báo cáo agent, tôi chỉ tự kiểm lại 3 mục đánh dấu (✔)

### Cao / nên sửa trước
- R1 ✔ `service.db_prune_history(before="30d")` dùng parse_when => cutoff ở TƯƠNG LAI, `--yes` xoá hết endpoint history (service.py:2198).
- R2 ✔ `parse_when` ISO bỏ "Z" => lệch múi giờ (silence/maintenance/prune lệch giờ) (service.py:281).
- R3 ✔ `config._find_rule` bỏ qua file rule dạng list => web/CLI không sửa/tắt/xoá được rule trong file đó (config.py:1818).
- R4 `default:` có section rỗng (`database:`/`msg:`...) => AttributeError hoặc settings None, engine crash (config.py:1328,1157).
- R5 `_transaction` chỉ so lỗi load, bỏ lint khi project đang hỏng => ghi được rule notify sai (config.py:1759).
- R6 Không có single-instance guard cho engine (flock) => 2 engine = tin trùng (runtime.py:78).
- R7 Flap counter không decay: 3 sự cố cách nhau hàng giờ bị "Flapping muted" + mute 30 phút (statemachine.py:275-284).
- R8 Silence/pause nuốt alert vĩnh viễn: announced=False, hết silence/resume không báo lại nếu band không đổi (engine.py:602, đã ghi docs/07 §11).
- R9 Gửi tin nhiều chunk: lỗi ở chunk k => retry gửi lại từ chunk 1 (trùng) hoặc mất phần còn lại (notify.py:432-458).
- R10 Shutdown/restart: lỗi tạm thời khi stop() => item bị drop + xoá khỏi outbox (notify.py:454,466).
- R11 Telegram HTTP 200 body không phải JSON (proxy/captive portal) bị coi là gửi thành công (telegram.py:164).
- R12 queue_max đầy => drop tin MỚI (kể cả Resolved/critical) trước khi ghi outbox (notify.py:320).
- R13 Lost update: notify_save/group_save/endpoint_*/maintenance đọc ngoài lock; web+CLI cùng sửa => mất thay đổi; `rule edit` $EDITOR ghi đè không version check (service.py:1165-1578).

### Trung bình
- R14 reload_if_changed half-applied config, sig cập nhật trước _apply_project, không retry (engine.py:143-166).
- R15 datasource_policy không áp dụng khi hot reload (engine.py:89, datasource.py:566).
- R16 maintenance_until: config vs control không nhất quán qua restart (datasource.py:589-626).
- R17 Failover latency bỏ sót ứng viên nhanh hơn (datasource.py:299, _pick 196).
- R18 Fetch thật lỗi liên tục nhưng probe `query=1` ok => leader không bị loại (datasource.py:970).
- R19 control rows cũ chạy lại sau restart (state_reset...), pause không persist (db.py:320).
- R20 Dùng wall clock cho khoảng thời gian (NTP lùi => engine/probe đứng) (datasource.py:753, engine.py:725).
- R21 Supervisor load lại toàn bộ config mỗi giây mỗi project (supervisor.py:72-86); hung-check dùng heartbeat cũ (127-130).
- R22 Standby flap gửi "standby down" mỗi ~45s, không rate limit (datasource.py:834).
- R23 Projects.yml rỗng/hỏng 1 lần => supervisor SIGTERM tất cả engine; `enabled:"false"` coi là true (projects.py:100).
- R24 write_rule(file=...) ghi vào file không bao giờ được load (config.py:1859).
- R25 atomic_write đổi mode về 0600 => engine user khác không đọc được (util.py:97).
- R26 FAR_FUTURE (`maintenance: true`) làm EndpointSpec.to_dict crash ở TZ dương (config.py:48,819).
- R27 Lint thiếu: notify per-severity không có default; match_on ∩ drop_labels; parent disabled/groups lệch; severity ngược thứ tự (config.py:1515-1567).
- R28 NaN/inf qua _num/_validate_settings rồi nổ ở chỗ khác; channel không hashable crash (config.py).
- R29 Login throttle khoá theo user không theo IP => khoá admin từ xa (auth.py, service.py:1950).
- R30 `/api/rules/import` mỗi rule một backup+reload => đè hết 20 backup, 500 rule = 500 reload (service.py:718).
- R31 `rule set/edit/copy` ghim toàn bộ default vào YAML; `_parse_pairs` YAML 1.1 (10:30->630, off->False); `config unset` key lạ tạo null; `rule set levels.X` không dùng được (cli_write.py).
- R32 Xoá/đổi tên group không báo rule `groups:` đang trỏ tới (service.py:1165,1204).
- R33 notify rename receiver luôn bị từ chối vì users có group:* (service.py:1493).
- R34 `/api/config/check?network=1` viewer kích hoạt probe ra ngoài; bool() trên JSON ("false" thành True); 500 thay vì 400 ở vài input sai kiểu; send-test/notify-test không audit.

### Thấp
- R35 digest header dùng dữ liệu item đầu (Resolved digest mất Duration); token bucket cho burst 20; send_test bỏ qua pacing/_busy; filter scrub token chỉ gắn 3 logger; retry_after 429 cuối bị bỏ; 407/408 không retry; 400 parse entities không fallback plain.
- R36 group down lúc startup không báo; grace lệch 1 vòng; db.init không có migration; endpoint_events không prune tự động; COUNT(*) mỗi loop.
- R37 coverage heuristic `_parent_rules` khớp sai (job `node` ~ `node-exporter`, `"up" in r.id` khớp `backup`); state reset dry-run không validate rule; rename rule không cảnh báo silence; `--project-dir` trùng basename dùng chung DB; settings_save `has_masked` quá rộng.
- R38 .web_secret rỗng sau crash làm web không lên; REVOKED trong RAM (V13); Logs live tail bỏ dòng cùng giây, rows không giới hạn; import rule không hiện lỗi chi tiết; lộ "account is locked" khi mật khẩu đúng.
- Sạch (đã kiểm): XSS/innerHTML, CSRF, path traversal tên project/log source, token không lộ ra viewer, path config_files, dep-cycle.

### Kết quả sửa (cập nhật 2026-12-07 đêm): đã sửa R1-R38 + các lỗi vòng 2-5
- Vòng 1 (R1-R38): 6 agent sửa theo nhóm file. Vòng 2 review: ~50 mục (supervisor giết engine khi config lỗi, fetch_fail_n làm leader flap, ident DB lệch, _quote_unsafe phá `off/no`, ReDoS log search, lock admin từ xa...) -> đã sửa.
- Vòng 3: reload datasource atomic, `ok is False` không còn im lặng, backup secret 0600, notify_plain round-trip, merge-key YAML, project ma khi gõ sai -p, mask diff secret, byte-preservation (CRLF/BOM/indent), comment theo item -> đã sửa.
- Vòng 4: copy-from neutralise sai chỗ (default.database.path), rule_errors theo (rule,group), UNKNOWN heartbeat không kill, delete_rule báo thành công giả, làm rỗng list, symlink, editor mất route severity, has_masked với list, _PATH_RE phá URL -> đã sửa.
- Vòng 5: _db_owner fail-open (giữ DB cũ), _sample_indent bare-list, editor notify `warning`, trailing newline khi xoá rule cuối, create notes, mkdir nguyên tử, snapshot datasource -> đã sửa. 795 test pass (Mac, py3.12).
- Đã biết còn lại (chấp nhận, ghi docs/04 + docs/14): anchor không dùng và trailing spaces bị bỏ khi ghi lại; file trộn nhiều kiểu thụt lề bị chuẩn hoá; merge-key không xoá được khoá thừa kế; `job:node@host` có thể bị che nhầm với viewer; live tail log so sánh theo `ts` giây (DST); K19 fallback (rule enable khi main.yml hỏng) chưa làm; `notify show` pagination none.
- SỰ CỐ: alm/supervisor.py bị agent làm rỗng rồi dựng lại từ bản đọc trước đó (306 dòng, đối chiếu docs/tests OK, 795 test pass) — nếu có git/Dropbox history thì so lại.

### Chốt (2026-12-07, khuya): vòng 6 + dọn nốt hạn chế đã biết
- Review N1-N7: 1 medium (editor web collapse notify map -> string làm mất merge rule_defaults) + vài low -> đã sửa (P1-P2). Fuzz writer: comment cuối file giữ đúng chỗ (P3), repair rule khi main.yml hỏng (P4), bare cred chỉ che dưới key kiểu endpoint/proxy (P5), live tail DST (P6), merge-key override null + warning (P7).
- Không làm: P8 (file trộn nhiều kiểu thụt lề: ghi docs/04). Còn biết: anchor không dùng và trailing spaces bị bỏ khi ghi lại; `note: |` có thể thành `|-` ở rule cuối không có newline (dữ liệu tương đương).
- 811 test pass; smoke Chrome headless 10 trang console: 0 lỗi JS.

## 2026-12-09 review A-Z (4 independent reviewers + lab 248)
Open, NOT fixed (decide later): parse_rule is not strict (enable:"no", for:true, max_series:1.5, bad:"0", depends_on:"abc" are coerced; ID_RE only in _check_rule_dict); /api/ext responses show the Prometheus endpoint address; import cannot restore external/ (shared/) files, only reports them; import_files commit then remove is not atomic and the engine does not take the project flock; login IP lock is shared behind a reverse proxy without trust_proxy; sessions have no absolute lifetime; supervisor hung-engine threshold max(120s, 5*interval) can kill a legitimately long tick; _alert_reset drops an owed Resolved; deleting a project leaves db/<name>.sqlite (re-creating the name inherits state).

### Still open after the 2026-12-09 session (all low unless noted)
- Rules deleted from rules/*.yml: db/<name>.sqlite stays after project delete (re-creating the same name inherits state).
- Login IP lock shared behind a reverse proxy without trust_proxy; sessions have no absolute lifetime.
- import cannot restore external/ (shared/) files (reported as skipped); import_files commit-then-remove is not atomic and the engine does not take the project flock.
- /api/ext responses show internal Prometheus addresses (by design for alm-query).
- A critical can wait behind an older reminder of the same rule+chat (ordering rule), up to the backoff.
- Forward wall-clock step >120 s at boot can make the supervisor restart a healthy engine once (heartbeat uses wall time).
- VACUUM may hold the write lock longer than busy_timeout on a big DB.
- .web_secret lives next to the default project's DB (changing default project logs everyone out).
- Acknowledge feature for alerts: offered, user has not decided.
- Not browser-tested: Telegram real, Prometheus real, nginx/HTTPS, the 16-group real data volume.
