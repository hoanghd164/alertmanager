# PLAN — bảng trạng thái + lộ trình (cập nhật 2026-12-07; lộ trình gốc lập 2026-12-05)

Thứ tự ưu tiên (người dùng chốt 2026-12-05): ổn định + performance → storage → mô hình gửi tin → CLI → web mới → đóng gói.

## A. Trạng thái hiện tại (2026-12-07)
**Test**: 811 test pass trên Mac (venv `~/.venvs/alertmanager-demo`, Python 3.12): `~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests` (~70 s). Chạy bằng python hệ thống không có flask/pyyaml/... sẽ lỗi hàng loạt (không phải bug). Lần cuối chạy trên lab 248 (py3.10) là 405/407 test ở 2026-12-05 — CHƯA chạy lại bản 811 trên 248. `bench/e2e_lab.py` 21/21 ở 2026-12-05.
**Git**: repo `/Users/hoanghd3/Library/CloudStorage/Dropbox/infra/alertmanager`, remote `origin` = `https://github.com/hoanghd164/alertmanager.git`, working tree sạch tại thời điểm viết (HEAD `7d1446c`). Chưa xác nhận bằng chứng đã `git push`; trạng thái push là việc của người dùng (xem C).

### A.1 ĐÃ XONG (code + test + docs)
- Engine mới `alm/` (thay Alertmanager của Prometheus; chỉ format rule v2): state machine (`statemachine.py`), engine loop (`engine.py`), SQLite WAL schema v4 (`db.py`, migration list, `outbox.sent_parts`), datasource leader election (health + latency + canary, sticky, anti-flap, history vĩnh viễn), notify model (bot/receiver/group/contact, Telegram, digest, pacing/queue, flapping), silences, inhibit `depends_on` + `match_on`, No data (`on_absent`, `expire`), hysteresis, baseline lưu DB, `engine.lock` (exit 75), supervisor (backoff, heartbeat), `service.py`, `cli.py` + `cli_write.py` (đọc + ghi đủ ngang web), web console Flask + JS (12 trang, EN/VI, theme sáng/tối, auth scrypt + CSRF + throttle + audit).
- Tối ưu theo benchmark (lab 248: 50k series/loop ≈ 2.0 s; 200k series, 20 group, 200 rule ≈ 9.9 s/loop, RSS 284 MB); web cache snapshot theo fingerprint + single-flight + `alerts()` phân trang.
- Review A→Z: 5 vòng, 38+ mục R1–R38 đã sửa hết (chi tiết `REVIEW.md`); Codex review 7 vòng (2026-12-05) 0 finding cuối.
- Gần đây (2026-12-06/07): nút `?` + dòng key YAML (Settings/Rule/Notify/Endpoints); ô **Look up a host** (`/api/targets/host`); **Send test** cho rule (`service.rule_send_test`, `POST /api/rules/<id>/send-test`, `alm rule send-test`, kind alert|resolved, preview); `/api/rules/import` với code invalid/conflict; xoá/đổi tên group có `force`/`dry` + 409 liệt kê rule; `/api/logs` substring `q`, cursor `after`, `meta=1`; viewer redaction; `/api/config/check` network chỉ admin; JSON strict (NaN/Infinity -> 400, bool thật, list thật, `until` trong tương lai ≤10 năm); favicon; padding đáy 220px; Contacts trong tin chỉ in tên; `docs/19-huong-dan-theo-viec.md` (18 bài).
- Triển khai thử trên lab 248 (2026-12-05) bằng `DEPLOY.md` (supervisor + web port 8780, runuser, proxy Telegram); `alm web` báo lỗi bind rõ ràng.

### A.2 ĐÃ KIỂM CHỨNG vs CHƯA KIỂM CHỨNG
| Mục | Trạng thái |
|---|---|
| Logic engine / state machine / config / service / CLI / web API | KIỂM CHỨNG bằng 811 test (fake Prometheus + fake Telegram, đồng hồ giả) |
| Web UI trong trình duyệt | CHỈ smoke headless Chrome (10 trang, 0 lỗi JS) + kiểm cú pháp; CHƯA có người mở bằng trình duyệt thật (help `?`, send-test, host lookup, coverage "unknown", dialog Force của group, sửa silence) |
| **Telegram THẬT** (gửi tin, getMe, proxy, rate limit 429, topic) | CHƯA kiểm chứng với bản mới: test chỉ dùng `tests/fake_telegram.py`; 2026-10-07 engine cũ đã gửi thật, engine `alm/` mới thì chưa ghi nhận |
| **Prometheus THẬT** (query, canary, `/api/v1/targets`, 3 replica/cluster) | CHƯA kiểm chứng: chỉ `tests/fake_prometheus.py` + bench giả |
| Bản mã mới nhất (811 test) trên lab 248 | CHƯA triển khai: 248 đang chạy bản cũ hơn (≈ 2026-12-05); cần pull + restart (xem C) |
| Quy trình đổi/xoá user `admin` mặc định (`alm user add` rồi `alm user del admin`) | chưa kiểm chứng (ghi trong docs/11) |
| Reverse proxy nginx ví dụ (docs/11 §7) | chưa kiểm chứng |
| Đóng gói `.deb` | KHÔNG làm (người dùng 2026-12-05: để sau); `packaging/` giữ bản cũ |

## B. Lộ trình gốc (GĐ) — trạng thái hiện tại
| GĐ | Nội dung | Trạng thái |
|---|---|---|
| 0 | Benchmark: mock 10–20 group × 3 endpoint, 60–200 rule, 50k–200k series (10 cluster Ceph × 40 node, node_exporter + ceph exporter). Đo loop time, CPU, RSS, request/loop | XONG (2026-12-05, số ở A.1; `bench/`) |
| 1 | Ổn định engine: A1, A3, A4, A5, A6, A7 (lint warning), A8, B1–B5, B7. Mỗi mục 1+ test case | XONG |
| 2 | SQLite (WAL): bảng alert_state (1 dòng/series, chỉ ghi dòng đổi), events, datasource_health, meta, users, control. Bỏ Mongo + JSON | XONG (schema v4; không còn `migrate`) |
| 3 | Performance: requests.Session/endpoint (keep-alive), rule chỉ chạy group khớp (`groups:` regex), chu kỳ riêng (`every: 5m`), `max_series`/query, pacing Telegram theo chat (≈20 tin/phút/group) | XONG; `/metrics` của engine: chưa làm (health/metrics chỉ qua `alm status|health --json`) |
| 4 | Notify model: `notify.yml` channels / receivers / groups; rule `notify: name` hoặc theo severity; Resolved gửi đúng nơi đã nhận alert | XONG (chỉ Telegram; type khác báo "not implemented yet" ở lint) |
| 5 | CLI `alm` (đổi tên từ `tgalert`) | XONG, kể cả lệnh ghi (xem `CLI_DESIGN.md` §0) |
| 6 | Web mới: sidebar navy + drawer, theme CSS vars, JS thuần (không còn Alpine), login admin/admin + bắt đổi, sửa C1–C8 | XONG (xem `WEB_DESIGN.md`) |
| 7 | Đóng gói D1–D5, docs cập nhật toàn bộ | docs XONG (`docs/01..19`); `.deb` CHƯA (hoãn) |

## C. BƯỚC TIẾP THEO (cho người dùng / trợ lý)
1. **Push**: `git push origin <branch>` hoặc chạy `./git.sh` (script tự phát hiện nhánh main/master, commit kiểu "<host>, <giờ> <ngày> by <user>" rồi push). Kiểm `git status` sạch, không có file chứa secret.
2. **Lab 248**: `git pull` trong thư mục cài (xem `DEPLOY.md`, mã ở `/opt/alm-test/src` hoặc `$ALM_HOME/app`), chạy `alm config check`, rồi `systemctl restart alm-supervisor alm-web` (hai service; nhớ web port 8780). Xem kỹ `alm/supervisor.py` sau pull (từng bị agent làm rỗng bằng cách ghi file qua shell, đã dựng lại, có test).
3. **Chạy với `msg.send_msg: false`** vài ngày (engine vẫn đánh giá và log mọi quyết định, không gửi): `alm config set msg.send_msg=false`; xem `alm watch`, `alm alert list`, `alm logs -f`.
4. **So sánh kỳ vọng vs thực tế**: danh sách tin lẽ ra phải gửi (từ rule/Prometheus thật) so với tin engine ghi nhận (`alm watch --kind alert`, events trong DB); chú ý No data giả sau khi đổi endpoint, series trùng do `drop_labels`, `depends_on` giữ tin con.
5. Dùng **Send test** (web hoặc `alm rule send-test ID --to <receiver> --preview` rồi bỏ `--preview`) và `alm notify test` để xác minh bot/chat/topic/proxy THẬT trước khi bật.
6. **Bật gửi**: `alm config set msg.send_msg=true`; theo dõi `health` (TG_SEND_FAILING, TG_QUEUE_BACKLOG) vài ngày; chỉ chạy MỘT engine cho mỗi project (không chạy song song với engine cũ -> tin trùng).
7. Người dùng mở UI trên trình duyệt thật theo checklist ở A.2; báo lỗi nhìn thấy.
8. Dọn thư mục tạm lab/Mac nếu còn: `/tmp/alm-review`, `/tmp/alm-venv`, `~/alm-review-dry`, `/opt/alm-test` (chỉ khi người dùng cho phép xoá).

## D. Backlog (ý tưởng, chưa làm, chưa chốt)
- Tra cứu theo **tên metric** (tìm rule/alert dùng metric X; hiện `rule find` chỉ tìm id/title/query/label).
- **Ảnh chụp màn hình** cho `docs/19` (hướng dẫn theo việc).
- Send-test cho **Reminder** và **No data** (hiện chỉ `alert|resolved`).
- `/metrics` của engine + textfile exporter; ack từ Telegram; template tin theo kênh; lịch trực; gom cảnh báo theo cluster; kênh ngoài Telegram (Slack...).
- **Xoay token Telegram** nếu BẤT KỲ bot token thật nào từng nằm trong repo công khai (remote là GitHub): revoke/tạo mới qua BotFather và dọn lịch sử. `.gitignore` chặn `config/`, `db/`, `log/`, `.web_secret`. Kiểm 2026-12-07 trên 25 commit hiện có: `git log -p --all | grep -E '[0-9]{8,}:AA[A-Za-z0-9_-]{20,}'` chỉ ra 3 token GIẢ của mock-up cũ (`100000000x:AAFAKE...`, đã bị xoá cùng `web-mockup/`); không thấy token thật theo mẫu này, nhưng lịch sử của engine cũ (trước commit đầu của repo này, nếu có ở remote khác `PrometheusAlertManager`) CHƯA kiểm — người dùng nên tự rà và xoay token cho chắc.
- **Dọn ghi chú engine cũ**: `memory/MEMORY.md` mục 1–8 (journal cũ) còn mô tả `run.py/web.py/rulefmt.py/store.py/projects.py/demo/deploy.sh/packaging/tgalert` của engine cũ và đường dẫn GitHub `hoanghd164/PrometheusAlertManager`; các file đó KHÔNG còn trong repo hiện tại (đã xác nhận `ls`; không có `packaging/`, `demo/`, `run.py`) -> giữ làm lịch sử nhưng không dùng làm hướng dẫn.
- a11y cho drawer/modal, trang Projects/Users riêng trên web, editor YAML thô cho Settings.

## E. Rủi ro đang mở
- Telegram/Prometheus thật chưa kiểm chứng với code mới (xem A.2): hành vi 429, topic, proxy, `/api/v1/targets` của thực tế có thể khác fake.
- Hai engine cùng project -> gửi trùng; `engine.lock` chặn cùng máy, nhưng khác máy/DB thì không.
- Cấu hình proxy phía trước web mà quên `trust_proxy` -> mọi người cùng một IP trong throttle; bật `trust_proxy` mà bind ra ngoài 127.0.0.1 -> giả `X-Forwarded-For`.
- Throttle/REVOKED nằm trong RAM (restart web mất; `alm user unlock` không mở khoá tiến trình web).
- Lab 248 là máy chung (OpenStack + dự án khác): chỉ chạy trong `/opt/alm-test`, container `alm-test-*`; số benchmark có nhiễu.
- Không bao giờ đưa `config/` thật, `db/`, `log/` vào git; `tar` từ Mac cần `COPYFILE_DISABLE=1` (file `._*` làm hỏng deploy).

## F. Lộ trình gốc — các lượt thiết kế (lịch sử, đã chốt hết; giữ để biết LÝ DO)

## Câu hỏi chờ người dùng chốt (1, 2, 3 đã chốt ở Lượt 4 — xem dưới)
1. Bỏ hẳn MongoDB, chỉ SQLite? (đề xuất: có)
2. A4: series biến mất → tin "No data ⚠️" (giữ alert mở, có giá trị cuối) thay vì Resolved; tuỳ chọn per-rule `on_absent: nodata|resolve` (đề xuất mặc định nodata) — đã giải thích lại 2026-12-05, chờ chốt
3. A5: verify đếm "liên tục xấu" bất kể band? (đề xuất: có)
4. notify.yml ở YAML (đề xuất) hay SQLite; user ở SQLite
5. admin/admin mặc định + bắt đổi mật khẩu lần đầu? (đề xuất: có)
6. Tính năng mới (notify theo tên, `groups`, `every`) chỉ thêm cho format v2 + công cụ chuyển format cũ → v2? (đã giải thích 2026-12-05, chờ chốt)
7. Quy mô: đã có (10 Ceph × 40 node, 3 Prometheus/cluster) — cần thêm số rule dự kiến nếu có

## Đã trả lời/chốt thêm 2026-12-05 (lượt 2)
- Người dùng **viết lại toàn bộ rule bằng v2**, không dùng format cũ → tính năng mới chỉ làm cho v2; format cũ giữ để tương thích, không phát triển thêm (cân nhắc bỏ hẳn sau khi rule prod đã chuyển).
- Benchmark: tối ưu tới giới hạn hợp lý; nếu vẫn không đạt thì DỪNG, báo số đo + nguyên nhân (giới hạn Python/OS) để người dùng tự điều chỉnh. Mọi tham số hiệu năng phải chỉnh được (workers, pool, shard…).
- Hướng tối ưu được phép: cache RAM (hash id theo label-set, kết quả parse), JSON parser nhanh (orjson nếu có, fallback json), keep-alive, chia shard nhiều process theo group để dùng nhiều core (GIL), tuning ulimit/TCP nếu đo thấy cần.
- Đề xuất cải tiến cú pháp rule v2 (chờ chốt): `id:` ổn định (đổi title không mất state), `for: 2m` (thời gian thay cho số loop), `resolve_below`/hysteresis, `runbook:` link, template `{{ labels.x }}`, defaults theo file (notify/groups dùng chung), `on_absent`.
- Reset state: thay `database.reset_on_start` (dễ quên tắt) bằng lệnh CLI `tgalert state reset [--rule] --yes`; giữ key config cho tương thích.
- A4 kèm inhibit: rule `up == 0` của node chặn các tin No data của node đó → 1 tin "node down" thay vì nhiều tin.

## Lượt 3 (2026-12-05) — thiết kế đề xuất, chờ chốt
- Hysteresis giữ multi-level: `levels: {75,85,90}` + `hysteresis: 3` → rời band X khi < X-3 (Resolved khi < 72); `resolve_below` chỉ là override cho mức thấp nhất.
- Chống spam node chết (ý người dùng): rule con khai báo `depends_on` — tham chiếu rule khác theo `id` (vd `target-down`) hoặc query inline, + `match_on: [hostname]` (label chung; instance của node_exporter vs ceph exporter khác port → cần label chung / label_replace). Khi guard đang mở cho target đó: rule con không alert / không No data / không Resolved; khi target sống lại → đánh giá lại bình thường (còn xấu thì báo mới). Thêm digest theo group: nhiều node down cùng loop → 1 tin. Group mất hết Prometheus → 1 tin datasource down, không đánh giá rule của group.
- `up` có sẵn cho mọi target Prometheus scrape (tự sinh), KHÔNG có với pushgateway/federation/remote-write/recording rule → vì vậy guard là query tuỳ ý, không cứng `up`.
- Entry No data mồ côi: `nodata_expire` (đề xuất 24h) → tự đóng kèm 1 tin "Closed: no data for 24h" (hoặc im lặng, tuỳ chọn); CLI `tgalert state orphans` (liệt kê) + `tgalert state prune --older 24h --yes`. Đã có sẵn: prune entry của rule/group bị xoá khỏi config khi start/reload.

## Lượt 4 (2026-12-05) — ĐÃ CHỐT
- Bỏ MongoDB (chỉ SQLite) ✔ · A4 "No data" (alert vẫn mở) ✔ · A5 verify đếm "liên tục xấu" ✔.
- `depends_on: <id rule cha>` ✔ (rule cha = rule bình thường kiểm trạng thái target, query tuỳ ý; nhiều rule cha khác nhau cho các loại target; cho phép list) + `match_on`.
- Baseline (A3) định nghĩa lại: dấu "đã đánh giá lần đầu" lưu trong DB theo (rule id, group). Restart giữ dấu → sự cố mới báo bình thường. Rule bị xoá → xoá luôn dấu → thêm lại = lần đầu → điều kiện xấu sẵn ghi nhận im lặng (người dùng muốn vậy).
- `flapping.window_seconds` (10 phút) đã chỉnh tay được trong main.yml; thêm override theo rule.
- `nodata_expire`: mặc định ở main.yml + override theo rule (tự dọn theo thời gian) + CLI orphans/prune (dọn tay).
- Hết `nodata_expire` → **đóng im lặng** (chốt, đỡ spam), thời gian chỉnh được (main.yml + per rule).
- Hysteresis **CHỐT**: luôn bật khi khai (không phụ thuộc số lần flap), chỉ ảnh hưởng chiều đi xuống (rời band X khi < X−h, Resolved khi < mức thấp nhất − h); chiều đi lên báo đúng từng mức; mặc định `hysteresis: 0` = hành vi hiện tại; `resolve_below` = override mức thấp nhất. Khác flapping (đếm reopen sau Resolved).

**Toàn bộ phương án đã chốt (2026-12-05). Người dùng: "note lại trước, từ từ làm" → CHƯA code; chat sau bắt đầu GĐ0 (benchmark) rồi GĐ1 khi người dùng bảo làm.**

## Lượt 5 (2026-12-05) — endpoint selection, tên CLI (chờ chốt)
- Tên CLI: `tgalert` = "Telegram alert" (tên gói .deb). Đề xuất ngắn: `tga` / `alx` (trung lập, hợp khi có nhiều kênh) — chờ người dùng chọn. Tránh `am` (trùng amtool).
- Chọn endpoint HIỆN TẠI (endpoint_candidates): không cooldown → priority cao → last_ok mới nhất → thứ tự config. KHÔNG dùng latency. Priority bằng nhau = dính (sticky) endpoint đang chạy. Priority khác nhau = fail-back NGAY khi hết cooldown, không probe trước → endpoint ưu tiên chập chờn sẽ gây đổi qua lại mỗi `cooldown_seconds` (mỗi lần tốn 1 query timeout, failover trong loop nên không mất data).
- Đề xuất chống flap: probe nhẹ standby (`/-/ready`) mỗi N loop; fail-back chỉ khi endpoint ưu tiên OK liên tiếp `failback_after` lần (vd 3) + giữ active tối thiểu `min_active_seconds`; latency chỉ để hiển thị/cảnh báo, không dùng để chọn.
- Đổi endpoint cùng group: id alert không chứa endpoint → state giữ nguyên, không mồ côi, không spam — ĐIỀU KIỆN: label khác nhau giữa replica (prometheus, prometheus_replica, __replica__, external_labels khác) phải nằm trong drop_labels. Rủi ro: replica mới restart thiếu data → series vắng → No data giả. Đề xuất: `failover_grace_loops` (không đếm absent/No data N loop sau khi đổi endpoint); `endpoint check` so label set + head series giữa các replica, cảnh báo label khác nhau / replica thiếu series (<80% peer) → coi là not-ready.

## Gợi ý thêm (chưa chốt)
Inhibit (group/host chết chặn cảnh báo con), ack từ Telegram, template tin theo kênh, gom cảnh báo theo cluster, lịch trực (giờ hành chính/ngoài giờ).

## Lượt 6 (2026-12-05) — CHỐT
- Tên CLI: **`alm`** (alertmanager). CLI_DESIGN.md đã đổi tên.
- Đồng ý `failback_after`, `min_active_seconds`, `failover_grace_loops`.
- Chọn endpoint kiểu "bầu leader" (như etcd) theo sức khoẻ + latency, setting override được trong `datasource_policy` (mặc định + per group):
  - Probe nhẹ MỌI endpoint mỗi `probe_interval` (`/-/ready` + latency + **canary queries**).
  - **Canary** = query khai theo group, phải trả về > 0 series (vd `count(ceph_health_status)`). Endpoint up nhưng canary rỗng = `no-data` → không được chọn. Lý do: cephadm/ceph orch có 3 Prometheus nhưng tại 1 thời điểm chỉ 1 con có metric ceph (theo mgr active), con khác vẫn up.
  - Trạng thái endpoint: down / probation / eligible / leader / no-data / flapping.
  - Leader **dính** (endpoint lên trước và ổn định giữ luôn). Đổi khi: down `unhealthy_after` probe; no-data `nodata_after` probe; tỉ lệ lỗi trong window > ngưỡng (chập chờn); latency kém hơn ứng viên tốt nhất theo `latency_ratio` (×2) VÀ `latency_min_diff_ms` (200) liên tục `latency_for` (5m). Ứng viên phải OK liên tiếp `promote_after` lần trong ≥ `promote_min_seconds`. Giữ leader tối thiểu `min_active_seconds`. `priority` thủ công vẫn còn (ghi đè).
  - Không endpoint nào đạt canary → chọn endpoint đạt nhiều canary nhất + health `DS_DATA_MISSING`.
- Đổi endpoint → **gửi tin NGAY** (không verify): "Datasource switched" (from/to/reason); cả group chết → "Datasource group down" ngay; nhiều group cùng loop → digest. Receiver riêng `datasource_notify`.
- **Lịch sử đổi endpoint lưu DB, không tự xoá** (bảng endpoint_events) → `alm endpoint history`, `alm endpoint stats` (leader %, avail %, số lần đổi, no-data, latency), web cũng hiển thị. Xoá tay: `alm db prune-history --before DATE --yes`.
- Sau khi đổi endpoint: `failover_grace_loops` không đếm absent/No data (tránh spam khi data chuyển chỗ).

## Lượt 7 (2026-12-05) — quy trình làm việc & môi trường test (chờ người dùng bấm "bắt đầu")
- Vai trò: Sonnet 5.5 = lập kế hoạch + code + test + sửa; **Opus = verify độc lập (read-only, không sửa)**; Opus OK mới gửi **Codex** (review/test theo prompt, không sửa). Các lượt sau: Codex báo lỗi → Sonnet sửa → (đề xuất: Opus xác minh diff) → gửi Codex lại, lặp đến hết.
- Lượt đầu phải HOÀN THÀNH 100% dự án (mọi giai đoạn + test đầy đủ + Opus verify) rồi mới gửi Codex; không gửi từng module.
- Codex: binary `~/.vscode/extensions/openai.chatgpt-<ver>-darwin-arm64/bin/macos-aarch64/codex` (0.174.0). Người dùng đang dùng `gpt-6.2-sol` low cho dự án khác → KHÔNG sửa `~/.codex/config.toml`; gọi từng lệnh với `-m gpt-5.6-luna -c model_reasoning_effort=low`; nếu model bị từ chối → dùng `-m gpt-6.2-sol -c model_reasoning_effort=low` (cũng chỉ qua cờ). Chạy trên BẢN SAO dự án (`-C <dir>`), kiểm checksum bản gốc.
- Server test (lab): `ssh -p 1324 -i ~/Dropbox/sshconfig/sshkey/id_rsa_lab root@10.10.99.248` — hostname OPENSTACK-NODE-001, 56 CPU, 257 GB RAM, load ~7.5 thường trực, đĩa trống 86 GB, Docker 29.1.3 (4 container đang chạy), Python 3.10.12, 71 cổng đang nghe. Chạy OpenStack + dự án vibe coding của người dùng → chỉ tạo trong `/opt/alm-test/`, container tên `alm-test-*`, cổng đã kiểm tra trống, giới hạn `--cpus/--memory`, dọn sạch khi xong; không đụng process/container/file khác. Số benchmark trên máy chung có nhiễu (ghi chú trong báo cáo).

## Lượt 8 (2026-12-05) — điều chỉnh của người dùng
- **Chưa đóng gói .deb** trong lượt này (bỏ khỏi phạm vi hiện tại; packaging/ giữ nguyên bản cũ, làm sau khi người dùng bảo).
- Test + benchmark chạy TRỰC TIẾP trên server 248 (`/opt/alm-test/src`, venv `/opt/alm-test/venv`), mã gốc vẫn sửa trên Mac rồi rsync lên; không đụng process/container khác, dọn sạch khi xong.
