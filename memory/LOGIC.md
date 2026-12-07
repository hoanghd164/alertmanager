# LOGIC — logic cảnh báo của engine `alm` (khớp code 2026-12-07)

File này thay bản cũ mô tả engine legacy `run.py` (đã gỡ). Nguồn sự thật: `alm/statemachine.py` (thuần), `alm/engine.py`, `alm/notify.py`.
Mọi bảng timeline dưới đây do `statemachine.simulate()` sinh ra (cùng code với engine, `alm rule simulate`, web Test lab). Mermaid + timeline: `docs/16`, `docs/07`.
Thuật ngữ: **sample** = một lần đánh giá một series; **N** = số sample liên tiếp = `max(1, ceil(for_s / loop_s))` với `loop_s = max(every_s, interval, 1)`
(sample đến nhiều nhất một lần mỗi tick); **band** = mức hiện tại (ngưỡng đã đạt hoặc key state xấu).

## 1. Một tick (`Engine.tick`) từng bước
1. `handle_control()`: đọc hàng `control` mới (reload, pause, resume, state_prune, state_reset, silence_changed, probe_now, endpoint_maintenance, db_vacuum, db_backup); ghi kết quả; `control_trim`.
2. `reload_if_changed()`: so `config.signature` (mtime_ns+size của main/notify/rules); đổi => load + lint; lỗi => giữ config cũ (mục 8).
3. `_probe(t0)`: thread nền `ds.probe_all` (nếu một probe còn chạy thì bỏ qua); test (FakeClock) chạy inline.
4. Đồng hồ nhảy lùi > 2 s => `next_due = {}` (lên lịch lại tất cả); `next_due` xa hơn `t0 + 2 x max(every, interval)` bị đặt 0.
5. `due` = rule (theo thứ tự topo của `depends_on`: cha trước con) có `next_due <= t0`; cập nhật `next_due` (không trôi nếu đúng nhịp); `lag` = trễ lớn nhất.
6. `usable` = group có leader và KHÔNG đang grace. `tasks` = {(group, query)} của mọi (rule due, group usable khớp regex `groups` của rule) — mỗi query duy nhất chạy 1 lần dù nhiều rule dùng chung.
7. `ds.fetch_all(tasks, max_series=datasource_policy.max_series)`. Sau đó lọc lại `usable` (failover có thể xảy ra TRONG fetch_all => group đó vào grace, bỏ qua).
8. Với mỗi (rule, group): `res.ok is None` (4xx, PromQL bị từ chối) hoặc `False` (mạng/5xx/không leader) => KHÔNG đổi state, `rule_fail_n[(rule,grp)] += 1`, event `rule_error` ở lần 1, 10, 100 rồi mỗi 100;
   thành công => xoá bộ đếm lỗi, ghi nhận `truncated`, `_evaluate()`.
9. `_evaluate` (mục 2-3). `rule_times` = EWMA giây/rule (top 25 vào status).
10. `_sync_rule_errors` (`rule_errors[rule]` = max theo group), `_ds_events()` (event `ds_*` + 1 tin tới `datasource_notify`), `_refresh_targets` (thread, mỗi 300 s).
11. `notifier.flush()` (digest -> outbox -> hàng đợi) rồi `_persist()` (1 transaction: upsert `dirty`, delete `deleted`, insert events). **Thứ tự này là at-least-once.** `_persist` lỗi => giữ trong RAM thử lại tick sau.
12. `ds.end_loop()` (đếm grace), `_maybe_healthcheck`, `db.add_loop`, `_publish_status` (`meta.status`, `meta.heartbeat`).
`run_forever`: lỗi tick => backoff `min(interval x (1+streak), 300)` s; ngủ `max(0.2, wait - used)` dùng đồng hồ monotonic (NTP lùi không làm đứng); SIGTERM/SIGINT => `stopping` => `shutdown()` (persist + `notifier.stop`).
Chỉ ghi lại DB khi entry đổi `sig()` (state, band, sev, bộ đếm, cờ...), có event, hoặc 300 s một lần để làm mới `value/last_seen` => alert dài không ghi mỗi tick.

## 2. `_evaluate(rule, group, result)`
1. Nếu rule có `max_series` và kết quả vượt => cắt, `complete = False` (series bị cắt KHÔNG được coi là vắng). `complete` cũng False khi `truncated` hoặc `ds.data_ok(group)` False (leader thiếu canary).
2. Với mỗi series: bỏ nhãn trong `config.IDENTITY_DROP` (`__name__` + nhãn replica HA; KHÔNG còn `drop_labels` của rule, từ 2026-12-07) -> `skey`. Nhiều series gộp cùng khoá (chỉ khác nhãn replica) => giữ cái **xấu nhất** (levels: giá trị cao/thấp nhất theo `when`; states: severity cao nhất).
3. `baseline = silence_existing and (rule, group) chưa có dòng baseline`. `Ctx(now, loop_s, settings, baseline, hold, n)`; `hold = _parents_hold()` nếu rule có `depends_on`.
4. `_step_one` cho từng series có mặt; sau đó, NẾU `complete`, mỗi entry có sẵn mà không còn trong kết quả => `step(value=None)` (vắng).
5. Lỗi trong 1 series bị bắt, đếm; event `rule_error` giãn 1/10/100/mỗi 100 theo (rule, group, loại exception). Cuối cùng nếu `baseline`: ghi dòng `baseline` (chỉ sau lần đánh giá thành công đầu tiên của cặp).

## 3. State machine một series (`statemachine.step`)
### 3.1 Phân loại (`classify`)
- NaN/Inf/None => OK (không band). **levels**: các ngưỡng của series (override đầu tiên khớp tất cả label-regex thay `levels` và có thể `hysteresis`) xếp từ nhẹ đến nặng theo `when`; band = ngưỡng NẶNG nhất mà value đạt (`>=`/`>` ngưỡng cao nặng hơn; `<=`/`<` ngưỡng thấp nặng hơn); `unit` là chữ hậu tố.
- **Hysteresis h** (chỉ khi entry `firing`/`nodata` và mẫu mới NHẸ hơn band hiện tại `cur`): giữ `cur` nếu `>=`: `value >= cur.thr - h`; `>`: `value > cur.thr - h`; `<=`: `value <= cur.thr + h`; `<`: `value < cur.thr + h`. Resolved khi xuống dưới ngưỡng thấp nhất trừ h. Khi `pending` không có hysteresis.
- **states**: khớp chính xác thắng khoảng (`4xx`, `200-299`); không khớp hoặc state không có severity (không nằm trong `bad`) = OK. Không hysteresis/override; mọi chuyển giữa 2 state xấu là `band_up`. Tên state là tên trong tin.
- `is_worse` dùng levels của chính series (override) để so hạng band; states luôn "worse".

### 3.2 Entry (bảng `series`)
`state` pending|firing|nodata|closed (+ nội bộ `gone` = engine xoá); `band, sev, value, since, notified_at`; bộ đếm `pend_n` (xấu liên tiếp), `rec_n` (OK liên tiếp), `abs_n` (vắng liên tiếp), `cand/cand_n` (band ứng viên khác band đang báo);
`quiet` (baseline: im lặng tới khi leo thang), `announced` (tin đầu của episode đã gửi), `flaps, flap_until, closed_at, pending_resolved` (Resolved nợ khi đang mute flapping), `receivers`, `nodata_since`, `extra{name, swallowed, inhibited, carry_resolved}`.

### 3.3 Chuyển trạng thái
| Từ | Mẫu | Kết quả |
|---|---|---|
| (không có entry) | OK / vắng | không gì |
| (không có entry) | xấu | tạo `pending` `pend_n=1`; `quiet = baseline`; nếu `N=1` => fire ngay |
| `pending` | xấu (bất kỳ band xấu, KHÔNG reset khi đổi band) | `pend_n+1`; `>= N` => `_fire` |
| `pending` | OK / vắng | xoá entry im lặng (spike ngắn hơn `for`); ngoại lệ `carry_resolved` (xem 3.5) |
| `_fire` | — | `firing`; quiet => event `silenced` (chỉ ghi); đang flap-mute => `flap_muted` quiet; `flaps>=max_reopens` => `flap_muted` + mute `mute_seconds`; `flaps>=1` => `flapping`; còn lại `alert`. Đặt `announced`, `notified_at` |
| `firing`/`nodata` | xấu, cùng band | reset `cand`, `rec_n`, `abs_n`; nếu `repeat_s>0` và announced, không quiet, không mute và `now - notified_at >= repeat_s` => `reminder` |
| `firing` | xấu, band khác | `cand` giữ N sample LIÊN TIẾP (đổi ứng viên đếm lại từ 1; quay lại band cũ reset). Đủ N: đổi `band`; nặng hơn => `band_up`; nhẹ hơn: `up_only` => `band_down` quiet (ghi nhận, không tin), `improving` => `improving`, `both` => `band_up` |
| `firing` | OK | `rec_n+1`, reset `abs_n/cand`; `>= N` => `_resolve` |
| `firing` | vắng | `abs_n+1`; `>= N`: `on_absent=nodata` => `state=nodata`, `nodata_since=now`, event `nodata` (alert VẪN mở); `resolve` => `_resolve(absent=True)` |
| `nodata` | vắng | không đổi; `expire>0` và `now - nodata_since >= expire` => event `nodata_closed` (quiet) + xoá entry |
| `nodata` | xấu | về `firing`, `nodata_since=0`, KHÔNG gửi alert mới (xử lý như firing ở dòng trên) |
| `nodata` | OK | đếm hồi phục như `firing` rồi Resolved |
| `_resolve` | — | `send = announced and not quiet`. Không send => `gone` (nobody was told). Send và `flap_window>0` => `closed` (giữ cho cửa sổ flapping), nếu đang mute thì Resolved hoãn vào `pending_resolved`, không thì event `resolved`; `flap_window=0` => `gone` + `resolved` |
| `closed` | OK | nếu `pending_resolved` và mute hết => gửi Resolved nợ; quá `flap_window` (và không còn nợ) => xoá entry |
| `closed` | xấu | reopen (3.5) |
Event `resolved` mang `duration_s`, `last_value`, `absent`. Rule `message`/`resolved_message`: `{{ value }}` v.v., Resolved mặc định "Back to normal", thêm "(metric absent)" nếu do vắng.

### 3.4 Hold / `depends_on` + `match_on`
`hold = None | "parent_pending" | "inhibited"` tính từ các entry của rule cha trong CÙNG group có cùng giá trị `match_on` (nếu một nhãn `match_on` rỗng => không hold): cha `firing` => `inhibited` (xếp hạng 2), cha `pending` => `parent_pending` (hạng 1); cha `nodata`/`closed` không hold.
- `inhibited`: `step` thoát ngay: KHÔNG chuyển state, KHÔNG đếm, không tạo entry mới; entry có sẵn đánh dấu `extra.inhibited`; hết hold tiếp tục bình thường.
- `parent_pending`: chỉ bỏ qua mẫu VẮNG của con (tránh nodata chạy đua với cha); mẫu có giá trị vẫn xử lý.
- Cha được đánh giá trước con trong cùng tick (thứ tự topo); lint chặn tự trỏ/chu trình (kiểm `match_on` ∩ `drop_labels` đã bỏ cùng `drop_labels`).

### 3.5 Flapping (có decay, R7)
Resolved => `closed` giữ `flap_window` (600 s). Xấu lại khi `closed`: nếu mute đã hết hạn (`now > flap_until`) => `flaps=0`; nếu không `flaps+1` CHỈ KHI `now - closed_at <= window` VÀ episode trước ngắn (`closed_at - since <= window`; episode dài > window là sự cố thật, bộ đếm về 0; mute đang chạy không bị decay huỷ).
Reopen về `pending` (đếm lại N) rồi `_fire` quyết định tin theo `flaps`: 1..max-1 => `flapping` (nhãn số lần reopen); `>= max_reopens` => 1 tin `flap_muted` + mute `mute_seconds`; trong mute mọi alert/band/nodata/reminder bị nuốt, Resolved hoãn tới hết mute.
Resolved nợ (`pending_resolved`) được giao TRƯỚC khi mở episode mới (V3); reopen lại thành blip thì `carry_resolved` đảm bảo Resolved nợ vẫn được giao (V2); reopen khi Resolved còn hoãn = cùng episode (không alert thứ hai).

### 3.6 Baseline / quiet (`silence_existing`)
Lần đánh giá ĐẦU của (rule, group) khi bảng `baseline` chưa có dòng: mọi series đã xấu tạo entry `quiet`. Quiet vẫn đi pending -> firing (để cha thấy được) nhưng event chỉ `silenced`; không reminder, không Resolved; **chỉ leo thang** mới gửi, và tin đó là `alert` đầu (hết quiet, `announced=True`).
Dòng baseline lưu DB (sống qua restart), xoá khi xoá rule/đổi id (khi reload) hoặc `state_reset`. Rule chỉ disable thì baseline GIỮ (bật lại => series xấu sẵn báo bình thường, vì entry đã bị xoá).

## 4. Silences và pause (lớp engine, `_dispatch`)
- Mọi event của step đi qua `_dispatch`: định tuyến receivers (mục 5), rồi nếu kind ∈ {alert, band_up, band_down, improving, nodata, reminder, flapping, flap_muted} và chưa quiet: khớp silence (rule regex + label regex đầy đủ + chưa hết hạn; label ảo `group`/`group_name`; cache 5 s, `silence_changed` làm mới ngay) HOẶC `engine paused` => `quiet=True`, `hits+1`, ghi event `silenced` ("<kind> muted by <id>|pause"). **`resolved` không bị silence/pause chặn.**
- Nếu event bị nuốt thuộc {alert, flapping, flap_muted} (mở episode) => `entry.announced=False` và `extra.swallowed=1`. Hậu quả: Resolved của entry đó KHÔNG gửi (chưa announced); nếu hồi phục khi còn bị nuốt, entry biến mất im lặng.
- **`_unswallow` (R8)**: khi mute kết thúc (silence hết hạn/gỡ, `resume`) mà series vẫn `firing`, đang xấu (không recovery/absent), không quiet, không hold, không flap-mute, và không có event khác ở tick đó => engine phát 1 `alert` (receivers route lại), `announced=True`. Entry baseline-quiet không bao giờ bị đánh dấu swallowed.
- `pause` bền qua restart (`meta.paused`); vẫn đánh giá và cập nhật state, chỉ không gửi.
- Silence chỉ chặn GỬI; state vẫn tiến triển nên hết silence sự cố vẫn đúng trạng thái.

## 5. Quyết định gửi tin
1. Route: `alert/band_up/improving/flapping/flap_muted` không quiet => `receivers = route(rule, severity)`, hợp nhất vào `entry.receivers`. `nodata/resolved/reminder` dùng `entry.receivers` (nếu rỗng thì route lại). Rule không có receiver => log cảnh báo, bỏ.
2. Chỉ event không quiet và kind ∉ {silenced, nodata_closed} được `Notifier.submit`; mọi event (kể cả quiet) vào bảng `events`.
   Không bao giờ thành tin: `band_down` (up_only), `silenced`, `nodata_closed`, `config*`, `rule_error`, `ds_*` (ds_* có kênh riêng `datasource_notify`).
3. `flush()` gom digest (`> digest.threshold` cùng rule/kind/severity/receiver => 1 tin tóm tắt), `_enqueue`: **nếu `msg.send_msg=false` thì chỉ ghi vòng `recent` (không gửi, không outbox)**; ngược lại ghi outbox rồi xếp hàng (đầy => đẩy tin ưu tiên thấp).
4. **`send_msg` chỉ chặn cảnh báo, healthcheck và datasource notice.** `Notifier.send_test` (CLI `alm notify test`, `alm rule send-test`, web Send test/Test lab) luôn gửi thật, tiền tố `[TEST] `, nhưng theo pacing của chat.
5. Gửi thật + retry + resume chunk + eviction: ARCH.md §9.

## 6. Khi engine khởi động
- Lỗi lint lúc khởi động => engine KHÔNG chạy. `Engine.__init__`: nạp toàn bộ `series` + `baseline`, đọc `meta.paused`; `ds` nạp `endpoint_state` (leader, leader_since, bộ đếm).
- `pending` tiếp tục từ `pend_n`; `firing` giữ `announced/band/notified_at` => KHÔNG gửi lại alert; reminder tính tiếp từ `notified_at`. Series hồi phục lúc engine tắt: đếm N OK rồi Resolved (muộn). Series xấu mới lúc engine tắt: báo bình thường (baseline còn).
- `silence_existing` chỉ cho lần đầu (rule, group) chưa có baseline, KHÔNG áp lại sau restart.
- Group chưa có leader => chưa đánh giá (không nodata giả); lần bầu đầu chỉ ghi lịch sử; nếu group không có endpoint dùng được lúc startup => 1 tin `group_down`, sau đó `group_up` + grace.
- Notifier `start()` nạp `outbox` (bỏ dòng quá TTL) và gửi tiếp, tiếp tục từ chunk `sent_parts`.
- Shutdown (SIGTERM): persist state, `notifier.stop` (<12 s, drain). Kill -9 giữa flush và persist: tin lặp, không mất.

## 7. Hot reload (`reload_if_changed` + `_apply_project`, transactional)
- Load + lint lỗi => `sig` được cập nhật (không thử lại tới khi file đổi), giữ config cũ, event `config_error` (chỉ khi thông điệp đổi), `status.cfg_error`.
- Apply lỗi (vd. datasource_policy xấu) => `sig` KHÔNG tiến (thử lại tick sau), thuộc tính engine khôi phục, notifier được rollback nếu datasource lỗi sau đó.
- Thành công: áp `sm_settings`, `interval`, `rules`, `order` (topo), regex group, `drop`; notifier `update_config` (giữ queue); `ds.update_groups` (giữ state endpoint không đổi, dựng lại Policy + session); xoá `_skey_cache`; `_prune_after_apply`:
  xoá IM LẶNG entry của rule bị xoá/disable, group bị xoá hoặc không còn khớp regex `groups`; dọn baseline của rule bị xoá; event `config`.
- Nóng/không nóng: ARCH.md §6 (`telegram_workers`, `logging`, `database` cần restart). Đổi `id` rule = xoá + thêm (alert mở biến mất không Resolved; rule mới là "lần đầu" nên chịu baseline).

## 8. Xử lý lỗi và event `rule_error`
Engine không ném exception khỏi vòng lặp. Lỗi 1 rule/group/series => log + event `rule_error` giãn 1/10/100/mỗi 100 (theo (rule,group) với lỗi query, theo (rule,group,exception) với lỗi nội bộ), rule khác vẫn chạy.
Health `RULE_QUERY_FAILING` khi `rule_errors[rule] >= 3` vòng liên tiếp. Query lỗi trên mọi replica: `note_failure` + failover trong cùng tick; không bao giờ đếm vắng/nodata khi câu trả lời không đầy đủ.

## 9. Ví dụ nhỏ (đã chạy bằng `simulate`; `for: 1m`, `every: 30s` => N=2)
**Levels + hysteresis 3** (`75 warning`, `90 critical`): values `70 80 80 92 92 92 88 88 88 70 70 70`
```
loop t     value band state                   message
1    0s    70    -    ok
2    30s   80    75   pending 1/2
3    1m    80    75   firing                  Warning: Disk used 80%
4    1m30s 92    75   firing (band 90 1/2)
5    2m    92    90   firing                  Critical: Disk used 92%   (band_up sau 2 mẫu)
6-9  ...   92,88   90  firing                 (88 vẫn >= 90-3 nên giữ band 90, không tin)
10   4m30s 70    90   recover 1/2
11   5m    70    -    resolved                Resolved: Disk used · 4m 30s
```
**Vắng và No data** (`hysteresis` 0): values `80 80 80 - - 80 - - - -` (`-` = vắng): loop 4 `absent 1/2` (không tin), loop 5 `nodata` => tin `No data (last value 80 %)`, loop 6 data về => `firing` im lặng, loop 7-8 vắng lại => `nodata` lần nữa; sau `expire` (24h) đóng im lặng.
**Flapping** (`for: 30s` => N=1, window 600 s, max_reopens 3): values `90 0 90 0 90 0 90 0 90 90 0` => tin: Warning, Resolved, Flapping (1 reopen), Resolved, Flapping (2 reopens), Resolved, **Flap muted** (lần reopen thứ 3, mute 30 phút), rồi các vòng sau im lặng (Resolved bị hoãn vào `pending_resolved` tới hết mute).
**Baseline**: `startup.silence_existing` và series đã `90` ngay mẫu đầu => entry `quiet`, KHÔNG tin, KHÔNG Resolved khi về 0; chỉ nếu leo lên band cao hơn mới có `alert` đầu tiên.
**Silence**: alert đang firing, tạo silence 1h; reminder/band_up trong 1h bị nuốt (event `silenced`); hết silence mà series vẫn xấu => engine tự gửi `alert` bù (`_unswallow`); nếu series đã hồi phục thì biến mất im lặng.
**depends_on**: `node-down` (cha, `match_on: [hostname]`) firing cho host A => mọi rule con của host A `inhibited` (state đóng băng, không tin); cha `pending` => nodata của con không chạy đua.

## 10. Ánh xạ lỗi engine legacy (A1-A8) -> cơ chế hiện tại
A1 timeout Telegram -> POST timeout (5,10) + retry/backoff; A2 state không atomic -> SQLite WAL 1 transaction/tick; A3 baseline sau restart -> bảng `baseline`; A4 absent -> Resolved giả -> `on_absent: nodata` (mặc định);
A5 verify reset khi đổi band -> pending đếm mọi band xấu; A6 query bị từ chối chỉ log -> `rule_error` + `RULE_QUERY_FAILING`; A7 `!=` -> bỏ (dùng `states`+`bad`); A8 `active_per_group>1` -> 1 leader/group, mỗi (rule,group,query) một lần.
Chi tiết và trạng thái: REVIEW.md.
