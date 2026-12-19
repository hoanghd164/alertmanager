# 16 · Flow chi tiết: `levels` và `states`

Engine có hai loại rule:

- **`levels`**: giá trị số so với các ngưỡng (`when: >= | > | < | <=`).
- **`states`**: giá trị rời rạc (0/1, mã HTTP) ánh xạ sang tên + severity; "khác X" được viết bằng cách liệt kê state xấu (`bad`).

Mọi timeline dưới đây do code sinh ra và được test so sánh ([13](13-kiem-thu.md)).

## 1. Đường đi của một mẫu

```mermaid
flowchart TD
  Q[query fetch từ leader của group] --> OK{kết quả}
  OK -- "lỗi mạng/5xx (ok=False)" --> SKIP1[bỏ qua rule này ở tick này: không đổi state]
  OK -- "bị từ chối 4xx (ok=None)" --> SKIP2[rule_error: không đổi state]
  OK -- thành công --> DL[giữ NaN/Inf (chỉ NaN là OK, Inf so sánh bình thường); bỏ nhãn replica; gộp series trùng khoá]
  DL --> EACH[mỗi series: step - phân loại + đếm]
  DL --> ABS[mỗi entry đang có mà không còn series: step với value = None]
  EACH --> EV[events của state machine]
  ABS --> EV
  EV --> SIL{silence / pause khớp?}
  SIL -- có --> MUTE[giữ tin, ghi event silenced]
  SIL -- không --> RT[route theo severity, lưu receivers vào entry]
  RT --> DG[flush cuối tick: digest nếu nhiều hơn ngưỡng]
  DG --> QU[queue: pacing theo chat, TTL, trần]
  QU --> TG[Telegram: outbox bền, retry tới hết TTL]
```

## 2. `levels`: phân loại

```mermaid
flowchart TD
  V[value] --> NAN{NaN? (Inf so sánh bình thường)}
  NAN -- có --> OKB[OK, không band]
  NAN -- không --> OV{override khớp label?}
  OV -- có --> L1[dùng levels + hysteresis của override]
  OV -- không --> L2[dùng levels của rule]
  L1 --> H
  L2 --> H[band = ngưỡng NẶNG NHẤT mà value đạt theo when]
  H --> HY{hysteresis > 0 và entry đang ở band cur?}
  HY -- không --> R[trả band, hoặc OK nếu không đạt ngưỡng nào]
  HY -- có --> ST{value còn trong vùng đệm của cur?}
  ST -- có --> KEEP[giữ band cur]
  ST -- không --> R
```

Quy ước: với `>=`/`>`, ngưỡng cao hơn nặng hơn; với `<=`/`<` ngưỡng thấp hơn nặng hơn. Vùng đệm với `>=`: giữ `cur`
khi `value ≥ cur.thr − h` (với `>`: `> cur.thr − h`; với `<=`: `≤ cur.thr + h`; với `<`: `< cur.thr + h`). Chỉ áp dụng
khi mẫu mới **nhẹ hơn** band hiện tại (chiều đi xuống) và chỉ khi entry đang `firing`/`nodata` (khi `pending` không có
hysteresis).

## 3. `states`: phân loại

```mermaid
flowchart TD
  V[value] --> NAN{NaN? (Inf so sánh bình thường)}
  NAN -- có --> OKB[OK]
  NAN -- không --> EX{khớp state chính xác?}
  EX -- có --> S[state đó]
  EX -- không --> RG{khớp khoảng 4xx, 200-299 ...?}
  RG -- có --> S
  RG -- không --> OKB
  S --> BAD{state có severity - nằm trong bad?}
  BAD -- có --> B[band = state, severity theo bad]
  BAD -- không --> OKB
```

- Khớp chính xác thắng khoảng. Giá trị không khớp state nào = OK (không báo).
- Không có hysteresis, không có overrides, không có band_down: mọi chuyển giữa hai state xấu khác nhau là `band_up`.
- Tên hiện trong tin là tên state (`Service Unavailable`, `down`...). `message` có thể dùng `{{ state }}`.

Ví dụ `states: http`:

```yaml
# example: rule
rules:
  - id: t-http
    title: HTTP status
    query: probe_http_status_code
    states: http
    bad: [5xx, 404]
    for: 1m
    every: 30s
    notify: team
```

Timeline: 503 → 404 (đổi state xấu) → 200:

<!-- gen sim rule=t-http values="200 503 503 503 404 404 404 200 200 200" interval=30 -->
```text
loop  t       value  band  state                  messages
1     0s      200    -     ok
2     30s     503    503   pending 1/2
3     1m      503    503   firing                 ⚠️ Warning: HTTP status [Service Unavailable]
4     1m 30s  503    503   firing
5     2m      404    503   firing (band 404 1/2)
6     2m 30s  404    404   firing                 ⚠️ Warning: HTTP status [Not Found]
7     3m      404    404   firing
8     3m 30s  200    404   recover 1/2
9     4m      200    -     resolved               ✅ Resolved: HTTP status · 3m 30s
10    4m 30s  200    -     ok
```

- Loop 5-6: state đổi `503` → `404` phải giữ 2 mẫu (N = 2) rồi mới gửi tin mới (`band_up`).
- `[Service Unavailable]` / `[Not Found]` là tên state trong dòng mô phỏng.

Rule `states` 0/1:

```yaml
# example: rule
rules:
  - id: t-osd
    title: OSD down
    query: ceph_osd_up
    states: {0: down, 1: up}
    bad: {0: critical}
    for: 1m
    every: 30s
    notify: team
    message: "{{ labels.ceph_daemon }} is {{ state }}"
```

<!-- gen sim rule=t-osd values="1 0 0 0 1 1 1" interval=30 -->
```text
loop  t       value  band  state        messages
1     0s      1      -     ok
2     30s     0      0     pending 1/2
3     1m      0      0     firing       🔥 Critical: OSD down [down]
4     1m 30s  0      0     firing
5     2m      1      0     recover 1/2
6     2m 30s  1      -     resolved     ✅ Resolved: OSD down · 2m
7     3m      1      -     ok
```

## 4. Vì sao tin được gửi / không được gửi

Hỏi theo từng bước, từ lúc mẫu xấu đầu tiên tới Resolved.

| Bước | Có tin? | Vì sao |
|---|---|---|
| Mẫu xấu đầu tiên | không | tạo entry `pending` (đếm 1) |
| Còn pending, chưa đủ N mẫu | không | đang đếm; mẫu OK chen vào ⇒ xoá entry, im lặng |
| Đủ N mẫu xấu liên tiếp | **alert** | trừ khi: entry quiet (baseline) ⇒ không; đang flapping ⇒ `Flapping`/`Flap muted`; bị silence/pause ⇒ không |
| Đang firing, cùng band | không | trừ `repeat` đến hạn ⇒ `Reminder` |
| Band khác, chưa đủ N loop | không | đếm ứng viên; quay lại band cũ ⇒ reset |
| Band xấu hơn đủ N loop | **band_up** | (levels: severity mới; states: state xấu khác) |
| Band nhẹ hơn đủ N loop | tuỳ `band_change` | `up_only`: không. `improving`: `Improving`. `both`: như alert mới |
| Mẫu OK trong firing | không | đếm hồi phục; mẫu xấu chen ⇒ reset |
| Đủ N mẫu OK liên tiếp | **Resolved** | trừ khi chưa announced (quiet/bị nuốt) ⇒ không; đang mute flapping ⇒ hoãn |
| Series vắng khi pending | không | xoá entry |
| Series vắng khi firing, chưa đủ N | không | đếm `absent a/N` |
| Vắng đủ N loop | **No data** (hoặc Resolved nếu `on_absent: resolve`) | alert vẫn mở |
| Vắng quá `expire` | không | đóng im lặng (`nodata_closed` chỉ ghi DB) |
| Group không leader / trong grace / fetch lỗi | không | không đánh giá, state giữ nguyên |
| Cha (`depends_on`) đang firing/pending cho cùng `match_on` | không | con bị hold ([07 §9](07-co-che-canh-bao.md#9-inhibit-và-hold)) |
| Cả tick có nhiều tin cùng loại | 1 tin digest | > `digest.threshold` |
| Telegram lỗi/429 | tin có thể chậm; chỉ mất khi hết TTL hoặc lỗi không thể thử lại (400/401/403/404) | retry backoff 5-60 s tới hết TTL 900 s (tôn trọng `retry_after`); lỗi `can't parse entities` thử lại plain text; queue đầy thì bỏ tin ưu tiên thấp trước |

Mỗi event có tên (cột `kind` trong bảng `events`): `alert`, `band_up`, `band_down`, `improving`, `nodata`, `resolved`,
`reminder`, `flapping`, `flap_muted`, `silenced`, `nodata_closed`; ngoài ra `config`, `config_error`, `rule_error`, `ds_*`.
`band_down` (khi `up_only`), `silenced`, `nodata_closed` **không bao giờ** thành tin. Một tin không thấy trên Telegram nhưng
có event ở đây = đã bị chặn ở bước nào đó bên trên.

## 5. Khi engine khởi động lại

| Điều | Hành vi |
|---|---|
| State | nạp toàn bộ bảng `series` và `baseline` từ SQLite. `pending` tiếp tục đếm từ `pend_n`; `firing` giữ `announced`, `band`, `notified_at` ⇒ **không gửi lại alert**; ứng viên band, đếm hồi phục/vắng cũng tiếp tục |
| Reminder | tính tiếp từ `notified_at` đã lưu |
| Series đã hồi phục lúc engine tắt | engine đếm N mẫu OK rồi gửi Resolved (muộn hơn thực tế) |
| Series xấu mới lúc engine tắt | **báo bình thường** (baseline còn nguyên nên không im lặng) |
| `silence_existing` | **không** áp dụng lại: chỉ cho lần đầu (rule, group) khi chưa có dòng `baseline` |
| Datasource | khôi phục leader/leader_since/bộ đếm từ `endpoint_state`; lần bầu đầu không gửi tin; nếu chưa có leader thì group **chưa được đánh giá** cho tới khi probe xong ⇒ không nodata giả |
| Tin đang chờ trong queue | được nạp lại từ bảng `outbox` (bền) và gửi tiếp, tin nhiều chunk gửi tiếp từ chunk chưa gửi nếu chữ ký cách chia không đổi. SIGTERM thì engine ghi state rồi chờ queue gửi xong tối đa 10 s; tin còn lại giữ trong outbox |
| Thứ tự ghi/gửi | mỗi tick: `notifier.flush()` (đưa tin vào queue và ghi `outbox`) **trước**, rồi mới `_persist()` state. Crash ở giữa ⇒ tin được gửi lại ở lần chạy sau (at-least-once: có thể lặp, không mất) |
| Config lỗi lúc khởi động | engine **không chạy** (lỗi lint chặn). Khi chạy rồi mới sửa hỏng thì giữ config cũ |

## 6. `silence_existing` làm gì

Mặc định `true`. Chỉ tác động vào **lần đánh giá đầu tiên của từng cặp (rule, group)** khi bảng `baseline` chưa có dòng:

1. Mọi series đã xấu ở lần đó được tạo entry `quiet`.
2. Entry quiet vẫn đi qua `pending` → `firing` (để `depends_on` thấy cha, để lịch sử đúng) nhưng event chỉ là `silenced` (ghi DB, không gửi).
3. Quiet không nhắc (`repeat`), không gửi Resolved. Chỉ **leo thang** sang band xấu hơn mới gửi, và tin đó là `alert` đầu tiên (hết quiet).
4. Sau lần đánh giá đầu thành công, cặp được ghi vào `baseline`; mọi series xấu về sau báo bình thường.

Hiệu ứng phụ: thêm rule mới (hoặc đổi `id`) / thêm group mới / `state reset` ⇒ lần đầu của cặp đó ⇒ series xấu sẵn bị ghi
im lặng. Đặt `startup.silence_existing: false` để luôn báo. Chi tiết và timeline: [07 §8](07-co-che-canh-bao.md#8-baseline-và-quiet).

## 7. "No data" nghĩa là gì và `nodata_expire`

- **No data** (tên trong tin: `No data ❓`) chỉ nói: *datasource trả lời bình thường nhưng series của alert đang mở không còn xuất hiện* sau N loop liên tiếp.
  Nó **không** phải Resolved: sự cố gốc chưa được xác nhận hết. Tin kèm giá trị cuối cùng.
- Không phát sinh khi: datasource lỗi, group không leader, đang grace, query bị từ chối, rule bị hold bởi cha pending.
  Nghĩa là chính Prometheus/exporter hỏng thì thường là `ds_*` event hoặc `rule_error`, không phải nodata.
- Vẫn alert mở: Reminder dừng; data quay lại ⇒ về `firing` im lặng nếu còn xấu, hoặc đếm hồi phục nếu OK (rồi Resolved).
- `on_absent.expire` (mặc định `24h`, mỗi rule chỉnh được, mặc định chung ở `rule_defaults.on_absent.expire`): nếu state `nodata` kéo dài tới mức
  đó, entry **đóng im lặng** — không tin "closed". Sau đó series xuất hiện xấu lại là alert **mới**.
- `on_absent: resolve`: series biến mất ⇒ Resolved ngay sau N loop (ghi chú `metric absent`). Dùng khi series biến mất có nghĩa là hết sự cố
  (ví dụ metric chỉ tồn tại khi lỗi); lint cảnh báo vì nó che exporter chết.
- Muốn dọn tay entry nodata mồ côi: control `state_prune` (dry-run, `older_s`), xem [14](14-van-hanh.md).

```mermaid
flowchart LR
  F[firing] -- "vắng N loop" --> N[nodata - tin No data]
  N -- "data về, còn xấu" --> F
  N -- "data về, OK N loop" --> R[Resolved]
  N -- "vắng quá expire" --> C[đóng im lặng]
  C -- "series xấu trở lại" --> P[pending: alert mới]
```
