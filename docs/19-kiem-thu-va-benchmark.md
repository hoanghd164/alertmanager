# 19 · Kiểm thử và benchmark

Tài liệu này gom cách chạy mọi lớp kiểm thử của `alm` và các **số đo thật** đã có. Test ví dụ trong docs và `simulate`: [13](13-kiem-thu.md).

## 1. Bộ test tự động

```bash
cd /path/to/alertmanager
~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests            # toàn bộ
~/.venvs/alertmanager-demo/bin/python -m unittest tests.test_cli -v            # một file
~/.venvs/alertmanager-demo/bin/python -m unittest tests.test_bench_smoke       # smoke của bench (~6 s)
```

- Chỉ `unittest`; không gửi Telegram thật, không đụng Prometheus thật (dùng `tests/fake_prometheus.py`, `tests/fake_telegram.py`, đồng hồ giả `FakeClock`).
- Cần `requests`, `yaml`, `flask`, `ruamel.yaml` trong môi trường chạy test.
- `tests/helpers.py` dựng một cài đặt tạm (`config/`, `db/`) với engine thật ghi SQLite thật dưới đồng hồ giả: dùng nó để viết test mới cho CLI/service/web.

| File | Kiểm gì |
|---|---|
| `test_statemachine`, `test_engine`, `test_datasource`, `test_notify`, `test_config` | lõi engine ([13 §1](13-kiem-thu.md#1-bộ-test-tự-động)) |
| `test_service` | lớp `alm/service.py` (status, health, alert, rule, endpoint, notify, silence, state, user, db, logs) |
| `test_cli` | mọi nhóm lệnh `alm` qua `cli.main(argv)` với stdout/stderr bắt được và exit code |
| `test_web`, `test_auth` | API Flask: đăng nhập, CSRF, viewer chỉ đọc, throttle, đổi mật khẩu; băm mật khẩu |
| `test_supervisor` | vòng đời tiến trình con: restart/backoff, treo, hot reload registry, tắt êm |
| `test_migrate` | `alm config migrate` |
| `test_bench_smoke` | harness `bench/` chạy ở quy mô nhỏ |
| `test_docs_examples` | ví dụ trong `docs/*.md` (§2) |

**Kết quả đã ghi nhận:** 375 test unit/integration đều qua trên Python 3.12 (Mac) và Python 3.10 (máy lab). (Số này là của lần chạy gần nhất khi viết tài liệu; chạy lại để biết số hiện tại.)

Quy tắc: đổi hành vi engine/state machine ⇒ thêm test; đổi hành vi nhìn thấy ⇒ sinh lại khối ví dụ (§2); đổi CLI/web ⇒ cập nhật `docs/17`, `docs/11` và test tương ứng.

## 2. Test ví dụ trong tài liệu

```bash
~/.venvs/alertmanager-demo/bin/python -m unittest tests.test_docs_examples
~/.venvs/alertmanager-demo/bin/python tests/test_docs_examples.py --regen      # sinh lại các khối `text` rồi đọc lại diff
```

Hai việc: (1) mọi block ```` ```yaml ```` có dòng đầu `# example: rule|main|notify` phải nạp được và lint sạch; (2) mọi marker `<!-- gen sim|notify|tg ... -->` phải đi kèm khối `text`
bằng đúng đầu ra hiện tại của code. Chi tiết marker: [13 §2](13-kiem-thu.md#2-test-ví-dụ-trong-tài-liệu).
Đầu ra CLI trong [17](17-cli-alm.md) **không** nằm trong test này: nó được chụp tay từ CLI chạy trên project tạm; khi đổi định dạng đầu ra phải chụp lại.

## 3. Benchmark engine (`bench/`)

Harness đo engine `alm` thật (đồng hồ thật, thread thật, SQLite thật) với một "trang trại" Prometheus giả ở quy mô mục tiêu. Mô tả file và đầy đủ tuỳ chọn: `bench/README.md`.

```bash
python bench/run_bench.py --groups 10 --rules 60 --total-series 50000 --duration 60 --interval 10 --profile
python bench/run_bench.py --groups 20 --rules 200 --total-series 200000 --duration 90 --interval 15
python bench/run_bench.py --sweep workers=4,8,16,32 --duration 40
python bench/run_bench.py --ceph-only-leader --flap-replica --duration 120      # failover + cephadm một replica có ceph
python bench/run_bench.py --no-notify ...                                       # tách engine khỏi notifier
```

Nó dựng project (`gen_project.py`), mở farm Prometheus giả nhiều tiến trình (`fake_prom_scale.py`, mỗi group một tiến trình, mỗi replica một cổng) và Telegram giả (`fake_tg.py`),
chạy engine và in tóm tắt (có `--json-out FILE`). Cổng `--base-port 0` tự chọn dải trống trong 19100-19900. Farm xoay 6 biến thể phản hồi theo đồng hồ: khoảng 1 % series qua lại các ngưỡng
(alert phát sinh/hết), ~0,5 % biến mất hai pha (đường nodata), rule cha đổi trạng thái (`depends_on`).

Đo gì: thời gian loop p50/p95/max (chỉ các loop ổn định, bỏ `--warmup`); từng pha (`fetch`, `evaluate`, `persist`, `notify_*`, `publish`...); số query/series mỗi loop; RSS; CPU engine so với wall;
kích thước DB; số tin; `lag`; GC; `load_avg` trước/sau.

Lưu ý khi đọc: trên Python 3.12 `--profile` thấy mọi thread, trên 3.8-3.10 cProfile chỉ thấy thread chính (dùng `--fine-timing`); máy dùng chung ồn nên so sánh theo `load_avg`, lặp lại, ưu tiên p50 hơn max.

### 3.1 Số đo đã có (điều kiện ghi rõ; không ngoại suy ra ngoài chúng)

**Mac** (Python 3.12, load trung bình 4-6, máy đang dùng bình thường):

| Cấu hình | Kết quả |
|---|---|
| 10 group × 3 replica, 60 rule, ~50 000 series đều đến hạn, `interval` 10 s, 16 worker | loop p50 **0,52 s**, p95 **0,76 s**; fetch 0,37 s, evaluate 0,15 s, persist 0,003 s; engine dùng **7 %** một core; RSS 44-95 MB |
| 20 group × 3 replica, 200 rule, ~199 000 series, `interval` 15 s | loop p50 **2,23 s**, p95 **3,56 s** (chỉ 3 loop ổn định); RSS tới **259 MB** (≈ **1,2 KB mỗi series** được theo dõi) |

**Máy lab OPENSTACK-NODE-001** (Python 3.10, host dùng chung, load ~7, chạy dưới `nice` + `CPUQuota` 8 core):

| Cấu hình | Kết quả |
|---|---|
| 10 × 3, 60 rule, ~50 000 series, `interval` 10 s | loop trung bình **1,92 s**, p95 **2,07 s**; fetch 1,45 s, evaluate 0,40 s, SQLite 0,02 s mỗi loop; RSS **95 MB**; 56 tin, 0 lỗi |
| 20 × 3, 200 rule, ~199 000 series, `interval` 30 s | 2 960 query/loop, ~158 000 series/loop trung bình (tối đa 187 000); loop trung bình **9,9 s** (p95 **11,5 s**); fetch 8,3 s, evaluate 1,3 s, SQLite 0,03 s; engine dùng **42 %** một core theo thời gian thực; RSS **284 MB**; `lag` 0,24 s; DB 2 MB; 0 query lỗi |

GC của lần chạy 20 × 3 trên lab: pause tệ nhất **0,95 s** mỗi loop, đo **khi chưa `gc.freeze`**. Engine thật chạy qua `runtime.run_engine` có `gc.freeze` và ngưỡng GC 50 000, nên con số pause này là cận trên cho cách chạy thật (chưa đo lại với `gc.freeze`).

Cách đọc (diễn giải, không phải số đo):

- **`fetch` chiếm phần lớn thời gian loop** (HTTP + parse JSON bằng Python): 1,45/1,92 s ở 50k series, 8,3/9,9 s ở ~158k series/loop trên lab. Tăng `datasource_policy.max_workers` giúp tới mức Prometheus và CPU cho phép.
- **`evaluate` chạy trong một thread và tăng tuyến tính** theo số series (0,40 s → 1,3 s khi series tăng ~3×, trên cùng máy lab); đó là phần không chia nhỏ theo `max_workers`.
- **SQLite và `persist` không đáng kể** (≤ 0,03 s/loop) vì chỉ series không OK có dòng trong DB ([12 §4](12-log-va-luu-tru.md#4-kích-thước-đo-bằng-code-không-phải-benchmark-engine)).
- RAM tăng theo số series được theo dõi (~1,2 KB/series trên Mac ở ~199k series; lab 284 MB ở cùng quy mô).
- Máy lab dùng chung và ồn (load ~7): tuyệt đối chậm hơn Mac ở cùng quy mô; không so trực tiếp hai máy.
- **Chỉ ~4 loop ổn định** ở lần chạy 20 × 3 trên lab và 3 loop trên Mac: p95/max của các lần này có độ tin cậy thấp. Số liệu mang tính chỉ báo, cần chạy dài hơn trước khi coi là năng lực cam kết.
- Chưa đo: số tin/phút Telegram thật (giới hạn bởi `per_chat_rate`, 20/phút/chat), tải với nhiều series xấu đồng thời, chạy nhiều giờ/ngày (rò rỉ, tăng DB).

## 4. E2E toàn hệ thống (`bench/e2e_lab.py`)

Script dùng **tiến trình thật** (không giả mã của chính mình): farm Prometheus giả + Telegram giả → `alm supervisor` (engine con thật, SQLite) → CLI `alm` → `alm web` (HTTP thật: đăng nhập, CSRF,
đổi mật khẩu) → sửa rule qua API → hot reload → `kill -9` engine → supervisor khởi động lại và state còn nguyên → SIGTERM supervisor. Mọi thứ nằm trong một thư mục tạm (`ALM_HOME`), cổng trống, tự dọn khi thoát.

```bash
python bench/e2e_lab.py [--workdir DIR] [--keep] [--groups 2] [--timeout 120]
```

Exit 0 = mọi kiểm tra qua. **21 kiểm tra**, gồm: supervisor khởi động engine; `alm status/rule list/notify test` thấy đúng; mỗi group có leader; alert xuất hiện, tin tới Telegram giả; web phục vụ;
`admin/admin` đăng nhập được và **bị ép đổi mật khẩu** (403 `must_change_password`); request khác origin và thiếu CSRF bị từ chối; API không chứa bot token; sửa rule qua API được hot reload;
engine bị kill được supervisor dựng lại và số alert đang firing được giữ; SIGTERM dừng supervisor và không còn engine mồ côi.

Kết quả đã ghi nhận: **21/21 trên Mac**. **Chạy trên máy lab: đang chờ** (chưa có kết quả).

## 5. Quy trình máy lab (OPENSTACK-NODE-001)

Máy lab dùng chung với các việc khác của người dùng, nên mọi thao tác bị ràng buộc (cài trong `bench/lab.sh`):

- Chỉ ghi dưới `/opt/alm-test/` (`src/`, `venv/`, `results/`). `rsync --delete` chỉ nhắm đúng `/opt/alm-test/src`. Không đụng tiến trình/container nào khác; container (nếu dùng) tên `alm-test-*`, chỉ khi có sẵn image `python:3.10*` (không bao giờ `pull`).
- Cổng: chỉ dải 19100-19999, kiểm trống bằng `ss` trước khi chạy; thiếu dải trống thì dừng.
- Tài nguyên: chạy dưới `nice -n 10` và `systemd-run --scope -p CPUQuota=<CPUS×100>% -p MemoryMax=<MEM>` (mặc định `CPUS=8`, `MEM=4g`); không ghim CPU. Mọi thứ được dừng bởi `trap EXIT`.
- Máy ồn: ghi `load_avg` trước/sau (trong JSON kết quả), lặp lại, so theo p50.
- Từ Mac: `bench/lab.sh <tham số run_bench.py>` rsync mã nguồn (bỏ `db/`, `log/`, `web-mockup/`, `dist/`, `._*`...) rồi chạy từ xa, và kéo kết quả JSON về `bench/results-lab/`. Biến môi trường: `SSH_HOST`, `SSH_PORT`, `SSH_KEY`, `SSH_KNOWN_HOSTS` (file known_hosts riêng, không đụng `~/.ssh/known_hosts`), `CPUS`, `MEM`.
- `COPYFILE_DISABLE=1` khi đóng tar từ Mac (file `._*` từng làm hỏng công cụ dịch).
- Công cụ tự động **không** được chạy `lab.sh`: người dùng chạy. Thông tin đăng nhập (khoá SSH...) không nằm trong tài liệu.
- Test suite trên lab: cùng lệnh `unittest discover` với `venv` của `/opt/alm-test/venv` (đã chạy: 375 test qua trên Python 3.10).

## 6. Chạy engine với Prometheus giả để xem bằng mắt

- Bench (§3) tự dựng farm giả và chạy engine nhưng dọn thư mục tạm khi xong (chưa kiểm chứng: `run_bench.py` không có cờ giữ lại; muốn xem bằng CLI thì dùng E2E `--keep`).
- E2E với `--keep` giữ thư mục `ALM_HOME` của lần chạy để bạn mở `alm -c <dir>/config status` rồi `alm web`.
- Test tích hợp dùng `tests/fake_prometheus.py` (`FakePrometheus`: `set_result(query, vec(...))`, `targets`) cho `alm rule test`, `alm endpoint check`, `alm target ...`.

## Tải lên web console (đo 2026-12-05)

Đo trên Mac (Python 3.12) bằng Flask test client, 16 luồng × 125 request luân phiên giữa `/api/alerts`, `/api/status`, `/api/rules`,
`/api/overview`, `/api/health`, với **30 000 alert đang firing** trong bảng `series` (kịch bản bão sự cố, cực đoan: bình thường chỉ series đang lỗi mới nằm trong bảng):

| Chỉ số | Trước tối ưu | Sau tối ưu |
|---|---|---|
| 2000 request | 121 s, p95 3,7 s, max 11 s | **37 s, p50 72 ms, p95 1,2 s, max 1,6 s** |
| RAM | 265 MB | 142 MB |
| Lỗi | 0 | 0 |

Tối ưu: bảng `series` được parse một lần cho mỗi lần DB thay đổi (cache theo dấu vân tay file SQLite/WAL, *single-flight*), đếm/held-map được nhớ theo snapshot,
`/api/alerts` lọc trên dòng thô rồi chỉ dựng đối tượng cho trang được yêu cầu. Request đầu tiên sau mỗi lần engine ghi vẫn trả giá parse (~0,35 s cho 30 000 dòng).
Số liệu chỉ có giá trị tham khảo (một máy, test client, không qua mạng/waitress).
