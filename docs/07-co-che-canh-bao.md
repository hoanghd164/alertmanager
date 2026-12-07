# 07 · Cơ chế cảnh báo

Mô tả state machine của `alm/statemachine.py` (`step()`), cộng với các lớp của engine (silence, pause, hold,
baseline). Mọi bảng timeline dưới đây **do code sinh ra** (`alm.statemachine.simulate`), không viết tay;
`tests/test_docs_examples.py` so sánh lại với code mỗi lần chạy test, và chạy
`python tests/test_docs_examples.py --regen` để sinh lại sau khi đổi hành vi.

Cách đọc bảng:

| Cột | Ý nghĩa |
|---|---|
| `loop` | số thứ tự lần đánh giá (mỗi dòng cách nhau `every` = 30 s) |
| `t` | thời gian từ loop 1 |
| `value` | giá trị mẫu; `-` = series vắng (datasource trả lời OK nhưng không có series) |
| `band` | band entry đang giữ; `-` = không có |
| `state` | `ok` (không có entry), `pending a/N`, `firing`, `firing (band X a/N)` (đang đếm ứng viên band mới), `recover a/N`, `absent a/N`, `nodata`, `resolved` |
| `messages` | tin **thực sự gửi** ở loop đó (tin quiet/im lặng không hiện) |

Các rule dùng trong tài liệu này:

```yaml
# example: rule
rules:
  - id: t-pool
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {75: warning, 90: critical}
    unit: '%'
    for: 2m
    every: 30s
    notify: team

  - id: t-pool-h
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {75: warning, 90: critical}
    unit: '%'
    hysteresis: 3
    for: 1m
    every: 30s
    notify: team

  - id: t-pool-rem
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {80: warning}
    unit: '%'
    for: 1m
    every: 30s
    repeat: 2m
    notify: team

  - id: t-flap
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {80: warning}
    unit: '%'
    for: 30s
    every: 30s
    notify: team

  - id: t-exp
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {80: warning}
    unit: '%'
    for: 30s
    every: 30s
    on_absent: {mode: nodata, expire: 2m}
    notify: team
```

`t-pool`: `for: 2m` / `every: 30s` ⇒ **N = 4**. N dùng cho cả pending, hồi phục, đổi band và đếm vắng.

## 1. Máy trạng thái

```mermaid
stateDiagram-v2
  [*] --> pending: mẫu xấu đầu tiên (đếm = 1)
  pending --> pending: mẫu xấu tiếp (đếm + 1, đổi band không reset)
  pending --> [*]: mẫu OK hoặc vắng: bỏ im lặng
  pending --> firing: đủ N mẫu xấu liên tiếp: gửi alert
  firing --> firing: cùng band (reminder nếu repeat)
  firing --> firing: band khác giữ N loop: band_up / band_down
  firing --> nodata: vắng N loop (on_absent=nodata): gửi No data
  nodata --> firing: data quay lại và còn xấu (không gửi)
  nodata --> [*]: hết expire: đóng im lặng
  firing --> closed: N mẫu OK liên tiếp: gửi Resolved
  firing --> [*]: Resolved khi flapping.window_seconds = 0
  closed --> pending: xấu lại trong window (reopen, flaps + 1)
  closed --> [*]: hết window
```

Trường hợp đặc biệt đi kèm `quiet` (baseline/silence) và `hold` (depends_on) xem §8, §9.

## 2. pending → firing

```mermaid
flowchart TD
  S[mẫu mới] --> B{phân loại}
  B -- OK / vắng --> X[xoá entry pending, không tin]
  B -- band xấu --> C[pend_n + 1, band = band mẫu cuối]
  C --> D{pend_n ≥ N?}
  D -- chưa --> W[chờ loop sau]
  D -- rồi --> F{entry quiet?}
  F -- có --> Q[firing im lặng: event silenced]
  F -- không --> G{flaps > 0?}
  G -- không --> A[gửi alert]
  G -- có --> H[flapping / flap_muted, mục 5]
```

Timeline 1: tăng lên 80 (band `75`), giữ, rồi hết. Alert ở loop 5 (đủ 4 mẫu xấu liên tiếp: loop 2-5); Resolved ở
loop 10 (đủ 4 mẫu OK: loop 7-10).

<!-- gen sim rule=t-pool values="50 80 80 80 80 80 50 50 50 50" interval=30 -->
```text
loop  t       value  band  state        messages
1     0s      50     -     ok
2     30s     80     75    pending 1/4
3     1m      80     75    pending 2/4
4     1m 30s  80     75    pending 3/4
5     2m      80     75    firing       ⚠️ Warning: Pool used 80%
6     2m 30s  80     75    firing
7     3m      50     75    recover 1/4
8     3m 30s  50     75    recover 2/4
9     4m      50     75    recover 3/4
10    4m 30s  50     -     resolved     ✅ Resolved: Pool used · 4m
```

- `Resolved · 4m` là thời gian từ mẫu xấu đầu tiên (`since`, loop 2) tới lúc Resolved.
- Thời gian thực từ mẫu xấu đầu tới alert là `(N − 1) × every` = 90 s, không phải `for` = 2 m.

Timeline 2: spike ngắn hơn `for` bị bỏ **im lặng**, và đếm làm lại từ 1 sau khi có mẫu OK chen vào.

<!-- gen sim rule=t-pool values="50 80 80 50 80 80 80 80 80 50" interval=30 -->
```text
loop  t       value  band  state        messages
1     0s      50     -     ok
2     30s     80     75    pending 1/4
3     1m      80     75    pending 2/4
4     1m 30s  50     -     ok
5     2m      80     75    pending 1/4
6     2m 30s  80     75    pending 2/4
7     3m      80     75    pending 3/4
8     3m 30s  80     75    firing       ⚠️ Warning: Pool used 80%
9     4m      80     75    firing
10    4m 30s  50     75    recover 1/4
```

## 3. Đổi band

Khi alert đang firing mà band mẫu khác band đang báo:

```mermaid
flowchart TD
  S[mẫu xấu, band khác band đang báo] --> C{trùng ứng viên hiện tại?}
  C -- không --> R1[ứng viên = band này, cand_n = 1]
  C -- có --> R2[cand_n + 1]
  R1 --> T{cand_n ≥ N?}
  R2 --> T
  T -- chưa --> Z[giữ band cũ]
  T -- rồi --> K{xấu hơn band cũ?}
  K -- có --> U[band_up: gửi alert với severity mới]
  K -- không --> P{band_change}
  P -- up_only --> M[band_down: im lặng, chỉ ghi event]
  P -- improving --> I[gửi Improving]
  P -- both --> U
```

- Ứng viên phải giữ **N loop liên tiếp**; đổi ứng viên hoặc quay lại band cũ thì đếm lại.
- Sau `band_up`, nơi nhận = route(severity mới) hợp nhất với danh sách đã lưu; `notified_at` đặt lại (đồng hồ
  `repeat` tính lại).
- Rule `states`: mọi chuyển giữa hai state xấu khác nhau là `band_up`, không có band_down.

Timeline 3: 80 → 95 → 80 → hết, `band_change: up_only` (mặc định). Loop 9 gửi Critical; loop 13 band hạ về `75`
**không gửi gì**.

<!-- gen sim rule=t-pool values="50 80 80 80 80 95 95 95 95 80 80 80 80 80 50 50 50 50" interval=30 -->
```text
loop  t       value  band  state                 messages
1     0s      50     -     ok
2     30s     80     75    pending 1/4
3     1m      80     75    pending 2/4
4     1m 30s  80     75    pending 3/4
5     2m      80     75    firing                ⚠️ Warning: Pool used 80%
6     2m 30s  95     75    firing (band 90 1/4)
7     3m      95     75    firing (band 90 2/4)
8     3m 30s  95     75    firing (band 90 3/4)
9     4m      95     90    firing                🔥 Critical: Pool used 95%
10    4m 30s  80     90    firing (band 75 1/4)
11    5m      80     90    firing (band 75 2/4)
12    5m 30s  80     90    firing (band 75 3/4)
13    6m      80     75    firing
14    6m 30s  80     75    firing
15    7m      50     75    recover 1/4
16    7m 30s  50     75    recover 2/4
17    8m      50     75    recover 3/4
18    8m 30s  50     -     resolved              ✅ Resolved: Pool used · 8m
```

Timeline 4: cùng dữ liệu, `band_change: both`: loop 13 gửi lại Warning (như một alert mới của band `75`).

<!-- gen sim rule=t-pool values="50 80 80 80 80 95 95 95 95 80 80 80 80 80 50 50 50 50" interval=30 settings=band_change:both -->
```text
loop  t       value  band  state                 messages
1     0s      50     -     ok
2     30s     80     75    pending 1/4
3     1m      80     75    pending 2/4
4     1m 30s  80     75    pending 3/4
5     2m      80     75    firing                ⚠️ Warning: Pool used 80%
6     2m 30s  95     75    firing (band 90 1/4)
7     3m      95     75    firing (band 90 2/4)
8     3m 30s  95     75    firing (band 90 3/4)
9     4m      95     90    firing                🔥 Critical: Pool used 95%
10    4m 30s  80     90    firing (band 75 1/4)
11    5m      80     90    firing (band 75 2/4)
12    5m 30s  80     90    firing (band 75 3/4)
13    6m      80     75    firing                ⚠️ Warning: Pool used 80%
14    6m 30s  80     75    firing
15    7m      50     75    recover 1/4
16    7m 30s  50     75    recover 2/4
17    8m      50     75    recover 3/4
18    8m 30s  50     -     resolved              ✅ Resolved: Pool used · 8m
```

## 4. Hồi phục

- Mỗi mẫu OK: `rec_n + 1`. Đủ N → `Resolved` (kèm `Duration`).
- Mẫu xấu chen giữa: `rec_n = 0`, entry về `firing` bình thường, **không gửi gì**.
- Nếu entry chưa từng được báo (`announced` sai: baseline-quiet, bị silence/pause nuốt) thì Resolved **không
  gửi** và entry bị xoá.
- Resolved gửi tới đúng receiver đã nhận alert (lưu trong entry).

```mermaid
flowchart TD
  S[mẫu OK trong khi firing] --> C[rec_n + 1, ứng viên band reset]
  C --> D{rec_n ≥ N?}
  D -- chưa --> W[chờ]
  D -- rồi --> E{đã announced và không quiet?}
  E -- không --> G[xoá entry, im lặng]
  E -- có --> F{flapping.window_seconds > 0?}
  F -- không --> H[gửi Resolved, xoá entry]
  F -- có --> I[entry thành closed giữ window]
  I --> J{đang mute?}
  J -- không --> K[gửi Resolved]
  J -- có --> L[hoãn Resolved tới hết mute]
```

Timeline 5: OK 2 loop rồi xấu lại ở loop 8 (trước khi đủ N) ⇒ không Resolved, không alert mới.

<!-- gen sim rule=t-pool values="80 80 80 80 80 50 50 80 50 50 50 50" interval=30 -->
```text
loop  t       value  band  state        messages
1     0s      80     75    pending 1/4
2     30s     80     75    pending 2/4
3     1m      80     75    pending 3/4
4     1m 30s  80     75    firing       ⚠️ Warning: Pool used 80%
5     2m      80     75    firing
6     2m 30s  50     75    recover 1/4
7     3m      50     75    recover 2/4
8     3m 30s  80     75    firing
9     4m      50     75    recover 1/4
10    4m 30s  50     75    recover 2/4
11    5m      50     75    recover 3/4
12    5m 30s  50     -     resolved     ✅ Resolved: Pool used · 5m 30s
```

## 5. Flapping

Flapping = cùng series Resolved rồi xấu lại trong `flapping.window_seconds`. Khi có Resolved (và
`window_seconds > 0`), entry chuyển `closed` và được giữ `window_seconds`. Chỉ reopen sau một episode **ngắn**
(≤ `window_seconds`) mới tính vào `flaps`; nếu episode trước kéo dài hơn window thì đó là sự cố thật và bộ đếm về 0.

```mermaid
flowchart TD
  C[entry closed] --> B{mẫu xấu trong window?}
  B -- không, hết window --> X[xoá entry]
  B -- có --> R[reopen: flaps + 1, về pending]
  R --> N[đủ N mẫu thì firing]
  N --> M{đang mute?}
  M -- có --> Q[flap_muted im lặng]
  M -- không --> F{flaps ≥ max_reopens?}
  F -- có --> MU[gửi 1 tin Flap muted, mute mute_seconds]
  F -- không --> FL[gửi Flapping n reopens]
```

- Reopen thứ 1 tới `max_reopens − 1`: tin `Flapping 🔁 (n reopens in 10 min)` thay cho `alert`.
- Reopen thứ `max_reopens`: một tin `Flap muted ⏸ (muted for ...)`, sau đó **mute** `mute_seconds`: alert, band, nodata,
  reminder bị nuốt; Resolved bị **hoãn** tới hết mute (gửi một lần nếu lúc đó đã OK).
- Xấu lại sau khi hết window: reopen được tính lại từ 0 (alert thường).

Timeline 6 (`flap_max: 3`, `flap_mute: 150`; rule `t-flap` có N = 1 cho gọn): tin `Flapping` ở loop 3 và 5, `Flap muted` ở loop 7;
Resolved của loop 8 bị hoãn và gửi ở loop 12 khi hết mute.

<!-- gen sim rule=t-flap values="90 50 90 50 90 50 90 50 50 50 50 50 50 50" interval=30 settings=flap_window:600,flap_max:3,flap_mute:150 -->
```text
loop  t       value  band  state     messages
1     0s      90     80    firing    ⚠️ Warning: Pool used 90%
2     30s     50     -     resolved  ✅ Resolved: Pool used · 30s
3     1m      90     80    firing    Flapping 🔁 (1 reopens): Pool used
4     1m 30s  50     -     resolved  ✅ Resolved: Pool used · 30s
5     2m      90     80    firing    Flapping 🔁 (2 reopens): Pool used
6     2m 30s  50     -     resolved  ✅ Resolved: Pool used · 30s
7     3m      90     80    firing    Flapping ⏸ muted: Pool used
8     3m 30s  50     -     ok
9     4m      50     -     ok
10    4m 30s  50     -     ok
11    5m      50     -     ok
12    5m 30s  50     -     resolved  ✅ Resolved: Pool used · 30s
13    6m      50     -     ok
14    6m 30s  50     -     ok
```

## 6. Hysteresis

Rule `t-pool-h` (`hysteresis: 3`, levels 75/90). Band `75` chỉ rời khi giá trị < 72 (75 − 3); Resolved khi < 72.
Các giá trị 74, 73, 72 vẫn tính là band `75` (dính); 71 mới bắt đầu đếm hồi phục. Chiều đi lên không bị đệm.

<!-- gen sim rule=t-pool-h values="50 80 80 80 78 77 74 73 72 71 50 50 50" interval=30 -->
```text
loop  t       value  band  state        messages
1     0s      50     -     ok
2     30s     80     75    pending 1/2
3     1m      80     75    firing       ⚠️ Warning: Pool used 80%
4     1m 30s  80     75    firing
5     2m      78     75    firing
6     2m 30s  77     75    firing
7     3m      74     75    firing
8     3m 30s  73     75    firing
9     4m      72     75    firing
10    4m 30s  71     75    recover 1/2
11    5m      50     -     resolved     ✅ Resolved: Pool used · 4m 30s
12    5m 30s  50     -     ok
13    6m      50     -     ok
```

Với nhiều band, từng band rời theo ngưỡng riêng của nó: đang ở band `90` thì phải xuống dưới 87 mới hạ về `75`.

## 7. NoData

`No data` = datasource **trả lời OK nhưng không có series** cho entry đang firing.

- Không tính khi: group không có leader; fetch lỗi/timeout; query bị từ chối; group trong
  `failover_grace_loops` sau khi đổi leader (state giữ nguyên).
- Đếm `abs_n` mỗi loop vắng liên tiếp (mẫu có data thì reset). Đủ N: chuyển `nodata` + tin `No data ❓` kèm giá trị
  cuối. **Alert vẫn mở.**
- Đang pending mà vắng: bỏ entry im lặng.
- Trong `nodata`: data quay lại và còn xấu → về `firing`, không gửi; data quay lại và OK → đếm hồi phục như thường.
- Hết `expire` (mặc định 24h, `on_absent.expire`) mà vẫn vắng → **đóng im lặng** (event `nodata_closed` chỉ ghi DB,
  không tin). Sau đó series xuất hiện xấu lại = alert mới.

```mermaid
flowchart TD
  S[firing, mẫu vắng] --> A[abs_n + 1]
  A --> D{abs_n ≥ N?}
  D -- chưa --> W[chờ]
  D -- rồi --> M{on_absent}
  M -- nodata --> ND[state nodata, gửi No data]
  M -- resolve --> RS[gửi Resolved metric absent]
  ND --> E{vắng ≥ expire?}
  E -- có --> CL[đóng im lặng nodata_closed]
  E -- không, data về --> FB[firing hoặc đếm hồi phục, không tin]
```

Timeline 7: `t-exp` (`expire: 2m`): No data ở loop 3; hết 2 phút ở loop 7 thì đóng im lặng; ở loop 9 series trở lại
xấu ⇒ alert mới.

<!-- gen sim rule=t-exp values="90 90 - - - - - - 90" interval=30 -->
```text
loop  t       value  band  state                   messages
1     0s      90     80    firing                  ⚠️ Warning: Pool used 90%
2     30s     90     80    firing
3     1m      -      80    nodata                  ❓ No data: Pool used (last value 90 %)
4     1m 30s  -      80    nodata
5     2m      -      80    nodata
6     2m 30s  -      80    nodata
7     3m      -      -     nodata closed (silent)
8     3m 30s  -      -     ok
9     4m      90     80    firing                  ⚠️ Warning: Pool used 90%
```

Timeline 8: data quay lại trước khi hết expire ⇒ về `firing`, không tin mới (rule `t-pool` N = 4).

<!-- gen sim rule=t-pool values="80 80 80 80 80 - - - - - - 80 80 50 50 50 50" interval=30 -->
```text
loop  t       value  band  state        messages
1     0s      80     75    pending 1/4
2     30s     80     75    pending 2/4
3     1m      80     75    pending 3/4
4     1m 30s  80     75    firing       ⚠️ Warning: Pool used 80%
5     2m      80     75    firing
6     2m 30s  -      75    absent 1/4
7     3m      -      75    absent 2/4
8     3m 30s  -      75    absent 3/4
9     4m      -      75    nodata       ❓ No data: Pool used (last value 80 %)
10    4m 30s  -      75    nodata
11    5m      -      75    nodata
12    5m 30s  80     75    firing
13    6m      80     75    firing
14    6m 30s  50     75    recover 1/4
15    7m      50     75    recover 2/4
16    7m 30s  50     75    recover 3/4
17    8m      50     -     resolved     ✅ Resolved: Pool used · 8m
```

Cột `value` của dòng "No data" trong `simulate` hiển thị `80.0%`; tin thật dùng định dạng `80 %`
(xem [10 §5](10-notify.md#5-mẫu-tin-thật)).

`on_absent: resolve` (lint cảnh báo vì che exporter chết):

```yaml
# example: rule allow-warnings
rules:
  - id: t-gone
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {80: warning}
    unit: '%'
    for: 30s
    every: 30s
    on_absent: resolve
    notify: team
```

<!-- gen sim rule=t-gone values="90 90 - 90" interval=30 -->
```text
loop  t       value  band  state     messages
1     0s      90     80    firing    ⚠️ Warning: Pool used 90%
2     30s     90     80    firing
3     1m      -      -     resolved  ✅ Resolved: Pool used (series gone) · 1m
4     1m 30s  90     80    firing    Flapping 🔁 (1 reopens): Pool used
```

Series vắng 1 loop (N = 1) ⇒ Resolved "(series gone)"; loop sau xuất hiện lại trong window ⇒ coi là reopen
(`Flapping`).

## 8. Baseline và quiet

`startup.silence_existing` (mặc định bật). Lần đánh giá đầu tiên của mỗi cặp (rule, group) **khi bảng `baseline`
chưa có dòng** cho cặp đó:

- series đã xấu sẵn được tạo entry ở trạng thái `quiet`: đi qua pending → firing như thường nhưng **không gửi**
  (event `silenced` chỉ ghi DB);
- chỉ **leo thang** (band xấu hơn) mới báo, và tin đó là `alert` đầu tiên của episode;
- hồi phục của entry quiet không gửi Resolved (chưa ai biết nó).
- sau đó đánh dấu (rule, group) trong bảng `baseline`; series xấu **mới** sau này báo bình thường.

Chỉ đặt dấu khi truy vấn thành công ít nhất một lần (group chết lúc khởi động: chưa đặt dấu).

```mermaid
flowchart TD
  S["đánh giá (rule, group)"] --> B{có dòng baseline?}
  B -- có --> N[xử lý bình thường]
  B -- không --> Q{silence_existing?}
  Q -- tắt --> N
  Q -- bật --> E[series đã xấu: entry quiet, đặt dấu baseline]
  E --> U{leo thang band?}
  U -- có --> A[gửi alert đầu tiên, bỏ quiet]
  U -- không --> Z[im lặng, Resolved cũng im lặng]
```

Timeline 9 (`baseline=1`): đã 85% ngay từ loop 1; không có tin ở loop 4; leo thang lên 95 ở loop 9 được báo là Critical.

<!-- gen sim rule=t-pool values="85 85 85 85 85 95 95 95 95 95 50 50 50 50 50" interval=30 baseline=1 -->
```text
loop  t       value  band  state                 messages
1     0s      85     75    pending 1/4
2     30s     85     75    pending 2/4
3     1m      85     75    pending 3/4
4     1m 30s  85     75    firing
5     2m      85     75    firing
6     2m 30s  95     75    firing (band 90 1/4)
7     3m      95     75    firing (band 90 2/4)
8     3m 30s  95     75    firing (band 90 3/4)
9     4m      95     90    firing                🔥 Critical: Pool used 95%
10    4m 30s  95     90    firing
11    5m      50     90    recover 1/4
12    5m 30s  50     90    recover 2/4
13    6m      50     90    recover 3/4
14    6m 30s  50     -     resolved              ✅ Resolved: Pool used · 6m 30s
15    7m      50     -     ok
```

Timeline 10: cùng baseline nhưng hết xấu: không có tin nào cả, kể cả Resolved.

<!-- gen sim rule=t-pool values="85 85 85 85 85 50 50 50 50 50" interval=30 baseline=1 -->
```text
loop  t       value  band  state        messages
1     0s      85     75    pending 1/4
2     30s     85     75    pending 2/4
3     1m      85     75    pending 3/4
4     1m 30s  85     75    firing
5     2m      85     75    firing
6     2m 30s  50     75    recover 1/4
7     3m      50     75    recover 2/4
8     3m 30s  50     75    recover 3/4
9     4m      50     -     ok
10    4m 30s  50     -     ok
```

Quản lý dấu:

- Restart engine **giữ** dấu (DB) ⇒ không có chuyện restart làm im lặng sự cố mới.
- Xoá rule hoặc đổi `id` ⇒ dòng baseline bị dọn khi reload; thêm lại = lần đầu (điều kiện xấu sẵn bị ghi im lặng).
- Thêm group mới vào `datasources` ⇒ cặp (rule, group mới) là lần đầu.
- `state reset` (control `state_reset`) xoá entry và baseline (toàn bộ hoặc theo rule).

## 9. Inhibit và hold

`depends_on` + `match_on`: khi series cha cùng group và cùng giá trị `match_on` đang `pending|firing`, con bị hold.
Có hai mức:

| Cha | Hold | Tác dụng lên con |
|---|---|---|
| `firing` | `inhibited` | con **đóng băng**: không tạo entry mới, entry cũ giữ nguyên, không đếm, không tin |
| `pending` | `parent_pending` | con vẫn chạy, nhưng mẫu **vắng** bị bỏ qua (không đếm vắng, không nodata) |

Cha hết ⇒ con được đánh giá lại bình thường (còn xấu thì như mới bắt đầu).

Timeline 11: con (rule `t-flap`, N = 1) có giá trị xấu từ loop 1, nhưng cha firing trong loop 1-4 (`inhibited`) ⇒
con không bị tạo; cha hết ở loop 5 ⇒ con báo.

<!-- gen sim rule=t-flap values="90 90 90 90 90 90 90 90" interval=30 hold=1:inhibited,2:inhibited,3:inhibited,4:inhibited -->
```text
loop  t       value  band  state   messages
1     0s      90     -     ok
2     30s     90     -     ok
3     1m      90     -     ok
4     1m 30s  90     -     ok
5     2m      90     80    firing  ⚠️ Warning: Pool used 90%
6     2m 30s  90     80    firing
7     3m      90     80    firing
8     3m 30s  90     80    firing
```

Timeline 12: cha `pending` trong loop 4-6 (`parent_pending`) và series con vắng ⇒ không nodata (so sánh với
timeline 13, không có cha).

<!-- gen sim rule=t-flap values="90 90 90 - - - 90 90 90" interval=30 hold=4:parent_pending,5:parent_pending,6:parent_pending -->
```text
loop  t       value  band  state   messages
1     0s      90     80    firing  ⚠️ Warning: Pool used 90%
2     30s     90     80    firing
3     1m      90     80    firing
4     1m 30s  -      80    firing
5     2m      -      80    firing
6     2m 30s  -      80    firing
7     3m      90     80    firing
8     3m 30s  90     80    firing
9     4m      90     80    firing
```

Timeline 13: không có cha.

<!-- gen sim rule=t-flap values="90 90 90 - - - 90 90 90" interval=30 -->
```text
loop  t       value  band  state   messages
1     0s      90     80    firing  ⚠️ Warning: Pool used 90%
2     30s     90     80    firing
3     1m      90     80    firing
4     1m 30s  -      80    nodata  ❓ No data: Pool used (last value 90 %)
5     2m      -      80    nodata
6     2m 30s  -      80    nodata
7     3m      90     80    firing
8     3m 30s  90     80    firing
9     4m      90     80    firing
```

(Ở timeline 12-13 N = 1 nên "No data" xuất hiện ngay ở loop 4.)

## 10. Reminder (`repeat`)

`repeat > 0`: entry `firing`, đã `announced`, không `quiet`, không mute, cùng band, sau mỗi `repeat` kể từ
`notified_at` (lần gửi gần nhất của alert/band_up/reminder) ⇒ gửi `Reminder 🔔 (still alerting after ...)`.
`nodata` không nhắc.

<!-- gen sim rule=t-pool-rem values="85 85 85 85 85 85 85 85 85 85 85 50 50" interval=30 -->
```text
loop  t       value  band  state        messages
1     0s      85     80    pending 1/2
2     30s     85     80    firing       ⚠️ Warning: Pool used 85%
3     1m      85     80    firing
4     1m 30s  85     80    firing
5     2m      85     80    firing
6     2m 30s  85     80    firing       Reminder 🔔 (still alerting after 2m 30s): Pool used 85%
7     3m      85     80    firing
8     3m 30s  85     80    firing
9     4m      85     80    firing
10    4m 30s  85     80    firing       Reminder 🔔 (still alerting after 4m 30s): Pool used 85%
11    5m      85     80    firing
12    5m 30s  50     80    recover 1/2
13    6m      50     -     resolved     ✅ Resolved: Pool used · 6m
```

Alert ở loop 2; `repeat: 2m` tính từ lần gửi gần nhất ⇒ nhắc ở loop 6 và loop 10 (mỗi 4 loop = 2 phút). Resolved
vẫn gửi bình thường ở cuối.

## 11. Silence, pause (lớp engine)

Sau khi state machine ra event, engine áp dụng:

- **Silence** (bảng `silences`): regex trên `rule` (khớp toàn phần id) + regex đầy đủ trên labels (mọi label của series, kể cả label bị `hide_labels` ẩn; thêm `group`/`group_name` = tên datasource group) + chưa hết hạn ⇒ tin bị giữ, ghi event `silenced`,
  đếm `hits`. Áp dụng cho `alert, band_up, band_down, improving, nodata, reminder, flapping, flap_muted`.
  **Resolved không bị silence**, nhưng nếu alert đã bị nuốt thì entry `announced = false` ⇒ Resolved không gửi.
- **Pause** (`control pause`): giống silence cho mọi event (`muted by pause`); engine vẫn đánh giá và ghi state.
- Alert bị silence/pause nuốt được đánh dấu `swallowed`: khi silence hết hiệu lực (hoặc engine `resume`) mà series vẫn
  firing, engine gửi **đúng một** `alert` bình thường ở vòng đánh giá kế tiếp rồi đánh dấu đã báo (reminder/Resolved
  hoạt động lại). Chỉ báo khi series đang xấu thật ở vòng đó (không đang recovery/absent); nếu đã hồi phục khi mute kết thúc thì entry tự biến mất, không có alert và không có Resolved. Entry baseline-quiet (`silence_existing`) không thuộc nhóm này: vẫn chỉ báo khi xấu hơn.
- Trạng thái `pause` được lưu trong DB (`meta.paused`) nên sống sót qua restart engine.
- `msg.send_msg: false`: tin vẫn được render và đếm, nhưng không gửi.

## 12. Bảng quy tắc ngữ nghĩa

| # | Quy tắc | Mục |
|---|---|---|
| 1 | `N = max(1, ceil(for / every))`; một series = một entry, id = (rule, group, mọi label trừ `__name__` và nhãn replica), không chứa endpoint/value | §2 |
| 2 | Phân loại: levels → ngưỡng cao nhất đã đạt; states → khớp chính xác hoặc khoảng; không khớp/OK → không band; overrides thay levels cho series khớp đầu tiên | [05](05-viet-rule.md) |
| 3 | Hysteresis chỉ ảnh hưởng chiều đi xuống | §6 |
| 4 | Pending đếm mẫu xấu liên tiếp bất kể band; OK/vắng ⇒ xoá im lặng | §2 |
| 5 | Đổi band cần N loop liên tiếp; up ⇒ band_up; down theo `band_change` | §3 |
| 6 | Recovery N mẫu OK; mẫu xấu chen ⇒ reset | §4 |
| 7 | Vắng: nodata (alert mở) hoặc resolve; hết `expire` đóng im lặng | §7 |
| 8 | Group không leader / đang grace ⇒ không đánh giá | [09](09-nguon-du-lieu.md) |
| 9 | `depends_on`/`match_on` hold con | §9 |
| 10 | Flapping: reopen trong window, mute sau `max_reopens` | §5 |
| 11 | Baseline lần đầu (rule, group) | §8 |
| 12 | Silences | §11 |
| 13 | Reminder theo `repeat` | §10 |
| 14 | Receivers lưu trong entry; Resolved/NoData/Reminder dùng danh sách đã lưu | [05 §9](05-viet-rule.md#9-notify-contacts-runbook) |
