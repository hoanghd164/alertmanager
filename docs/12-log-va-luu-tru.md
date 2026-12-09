# 12 · Log và lưu trữ

## 1. File trên đĩa

| Đường dẫn | Nội dung | Ghi bởi |
|---|---|---|
| `db/<project>.sqlite` (+ `-wal`, `-shm`) | toàn bộ state, event, lịch sử endpoint, silences, users | engine (CLI/web chỉ ghi `control`, `silences`, `users`) |
| `log/<project>.log` (+ `.1` ... `.N`) | log engine | engine |
| `config/<project>/{main.yml,notify.yml,rules/}` | cấu hình | người dùng / web / CLI qua `alm.config` |
| `config/<project>/.backup/` | tối đa 20 bản cũ của mỗi file mà web/CLI ghi | `alm.config` writers |
| `config/<project>/.lock` | khoá `flock` khi ghi cấu hình | `alm.config` |
| `config/.trash/` | project đã xoá ([03](03-project.md)) | `alm.projects` |

Mọi file do code ghi đều qua `.tmp` cùng thư mục + `fsync` + `os.replace` (atomic). Đường dẫn gốc: `ALM_HOME`.

## 2. Log

Định dạng: `YYYY-MM-DD HH:MM:SS LEVEL logger message`. Logger chính: `alm.engine`, `alm.notify`,
`alm.channels.telegram`, `alm.datasource`... Xoay vòng theo kích thước: `logging.max_mb` (10), giữ `logging.backups` (7) file;
`rotate: none` không xoay. Mức `logging.level` (`info`); `console: true` ghi thêm stderr (systemd/journald thu).
Tất cả chỉ đọc lúc khởi động engine.

Dòng log thường gặp:

| Dòng | Ý nghĩa |
|---|---|
| `engine started: project X, N rules` | khởi động |
| `lint: ...` | cảnh báo lint lúc khởi động |
| `config reloaded: N rules` | hot reload thành công |
| `config reload failed, keeping the previous config: ...` | file lỗi; đang chạy config cũ (event `config_error` trong DB) |
| `delivery to <receiver> failed: ...` | tin gửi lỗi sau khi hết số lần thử |
| `telegram 429 for <receiver>, retry_after=Ns` | bị giới hạn tốc độ |
| `telegram 400 for <receiver>: <description>` | Telegram từ chối, không thử lại |
| `no receivers for rule X kind Y` | route ra rỗng |
| `evaluation of rule X on G failed` (kèm traceback) | lỗi trong một rule/group; các rule khác vẫn chạy |
| `loop failed (Nx in a row)` | lỗi cả vòng; engine tự backoff |
| `persist failed (state kept in memory, will retry)` | không ghi được SQLite; state giữ trong RAM, thử lại tick sau |

Token bot không bao giờ có trong log (chuỗi `bot<digits>:<secret>` bị thay bằng `bot<token>`, kể cả log `urllib3`).

## 3. Schema SQLite

WAL, `synchronous=NORMAL`, `busy_timeout=5000`, `PRAGMA user_version = 5` (`SCHEMA_VERSION` trong `alm/db.py`). DB cũ được nâng tự động bằng
`_MIGRATIONS` có thứ tự (3: index `endpoint_events.ts`; 4: `outbox.sent_parts`; 5: `outbox.sent_sig`). DB có schema **mới hơn**
chương trình thì engine từ chối chạy.

| Bảng | Mỗi dòng là | Ghi khi | Giữ bao lâu |
|---|---|---|---|
| `meta` | `status` (JSON trạng thái engine), `heartbeat`, `hc:HH:MM` (đã gửi healthcheck) | mỗi tick | vĩnh viễn (vài dòng) |
| `series` | một series **không OK** của một rule: `state` (`pending/firing/nodata/closed`), `band`, `sev`, `value`, `since`, đếm (`pend_n/rec_n/abs_n/cand_n`), `quiet`, `announced`, `flaps`, `receivers`... | state đổi, có event, hoặc mỗi 300 s (làm mới `value`/`last_seen`) | tới khi series OK (xoá) hoặc rule/group bị xoá khỏi config |
| `baseline` | (rule, group) đã đánh giá lần đầu | lần đầu thành công | tới khi xoá rule / `state reset` |
| `events` | mọi quyết định: `alert`, `band_up`, `resolved`, `silenced`, `config`, `config_error`, `rule_error`, `ds_*`, `nodata_closed`... | mỗi event | giữ 200 000 dòng gần nhất (cắt khi vượt 220 000) |
| `endpoint_events` | đổi leader/down/group down/up/nodata | mỗi sự kiện datasource | giữ 50 000 dòng mới nhất (`ENDPOINT_EVENTS_KEEP`, kiểm tra mỗi ~1000 lần ghi) |
| `endpoint_state` | trạng thái mỗi endpoint (probe, latency, canary, bảo trì, `leader_since`) | mỗi probe | một dòng/endpoint; endpoint bị xoá khỏi config thì bỏ qua |
| `endpoint_stats` | tổng hợp **theo ngày** mỗi endpoint (probe, ok, `leader_secs`, nodata, switches, latency) | mỗi probe | **không tự xoá** |
| `silences` | một silence | CLI/web | không tự xoá khi hết hạn (engine chỉ bỏ qua dòng hết hạn) |
| `control` | một yêu cầu `reload/pause/resume/state_prune/state_reset/silence_changed/probe_now/endpoint_maintenance/db_backup/db_vacuum` | CLI/web ghi, engine cập nhật kết quả | giữ 500 dòng đã xử lý gần nhất |
| `loops` | một tick: `dur`, `rules`, `queries`, `series`, `firing`, `sent`, `failed_q`, `lag` | mỗi tick | giữ 5 000 dòng gần nhất (cắt khi vượt 5 500) |
| `users` | tài khoản web | CLI/web | |
| `targets_cache` | cache `/api/v1/targets` mỗi group (engine làm mới mỗi `datasource_policy.targets_refresh`, mặc định 300 s) | engine | một dòng/group |
| `outbox` | tin đã xếp hàng nhưng chưa được xác nhận gửi (gửi lại sau restart; bỏ khi quá `queue_max_age_seconds`) | notifier | xoá ngay khi gửi xong hoặc bị bỏ |

Quy tắc đọc/ghi: engine là writer duy nhất của `series`, `events`, `loops`, `endpoint_*`, `baseline`, `meta`. Reader mở
`file:...?mode=ro` nên đọc được khi engine đang chạy.

## 4. Kích thước (đo bằng code, **không phải benchmark engine**)

Đo trên máy dev (Mac, Python 3.12, SQLite thường) bằng cách ghi trực tiếp `Entry` thật qua `Db.flush_series`; chưa đo trên
Ubuntu 22.04 / Python 3.10:

| Đại lượng | Số đo | Điều kiện |
|---|---|---|
| `series` trong DB | **≈ 256 byte/entry** (kể cả index `series_state`) | 100 000 entry, 3 label (`hostname`, `osd`, `cluster`), sau `VACUUM` |
| `series` trong RAM của engine | **≈ 900 byte/entry** (`tracemalloc`) | như trên; chỉ tính đối tượng `Entry` + labels + receivers |
| `events` trong DB | **≈ 170 byte/dòng** | 20 000 dòng, label 3 khoá; tối đa 200 000 dòng ≈ 34 MB |
| `loops` | dòng nhỏ (chưa đo), tối đa 5 000 dòng | |

Hệ quả:

- Chỉ series **không OK** có dòng trong `series`. 200 000 series Prometheus bình thường **không** tốn dòng nào; kích thước
  phụ thuộc số series đang pending/firing/nodata/closed cùng lúc, không phải tổng số series.
- Cảnh báo bão (ví dụ 10 000 series cùng firing): ≈ 2,5 MB DB, ≈ 9 MB RAM cho entry.
- Cột `value` chỉ ghi lại khi đổi/mỗi 300 s ⇒ firing lâu không gây ghi mỗi vòng. Số ghi/phút thực tế: (chưa đo riêng số ghi/giây; ở bench, SQLite tốn 0,02-0,03 s mỗi loop kể cả ~158k series/loop, xem [18 §3.1](18-kiem-thu-va-benchmark.md#31-số-đo-đã-có-điều-kiện-ghi-rõ-không-ngoại-suy-ra-ngoài-chúng))

Đo một phần (xem [14 §5](14-van-hanh.md#5-năng-lực)):

- RAM tạm cho mỗi vòng (parse kết quả query lớn, bỏ nhãn replica, gộp series).
- `_skey_cache` trong engine: cache `skey` cho **mọi** series được đánh giá (không chỉ series xấu), cắt về rỗng khi quá
  3 000 000 mục. Mỗi mục chứa tuple đầy đủ label nên có thể lớn khi số series × số rule lớn. Đo ở bench: RSS tới 259 MB (Mac) / 284 MB (lab) với ~199k series, ≈ 1,2 KB mỗi series được theo dõi (gồm cả cache này; chưa tách riêng; điều kiện: [18 §3.1](18-kiem-thu-va-benchmark.md#31-số-đo-đã-có-điều-kiện-ghi-rõ-không-ngoại-suy-ra-ngoài-chúng)).
- Thời gian một tick, CPU, số request mỗi tick: đã đo ở hai quy mô trên Mac và máy lab, xem [14 §5](14-van-hanh.md#5-năng-lực) và [18 §3.1](18-kiem-thu-va-benchmark.md#31-số-đo-đã-có-điều-kiện-ghi-rõ-không-ngoại-suy-ra-ngoài-chúng) (chưa đo: RAM tạm theo từng giai đoạn của một vòng).

## 5. Sao lưu và khôi phục

SQLite WAL: **không** copy riêng file `.sqlite` khi engine đang chạy (thiếu `-wal`).

Sao lưu nhất quán:

```bash
# cách 1: CLI (sqlite backup API, an toàn khi engine chạy; mặc định ghi db/backup/<project>-<ngày-giờ>.sqlite)
alm db backup [--dest /backup/vng-$(date +%F).sqlite]
# cách 2: công cụ sqlite3 (backup API, an toàn khi engine chạy)
sqlite3 db/vng.sqlite ".backup '/backup/vng-$(date +%F).sqlite'"
```

Khôi phục (cần dừng engine):

```bash
# dừng engine / supervisor của project trước
rm -f db/vng.sqlite-wal db/vng.sqlite-shm
cp /backup/vng-2026-12-05.sqlite db/vng.sqlite
chown alm:alm db/vng.sqlite && chmod 600 db/vng.sqlite     # bản sao lưu do root chép ra thuộc root:root, user chạy engine phải đọc được
# khởi động lại engine
```

Sau khi khôi phục bản cũ: state cũ được nạp lại; `baseline` cũ cũng quay lại (không có "lần đầu" mới); series xấu
mới hơn bản sao lưu sẽ đi qua pending → alert bình thường.

Cấu hình: sao lưu `config/` (git hoặc copy). `config/<project>/.backup/` chỉ giữ bản cũ của file mà web/CLI ghi.

Mất DB (xoá hẳn): engine tạo DB mới; mọi (rule, group) là "lần đầu" ⇒ series xấu sẵn được ghi **im lặng** nếu
`silence_existing` bật. Mất lịch sử endpoint (`endpoint_events/stats`) và silences.

## 6. Dọn tay

| Việc | Cách |
|---|---|
| dọn entry nodata mồ côi | `alm state orphans`, `alm state prune [--older 24h] [--yes]` (dry-run trước) |
| xoá toàn bộ/một rule state | `alm state reset [--rule ID] [--yes]` (xoá cả baseline: lần sau là "lần đầu") |
| xoá lịch sử endpoint cũ | `alm db prune-history --older 90d` hoặc `--before 2026-01-01` (chạy thử mặc định; thêm `--yes` để xoá thật) |
| thu nhỏ file | `alm db vacuum --yes` (chặn ghi của engine trong giây lát; nên làm khi engine dừng); thường không cần |

Xem nhanh: `alm db info` (đường dẫn, WAL, kích thước, schema, `integrity_check`, số dòng mỗi bảng; exit 2 nếu hỏng). Đọc log: `alm logs [engine|web|supervisor] [-f] [-n N] [--level L] [--grep TEXT]`
và trang **Logs** trên web (cùng nguồn, thêm *Live tail*; dòng log là giờ local không kèm offset, trong giờ lặp lại khi DST lùi giờ `ts` vẫn tăng đơn điệu nên con trỏ tail không bỏ sót). `alm web` ghi `log/web.log` (xoay vòng 10 MB × 5) bên cạnh stderr. Đầu ra mẫu: [17](17-cli-alm.md).
