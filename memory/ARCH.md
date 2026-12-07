# ARCH — kiến trúc `alm` (khớp code ngày 2026-12-07, 811 test pass)

Bản gốc là spec đóng băng 2026-12-05; file này đã được đối chiếu lại với code. Chỗ nào spec cũ khác code thì GHI THEO CODE (danh sách lệch: HISTORY.md
"Known doc drift"). Logic cảnh báo chi tiết: LOGIC.md. API HTTP: API.md. CLI: CLI_DESIGN.md + `docs/17`.

Mục tiêu: ổn định + hiệu năng cho 10-20 cluster x 3 Prometheus (~60-200 rule, 50k-200k series/loop), rule v2, SQLite, notify theo tên, CLI `alm`, web.
Ràng buộc: cú pháp Python 3.8+ (`from __future__ import annotations`), SQLite >= 3.24, phụ thuộc bắt buộc `requests pyyaml flask ruamel.yaml`; tuỳ chọn
`orjson` (parse JSON nhanh), `waitress` (web server). `hashlib.scrypt` bắt buộc (mật khẩu). Mọi I/O qua đối tượng tiêm vào (Clock, session, notifier) để test bằng fake.
Comment/log/chuỗi tiếng Anh. Một luồng quyết định (state machine); đa luồng chỉ cho fetch HTTP, probe, gửi tin.

## 1. Process và luồng dữ liệu

```
 systemd: alm-supervisor                       systemd: alm-web (waitress, 8 threads)
   |  1 child / enabled project (backoff 5..60s)        |  Flask JSON API + static UI
   v                                                    v
 `python -m alm -p NAME engine run`  (engine.lock)    service.* (shared with CLI `alm ...`)
   |                                                    |  reads: SQLite read-only (Db(readonly=True))
   |  tick every `interval`:                            |  writes: YAML via config writers + `control`/`silences`/`users` rows
   |  control -> reload -> probe(thread) -> due rules   |
   |  -> fetch leader per group (thread pool)           |
   |  -> statemachine.step per series -> Events         |
   |  -> silence/pause -> Notifier.submit/flush         |
   |     (digest, outbox row, paced queue, workers)     |
   |  -> persist (1 txn) -> status/heartbeat in meta    |
   v                                                    v
 db/<ident>.sqlite  (WAL)  <---- shared ---->  config/<project>/{main.yml,notify.yml,rules/*.yml}
 Prometheus replicas (HTTP GET /api/v1/query)    Telegram Bot API (POST sendMessage; proxy tuỳ chọn)
```
- **Supervisor** (`alm supervisor`): `projects.enabled()` -> 1 child `python -m alm [-c CFG] -p NAME engine run` (env `ALM_HOME`, `ALM_CONFIG`).
  Hung-check mỗi 10 s theo `meta.heartbeat` của LẦN CHẠY HIỆN TẠI. Ghi `db/supervisor.json` mỗi giây.
- **Engine**: đúng 1 process/project; giữ `flock` trên `db/<ident>.engine.lock`; trùng => log ERROR + `exit 75`.
- **Web** (`alm web`): 1 process, 1 `service.Context` cache theo project; mọi route là wrapper mỏng của `service`.
- **CLI** (`alm`): `service` + cùng writer; lệnh ghi chờ `reload` qua control queue (mặc định chờ tối đa 30 s nếu engine sống).
- Biến môi trường: `ALM_HOME` (base; mặc định thư mục cha của package `alm`), `ALM_CONFIG` (config dir), `ALM_PROJECT` (project mặc định cho CLI/web),
  `ALM_PYTHON` (bin/alm), `ALM_EMOJI=1`, `NO_COLOR`.

## 2. Module (trách nhiệm + hàm/lớp quan trọng)

| Module | Trách nhiệm |
|---|---|
| `util.py` | `parse_duration` (`30s 2m 6h 1d 1w`, số = giây, ''/0/off => 0, lỗi `ValueError`), `fmt_duration`, `Clock`/`FakeClock`, `skey` (sha1[:16] của rule+group+labels đã sort), `atomic_write` (tmp+fsync+replace, giữ mode/owner, `notify.yml` và `.web_secret` luôn 0600, backup tuỳ chọn keep 20), `scrub`/`register_secret`/`ScrubFilter` (xoá token Telegram, `user:pass@` khỏi mọi log, cả traceback) |
| `events.py` | `Event(kind, rule_id, grp, skey, severity, value, band, labels, vars, receivers, quiet, ts)`; `SEND_KINDS` |
| `statemachine.py` | PURE: `Entry`, `Ctx`, `Settings`, `classify`, `is_worse`, `step`, `simulate`; cùng code cho engine, `alm rule simulate`, web Test lab |
| `db.py` | `Db` (RLock, WAL, `synchronous=NORMAL`, `busy_timeout=5000`), migrations, series/baseline/events/loops, datasource store (duck-typed), silences, control queue, users, outbox, targets_cache |
| `engine.py` | `Engine.tick/run_forever/shutdown`, `_apply_project` (transactional), `reload_if_changed`, `handle_control`, `_evaluate/_step_one/_unswallow/_dispatch`, `_persist`, `_publish_status`, `_maybe_healthcheck` |
| `datasource.py` | `Policy`, `EpObs`, `GroupState`, `elect()` thuần, `DatasourceManager` (probe, `fetch_all`, `note_failure/success`, grace, maintenance, snapshot, targets) |
| `notify.py` | `Notifier` (route/render/submit/flush/digest/queue/outbox/pacing/workers/`send_test`); `channels/base.py` (`Channel`, `split_text`, `SendResult`, registry); `channels/telegram.py` |
| `config.py` | `load_project`, `parse_rule`, `lint`, `signature`, `NotifyConfig`, writers (`write_rule(s)`, `delete_rule`, `set_rule_enabled`, `write_notify/update_notify`, `write_settings`, `write_datasources/update_datasources`), `_transaction/_commit/_backup_file` |
| `projects.py` | registry `config/projects.yml` (`enabled`, `set_enabled`, `create(copy_from)`, `delete` -> `.trash`, `web_options`), `NAME_RE`, ruamel + flock |
| `paths.py` | `base/config_dir/projects_file/db_path/log_dir/run_dir`, `project_name` |
| `runtime.py` | `build_engine` (factories), `run_engine` (logging, flock, `meta.project_dir`, `gc.freeze`), `acquire_engine_lock`, `EXIT_ENGINE_LOCKED = 75` |
| `supervisor.py` | `Supervisor.step/run_forever/stop_all` |
| `service.py` | hợp đồng dùng chung (mục 7); `Context` |
| `auth.py` | scrypt (`scrypt$N$r$p$salt$hash`, N=2^14), password policy, `Throttle` |
| `cli.py`, `cli_write.py` | argparse, in bảng/JSON, exit code; lệnh GHI (`rule add|edit|set|rm|enable|disable|copy|import|export|send-test`, `notify add|set|rm|check`, `endpoint ...`, `config get|set|unset|console`, `silence set|expire|preview`); `rm` là dry-run trừ khi `--yes`; token bot chỉ qua stdin |
| `web/app.py` | `create_app`, `guard` (auth+CSRF+role), redaction, `main()` |

Lệnh CLI gốc (`COMMANDS`): status health watch top config rule sim alert endpoint(ds) target notify silence state engine project user db logs version supervisor web. `-s`/`-w` = `status`/`watch`.

## 3. File trên đĩa

```
$ALM_HOME/                       (mặc định: thư mục cha của package alm; production: /opt/alm)
  app/                           git checkout (production)   venv/   config/   db/   log/
  config/projects.yml            registry: default, projects{name:{enabled: true|false}}, web{title,language,theme,cookie_secure,trust_proxy}
  config/<project>/main.yml      default: (settings) + datasources: {prometheus:{grp:[ep..]}, canary:{grp:[q..]}} + rules: (tuỳ chọn)
  config/<project>/notify.yml    channels / receivers / groups / contacts   (0600, chứa token)
  config/<project>/rules/*.yml   `rules:` list hoặc list trần; hoặc danh sách `default.config_files` (cho phép ../shared/x.yml)
  config/<project>/.lock         flock cho mọi lần ghi config
  config/<project>/.backup/      <base>.<YYYYmmdd-HHMMSS>.<hash6 của đường dẫn tương đối>[.NNN], giữ 20/đường dẫn nguồn, dir 0700, file bí mật 0600
  config/.backup/, config/.trash/ backup projects.yml; project xoá chuyển vào .trash
  db/<ident>.sqlite(+wal,shm)    trạng thái duy nhất; db/<ident>.engine.lock (pid)    db/supervisor.json    db/.web_secret (+ .lock)
  log/<ident>.log (rotate size 10MB x7)   log/web.log   log/supervisor.log
```
`<ident>` = tên dùng cho DB/lock/log (`paths.project_name`), thường = tên thư mục project (mục 5).

## 4. Database (`db.py`, `SCHEMA_VERSION = 5`)

PRAGMA: `journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`; `user_version` = schema. Mở bản mới hơn chương trình => `RuntimeError` (bản cũ từ chối DB mới).
Reader (CLI/web) mở `file:...?mode=ro`; chỉ engine ghi series/events/loops/endpoint_*/outbox; CLI/web ghi `control`, `silences`, `users`, `meta` (qua `Db` rw).

| Bảng | Cột chính |
|---|---|
| `meta(key,value)` | `status` (JSON blob: ts,pid,started,version,project,interval,paused,cfg_error,rules,rules_total,loop{},loop_n,notifier{},alerts{},rule_errors,rule_capped,rule_times,ds{}), `heartbeat` (epoch), `paused` ("1"/"0", bền qua restart), `project_dir` (realpath, dùng cho `project_name`), `hc:<HH:MM>` = `<YYYY-mm-dd>:<HH:MM>` (đã gửi healthcheck lần đó) |
| `series(rule_id,grp,skey,labels,state,band,sev,value,since,notified_at,pend_n,rec_n,abs_n,cand,cand_n,quiet,announced,flaps,flap_until,closed_at,pending_resolved,receivers,last_seen,nodata_since,extra)` PK(rule_id,grp,skey); index `series_state` | state ∈ pending firing nodata closed; `extra` JSON (`name`, `swallowed`, `inhibited`, `carry_resolved`) |
| `baseline(rule_id,grp,ts)` | PK(rule_id,grp) |
| `events(id,ts,kind,rule_id,grp,skey,severity,title,message,labels,value,receivers)` idx `events_ts` | giữ ~200k (kiểm mỗi 1000 insert, theo MAX(id)); kind: alert band_up band_down improving nodata resolved reminder flapping flap_muted silenced nodata_closed config config_error rule_error ds_switch ds_down ds_group_down ds_group_up ds_nodata audit |
| `endpoint_events(id,ts,grp,from_ep,to_ep,reason,detail,notified)` idx grp+ts, ts (migration 3) | giữ 50 000 dòng mới nhất (kiểm mỗi ~1000 ghi) |
| `endpoint_state(grp,ep,state,last_ok,fails,latency_ms,ewma_ms,canary_ok,canary_total,disabled_until,ok_streak,leader_since,updated)` | khôi phục leader sau restart |
| `endpoint_stats(grp,ep,day,probes,ok,leader_secs,nodata,switches,lat_sum,lat_n)` | theo ngày |
| `silences(id,rule,match,until,reason,created_by,created,hits)` | `rule` regex, `match` JSON label->regex |
| `control(id,ts,kind,args,status,result,done_ts)` | status new/done/error/expired; row `new` cũ hơn 600 s => `expired` (không replay sau restart); giữ 500 dòng đã xong |
| `loops(id,ts,dur,rules,queries,series,firing,sent,failed_q,lag)` | giữ 5000 |
| `users(name,pw_hash,role,must_change,locked_until,fails,last_login,created)` | role admin/viewer |
| `targets_cache(grp,ts,data)` | `/api/v1/targets` của leader (engine làm mới mỗi `targets_refresh`, mặc định 300 s) |
| `outbox(id,ts,receiver,text,kind,rule_id,severity,tag,sent_parts,sent_sig)` | tin đã xếp hàng nhưng chưa xác nhận gửi; `sent_parts` (migration 4) = số chunk đã gửi, `sent_sig` (migration 5) = chữ ký cách chia chunk |

Control kinds engine hiểu: `reload`, `pause`, `resume`, `state_prune`(older_s,dry,state), `state_reset`(rule|null), `silence_changed`, `probe_now`,
`endpoint_maintenance`(group,endpoint,until), `db_vacuum`, `db_backup`(path). `service.engine_control` chỉ cho reload/pause/resume/probe_now.

**Migration**: `SCHEMA` (CREATE IF NOT EXISTS) mô tả hình dạng HIỆN TẠI cho DB mới; DB cũ đi qua `_MIGRATIONS = [(3,..),(4,..),(5,..)]` theo thứ tự.
Mỗi migration idempotent (`_add_column` bắt "duplicate column"), chạy trong `BEGIN IMMEDIATE`, đọc lại `user_version` bên trong (engine/web/CLI khởi động cùng lúc:
kẻ thua đua thấy kết quả của người thắng). KHÔNG tham chiếu cột/index migrate từ `SCHEMA` (DB cũ chạy SCHEMA trước). Thêm cột = thêm `_mN` + tăng `SCHEMA_VERSION`.

## 5. Danh tính project (`paths.project_name`)
- Layout chuẩn (thư mục cha tên `config`, hoặc cha chứa `projects.yml`, hoặc là config dir đang dùng `-c`/`ALM_CONFIG`): ident = tên thư mục.
- `--project-dir` ngoài layout: `<basename>-<6 hex sha1(realpath)>`, TRỪ KHI `db/<basename>.sqlite` đã tồn tại và (không đọc được chủ, hoặc `meta.project_dir`
  rỗng/trùng thư mục này). **Fail-open**: DB cũ không đọc được (khoá/hỏng, 3 lần thử) thì GIỮ tên cũ + cảnh báo một lần (không bao giờ chuyển sang DB mới rỗng),
  trừ khi chính thư mục này đã có DB dạng hash.
- Supervisor truyền `ALM_CONFIG` cho engine con để mọi tiến trình ra cùng ident. `database.path` mặc định `db/<project>.sqlite` (`<project>` được thay).
- Tên project hợp lệ: `^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$`, không `..`, `shared` là tên dành riêng.

## 6. Tầng config (`config.py`)

**Load** `_load_core`: đọc `main.yml` (PyYAML SafeLoader có số dòng, phát hiện khoá trùng, merge-key `<<:`) -> `settings = deep_merge(default_settings(), default:)` + `_validate_settings`
-> datasources (top-level; `default.datasources` đọc được cho legacy) -> rule inline + file (`config_files` hoặc mọi `rules/*.yml`) -> `parse_rule(raw, rule_defaults)` -> `notify.yml`
-> `Project(name, dir, settings, rules, datasources, canary, notify, files, sig, load_warnings, ident)`. `ConfigError.problems` chứa MỌI lỗi một lần. `lint(project)` -> (errors, warnings):
trùng id, `levels` cần `unit`, notify tồn tại và có default hoặc đủ severity, contacts, regex groups, query kết thúc bằng filter ngưỡng, `on_absent=resolve`, `for` vs `every`/`interval`,
placeholder lạ, depends_on (tự trỏ/không tồn tại/chu trình/parent disabled/groups lệch; `drop_labels` cũ chỉ còn cảnh báo deprecated), hysteresis.
Engine chỉ chạy khi KHÔNG có lỗi lint (cảnh báo không chặn). Hot reload: `signature()` = (path, mtime_ns, size) của main/notify/rule files.

**Rule** (dataclass): `id` (`^[a-z0-9][a-z0-9-]{1,40}$`), `title, enable, query, when (>= mặc định | > | < | <=), levels[(thr,sev)], unit, hysteresis, states[StateSpec], states_http, for_s, repeat_s, every_s, groups(regex full match),
on_absent (nodata|resolve) + nodata_expire_s (mặc định 24h), depends_on, match_on, notify{default,warning,..}, notify_plain, contacts, runbook, message, resolved_message, hide_labels (chỉ ẩn khỏi tin; `drop_labels` cũ = bí danh), rename_labels, overrides[Override], band_change, max_series`.
`when: ==/!=` không còn: dùng `states` + `bad`. `rule_defaults` (khoá DEFAULTABLE) được merge dưới khoá rule. **notify**: chuỗi = đích duy nhất (KHÔNG merge `rule_defaults.notify`, `notify_plain=True`);
dict thì merge khoá còn thiếu từ `rule_defaults.notify`. Severity: info|warning|error|critical.

**Settings** (`default_settings()`; nóng = áp dụng khi reload): `interval`(30), `startup.silence_existing`(true), `notify_band_change`(up_only), `flapping{window_seconds 600,max_reopens 3,mute_seconds 1800}`,
`digest{threshold 5,max_items 20}`, `msg{send_msg true,form_msg markdown,queue_max_size 1000,queue_max_age_seconds 900,telegram_workers 8,per_chat_rate 20}`, `telegram_proxies`, `telegram_api_base`,
`datasource_policy{timeout_seconds 5,max_workers 16,probe_interval 15s,promote_after 3,promote_min_seconds 120,unhealthy_after 2,nodata_after 2,latency_ratio 2.0,latency_min_diff_ms 200,latency_for 5m,min_active_seconds 600,failover_grace_loops 2,max_series 200000,proxies}` (+ khoá tuỳ chọn không có trong `default_settings`: `groups{<grp>: override policy}`, `targets_refresh` 300 s, 0 = tắt),
`datasource_notify`, `healthcheck{enable,schedules ["08:00","23:00"],notify}`, `logging{dir,level,rotate size|daily|none,max_mb,backups,console}`, `database.path`, `config_files`, `rule_defaults`.
Nóng: interval, silence_existing, flapping, band_change, rules, notify/channels, `msg.*` trừ `telegram_workers`, digest, `datasource_policy` (từ R15, Policy + session dựng lại), healthcheck.
KHÔNG nóng (restart): `telegram_workers`, `logging`, `database`.

**Writer** (ruamel round-trip, YAML 1.2): mọi ghi đi qua `_transaction(project_dir, mutate)`: flock `<project>/.lock` -> tính `before = _problems()` -> `mutate(overlay)` (overlay = {path: text mới} trong RAM)
-> `after = _problems(overlay)` -> NẾU có vấn đề MỚI (so đa tập, bỏ vị trí/chi tiết trong ngoặc) thì từ chối `ConfigError("change refused...")`; vấn đề CÓ SẴN không chặn (sửa dần dự án hỏng)
-> `_commit`: backup từng file (`.backup/`), ghi TẤT CẢ file mới ra temp cùng thư mục (fsync, giữ mode/owner), rồi `os.replace` lần lượt; replace lỗi giữa chừng => khôi phục các file đã thay (cả Ctrl+C), `ConfigError(internal=True nếu OSError)`.
`update_notify(fn)` và `update_datasources(fn)` đọc-sửa-ghi TRONG lock (chống lost update giữa web và CLI); `write_rules` import nhiều rule 1 backup + 1 reload.
**Giữ nguyên byte**: comment, thứ tự khoá, thụt lề (lấy mẫu từ file), CRLF, BOM, `---`/`...`, dòng cuối; sửa một rule chỉ đụng khối đó. Symlink được ghi QUA link. Quote: ruamel là YAML 1.2 nhưng engine đọc bằng PyYAML (1.1) =>
`_safe_str`/`_yaml11` ép quote chuỗi mà 1.1 đọc thành kiểu khác (`10:30`, `0123`, `yes/no/off`, `~`); `load_yaml12` (service) dùng cho file rule thô. Hạn chế: anchor không dùng và khoảng trắng cuối dòng bị bỏ; file trộn nhiều kiểu thụt lề được chuẩn hoá;
`|` có thể thành `|-` ở rule cuối không có newline.
Quyền: `notify.yml` 0600; backup bí mật 0600, thư mục `.backup` 0700. Giới hạn thay đổi thực tế: `write_settings(patch)` merge vào `default:`; `copy_from` bỏ `database.path`/`logging.dir` tường minh (trừ giá trị có `<project>`).

## 7. Tầng service (CLI và web dùng chung)
- `service.py`: không print, không Flask, không argparse. Đọc mở SQLite read-only (không bao giờ tạo DB); ghi chỉ vào `control`, `silences`, `users` và YAML qua writer, rồi `_post_reload` (control `reload`).
  Bí mật (token bot, hash) không bao giờ trả ra; `mask_settings`/`_mask_secrets`.
- `Context(project, base, project_dir, config_dir, clock, ...)`: cache `Project` theo `signature`, `db_ro()/db_rw()`, `engine_alive()` = `heartbeat_age <= 3 x interval`.
- **`ServiceError(code, message, details)`** code ∈ not_found | invalid | conflict | forbidden | unavailable | internal.
  - CLI exit: `0` OK, `1` WARN, `2` ERR (mọi ServiceError KHÁC invalid, gồm conflict/not_found/forbidden, và crash), `3` usage/**invalid**; `alm health|status`: HEALTH_OK 0, WARN 1, ERR 2; `alm web` lỗi bind 2; engine trùng 75.
  - HTTP: not_found 404, invalid 400, conflict 409, forbidden 403, unavailable 503, internal 500 (thông điệp ẩn "internal error"), unauthorized 401; login quá nhiều lần 429 (+`Retry-After`); 415 nếu mutation không phải JSON; 413 body > 1 MB.
- Hàm chính theo nhóm: alerts/events/rules/`rule_save|delete|import|simulate|send_test|test`, endpoints/groups/maintenance/targets (`targets`, `target_show`, coverage), notify (`notify_save|delete|test`, `bot_check`), silences, state (`state_orphans|prune|reset`),
  settings, projects, users/`authenticate`/`change_password`, `logs`, `config_check`, `db_*`, `status`, `health` (mã ENGINE_DOWN, ENGINE_STALLED, STATE_DB_ERROR, LOOP_OVERRUN, ENGINE_PAUSED, CONFIG_RELOAD_FAILED, DS_GROUP_DOWN, DS_GROUP_DEGRADED, DS_MAINTENANCE, DS_DATA_MISSING, RULE_QUERY_FAILING, RULE_SERIES_CAPPED, TG_QUEUE_BACKLOG, TG_SEND_FAILING, ALERTS_NODATA, TARGETS_DOWN, TARGET_JOB_UNWATCHED).
- Hành vi cố ý: `rule_send_test` và `notify_test` luôn gửi thật dù `msg.send_msg=false` (công tắc chỉ chặn cảnh báo), tin có tiền tố `[TEST] `; xoá group/receiver/rule đang được tham chiếu => `conflict` (group có `--force`); xoá/đổi tên là dry-run trừ khi `--yes`.
- Hai kiểu YAML: `KEY=VALUE` của CLI dùng YAML **1.1** (như engine đọc: `yes`->true) nhưng giữ chuỗi cho `10:30`/`0123` (kèm note; `KEY:=RAW` hoặc `--str` ép chuỗi); file rule thô/`rule import`/`rule edit` đọc bằng YAML **1.2** (`load_yaml12`).

## 8. Web (`web/app.py`)
- **Xác thực fail-closed**: cookie phiên ký (`alm_session`, HttpOnly, SameSite=Lax, Secure nếu `web.cookie_secure` hoặc HTTPS qua proxy tin cậy `web.trust_proxy` -> ProxyFix), khoá ký `db/.web_secret` (0600, tạo nguyên tử dưới flock; file rỗng/cụt được tạo lại, chỉ làm user đăng xuất).
  Idle 12 h; phiên gắn `fp` = hash(pw_hash) => đổi mật khẩu/xoá/khoá user thu hồi mọi phiên; `/api/logout` ghi `sid` vào `REVOKED` (RAM, restart quên nhưng idle 12 h vẫn áp dụng). Lỗi backend auth => 503, không mở API.
- **CSRF** cho mọi mutation: `Content-Type: application/json` + `Origin` cùng host (Origin `null` bị từ chối) + header `X-ALM-CSRF` khớp token phiên. Chuỗi bảo vệ: kiểm tra project (`?project=`) phải thuộc registry.
- **Vai trò**: `admin` ghi được; `viewer` chỉ đọc (mutation 403 trừ `/api/password`, `/api/logout`). `must_change` (admin/admin mặc định, hoặc đặt lại) chỉ cho `/api/me`, `/api/password`, `/api/logout`.
- **Throttle** (`auth.THROTTLE`): khoá theo cặp (user, ip) sau 5 lần sai (60 s) và theo ip; bộ đếm theo user (50 lần/10 phút) chỉ ghi cảnh báo "possible password spraying" + audit, KHÔNG khoá (kẻ tấn công từ xa không khoá được admin). Trần 50 000 khoá mỗi loại, quét định kỳ.
  Chính sách mật khẩu: >= 12 ký tự, có hoa/thường/số, khác `admin`/tên user, khác mật khẩu cũ. User chỉ quản lý bằng CLI (`alm user ...`); web chỉ `GET /api/users` (không hash).
- **Redaction cho viewer**: `_viewer_secrets` (khoá có token/password/secret/api_key => `***` + 4 ký tự cuối), `scheme://user:pass@` che mọi chuỗi, `user:pass@host` trần chỉ che dưới khoá giống endpoint (proxy/url/host/addr/dsn...; hệ quả: chuỗi kiểu `job:node@host` ở khoá khác có thể bị che nhầm hoặc không);
  `_redact_paths` rút đường dẫn tuyệt đối về basename (logs, events, health); `/api/db` ẩn path; `config/check?network=1` chỉ admin. Admin cũng nhận `_mask_obj` (che credential trong URL).
- **Quy ước API**: JSON nghiêm (NaN/Infinity/1e999 => 400); kiểu NGHIÊM: `bfield` (bool thật, `"false"` là 400), `str_list`/`check_lists` (list phải là list), `num_field`, `check_until` (epoch/ISO/duration/`forever`, tương lai, <= 10 năm);
  `limit/offset` bị kẹp; thân yêu cầu <= 1 MB; header an ninh (CSP `default-src 'none'; script-src 'self'...`, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `Cache-Control: no-store` cho /api/). Mutation thành công ghi `audit` event (không ghi body vì có thể chứa secret).
  Static: `/` -> `overview.html`, chặn `api/` và đường dẫn bắt đầu bằng `.`. UI: 12 trang html + `assets/{app,api,common,i18n,p-*.js,theme.css}`; EN/VI trong `i18n.js` (EN là khoá); test `StaticScan` cấm chuỗi `http://` trong JS.
- `alm web` lỗi bind (cổng bận/quyền/địa chỉ) => 1 dòng log rõ + exit 2; không có waitress thì werkzeug threaded.

## 9. Notify pipeline (`notify.py`, `channels/`)
- **Cấu hình** (`notify.yml`): `channels{name:{type: telegram, bot_token, proxy: default|none|url}}`, `receivers{name:{channel, chat_id, topic_id}}`, `groups{name:[receiver|group..]}` (chu trình bị lint), `contacts{name: "@handle"}`.
  `chat_id` số (`-100...`) hoặc `@channelname`; `topic_id` số nguyên dương. `resolve(name)` -> danh sách receiver. Contacts trong tin chỉ in TÊN (handle chỉ để khai báo).
- **Route**: `rule.route_name(severity)` = `notify[severity]` hoặc `notify.default`. `alert/band_up/improving/flapping/flap_muted` lưu receivers vào entry (hợp nhất khi band_up sang severity khác); `resolved/nodata/reminder` dùng danh sách đã lưu (nếu rỗng thì route lại).
- **Render** (4 dòng + tuỳ chọn): `---- <title> ----`, `Datasource_group:`, `Hostname:` (nhãn đầu tiên trong hostname/host/node/nodename/instance) hoặc `Labels:`, `Severity: <header>`, `Message:`, `Duration:` (chỉ Resolved), `Runbook:` (không ở Resolved), `Contacts:`.
  Placeholder `{{ value }} {{ unit }} {{ state }} {{ labels.x }} {{ rule }} {{ group }} {{ title }} {{ severity }} {{ band }} {{ duration }} {{ flaps }} {{ endpoint }}` (lạ => rỗng; `endpoint` hiện chưa được engine điền).
  `form_msg`: markdown (code block, backtick thay `ˋ`) | html (`<pre>` + escape) | text. Tin dài chia theo dòng (đo bằng UTF-16 code unit, giới hạn 4096).
- **Digest** (`flush()` cuối tick): nhóm theo (rule, kind, severity, receiver) giữ thứ tự theo sự kiện đầu của nhóm; một sự kiện KHÔNG gia nhập nhóm nếu làm đảo thứ tự với sự kiện khác cùng series+receiver; nhóm > `digest.threshold` => 1 tin digest (`max_items` dòng, "... and N more").
- **Hàng đợi/outbox**: `_enqueue` ghi `outbox` TRƯỚC khi quyết định bỏ (at-least-once); `engine.tick` gọi `notifier.flush()` TRƯỚC `_persist()` (crash giữa chừng => tin lặp, không mất). `send_msg=false` => ghi vòng `recent` "not sent", không outbox.
  Hàng đầy (`queue_max_size`): đẩy ra tin ưu tiên thấp cũ nhất (reminder/improving/flapping/info-không-phải-resolved); nếu tới tin mới ưu tiên thấp thì bỏ tin mới; nếu không còn tin thấp thì bỏ tin cũ nhất. TTL `queue_max_age_seconds` (900 s): hết hạn thì bỏ (+xoá outbox).
- **Pacing**: token bucket theo (channel, chat_id): burst <= 10, tốc độ `per_chat_rate`/phút, 1 token mỗi chunk (hoàn lại phần chưa gửi); thứ tự theo chat được giữ (chat bận/đang backoff thì tin sau cùng chat chờ).
- **Gửi** (`_deliver`) mỗi chunk `Channel.send`: Telegram POST JSON timeout (5,10), tối đa 3 lần trong 1 lần gọi (lỗi mạng/5xx/407/408/200-không-JSON: backoff 1,2 s; 429: chờ `retry_after` tối đa 60 s inline; 400 "can't parse entities": thử lại 1 lần dạng text thuần;
  400/401/403/404: không retry; `migrate_to_chat_id` báo rõ). Lỗi retryable ở tầng `Notifier`: đặt lại hàng với backoff 5,10,20,40,60 s (và >= `retry_after`) cho tới hết TTL; lỗi vĩnh viễn: bỏ + log ERROR.
  **Resume chunk**: `sent_parts` + `sent_sig` (sha1 của `form_msg` + các chunk) được ghi vào outbox; khởi động lại hoặc retry tiếp tục sau chunk đã gửi; chữ ký đổi (cách chia khác) hoặc `sent_parts >= số chunk` => gửi lại từ đầu (chấp nhận trùng hơn mất).
  Khi `stop()` (shutdown): lỗi tạm thời giữ outbox để gửi lại lần khởi động sau. `stop()` có một deadline chung < 12 s (< `KILL_AFTER` 15 s của supervisor).
- **send_test**: luôn gửi thật (bỏ qua `send_msg`), nhưng TÔN TRỌNG pacing (chờ tối đa 30 s lấy token và chat rảnh; 429 chờ tối đa 10 s) và đánh dấu chat bận để không chen ngang worker; tiền tố `[TEST] `.
- **Healthcheck / datasource notice** là `submit_text` (Item `kind=text`, `tag`), không phải sự kiện: healthcheck theo lịch `HH:MM` giờ máy, đánh dấu `meta.hc:<at>` TRƯỚC khi gửi (mất một tin tốt hơn gửi lặp mỗi tick).
- Bí mật: token chỉ nằm trong `notify.yml`; log/ngoại lệ/ring `recent` đều qua `scrub`; bộ lọc gắn cho urllib3/requests.

## 10. Datasource (`datasource.py`)
- Group = nhiều replica của MỘT Prometheus; engine chỉ query LEADER. Với cephadm chỉ một replica có metric ceph nên mỗi endpoint được probe nhẹ: `GET /-/ready` (404 chấp nhận) + `query=1` đo latency + canary queries (series >= 1). `probe_interval` 15 s, chạy ở thread nền (engine dùng đồng hồ thật), lỗi probe không bao giờ ném ra engine.
- **`elect(gs, now, policy)`** (thuần, test theo bảng): chưa có leader => chọn ứng viên `_qualified` (up, fails=0, đủ canary) theo priority cao nhất, trong cùng priority là thứ tự config trừ khi có endpoint nhanh hơn rõ rệt (ratio `latency_ratio` VÀ chênh >= `latency_min_diff_ms`);
  không ai đủ canary => `data_missing` (endpoint qua nhiều canary nhất); không ai up => `group_down`. Leader khoẻ thì **dính (sticky)**; chỉ đổi cho ứng viên đã `_promotable` (>= `promote_after` probe tốt, tốt >= `promote_min_seconds`, không flap, không đang cooling) vì: priority cao hơn, leader flapping (tỉ lệ lỗi gần đây), hoặc chậm liên tục `latency_for` (và giữ tối thiểu `min_active_seconds`).
  Leader xấu (maintenance, down: `fails >= unhealthy_after` hoặc `fetch_fail_n >= unhealthy_after`, nodata: canary thiếu `nodata_after` lần) => đổi ngay sang ứng viên promotable, nếu không có thì qualified chưa promote, rồi fallback. Lỗi chỉ ở fetch thật (probe vẫn ổn): chỉ đổi sang replica không lỗi tương tự và không đang cooling, không có thì ở lại.
  Endpoint bị hạ vì fetch lỗi bị `cooling` (`fetch_demoted_at`) `min_active_seconds` (chống flap leader).
- **Fetch**: mỗi (group, query) duy nhất 1 request tới leader (pool `max_workers`, timeout `(min(3,t), t)`, `requests.Session` theo endpoint, `trust_env=False`), bỏ `__name__`, NaN/Inf; vượt `max_series` => cắt + `truncated`. `FetchResult.ok`: True | False (mạng/5xx/không leader) | None (4xx: query bị từ chối).
  Fetch lỗi => `note_failure` (tính như probe hỏng, bầu lại ngay), `_reprobe` leader, thử lại 1 lần trên leader mới. 1 query thành công trong loop => endpoint hoạt động, query lỗi khác không bị quy cho endpoint.
- **Sự kiện** (`endpoint_events` + thông báo tới `datasource_notify`): `switch` (lần bầu đầu lúc startup chỉ ghi lịch sử, không báo), `down` (standby down, cooldown 600 s/endpoint), `group_down`, `group_up` (có grace), `nodata` (data_missing). Gộp một tin/tick.
- **Grace**: sau switch/group_up, `failover_grace_loops` (2) vòng engine KHÔNG đánh giá group đó (không đếm vắng/nodata giả). Vòng chỉ tính khi engine thật sự gọi `in_grace()` (failover giữa tick trong thread probe không đốt grace).
- **Maintenance**: `maintenance_until` trong config hoặc control `endpoint_maintenance`; hết hạn tự dọn; endpoint đang bảo trì không đủ điều kiện leader. `data_ok(group)`: leader up nhưng thiếu canary => engine không đếm vắng thành nodata cho group đó.
- Khôi phục từ `endpoint_state` sau restart (leader, leader_since, bộ đếm). Group không leader lúc đầu => chưa đánh giá cho tới khi probe xong.

## 11. Khoá và đồng thời (mô hình)
| Cơ chế | Phạm vi | Ghi chú |
|---|---|---|
| `flock <project>/.lock` | mọi ghi config (`_transaction`), `backup_project` | web + CLI + import không giẫm nhau; không giữ khoá khi gọi mạng |
| `flock db/<ident>.engine.lock` | 1 engine/project | exit 75; supervisor thử lại mỗi 30 s, log 1 lần |
| SQLite WAL + busy_timeout 5 s | engine ghi, CLI/web đọc ro; migration `BEGIN IMMEDIATE` | tick bị khoá DB: log, không crash (`handle_control` bắt `sqlite3.Error`) |
| `db/.web_secret.lock` | tạo khoá ký web | 2 web cùng khởi động ra cùng một khoá |
| `projects.yml` flock + atomic_write + backup | registry | supervisor đọc `create=False`, không bao giờ tạo lại |
| RLock trong `Db`, `_cond` trong `Notifier`, `_lock` trong `DatasourceManager` | trong process | decision thread độc nhất cho state machine |
Supervisor: `projects.yml` mất/hỏng không dừng engine; project phải vắng/disabled LIÊN TỤC >= 10 s (`STOP_CONFIRM_SECONDS`) mới dừng; `enabled` phải là bool thật; heartbeat không đọc được (UNKNOWN) KHÔNG BAO GIỜ là lý do giết engine; engine hung = heartbeat của lần chạy hiện tại cũ hơn `max(120 s, 5 x interval)` sau `START_GRACE` 90 s, hoặc 300 s không có heartbeat nào.

## 12. Spec ngữ nghĩa đóng băng (rút gọn; chi tiết + ví dụ: LOGIC.md)
1. `N = max(1, ceil(for_s / loop_s))`, `loop_s = max(every_s, interval, 1)`. 1 series = 1 entry; id = (rule, group, mọi label trừ `config.IDENTITY_DROP` = `__name__`, `prometheus`, `prometheus_replica`, `__replica__`); không chứa endpoint/value.
2. Phân loại: levels => band = ngưỡng NẶNG nhất đã đạt; states => khớp chính xác thắng range; không khớp = OK; override đầu tiên khớp thay levels (và hysteresis).
3. Hysteresis chỉ áp khi entry `firing`/`nodata` và mẫu mới NHẸ hơn band hiện tại.
4. Pending đếm mẫu xấu LIÊN TIẾP (đổi band không reset); mẫu OK/vắng khi pending => xoá im lặng.
5. Firing đổi band: ứng viên giữ N vòng; xấu hơn => `band_up`; nhẹ hơn => theo `band_change`.
6. Recovery N mẫu OK => `resolved` nếu đã announced; vắng N => `nodata` (hoặc resolved nếu `on_absent=resolve`); nodata quá `expire` => đóng im lặng.
7. Group không leader / grace / fetch lỗi / truncated / canary thiếu: KHÔNG đánh giá vắng.
8. depends_on/match_on: parent firing => con `inhibited` (đóng băng); parent pending => bỏ qua mẫu VẮNG của con.
9. Flapping có decay, baseline lưu DB, silence/pause nuốt rồi báo lại khi hết (`swallowed`), reminder, receivers lưu theo entry.
10. Engine không bao giờ ném exception ra khỏi vòng lặp; lỗi 1 rule/group => log + event `rule_error` giãn 1/10/100/mỗi 100.

## 13. Bất biến KHÔNG được phá
1. Không bao giờ 2 engine cho 1 project (flock + cảnh báo trong docs); engine thứ hai exit 75.
2. State machine thuần: không I/O, không đọc đồng hồ (`Ctx.now`); chỉ một luồng quyết định.
3. `notifier.flush()` (ghi outbox) xảy ra TRƯỚC `_persist()`: at-least-once, tin trùng được chấp nhận, tin mất thì không.
4. Mọi file ghi ra đĩa là atomic (tmp + fsync + replace); config chỉ ghi qua `_transaction` (lock + validate-in-memory + backup + rollback); không sửa YAML bằng ghi đè thủ công.
5. Config lỗi KHÔNG bao giờ làm engine dừng/mất state: reload giữ config cũ + `config_error`; `_apply_project` là transaction (notifier+datasource+thuộc tính engine cùng áp dụng hoặc cùng khôi phục); lỗi lúc khởi động (lint error) thì engine không chạy.
6. Không bao giờ coi lỗi đọc là "không có": heartbeat UNKNOWN không giết engine; `projects.yml` hỏng không dừng engine; DB owner không đọc được giữ tên cũ (fail-open); absence chỉ tính khi câu trả lời đầy đủ (`complete`).
7. Token/password không vào git, log, API response, tin nhắn, backup công khai (0600), prompt gửi đi ngoài; `scrub` ở mọi handler log; viewer không thấy secret/đường dẫn cài đặt.
8. CLI/web dùng CHUNG `service`; hành vi phải giống nhau; invalid=exit 3 / HTTP 400, conflict=exit 2 / HTTP 409.
9. API kiểu nghiêm, không ép kiểu ngầm; unknown project không bao giờ tạo DB/Context mới (`known_projects`).
10. Tin test (`send_test`) luôn gửi thật; `send_msg=false` chỉ chặn cảnh báo.
11. DB mới hơn chương trình bị từ chối; migration idempotent, mỗi cái một transaction.
12. Mọi thay đổi hành vi engine có test; code/comment tiếng Anh; docs tiếng Việt được cập nhật cùng lúc.
