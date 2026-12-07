# MEMORY — Alertmanager (Prometheus → Telegram)

## STATE NOW (2026-12-07) — đọc khối này trước; điểm vào là `memory/README.md`
- Dự án: engine cảnh báo tự viết `alm` (package `alm/`, CLI `alm`, web console Flask) thay Prometheus Alertmanager: poll `/api/v1/query` theo rule YAML v2, giữ state từng series (SQLite WAL), gửi Telegram. Repo `~/Library/CloudStorage/Dropbox/infra/alertmanager` (git, remote `github.com/hoanghd164/alertmanager`). Mục 1–8 bên dưới là NHẬT KÝ cũ, một phần mô tả engine cũ (`run.py`...) đã gỡ khỏi repo.
- Test: **849 pass** trên Mac py3.12 (2026-12-07): `~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests` (python hệ thống thiếu flask/pyyaml -> lỗi hàng loạt, không phải bug). Smoke headless Chrome 10 trang 0 lỗi JS.
- Triển khai: lab 248 (OPENSTACK-NODE-001, `/opt/alm-test`, ssh port 1324, dùng `DEPLOY.md`) đang chạy bản CŨ hơn (~2026-12-05). Bản 811 test CHƯA deploy; người dùng cần push + `git pull` + `systemctl restart alm-supervisor alm-web`, rồi chạy `msg.send_msg:false` vài ngày so tin kỳ vọng/thực tế trước khi bật gửi (xem `PLAN.md` mục C).
- CHƯA kiểm chứng: Telegram THẬT và Prometheus THẬT với bản mới (chỉ fake_*), UI trên trình duyệt thật (help `?`, send-test, host lookup, dialog Force group, sửa silence), `.deb` (hoãn).
- Top 10 quy tắc khi làm:
  1. Ổn định + performance trước, tính năng sau (2026-12-05). Chỉ format rule v2; một project = một engine (không chạy 2 engine -> tin trùng).
  2. Sửa file chỉ bằng Edit trên file có sẵn; KHÔNG ghi đè file bằng shell redirect hay `open(p,'w')` (một agent từng làm rỗng `alm/supervisor.py`).
  3. Đổi hành vi = test + docs (`docs/*.md` tiếng Việt) + ghi `memory/MEMORY.md` (state + 1 dòng nhật ký) và `REVIEW.md` nếu đụng lỗi.
  4. Chạy cả bộ test (`discover -s tests`) trước khi báo xong.
  5. Code/comment/log/echo bằng tiếng Anh; trả lời người dùng bằng tiếng Việt.
  6. Không để token/mật khẩu vào git, memory, docs, mock-up (dùng token giả); `config/` thật bị git-ignore; tar từ Mac cần `COPYFILE_DISABLE=1`.
  7. Web/JS: `esc()` mọi dữ liệu động, không inline handler, KHÔNG chuỗi `http://` trong JS/CSS/HTML (StaticScan), mọi `T('...')` phải có VI; xem `WEB_DESIGN.md`.
  8. API/CLI chỉ đi qua `alm/service.py`; engine là bên duy nhất ghi state alert; strict validation (bool thật, list thật, số hữu hạn, `until` tương lai ≤10 năm); xem `API.md`, `CLI_DESIGN.md`.
  9. Phá huỷ = dry-run mặc định + `--yes`, dialog xác nhận trên web; xoá group/rule báo rõ hậu quả (alert đóng im lặng).
  10. Gửi mã đi review ngoài (Codex) phải che token/chat id/IP/tên máy trước (script cũ `review/run_codex.sh` không còn trong repo); Prometheus/Telegram thật và lab 248 chỉ đụng khi người dùng cho phép, chỉ trong `/opt/alm-test`.
- Việc tiếp: `PLAN.md` mục C (push, pull 248, restart, send_msg:false, so sánh, bật gửi) và backlog mục D.

## 1. Dự án là gì
- Engine cảnh báo tự viết, **thay cho Prometheus Alertmanager**: tự poll Prometheus `/api/v1/query` (instant query) theo rule YAML, giữ state từng series, gửi Telegram. Không dùng rule file / Alertmanager của Prometheus.
- Đường dẫn: `~/Library/CloudStorage/Dropbox/infra/alertmanager` (Mac, KHÔNG phải git repo local; `git.sh` push lên GitHub `hoanghd164/PrometheusAlertManager`).
- Phiên bản: `VERSION` = 1.0.0. Gói `.deb` tên `tgalert` (Ubuntu 22.04, đã test cài/nâng cấp/gỡ trên VPS thật 2026-10-07).

## 2. File chính
| File | Vai trò |
|---|---|
| `run.py` (~2400 dòng) | Engine. Không tham số = **supervisor** (1 process con/ project enabled, restart backoff 5→60s, heartbeat `db/supervisor.json`). `--project X` = 1 engine |
| `rulefmt.py` | Rule format **v2** (`when/levels/unit`, `states/bad`, `overrides`, `notify`, `repeat`) → đổi sang format cũ nội bộ; `lint()`; `endpoint_specs()`; `parse_duration()` |
| `web.py` | Flask console + JSON API (Alpine.js vendored, `web/`), song ngữ EN/VI |
| `store.py` | Events (jsonl, trim ~10k) + loop heartbeat, backend file hoặc MongoDB |
| `projects.py` | Registry `config/projects.yml` (default, enabled, web console options, auth) |
| `demo/mock_prometheus.py`, `demo/test_rules.py` (65 case), `demo/testlab_runner.py`, `demo/run_demo.sh` | Test không cần Prometheus |
| `deploy.sh` | Cài/cập nhật trên server (systemd, chạy root, Werkzeug dev server) |
| `packaging/` + `build-deb.sh` | Gói .deb: /opt/tgalert, user `tgalert`, CLI bash `packaging/tgalert` |
| `docs/01..16` | Tài liệu quản trị tiếng Việt; `docs/16-flow-compare.md` = flow mermaid theo compare |

Project: `config/vng` (prod), `config/demo` (sân chơi, include ../vng/*.yml), `config/test` (cố định cho test).
State: `db/db.<project>.json` (file) hoặc Mongo; health `db/health.<p>.json`; events `db/events.<p>.jsonl`; log `log/`.

## 3. Môi trường
- Mac: venv `~/.venvs/alertmanager-demo` (Python 3.12). Test: `~/.venvs/alertmanager-demo/bin/python demo/test_rules.py` → 65 passed (2026-12-05).
- Người dùng từng chạy demo bằng root → `db/`, `log/`, `__pycache__` thuộc root trên Mac (có thể lỗi quyền ghi).
- Prod `config/vng/main.yml`: `active_per_group: 1`, `timeout_seconds: 5`, `max_workers: 16`, `telegram_workers: 8`, proxy Telegram 10.10.16.199:3128.

## 4. Quy mô hạ tầng thật (người dùng cho biết 2026-12-05)
- **10 cluster Ceph**, mỗi cluster ~**40 node**; mỗi node có node_exporter + ceph exporter.
- Mỗi cluster **3 Prometheus chạy song song** (replica, cùng metric) → 1 datasource group / cluster, 3 endpoint.
- Ngoài Ceph còn OpenStack, Swift, K8s… (người dùng nói tới ~20 cluster các loại).
- Ước lượng để benchmark: 10–20 group × 3 endpoint, ~60–200 rule, 50k–200k series/loop.

## 5. Quyết định đã chốt
| Ngày | Quyết định |
|---|---|
| 2026-10-06 | `notify_band_change: up_only` mặc định (hạ band im lặng) |
| 2026-10-07 | State tồn tại qua restart; Resolved chỉ gửi khi alert đã được announce (pairing rule) |
| 2026-12-05 | Ưu tiên: **ổn định + performance trước**, rồi mới web mới + tính năng |
| 2026-12-05 | Đổi storage sang **SQLite** (thay file JSON; người dùng muốn bỏ vấn đề Mongo URI) |
| 2026-12-05 | `!=` giá trị lạ (không có trong warn/info) **giữ hành vi OK**; chỉ thêm WARNING ở lint để người vận hành tự lường |
| 2026-12-05 | Mục B (lỗi trung bình/thấp engine) được phép sửa; C (web/bảo mật) và D (đóng gói) ghi lại, làm sau cùng với web mới |
| 2026-12-05 | Web mới: menu ngang trên + panel phải ẩn/hiện (docs, chi tiết…), đổi theme; login, user mặc định admin/admin, user thêm bằng CLI riêng kiểu `dbk` (dailybackup `new/dailybackup_ver1/cli.py`) |
| 2026-12-05 | Mô hình gửi tin mở rộng được (channel/receiver/group, plugin theo type) — hiện chỉ Telegram |

## 6. Trạng thái hiện tại (2026-12-05, đang làm lượt đầu "100%")
Người dùng bảo "bắt đầu" (2026-12-05). Quy trình: Sonnet (code+test) → Opus verify → Codex review → lặp. Xem PLAN.md Lượt 7.
**Kiến trúc mới `alm/`** (spec: ARCH.md, API.md). Legacy (`run.py web.py store.py rulefmt.py projects.py`) giữ nguyên, sẽ loại khỏi gói release khi chuyển xong. Snapshot trước khi viết lại: `.snapshots/pre-rewrite-20261205.tgz`.
Đã xong + test pass (183 test, `~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests`):
- `alm/util.py events.py statemachine.py (32 test) db.py engine.py (20 test) runtime.py`
- `alm/config.py projects.py` (58 test) · `alm/datasource.py` (31 test; bầu leader health+latency+canary) · `alm/notify.py channels/` (42 test; fake Telegram)
Đang chạy (agent nền): SERVICE+CLI (`alm/service.py auth.py paths.py cli.py supervisor.py`), WEB (`alm/web/`), BENCH (`bench/`).
Còn lại: chạy benchmark trên server lab, tối ưu theo kết quả, docs tiếng Việt + README, đóng gói .deb (alm, wheels py3.8–3.12), deploy.sh/systemd, loại legacy khỏi release, Opus verify, Codex review lặp.
Server lab: venv sẵn tại `/opt/alm-test/venv` (offline wheels), không có image Prometheus → dùng fake Prometheus của bench.

## 7. Bẫy đã biết
- Một series = một entry (id = hash title+query+labels sau `remove_label`, KHÔNG chứa value/endpoint). Bỏ nhầm label phân biệt → nhiều series đè nhau.
- Query kết thúc bằng filter (`> 90`) → series biến mất khi OK → đường "absent" (Resolved kèm Note). Lint đã cảnh báo.
- Format v2 chỉ có **1 notify/rule**; format cũ có nhiều mục `alerts` (`compare: true` gửi tất cả, không chọn theo giá trị).
- Alpine tự gọi method `init()` — không thêm `x-init="init()"`.
- Thư mục `Docs/` vs `docs/` phân biệt hoa thường trên Linux.

## 8. Nhật ký
- 2026-10-06/07: engine v2, web, projects, supervisor, anti-spam, deb (xem memory Claude `project_alertmanager.md` để biết chi tiết lịch sử).
- 2026-12-05: Đọc + giải thích logic compare (docs/16). Review toàn bộ code (engine tự đọc; web/packaging qua subagent, đã xác minh C1/C2/C4). Tạo `CLAUDE.md` + `memory/`. Lên phương án 7 giai đoạn (PLAN.md). Người dùng chốt: SQLite, ổn định/performance trước, giữ `!=` + lint warning, web layout mới, notify model, CLI kiểu dbk.
- 2026-12-05 (tiếp): chốt thêm — chỉ phát triển v2 (người dùng viết lại rule), bỏ Mongo, No data + `depends_on` rule cha + `match_on`, verify "liên tục xấu", baseline lưu DB theo rule, `nodata_expire` đóng im lặng (thời gian chỉnh được), hysteresis (mặc định 0), benchmark tối ưu tới giới hạn rồi dừng báo số. Chưa code.
- 2026-12-05: thiết kế CLI (tên chốt `alm`) (memory/CLI_DESIGN.md: status/-s, health detail, watch/-w, rule list/show/find/test/simulate, sim scenario, alert, ds, notify, silence, state, engine, user, db), chờ người dùng duyệt. Chưa code.
- 2026-12-05: chốt tên CLI `alm`; chọn endpoint kiểu leader (health+latency+canary query, sticky, anti-flap, override config); đổi endpoint báo ngay + lịch sử lưu DB vĩnh viễn (PLAN Lượt 6, CLI_DESIGN bổ sung). Chưa code.
- 2026-12-05: mock-up web v1 (login, đổi mật khẩu, overview, logs, components, index) trong `web-mockup/` + ảnh `web-mockup/shots/` (desktop/dark/tablet/mobile); ghi chú thiết kế `memory/WEB_DESIGN.md`. Chờ người dùng duyệt từng phần; chưa nối engine.
- 2026-12-05: mock-up web batch 2 — thêm rules/notify/endpoints/silences/alerts/testlab/settings với CRUD bấm được + lint + simulator (xem WEB_DESIGN.md). Hệ thống chặn một lần ghi vì lỡ chép bot token thật vào dữ liệu mẫu → đã thay token giả; rule: không đưa secret thật vào mock-up/docs.
- 2026-12-05: người dùng chốt: chưa làm .deb; chạy test/benchmark trực tiếp trên 248. 303 test pass trên Mac khi 4 agent (service+CLI, web, bench, docs-A) còn đang chạy.
- 2026-12-05 (tối): 4 agent xong (service+CLI, web, bench, docs-A). Engine tối ưu theo bench (trust_env=False, skey cache, N tính 1 lần/rule, gc.freeze trong run_engine), sửa 14 điểm lệch docs-A tìm ra (override escalation, states collapse, rename_labels, max_series, placeholders, improving, group_policy, rotate daily, chat_id @channel, every<interval...). Thêm: engine ghi targets_cache + rule_times + rule_capped; service.endpoints fallback leader từ DB. **376 test pass trên Mac (py3.12) VÀ trên server 248 (py3.10)**; `bench/e2e_lab.py` 21/21 trên cả Mac và 248 (supervisor thật + web thật + kill -9 engine). Bench lab 248: 50k series/loop ≈ 2.0 s; 200k series (20 group, 200 rule, interval 30) ≈ 9.9 s/loop, RSS 284 MB.
- Server 248: ghi mã bằng `rsync` (không `--delete`) vào /opt/alm-test/src chạy được sau khi người dùng nói rõ cho phép; hai lần đầu bị harness từ chối (không rõ lý do).
- Đang chạy: Opus verify (review/OPUS_REPORT_1.md) + docs-B. Tiếp theo: sửa lỗi Opus → gửi Codex (review/run_codex.sh 1, cần REVIEW_PROMPT.md).
- 2026-12-05 (khuya): Opus verify xong → sửa hết V1–V16 (+UTF-16, web.log, `alm web` crash found by e2e) → 401 test pass Mac + lab py3.10, e2e 21/21 cả hai. Codex review: vòng 1 VOID (script gửi bị lỗi exclude làm mất alm/projects.py & alm/web/ — đã sửa, thêm kiểm tra file bắt buộc), vòng 2: 1 finding (log in `admin/admin` → sửa), vòng 3 (venv đầy đủ /tmp/alm-venv): **không còn finding**, nhưng phần cần socket (datasource/notify/web live/e2e/supervisor) NOT VERIFIED vì sandbox Codex chặn bind localhost. Muốn review sâu hơn phải cho Codex `-c sandbox_workspace_write.network_access=true` — việc này bị harness chặn khi mình tự làm → CẦN NGƯỜI DÙNG DUYỆT.
- Bảo mật khi gửi Codex: review/run_codex.sh KHÔNG gửi config/ thật (token Telegram), bỏ lab/IP/tên user, che token/chat id/IP, tự ABORT nếu còn nội dung nhạy cảm, bản sao ở /tmp/alm-review (đường dẫn trung tính), không dùng rm.
- Việc còn lại: (1) người dùng duyệt network_access cho Codex rồi chạy vòng sâu; (2) đóng gói .deb khi người dùng bảo; (3) dọn thư mục tạm: /tmp/alm-review, /tmp/alm-venv, ~/alm-review-dry, lab /opt/alm-test.
- 2026-12-05 (cuối): Codex vòng 4 (socket bật, user duyệt network_access): 0 finding, e2e 21/21. Vòng 5 (danh sách tấn công): 0 finding. Mình tự kiểm tải: web với 30k alert → tìm ra API chậm → cache snapshot SQLite theo fingerprint + single-flight + alerts() phân trang trên dòng thô (2000 req: 121 s → 37 s, RAM 265 → 142 MB); kiểm tra kill giữa flush và persist → có test. Vòng 6: 1 finding MINOR (throttle O(n²), trần không cứng) → viết lại Throttle (trần 50k/kind, sweep định kỳ). Vòng 7: 0 finding. **405 test pass (Mac py3.12 + lab py3.10), e2e 21/21 cả hai. DỰ ÁN XONG phần phạm vi đã chốt; chưa .deb.**
- 2026-12-05 (deploy thật trên 248): `alm web` bắt lỗi bind (cổng bận / quyền / địa chỉ) → 1 dòng log rõ + exit 2, không traceback (`listen_error_message` trong alm/web/app.py, 2 test mới, 407 test pass). DEPLOY.md: web port mặc định 8780 (8080 trên 248 bị tiến trình khác giữ), runuser thay sudo, proxy Telegram ở bước 9, khôi phục khối bước 5.
- 2026-12-05 (tin test): `Notifier.send_test` luôn gửi thật kể cả `msg.send_msg: false` (công tắc chỉ chặn cảnh báo); CLI `alm notify test`, web Send test/Test lab đều đi qua đó. Web bật/tắt send_msg ở Settings → Sender → Send messages. 408 test pass; docs 04/10/17 + DEPLOY.md bước 9 cập nhật.
- 2026-12-05 (CLI đầy đủ): thêm lệnh GHI vào CLI cho ngang web — `rule add|edit|set|rm|enable|disable|copy|import|export`, `notify add|set|rm|check`, `endpoint add|set|rm` + `endpoint group add|set|rm`, `config get|set|unset|console`, `silence set|expire|preview` (alm/cli_write.py, gọi cùng hàm service với web; rm = dry-run trừ khi --yes; token bot chỉ qua stdin). Import rule chuyển vào `service.rule_import`. Gỡ hẳn `config migrate` (alm/migrate.py + test). Quản lý user giữ ở CLI, web không thêm. tests/test_cli_write.py (28 test), docs/17 + README + docs/11 cập nhật; 427 test pass.
- 2026-12-05 (web fix + tra host + hướng dẫn): sửa lỗi web `since must be a number` (Overview → Datasource gửi since=24h, API chỉ nhận số; giờ /api/endpoints/history nhận 24h|7d|epoch|ISO, service parse, test hồi quy). Thêm ô **Look up a host** ở Endpoints & targets → Targets (API GET /api/targets/host, dùng service.target_show; viewer không kích live fetch; i18n EN/VI). docs/19-huong-dan-theo-viec.md (18 bài web+CLI); đổi số docs/19 benchmark → 18. 428 test pass. Chưa thử trên trình duyệt thật (JS chỉ kiểm cú pháp bằng JavaScriptCore + test API).
- 2026-12-06: Settings web: nút "?" cạnh từng option (map HELP trong p-settings.js, EN+VI trong i18n.js, css .qbtn/.hx) giải thích kỹ interval, band_change, send_msg, queue, proxy, datasource_policy.*, digest, flapping, logging.rotate, healthcheck. Chưa test trên trình duyệt.
- 2026-12-06 (tiếp): nút "?" + dòng key YAML tương ứng cho Settings, form Rule (RH trong p-rules.js), form Notify/Endpoints (FH + window.FH_LOOKUP trong app.js); helper chung window.qlabel, css .qw/.hx/.kp. Lưu ý test StaticScan cấm chuỗi "http://" trong JS. Chưa test trên trình duyệt thật.
- 2026-12-07: "Send test" cho rule: service.rule_send_test + POST /api/rules/<id>/send-test (admin) + `alm rule send-test`; render alert thật qua Notifier.render, gửi bằng send_test(prefix "[TEST] ") nên bỏ qua send_msg=false; UI menu hàng rule (sendTest() trong p-rules.js). 432 test pass. Chưa test trình duyệt thật.
- 2026-12-07: send-test có kind alert|resolved (Resolved gắn Duration mẫu 3h25m); web select 'Message type', CLI --kind. 433 test.
- 2026-12-07: dòng Contacts trong tin chỉ in tên (bỏ '(@handle)'); giá trị contact chỉ để khai báo.
- 2026-12-07: sidebar project card (select + 'engine up') chữ trắng đọc rõ trên nền navy (theme.css cuối file).
- 2026-12-07: favicon SVG (assets/favicon.svg, link trong 13 file html, /favicon.ico redirect).
- 2026-12-07: Test lab select tại đáy trang làm popup native Chrome/macOS hiện sai chỗ (đỉnh màn hình): thêm padding-bottom 220px cho .content (theme.css).
- 2026-12-07 (tổng hợp phiên): (1) web: ô tra host (Targets), sửa `since=24h` ở /api/endpoints/history, nút "?" + dòng key YAML cho Settings/Rule/Notify/Endpoints (qlabel/RH/FH), favicon, chữ sidebar project rõ, padding-bottom 220px chống popup select sai chỗ; (2) rule send-test (service.rule_send_test, POST /api/rules/<id>/send-test, `alm rule send-test --kind alert|resolved --preview`, bỏ qua send_msg=false, prefix [TEST]); (3) Contacts trong tin chỉ in tên; (4) docs/17, 19, 10, 11 đã cập nhật; 433 test pass. Bắt đầu review logic A->Z (xem REVIEW.md mục "Review 2026-12-07").
- 2026-12-07 (đêm): đã sửa R1-R38 của review (6 agent, 3 pha); thêm engine.lock (exit 75), DB schema v4 (migration list + outbox.sent_parts), project_name theo realpath cho --project-dir, coverage "unknown", config writer quote YAML 1.1, group delete --force, throttle theo (user,ip), update_notify/update_datasources chống lost update. Đang review vòng 2 (xem REVIEW.md).
- 2026-12-07 (cuối phiên): review A->Z 5 vòng (6+6+3+3+2 reviewer, 38+ mục) và sửa hết; 795 test pass. Chi tiết trong REVIEW.md. Việc user còn lại: push, git pull trên 248, restart alm-supervisor + alm-web, xem kỹ supervisor.py (sự cố bị rỗng, đã dựng lại), thử trình duyệt thật các UI mới (help ?, send-test, host lookup, coverage unknown, group --force dialog, silence edit).
- 2026-12-07 (khuya): hoàn tất sửa toàn bộ review (811 test pass, smoke Chrome 10 trang 0 lỗi JS). Chưa deploy 248; user cần push + pull + restart alm-supervisor/alm-web rồi chạy thử ở send_msg:false.
- 2026-12-07 (Q1-Q4): lint lỗi mới cho `query` (cấu trúc PromQL + danh sách nhãn by/on/...) và `{{ }}` không cân (config.py `promql_structure_problem`, `template_brace_problems`); `service.rule_check_text` + `POST /api/rules/check-yaml` (cho cả viewer, không ghi); YamlError có line/column; import modal kiểm live (p-rules.js); tests/test_fixQ1_validation.py.

- 2026-12-07: rule form now has a "Compare (when)" select (>=, >, <=, <) beside Levels (p-rules.js, help entry `when`, VI in i18n.js; engine/lint already supported it). nginx 499 cause: proxy_pass https:// to plain-HTTP waitress (fix: http://). 836 tests OK.
- 2026-12-07: rule editor YAML tab has Copy YAML + Paste YAML (inline textarea -> /api/rules/check-yaml with_rules:true -> fills form; re-indents a pasted first line; one rule only). 842 tests OK.
- 2026-12-07: Alert drawer "Send test" -> POST /api/alerts/<id>/send-test (service.alert_send_test reuses rule_send_test with real labels/value/grp; read-only DB). 844 tests OK.
- 2026-12-07: {{ labels.x }} placeholders now work in rule title (notify.render header + _alert_item for the Alerts page; digest keeps the raw title). 845 tests OK.
- 2026-12-07: Rule "Send test" is LIVE by default (service._live_fetch, source live|live-labels, sample:true = old made-up host); GET /api/rules/samples + "Sample YAML" button (both types, drop_labels []); New rule form default drop_labels now [] (global rule_defaults.drop_labels in config.py is UNCHANGED, see PLAN). 847 tests OK.
- 2026-12-07: new rule key `hide_labels` (message only; Notifier._shown, templates still see all labels; form field "Hide labels", `drop_labels` relabelled "Drop labels (merge series)" = advanced, still identity+message) and setting `msg.show_group` (false = no `Datasource_group:` line; Settings > Sender). Sample manifests carry both keys. docs/04, docs/05 updated. Rule delete can purge history: DELETE /api/rules/<id>?purge_history=1, CLI `alm rule rm ID --yes --purge-history`, web tick box (engine control `rule_purge`: events + baseline + silences with rule == id or re.escape(id); outbox untouched; refuses while the rule exists). 852 tests OK. Decision pending with user: make drop_labels display-only (option B) - NOT done, option A (additive) chosen because B re-keys open alerts. 849 tests OK.
- 2026-12-07: `drop_labels` REMOVED (user decision). Series identity = all labels except `config.IDENTITY_DROP` (`__name__`, prometheus, prometheus_replica, __replica__), so job/instance are now part of identity (existing alerts of rules that relied on the old default drop re-key ONCE after deploy: old -> No data, new may re-alert; deploy with msg.send_msg false first). Key still parsed: `drop_labels` (rule or rule_defaults) folds into `hide_labels` + lint warning (Rule.deprecated_keys); lint match_on∩drop_labels errors deleted; form has no Drop field (saving converts); rule_defaults built-in has no drop_labels; samples/docs updated. Endpoints page: Probe (all/group/row), add endpoint/group now call probeAndShow (PROBED cache + withProbe overlay, redraws #panel only, no page reload) so up/down shows at once; new endpoint is auto-probed. 855 tests OK.
- 2026-12-07: Endpoints follow-up: F5 lost the client-side probe overlay because the engine had not probed the new endpoint ("not probed yet", "no usable endpoint"). Fixes: `_update_ds` posts `probe_now` after `reload` (engine probes + elects leader on its next tick), the page re-reads #panel every 5s (max 12) while any endpoint is unknown, and shows a red banner when `engine_alive` is false (engine/supervisor not running = states never update). 856 tests OK.
- 2026-12-07: `hide_labels: [datasource_group]` (any case) hides the fixed `Datasource_group:` line per rule (Notifier.render); `msg.show_group` still hides it globally. It is a message line, not a label, which is why hiding a label of that name did nothing before.
- 2026-12-07: Alerts-tab Send test of a No data/closed series returns `stale: true` and the dialog warns (stored labels can predate a rule/label change: the old row had 8 labels, no hostname/instance, so the text printed `Labels:` and an empty instance; the Rules-tab test queries live and is the one that matches a current alert). Rule editor (same day): new tab **Preview** (default tab; live message of the unsaved form via POST /api/rules/preview -> service.rule_preview, which calls rule_send_test(rule_obj=...)), new rule key `show_labels` (own `Name: value` lines, Notifier.render; removed from the `Labels:` line), button **Detect labels** (POST /api/rules/detect-labels -> service.rule_detect_labels, one live query) feeding chip pickers for Extra lines and Hide labels; existing rules auto-detect once on open; preview uses the detected real series only while query|groups are unchanged. Viewers get no preview (admin POST). Fix: when the detected sample series is healthy (no band), rule_preview keeps its real labels and shows a band's sample value (`source: live-labels`) instead of failing "series is OK right now" (found on ssl-cert-expiring: 136 days left). 862 tests OK.
- 2026-12-07: Rules page fixes: (a) delete with "also delete history" used to BLOCK up to 30 s (rule_delete awaited the engine's rule_purge) so the row stayed until F5; it is now queued (`purge: {queued: true}`) and the UI also drops the row from LIST at once; the purge query string goes through `API.del(..., {params})` (a literal `?purge_history=1` broke when `?project=` was appended). (b) Preview of a blank new rule shows a neutral hint instead of the "missing id" error banner and its Alert/Resolved select uses `.select`. 863 tests OK.
- 2026-12-07: Notifier.render bug: picking the host label (`instance`) in show_labels removed it from the list BEFORE the Hostname lookup, so the message fell back to the long `Labels:` dump. The host key is now decided first (HOST_LABELS order); if it is an extra line it prints there instead of `Hostname:`, never a `Labels:` dump. 864 tests OK.
- 2026-12-08: Settings has a new "Rule defaults" card (`rule_defaults.notify` select, `.for`, `.every`; a per-severity notify MAP is shown read-only, edit in main.yml). Cause of "team has 1 use but I can't find it in Settings": it was `default.rule_defaults.notify: team` and Settings had no field for it. theme.css: flat `button.pill`/`a.pill` for the clickable "N use(s)". 872 tests OK.
- 2026-12-08: Notify page: "N use(s)" is now a button (`data-act="used"`, p-notify.js showUsed) opening a list of what references the name, from the existing `used_by` of GET /api/notify (`rule:<id>` -> link to rules.html?edit=, `setting:*` -> settings.html, `group:`, `receiver:`); tooltip shows the names too. 871 tests OK.
- 2026-12-08: Settings: `datasource_notify` ("Datasource notices go to") and `healthcheck.notify` ("Send to") are now selects (type `notify` in p-settings.js: `— nobody —` + Groups + Receivers from /api/notify; an unknown saved name shows as a "not found in Notify" warning option) instead of free text. 870 tests OK.
- 2026-12-08: "Reset alert" = a way to test alerting: engine control `alert_reset` (Engine._alert_reset drops ONE entry, keeps baseline) <- service.alert_reset (queued, dry run supported) <- POST /api/alerts/<id>/reset, `alm alert reset ID [--yes]`, drawer button + confirm; p-alerts.js re-reads on the `alm:alerts-changed` event. Baseline facts (docs/07 §8): per (rule, group), once, persisted in table `baseline`; restart does NOT redo it, a NEW rule/group does, `state reset` and deleting the rule clear it. FOLLOW-UP same day: alert_send_test now re-queries Prometheus (`_live_fetch`) and matches the stored row by "stored labels subset of live labels" so the Alerts-tab test looks like the Rules-tab one (`source: live`); stored data only as fallback (`source: stored`, warning banner). 857 tests OK. Endpoints page: PROBED cached in sessionStorage (10 min, survives F5), polling up to 30x5s, badge "waiting for the engine" (engine needs its next loop to probe and one more to publish, ~up to 60s). 856 tests OK.
