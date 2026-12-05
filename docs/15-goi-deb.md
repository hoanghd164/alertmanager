# 15 · Đóng gói và cài đặt thủ công

**Đóng gói `.deb`: chưa làm (quyết định 2026-12-05).** Chưa có gói `.deb` cho `alm`. Thư mục `packaging/`, `build-deb.sh`, `release.sh`,
`deploy.sh` và `dist/tgalert_1.0.0_amd64.deb` là của engine cũ (`tgalert`), **không** dùng cho `alm` và không được kiểm chứng với `alm`.
Khi nào làm lại sẽ ghi vào đây; trước đó cài từ mã nguồn như dưới.

## 1. Bố cục cài đặt thủ công

```
/opt/alm/                    <base> = $ALM_HOME (thư mục chứa package `alm`, hoặc đặt ALM_HOME)
  alm/                       mã nguồn (package Python)
  bin/alm                    launcher (dùng venv/bin/python nếu có)
  venv/                      virtualenv: flask, requests, pyyaml, ruamel.yaml, (waitress)
  config/                    $ALM_CONFIG: projects.yml, <project>/main.yml, notify.yml, rules/*.yml
  db/                        <project>.sqlite (+ -wal, -shm), supervisor.json, .web_secret, backup/
  log/                       <project>.log, supervisor.log
```

Chuẩn bị (ví dụ; đường dẫn và tên user tuỳ bạn):

```bash
sudo useradd --system --home-dir /opt/alm --shell /usr/sbin/nologin alm
sudo mkdir -p /opt/alm && sudo chown alm:alm /opt/alm
# lấy mã nguồn vào /opt/alm (rsync/git); từ Mac nhớ COPYFILE_DISABLE=1 nếu dùng tar
sudo -u alm python3 -m venv /opt/alm/venv
sudo -u alm /opt/alm/venv/bin/pip install flask requests pyyaml ruamel.yaml waitress
sudo -u alm mkdir -p /opt/alm/config /opt/alm/db /opt/alm/log
sudo chmod 700 /opt/alm/db                 # chứa .web_secret và DB
```

Không dùng `requirements.txt` ở thư mục gốc cho `alm`: file đó còn `pymongo` của engine cũ. Thư viện `alm` import thực tế: `flask`, `requests`, `yaml`
(PyYAML), `ruamel.yaml`; `waitress` tuỳ chọn. Python ≥ 3.8 (đã chạy test trên 3.10 và 3.12).

Sau đó tạo `config/projects.yml` và project đầu tiên (`alm project create`, hoặc sao chép/`alm config migrate`, [18](18-migrate-tu-ban-cu.md)), rồi:

```bash
sudo -u alm env ALM_HOME=/opt/alm /opt/alm/bin/alm config check
sudo chmod 600 /opt/alm/config/<project>/notify.yml        # chứa bot token
```

## 2. systemd unit mẫu (chưa kiểm chứng)

Hai unit dưới đây là **ví dụ**, chưa được cài thử trên máy thật. Hãy kiểm bằng `systemd-analyze verify` và `systemd-analyze security` trước khi dùng.

`/etc/systemd/system/alm-supervisor.service` (engine cho mọi project `enabled`):

```ini
[Unit]
Description=alm alert engine supervisor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=alm
Group=alm
Environment=ALM_HOME=/opt/alm
WorkingDirectory=/opt/alm
ExecStart=/opt/alm/bin/alm supervisor
Restart=on-failure
RestartSec=5
# supervisor gửi SIGTERM cho engine, chờ tối đa 15 s trước khi SIGKILL; engine flush state/queue (<= 10 s)
TimeoutStopSec=30
KillMode=mixed

# hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/alm/db /opt/alm/log /opt/alm/config
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictRealtime=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
LockPersonality=true
SystemCallArchitectures=native
UMask=0077

[Install]
WantedBy=multi-user.target
```

`/etc/systemd/system/alm-web.service`:

```ini
[Unit]
Description=alm web console
After=network-online.target

[Service]
Type=simple
User=alm
Group=alm
Environment=ALM_HOME=/opt/alm
WorkingDirectory=/opt/alm
ExecStart=/opt/alm/bin/alm web --host 127.0.0.1 --port 8080
Restart=on-failure
RestartSec=5

NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
# web ghi: DB (users, silences, control, audit), file YAML qua writer có backup
ReadWritePaths=/opt/alm/db /opt/alm/log /opt/alm/config
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
LockPersonality=true
UMask=0077

[Install]
WantedBy=multi-user.target
```

Ghi chú:

- `ReadWritePaths` phải gồm `config/` vì web/CLI ghi YAML (có `.backup/`, `.lock`, file tạm cùng thư mục). `ProtectSystem=strict` chặn mọi chỗ khác.
- Hai dịch vụ dùng chung DB SQLite (WAL) nên phải cùng user và cùng `ALM_HOME`.
- Log của `alm web` đi ra stderr ⇒ journald (`journalctl -u alm-web`); supervisor vừa ghi `log/supervisor.log` vừa ra stderr.
- **Không** chạy `alm engine run -p X` (hoặc `run.py`) song song với supervisor đã bật `X`: gửi tin trùng.
- Bật: `sudo systemctl daemon-reload && sudo systemctl enable --now alm-supervisor alm-web`. Kiểm sau cài: `alm status`, `alm health`, mở console (đổi mật khẩu `admin`).
- Nếu engine cần ra internet qua proxy, đặt trong `main.yml` (`telegram_proxies`/`datasource_policy.proxies`, [04](04-cau-hinh.md)), không phải ở unit.

## 3. Nâng cấp và gỡ

- Nâng cấp: dừng `alm-supervisor`, thay mã nguồn trong `/opt/alm/alm`, giữ `config/` và `db/`, `alm config check`, khởi động lại ([14 §4](14-van-hanh.md#4-nâng-cấp)).
  Sao lưu trước: `alm db backup`, và `config/`.
- Gỡ: dừng và `disable` hai dịch vụ, xoá unit, xoá `/opt/alm` (**sau khi** sao lưu `config/` và `db/` nếu còn cần lịch sử endpoint/silence/user).
