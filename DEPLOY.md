# Deploy alm: từ máy trống đến service chạy

Máy đích: Linux có systemd (Ubuntu 22.04 hoặc tương đương), chạy bằng root. Làm theo thứ tự, bước nào không đúng "Kỳ vọng" thì dừng.

Một máy chạy **một** supervisor (`alm-supervisor`, mỗi project đã bật một engine con) và **một** web console (`alm-web`). Hai dịch vụ cùng user `alm`, cùng `ALM_HOME`, dùng chung DB SQLite. Thêm project = làm lại bước 5, 6, 9 (xem mục 13).

> ⚠️ Không chạy `alm engine run -p X` bằng tay song song với supervisor đã bật `X`: tin gửi trùng. Bước 8 đầu tiên chạy ở chế độ **không gửi** (`send_msg: false`), bật gửi thật ở bước 9.

> ⚠️ Chưa kiểm chứng trên máy thật: các unit systemd (bước 7) và cách vào web qua SSH tunnel. Đã kiểm chứng bằng test và benchmark: engine, CLI, web (xem `docs/18-kiem-thu-va-benchmark.md`).

## 0. Biến dùng chung

```bash
cat > /root/env-alm.sh <<'EOF'
export H=/etc/alm                                   # ALM_HOME: config, db, log, venv (code is the git checkout in $H/app)
export N=VNG                                        # project name: config/$N/, db/$N.sqlite
export PROM1=10.10.16.16:9090                          # Prometheus replicas of ONE cluster: 1 to 3 values
export PROM2=''                                     # optional (leave empty if the cluster has one replica)
export PROM3=''                                     # optional
export CLUSTER=COMMON                           # datasource group name
export BOT_TOKEN='123456:REPLACE-WITH-YOUR-BOT-TOKEN'   # placeholder: install passes with it, real token is set in step 9
export CHAT_ID='-4055206284'                        # placeholder is fine, real chat id is set in step 9
export TOPIC_ID=''                                  # forum topic, empty if none
export REPO=https://github.com/hoanghd164/alertmanager.git
EOF
chmod 600 /root/env-alm.sh                          # may hold the token
. /root/env-alm.sh
echo "$H | $N | $CLUSTER | $PROM1 $PROM2 $PROM3"
```

Các giá trị mặc định ở trên đủ để cài và chạy (chế độ **không gửi tin**). Bot, chat và địa chỉ Prometheus thật có thể điền ngay ở đây hoặc **sửa sau ở bước 9**; không cần điền trước. Nếu có sẵn token thật thì sửa `BOT_TOKEN` trước khi nạp file, và xoá file env sau bước 5 (token đã nằm trong `notify.yml`).

## 1. Kiểm tra môi trường

```bash
python3 --version                                            # >= 3.8
python3 -c 'import hashlib; hashlib.scrypt; print("scrypt ok")'
python3 -c 'import sqlite3; print(sqlite3.sqlite_version)'   # >= 3.24
python3 -m venv --help >/dev/null && echo venv ok            # else: apt install python3-venv
timedatectl show -p NTPSynchronized --value                  # yes
for p in $PROM1 $PROM2 $PROM3; do curl -s -o /dev/null -w "$p %{http_code}\n" --max-time 5 http://$p/-/ready; done
curl -s -o /dev/null -w "telegram %{http_code}\n" --max-time 8 https://api.telegram.org    # 302 or 200 (404 is also reachable)
df -h /opt
```

Kỳ vọng: Python >= 3.8 có `scrypt`, SQLite >= 3.24, NTP `yes`, mỗi Prometheus đã khai trả `200`, Telegram truy cập được. Máy không ra thẳng Telegram (curl timeout) thì phải đặt `telegram_proxies` ở bước 9; biến `HTTP_PROXY` của hệ thống hay unit **không có tác dụng** vì alm tắt `trust_env`. Chưa có Prometheus hay Telegram thật thì bỏ qua hai dòng `curl` tương ứng và sửa ở bước 9.

## 2. User và thư mục

```bash
id alm >/dev/null 2>&1 || useradd --system --home-dir "$H" --shell /usr/sbin/nologin alm
mkdir -p "$H"/{config,db,log}
chown -R alm:alm "$H"
chmod 700 "$H/db"                                   # DB + .web_secret
ls -ld "$H" "$H"/*
```

## 3. Cài code và virtualenv

Repo private: trên máy đích dùng deploy key hoặc token ở credential helper. Không dán token vào URL.

```bash
apt update && apt install -y git python3-venv
[ ! -e "$H/app" ] && git clone "$REPO" "$H/app"       # code = a git checkout, so updates are `git pull` (see "Cập nhật code")
git -C "$H/app" log --oneline -1                      # must equal the commit you pushed
(cd / && runuser -u alm -- python3 -m venv "$H/venv")
runuser -u alm -- "$H/venv/bin/pip" install -r "$H/app/requirements.txt" waitress     # waitress: optional production WSGI server for the web console
runuser -u alm -- "$H/venv/bin/python" -c 'import flask, requests, yaml, ruamel.yaml; print("deps ok")'
ls "$H" "$H/app/bin"
```

Bố cục: code ở `$H/app` (chủ sở hữu root, chỉ đọc với user `alm`), còn `config/`, `db/`, `log/`, `venv/` nằm ngay dưới `$H` và **không bị `git pull` đụng tới**. Code do root clone và pull nên dịch vụ không ghi được vào thư mục code.

## 4. Lệnh `alm` cho root

Engine/web chạy bằng user `alm`; nếu root chạy `alm` trực tiếp, file DB (`-wal`, `-shm`) và YAML mới sẽ thuộc root và service sẽ không ghi được. Wrapper luôn chạy bằng user `alm`:

```bash
id alm && test -x "$H/app/bin/alm"                      # user from step 2 and code from step 3 must exist first
cat > /usr/local/bin/alm <<EOF
#!/bin/sh
# root -> run as user alm (runuser needs no password and no sudo); alm itself -> run directly
if [ "\$(id -u)" = 0 ]; then exec runuser -u alm -- env ALM_HOME=$H $H/app/bin/alm "\$@"; fi
exec env ALM_HOME=$H $H/app/bin/alm "\$@"
EOF
chmod 755 /usr/local/bin/alm
cat /usr/local/bin/alm
alm version
```

Lưu ý: vì wrapper chạy bằng user `alm`, mọi đường dẫn ghi file (ví dụ `alm db backup --dest ...`) phải nằm chỗ user `alm` ghi được (dưới `$H`, ví dụ `$H/db/backup/`); muốn lưu ở nơi khác (`/root`...) thì `cp` bằng root sau đó.

Kỳ vọng: `alm 2.0.0` (hoặc phiên bản hiện tại).

## 5. Project và config

`alm project create` tạo project ở trạng thái **tắt** (kèm `projects.yml`). Ghi đè `main.yml`, `notify.yml`, `rules/common.yml` bằng nội dung dưới (không ghi đè nếu đã có).

```bash
(
set -e
test -n "$N"; test -n "$CLUSTER"; test -n "$BOT_TOKEN"; test -n "$CHAT_ID"; test -n "$PROM1"   # defaults from step 0 are enough
[ ! -d "$H/config/$N" ]                               # never overwrite a project
PL=$(for p in $PROM1 $PROM2 $PROM3; do printf '"%s", ' "$p"; done); PL="[${PL%, }]"      # 1 to 3 replicas
alm project create "$N"
D=$H/config/$N
cat > $D/main.yml <<'EOF'
default:
  interval: 30
  config_files: [rules/common.yml]
  startup: {silence_existing: true}      # first loop: already-bad series are recorded quietly
  msg: {send_msg: false}                 # DRY: renders and records, sends nothing (turned on in step 9)
  datasource_notify: platform-ops
  rule_defaults:
    for: 2m
    every: 30s
    notify: team
datasources:
  prometheus:
    __CLUSTER__: __PROMS__
  canary:
    __CLUSTER__: ['count(up)']
EOF
cat > $D/notify.yml <<'EOF'
channels:
  tg-main: {type: telegram, bot_token: "__BOT_TOKEN__"}
receivers:
  ops: {channel: tg-main, chat_id: __CHAT_ID__}
groups:
  team: [ops]
  platform-ops: [ops]
contacts: {}
EOF
cat > $D/rules/common.yml <<'EOF'
rules:
  - id: node-cpu-used
    title: CPU used
    query: 100 - avg by (hostname) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100
    levels: {85: warning, 95: critical}
    unit: '%'
    for: 5m
    message: "CPU {{ labels.hostname }} {{ value }}{{ unit }}"
EOF
sed -i -e "s#__CLUSTER__#$CLUSTER#g" -e "s#__PROMS__#$PL#" $D/main.yml
sed -i -e "s#__BOT_TOKEN__#$BOT_TOKEN#" -e "s#__CHAT_ID__#$CHAT_ID#" $D/notify.yml
[ -z "$TOPIC_ID" ] || sed -i "s#chat_id: $CHAT_ID}#chat_id: $CHAT_ID, topic_id: $TOPIC_ID}#" $D/notify.yml
! grep -qE '__(CLUSTER|PROMS|BOT_TOKEN|CHAT_ID)__' $D/main.yml $D/notify.yml    # every placeholder was replaced
chown -R alm:alm $D; chmod 600 $D/notify.yml
ls -l $D $D/rules
)
[ $? = 0 ] && echo "STEP 5 OK" || echo "STEP 5 REFUSED: a check above failed; nothing was overwritten"
alm project enable "$N" && alm project default "$N" && alm project list
```

Kỳ vọng: `STEP 5 OK`, `alm project list` hiện `$N  yes  *`, và `grep -A3 prometheus: $H/config/$N/main.yml` hiện đúng danh sách replica đã khai. Token, chat id và Prometheus đang là giá trị mặc định thì **bình thường**: sửa ở bước 9. Rule trên là mẫu CPU; thay bằng rule thật của bạn (`docs/05-viet-rule.md`, mẫu: `docs/06-rule-mau.md`).
## 6. Kiểm config

```bash
alm config check --no-network; echo "exit=$?"
alm rule lint; echo "exit=$?"
alm notify list
```

Kỳ vọng: không có `[FAIL]` ở bản `--no-network`. `[WARN] state db database not found` là bình thường trước lần chạy đầu. Token chỉ hiện dạng `123456...UVWX`. Exit 2 (có FAIL) thì sửa config rồi chạy lại, không sang bước sau.

Bản đầy đủ `alm config check` (thăm dò Telegram `getMe` và từng Prometheus) chỉ chạy khi đã điền token và địa chỉ thật: làm ở bước 9. Với giá trị mặc định nó báo lỗi `getMe` và endpoint down, đó không phải lỗi cài đặt.

## 7. systemd

```bash
cat > /etc/systemd/system/alm-supervisor.service <<EOF
[Unit]
Description=alm alert engine supervisor
After=network-online.target time-sync.target
Wants=network-online.target

[Service]
Type=simple
User=alm
Group=alm
Environment=ALM_HOME=$H
WorkingDirectory=$H/app
ExecStart=$H/app/bin/alm supervisor
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
KillMode=mixed
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$H/db $H/log $H/config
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
EOF
cat > /etc/systemd/system/alm-web.service <<EOF
[Unit]
Description=alm web console
After=network-online.target time-sync.target

[Service]
Type=simple
User=alm
Group=alm
Environment=ALM_HOME=$H
WorkingDirectory=$H/app
ExecStart=$H/app/bin/alm web --host 127.0.0.1 --port 8780
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$H/db $H/log $H/config
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
LockPersonality=true
UMask=0077

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemd-analyze verify /etc/systemd/system/alm-supervisor.service /etc/systemd/system/alm-web.service
```

Kỳ vọng: `systemd-analyze verify` không in lỗi. `ReadWritePaths` phải có `config/` vì web/CLI ghi YAML.

## 8. Chạy thử không gửi (dry)

`send_msg: false` đang bật từ bước 5: engine đánh giá, ghi state và render tin nhưng không gửi gì ra Telegram.

```bash
systemctl enable --now alm-supervisor
sleep 40
systemctl status alm-supervisor --no-pager | head -12
alm status; echo "exit=$?"
alm health detail; echo "exit=$?"
alm endpoint list
alm alert list --limit 20
alm logs engine -n 30
```

Kỳ vọng:
- `alm status`: `engine pid ..., up ...`, `sender: ... sent 0 failed 0`. Với địa chỉ Prometheus thật: `HEALTH_OK`, mỗi group có đúng 1 endpoint leader. Với địa chỉ mặc định chưa thật: `HEALTH_ERR` kiểu `DS_...` (endpoint down) là **bình thường**; điều cần thấy là engine `up` và không `NOT RUNNING`.
- `alm endpoint list`: đúng số endpoint đã khai (1 replica: 1 `active`, `HEALTH_OK` vẫn bình thường; 3 replica: 1 `active`, 2 `standby`).
- Lần chạy đầu series đã xấu được ghi **im lặng** (baseline), nên không có tin nào.
- Không có `ERROR` trong `alm logs engine`.
- `ls -l $H/db` có `$N.sqlite` thuộc user `alm`.

Chờ ít nhất một vòng 30 s sau khi bật; `alm status` thấy `NOT RUNNING` thì xem `journalctl -u alm-supervisor -n 50`.

## 9. Điền config thật và bật gửi

Các giá trị mặc định ở bước 0 chỉ để cài và chạy thử. Đổi sang giá trị thật bằng **một trong hai cách** (không cần cài lại, không cần restart):

**Cách A: trên web** (sau bước 10, đăng nhập admin)
- **Notify → Bots**: sửa bot `tg-main`, dán token thật (để trống ô token = giữ token cũ). Nút *Check getMe* phải báo OK.
- **Notify → Receivers**: sửa `ops`, đặt chat id và topic thật.
- **Endpoints & targets → Datasources**: sửa group `CEPH-HCM01`, thêm/xoá/sửa endpoint Prometheus thật, nút *Probe*.
- **Settings → Sender → Send messages**: bật công tắc `send_msg` (lưu là có hiệu lực, không cần restart). Hoặc sửa `main.yml` (xem dưới).

**Cách B: sửa file** (web tự hot reload khi sửa qua web; sửa file tay thì reload như dưới)

```bash
nano "$H/config/$N/notify.yml"      # bot_token, chat_id, topic_id (keep chmod 600, owner alm)
nano "$H/config/$N/main.yml"        # datasources.prometheus.<group>: [host:port, ...]
chown alm:alm "$H/config/$N/"*.yml; chmod 600 "$H/config/$N/notify.yml"
alm config check --no-network; echo "exit=$?"
alm config check; echo "exit=$?"    # real probe: Telegram getMe and every Prometheus must pass
alm engine reload --wait
```

**Máy không ra thẳng Telegram** (`curl https://api.telegram.org` timeout, `config check` báo `getMe: ConnectTimeout`): đặt proxy HTTP trong `main.yml`, dưới `default:`. Bot `tg-main` đã dùng `proxy: default` nên tự theo khối này:

```yaml
  telegram_proxies: {enable: true, ipaddr: 10.0.0.5, port: 3128}     # your HTTP proxy
```

Rồi `alm config check` lại: dòng `[PASS] bot tg-main` phải hiện. Chưa qua được thì chưa bật gửi.

Rồi bật gửi và thử:

```bash
alm notify test ops --message "alm deploy test"     # test messages are really sent even while send_msg is false
sed -i 's/send_msg: false/send_msg: true/' "$H/config/$N/main.yml"
alm engine reload --wait                            # send_msg only gates ALERTS from now on
alm notify test ops --message "alm deploy test"     # a real message must arrive in the chat
alm status
```

Kỳ vọng: `alm config check` đầy đủ không còn `[FAIL]`, sau khi bật, tin `[TEST] alm deploy test` đến đúng chat/topic, `alm status` vẫn `HEALTH_OK`, `sender: failed 0`. Không thấy tin: `alm notify list` (đúng chat_id?), `alm logs engine --level warning`. Lỗi sai cú pháp config thì reload bị từ chối và engine **giữ config cũ** (`alm health` báo `cfg_error`).

Thử một alert thật (tuỳ chọn): sửa một ngưỡng rule thấp xuống, chờ `for` + 1-2 vòng, kiểm `alm alert list --firing` và tin Telegram, rồi trả ngưỡng về. Series đã xấu ngay từ vòng đầu sẽ im lặng (baseline); chỉ chuyển trạng thái sau đó mới báo.

## 10. Web console

```bash
ss -ltn | grep ':8780' || echo "8780 free"      # the port must be free (shared host: another service may use it); else change --port in alm-web.service + daemon-reload
systemctl enable --now alm-web
sleep 3
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8780/        # 200 or 302
journalctl -u alm-web -n 10 --no-pager
```

Web bind `127.0.0.1`: vào từ máy bạn bằng SSH tunnel, không mở cổng ra mạng:

```bash
ssh -p <ssh-port> -L 8780:127.0.0.1:8780 root@<máy-đích>     # then open http://127.0.0.1:8780 on your Mac
```

Đăng nhập lần đầu `admin` / `admin`, hệ thống bắt đổi mật khẩu ngay. Hoặc đặt mật khẩu trước bằng CLI (≥ 12 ký tự, có chữ hoa, chữ thường, chữ số; không đưa mật khẩu vào tham số dòng lệnh):

```bash
read -rsp "admin password: " PW; echo
printf '%s\n' "$PW" | alm user passwd admin --password-stdin; unset PW
printf '%s\n' 'Abcdefghij12' | alm user add viewer1 --role viewer --password-stdin
alm user list
```

Kỳ vọng: đăng nhập được, trang Overview hiện project `$N`, mỗi panel có khối "Same from the CLI". Mở ra ngoài mạng (HTTPS reverse proxy) là việc riêng, chưa có hướng dẫn đã kiểm chứng.

### Cho máy khác vào web (không qua SSH tunnel)

Mặc định web chỉ nghe `127.0.0.1`. Hai cách mở ra mạng; **đổi mật khẩu `admin` trước** (xem trên).

**Cách 1: nghe trên một IP nội bộ cụ thể** (nhanh, HTTP thường: mật khẩu đi dạng chữ rõ trong mạng, chỉ dùng trong mạng tin cậy). Không dùng `0.0.0.0` nếu máy có IP public:

```bash
ip -4 -br addr                                         # pick the INTERNAL address, e.g. 10.10.99.248
sed -i 's/--host 127.0.0.1/--host 10.10.99.248/' /etc/systemd/system/alm-web.service
systemctl daemon-reload && systemctl restart alm-web
ss -ltn | grep ':8780'                                 # must show 10.10.99.248:8780, not 0.0.0.0
```

Từ máy khác: `http://10.10.99.248:8780`. Muốn chỉ vài máy được vào, thêm luật firewall **chỉ cho cổng 8780** (kiểm `ufw status` hoặc `iptables -S` trước; máy dùng chung với dịch vụ khác thì không đụng luật của họ).

**Cách 2 (khuyên dùng ngoài mạng nội bộ): HTTPS qua nginx.** Giữ `--host 127.0.0.1`, nginx nghe 443 và `proxy_pass http://127.0.0.1:8780`, đặt `web: {cookie_secure: true, trust_proxy: true}` trong `config/projects.yml` rồi restart `alm-web`. Cấu hình mẫu và lưu ý: `docs/11-giao-dien-web.md` §7 (chưa kiểm chứng; đổi cổng 8080 trong ví dụ thành 8780).

## 11. Test khởi động lại và chịu lỗi

```bash
systemctl restart alm-supervisor; sleep 45; alm status                   # engine back, state kept (no duplicate "New" alerts)
pkill -f "alm -p $N engine run"; sleep 20; alm status                   # supervisor restarts the engine (backoff 5 s)
journalctl -u alm-supervisor -n 20 --no-pager
```

⚠️ Reboot cả máy (chỉ khi máy này được phép khởi động lại; trên máy dùng chung thì bỏ qua và chỉ kiểm `systemctl is-enabled alm-supervisor alm-web` = `enabled`):

```bash
reboot
```

Sau reboot:

```bash
systemctl is-active alm-supervisor alm-web
alm status
```

Kỳ vọng: engine tự dựng lại, không có tin trùng vì state nằm trong SQLite, hai service `active` sau reboot.

## 12. Theo dõi vài ngày

```bash
alm status
alm health detail
alm endpoint stats
alm logs engine --level warning -n 50
alm db info
journalctl -u alm-supervisor -u alm-web --since "1 day ago" -p warning --no-pager | tail -30
```

Sao lưu DB định kỳ (an toàn khi engine chạy), ví dụ cron hằng ngày:

```bash
cat > /etc/cron.d/alm-backup <<EOF
15 3 * * * root /usr/local/bin/alm db backup >>/var/log/alm-backup.log 2>&1 && find $H/db/backup -type f -mtime +14 -delete || logger -t alm-backup "daily db backup or cleanup FAILED (see /var/log/alm-backup.log; old backups kept)"
EOF
alm db backup && ls -l "$H/db/backup"
```

Lưu ý: cron trên chỉ sao lưu project mặc định (thêm một dòng `alm db backup -p <tên>` cho mỗi project khác); dòng `find ... -mtime +14 -delete` xoá bản sao lưu quá 14 ngày; lỗi sao lưu được ghi vào `/var/log/alm-backup.log` và syslog (`logger -t alm-backup`), không bị nuốt. Cấu hình (settings, notify, rule) KHÔNG nằm trong DB: lấy bằng nút **Export config (.tar.gz)** ở Settings → Maintenance (file chứa bot token, giữ kín; không gồm DB, user, token API) và nạp lại bằng **Restore config from file**.

Kèm sao lưu `$H/config/` (chứa token, giữ quyền 600). `db/backup/` được dọn bởi dòng `find` trong cron ở trên (giữ 14 ngày).

## 13. Thêm project khác trên cùng máy

Đặt `N` và các giá trị mới trong file env (hoặc `export` lại), rồi làm lại **bước 5, 6, 9** (project mới là project **tắt** cho tới khi `alm project enable`). Supervisor tự khởi động engine mới (hot reload `projects.yml`), không cần restart. Mỗi project có DB, log và config riêng; đừng chạy hai engine cho cùng một project.

```bash
alm project list
alm -p <tên> status
```

## Điều khiển hằng ngày

```bash
alm status                                   # overview (exit 0/1/2 = OK/WARN/ERR)
alm alert list --firing                      # current alerts
alm silence add ... ; alm silence list       # mute alerts (see docs/17 §8)
alm engine pause   / alm engine resume       # stop/start SENDING (rules still evaluate)
alm engine reload --wait                     # apply config edits now (it also hot reloads on its own)
alm config check                             # always before and after editing config
```

## Cập nhật code

Sửa code trên Mac, `git push`, rồi trên máy đích:

```bash
git -C "$H/app" pull && git -C "$H/app" log --oneline -1
alm config check --no-network; echo "exit=$?"            # exit 2 -> do not restart, fix first
systemctl restart alm-supervisor alm-web
sleep 40; alm status
```

Chỉ restart khi code đổi (`.py`, web). Sửa config thì không cần pull hay restart (`alm engine reload --wait`). State nằm trong SQLite nên restart không làm mất alert đang mở.

Đổi `requirements.txt` thì cài lại thư viện trước khi restart:

```bash
runuser -u alm -- "$H/venv/bin/pip" install -r "$H/app/requirements.txt" waitress
```

Muốn lùi phiên bản: `git -C "$H/app" log --oneline -5`, `git -C "$H/app" checkout <commit>`, restart. Nếu bản mới đã nâng schema DB (log engine báo `database schema N is newer than this program`), phải khôi phục bản `alm db backup` chụp TRƯỚC khi nâng (xem docs/12 §5) — vì vậy luôn chạy `alm db backup` trước khi pull. Quay lại bản mới: `git -C "$H/app" checkout main && git -C "$H/app" pull`. `git pull` báo xung đột nghĩa là ai đó sửa tay file trong `$H/app`: không sửa code trực tiếp trên máy đích.

## Dừng khẩn cấp

```bash
alm engine pause                             # stop sending, engine keeps evaluating and recording
systemctl stop alm-supervisor                # stop everything; state stays in SQLite
# later
systemctl start alm-supervisor && alm engine resume
```

## Gỡ

```bash
systemctl disable --now alm-supervisor alm-web
F=alm-final-$(date +%Y%m%d).sqlite
alm db backup --dest "$H/db/backup/$F"                        # runs as user alm: it can only write under $H, not into /root
cp "$H/db/backup/$F" /root/$F && chmod 600 /root/$F           # copy as root
tar czf /root/alm-config-final.tgz -C "$H" config            # holds the bot token: keep private or destroy
rm -f /etc/systemd/system/alm-supervisor.service /etc/systemd/system/alm-web.service /etc/cron.d/alm-backup /usr/local/bin/alm
systemctl daemon-reload
```

⚠️ Xoá `$H` (code, config, DB, log) và user `alm` chỉ sau khi chắc đã lưu bản sao lưu ở trên: `rm -rf /opt/alm && userdel alm`.
