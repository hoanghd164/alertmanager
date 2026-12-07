# 02 · Cài đặt và chạy

## 1. Yêu cầu

| Mục | Giá trị |
|---|---|
| Python | 3.8 trở lên (Ubuntu 22.04: 3.10; máy dev Mac: 3.12) |
| Thư viện bắt buộc | `requests`, `pyyaml`, `ruamel.yaml` (ghi YAML giữ comment) |
| Thư viện cho web | `flask`; `waitress` nếu có thì dùng, không thì werkzeug (chưa kiểm chứng, theo spec API) |
| Tuỳ chọn | `orjson` (parse JSON Prometheus nhanh hơn; không có thì dùng `json`) |
| SQLite | ≥ 3.24 (WAL) |
| Mạng | engine → Prometheus (`host:port` của từng replica), engine → `api.telegram.org` (hoặc qua proxy) |

## 2. Cấu hình tối thiểu

Một project cần ba file. Ví dụ chạy được (token và chat id là giá trị giả; thay bằng của bạn).

`config/<project>/main.yml`:

```yaml
# example: main
default:
  interval: 30
  datasource_notify: platform-ops
  rule_defaults:
    for: 2m
    notify: team
datasources:
  prometheus:
    CEPH-HCM01: ["10.0.0.1:9095", "10.0.0.2:9095", "10.0.0.3:9095"]
  canary:
    CEPH-HCM01: ['count(ceph_health_status)']
```

`config/<project>/notify.yml`:

```yaml
# example: notify
channels:
  tg-main:
    type: telegram
    bot_token: "123456:REPLACE-WITH-YOUR-BOT-TOKEN"
receivers:
  ops: {channel: tg-main, chat_id: -1001234567890, topic_id: 12}
groups:
  team: [ops]
  platform-ops: [ops]
contacts:
  hoanghd3: "@hoanghd3"
```

`config/<project>/rules/common.yml`:

```yaml
# example: rule
rules:
  - id: quick-start-cpu
    title: CPU used
    query: 100 - avg by (hostname) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100
    levels: {85: warning, 95: critical}
    unit: '%'
    for: 5m
    message: "CPU {{ labels.hostname }} {{ value }}{{ unit }}"
```

Bot token: không đưa vào git, memory hay tài liệu. `notify.yml` chứa token, giữ quyền đọc hạn chế.

## 3. Kiểm tra cấu hình trước khi chạy

Load + lint bằng API Python (không cần CLI, không cần mạng):

```bash
cd /path/to/alertmanager
python - <<'PY'
from alm import config
p = config.load_project("config/vng")        # ConfigError nếu có lỗi (liệt kê TẤT CẢ lỗi một lần)
errors, warnings = config.lint(p)
print("errors:", errors)
print("warnings:", warnings)
PY
```

- `load_project` kiểm cú pháp, kiểu, tên, khoá bắt buộc.
- `lint` kiểm ngữ nghĩa: notify name tồn tại, `depends_on` (vòng, id lạ), regex `groups`, `unit` thiếu,
  `hysteresis` so với khoảng cách ngưỡng, `for` so với `every`, placeholder lạ...
- Engine lúc khởi động và lúc hot reload **từ chối** config có lỗi lint; cảnh báo chỉ ghi log.

Cách nhanh nhất là CLI (thay cho đoạn Python): `alm config check` (thêm `--no-network` để không thăm dò Telegram/Prometheus) và `alm rule lint`.
Exit code `0` = sạch, `1` = có cảnh báo (`[WARN]`), `2` = có lỗi (`[FAIL]`), `3` = sai cách dùng. Đầu ra mẫu: [17 §4](17-cli-alm.md#4-config).

## 4. Chạy

Engine chạy một project: `alm.runtime.run_engine(project_dir)` (nạp config, mở DB, tạo
`DatasourceManager` + `Notifier`, chạy `Engine.run_forever()`; SIGTERM/SIGINT dừng êm, flush state và
queue).

Các cách chạy (tham chiếu: [17 §10](17-cli-alm.md#10-điều-khiển-engine)):

| Lệnh | Việc |
|---|---|
| `alm engine run -p <project>` | một engine ở foreground (thử nghiệm, hoặc làm `ExecStart`); dừng bằng SIGTERM/Ctrl+C |
| `alm supervisor` | một engine con cho **mỗi project `enabled`**; hot reload `projects.yml`; engine chết thì khởi động lại với backoff 5 → 60 s; engine treo thì bị kill và dựng lại; ghi `log/supervisor.log` |
| `alm web [--host H] [--port P]` | web console, mặc định của code là `127.0.0.1:8080` ([11](11-giao-dien-web.md)); `DEPLOY.md` (triển khai lab 248) đặt `--port 8780` vì 8080 bị chiếm |

Cài đặt: từ mã nguồn + virtualenv (từng bước: [DEPLOY.md](../DEPLOY.md)), kèm systemd unit mẫu có user riêng và hardening (chưa kiểm chứng) ở [15](15-cai-dat-thu-cong.md).
Kiểm sau cài: `alm config check`, `alm status`, `alm health`. Gỡ cài đặt: dừng dịch vụ rồi xoá thư mục cài đặt sau khi sao lưu `config/` và `db/` ([15 §3](15-cai-dat-thu-cong.md#3-nâng-cấp-và-gỡ)).

Quy tắc an toàn:

- Không chạy hai engine cho cùng một project (gửi tin trùng, tranh ghi DB). SQLite chỉ cho một writer
  có ý nghĩa.
- Lần chạy đầu của mỗi (rule, group) áp dụng `startup.silence_existing` (mặc định bật): series đã xấu sẵn
  được ghi nhận im lặng, không gửi tin. Xem [07 §8](07-co-che-canh-bao.md#8-baseline-và-quiet) và
  [16](16-flow-levels-states.md).
- Đang thử nghiệm: đặt `msg.send_msg: false` để engine chạy đủ mọi bước nhưng không gửi gì ra Telegram.
  Mọi tin vẫn được render (và ghi nhận trong ring `recent` của notifier).

## 5. Biến môi trường

| Biến | Tác dụng |
|---|---|
| `ALM_HOME` | thư mục gốc (chứa `db/`, `log/`, `config/`); mặc định thư mục cha của package `alm` |
| `ALM_CONFIG` | thư mục config; mặc định `$ALM_HOME/config` |
| `ALM_PROJECT` | project mặc định cho CLI |

## 6. Chạy bộ test

```bash
~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests
```

Xem [13](13-kiem-thu.md).
