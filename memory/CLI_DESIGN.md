# CLI `alm` (alertmanager) — thiết kế (2026-12-05, CHƯA code, chờ người dùng duyệt)

Mindset lấy từ dailybackup (`new/dailybackup_ver1/cli.py` + `tool.py`):
- Một lệnh, nhiều lệnh con (argparse). `-c` config, `-p` project (env `TGALERT_CONFIG`, `TGALERT_PROJECT`).
- **Lệnh đọc** mở SQLite `mode=ro`, không bao giờ ghi, chạy được khi engine đang chạy.
- **Lệnh thay đổi** không đụng trực tiếp state: ghi một yêu cầu vào bảng `control`, engine áp dụng ở loop kế tiếp (≤ interval). `--wait` chờ engine xác nhận.
- Thao tác nguy hiểm mặc định **dry-run**, cần `--yes` mới làm (như `dbk snaps cleanup --yes`).
- Mọi lệnh đọc có `--json` (cho script, Zabbix…). Màu chỉ khi TTY; `--no-color`.
- Exit code: 0 OK · 1 WARN · 2 ERR/CRIT · 3 lỗi dùng lệnh (để cron/Nagios dùng được).
- Bí mật (bot token, password) luôn che `123456:AAH…kE8`.
- Alias kiểu ceph: `alm -s` = `status`, `alm -w` = `watch`.

## Cây lệnh

```
alm
├─ status | -s                    tổng quan kiểu `ceph -s`         [--watch N]
├─ health [detail]                danh sách vấn đề có mã kiểu `ceph health detail`
├─ watch  | -w                    luồng sự kiện live kiểu `ceph -w` [--rule --group --kind --severity --loops]
├─ top                            bảng live: loop time, queue, top rule tốn thời gian
├─ config  check | show | diff    kiểm tra / xem (che secret) / so file vs đang chạy
├─ rule    list | show ID | find TEXT | lint [FILE]
│          test ID                chạy query thật 1 lần, in phân loại + "sẽ làm gì" (không đổi state, không gửi)
│          simulate ID            metric GIẢ, không cần Prometheus; in timeline quyết định [--values --series --send]
├─ sim     FILE.yml               kịch bản nhiều rule/series (vd node-down + depends_on), không cần Prometheus
├─ alert   list | show ID         [--firing --pending --nodata --silenced --inhibited --group]
├─ endpoint (alias ds)  list | show GROUP | check [GROUP] | maintenance GROUP EP --until | clear GROUP EP
│                       = các Prometheus mà engine hỏi (active/standby/cooldown/maint, latency, version, lý do chọn)
├─ target  summary | list [--group --job --down --host] | show HOST | coverage
│                       = scrape target của Prometheus (/api/v1/targets): node_exporter, ceph exporter… up/down,
│                         lỗi scrape, rule cha nào đang canh host đó; coverage = job không có rule cha
├─ notify  list | show NAME | test NAME [--message]
├─ silence list | add | rm ID
├─ state   orphans | prune --older 24h | reset [--rule ID]          (dry-run, --yes)
├─ engine  reload | pause | resume                                     (pause = không gửi tin, vẫn đánh giá)
├─ project list | enable | disable | default | create
├─ user    list | add | passwd | del | lock | unlock
├─ db      backup | migrate --from json|mongo | vacuum | info
├─ logs    [engine|web|supervisor] [-f]
└─ version
```

## Mã health (dùng cho `status`, `health detail`, web, `/metrics`)
| Mã | Mức | Khi nào |
|---|---|---|
| ENGINE_DOWN / ENGINE_STALLED | ERR | process không chạy / loop cuối quá 3×interval |
| LOOP_OVERRUN | WRN | loop chạy lâu hơn interval |
| STATE_DB_ERROR | ERR | không đọc/ghi được SQLite |
| DS_GROUP_DOWN | ERR | group không còn endpoint nào trả lời |
| DS_GROUP_DEGRADED | WRN | group có endpoint cooldown |
| DS_MAINTENANCE | INF | endpoint đang bảo trì |
| RULE_QUERY_FAILING | WRN | query bị từ chối ≥ N loop |
| RULE_SERIES_CAPPED | WRN | query vượt `max_series` |
| TG_QUEUE_BACKLOG | WRN | queue > 50% |
| TG_SEND_FAILING | ERR | gửi lỗi liên tục / bị 429 |
| CONFIG_RELOAD_FAILED | WRN | file trên đĩa lỗi, engine đang chạy config cũ |
| ALERTS_NODATA | INF | có alert ở trạng thái No data |
| ENGINE_PAUSED | WRN | đang pause gửi tin |

## Output mẫu

### `alm -s`
```
$ alm -s
  project : vng   engine pid 21877, up 3d 4h 12m   v1.1.0
  health  : HEALTH_WARN
            CEPH-HCM03: 1/3 endpoints down (cooldown)
            rule osd-latency: query rejected for 12 loops

  engine  : loop 30s · last 4s ago · took 1.87s (p95 2.31s, max 3.02s)
  sender  : telegram 8 workers · queue 0/1000 · sent 1h 37 · failed 1h 0 · 429 1h 0
  data    : 10 groups · 30 endpoints (10 active, 19 standby, 1 cooldown, 0 maint)
  targets : 812/820 up · 8 down (6 node, 1 blackbox, 1 ceph) · 1 job unwatched
  rules   : 64 enabled, 2 disabled · 412 queries/loop · 86,410 series
  alerts  : 7 firing (2 crit, 5 warn) · 2 pending · 1 nodata · 3 inhibited · 3 silenced
```

### `alm health detail`
```
HEALTH_WARN 2 problems
[WRN] DS_GROUP_DEGRADED: CEPH-HCM03 has 1/3 endpoints down
      10.166.30.13:9095  cooldown until 14:32:10  (3 fails, last: connect timeout 5s)
      active: 10.166.30.11:9095 (priority 10)
[WRN] RULE_QUERY_FAILING: osd-latency rejected by 10/10 groups for 12 loops (6m)
      HTTP 400: parse error at char 41: unexpected ")"
      file: config/vng/ceph.yml:88   fix then: alm rule lint config/vng/ceph.yml
```

### `alm -w`
```
$ alm -w --group CEPH-HCM01
-- watching vng (Ctrl+C to stop) --
14:20:31 CEPH-HCM01 🔥 ALERT     disk-used    ceph-hcm01-12 /var/lib/ceph   Disk used 91% (crit, band 90)   → ceph-team
14:21:01 CEPH-HCM01 ⚠️ PENDING   disk-used    ceph-hcm01-07 /               82% band 80 (1/4)
14:22:31 CEPH-HCM01 ⚠️ ALERT     disk-used    ceph-hcm01-07 /               Disk used 82% (warn, band 80)   → ceph-team
14:25:00 CEPH-HCM01 🔴 ALERT     node-down    ceph-hcm01-20                 Node is down (crit)             → ceph-team
14:25:00 CEPH-HCM01 ⛔ INHIBITED disk-used    ceph-hcm01-20 /               by node-down (no message)
14:25:00 CEPH-HCM01 ⛔ INHIBITED osd-up       ceph-hcm01-20 osd.161         by node-down (no message)
14:31:30 CEPH-HCM01 ✅ RESOLVED  node-down    ceph-hcm01-20                 Node is up · duration 6m 30s    → ceph-team
14:40:02 CEPH-HCM01 ❔ NODATA    osd-up       ceph-hcm01-05 osd.42          metric stopped, last value 0     → ceph-team
```
`--loops` thêm 1 dòng tóm tắt mỗi loop: `14:20:30 loop 8812 1.84s · 412q · 86,410 series · 1 sent`.

### `alm rule list`
```
ID              TITLE                     TYPE    GROUPS     EVERY  FIRING PEND NODATA  FILE
node-down       Node down                 state   .*         30s    0      0    0       common.yml:3
disk-used       Disk used                 levels  .*         30s    2      1    0       common.yml:21
ceph-health     Ceph health status        state   CEPH-.*    30s    1      0    0       ceph.yml:5
osd-up          Ceph OSD up               state   CEPH-.*    30s    0      0    1       ceph.yml:30
osd-latency     Ceph OSD write latency    levels  CEPH-.*    1m     -      -    -       ceph.yml:88  ⚠ query failing
pool-used       Ceph pool used            levels  CEPH-.*    5m     0      0    0       ceph.yml:120
...
64 rules (62 enabled) · 3 firing · 1 pending · 1 nodata
```

### `alm rule show disk-used`
```
rule disk-used  (config/vng/common.yml:21)
  title      : Disk used
  query      : 100 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"} * 100 / node_filesystem_size_bytes
  levels     : ≥70 warning · ≥80 warning · ≥85 warning · ≥90 critical   unit %
  hysteresis : 3   (leave band X below X-3, resolve below 67)
  for        : 2m  (= verify 4 at interval 30s)
  repeat     : 6h        band change: up_only     on_absent: nodata (expire 24h, silent)
  depends_on : node-down  match_on: [hostname]
  notify     : warning → ceph-team · critical → escalate (ops-ceph, boss)
  groups     : .*  (10 groups)        labels dropped: job, instance
  effective defaults from main.yml: contacts=[hoanghd3]

  state now  : 3,920 series · 2 firing · 1 pending · 0 nodata · 1 inhibited
    🔥 CEPH-HCM01 ceph-hcm01-12 /var/lib/ceph  91%  band 90  since 13:02 (1h 18m)  notified 13:04
    ⚠️ CEPH-HCM01 ceph-hcm01-07 /              82%  band 80  since 14:21
    …  CEPH-HCM05 ceph-hcm05-33 /              80%  pending 2/4
    ⛔ CEPH-HCM01 ceph-hcm01-20 /              -    inhibited by node-down
  last events: 14:22:31 ALERT ceph-hcm01-07 · 13:04:01 ALERT ceph-hcm01-12 · 09:10 RESOLVED ceph-hcm02-01
```

### `alm rule find osd`
```
ID            MATCHED IN                    TEXT
osd-up        id, title, query              ceph_osd_up
osd-latency   id, title                     Ceph OSD write latency
pool-used     -                             (no match)
disk-used     label value (firing series)   mountpoint=/var/lib/ceph/osd/ceph-161
3 rules match "osd" (search: id, title, query, file, labels of current series)
```

### `alm rule test disk-used --group CEPH-HCM01`  (Prometheus thật, không đổi state, không gửi)
```
rule   : disk-used
group  : CEPH-HCM01 via 10.166.10.11:9095 (active, priority 10)
query  : took 84 ms · 412 series · 3 labels dropped
result : 409 ok · 2 warning · 1 critical

  SERIES                                         VALUE  BAND  NOW (state)                 WOULD DO
  hostname=ceph-hcm01-12 mountpoint=/var/lib/ceph 91.4   90   firing since 13:02          nothing (already notified)
  hostname=ceph-hcm01-07 mountpoint=/             82.0   80   firing since 14:21          nothing
  hostname=ceph-hcm01-33 mountpoint=/             80.3   80   new                         alert after 4 loops (2m)
  … 409 ok series hidden (--all to show)
no state changed, nothing sent
```

### `alm rule simulate disk-used --values "60, 76x4, 74, 91x4, -x4, 60x4"`  (metric giả)
```
rule   : disk-used  levels 70/80/85/90  hysteresis 3  for 2m (verify 4 @30s)  on_absent nodata
series : hostname=sim-node mountpoint=/   (fake, no Prometheus, nothing sent; --send to deliver as [TEST])

LOOP  T+     VALUE  BAND  STATE          MESSAGE
  1   0:00     60    -    ok             -
  2   0:30     76   70    pending 1/4    -
  3   1:00     76   70    pending 2/4    -
  4   1:30     76   70    pending 3/4    -
  5   2:00     76   70    firing         ⚠️ Warning: Disk used 76%            → ceph-team
  6   2:30     74   70    firing         - (still band 70)
  7   3:00     91   90    band 90 1/4    -
  8   3:30     91   90    band 90 2/4    -
  9   4:00     91   90    band 90 3/4    -
 10   4:30     91   90    firing         🔥 Critical: Disk used 91%           → escalate (ops-ceph, boss)
 11   5:00      -    -    absent 1/4     -
 12   5:30      -    -    absent 2/4     -
 13   6:00      -    -    absent 3/4     -
 14   6:30      -    -    nodata         ❔ No data: metric stopped, last 91% → ceph-team, ops-ceph, boss
 15   7:00     60    -    recover 1/4    -
 16   7:30     60    -    recover 2/4    -
 17   8:00     60    -    recover 3/4    -
 18   8:30     60    -    resolved       ✅ Resolved: Disk used 60% · 8m 0s → ceph-team, ops-ceph, boss
summary: 4 messages (Warning, Critical, No data, Resolved), 0 suppressed
```
Cú pháp `--values`: số · `NxK` lặp K lần · `-` series vắng · `DOWN` datasource chết. `--series 3` sinh 3 series; `--labels hostname=a`; `--interval 30`; `--send` gửi thật (gắn `[TEST]`, receiver lấy theo rule hoặc `--receiver`).

### `alm sim scenarios/node-down.yml`  (nhiều rule, kiểm `depends_on`)
```yaml
# scenarios/node-down.yml
interval: 30
override: {node-down: {for: 1m}, disk-used: {for: 1m}}     # verify 2 for a short demo
series:
  - {rule: node-down, labels: {hostname: n1}, values: "1x2, 0x6, 1x4"}
  - {rule: disk-used, labels: {hostname: n1, mountpoint: /}, values: "92x2, -x6, 92x4"}
```
```
LOOP  T+    node-down n1        disk-used n1 /                    MESSAGES
  1   0:00  ok                  pending 1/2                       -
  2   0:30  ok                  🔥 firing                          ⚠️ Disk used 92% n1 → ceph-team
  3   1:00  pending 1/2         absent, held (parent pending)      -
  4   1:30  🔴 firing           inhibited by node-down             🔴 Node down n1 → ceph-team
  5-8       firing              inhibited                          -
  9   4:00  recover 1/2         92% back, same episode             -
 10   4:30  ✅ resolved          firing (already notified)          ✅ Node up n1 · 3m 0s → ceph-team
 11-12      ok                  firing                             -
summary: 3 messages · suppressed by depends_on: 1 (No data for disk-used n1)
```
Rule con vắng data trong lúc rule cha đang **pending** thì bị "giữ" (không đếm No data) để tránh tranh nhau khi cả hai cùng `for`.

### `alm alert list --firing`
```
SEV   RULE         GROUP       SERIES                              VALUE  SINCE     NOTIFIED  RECEIVERS
🔥    disk-used    CEPH-HCM01  ceph-hcm01-12 /var/lib/ceph          91%   13:02     13:04     escalate
🔥    ceph-health  CEPH-HCM04  -                                    ERR   12:40     12:41     ceph-team
⚠️    disk-used    CEPH-HCM01  ceph-hcm01-07 /                      82%   14:21     14:22     ceph-team
...
7 firing
```

### `alm ds list`
```
GROUP       ENDPOINT             ROLE      PRIO  LAST OK   LATENCY  FAILS  NOTE
CEPH-HCM01  10.166.10.11:9095    active     10   2s ago     84 ms   0      primary
CEPH-HCM01  10.166.10.12:9095    standby     0   5m ago      -      0
CEPH-HCM01  10.166.10.13:9095    standby     0   5m ago      -      0
CEPH-HCM03  10.166.30.11:9095    active     10   2s ago    120 ms   0
CEPH-HCM03  10.166.30.13:9095    cooldown    0   16m ago     -      3      until 14:32:10 (connect timeout)
CEPH-HCM07  10.166.70.12:9095    maint       0   -           -      -      until 2026-12-06 06:00 "upgrade"
...
10 groups · 30 endpoints · 10 active · 1 cooldown · 1 maintenance
```

### `alm endpoint show CEPH-HCM03`
```
group CEPH-HCM03  (3 endpoints, active_per_group 1)
  ENDPOINT            ROLE      PRIO  READY  VERSION  HEAD SERIES  LATENCY p50/p95  FAILS 24h  LAST ERROR
  10.166.30.11:9095   active     10   yes    2.53.1   1.92M        88 / 140 ms      0          -
  10.166.30.12:9095   standby     0   yes    2.53.1   1.92M        - (not queried)  1          13:02 timeout 5s
  10.166.30.13:9095   cooldown    0   no     -        -            -                14         14:27 connect timeout 5s
  why active: highest priority, not in cooldown
  failovers 24h: 2  (13:02 .11→.12 for 1 loop, 14:27 .13 cooldown)
  next retry of .13: 14:32:10 (cooldown 300s)
```
`alm endpoint check` = probe ngay mọi endpoint (`/-/ready`, `/api/v1/status/buildinfo`, query `1`), không đổi health.

### `alm target summary`
```
GROUP        JOB            UP / TOTAL   DOWN  WATCHED BY (parent rule)
CEPH-HCM01   node           40 / 40       0    node-down
CEPH-HCM01   ceph           3 / 3         0    ceph-mgr-down
CEPH-HCM03   node           38 / 40       2    node-down  (2 firing)
CEPH-HCM03   ceph           3 / 3         0    ceph-mgr-down
CEPH-HCM05   node           40 / 40       0    node-down
CEPH-HCM05   blackbox       11 / 12       1    -  ⚠ no parent rule
...
total 812 / 820 up · 8 down (6 node, 1 blackbox, 1 ceph) · source: active endpoint of each group, 14:30:02
```

### `alm target list --down`
```
GROUP        JOB       INSTANCE              HOSTNAME        DOWN SINCE   LAST ERROR
CEPH-HCM03   node      10.166.31.20:9100     ceph-hcm03-20   14:25:00     context deadline exceeded
CEPH-HCM03   node      10.166.31.21:9100     ceph-hcm03-21   14:25:30     connection refused
CEPH-HCM05   blackbox  https://s3.hcm05/     -               2026-12-04   server returned HTTP 503
8 targets down
```

### `alm target show ceph-hcm03-20`
```
host ceph-hcm03-20  (group CEPH-HCM03, matched by label hostname)
  targets:
    node   10.166.31.20:9100   DOWN since 14:25:00 (5m 2s)   context deadline exceeded   scrape 15s
    ceph   via mgr             n/a (cluster-level exporter)
  parent rules: node-down 🔴 firing since 14:26:00 (notified)
  child alerts held/inhibited: disk-used (/), osd-up (osd.160, osd.161, osd.162)  → no message while node-down is open
```

### `alm target coverage`
```
JOB         GROUPS  TARGETS  PARENT RULE    NOTE
node        10      400      node-down      ok
ceph        10      30       ceph-mgr-down  ok
blackbox    3       36       -              ⚠ targets can die silently: add a rule on probe_success / up{job="blackbox"}
```
Nguồn: `/api/v1/targets` của endpoint active mỗi group. CLI gọi live; `status`/web dùng bản cache engine lấy mỗi `targets_refresh` (mặc định 5m, tắt được) — không gọi mỗi loop vì nặng.
Thêm vào `status`: dòng `targets : 812/820 up · 8 down (6 node, 1 blackbox, 1 ceph)`; mã health `TARGETS_DOWN` (INF), `TARGET_JOB_UNWATCHED` (WRN, từ coverage).

### `alm config check`
```
[PASS] config/projects.yml           3 projects, 1 enabled (vng)
[PASS] config/vng/main.yml           loaded, interval 30s
[PASS] rules                          64 rules, 0 errors
[WARN] rules                          ceph-health ('!='): values outside threshold_warn/info are treated as OK ("Null")
[PASS] notify                         2 channels, 5 receivers, 3 groups; every rule's notify resolves
[PASS] bot tg-main                    getMe OK (@vng_alert_bot) via proxy 10.10.16.199:3128
[PASS] datasources                    29/30 endpoints answer /-/ready (avg 72 ms)
[FAIL] datasource CEPH-HCM03          10.166.30.13:9095 connect timeout 5s
[PASS] state db                       db/vng.sqlite  WAL  18.2 MB  integrity ok
[PASS] disk                           log/ 41 MB, db/ 18 MB, free 62 GB
result: 1 FAIL, 1 WARN  (exit 2)
```
`config check` không gửi tin nào (bot chỉ gọi `getMe`). `notify test` mới gửi.

### `alm notify test ops-ceph`
```
sending test message to ops-ceph (tg-main → chat -1001234…, topic 12)
  ✔ delivered in 412 ms (message_id 88213)
```

### Lệnh thay đổi: `alm state prune --older 24h`
```
DRY RUN — nothing changed. 3 nodata entries older than 24h:
  osd-up     CEPH-HCM02 ceph-hcm02-14 osd.88   nodata since 2026-12-03 10:12 (2d 4h)
  osd-up     CEPH-HCM02 ceph-hcm02-14 osd.89   nodata since 2026-12-03 10:12 (2d 4h)
  disk-used  CEPH-HCM09 ceph-hcm09-02 /data    nodata since 2026-12-04 08:00 (1d 6h)
closing is silent (on_absent.expire silent). Re-run with --yes to apply.

$ alm state prune --older 24h --yes --wait
request #57 queued · applied by engine at 14:45:30 (loop 8862): 3 entries closed silently
```

### `alm user add`
```
$ alm user add linhnt --role viewer
password for linhnt: ********   (again): ********
user linhnt created (viewer). Must change password at first login: no
```

## Bổ sung 2026-12-05 (lượt 6): chọn endpoint theo sức khoẻ + latency, lịch sử đổi endpoint

### `alm endpoint show CEPH-HCM03` (bản mới)
```
group CEPH-HCM03  mode: health+latency   leader: 10.166.30.11:9095 (since 2026-12-01 08:12, 4d 6h)
  ENDPOINT            STATE      READY  CANARY      LATENCY ewma/p95  OK STREAK  ERR 1h  SCORE
  10.166.30.11:9095   leader     yes    3/3 ✔       82 / 130 ms       2,104      0%      leader (sticky)
  10.166.30.12:9095   eligible   yes    3/3 ✔       95 / 160 ms       2,098      0%      next
  10.166.30.13:9095   no-data    yes    0/3 ✘       40 / 60 ms        0          0%      up but no ceph metrics
  canaries: count(up{job="node"}) · count(ceph_health_status) · count(ceph_osd_up)
  switch rules: unhealthy 2 probes · no-data 2 probes · latency ×2 and +200ms for 5m · hold 10m · failback after 3 OK / 2m
```

### `alm endpoint history --since 7d`
```
TIME              GROUP       FROM               TO                 REASON                         DOWNTIME  ALERTED
2026-12-05 14:27  CEPH-HCM03  10.166.30.13:9095  -                  marked down (connect timeout)  -         yes
2026-12-04 03:10  CEPH-HCM07  10.166.70.11:9095  10.166.70.12:9095  no data (canary 0/3: ceph mgr failover)  0 loops  yes
2026-12-02 22:41  CEPH-HCM01  10.166.10.12:9095  10.166.10.11:9095  failback (.11 ok 3/3 for 2m)  -         yes
2026-12-02 22:30  CEPH-HCM01  10.166.10.11:9095  10.166.10.12:9095  latency 610ms vs 90ms for 5m   -         yes
4 events · stored in db, never pruned automatically (alm db prune-history --before DATE --yes)
```

### `alm endpoint stats --since 30d`
```
GROUP       ENDPOINT           LEADER %  AVAIL %  SWITCHES  NO-DATA  LAT p50/p95   VERDICT
CEPH-HCM01  10.166.10.11:9095   97.9      99.98    2         0        80/130 ms     stable
CEPH-HCM01  10.166.10.12:9095    2.1      99.95    -         0        92/150 ms     stable
CEPH-HCM07  10.166.70.11:9095   61.0      99.90    9         7        85/140 ms     ⚠ data moves (ceph mgr failover)
CEPH-HCM03  10.166.30.13:9095    0.0      93.10    -         -        -             ✘ flapping (41 down events)
```

### Tin Telegram khi đổi endpoint (gửi NGAY, không chờ verify)
```
---- Datasource switched ----
Group: CEPH-HCM07
From: 10.166.70.11:9095
To: 10.166.70.12:9095
Reason: no data (canary 0/3: count(ceph_health_status)=0)
Severity: Warning ⚠️
```
Cả group không còn endpoint dùng được → `Datasource group down 🔥` ngay lập tức. Nhiều group đổi cùng 1 loop → digest 1 tin.
