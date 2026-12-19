# 09 · Nguồn dữ liệu: group, leader, canary, failover

Code: `alm/datasource.py`. Hàm bầu leader `elect()` là hàm thuần, có test dạng bảng (`tests/test_datasource.py`).

## 1. Mô hình

- Một **group** = một cluster logic. Trong group có một hoặc nhiều **endpoint** (replica Prometheus).
  Giả định: các replica của một group **giống nhau về dữ liệu** (HA pair/triple), trừ trường hợp cephadm bên dưới.
- Engine chỉ hỏi **một leader** mỗi group. Các replica còn lại chỉ bị probe nhẹ.
- Rule chọn group bằng regex `groups`. Cùng query được fetch một lần cho mỗi (group, query) dù nhiều rule dùng chung.
- id series không chứa endpoint ⇒ đổi leader không đổi state, **với điều kiện** các label khác nhau giữa replica
  là `prometheus`, `prometheus_replica`, `__replica__` (engine tự bỏ khỏi định danh series). Label replica khác (external_labels riêng) phải gom trong query, ví dụ `max by (hostname) (...)`.

```yaml
# example: main
datasources:
  prometheus:
    CEPH-HCM01: ["10.0.0.1:9095", "10.0.0.2:9095", "10.0.0.3:9095"]
  canary:
    CEPH-HCM01: ['count(ceph_health_status)']
```

## 2. Probe

Mỗi `probe_interval` (mặc định 15 s), mỗi endpoint (kể cả standby) bị probe ở luồng riêng:

1. `GET /-/ready`: HTTP 200 hoặc 404 (proxy/fork không có endpoint này) thì đi tiếp; mã khác hoặc lỗi mạng = **lỗi**.
2. `GET /api/v1/query?query=1`: đo latency (ms); khác 200 = lỗi.
3. Mỗi **canary**: query phải trả ≥ 1 series. Lỗi mạng/5xx/408/429 = lỗi probe; 4xx hoặc 0 series = canary **không đạt**
   (không phải lỗi probe).

Kết quả cập nhật `endpoint_state` (state `up`/`down`, `fails`, `latency_ms`, `ewma_ms`, `canary_ok/total`,
`ok_streak`), `endpoint_stats` (theo ngày). Latency làm mượt EWMA (`ewma_alpha` 0.3).

Một endpoint **đủ điều kiện** (qualified) khi: không bảo trì, `up`, `fails == 0`, và mọi canary đạt. Không khai
canary thì mặc định đạt.

## 3. Canary và trường hợp cephadm

`cephadm` / `ceph orch` chạy 3 Prometheus, nhưng tại một thời điểm **chỉ một** con có metric ceph (theo `mgr` active);
hai con còn lại vẫn `up` và `/-/ready` OK nhưng trả rỗng. Hỏi nhầm con rỗng ⇒ mọi series "vắng" ⇒ nodata giả.

Giải pháp: khai canary theo group, ví dụ `count(ceph_health_status)`. Endpoint up mà canary rỗng = `nodata`,
**không được chọn**. Khi `mgr` failover sang node khác, endpoint cũ có canary rỗng sau `nodata_after` probe ⇒ engine
chuyển leader sang con có data.

Không endpoint nào đạt hết canary ⇒ chọn endpoint **đạt nhiều canary nhất** (lý do `data_missing`), ghi event `nodata`
một lần và gửi tin tới `datasource_notify`. Group vẫn được đánh giá (trên endpoint tốt nhất hiện có).

## 4. Bầu leader

```mermaid
flowchart TD
  S[mỗi lần probe xong] --> L{có leader?}
  L -- không --> Q{có endpoint qualified?}
  Q -- có --> E1[chọn theo priority, rồi config order, trừ khi có con nhanh hơn rõ rệt: reason elected]
  Q -- không --> F{có endpoint up còn dùng được?}
  F -- có --> E2[chọn con đạt nhiều canary nhất: data_missing]
  F -- không --> GD[group_down]
  L -- có --> H{leader hỏng?}
  H -- "bảo trì / down / nodata" --> P{có ứng viên promotable?}
  P -- có --> SW1[đổi ngay, không chờ min_active]
  P -- không --> P2{có endpoint qualified chưa promote?}
  P2 -- có --> SW2[đổi ngay sang con đó]
  P2 -- không --> FB[fallback data_missing hoặc group_down]
  H -- khoẻ --> SO{có lý do mềm?}
  SO -- "priority cao hơn / flapping / latency" --> HM{đã giữ ≥ min_active_seconds?}
  HM -- có --> SW3[đổi sang ứng viên promotable]
  HM -- chưa --> ST[sticky, ghi chú held by min_active]
  SO -- không --> ST2[sticky: giữ leader]
```

Định nghĩa:

| Thuật ngữ | Điều kiện |
|---|---|
| leader hỏng | đang bảo trì; hoặc `state != up` / `fails >= unhealthy_after`; hoặc canary thiếu liên tục `>= nodata_after` probe |
| **promotable** | qualified, `ok_streak >= promote_after`, tốt liên tục `>= promote_min_seconds`, và không flapping |
| flapping (endpoint) | trong `flap_window` (20) probe gần nhất có ≥ `flap_min_samples` (10) mẫu và tỉ lệ lỗi ≥ `flap_error_rate` (0.3) |
| "chậm hơn rõ rệt" | ứng viên nhanh hơn leader theo cả `latency_ratio` (×2) **và** `latency_min_diff_ms` (200 ms), liên tục `latency_for` (5 phút), cùng priority |
| priority | số lớn hơn = ưu tiên hơn; ứng viên promotable có priority cao hơn leader sẽ giành leader (sau `min_active_seconds`) |

Đặc tính:

- **Leader dính**: endpoint nào lên trước và ổn định giữ luôn; không đổi chỉ vì con khác nhanh hơn chút ít.
- Leader hỏng thì đổi **ngay** (không chờ `min_active_seconds`, không chờ promote nếu không có ứng viên promotable).
- Khi khởi động: bầu leader đầu tiên được **ghi** vào lịch sử nhưng **không gửi tin**. Nếu DB có `leader_since` của lần
  chạy trước thì khôi phục leader đó trước khi probe.
- Fetch lỗi của leader ⇒ tính như một probe lỗi (`note_failure`), bầu lại ngay trong tick, và query lỗi được **thử
  lại một lần** trên leader mới (trong cùng tick).

## 5. Grace, group down, bảo trì

**`failover_grace_loops`** (mặc định 2): sau khi đổi leader hoặc group sống lại, group đó **không được đánh giá**
trong chừng ấy tick. Lý do: replica mới có thể thiếu dữ liệu vài chu kỳ (restart, cache) ⇒ mọi series "vắng" giả. Trong
grace: state giữ nguyên, không đếm vắng/nodata/resolved, không tin. Đơn vị là **tick** của engine (`interval`), không phải
chu kỳ `every` của rule.

**Group down** (không endpoint nào dùng được): tin `group_down` gửi ngay; rule của group không được đánh giá
(state giữ nguyên); khi có endpoint trở lại ⇒ `group_up` + grace.

**Bảo trì endpoint**:

- trong `main.yml`: `maintenance_until: "2026-12-06T06:00:00"` hoặc `maintenance: true` ([04 §4](04-cau-hinh.md#4-datasources));
- hoặc qua control `endpoint_maintenance` (CLI/web).
- Endpoint đang bảo trì không bao giờ qualified. Nếu nó là leader thì bị thay ngay. Hết hạn tự quay lại (rồi còn phải qua
  điều kiện promote nếu muốn giành lại leader).

Quan sát và điều khiển từ CLI/web (đầu ra mẫu: [17 §7](17-cli-alm.md#7-datasource-và-target)):

| Lệnh | Việc |
|---|---|
| `alm endpoint list` / `show GROUP` | role (active/standby/cooldown/maint), latency, số lần lỗi, leader từ khi nào |
| `alm endpoint check [GROUP]` | thăm dò ngay, không đổi state engine |
| `alm endpoint maintenance GROUP ENDPOINT --until 2h` / `clear GROUP ENDPOINT` | bảo trì (ghi `maintenance_until` vào `main.yml`, engine hot reload); `--until` nhận `2h`, ISO hoặc `forever` |
| `alm endpoint history [--since 7d]` | lịch sử đổi leader (giữ vô hạn) |
| `alm endpoint stats [--since 30d]` | khả dụng %, tỉ lệ làm leader, số lần đổi, no-data, latency, verdict |
| `alm target summary|list|coverage|show` | scrape target; `coverage` chỉ job chưa có rule cha (exit 1) |

Web: trang **Endpoints & targets** (tab Datasources, Targets, History, Stability) làm cùng việc và thêm sửa/xoá group/endpoint ([11](11-giao-dien-web.md)).

Bổ sung hành vi (review 2026-12-07):

- Group không có endpoint nào dùng được ngay lúc khởi động: gửi một tin `group_down`, khi có endpoint đạt điều kiện thì gửi `group_up` và vào grace.
- Fetch thật lỗi liên tục (đủ `unhealthy_after` lần) làm leader bị coi là down dù probe `query=1` vẫn ổn; probe tốt không xoá bộ đếm này, một fetch thật thành công mới xoá.
- Một endpoint chỉ bị tính lỗi fetch khi **mọi** query nó được hỏi trong vòng đó đều lỗi; một query nặng lỗi trong khi query khác vẫn thành công không làm đổi leader. Khi mọi replica cùng lỗi như nhau (không có ứng viên tốt hơn) leader được giữ nguyên; endpoint vừa bị hạ vì lỗi fetch không được bầu lại trong `min_active_seconds`.
- Hot reload xoá đúng endpoint đang là leader khỏi cấu hình: coi là failover bình thường (có tin `switch` và grace), không phải khởi động.
- Failover theo latency chọn ứng viên NHANH NHẤT trong cùng priority (không phải ứng viên đầu tiên theo thứ tự config).
- Endpoint standby chập chờn: tin "standby down" tối đa 1 lần / 10 phút / endpoint.
- Hot reload `datasource_policy` (proxy, timeout, policy theo group) áp dụng ngay, không cần restart engine.
- `maintenance_until` trong main.yml thắng khi khởi động; bảo trì đặt bằng control/CLI mà main.yml không có giá trị tương ứng sẽ bị bỏ sau restart; mục đã hết hạn bị xoá. Xoá bảo trì bằng control không bị áp lại từ giá trị cũ trong config.
- Grace `failover_grace_loops` đếm đúng số vòng, kể cả khi failover xảy ra giữa chừng một vòng.

## 6. Bảng policy

Cấu hình ở `default.datasource_policy` ([04](04-cau-hinh.md)); **áp dụng khi hot reload** (không cần restart engine; `update_groups(settings=...)` dựng lại policy và session). Cột "đánh đổi" nói
rõ chỉnh tăng/giảm thì được gì mất gì.

| Núm | Mặc định | Tăng | Giảm |
|---|---|---|---|
| `timeout_seconds` | 5 | chịu replica chậm; mỗi query lỗi tốn lâu hơn trước khi failover | failover nhanh hơn nhưng dễ coi replica bận là lỗi |
| `max_workers` | 16 | fetch/probe song song nhiều hơn; tốn luồng | vòng đánh giá dài hơn khi nhiều query |
| `probe_interval` | 15s | ít tải lên Prometheus; phát hiện chậm | phát hiện nhanh, nhiều request nền (số request/phút = endpoint × (2 + canary) × 60/probe_interval) |
| `unhealthy_after` | 2 | ít đổi leader vì lỗi thoáng qua; failover chậm | failover nhanh, dễ nhạy |
| `nodata_after` | 2 | chịu mgr failover chập chờn; hỏi con rỗng lâu hơn | rời con rỗng nhanh hơn, dễ đổi qua lại |
| `promote_after` | 3 | ứng viên phải ổn định lâu hơn | dễ đổi leader hơn |
| `promote_min_seconds` | 120 | như trên (theo thời gian) | |
| `min_active_seconds` | 600 | ít đổi vì lý do mềm; không áp dụng khi leader hỏng | dễ đổi theo latency/priority |
| `latency_ratio` | 2.0 | chỉ đổi khi chậm hơn nhiều lần | đổi vì chênh lệch nhỏ |
| `latency_min_diff_ms` | 200 | tránh đổi khi cả hai đều nhanh (vd 5 ms vs 12 ms) | |
| `latency_for` | 5m | chỉ đổi khi chậm kéo dài | đổi vì spike |
| `failover_grace_loops` | 2 | an toàn hơn trước nodata giả; tin trễ hơn | rủi ro nodata giả/Resolved giả khi replica mới thiếu data |
| `max_series` | 200000 | cho phép query lớn; tốn RAM/CPU parse | cắt bớt, series ngoài trần **không được đánh giá** (`FetchResult.truncated = true`; engine ghi rule đó vào `meta.status.rule_capped` cho tới khi query hết bị cắt) |
| `proxies` | tắt | | |

Chưa có override theo group trong `main.yml`: `DatasourceManager` nhận tham số `group_policy` nhưng `runtime.py` không
truyền và `main.yml` không có khoá tương ứng (xem [14 §7](14-van-hanh.md#7-hạn-chế-đã-biết-của-code-hiện-tại)).

## 7. Lịch sử và độ ổn định

- Mọi lần đổi/leader down/group down được ghi vào `endpoint_events` (ts, group, from, to, reason, detail, notified).
  Bảng này **không bao giờ tự dọn**; chỉ dọn tay (`Db.prune_endpoint_events`). Mỗi dòng nhỏ (vài trăm byte).
- `endpoint_stats` theo ngày: số probe, số OK, `leader_secs`, số lần nodata, số lần đổi, tổng latency. Dùng tính
  availability %, leader %, số lần đổi, latency trung bình mỗi endpoint. Không tự dọn.
- Lý do (`reason`) trong event: `elected`, `ok`, `sticky`, `down`, `maintenance`, `nodata`, `flapping`, `latency`,
  `priority`, `data_missing`, `group_down`.
- Dấu hiệu cluster bất ổn: số `switches` mỗi ngày lớn; leader % chia đều giữa các replica bất thường; `nodata` tăng.
  Nguyên nhân thường gặp: `mgr` failover liên tục (cephadm), replica chậm do query nặng, timeout quá ngắn.

## 8. Query và dữ liệu trả về

- `GET /api/v1/query` (instant). Hỗ trợ `vector`, `scalar` (1 series không nhãn), `matrix` (lấy mẫu cuối).
- `NaN`/`±Inf` được GIỮ khi parse (series vẫn hiện diện, phân loại là OK); `__name__` bị bỏ.
- HTTP 4xx (trừ 408/429) hoặc `status: error` ⇒ query **bị từ chối** (`ok=None`): tính `rule_error`, không đổi state. Lỗi mạng,
  5xx, 408/429, body hỏng ⇒ `ok=False` (replica có vấn đề): không đổi state, tính lỗi vào leader.
- Kết nối dùng `requests.Session` keep-alive cho mỗi endpoint; JSON parse bằng `orjson` nếu có.

## Cập nhật review 2026-12-19 (vòng 1 quy trình đầy đủ)

- **Lỗi endpoint và lỗi rule (sửa vòng 2):** chỉ HTTP 401, 403, 407 (proxy/auth) và phản hồi 200 có `status=error` kiểu `internal`/`unavailable`/`timeout`/`canceled`, cộng 5xx/timeout/lỗi kết nối, tính là **lỗi endpoint** (failover). HTTP 400, 404, 422 và `errorType=execution` (vd "many-to-many matching", "too many samples", "expanding series") là **lỗi rule** (`ok=None`): không tính vào endpoint, không đổi leader, không vào grace; engine ghi `rule_error` kèm thông điệp Prometheus (throttle lần 1/10/100). Trước đây một rule hỏng làm leader bị coi là down, đổi replica rồi nhóm vào grace và bỏ qua mọi rule (failover flapping).
- **Gửi tin lỗi (vòng 2):** submit lỗi hai lần ghi `rule_error` throttle (1/10/100), không ghi lại lịch sử mỗi tick; resolved/band_up/improving thử lại một lần ở tick sau (tối đa 1000). Heartbeat khi tick lỗi liên tục quá 10 phút sẽ ngừng ghi để supervisor restart; `status.tick_errors` luôn được cập nhật.
- **Giới hạn dung lượng:** phản hồi vượt 64 MiB bị bỏ (kiểm tra `Content-Length`, rồi cắt khi đọc), báo lỗi "narrow the query"; endpoint không bị đánh dấu down vì lỗi của một rule.
- **NaN/Inf:** mẫu NaN/Inf được giữ qua datasource. Chỉ NaN là OK (trung tính), nên alert đang firing mà query chuyển sang NaN sẽ hồi phục bình thường (Resolved sau N vòng, KHÔNG phải "metric absent"). `+Inf`/`-Inf` so sánh bình thường với ngưỡng (`Inf >= 5` là đúng; rule `<` thì `-Inf` là đúng), nên alert firing có giá trị chuyển sang `+Inf` (vd errors/requests*100 khi requests=0) vẫn firing. Khi gộp series trùng (nhãn replica), mẫu NaN không bao giờ thay thế mẫu khác, Inf là giá trị so sánh được; tin nhắn in `NaN`/`Inf`/`-Inf`; JSON lưu giá trị không hữu hạn là `null`.
- **Retry gửi lỗi:** `_run_retry` chạy TRƯỚC khi đánh giá rule (sự kiện cũ đi trước). Khi có sự kiện mới của cùng series (rule, group, skey), các mục retry cũ của series đó bị bỏ (Resolved cũ không được gửi sau Alert mới). Engine đang pause thì không gửi lại (giữ nguyên trong store); band_up/band_down/improving bị bỏ nếu có silence khớp. WARNING của retry thất bại chỉ ghi ở lần 1, 10, 100.
- **Gửi tin thất bại bền vững:** event resolved/band_up/band_down/improving mà `notifier.submit` lỗi 2 lần được lưu vào `meta.retry_events` (tối đa 1000, bỏ cái cũ nhất), thử lại mỗi tick (và ngay khi engine khởi động lại) cho tới khi submit thành công hoặc quá `msg.queue_max_age_seconds` (TTL của outbox). Chỉ xoá khỏi kho sau khi submit xong và flush; crash giữa chừng có thể lặp tin 1 lần, không mất tin.
- **Thông báo datasource:** địa chỉ endpoint dạng `http://user:pass@host` được che phần `user:pass@` trước khi vào tin Telegram, bảng `events` và log.

## Cập nhật vòng 3 (K1, K6, K8)

`update_groups` dựng và kiểm tra policy/spec trước, lỗi thì giữ cấu hình cũ. Probe dùng pool riêng (nhỏ) tách khỏi pool fetch để replica chết (connect timeout 3 s) không làm chậm query; cả hai pool được dựng lại khi reload. `_submit_many` chỉ submit lại các call chưa được submit.
