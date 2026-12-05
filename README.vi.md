# alm - engine cảnh báo Prometheus

[English](README.md) · **Tiếng Việt** · Tài liệu quản trị (chi tiết): [docs/](docs/README.md)

`alm` truy vấn Prometheus theo rule PromQL của bạn, giữ state machine cảnh báo cho từng series trong SQLite và gửi tin Telegram.
Có CLI (`alm`) và web console hai ngôn ngữ (EN/VI). Không dùng Prometheus Alertmanager, không cần file rule của Prometheus:
rule là các file YAML của project này, hot reload khi sửa (sửa tay, qua CLI hoặc trong console).

Cài từ mã nguồn: xem [DEPLOY.md](DEPLOY.md) (từng bước) và [docs/15](docs/15-cai-dat-thu-cong.md).

## Khái niệm trong mười dòng

1. **Project** = một thư mục `config/<project>/` (`main.yml`, `notify.yml`, `rules/*.yml`) với DB SQLite riêng `db/<project>.sqlite`; danh bạ ở `config/projects.yml`.
2. **Datasource group** = các replica Prometheus thay thế được cho nhau của một cluster; engine bầu một leader mỗi group (health, latency, query canary).
3. Mỗi `interval` giây engine chạy query của từng rule đến hạn, mỗi query một lần cho mỗi group, và phân loại từng series trả về.
4. **Rule** = query + cách phân loại: `levels` (số so với ngưỡng, có hysteresis) hoặc `states` (mã rời rạc) + nơi gửi.
5. Series `pending` trong `for` (đếm theo mẫu) rồi `firing`; đổi band, hồi phục, nhắc lại (`repeat`) và **No data** (series biến mất) do cùng một state machine quyết định.
6. Chống spam: digest, mute flapping, silence, `depends_on` (cha chết thì con im), baseline (lần chạy đầu im lặng), hàng đợi gửi có pacing.
7. **Notify** = bot (token) -> receiver (chat + topic) -> group (nhiều receiver); rule trỏ tới group hoặc receiver.
8. State chỉ nằm trong SQLite; engine là bên ghi duy nhất. CLI và web đọc, còn ghi thì xếp yêu cầu vào bảng `control` hoặc sửa file YAML.
9. `alm supervisor` chạy một engine cho mỗi project `enabled`; `alm web` phục vụ console.
10. Việc gì làm được trên console đều làm được bằng `alm` (rule, notify, datasource, settings, silence, state, project, DB, log). Quản lý user của console chỉ có trên CLI (`alm user ...`); console chỉ cho mỗi người đổi mật khẩu của mình.

## Chạy thử trên laptop (không cần Prometheus hay Telegram thật)

Yêu cầu: Python 3.8+ với `flask`, `requests`, `pyyaml`, `ruamel.yaml` (`waitress` tuỳ chọn). Đã thử trên Python 3.10 và 3.12.

```bash
python3 -m venv venv && ./venv/bin/pip install flask requests pyyaml ruamel.yaml waitress
export ALM_HOME="$PWD"                      # thư mục gốc: config/, db/, log/
alias alm="$PWD/bin/alm"                    # launcher: python -m alm từ thư mục này
```

Thử CLI trên fixture của test (project có bot token giả và rule không đụng mạng):

```bash
mkdir -p /tmp/alm-demo/config
cp -R tests/fixtures/proj_ok /tmp/alm-demo/config/demo
cp -R tests/fixtures/shared  /tmp/alm-demo/config/shared
printf 'default: demo\nprojects:\n  demo: {enabled: true}\n' > /tmp/alm-demo/config/projects.yml
export ALM_HOME=/tmp/alm-demo

alm config check --no-network               # PASS/WARN/FAIL từng mục, exit 0/1/2
alm rule lint                               # lint ngữ nghĩa rule
alm rule list
alm rule simulate pool-used --values "50, 80x4, 50x3"     # state machine với giá trị giả, không cần Prometheus
alm sim scenario.yml                        # kịch bản cha -> con (xem docs/17)
```

Xem engine chạy dưới tải với farm Prometheus giả và Telegram giả (đều là tiến trình cục bộ, cổng trống):

```bash
python bench/run_bench.py --groups 10 --rules 60 --total-series 50000 --duration 60 --interval 10
python bench/e2e_lab.py                     # cả hệ thống bằng tiến trình thật: 21 kiểm tra, exit 0 = qua hết
```

Chạy thật với Prometheus của bạn: tạo project (`alm project create TÊN`, sửa datasources trong `main.yml` và `notify.yml`), rồi `alm config check`,
`alm engine run -p TÊN` ở foreground (đặt `msg.send_msg: false` để chạy khô), và `alm web` cho console (đăng nhập đầu `admin` / `admin`, buộc đổi mật khẩu;
mặc định nghe `127.0.0.1:8080`).

## Cài từ mã nguồn

```bash
sudo useradd --system --home-dir /opt/alm --shell /usr/sbin/nologin alm
# đặt mã nguồn vào /opt/alm, rồi:
sudo -u alm python3 -m venv /opt/alm/venv
sudo -u alm /opt/alm/venv/bin/pip install flask requests pyyaml ruamel.yaml waitress
sudo -u alm env ALM_HOME=/opt/alm /opt/alm/bin/alm config check
```

Bố cục và systemd unit mẫu cho `alm supervisor` và `alm web` với user riêng và hardening (ví dụ, chưa kiểm chứng): [docs/15](docs/15-cai-dat-thu-cong.md).
Đừng chạy `alm engine run -p X` song song với supervisor đã chạy project `X` (gửi tin trùng).

## Chạy test

```bash
python -m unittest discover -s tests          # lúc viết: 375 test qua trên Python 3.12 (Mac) và 3.10 (máy lab)
python tests/test_docs_examples.py --regen    # sinh lại các khối ví dụ trong docs/ sau khi đổi hành vi
```

## Hiệu năng đã đo (chỉ báo)

Engine thật với farm Prometheus giả (`bench/`): trên Mac (Python 3.12), 10 group × 3 replica, 60 rule, ~50k series mỗi 10 s: loop p50 0,52 s / p95 0,76 s,
~7 % một core, RSS 44-95 MB; 20 × 3, 200 rule, ~199k series mỗi 15 s: p50 2,23 s / p95 3,56 s (3 loop ổn định), RSS tới 259 MB.
Trên máy lab dùng chung cùng cấu hình chậm hơn (trung bình 1,92 s và 9,9 s mỗi loop). Fetch (HTTP + parse JSON) chiếm phần lớn; evaluate chạy một luồng, tăng tuyến tính theo số series.
Điều kiện và lưu ý: [docs/18](docs/18-kiem-thu-va-benchmark.md).

## Tài liệu

| Tài liệu | Nội dung |
|---|---|
| [docs/README.md](docs/README.md) | mục lục và tra nhanh |
| [docs/17](docs/17-cli-alm.md) | tham chiếu CLI, đầu ra thật, exit code |
| [docs/11](docs/11-giao-dien-web.md) | web console: các trang, vai trò, bảo mật, reverse proxy nginx |
| [docs/04](docs/04-cau-hinh.md), [05](docs/05-viet-rule.md) | tham chiếu `main.yml`, viết rule |
| [docs/07](docs/07-co-che-canh-bao.md), [08](docs/08-chong-spam.md), [16](docs/16-flow-levels-states.md) | state machine, chống spam, vì sao có/không có tin |
| [docs/09](docs/09-nguon-du-lieu.md), [10](docs/10-notify.md) | datasource và failover, notify |
| [docs/12](docs/12-log-va-luu-tru.md), [14](docs/14-van-hanh.md) | log và lưu trữ, vận hành và xử lý sự cố |
| [docs/15](docs/15-cai-dat-thu-cong.md), [18](docs/18-kiem-thu-va-benchmark.md) | cài thủ công, test và benchmark |
| [docs/19](docs/19-huong-dan-theo-viec.md) | **hướng dẫn theo việc**: làm từng việc trên console và bằng CLI |
