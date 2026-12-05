# LOGIC — engine run.py (trạng thái code 2026-12-05)

Sơ đồ mermaid chi tiết theo từng compare: `docs/16-flow-compare.md`.

## 1. Một loop (`run_alertmanager`)
1. `read_health` → với mỗi group: `rulefmt.endpoint_specs` (priority, maintenance) → `endpoint_candidates` (thứ tự: không cooldown → priority cao → last_ok mới → thứ tự config). Lấy `active_per_group` endpoint đầu.
2. Gom query duy nhất của mọi rule enabled → `_fetch_all` (ThreadPool `max_workers`) fetch mọi (group, endpoint, query). Endpoint fail mọi query → thử endpoint kế tiếp của group **ngay trong loop** (failover). Kết quả: `ok=True` (series + synthetic `datasource_status=1`), `False` (down, `datasource_status=0`), `None` (HTTP 4xx = query bị từ chối, chỉ log).
3. `update_health_after_fetch` → cooldown endpoint fail ≥ `fail_threshold`; `write_health` (atomic).
4. `state_begin()` nạp state 1 lần → với mỗi rule × (group, endpoint): `process_rule_for_datasource` → mỗi series `get_threshold_values` → `main()`. Nếu ok: `process_absent_entries` (entry có state nhưng series không còn trả về = mẫu OK, `absent=True`).
5. Gửi các RESOLVED bị hoãn (flap mute hết), xoá entry closed quá `FLAP_WINDOW`.
6. `state_end()` ghi state 1 lần (file: `write_db` **không atomic** — lỗi A2) → `flush_outbox()` (digest nếu > `digest.threshold` tin cùng rule/kind/severity/chat) → `telegram()` → queue → worker threads (`send_request_with_retry`, **không timeout** — lỗi A1).
7. Main loop: hot reload theo mtime (config lỗi → giữ config cũ), `maybe_send_healthcheck`, `time.sleep(interval)`; lỗi loop → backoff tới 300s.

Luồng: chỉ fetch HTTP và gửi Telegram chạy đa luồng; toàn bộ state/logic chạy 1 luồng.

## 2. Phân loại giá trị (`process_rule_for_datasource` + `get_threshold_values`)
- `threshold_warn` keys = danh sách ngưỡng/giá trị.
- `>`/`>=`: band = ngưỡng lớn nhất `<`/`<=` value; `<`/`<=`: ngưỡng nhỏ nhất `>`/`>=` value. Không có band → `compare=False` (OK). `unit` = chữ của band.
- `==`: value ∈ keys → bad, band = value. Ngược lại OK, unit từ threshold_info/threshold_unit/"Null" (v2 `state_fallback` → hiện số).
- `!=`: value (round) ∈ keys của `threshold_warn` → bad (band = value, unit = tên). Không có → OK, unit từ `threshold_info`, không có nữa → threshold_unit / "Null" (giá trị lạ = OK; quyết định giữ, thêm lint warning).
- `main()` nhận `round(value)`; `{{ value }}` = giá trị hiện tại làm tròn, `{{ unit }}` = tên band/state.
- v2: `when` → compare; `states` → `==`; `levels_map` lọc alert theo severity của band.

## 3. State machine 1 series (`main` + `update_db`)
Trường entry chính: `id`, `key`, `data` (labels + rule_key + group_name), `value` (band đang theo dõi/đã báo), `verify`, `alert` (đã bắn), `compare` (False = đang recovery), `pending_band`/`band_verify`, `recover_verify`, `silenced` (baseline lúc start), `announced`/`quiet` (pairing), `closed`/`closed_at`/`flaps`/`flap_muted_until`, `pending_resolved`, `notified_at`, `timestamp`.

- Chưa bắn: band đổi → `verify` về 0 (đếm lại; dao động giữa 2 band không bao giờ báo — lỗi A5). Mẫu OK → xoá entry im lặng. `verify == N` → alert (trừ `silenced` / flap mute).
- Đã bắn: cùng band → im lặng / `repeat` reminder / `resend` (loop). Band mới → `band_verify` đủ N → `band_is_worse`? (`>`: tăng là xấu; `<`: giảm là xấu; `==`/`!=`: luôn True) → gửi; hạ band: `up_only` im lặng (band ghi nhận hạ xuống, lần lên lại sẽ báo lại), `improving` gửi "Improving", `both` gửi Warning.
- Recovery: mẫu OK → `recover_verify` +1 (mẫu đầu = 1); xấu lại → huỷ. Đủ N → RESOLVED (nếu announced), entry `closed` giữ `FLAP_WINDOW` (600s).
- Xấu lại khi closed trong window → reopen, `flaps+1`, tin gắn nhãn Flapping; `flaps ≥ max_reopens` → 1 tin "Flapping muted" + mute `mute_seconds`; RESOLVED trong lúc mute bị hoãn (`pending_resolved`).
- `silence_existing`: entry tạo ở lần đánh giá đầu tiên của (rule, group) **trong process này** (`BASELINE_DONE` ở RAM) → `silenced`, chỉ báo nếu xấu hơn (lỗi A3: áp dụng cả sau mọi restart).
- Silences (`default.silences`, match label regex + rule regex + until): tin bị giữ, `quiet`, Resolved cũng không gửi.

## 4. Gửi tin
- Format cũ: mọi mục `alerts` có `compare: true` gửi khi bad (mỗi mục 1 tin, bot/chat riêng); `compare: false` khi Resolved. Không chọn theo giá trị.
- `msg.default_bot.enable` → ghi đè mọi bot/chat.
- `form_msg`: text / markdown (code block) / html (bảng, **chưa escape**).
- Digest gom theo (rule_key, what, severity, bot, chat, topic).

## 5. Lỗi logic đã biết (chi tiết REVIEW.md)
A1 Telegram không timeout · A2 state ghi không atomic · A3 baseline sau restart · A4 absent → Resolved · A5 verify reset khi đổi band · A6 query bị từ chối chỉ log · A7 `!=` giá trị lạ · `active_per_group>1` → 1 series bị đánh giá nhiều lần/loop.
