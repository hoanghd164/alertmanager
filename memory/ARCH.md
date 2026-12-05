# ARCH — kiến trúc engine mới `alm` (spec đóng băng cho các module; 2026-12-05)

Mục tiêu: ổn định + hiệu năng cho 10–20 cluster × 3 Prometheus, v2 rules, SQLite, notify theo tên, CLI `alm`, web mới.
Code mới nằm trong package `alm/` (thư mục dự án `infra/alertmanager/`). `run.py`, `web.py`, `store.py`, `rulefmt.py`, `projects.py` cũ là LEGACY: giữ nguyên, không sửa, chỉ bỏ khỏi gói release khi chuyển xong.

Ràng buộc chung
- Python **3.8+ cú pháp** (Ubuntu 22.04 có 3.10; Mac dev 3.12). Thêm `from __future__ import annotations`. Không `match`, không `X | Y` runtime, không walrus ngoài thân hàm đơn giản. SQLite ≥ 3.24.
- Phụ thuộc: `requests`, `pyyaml`, `flask` (web), `ruamel.yaml` (ghi YAML giữ chú thích). Không thêm thư viện khác (orjson tuỳ chọn: `try: import orjson`).
- Test: `unittest` (`python -m unittest discover -s tests -v`). Không gửi Telegram thật; mọi I/O qua đối tượng tiêm vào (Clock, http session, notifier) để test bằng fake. Comment/log/chuỗi tiếng Anh.
- Mọi file ghi ra đĩa: ghi `.tmp` cùng thư mục + `os.replace` (atomic) + fsync; YAML cấu hình có backup 20 bản trong `.backup/`.
- Một luồng quyết định (state machine chạy 1 luồng). Đa luồng chỉ cho I/O: fetch HTTP, probe, gửi tin.

## Cấu trúc project config (mỗi project một thư mục `config/<project>/`)
```
main.yml      # settings (default: …), datasources, policy
rules/*.yml   # hoặc config_files liệt kê file rule (giữ cơ chế config_files cũ, đường dẫn tương đối project, cho phép ../shared/x.yml)
notify.yml    # channels / receivers / groups / contacts
```
`config/projects.yml` registry (default, projects{enabled}, web{...}) — dùng lại logic `projects.py` cũ (copy sang `alm/projects.py`, đổi nhẹ).
DB: `db/<project>.sqlite`. Log: `log/`.

### main.yml (khoá chính, mọi khoá có mặc định)
```yaml
default:
  interval: 30                      # tick tối thiểu của engine (s)
  startup: {silence_existing: true}
  notify_band_change: up_only       # up_only|improving|both ; rule override: band_change
  flapping: {window_seconds: 600, max_reopens: 3, mute_seconds: 1800}
  digest: {threshold: 5, max_items: 20}
  msg: {send_msg: true, form_msg: markdown, queue_max_size: 1000, queue_max_age_seconds: 900, telegram_workers: 8, per_chat_rate: 20}   # per_chat_rate = tin/phút/chat
  telegram_proxies: {enable: false, ipaddr: x, port: 3128}
  telegram_api_base: https://api.telegram.org     # test: http://127.0.0.1:PORT
  datasource_policy: {timeout_seconds: 5, max_workers: 16, probe_interval: 15s, promote_after: 3, promote_min_seconds: 120,
      unhealthy_after: 2, nodata_after: 2, latency_ratio: 2.0, latency_min_diff_ms: 200, latency_for: 5m, min_active_seconds: 600,
      failover_grace_loops: 2, max_series: 200000, proxies: {enable: false}}
  datasource_notify: platform-ops   # notify name cho tin "Datasource switched/down" (optional)
  healthcheck: {enable: true, schedules: ["08:00","23:00"], notify: platform-ops}
  logging: {dir: log, level: info, rotate: size, max_mb: 10, backups: 7, console: true}
  database: {path: db/<project>.sqlite}
  config_files: [rules/common.yml]
  rule_defaults: {for: 2m, notify: ceph-team, contacts: [...], drop_labels: [job, instance, prometheus, prometheus_replica, __replica__], every: 30s, groups: '.*', on_absent: {mode: nodata, expire: 24h}}
datasources:
  prometheus:
    CEPH-HCM01: [ "10.0.0.1:9095", {endpoint: "10.0.0.2:9095", priority: 10, note: x, maintenance_until: "2026-12-06T06:00:00"} ]
  canary:                           # optional per group
    CEPH-HCM01: ['count(ceph_health_status)']
```
### Rule v2 (khoá)
`id`(bắt buộc, `[a-z0-9][a-z0-9-]{1,40}`), `title`, `enable`, `query`, `when` (`>=` mặc định | `>` | `<` | `<=`), `levels` {thr: severity}, `unit`, `hysteresis`, `states` {value|range|`http`: name}, `bad` {value: severity}, `for` (duration), `repeat`, `every`, `groups` (regex full match tên group), `on_absent` (`nodata`|`resolve` hoặc `{mode, expire}`), `depends_on` [rule ids], `match_on` [labels], `notify` (tên group hoặc `{warning: g, critical: g2}`), `contacts`, `runbook`, `message`, `resolved_message`, `drop_labels`, `rename_labels`, `overrides` [{match:{label: regex}, levels:{…}}], `band_change`, `max_series`. Severity ∈ info|warning|error|critical.
Message placeholders: `{{ value }} {{ unit }} {{ state }} {{ labels.<name> }} {{ rule }} {{ group }}`.

### notify.yml
```yaml
channels:  {tg-main: {type: telegram, bot_token: "...", proxy: default|none}}
receivers: {ceph-ops: {channel: tg-main, chat_id: -100123, topic_id: 12}}
groups:    {ceph-team: [ceph-ops], escalate: [ceph-ops, boss]}
contacts:  {hoanghd3: "@hoanghd3"}
```
`type` là plugin (`alm/channels/<type>.py`); chỉ `telegram` làm bây giờ. Resolve/NoData/Reminder gửi tới CÙNG tập receivers đã nhận alert của entry đó (lưu `receivers` trong entry khi alert).

## SQLite schema (file `alm/db.py` sở hữu; WAL, `PRAGMA synchronous=NORMAL`, busy_timeout 5000; `user_version` = schema version)
```
meta(key TEXT PRIMARY KEY, value TEXT)
series(rule_id TEXT, grp TEXT, skey TEXT, labels TEXT/*json*/, state TEXT/*pending|firing|nodata|closed*/, band TEXT/*threshold or state value as string*/, sev TEXT,
       value REAL, since REAL, notified_at REAL, pend_n INT, rec_n INT, abs_n INT, cand TEXT, cand_n INT, quiet INT, announced INT,
       flaps INT, flap_until REAL, closed_at REAL, pending_resolved TEXT/*json*/, receivers TEXT/*json list*/, last_seen REAL, nodata_since REAL, extra TEXT/*json*/,
       PRIMARY KEY(rule_id, grp, skey))
baseline(rule_id TEXT, grp TEXT, ts REAL, PRIMARY KEY(rule_id, grp))
events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, rule_id TEXT, grp TEXT, skey TEXT, severity TEXT, title TEXT, message TEXT, labels TEXT, value REAL, receivers TEXT)   -- trim ~200k rows
endpoint_events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, grp TEXT, from_ep TEXT, to_ep TEXT, reason TEXT, detail TEXT, notified INT)   -- NEVER auto-pruned
endpoint_state(grp TEXT, ep TEXT, state TEXT, last_ok REAL, fails INT, latency_ms REAL, ewma_ms REAL, canary_ok INT, canary_total INT, disabled_until REAL, ok_streak INT, leader_since REAL, updated REAL, PRIMARY KEY(grp, ep))
endpoint_stats(grp TEXT, ep TEXT, day TEXT, probes INT, ok INT, leader_secs REAL, nodata INT, switches INT, lat_sum REAL, lat_n INT, PRIMARY KEY(grp, ep, day))
silences(id TEXT PRIMARY KEY, rule TEXT, match TEXT/*json*/, until REAL, reason TEXT, created_by TEXT, created REAL, hits INT)
control(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, kind TEXT, args TEXT/*json*/, status TEXT/*new|done|error*/, result TEXT, done_ts REAL)
loops(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, dur REAL, rules INT, queries INT, series INT, firing INT, sent INT, failed_q INT, lag REAL)   -- keep last 5000
users(name TEXT PRIMARY KEY, pw_hash TEXT, role TEXT, must_change INT, locked_until REAL, fails INT, last_login REAL, created REAL)
targets_cache(grp TEXT, ts REAL, data TEXT/*json*/, PRIMARY KEY(grp))
```
`control.kind` ∈ `reload`, `pause`, `resume`, `state_prune`(older_s, dry), `state_reset`(rule|null), `silence_changed`, `probe_now`, `endpoint_maintenance`, `db_backup`. Engine polls `control` each tick, writes result.
Readers (CLI/web) mở `file:...?mode=ro` (uri=True); writers khác engine chỉ ghi `control`, `silences`, `users`, `endpoint_maintenance` qua `control`.

## Module & giao diện (chữ ký bắt buộc; module có thể thêm hàm khác)

### `alm/util.py`
`parse_duration(v, default=None) -> int seconds` (`30s 2m 6h 1d 1w`, số = giây, ''/0/off/None → 0; lỗi → `ValueError`), `fmt_duration(sec) -> '1h 2m'`, `class Clock: now()->float; sleep(s)`, `class FakeClock(Clock): advance(s)`, `atomic_write(path, text|bytes, backup_dir=None, keep=20)`, `skey(rule_id, grp, labels) -> str` (sha1 hex 16 của canonical json), `fmt_ts(ts)`.

### `alm/config.py`  (agent CONFIG)
```
load_project(project_dir) -> Project    # raises ConfigError(list[str]) with ALL problems
Project: name, dir, settings(dict, defaults merged), rules:[Rule], datasources:{grp:[EndpointSpec]}, canary:{grp:[str]}, notify:NotifyConfig, files:[path], mtime_sig
Rule (dataclass, fields as spec above, durations already in seconds: for_s, repeat_s, every_s, nodata_expire_s)
Band: (key:str, sev:str, name:str) ; Rule.levels sorted list[(float thr, sev)] ; Rule.states list[StateSpec(key,name,sev|None, lo,hi)] ; Rule.bands ordering
lint(project) -> (errors:list[str], warnings:list[str])   # semantic lint: depends_on cycle/unknown, notify names exist, hysteresis < min gap, query ends with threshold filter, on_absent=resolve, '!=' no longer exists, groups regex valid, duplicate ids, canary...
dump_rule_yaml(rule_dict) -> str ; write_rule(project_dir, file, rule_dict) / delete_rule / set_enabled  (ruamel round-trip, atomic, backup, lock via fcntl on <dir>/.lock)
write_notify(project_dir, notify_dict) ; write_settings(project_dir, default_patch) ; write_datasources(project_dir, ds_dict)
NotifyConfig: channels{}, receivers{}, groups{}, contacts{}; .resolve(name)->list[Receiver] (group or receiver name) ; validates topic_id positive, chat_id numeric
EndpointSpec: addr, priority, note, maintenance_until(ts|None)
signature(project_dir)->tuple   # for hot reload
```
Hot reload: engine compares `signature`; on lint errors keep the old config and emit event `config_error`.

### `alm/statemachine.py`  (tôi — core, PURE)
```
Entry (dataclass mirror of `series` row)
Event(kind, rule_id, grp, skey, severity, value, band, labels, text_vars:dict, receivers:list[str], quiet:bool)  kind ∈ alert|band_up|band_down|improving|nodata|resolved|reminder|flapping|flap_muted|silenced|nodata_closed
Ctx(now, loop_s, settings:Settings, baseline:bool, hold:str|None  # None|'parent_pending'|'inhibited')
classify(rule, labels, value, cur_band_key|None) -> Band|None
step(rule, entry|None, value|None, ctx, labels, grp, skey) -> (entry|None, [Event])
simulate(rule_dict_or_Rule, values:list, interval_s, settings=None) -> list[Row]   # used by CLI/web/testlab/tests
```
### `alm/db.py` (tôi)
`Db(path)`; `.init()` (migrate), `.load_series(rule_ids|None) -> dict`, `.flush(entries_upsert, keys_delete)`, `events/loops/endpoint_*` helpers, `ro(path)` helper, control queue API: `control_post(kind, args)`, `control_poll()`, `control_done(id, result, status)`.

### `alm/datasource.py`  (agent DATASOURCE)
```
class Policy(dataclass)   # from settings.datasource_policy (+ per-group override dict)
elect(gs: GroupState, now, policy, ...) -> Decision(leader|None, reason, switch:bool)   # PURE, unit-tested exhaustively
class DatasourceManager(groups:{grp:[EndpointSpec]}, canary:{grp:[query]}, policy, db, clock, session_factory)
    probe_all(now)->None            # thread pool; each endpoint: GET /-/ready + `query=1` latency + canary queries (series count>0); updates endpoint_state/stats in db
    leader(grp)->str|None ; leaders()->{grp:str|None}
    drain_events()->list[SwitchEvent]       # switch/down/group-down events to notify (already persisted in endpoint_events)
    fetch_all(tasks:[(grp, query)], timeout, workers, max_series) -> {(grp,query): FetchResult}
    FetchResult(ok: True|False|None, series:[(labels:dict, value:float)], endpoint:str, err:str|None, truncated:bool)   # ok None = query rejected (HTTP 4xx)
    note_failure(grp, ep, err)      # a failed fetch counts as an unhealthy probe; immediate failover candidate this loop
    in_grace(grp, loops)            # failover_grace_loops after a switch → engine does not count absent/nodata for that group
    set_maintenance(grp, ep, until|None)
    targets(grp)->list[dict]        # /api/v1/targets of the leader (cached)
```
Requests: `requests.Session` per endpoint (keep-alive, pool), `timeout=(connect, read)`, parse JSON with orjson if available, skip `__name__`, value float(NaN/Inf dropped), enforce `max_series` (truncate + flag). Never raises into the engine.

### `alm/notify.py` + `alm/channels/telegram.py`  (agent NOTIFY)
```
class Notifier(project_notify_cfg, settings, clock, db)
    submit(events:list[Event], rule:Rule, entry_receivers)->None    # renders + routes; resolves rule.notify per severity; stores receivers back via returned dict
    route(rule, severity)->list[str] receiver names
    render(event, rule, kind) -> text   # per-channel (telegram: markdown/html/text), contacts line, runbook, labels, duration for resolved, [TEST] prefix
    flush()  # end of loop: digest (> threshold same rule/kind/severity/receiver) then enqueue
    start(workers)/stop(); stats() -> {sent, failed, queued, dropped, rate_limited}
    send_test(receiver_or_group, text) -> list[(receiver, ok, detail)]
channels/base.py: class Channel: validate(cfg); send(receiver, text, timeout)->(ok, detail, retry_after); rate_limit_key(receiver)
channels/telegram.py: POST (not GET) to {api_base}/bot<token>/sendMessage JSON body {chat_id,text,parse_mode,message_thread_id}; timeout=(5,10); 429 → honour retry_after; 400 → NO retry (log description); 5xx/network → retry 3x backoff; html mode escapes <,>,&; split messages > 4096 chars; per-chat pacing (token bucket per_chat_rate/min); proxy support; TTL drop (queue_max_age_seconds); bounded queue.
tests/fake_telegram.py: tiny http.server recording requests; can inject 429/400/500/timeout.
```
Telegram token never logged (mask in all log/exception strings).

### `alm/engine.py` (tôi)
`Engine(project, db, clock, ds_manager, notifier)`; `tick()`; `run_forever()`; per-rule due scheduling (`every`), dedupe queries, groups regex, inhibit/hold computation, baseline, silences (DB table, regex), reminders, nodata expiry, closed purge, control queue, hot reload, loop stats, heartbeat message, graceful stop (SIGTERM).

### `alm/cli.py` (agent CLI, after core) — commands per `memory/CLI_DESIGN.md` with name `alm`
### `alm/web/` (agent WEB, after core) — Flask JSON API + static files copied from `web-mockup/` (login, change-password, overview, alerts, rules, endpoints, notify, silences, logs, testlab, settings, components), replacing mock `crud.js` with real `fetch` calls.
### `bench/` (agent BENCH) — scale mock Prometheus (N clusters × 3 replicas, M series, scenario churn), harness measuring loop time/CPU/RSS, Docker runner for the lab server.

## Quy tắc ngữ nghĩa (đóng băng)
1. `N = max(1, ceil(for_s / every_s))`. Một series = 1 entry; id = (rule, group, labels sau drop_labels); id KHÔNG chứa endpoint/value.
2. Phân loại: levels (`>=` mặc định) → band = ngưỡng cao nhất đã đạt; states → khớp chính xác hoặc range `4xx`; không khớp/OK → không band. Overrides theo label thay levels cho series khớp đầu tiên.
3. Hysteresis h (levels): đang ở band cur, value chưa xuống dưới `cur.thr - h` (với `<`/`<=` đối xứng) thì vẫn coi là band cur; Resolved khi xuống dưới `thr_thấp_nhất - h`.
4. Pending: đếm số loop LIÊN TIẾP có bất kỳ band xấu nào (đổi band KHÔNG reset), đủ N → firing với band của mẫu cuối, gửi `alert`. Mẫu OK hoặc vắng khi pending → xoá entry im lặng.
5. Firing, band khác band đang báo: ứng viên phải giữ N loop liên tiếp (đổi ứng viên → đếm lại từ 1); leo thang (xấu hơn) → `band_up`; hạ → `band_down` (im lặng nếu up_only; `improving` gửi nhãn Improving; `both` gửi như alert). States: mọi đổi giữa 2 giá trị xấu = `band_up`.
6. Recovery: mẫu không band → `rec_n`+1 (đủ N → `resolved`, nếu entry announced; entry `closed` giữ flap window; chưa announced → xoá im lặng). Mẫu xấu giữa chừng → `rec_n=0`.
7. Vắng (value None, datasource trả lời OK nhưng không có series): pending → xoá; firing → `abs_n`+1, đủ N → mode `nodata`: state `nodata` + event `nodata` (alert vẫn mở); mode `resolve`: event `resolved` (note absent). Hết `nodata_expire` → đóng im lặng (`nodata_closed`, không tin). Data quay lại khi nodata: về `firing` (nếu band xấu) hoặc đếm recovery nếu OK; không gửi alert mới.
8. Datasource group không có endpoint dùng được hoặc trong `failover_grace_loops` sau khi đổi leader: KHÔNG đánh giá rule của group đó (state giữ nguyên, không đếm vắng/nodata/resolved giả).
9. depends_on/match_on: parent (cùng group, cùng giá trị `match_on`) ở `firing` → child bị `inhibited`: không chuyển trạng thái, không tin. Parent ở `pending` → chỉ bỏ qua mẫu VẮNG của child (không đếm nodata chạy đua với parent); mẫu có giá trị vẫn xử lý bình thường. Parent hết → child đánh giá lại bình thường. (Đã đồng bộ với code, 2026-12-05, V16.)
10. Flapping: Resolved → `closed` giữ `window`; xấu lại trong window → reopen (`flaps`+1, về pending); tại lúc firing: flaps≥max → 1 tin `flap_muted` + mute `mute_seconds` (alert/band/nodata/reminder bị nuốt, resolved hoãn tới hết mute); flaps≥1 → tin `alert` gắn nhãn Flapping.
11. Baseline: lần đánh giá đầu tiên của (rule, group) khi bảng `baseline` chưa có dòng và `silence_existing` bật → entry mới ở trạng thái `quiet` (firing im lặng, không tin; chỉ leo thang mới báo, lúc đó coi là alert đầu); ghi `baseline`. Xoá rule/đổi id → dòng baseline bị dọn khi reload (thêm lại = lần đầu). Restart giữ dòng baseline.
12. Silences (bảng `silences`): khớp rule (regex) + labels (regex đầy đủ) + chưa hết hạn → tin bị giữ (ghi event `silenced`), entry `quiet`; Resolved của entry chưa announced không gửi.
13. Reminder: `repeat_s` > 0, entry firing, announced, không quiet/mute → gửi `reminder` sau mỗi `repeat_s` kể từ `notified_at`.
14. Mỗi tin có `receivers` = route(rule, severity); lưu vào entry khi alert/band_up đầu; Resolved/NoData/Reminder dùng danh sách đã lưu (hợp nhất nếu band_up sang severity khác).
15. Gửi tin đổi datasource/leader/group down: NGAY (không verify) tới `datasource_notify`; nhiều sự kiện cùng loop → 1 digest.
16. Engine không bao giờ ném exception ra ngoài vòng lặp: lỗi trong 1 rule/group chỉ ghi log + event, rule/group khác vẫn chạy; lỗi lặp liên tiếp ≥ N → health `RULE_ERROR`.
