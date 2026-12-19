# API — service layer, REST, CLI contract (cập nhật 2026-12-07 theo code `alm/web/app.py`)

Nguồn sự thật của HTTP API là `alm/web/app.py` (route + validation) và `alm/service.py` (logic). File này mô tả đúng code ở commit hiện tại; khi sửa route hay validation phải sửa file này (+ `docs/11-giao-dien-web.md` §8, test trong `tests/test_web.py`, `tests/test_fix*_web*.py`).

Layers: `alm/service.py` (mọi logic CLI và web cần; không print, không Flask) → `alm/cli.py` + `alm/cli_write.py` (argparse, định dạng) và `alm/web/app.py` (Flask JSON API). Cả hai chỉ dùng `service` cho state/config; không đụng SQL hay YAML trực tiếp.
Engine (`alm/engine.py`) là bên DUY NHẤT ghi `series/events/loops/endpoint_*`. Mọi bên khác chỉ ghi `control`, `silences`, `users` (SQLite WAL, busy_timeout) và YAML config qua writer của `alm.config` (có backup `.backup/`, lock, hot reload).
Engine publish `meta['status']` (JSON: ts, pid, started, version, project, interval, paused, cfg_error, rules, loop{dur,rules,queries,series,firing,sent,failed_q,lag}, loop_n, notifier{sent,failed,queued,dropped,rate_limited,last_error}, alerts{firing,pending,nodata,closed,critical,warning,quiet}, rule_errors, ds{grp:{leader,leader_since,endpoints:[...]}}) và `meta['heartbeat']` mỗi loop. "Engine alive" = heartbeat trẻ hơn 3×interval.

## paths (`alm/paths.py`)
`base()` = $ALM_HOME hoặc thư mục chứa package `alm`; `config_dir()` = $ALM_CONFIG hoặc base/config; `db_path(project)` = base/db/<project>.sqlite (hoặc settings.database.path); `log_dir()` = base/log; `projects_file()` = config_dir/projects.yml. Chọn project: `-p/--project` hoặc $ALM_PROJECT (còn đọc $TGALERT_PROJECT cho tương thích), nếu không thì project mặc định của registry. `project_name(project_dir, config)`: thư mục cha tên `config` / có `projects.yml` / là config dir đang dùng thì tên = basename; thư mục khác (`Context(project_dir=...)`) lấy `<basename>-<6 hex sha1(realpath)>` trừ khi `db/<basename>.sqlite` đã tồn tại (giữ DB cũ, không bao giờ chuyển sang DB rỗng). Xem docs/14.

## service.py — chữ ký chính (raise `ServiceError(code, message, details=None)`; code: not_found, invalid, conflict, forbidden, unavailable, internal)
```
class Context(project=None, base=None, project_dir=None, config_dir=None, clock=None, session_factory=None, control_timeout=30.0)
    .name .dir .config_dir .projects_file .project() (nạp lại khi signature đổi) .project_or_none() .db_ro() .try_db_ro() .db_rw() .settings() .engine_status()->dict|None .engine_alive()->bool .now() .close()
status(ctx) -> {project, engine{alive,pid,up_s,version,paused,heartbeat_age_s,interval,cfg_error}, loop{...p95_s,max_s}, sender{...}, data{groups,endpoints,active,standby,cooldown,maintenance,nodata}, rules{enabled,disabled,total}, alerts{firing,critical,warning,pending,nodata,inhibited,silenced,quiet}, targets{...}, health{status,checks}}
health(ctx) -> {status:'HEALTH_OK'|'HEALTH_WARN'|'HEALTH_ERR', checks:[{code,severity:'INF'|'WRN'|'ERR',summary,detail:[...]}]}
alerts(ctx, state, severity, rule, group, q, limit=200, offset=0) -> {total, counts{...}, items:[{id,rule,title,group,labels,state,severity,band,value,since,notified_at,receivers,quiet,held_by}]}   # id = "rule~skey~group"
alert(ctx, id) -> alert + timeline ; events(ctx, limit, kind, rule, group, before_id, since) ; events_after/last_event_id/loops_after/last_loop_id (CLI watch)
rules(ctx) ; rule(ctx,id) -> {rule, yaml, series_sample} ; rule_find(ctx,text) ; rule_lint(ctx, rule_dict, orig_id) -> {errors,warnings,yaml}
rule_save(ctx, rule_dict, orig_id=None) -> {id,file,warnings}   # rename: refuse when a rule depends_on the old id (409, details=[ids]); warns about silences that no longer match
rule_delete(ctx,id) -> {closed_alerts,dependents} ; rule_set_enabled(ctx,id,enabled) -> {id,enable,file}
rule_import(ctx, text, overwrite=False) -> {imported:[id], skipped:[id], errors:[{id?,error,code:'invalid'|'conflict'}]}   # 1 lock, 1 backup, 1 reload; <=500 rules, text <=500000 chars, <=20 YAML aliases
rule_simulate(ctx, rule_dict_or_id, values:str, interval=30, hold=None) -> {rows:[{loop,t,value,band,state,messages}], n_loops, n_messages}
rule_send_test(ctx, rule_id, target, band=None, preview=False, kind='alert'|'resolved') -> {rule,kind,band,severity,value,text,default_target,bands,sent,results:[{receiver,ok,detail}]}
rule_test(ctx, id, group=None, limit=50) -> live one-shot query on the group's leader (no state change, nothing sent)
endpoints(ctx) ; endpoint_history(ctx, since=None|'24h'|'7d'|epoch|ISO, group, limit) ; endpoint_stats(ctx, days) ; endpoint_probe(ctx, group)
group_save(ctx, name, endpoints, canary=None, orig_name=None, force=False, dry=False) -> {name[,rules][,dry]} ; group_delete(ctx, name, force=False, dry=False) -> {deleted[,rules][,dry]}
group_rule_refs(ctx, group, new_name=None, deleting=False) -> [rule ids whose narrow `groups` regex points at the group]   # catch-all (.*, .+) never counts
endpoint_save(ctx, group, ep, orig_addr=None) ; endpoint_delete(ctx, group, addr) (refuse last endpoint -> 409) ; endpoint_maintenance(ctx, group, addr, until=None|epoch|ISO|'2h'|'forever')   # None clears
targets(ctx, group, down_only, host, refresh=False, job=None) -> {summary, items, coverage} ; target_show(ctx, host, group=None, refresh=True) -> {host, items, parent_rules, watched, unscoped_rules, parent_alerts, held_children}
notify_get(ctx) ; notify_save(ctx, kind in bot|receiver|group|contact, item, orig_id=None) ; notify_delete(ctx, kind, id, dry=False) (refuse when used) ; notify_test(ctx, name, text=None) -> [(receiver,ok,detail)] ; bot_check(ctx,id) ; receiver_info
silences(ctx, active_only) ; silence_save(ctx, id=None, rule, match, until, reason, by) -> {id,until} ; silence_delete/expire(ctx,id) ; silence_preview(ctx, rule, match) -> {matches:n,...}
state_orphans(ctx, older_s=0) ; state_prune(ctx, older_s, dry=True, wait=True) ; state_reset(ctx, rule=None, wait=True, dry=False)
settings_get(ctx) ; settings_save(ctx, patch) -> {warnings}   # rejects `datasources`/`rules` keys and any masked secret (xxx...yyy, ***:***@) written back
projects(ctx) ; project_enable/disable/set_default/create(name, copy_from)/delete
users(ctx) ; user_add/passwd/delete/lock/unlock ; ensure_admin(ctx) ; authenticate(ctx, name, password, ip) -> user|None ; session_user(ctx,name,fp) ; change_password(ctx,name,old,new)
logs(ctx, source='engine'|'supervisor'|'web', level, q, limit=300 (max 5000), before) -> [{ts,level,logger,msg,...}]   # q = case-insensitive substring on msg+logger
config_check(ctx, network=True) ; db_info ; db_backup(ctx,dest=None) ; db_prune_history ; db_vacuum
engine_control(ctx, kind in reload|pause|resume|probe_now, wait=True)
```
Mọi hàm list đều có giới hạn; không bao giờ trả secret (bot token bị che bởi `alm.util.mask_secret`: `123456...UVWX`).
Auth (`alm/auth.py`): scrypt N=2^14 r=8 p=1; chính sách mật khẩu: 12..256 ký tự, có hoa + thường + số, không phải `admin`/tên user, khác mật khẩu cũ; `ensure_default_admin` tạo `admin/admin` với must_change=1 khi bảng users rỗng; Throttle trong RAM: 5 lần sai khoá 60 s theo cặp (user,ip) và theo ip; bộ đếm theo user chỉ cảnh báo (spraying), không khoá.

## REST — tổng quan
JSON vào/ra, mọi route dưới `/api`. Lỗi luôn là `{"error":{"code","message","details"}}` (404/405/413 cũng JSON). Mọi route nhận `?project=NAME` (mặc định = project mặc định; tên lạ -> 404 `not_found` "unknown project" TRƯỚC khi tới service; tên sai định dạng `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` -> 400).

### Mã lỗi -> HTTP
| code | HTTP | Ghi chú |
|---|---|---|
| invalid | 400 | validation (kể cả service `invalid`). Riêng body > 1 MB: 413 `invalid`; Content-Type sai: 415 `invalid` |
| unauthorized | 401 | chưa đăng nhập / phiên hết hạn / bị thu hồi / sau logout |
| invalid_credentials | 401 | login sai (không phân biệt sai tên hay sai mật khẩu; tài khoản bị khoá thủ công cũng trả đúng lỗi này) |
| forbidden | 403 | CSRF sai/thiếu, cross-origin, `read-only account`, service `forbidden` (vd sai mật khẩu hiện tại ở /api/password) |
| must_change_password | 403 | user còn cờ must_change gọi route ngoài `/api/me`, `/api/password`, `/api/logout` |
| not_found | 404 | |
| method_not_allowed | 405 | |
| conflict | 409 | trùng id/tên, còn tham chiếu, rule con `depends_on`... `details` thường là danh sách id |
| too_many_attempts | 429 | chỉ ở /api/login; kèm header `Retry-After` (giây) và `details.retry_after` |
| internal | 500 | log chỉ ghi server, response chỉ "internal error" |
| unavailable | 503 | lỗi khi xác thực = FAIL CLOSED (xoá phiên, không bao giờ cho qua); service `unavailable` |

### Xác thực, CSRF, phiên (hàm `guard` trong `create_app`)
- Mọi `/api/*` (trừ `POST /api/login`) cần phiên. Cookie `alm_session` ký (Flask secure cookie), `HttpOnly`, `SameSite=Lax`, `Secure` khi `web.cookie_secure` hoặc (`web.trust_proxy` và request HTTPS qua proxy). Khoá ký 32 byte lưu ở `<thư mục DB>/.web_secret` (0600, tạo atomic dưới flock; file rỗng/cụt được tạo lại -> mọi phiên cũ mất hiệu lực).
- Phiên hết hạn sau 12 giờ không hoạt động (`last` được gia hạn mỗi request). Logout đặt `sid` vào set REVOKED trong RAM (restart web quên, nhưng hạn 12 h vẫn áp dụng). Đổi mật khẩu / khoá / xoá user làm phiên cũ mất hiệu lực (phiên giữ fingerprint của pw_hash; `service.session_user` kiểm mỗi request).
- Mutation = method khác GET/HEAD/OPTIONS: bắt buộc (1) `Content-Type: application/json` (mimetype), nếu không 415; (2) `Origin` (nếu có) cùng host với request (`Origin: null` bị từ chối) nếu không 403 "cross-origin request refused"; (3) header `X-ALM-CSRF` bằng `csrf` token của phiên (lấy từ `/api/me` hoặc response của login/password), so sánh `hmac.compare_digest`, nếu không 403. Kiểm (1)(2) chạy cả với /api/login.
- Vai trò: `viewer` chỉ GET; mutation trả 403 `read-only account`, trừ `SELF_SERVICE` = `/api/password`, `/api/logout`, `/api/rules/check-yaml`, `/api/rules/lint` (chỉ validate, không ghi). `admin` làm tất cả. Quản lý user KHÔNG có trên web (chỉ `GET /api/users` liệt kê).
- Throttle login: xem service `authenticate` (cặp user+ip, user, ip). Sau khi login: `auth.THROTTLE.pop_spray()` ghi audit "possible password spraying".
- Header mọi response: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, CSP `default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'`; `Cache-Control: no-store` cho `/api/*`, `no-cache` cho file tĩnh.
- Audit: mọi mutation thành công ghi event `audit` (`"<user> <METHOD> <path> project=<p>"`), KHÔNG ghi body. Route đọc-chỉ (lint/simulate/test/probe/preview) đặt `audited=False`; send-test và notify-test tự ghi audit riêng (send-test chỉ khi không preview).
- Viewer redaction: `/api/health`, `/api/overview`, `/api/events` (đệ quy các khoá msg/message/detail/summary/text) và `/api/logs` (msg), `/api/config/check` (detail) chỉ còn basename cho đường dẫn tuyệt đối (`/api/...` được giữ); `/api/settings` và `/api/notify` che mọi khoá giống secret (token|password|passwd|secret|api_key) còn tối đa 4 ký tự cuối (`***abcd`, ngắn hơn 12 ký tự -> `***`), che `://user:pass@` trong mọi chuỗi, và `user:pass@host` không scheme chỉ khi dưới khoá giống endpoint (proxy|proxies|url|uri|endpoint|addr|ipaddr|host|dsn). Admin vẫn thấy `://user:pass@` bị che trong `/api/settings`. `/api/db` bỏ `path` cho viewer.

### Parse JSON và helper validation (quy tắc STRICT)
- Body rỗng = `{}`. Body phải là JSON object (list/scalar -> 400 "body must be a JSON object"). Parse bằng `json.loads(..., parse_constant=...)`: `NaN`, `Infinity`, `-Infinity` -> 400 `invalid`; literal tràn như `1e999` (ra inf) -> 400 "numbers must be finite"; JSON hỏng / RecursionError -> 400 "body must be valid JSON" (không bao giờ 500).
- Bool thật: `bfield(d,key,default)`: thiếu key -> default (default=None nghĩa là bắt buộc -> 400 "X is required (true or false)"); giá trị không phải `true/false` JSON (kể cả `"false"`, `1`, `0`) -> 400. Dùng cho: `overwrite`, `enabled`, `force`, `dry`, `wait`, `preview`.
- Số: `num_field` loại bool, yêu cầu int/float trong [lo,hi].
- List: `str_list` — khoá phải là list; phần tử phải là string (với `endpoints` của group còn cho phép object); chuỗi trần hoặc kiểu khác -> 400. `check_lists` áp cho các khoá `depends_on, match_on, contacts, drop_labels, members` (rule, settings patch và `rule_defaults`; với notify group thì `members`, `receivers`).
- Query param: `iparam` (int, kẹp vào [lo,hi], sai kiểu -> 400), `fparam`, `bparam` (`1|true|yes|on`), `sparam` (cắt theo maxlen, rỗng = None).
- `until` (silence, alert silence, maintenance) — `check_until`: rỗng/None/false = bỏ qua (maintenance: xoá); bool -> 400; `forever|true|indefinitely` = không giới hạn; còn lại qua `service.parse_when` (epoch số, ISO — có offset/`Z` là tuyệt đối, naive là giờ LOCAL —, hoặc duration `2h`/`+30m`); không hợp lệ -> 400; phải ở TƯƠNG LAI (`ts > now`) và không xa hơn 10 năm (`MAX_UNTIL_YEARS`). Ngoại lệ: PUT silence gửi lại đúng `until` đang lưu (hoặc bỏ trống) thì không kiểm lại (silence `forever`/đã hết hạn vẫn sửa được lý do).

## REST — bảng route đầy đủ
Cột Role: `any` = admin hoặc viewer đã đăng nhập; `admin` = chỉ admin (viewer nhận 403 read-only vì là mutation).

### Auth
| Method path | Role | Body / params | Response |
|---|---|---|---|
| POST /api/login | public | `{username|name, password}` (cả hai bắt buộc, name ≤128, pw ≤512 -> 400) | `{user{name,role,must_change}, csrf, projects[enabled], default_project, ui{title,language,theme}}`; 401 invalid_credentials; 429 too_many_attempts |
| POST /api/logout | any | `{}` | `{ok:true}` |
| GET /api/me | any (kể cả must_change) | - | như login |
| POST /api/password | any (kể cả must_change) | `{old, new}` | như login (phiên mới, csrf mới); 403 sai mật khẩu hiện tại; 400 vi phạm policy |

### Đọc (role any)
| Path | Params | Response |
|---|---|---|
| GET /api/status | - | `service.status` |
| GET /api/health | - | `service.health` (viewer: redacted) |
| GET /api/overview | - | `{status, health, events(15), endpoints, loops[{ts,dur,firing}] (40 gần nhất), switches (7 ngày, 10)}` (viewer: redacted) |
| GET /api/alerts | `state, severity, rule, group, q, cat (first word of rule id), sort(severity\|rule\|group\|value\|since), dir(asc\|desc), limit(1..500, def 200), offset(0..1e6)` | `{total,counts,facets{cat,group},items}` (facet = counted with every other filter) |
| GET /api/bell ; POST /api/bell/read | `limit, show(all\|active\|critical\|warning\|info\|nodata\|resolved)` ; `{all:true, upto, show?}` or `{id, event}` (any logged-in user, own marks) | `{unread, items[], ids[], last, counts{category}, matched}`: one entry per alert from events alert/band_up/nodata/flapping/ds_group_down/resolved, minus silenced, baseline-quiet and acked; state in db meta `bell:<user>`; never marked = last 24 h |
| GET /api/alerts/<id>/timeline ; /values | `episode` (series `since`) | steps recorded by the engine (alm/trace.py, table `traces`; confirmed steps from events for older episodes), levels, episodes[] ; values = query_range of the rule query narrowed to the series `{points, error}` |
| GET /api/alerts/<id> | id `rule~skey~group` (số nguyên được ép int) | alert + timeline; 404 |
| GET /api/events | `limit(1..1000, def 100), kind, rule, group, before_id` | list sự kiện (viewer: redacted) |
| GET /api/rules | - | list rule + lint + counts |
| GET /api/rules/<id> | - | `{rule, yaml, series_sample}`; 404 |
| GET /api/endpoints | - | `{groups:[...]}` |
| GET /api/endpoints/history | `since` (`24h|7d|epoch|ISO`, service parse; KHÔNG chỉ số), `group`, `limit(1..2000, def 200)` | list endpoint_events |
| GET /api/endpoints/stats | `days(1..365, def 30)` | rows |
| GET /api/targets | `group, down_only(bool), host, job, refresh(bool)` | `{summary,items,coverage}`; `refresh` (gọi Prometheus live) chỉ có hiệu lực với admin, viewer bị âm thầm bỏ qua |
| GET /api/targets/host | `host` (bắt buộc, ≤200, trim; rỗng -> 400), `group`, `refresh` (admin only như trên) | `target_show`: `{host, items, parent_rules, watched, unscoped_rules, parent_alerts, held_children}`; 404 nếu không target nào khớp |
| GET /api/notify | - | `{channels(masked), receivers, groups, contacts, used_by}` (viewer: `***abcd`) |
| GET /api/silences | `active_only(bool)` | list |
| GET /api/state/orphans | `older_s(0..10 năm giây)` | list entry |
| GET /api/settings | - | `{default:{...}, sections..., console:{title,language,theme,...}}`; admin: `://user:pass@` bị che; viewer: redaction mạnh |
| GET /api/projects | - | `{projects:[{name,enabled,...}], default, web}` |
| GET /api/users | - | `[{name,role,must_change,locked_until,locked,last_login,created}]` (không bao giờ pw_hash/fails). Từ 2026-12-19: admin thấy tất cả, viewer chỉ thấy dòng của chính mình. Phiên có hạn tuyệt đối 7 ngày (`SESSION_MAX_SECONDS`); `/api/ext/*`: 30 token sai/phút/IP => 429. `/api/logs?source=supervisor|web` chỉ admin xem đủ (user khác bị lọc dòng nhắc project khác) |
| GET /api/logs | `source(engine|supervisor|web, def engine; khác -> 400), level, q (substring KHÔNG regex, ≤100), limit(1..2000, def 300), before, after, meta(bool)` | mặc định list `[{ts,level,logger,msg}]` (cũ -> mới). Có `after=<ts>` (số hữu hạn, sai -> 400): service đọc tối đa 5000 dòng rồi chỉ giữ dòng có ts `>=` cursor (>= để không mất dòng cùng giây), cắt `limit` từ dòng CŨ nhất. `meta=1` -> `{items, truncated}`; `truncated` = đủ 5000 dòng và dòng cũ nhất vẫn >= cursor (có thể mất dòng) |
| GET /api/config/check | `network(bool)` | list `{status,name,detail}`; `network=1` (probe ra ngoài) chỉ hiệu lực với admin; viewer: detail chỉ basename |
| GET /api/db | - | `db_info` (viewer: không có `path`) |

### Ghi (role admin)
| Method path | Body | Response / lỗi chính |
|---|---|---|
| POST /api/alerts/silence | `{rule, match{label:regex}, until, reason}` (`by` = user phiên) | `{id,until}` |
| POST /api/rules | rule dict (trần hoặc `{rule:{...}}`); lists qua check_lists | 201 `{id,file,warnings}`; 409 trùng id; 400 lint fail |
| PUT /api/rules/<id> | như trên; đổi `id` = rename | `{id,file,warnings}`; 404; 409 trùng id hoặc rule khác `depends_on` (details=[ids]) |
| DELETE /api/rules/<id>[?purge_history=1] | - | `{closed_alerts, dependents[, purge: {events, silences}]}`; 409 nếu còn rule con. `purge_history` = engine control `rule_purge` (xoá events/baseline/silence khớp ĐÚNG id; từ chối nếu rule vẫn còn trong config) |
| POST /api/rules/<id>/enable | `{enabled: bool}` BẮT BUỘC | `{id,enable,file}` |
| POST /api/rules/lint | `{rule:{...}, orig_id?}` | `{errors,warnings,yaml}` (không audit) |
| POST /api/rules/simulate | `{rule: dict|id (hoặc id), values:str(<=20000), interval: số 1..86400 (def 30, không bool), hold?}` | `{rows,n_loops,n_messages}` |
| POST /api/rules/<id>/test | `{limit?: int (bool -> 400; không phải int -> 50; kẹp 1..500), group?}` | query LIVE trên leader (không đổi state, không gửi) |
| POST /api/rules/<id>/send-test | `{target: str(<=128), preview: bool=false, band?: str|số (bool -> 400), kind: 'alert'|'resolved' (def alert)}` | `{rule,kind,band,severity,value,text,default_target,bands[],sent,results[{receiver,ok,detail}]}`. `preview:true` chỉ render (không cần target, không gửi, không audit). Gửi THẬT kể cả khi `msg.send_msg:false`, text bắt đầu `[TEST]`. Lỗi: 404 target không phải receiver/group; 400 thiếu target (khi không preview), band không thuộc rule (message liệt kê các band), kind sai, rule không có band. `kind:'resolved'` gắn Duration mẫu 3h25m | |
| (cập nhật 2026-12-07) | body có thêm `sample: bool` | mặc định web = LIVE: query thật, series xấu nhất (`source: live`) hoặc nhãn thật + giá trị mẫu (`live-labels`); `sample:true` = host giả. GET /api/rules/samples trả `{levels, states}` manifest mẫu (lint sạch, drop_labels: []) |
| POST /api/rules/detect-labels | `{query: str, groups?: regex}` (admin) | chạy query 1 lần trên leader thật (không lưu gì): `{group, series_count, took_ms, labels:[{name, sample, count}], sample:{labels, value}\|null}` (bỏ `__name__`, quét tối đa 2000 series); query rỗng/groups sai regex -> 400; không có Prometheus -> 503 |
| POST /api/rules/preview | `{rule: {...}, labels?: {}, value?: num, group?, kind: alert\|resolved}` (admin) | tin nhắn của rule CHƯA LƯU: `{ok:true, text, severity, value, band, source}` hoặc `{ok:false, errors[]}` (không bao giờ 500 vì rule hỏng); có `labels`/`value` = series thật, không có = host giả; không gửi/lưu gì; `show_labels`/`hide_labels` phải là list (400) |
| POST /api/alerts/<id>/reset | `{dry?: bool}` (admin, audited) | quên 1 series (engine control `alert_reset` {rule, group, skey}, xếp hàng, KHÔNG chờ): `{id, rule, state, dry, rule_exists, will_realert_after, queued?, request_id?, engine_alive?}`; giữ baseline nên series xấu quay lại là alert MỚI (không quiet) sau `for`; không có series -> 404. CLI `alm alert reset ID [--yes]` (dry-run mặc định); nút `Reset alert` trong drawer Alert |
| POST /api/alerts/<id>/send-test | `{target, preview, kind: alert|resolved}`; tin nhắn THẬT của series đang theo dõi (nhãn/giá trị/group thật), gắn [TEST], chỉ đọc DB (series/events/outbox không đổi); series đang OK -> 400. Trả thêm `source: live|stored` (live = truy vấn Prometheus ngay lúc đó, khớp series theo "nhãn lưu trong DB ⊆ nhãn live", ưu tiên khớp đúng hoàn toàn rồi series xấu nhất; stored = fallback khi không truy vấn/khớp được) và `stale` (stored + series nodata/closed). Nút `Send test` trong drawer Alert (admin) |
| POST /api/rules/import | `{text: YAML ({rules:[...]} hoặc list), overwrite: bool=false}` | 200 luôn (kể cả có lỗi từng rule): `{imported:[ids], skipped:[ids], errors:[{id?,error,code}]}` với `code` = `invalid` (lint fail) hoặc `conflict` (trùng id / đã tồn tại). 400 khi text rỗng / >500000 ký tự / YAML hỏng / >20 alias / không phải list rule / >500 rule |
| POST /api/endpoints/probe | `{group?}` | probe live (không đổi state) |
| POST /api/endpoints/groups | `{name, endpoints:[str|{endpoint|addr,priority,note,maintenance_until}], canary:[str]}` | 201 `{name}`; 409 trùng; 400 không có endpoint / tên có khoảng trắng |
| PUT /api/endpoints/groups/<name> | như trên + `force: bool, dry: bool` (name mới = rename) | `{name[,rules]}`; `dry:true` -> `{name,dry:true,rules:[ids]}` không ghi. 409 khi rename mà rule có `groups` hẹp trỏ tới tên cũ (và không khớp tên mới) trừ khi `force`: message "cannot rename group 'X': rules a, b reference it via `groups` (use force to override)", `details` = list id rule |
| DELETE /api/endpoints/groups/<name> | `{force?: bool, dry?: bool}` | `{deleted[,rules]}` / `{deleted,dry:true,rules}`; 409 như trên (delete: rule còn khớp group khác thì không tính); 404 |
| POST /api/endpoints/groups/<g>/endpoints | `{endpoint:{...}}` hoặc phẳng | 201 `{group,addr}`; 409 trùng |
| PUT /api/endpoints/groups/<g>/endpoints/<addr> | như trên (addr mới = rename) | `{group,addr}`; 404/409 |
| DELETE /api/endpoints/groups/<g>/endpoints/<addr> | - | `{group,deleted}`; 409 nếu là endpoint cuối (xoá group thay vì) |
| POST /api/endpoints/groups/<g>/endpoints/<addr>/maintenance | `{until}` (check_until; rỗng = kết thúc bảo trì) | `{group,addr,until}` |
| POST /api/notify/test | `{name (bắt buộc ≤128), text?(<=2000)}` | `[ [receiver, ok, detail], ...]`; gửi thật kể cả `send_msg:false`; audit |
| POST /api/notify/check | `{id}` (bot) | getMe |
| POST /api/notify/<kind> | item (hoặc `{item:{}}`), kind = bot|receiver|group|contact | 201 |
| PUT /api/notify/<kind>/<id> | item | cập nhật/rename (token trống = giữ token cũ) |
| DELETE /api/notify/<kind>/<id> | - | 409 khi còn được dùng |
| POST /api/silences | `{rule, match, until, reason}` | 201 `{id,until}` |
| POST /api/silences/preview | `{rule, match}` | `{matches:n,...}` (không audit) |
| PUT /api/silences/<id> | `{rule, match, until?, reason}`; `until` vắng/rỗng = giữ giá trị lưu | 404 nếu silence không tồn tại |
| DELETE /api/silences/<id> ; POST /api/silences/<id>/expire | - | `{deleted}` / `{expired}` |
| POST /api/state/prune | `{older_s: int>=0 (bool/float -> 400), dry: bool=true, wait: bool=true}` | `{dry,count,entries}`; dry mặc định TRUE |
| POST /api/state/reset | `{confirm:"RESET", rule?, wait: bool=true}` | `confirm` khác "RESET" -> 400 |
| PUT /api/settings | `{patch:{...}}` hoặc patch trần; non-empty dict | `{warnings}`; 400 nếu chứa secret đã bị che hoặc khoá `datasources`/`rules` |
| PUT /api/settings/console | `{title?, language? (en|vi), theme? (auto|light|dark)}` | ghi `web:` trong projects.yml; trả `web` |
| POST /api/projects | `{name, copy_from?}` | 201 |
| POST /api/projects/<name>/enable|disable|default ; DELETE /api/projects/<name> | - | delete chuyển vào `config/.trash` |
| POST /api/engine/<kind> | `{wait: bool=true}`; kind = reload|pause|resume|probe_now (khác -> 404) | `{request_id,status,result,engine_alive}` |
| POST /api/db/backup | `{}` (đích không do client chọn) | `db_backup` |
| GET /api/config/export | admin; trả `.tar.gz` (main.yml, notify.yml, rules, projects.yml không có web.auth, MANIFEST; không DB), audited | `config_export` |
| POST /api/config/import | body = raw tar.gz (Content-Type application/octet-stream, ≤1MB), admin; xem trước trừ khi `?apply=1` | `config_import` -> `config.import_files` |
| POST /api/config/reset | admin; `{apply?: bool, confirm: "RESET"}` (không apply = xem trước) | `config_reset` -> `config.import_files` |
| POST /api/alerts/<id>/ack ; DELETE /api/alerts/<id>/ack ; POST /api/alerts/ack | `{reason (bắt buộc), until?}`; bulk `{ids, reason, until?}`; admin, audited; chỉ là dấu hiển thị (bảng `acks`), `state=acked` liệt kê, mặc định ẩn khỏi All/Firing/Pending/No data | `alert_ack` / `alert_unack` |
| POST /api/db/vacuum | `{}` | `db_vacuum` |

### Tĩnh
`GET /` -> 302 `/overview.html`; `GET /favicon.ico` -> 302 `/assets/favicon.svg`; `GET /<path>` phục vụ `alm/web/static/` (từ chối `api/…` và mọi segment bắt đầu bằng `.` -> 404). Trang: login, change-password, overview, alerts, rules, endpoints, notify, silences, logs, testlab, settings, components (`.html`) + `assets/`. Chạy: `python -m alm web [--host 127.0.0.1] [--port 8080] [--project P] [--config-dir D]` (CLI `alm web` bọc lại; deploy dùng 8780). Có `waitress` (8 thread) thì dùng, không thì werkzeug threaded (log cảnh báo). Bind lỗi (EADDRINUSE/EACCES/EADDRNOTAVAIL) -> 1 dòng log + exit 2 (`listen_error_message`). `web:` trong projects.yml (`cookie_secure`, `trust_proxy`, `title`, `language`, `theme`) được đọc một lần lúc khởi động (riêng title/language/theme đọc lại ở `/api/me`).

## CLI — xem memory/CLI_DESIGN.md (cây lệnh, cờ, exit code, quy tắc giá trị)
Cờ chung `-p/--project`, `-c/--config-dir`, `--json`, `--no-color`, `-v`. Exit 0 OK / 1 WARN / 2 ERR (lỗi dịch vụ khác invalid, không tìm thấy, xung đột, crash) / 3 usage hoặc dữ liệu không hợp lệ. Lệnh phá huỷ dry-run mặc định, `--yes` để làm thật; `--wait` chờ engine xác nhận request `control`.

## Query API chỉ đọc (2026-12-08)
- `alm/queryapi.py` (token + tham số), `service.query_*`, `app.ext_guard`: `/api/ext/{groups,query,query_range,series}` chỉ GET, Bearer token, bật bằng `query_api.enable` (mặc định false).
- Token: bảng `meta` key `query_api_tokens` (chỉ sha256), bắt buộc có hạn <= 720h; quản lý bằng session admin: `GET/POST /api/query-tokens`, `DELETE /api/query-tokens/<id>`.
- `/api/ext/` không đọc cookie session; token không dùng được ở route khác. Rate limit theo setting `query_api.rate_per_min` (mặc định 60/phút/token, 0 = không giới hạn), đếm trong RAM của process web.
- Scope `debug` (2026-12-12): `POST /api/query-tokens` nhận `scope` (`query` mặc định | `debug`); token cũ không có `scope` = `query`. `/api/ext/debug/*` (status, alerts, alerts/<id>/timeline, events, logs, rules[/<id>], silences, endpoints, targets, settings, notify, config-check, db, db/<bảng>, db/sql) chỉ cho token debug và khi `query_api.debug_enable` bật; token debug gọi được cả `/api/ext/query*`. Logic DB trong `alm/dbread.py` (kết nối riêng mode=ro + query_only + authorizer; `users` và `meta` chặn hẳn; 5 s, 2000 dòng). Secret che như viewer (`_viewer_secrets`), mỗi lần gọi một dòng log `debug API:`.

## Chênh lệch giữa bản thiết kế cũ của file này và code (đã sửa 2026-12-07)
- Route mới so với bản cũ: `/api/targets/host`, `/api/rules/<id>/send-test`, `/api/rules/import`, `/api/notify/check`, `/api/settings/console`, `/api/db/backup`, `/api/db/vacuum`, `/api/endpoints/groups/<g>/endpoints/<addr>/maintenance`.
- `alm config migrate` và `alm db migrate-legacy` KHÔNG còn (gỡ 2026-12-05).
- Throttle login không còn "per user AND per ip": là cặp (user,ip) + ip; per-user chỉ cảnh báo.
- `/api/endpoints/history?since=` nhận `24h|7d|epoch|ISO` (từng chỉ nhận số -> lỗi "since must be a number").
- Cổng mặc định của `alm web` là 8080 (DEPLOY.md đặt 8780 trong systemd unit).

### Route bổ sung (chưa có trong bảng trên)
- `POST /api/rules/check-yaml` (viewer được; validate YAML dán vào), `POST /api/rules/add-matcher` (thêm matcher nhãn vào mọi selector PromQL), `POST /api/rules/test-query` (chạy query thật, trả hàng mẫu/thời gian), `POST /api/alerts/<id>/query` (query của một alert, `run:true` để chạy), `GET /api/rules/samples`, `GET /api/config/export` (tar.gz cấu hình, admin), `POST /api/config/import` (raw tar.gz, xem trước trừ khi `?apply=1`), `POST /api/config/reset`.
