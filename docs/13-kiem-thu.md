# 13 · Kiểm thử

## 1. Bộ test tự động

```bash
cd /path/to/alertmanager
~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests          # toàn bộ
~/.venvs/alertmanager-demo/bin/python -m unittest tests.test_statemachine -v # một file
```

Python 3.8+ cú pháp, chỉ `unittest`. Không gửi Telegram thật; mọi I/O qua đối tượng tiêm vào (đồng hồ giả, session giả, sink).

| File | Kiểm gì |
|---|---|
| `tests/test_statemachine.py` | ngữ nghĩa state machine thuần (pending, band, hồi phục, hysteresis, nodata, flapping, quiet, hold, `simulate`) |
| `tests/test_engine.py` | engine thật + config thật + SQLite + Notifier (sink) + datasource giả + đồng hồ giả: persistence qua restart, baseline, silence, pause, hot reload, digest, healthcheck, depends_on |
| `tests/test_datasource.py` | bảng bầu leader (hàm thuần `elect`) + `DatasourceManager` chạy với `tests/fake_prometheus.py` |
| `tests/test_notify.py` | route, render, digest, Telegram thật qua `tests/fake_telegram.py` (429, 400, 5xx, timeout, drop, split, pacing, TTL) |
| `tests/test_config.py` | load/lint/ghi YAML trên `tests/fixtures/proj_ok`, `proj_bad`, `shared` |
| `tests/test_docs_examples.py` | ví dụ trong `docs/*.md` (mục 2) |
| `tests/test_service.py`, `test_cli.py`, `test_web.py`, `test_auth.py`, `test_supervisor.py`, `test_migrate.py`, `test_bench_smoke.py` | lớp service, CLI, web API, xác thực, supervisor, migrate, harness bench ([19 §1](19-kiem-thu-va-benchmark.md#1-bộ-test-tự-động)) |

Thời gian (nhắc lại, mute flapping, hết `expire`...) chạy trên `FakeClock`, vài mili giây.

Quy tắc: đổi hành vi engine/state machine ⇒ thêm test mới; đổi hành vi nhìn thấy được ⇒ sinh lại tài liệu (mục 2).

## 2. Test ví dụ trong tài liệu

`tests/test_docs_examples.py` giữ cho `docs/*.md` không nói sai:

1. Mọi block ```` ```yaml ```` có dòng đầu `# example: rule`, `# example: main` hoặc `# example: notify` được nạp bằng
   `alm.config.load_project` rồi `alm.config.lint`. **Không lỗi, không cảnh báo**; nếu tài liệu có giải thích cảnh báo thì ghi
   `# example: rule allow-warnings`.
   - `rule`: mỗi block là một project riêng (notify/datasource giả cố định trong test). Các block của `06-rule-mau.md` còn được nạp
     chung một project để bảo đảm `id` không trùng.
   - `main`: nạp với `notify.yml` giả có các tên `team`, `ceph-team`, `platform-ops`...
   - `notify`: nạp với `main.yml` tối thiểu.
2. Mọi marker `<!-- gen sim ... -->` / `<!-- gen notify ... -->` / `<!-- gen tg ... -->` được theo sau bởi khối ```` ```text ````.
   Khối đó phải bằng đúng đầu ra hiện tại của code:
   - `sim`: bảng timeline của `alm.statemachine.simulate` (từng loop một);
   - `notify`: tin render thật của `Notifier` (route + digest + sink, không mạng);
   - `tg`: body JSON mà `TelegramChannel.send` sẽ POST (transport giả).

Sau khi đổi hành vi: chạy `python tests/test_docs_examples.py --regen` để viết lại các khối `text` rồi **đọc lại diff** (khối đổi
có thể làm lời văn quanh nó sai).

Marker một dòng, ví dụ:

```
<!-- gen sim rule=t-pool values="50 80 80 80 80 80 50" interval=30 settings=band_change:both hold=3:inhibited baseline=1 -->
```

`rule=` là `id` của một block `# example: rule` ở bất kỳ file docs nào; `-` trong `values` = series vắng.

## 3. Mô phỏng rule

`alm.statemachine.simulate(rule, values, interval_s, settings, ...)` chạy đúng hàm `step()` mà engine dùng trên một chuỗi
giá trị (`None` = vắng) và trả danh sách dòng (`loop`, `t`, `value`, `band`, `state`, `messages`). Không cần Prometheus. Giới hạn:
mô phỏng một series, một group giả (`SIM`); không có silence/route thật; chuỗi "No data" hiển thị giá trị cuối chưa định dạng.

```python
from alm import config, statemachine
rule = config.Rule.from_dict({"id": "r", "query": "x", "levels": {80: "warning"}, "unit": "%", "for": "1m"})
for row in statemachine.simulate(rule, [50, 90, 90, 90, 50, 50, 50], 30):
    print(row.loop, row.value, row.band, row.state, row.messages)
```

## 4. Các lớp kiểm thử khác

| Cần | Cách |
|---|---|
| timeline từ CLI, không cần Prometheus | `alm rule simulate ID --values "..."`, kịch bản cha → con `alm sim FILE.yml` ([17 §5](17-cli-alm.md#5-rule)); trên web: trang Rules (tab Simulate) và Test lab ([11](11-giao-dien-web.md)) |
| query thật, không đổi state, không gửi | `alm rule test ID [--group G]` |
| tin Telegram thật tới chat thử | `alm notify test NAME [--message TEXT]` |
| chạy engine với Prometheus giả | `tests/fake_prometheus.py` (`FakePrometheus`) trong test tích hợp; farm giả quy mô lớn trong `bench/` |
| đo hiệu năng | `bench/run_bench.py` ([19 §3](19-kiem-thu-va-benchmark.md#3-benchmark-engine-bench)) |
| toàn hệ thống bằng tiến trình thật | `bench/e2e_lab.py` ([19 §4](19-kiem-thu-va-benchmark.md#4-e2e-toàn-hệ-thống-benche2e_labpy)) |

Bộ test mở rộng (service, CLI, web, supervisor, migrate, bench smoke) và số kết quả đã ghi nhận: [19](19-kiem-thu-va-benchmark.md).
