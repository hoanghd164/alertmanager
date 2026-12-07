# memory/ — điểm vào cho phiên chat mới (cập nhật 2026-12-07)

**`alm`** là engine cảnh báo tự viết (Python, thay Prometheus Alertmanager): poll Prometheus `/api/v1/query` theo rule YAML, giữ
state máy từng series trong SQLite, gửi Telegram. Có CLI `alm`, web console Flask (EN/VI), supervisor chạy 1 engine/project, bầu
leader trong nhóm Prometheus replica (health + latency + canary). Một model mới đọc hết thư mục này là làm tiếp được, không cần
lịch sử chat. Quy ước: tiếng Việt cho prose, tiếng Anh cho định danh/code/comment/log; ngày tuyệt đối YYYY-MM-DD; không secret.

## 1. Thứ tự đọc

| # | File | Nội dung | Cập nhật khi |
|---|---|---|---|
| 1 | `../CLAUDE.md` | luật cứng (15 dòng) | đổi luật |
| 2 | [MEMORY.md](MEMORY.md) | trạng thái hiện tại, quyết định đã chốt, nhật ký theo ngày | cuối mỗi chat có đổi code/config/quyết định |
| 3 | [HISTORY.md](HISTORY.md) | lịch sử gọn: các giai đoạn, review A->Z 5 vòng, quyết định + lý do, sự cố, chưa kiểm chứng, hạn chế, **Known doc drift** | sau mỗi mốc lớn |
| 4 | [ARCH.md](ARCH.md) | kiến trúc HIỆN TẠI: process, module, DB schema, khoá, config writer, service, web, notify, datasource, invariants | đổi cấu trúc |
| 5 | [LOGIC.md](LOGIC.md) | logic cảnh báo: tick, state machine, silence/pause, gửi tin, reload, ví dụ | đổi hành vi engine |
| 6 | [REVIEW.md](REVIEW.md) | các lần review: mã lỗi (A1.., V1.., R1-R38, vòng 2-5, N, P) và trạng thái | sau review/sửa lỗi |
| 7 | [PLAN.md](PLAN.md), [API.md](API.md), [CLI_DESIGN.md](CLI_DESIGN.md), [WEB_DESIGN.md](WEB_DESIGN.md) | kế hoạch + spec thiết kế (một phần là spec cũ; code thắng) | khi đổi thiết kế |
| 8 | `../docs/README.md` (19 file tiếng Việt) | tài liệu quản trị cho người dùng; ví dụ được `tests/test_docs_examples.py` kiểm | đổi hành vi nhìn thấy được |

Chat nhanh: 1 -> 2 (mục trạng thái + nhật ký cuối) -> 3 mục "Known doc drift" -> file cần sửa. **Nếu docs và code mâu thuẫn, code thắng**
(xem HISTORY "Known doc drift"). Quan trọng nhất cho engine: `docs/16-flow-levels-states.md`, `docs/07-co-che-canh-bao.md`, LOGIC.md.

## 2. Bản đồ repo (`infra/alertmanager`, git repo, `main`)

| Đường dẫn | Vai trò |
|---|---|
| `alm/statemachine.py` | state machine THUẦN (`classify`, `step`, `simulate`, `Entry`, `Ctx`) |
| `alm/engine.py` | vòng tick, silence/pause, reload nóng, control queue, persist, status blob |
| `alm/datasource.py` | probe, canary, `elect()` thuần, `DatasourceManager`, `fetch_all` |
| `alm/notify.py`, `alm/channels/{base,telegram}.py` | route, render, digest, queue, outbox, pacing; plugin kênh (chỉ Telegram) |
| `alm/config.py` | load/lint + writer ruamel (round-trip, transaction, backup, rollback) |
| `alm/service.py` | tầng dùng chung CLI + web (`ServiceError`, `Context`); không print/Flask |
| `alm/cli.py`, `alm/cli_write.py` | CLI `alm` (đọc / ghi); `bin/alm` = launcher shell |
| `alm/web/app.py`, `alm/web/static/` | Flask JSON API (+ `main()` waitress) và UI tĩnh (12 html, `assets/*.js|css`, i18n.js) |
| `alm/db.py` | SQLite WAL, `SCHEMA_VERSION = 5`, migrations, control queue, outbox |
| `alm/supervisor.py`, `alm/runtime.py` | 1 engine/project, hung-check; `build_engine`, flock `engine.lock` (exit 75) |
| `alm/projects.py`, `alm/paths.py`, `alm/auth.py`, `alm/util.py`, `alm/events.py` | registry `projects.yml`; layout + `project_name`; scrypt + throttle; atomic_write/scrub/Clock; `Event` |
| `bench/` | bench engine thật vs Prometheus giả (`run_bench.py`, `e2e_lab.py` 21 kiểm, `lab.sh`) |
| `tests/` | 811 test unittest; `fake_prometheus.py`, `fake_telegram.py`, `helpers*.py`, `fixtures/` |
| `tests/test_fix*.py` | hồi quy theo đợt review 2026-12-07: A-G = vòng 1 (R1-R38), H1-H6 = vòng 2, K1-K5 = vòng 3, M1-M3 = vòng 4, N1 = vòng 5, P1 = chốt |
| `docs/` | 19 tài liệu quản trị (xem `docs/README.md`) |
| `DEPLOY.md` | cài từ máy trống -> systemd (13 bước) |
| `README.md`, `README.vi.md` | giới thiệu EN/VI |
| `git.sh` | helper cũ của user (`git add .` + push --force); **bị .gitignore, đừng dùng** |
| `config/` (git-ignored) | config thật (token): không commit |

Legacy (`run.py`, `web.py`, `store.py`, `rulefmt.py`, `projects.py` cũ, `tgalert`, .deb) đã bị gỡ khỏi repo; chỉ còn trong lịch sử/snapshot.

## 3. Chạy test

```bash
cd /Users/hoanghd3/Library/CloudStorage/Dropbox/infra/alertmanager
python3.12 -m unittest discover -s tests          # hoặc ~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests
```
- Dùng `discover -s tests`, KHÔNG `tests.test_x` (tests import `helpers`/`helpers_web` theo đường dẫn phẳng, nên chỉ chạy đúng khi `tests/` là thư mục gốc). Một file: `... discover -s tests -p 'test_engine.py'`.
- Cần Python >= 3.12 trên Mac (python3 hệ thống 3.9 thiếu `hashlib.scrypt`) + `flask requests pyyaml ruamel.yaml`. `waitress` và `orjson` TUỲ CHỌN
  (không có thì web dùng werkzeug threaded, JSON dùng stdlib). `requirements.txt` chỉ ghi: requests, pyyaml, flask, ruamel.yaml.
- Dựng lại venv: `python3.12 -m venv <dir> && <dir>/bin/pip install flask requests pyyaml ruamel.yaml waitress`
  (hiện có sẵn `~/.venvs/alertmanager-demo`, không có waitress). Kết quả mong đợi: `Ran 811 tests ... OK` (~70 s).
- Code giữ cú pháp py3.8+ (lab chạy py3.10).

## 4. Triển khai (chỉ sự kiện quan trọng)

- Layout đích (DEPLOY.md): `ALM_HOME=/opt/alm`; code = git checkout `$ALM_HOME/app`; `config/ db/ log/ venv/` nằm ngoài checkout (user `alm`).
- 2 dịch vụ systemd: `alm-supervisor` (`bin/alm supervisor`) và `alm-web` (`bin/alm web --host 127.0.0.1 --port 8780`).
- Cập nhật code: `git -C $H/app pull` -> `alm config check --no-network` -> `systemctl restart alm-supervisor alm-web`. Sửa config không cần restart
  (hot reload / `alm engine reload --wait`). Không dán token vào lệnh/URL/doc; token chỉ nhập qua stdin/UI.
- Lab host 248: đã chạy bản cũ (2026-12-05); bản code mới nhất (811 test) **CHƯA được deploy/kiểm trên 248** (user cần push, pull, restart, chạy thử với
  `msg.send_msg: false`). Chưa thử Telegram/Prometheus thật.

## 5. Luật làm việc cho AI

Luật cứng (CLAUDE.md): ổn định + hiệu năng trước tính năng; đổi hành vi engine => test mới (`test_statemachine.py`/`test_engine.py`); đổi hành vi => cập nhật
`docs/*.md` (+README); cuối chat cập nhật `memory/MEMORY.md` (+REVIEW.md nếu đụng lỗi); code/comment/log tiếng Anh, trả lời user tiếng Việt;
không token/password trong git/memory/docs; không chạy 2 engine cho 1 project (tin trùng).

Bài học của dự án:
- Sửa file CÓ SẴN bằng công cụ Edit; **không** ghi đè cả file bằng shell (`>`, `python open(p,'w')`) — `supervisor.py` từng bị làm rỗng và phải dựng lại.
- Chia việc cho agent theo SỞ HỮU FILE (mỗi file một chủ) và yêu cầu đọc trước khi ghi; sau mỗi đợt chạy lại full test.
- Mọi thay đổi config đi qua `alm.config` writer / `service` (lock + validate + backup), không `open(...,'w')` vào YAML.
- Fix lỗi trong state machine => thêm test hồi quy trong `tests/test_fix*.py` hoặc `test_statemachine.py`, kể cả test ngẫu nhiên bất biến (4000 chuỗi).
- API/CLI: kiểu dữ liệu NGHIÊM (bool phải là bool JSON, list phải là list); không đoán/ép kiểu.
- Tar từ Mac: `COPYFILE_DISABLE=1` (AppleDouble `._*` đã gây lỗi); `.gitignore` đã chặn `._*`.
- Review: mỗi vòng cần đối chiếu code thật; ghi vào REVIEW.md mã lỗi + trạng thái; đừng tin docs cũ (xem Known doc drift).

## 6. Tìm ở đâu khi gặp...

| Tình huống | Xem |
|---|---|
| "vì sao không có tin / có tin trùng" | `docs/16 §4`, LOGIC.md §3-§6, bảng `events` (`alm alert show <id>`, web Alerts/Logs) |
| đổi cách một series chuyển trạng thái | `alm/statemachine.py` + LOGIC.md §3 + `tests/test_statemachine.py` |
| đổi thứ tự tick / silence / pause / reload | `alm/engine.py` (`tick`, `_dispatch`, `_unswallow`) + LOGIC.md §2, §5, §8 |
| failover / leader sai / grace / cephadm canary | `alm/datasource.py` (`elect`) + `docs/09` + ARCH.md §datasource |
| tin Telegram mất/trùng/chậm, digest, outbox, 429 | `alm/notify.py`, `alm/channels/telegram.py` + ARCH.md §notify |
| sửa YAML mất comment / ghi sai / backup | `alm/config.py` (writer, `_commit`, `_transaction`) + ARCH.md §config |
| web 401/403/CSRF/viewer thấy secret | `alm/web/app.py` (`guard`, `_viewer_secrets`) + ARCH.md §web |
| CLI exit code, lệnh ghi | `alm/cli.py` `main`, `alm/cli_write.py`, `docs/17` |
| engine không chạy / lock / supervisor | `alm/runtime.py`, `alm/supervisor.py`, `docs/14`, exit 75 = đã có engine |
| DB schema / migration | `alm/db.py` (`SCHEMA`, `_MIGRATIONS`) + ARCH.md §DB |
| tên DB lạ `<tên>-<hash>.sqlite` | `alm/paths.py` `project_name` |
| benchmark / số đo | `bench/README.md`, `docs/18`, `docs/14 §5` |
| lỗi đã review chưa? | REVIEW.md (tìm mã R/H/K/M/N/P) |
| deploy / systemd | `DEPLOY.md`, `docs/15` |
