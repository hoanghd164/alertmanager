# 14 · Vận hành và xử lý sự cố

## 1. Giám sát engine

Engine ghi mỗi tick vào bảng `meta`: `status` (JSON) và `heartbeat` (epoch). Đọc bằng SQLite read-only (an toàn khi engine chạy):

```bash
sqlite3 -readonly db/vng.sqlite "select strftime('%s','now') - value as heartbeat_age_s from meta where key='heartbeat';"
sqlite3 -readonly db/vng.sqlite "select value from meta where key='status';" | python3 -m json.tool
```

- "Engine còn sống" = `heartbeat_age_s` < 3 × `interval`.
- `status` gồm: `ts`, `pid`, `started`, `version`, `project`, `interval`, `paused`, `cfg_error`, `rules`, `loop{dur, rules, queries, series,
  failed_q, lag, firing, sent}`, `loop_n`, `notifier{sent, failed, queued, dropped, rate_limited, last_error}`, `alerts{firing, pending,
  nodata, closed, critical, warning, quiet}`, `rule_errors{rule: số lần}`, `rule_capped[rule id]` (rule có query bị cắt vì `max_series`), `rule_times{rule: giây EWMA}` (top 25 rule tốn thời gian), `ds{group: {leader, leader_since, endpoints[]}}`.
- `loop.lag` > 0: rule chạy trễ hơn lịch `every`; `loop.dur` gần hoặc lớn hơn `interval`: tick quá tải (§5).

Mã health do `service.health()` (`alm/service.py`) tính, dùng chung cho `alm health`/`alm status` và web. Trạng thái tổng: `HEALTH_ERR` nếu có mục ERR, `HEALTH_WARN` nếu có WRN, còn lại `HEALTH_OK`
(mục `INF` không làm đổi trạng thái; `alm health` ẩn chúng, `alm health detail` hiện). **Exit code** của `alm health` và `alm status`: `HEALTH_OK` 0, `HEALTH_WARN` 1, `HEALTH_ERR` 2
([17 §3](17-cli-alm.md#3-trạng-thái)). Engine "còn sống" khi heartbeat < 3 × `interval`.

```bash
alm status                # tổng quan: engine, loop, sender, data, rules, alerts, health
alm health detail         # từng mã kèm dòng gợi ý xử lý
alm --json status | jq .health
```

| Mã | Mức | Khi nào | Làm gì |
|---|---|---|---|
| `ENGINE_DOWN` | ERR | không có DB/heartbeat: engine chưa từng chạy hoặc đã dừng | `alm engine run` hoặc `alm supervisor`; xem log |
| `ENGINE_STALLED` | ERR | heartbeat cũ hơn 3 × `interval` | pid có thể bị treo; supervisor tự dựng lại; tick bị treo thường do DB khoá hoặc DNS/proxy |
| `STATE_DB_ERROR` | ERR | không mở/đọc được SQLite | quyền file, đĩa đầy; log `persist failed` |
| `LOOP_OVERRUN` | WRN | `loop.dur` > `interval` | §5; tăng `max_workers`, giảm số query, tăng `every` cho rule nặng |
| `ENGINE_PAUSED` | WRN | `paused` = true | `alm engine resume` |
| `CONFIG_RELOAD_FAILED` | WRN | `cfg_error` khác rỗng, hoặc config trên đĩa không nạp được | sửa file; engine đang chạy config cũ (`alm config check`) |
| `DS_GROUP_DOWN` | ERR | group không có endpoint nào dùng được (không leader) | kiểm Prometheus, mạng; [09](09-nguon-du-lieu.md) |
| `DS_GROUP_DEGRADED` | WRN | group có endpoint down (không tính endpoint đang bảo trì) | xử lý replica hỏng |
| `DS_MAINTENANCE` | INF | có endpoint đang bảo trì | nhớ gỡ khi xong (hết hạn tự quay lại) |
| `RULE_QUERY_FAILING` | WRN | `rule_errors[rule]` đạt ngưỡng số loop liên tiếp: Prometheus từ chối query | sửa PromQL (`rule_error` trong `events`), `alm rule lint` |
| `TG_QUEUE_BACKLOG` | WRN | `notifier.queued` > 50 % `queue_max_size` | Telegram chậm/bị 429; tăng `per_chat_rate` chỉ khi Telegram cho phép |
| `TG_SEND_FAILING` | ERR / WRN | ERR: ≥ 5 lần gửi lỗi và số lỗi ≥ số đã gửi, có `last_error`; WRN: ≥ 10 lần 429 | xem `last_error`: token, chat, mạng/proxy; giảm `per_chat_rate` |
| `ALERTS_NODATA` | INF | có alert ở trạng thái No data | kiểm exporter; `alm alert list --nodata`; dọn entry mồ côi bằng `alm state prune` |
| `TARGETS_DOWN` | INF | có scrape target down (theo cache/live target) | `alm target list --down` |
| `TARGET_JOB_UNWATCHED` | WRN | có job scrape không có rule cha | `alm target coverage` |

Hai mã bổ sung: `DS_DATA_MISSING` (leader của group không đạt đủ canary: không replica nào có đủ metric, dùng replica tốt nhất) và `RULE_SERIES_CAPPED` (query vượt `max_series`: series thừa bị bỏ qua; xem `meta.status.rule_capped`).

## 2. Quy trình thường ngày

| Việc | Cách | Ghi chú |
|---|---|---|
| sửa rule / notify / main | sửa file hoặc web; engine hot reload trong ≤ 1 tick | lỗi: giữ config cũ, event `config_error`; xem [04](04-cau-hinh.md) cột "Nóng" |
| sửa `datasource_policy` | sửa file; engine hot reload (`update_groups(settings=...)`), lỗi thì giữ policy cũ | proxy/timeout/policy theo group áp dụng ngay |
| sửa `telegram_workers`, `logging`, `database` | sửa file rồi **restart** engine | không hot reload |
| ngừng gửi tạm thời | control `pause` (vẫn đánh giá; tin bị nuốt, alert bị nuốt không gửi lại — [07 §11](07-co-che-canh-bao.md#11-silence-pause-lớp-engine)) | hoặc silence có giới hạn |
| bảo trì một Prometheus | `maintenance_until` / control `endpoint_maintenance` | [09](09-nguon-du-lieu.md) |
| thử nghiệm không gửi Telegram | `msg.send_msg: false` | |
| xoá rule | xoá khỏi file | entry và baseline của rule bị xoá **im lặng**, không Resolved |
| đổi `id` rule | = xoá rule cũ + thêm rule mới | alert đang mở biến mất không Resolved; rule mới là "lần đầu" (baseline) |
| đổi tên group | = xoá group cũ + thêm group mới | tương tự |

Chẩn đoán bằng SQL (read-only):

```bash
# 20 quyết định gần nhất
sqlite3 -readonly db/vng.sqlite "select datetime(ts,'unixepoch','localtime') t, kind, rule_id, grp, severity, message from events order by id desc limit 20;"
# alert đang mở / đang đếm
sqlite3 -readonly db/vng.sqlite "select rule_id, grp, state, band, sev, value, quiet, announced, datetime(since,'unixepoch','localtime') since, labels from series where state != 'closed' order by since;"
# endpoint
sqlite3 -readonly db/vng.sqlite "select grp, ep, state, fails, round(ewma_ms) ms, canary_ok||'/'||canary_total canary from endpoint_state order by grp, ep;"
# lịch sử đổi leader
sqlite3 -readonly db/vng.sqlite "select datetime(ts,'unixepoch','localtime'), grp, from_ep, to_ep, reason from endpoint_events order by id desc limit 20;"
```

## 3. Bảng sự cố thường gặp

| Triệu chứng | Nguyên nhân thường gặp | Cách kiểm | Cách xử lý |
|---|---|---|---|
| Không có tin nào cả, mới chạy lần đầu | baseline: series đã xấu sẵn được ghi im lặng | `series.quiet = 1` | đúng thiết kế; tắt `startup.silence_existing` nếu muốn báo hết |
| Alert tới Prometheus có nhưng không tin | silence khớp / pause / `announced = 0` | event `silenced`, `meta.status.paused`, bảng `silences` | gỡ silence; sau khi hết silence chỉ `band_up` mới báo ([07 §11](07-co-che-canh-bao.md#11-silence-pause-lớp-engine)) |
| Không có tin, `series` thấy `pending` mãi | chưa đủ N mẫu liên tiếp (mẫu OK chen vào reset); `for`/`every` lớn | cột `pend_n` so N | giảm `for`, hoặc xem query có nhấp nháy |
| Alert chậm hơn `for` | N tính theo mẫu: gửi sau `(N − 1) × every` kể từ mẫu xấu đầu; `every` < `interval` thì còn chậm hơn | | [05 §6](05-viet-rule.md#6-thời-gian-for-every-repeat) |
| Có `Resolved` mà không có alert trước | chưa xảy ra bình thường; có thể Resolved của entry cũ sau restore DB | `events` | |
| Không có `Resolved` | alert bị silence/pause/quiet (chưa announced); hoặc flapping đang mute (Resolved hoãn); hoặc `nodata` hết `expire` (đóng im lặng) | `series.announced`, `flap_until`, event `nodata_closed` | |
| Nhiều tin "No data" cùng lúc | exporter chết hàng loạt / Prometheus replica sai (cephadm) | `endpoint_state.canary_ok`, `ds_*` event | thêm canary; rule cha `depends_on` cho node chết |
| Tin "No data" ngay sau khi đổi leader | grace quá ngắn hoặc leader mới thiếu data | `endpoint_events`, `failover_grace_loops` | tăng grace; thêm canary |
| Alert mồ côi sau khi đổi leader | label khác nhau giữa replica mà engine không tự bỏ (chỉ `prometheus`, `prometheus_replica`, `__replica__` được bỏ) | `series.labels` có label lạ khác giữa 2 replica | gom trong query: `max by (hostname) (...)` hoặc bỏ label bằng `sum/max by` |
| Nhiều alert thay vì một cho cùng một sự cố | `job`/`instance` (và mọi label) nằm trong định danh series nên series khác `instance` là alert riêng | `series.labels` | muốn một alert thì gom trong query: `max by (hostname) (...)`; xem [05 §11](05-viet-rule.md#11-hide_labels-rename_labels-max_series) |
| Rule `states` không báo `down` dù có node chết | series bị gộp và chọn giá trị lớn nhất (`1`) | như trên | bug đã biết, §7 mục 3 |
| `rule_error: query rejected` | PromQL sai/Prometheus từ chối | `meta.status.rule_errors`, event `rule_error` | sửa query |
| Tin trùng | hai engine cho cùng project/cùng chat; hoặc cả rule cha lẫn con báo | process list | một engine/project; `depends_on` |
| `telegram 400: chat not found` | `chat_id` sai / bot chưa vào nhóm | log | [10 §3](10-notify.md#3-telegram-cụ-thể) |
| `400: message thread not found` | `topic_id` sai | log | lấy lại từ link topic |
| `429` nhiều | vượt giới hạn Telegram | `notifier.rate_limited` | giữ `per_chat_rate` ≤ 20; bớt rule ồn; digest |
| Tin mất (`dropped` tăng) | queue đầy hoặc hết `queue_max_age_seconds` | `notifier.dropped`, `last_error` | tìm nguyên nhân Telegram chậm; chỉnh ngưỡng |
| Healthcheck không tới | lịch theo giờ máy chủ; `notify` rỗng; engine tắt đúng phút | `healthcheck.*`, khoá `hc:` trong `meta` | |
| `config reload failed` | lỗi cú pháp/lint | log + `meta.status.cfg_error` | sửa; cảnh báo lint không chặn, lỗi mới chặn |
| DB không mở được / `schema newer` | chạy bản cũ trên DB của bản mới | log | dùng đúng phiên bản; khôi phục bản sao lưu |
| Loop chạy chậm (`lag` tăng) | quá nhiều query/series, Prometheus chậm | `loops` | §5 |

## 4. Nâng cấp

1. Đọc ghi chú phát hành; sao lưu `config/` và DB ([12 §5](12-log-va-luu-tru.md#5-sao-lưu-và-khôi-phục)).
2. Dừng engine (SIGTERM: engine flush state và chờ queue gửi xong tối đa 10 s).
3. Thay mã nguồn. DB có `PRAGMA user_version`; bản mới sẽ chấp nhận DB cũ hơn, bản cũ **từ chối** DB mới hơn.
4. Chạy kiểm tra cấu hình ([02 §3](02-cai-dat-va-chay.md#3-kiểm-tra-cấu-hình-trước-khi-chạy)), rồi khởi động.
5. Sau khởi động: state được nạp lại từ DB; `baseline` còn nguyên nên series xấu mới vẫn báo; entry `pending` tiếp tục đếm.
6. Schema do code tự nâng: `SCHEMA_VERSION = 5` (`alm/db.py`), danh sách `_MIGRATIONS` có thứ tự (3: index `endpoint_events.ts`; 4: `outbox.sent_parts`; 5: `outbox.sent_sig`), mỗi bước idempotent, chạy khi mở DB. Không có lệnh `alm db migrate`.

Nâng cấp hiện làm thủ công ([15](15-cai-dat-thu-cong.md)): `alm db backup` + sao chép `config/` trước, dừng dịch vụ, thay mã, `alm config check`, khởi động lại; giữ nguyên `config/` và `db/`.


## 5. Năng lực

Số đo thật từ `bench/run_bench.py` (engine thật, Prometheus/Telegram giả; điều kiện đầy đủ và cách đọc ở [18 §3.1](18-kiem-thu-va-benchmark.md#31-số-đo-đã-có-điều-kiện-ghi-rõ-không-ngoại-suy-ra-ngoài-chúng)).
**Chỉ là chỉ báo**: chỉ 3-4 loop ổn định ở quy mô lớn, máy lab dùng chung và ồn; không ngoại suy ra ngoài các cấu hình dưới đây.

| Đại lượng | Mac (Py 3.12, load 4-6) | Lab OPENSTACK-NODE-001 (Py 3.10, load ~7, nice + CPUQuota 8 core) |
|---|---|---|
| 10 group × 3 replica, 60 rule, ~50k series, `interval` 10 s: loop | p50 0,52 s / p95 0,76 s | trung bình 1,92 s / p95 2,07 s |
| cùng cấu hình: các pha mỗi loop | fetch 0,37 s, evaluate 0,15 s, persist 0,003 s | fetch 1,45 s, evaluate 0,40 s, SQLite 0,02 s |
| cùng cấu hình: CPU engine / RSS | 7 % một core / 44-95 MB | (chưa ghi) / 95 MB; 56 tin, 0 lỗi |
| 20 group × 3, 200 rule, ~199k series: loop | `interval` 15 s: p50 2,23 s / p95 3,56 s (3 loop ổn định) | `interval` 30 s: trung bình 9,9 s / p95 11,5 s (4 loop ổn định) |
| cùng cấu hình: các pha / query | (chưa tách) | 2 960 query/loop, ~158k series/loop (tối đa 187k); fetch 8,3 s, evaluate 1,3 s, SQLite 0,03 s |
| cùng cấu hình: CPU / RSS | (chưa ghi) / tới 259 MB (~1,2 KB mỗi series) | 42 % một core / 284 MB; `lag` 0,24 s; GC pause tệ nhất 0,95 s mỗi loop (đo khi chưa `gc.freeze`); DB 2 MB; 0 query lỗi |

Ghi chú: ở 100k series / 100 rule (cấu hình đặt trong bảng cũ) **chưa có số đo riêng**; chỉ có hai quy mô trên. Chưa đo: số request Prometheus/phút, thông lượng tin Telegram thật
(giới hạn bởi `per_chat_rate`, 20/phút/chat), số series xấu đồng thời tối đa an toàn (RAM entry ≈ 900 B/series đo bằng `tracemalloc`, [12 §4](12-log-va-luu-tru.md#4-kích-thước-đo-bằng-code-không-phải-benchmark-engine)).

Diễn giải: `fetch` (HTTP + parse JSON bằng Python) chiếm phần lớn thời gian loop; `evaluate` chạy một luồng và tăng tuyến tính theo số series; SQLite không đáng kể. Máy lab ồn nên không so tuyệt đối với Mac.

Biết chắc từ code (không cần benchmark):

- Một query được chạy **một lần** cho mỗi (group, query), dù nhiều rule dùng chung; rule chỉ chạy trên group khớp `groups`.
- Số request nền: mỗi endpoint mỗi `probe_interval` ≈ `2 + số canary` request.
- Tick chạy tuần tự trong một luồng quyết định; một tick quá `interval` làm tick sau chạy ngay (engine ngủ `max(0.2, interval − đã chạy)`).
- Giới hạn: `max_series` (200 000 mỗi query), pool `max_workers` (16).
- Chưa có chia shard nhiều process theo group trong repo.

Khi tick chậm: giảm số query (gom rule dùng chung query), tăng `every` cho rule nặng/ít cần nhanh, thu hẹp `groups`, tăng
`max_workers` nếu Prometheus chịu được, kiểm replica chậm ([09 §6](09-nguon-du-lieu.md#6-bảng-policy)).

## 6. Bảo mật

- `notify.yml` chứa bot token: quyền `0600`, chủ là user chạy dịch vụ; không đưa vào git công khai; token không xuất hiện trong log/API/tin.
- Kênh Telegram đi ra internet (hoặc proxy): cấp quyền mạng tối thiểu.
- Web: mặc định bind `127.0.0.1`; đặt sau reverse proxy HTTPS khi mở ra ngoài ([11](11-giao-dien-web.md)).
- SQLite: user chạy dịch vụ mới được ghi; CLI/web chỉ cần quyền đọc (và ghi `control`/`silences`/`users`).

## 7. Hạn chế đã biết của code hiện tại

Những điểm lệch giữa spec (ARCH/API) và code, tìm thấy khi viết tài liệu. Mục đánh dấu **ĐÃ SỬA** không còn đúng với code hiện tại (giữ lại để đối chiếu lịch sử); các mục còn lại vẫn là hành vi thật.

| # | Vị trí | Mô tả | Cách tái hiện |
|---|---|---|---|
| 1 | **ĐÃ SỬA**: `alm/statemachine.py` (`is_worse`) nay dùng `levels` của chính series (kể cả override). Mô tả cũ: | `is_worse` xếp hạng band theo `rule.levels` của rule, **không** theo `levels` của override. Với series dùng override có ngưỡng khác, leo thang giữa các band của override có thể bị coi là giảm (im lặng nếu `up_only`) | rule levels `{75: warning, 90: critical}` + override `{90: warning, 97: critical}`: `simulate([91,91,98,98,98])` không có tin Critical ở 98 |
| 2 | **ĐÃ SỬA**: `alm/engine.py` (`_evaluate`) nay gộp theo severity xấu nhất (`worst`), `1` không che `0`. Mô tả cũ: | các series gộp thành một khoá sau `drop_labels` được giữ theo "giá trị lớn nhất" cho mọi rule `states` (`is_ge = True`), nên `1` (up) che `0` (down) | rule `states {0: down, 1: up}, bad {0: critical}` + `drop_labels [job, instance]`, query trả `{instance:a}=0` và `{instance:b}=1` ⇒ không có entry, không tin |
| 3 | `alm/config.py` (`RULE_KEYS`) / `alm/engine.py` | `rename_labels` được đọc, lưu, ghi lại nhưng engine/notify không bao giờ dùng | khai `rename_labels: {a: b}`; tin vẫn hiện label `a` |
| 4 | **ĐÃ SỬA**: `alm/engine.py` (`_evaluate`) cắt series theo `rule.max_series` (ghi `rule_capped`, series bị cắt không coi là vắng); `datasource_policy.max_series` vẫn là trần chung của tick | (không còn) |
| 5 | **ĐÃ SỬA một phần**: `render_template` (`alm/notify.py`) nay render `title`, `severity`, `band`, `duration`, `flaps`. `{{ endpoint }}` vẫn lấy từ `vars["endpoint"]`, thực tế vẫn rỗng; `rename_labels` chỉ áp cho dòng Labels | `message: "{{ endpoint }}"` ⇒ rỗng |
| 6 | **ĐÃ SỬA**: `statemachine` nay đặt `when` vào event/vars nên tiêu đề `Improving` theo đúng `when` của rule | (không còn) |
| 7 | **ĐÃ SỬA**: `build_engine` (`alm/runtime.py`) truyền `group_policy=datasource_policy.groups` vào `DatasourceManager` | (không còn) |
| 8 | **ĐÃ SỬA**: validate `logging.rotate` nhận `size`/`daily`/`none` (`alm/config.py`) | (không còn) |
| 9 | **ĐÃ SỬA**: `chat_id: @channelname` hợp lệ cho kênh công khai (`alm/config.py`) | (không còn) |
| 10 | `alm/statemachine.py:507` | dòng "No data" của `simulate` hiện `last 80.0%`, tin thật hiện `last value 80 %` (chỉ khác hiển thị trong mô phỏng) | |
| 11 | `alm/engine.py` (PLAN) | override theo rule cho `flapping.window_seconds` (PLAN lượt 4) chưa có; `flapping` chỉ ở `main.yml` | |
| 12 | `alm/engine.py:64,264` | `_skey_cache` cache cho **mọi** series được đánh giá; chỉ cắt khi > 3 000 000 mục; chưa đo riêng RAM của cache | RSS tổng đã đo ở bench: 259-284 MB với ~199k series ([18 §3.1](18-kiem-thu-va-benchmark.md#31-số-đo-đã-có-điều-kiện-ghi-rõ-không-ngoại-suy-ra-ngoài-chúng)) |
| 13 | **ĐÃ SỬA** (R8): alert bị silence/pause nuốt được đánh dấu `swallowed` và báo lại khi hết mute (`_unswallow`, `alm/engine.py`) | [07 §11](07-co-che-canh-bao.md#11-silence-pause-lớp-engine) |
| 14 | **ĐÃ SỬA**: `N` tính theo `loop_s = max(every, interval, 1)` (`alm/engine.py`) | |

## Supervisor và khoá engine

- Mỗi project chỉ có một engine: engine giữ `flock` trên `db/<project>.engine.lock`. Engine thứ hai ghi 1 dòng ERROR rồi thoát với mã 75; supervisor coi đó là "đã có engine khác", chỉ thử lại mỗi 30 s (engine mồ côi sau khi supervisor bị kill -9 có thể chết bất cứ lúc nào) và log một lần mỗi chuỗi.
- `projects.yml` rỗng/hỏng/không đọc được một lần không dừng engine: project phải vắng/disabled liên tục >= `STOP_CONFIRM_SECONDS` (10 s) mới bị dừng engine. `enabled` phải là `true`/`false` thật (chuỗi `"false"` bị từ chối với lỗi rõ ràng).
- Kiểm tra treo mỗi 10 s, chỉ tin heartbeat của lần chạy hiện tại; engine không ghi heartbeat nào sau 300 s bị dựng lại.
- Lỗi cấu hình (vd gõ sai `main.yml`) không làm supervisor giết engine đang chạy ổn: supervisor dùng interval/đường dẫn DB đã cache (hoặc mặc định 30 s) và vẫn đọc heartbeat; lỗi được log một lần ("config cannot be loaded"). Không đọc được heartbeat (lỗi đọc DB) không bao giờ là lý do dựng lại.
- Tên DB mặc định của `--project-dir` ngoài layout chuẩn: nếu `db/<tên>.sqlite` không đọc được để biết chủ sở hữu mà `<tên>-<hash>.sqlite` của chính thư mục này đã tồn tại thì dùng file hash (tránh dùng chung DB giữa hai thư mục cùng basename); không có thì giữ tên cũ kèm cảnh báo.
- `projects.yml` bị mất hoặc không parse được: supervisor giữ nguyên các engine đang chạy, log một lần, không tạo lại file. Chỉ một kết quả parse hợp lệ mới có thể dừng engine.
- Tên project (file DB/lock/log): thư mục cha tên `config`, hoặc có `projects.yml`, hoặc là thư mục `-c`/`ALM_CONFIG` thì tên = tên thư mục; thư mục khác (`--project-dir`) thêm hậu tố hash, trừ khi `db/<tên>.sqlite` đã tồn tại. Supervisor truyền `ALM_CONFIG` cho engine con để mọi tiến trình cùng một tên.
- `endpoint_events` giữ tối đa 50 000 dòng mới nhất (kiểm tra mỗi ~1000 lần ghi).
- Yêu cầu control cũ hơn 10 phút (status `new`) bị đánh dấu `expired`, không chạy lại sau restart.

## Cập nhật vòng 3 (K1-K10)

- Hot reload `datasource_policy` lỗi (vd. `groups.<g>.promote_after: "x"`): giữ nguyên cấu hình cũ, engine báo lỗi và thử lại; manager không bị hỏng.
- Query lỗi liên tục (HTTP 5xx/timeout) trên mọi replica được ghi `rule_error` theo (rule, group): lần 1, 10, 100, rồi mỗi 100 lần; reset khi đánh giá thành công.
- Tên project cho `--project-dir` ngoài chuẩn: DB cũ `db/<tên>.sqlite` chỉ được dùng tiếp khi chưa có `meta.project_dir` hoặc trùng thư mục hiện tại (engine ghi `meta.project_dir` lúc khởi động); ngược lại dùng `<tên>-<hash>`.
- Backup `.backup/` của `notify.yml`/`.web_secret` (và file không có quyền group/other) là 0600, thư mục `.backup` 0700.
- Supervisor: heartbeat đọc lỗi (UNKNOWN: quyền DB/-shm/-wal, khoá kéo dài) KHÔNG BAO GIỜ làm engine bị dựng lại (chỉ kết quả đọc được: không có dòng heartbeat sau 300 s, hoặc heartbeat quá cũ, mới giết); lỗi được log một lần mỗi loại và hiện ở `hb_unknown` trong `db/supervisor.json`; project biến mất khỏi projects.yml phải vắng mặt liên tục >= 10 s mới dừng engine.
- `alm project create --copy-from`: `database.path` và `logging.dir` tường minh bị gỡ khỏi bản sao (dùng mặc định) để hai engine không chung state.
- Notify: `start()`/`stop()` có khoá; `stop()` tối đa ~11,5 s; worker cũ còn bận thì `start()` chờ và thử lại nền.

- `alm project create --copy-from`: `default.database.path` / `default.logging.dir` tường minh trong main.yml của bản sao bị bỏ (trừ giá trị chứa `<project>`) để hai engine không dùng chung DB; nếu bước tạo lỗi, thư mục đích bị xoá để thử lại được.
- Rule có query lỗi trên một group nhưng OK trên group khác: bộ đếm lỗi tính theo (rule, group), `rule_errors` = giá trị lớn nhất theo group, nên `RULE_QUERY_FAILING` vẫn báo; sự kiện `rule_error` giãn theo 1/10/100/mỗi 100 lần.
- `--project-dir` ngoài layout chuẩn: nếu DB cũ cùng tên không đọc được (khoá/hỏng) sau 3 lần thử, VẪN giữ tên cũ (fail-open, không bao giờ chuyển sang DB mới rỗng) và log cảnh báo một lần; chỉ dùng tên có hash khi DB cũ không tồn tại hoặc đọc được `meta.project_dir` và nó khác thư mục hiện tại.
- `alm project create --copy-from` in thêm các dòng `note:` (ví dụ đã gỡ `database.path`); JSON/API trả trường `notes`.
- Thư mục `.backup` đã tồn tại cũng được ép về 0700 (best effort).
- **Review 2026-12-19, engine:** (1) `fetch_all` lỗi => mọi rule của tick tính là query lỗi (có `rule_error`), không còn đứng im. (2) Gửi tin lỗi: thử lại 1 lần, vẫn lỗi thì ghi `rule_error` và alert chưa được coi là đã báo (engine báo lại khi notifier chạy lại). (3) Engine tắt lâu hơn `4 x max(every, interval) + 60 s` (theo `meta heartbeat`) thì bộ đếm `pend_n/rec_n/abs_n/cand_n` của entry chưa đóng bị về 0 khi khởi động; khởi động lại nhanh thì giữ nguyên. (4) Heartbeat ghi cả khi tick lỗi (khoá meta `degraded` = số tick lỗi liên tiếp, status có `tick_errors`). (5) Healthcheck theo giờ chạy bù mốc gần nhất chưa chạy (kể cả của hôm qua trong 24 h), nên restart 00:10 vẫn chạy lịch 23:30. (6) Hai project cùng `database.path`: engine thứ hai bị từ chối (flock `<dbfile>.db.lock`, thoát `EXIT_ENGINE_LOCKED`), lint báo lỗi. (7) Series `closed` vẫn hết hạn khi kết quả bị cắt `max_series`.
- **Review vòng 2 (config/service):** (1) khoá hợp lệ `datasource_policy.flap_window`, `flap_min_samples` và các bí danh ngắn (`probe_interval_s`, `promote_min_s`, `latency_for_s`, `min_active_s`, `timeout_s`) không còn bị cảnh báo "unknown setting". (2) Hai project cùng `database.path`: chỉ báo **lỗi** khi project kia đang `enabled` trong `projects.yml`; project đã disabled chỉ gây **cảnh báo** (engine đang chạy tốt không bị từ chối reload). (3) Entry "ma" trong `projects.yml` (thư mục mất `main.yml`) xoá được kể cả khi enabled, tắt (`enabled: false`) được, và không tính vào guard "project cuối cùng". (4) `settings_save` trả thêm cảnh báo `restart required: ...`. (5) `logs` không lọc dòng theo tên project quá ngắn (< 3 ký tự) hoặc là từ thông dụng (`default`, `web`, `engine`, `error`, `info`, `warning`, `p`). (6) Health có check `ENGINE_DEGRADED` (WRN) khi `tick_errors` > 0.
- **Review vòng 6 (service):** (1) `logs` (supervisor/web, không phải admin) cũng "đóng" khi `projects.yml` thiếu, rỗng hoặc không liệt kê project hiện tại: chỉ giữ dòng nhắc đúng project này; registry khoẻ (có file và có project hiện tại) vẫn giữ các dòng chung như cũ. (2) Preview rule: hàng có giá trị NaN xếp cuối (thứ tự cố định); bản sao NaN không ghi đè giá trị thật, còn Inf so sánh như số bình thường.
- **Review vòng 8 (engine):** (1) Sự kiện mới chỉ thay thế (xoá) tin đang chờ thử lại SAU KHI nó được gửi thành công; nếu Alert/flapping mới cũng gửi lỗi thì Resolved đang nợ được giữ nguyên (trước đây bị xoá và tin cuối của người dùng kẹt ở "Alert"); Resolved/band mới lỗi thì thay các retry cũ của series nhưng giữ bộ đếm lỗi. (2) Retry band (band_up/band_down/improving) bị bỏ nếu lúc gửi lại entry đã đóng/mất hoặc band hiện tại khác band của sự kiện (hết gửi tin band cũ sau khi resume); Resolved giữ nguyên. (3) Dòng lịch sử của alert mới không còn phụ thuộc khoá `_submit_fail` cũ: chỉ alert do `_unswallow` phát lại sau lỗi gửi (đánh dấu `vars.resubmit`) mới bỏ dòng lịch sử; khoá lỗi được xoá khi entry bị xoá. Test: `tests/test_fix_round8_engine.py` (có fuzz cố định seed, ~33 s).
- **Review vòng 7 (engine):** (1) Tin gửi lỗi đang chờ thử lại (Resolved/band) chỉ bị thay thế bởi sự kiện mới của cùng series khi sự kiện mới THỰC SỰ được gửi, và việc thay thế xảy ra ngay trước lúc gửi (nên Resolved lỗi trong cùng batch với Alert mới không còn gửi sau Alert); sự kiện bị silence/pause/flap-mute không xoá Resolved đang nợ. (2) Đang pause, Resolved chờ thử lại VẪN được gửi (chỉ giữ lại các loại band); TTL của notifier vẫn áp dụng bình thường. (3) Bộ đếm lỗi gửi (`rule_error` giãn 1/10/100) chỉ bị xoá khi một retry của chính series đó bị thay thế hoặc gửi thành công, không bị xoá vì series khác. (4) `alm` CLI và mô phỏng in `Inf`/`-Inf`/`NaN` như tin nhắn. Web vẫn hiện trống cho Inf (JSON ghi null): đổi sang chuỗi cần sửa JS biểu đồ, chưa làm.
- **Review vòng 5 (service/cli):** (1) `logs` (nguồn supervisor/web, không phải admin) lọc theo hướng "đóng": nếu không đọc được `projects.yml` thì chỉ giữ dòng nhắc đúng project hiện tại; tên project ngắn/thông dụng (`p1`, `web`...) vẫn bị lọc khi viết dạng `project=<tên>`, `[<tên>]` hoặc trong dấu nháy. (2) `alm config diff` chọn backup mới nhất theo khoá `(stamp, n)` như `config._backup_file`, không theo tên file thuần (đúng cả sau khi đồng hồ bị lùi).
- **Đăng nhập:** `admin/admin` chỉ được tạo lúc web khởi động (không phải bởi `alm user`) khi bảng users rỗng, KHÔNG tạo khi đăng nhập nữa. Phiên có hạn tuyệt đối 7 ngày. Log supervisor/web chỉ admin xem đủ; user khác bị lọc các dòng nhắc project khác.
