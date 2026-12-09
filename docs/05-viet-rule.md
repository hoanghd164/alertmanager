# 05 · Viết rule (v2)

Rule nằm trong `rules/*.yml` (hoặc file liệt kê ở `config_files`, hoặc `rules:` trong `main.yml`). Mỗi file:

```yaml
rules:
  - id: ...
    ...
```

(File chỉ chứa một list ở top-level cũng được.) Mỗi rule là **một query + cách phân loại giá trị + nơi gửi**.
Mọi ví dụ trong tài liệu này được test tự động (`tests/test_docs_examples.py`): load và lint không lỗi.

## 1. Bảng khoá

| Khoá | Bắt buộc | Mặc định | Ý nghĩa |
|---|---|---|---|
| `id` | có | | định danh ổn định, `[a-z0-9][a-z0-9-]{1,40}`; duy nhất trong project. State gắn với `id`, đổi `title` không mất state, **đổi `id` = rule mới** (state cũ bị xoá im lặng, baseline cũ bị dọn) |
| `title` | | `id` | tên hiện trong tin |
| `enable` | | `true` | `false` = engine bỏ qua; không lint notify cho rule tắt. Phải là boolean thật (`"no"`, `0` bị từ chối); `for`/`repeat`/`every` không nhận `true` và không quá 10 năm |
| `query` | có | | PromQL; mỗi series trả về là một entry |
| `when` | | `>=` | `>=`, `>`, `<`, `<=` (chỉ `levels`) |
| `levels` | một trong hai | | `{ngưỡng: severity}` |
| `unit` | **bắt buộc với levels** | | đơn vị hiện trong tin; `''` nếu không có |
| `hysteresis` | | `0` | đệm đi xuống, §4 |
| `states` | một trong hai | | `{giá trị: tên}` hoặc `http` |
| `bad` | với states | | state nào là xấu và mức severity |
| `for` | | `2m` (từ `rule_defaults`) | `N = max(1, ceil(for / every))` mẫu liên tiếp, §6 |
| `every` | | `30s` | chu kỳ đánh giá rule |
| `repeat` | | `0` | nhắc lại khi vẫn firing |
| `groups` | | `.*` | regex (khớp toàn phần) chọn datasource group |
| `on_absent` | | `{mode: nodata, expire: 24h}` | series biến mất: §8 |
| `depends_on` | | `[]` | id rule cha, §9 |
| `match_on` | | `[]` | label chung giữa cha và con |
| `notify` | có (hoặc từ defaults) | `''` | tên receiver/group, hoặc theo severity, §10 |
| `contacts` | | `[]` | người được nhắc trong tin |
| `runbook` | | `''` | link/hướng dẫn, in vào tin (trừ Resolved) |
| `message` | | tên state hoặc `value unit` | mẫu nội dung, §11 |
| `resolved_message` | | `Back to normal` | mẫu nội dung cho Resolved |
| `send_resolved` | | `true` | `false` = không gửi tin Resolved (alert vẫn đóng, vẫn ghi lịch sử). Dùng cho sự kiện một lần như failover. Web: công tắc **Gửi tin Resolved** trong form rule |
| `hide_labels` | | `[]` | label chỉ ẩn khỏi tin nhắn (không đổi định danh series, an toàn). `drop_labels` cũ vẫn đọc được nhưng chỉ còn là bí danh của key này, kèm cảnh báo lint |
| `show_labels` | | `[]` | label in thành **dòng riêng** của tin theo thứ tự khai báo, ví dụ `[path, cn]` cho `Path: /etc/...` và `Cn: *.x.tech`; series không có label đó thì bỏ qua; label đã in riêng không lặp lại ở dòng `Labels:` |
| `rename_labels` | | `{}` | đổi tên khoá trên dòng `Labels:` của tin nhắn (`{nhãn_cũ: nhãn_mới}`) |
| `overrides` | | | ngưỡng khác theo label, §5 (chỉ levels) |
| `band_change` | | `notify_band_change` | `up_only`/`improving`/`both` |
| `max_series` | | | giới hạn số series của rule trong mỗi vòng (cắt bớt, ghi `rule_capped`; series bị cắt không bị coi là biến mất); defaultable |

Khoá lạ: lint cảnh báo "unknown key (typo? it is ignored)". `levels` và `states` cùng lúc: lỗi.
Giá trị mặc định lấy từ `rule_defaults` của `main.yml` ([04](04-cau-hinh.md)).

Severity hợp lệ: `info`, `warning`, `error`, `critical`.

## 2. Rule `levels` (số, so với ngưỡng)

Series ở band = **ngưỡng cao nhất đã đạt**. Ví dụ `levels: {80: warning, 90: critical}`: giá trị 85 ở band `80`,
95 ở band `90`, 70 là OK.

```yaml
# example: rule
rules:
  - id: w-disk-used
    title: Disk used
    query: 100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})
    levels: {80: warning, 90: critical}
    unit: '%'
    for: 5m
    message: "Disk / on {{ labels.hostname }} is {{ value }}{{ unit }}"
```

`when: '<'` (hoặc `<=`) đảo chiều: **ngưỡng thấp hơn là nặng hơn**.

```yaml
# example: rule
rules:
  - id: w-free-gb
    title: Free space
    query: node_filesystem_avail_bytes{mountpoint="/data"} / 1e9
    when: '<'
    levels: {20: warning, 5: critical}
    unit: GB
    for: 5m
```

Quy tắc:

- Không đặt filter ngưỡng trong query (`... > 90`): series biến mất khi hết xấu nên Resolved không có giá trị,
  và "biến mất" lẫn với "mất data". Lint cảnh báo khi query kết thúc bằng `> số`. Hãy để `levels` làm việc đó.
- NaN/Inf bị bỏ ngay khi parse (không phải mẫu).
- Ngưỡng trùng nhau trong `levels`: lỗi. `levels` rỗng: lỗi.
- Mọi label (trừ `__name__` và nhãn replica `prometheus`, `prometheus_replica`, `__replica__`) nằm trong định danh series,
  kể cả `job` và `instance`. Muốn gộp nhiều series thành một alert thì gom ngay trong query (`max by (hostname) (...)`);
  muốn tin gọn thì dùng `hide_labels` (chỉ ẩn khỏi tin nhắn).

## 3. Rule `states` (giá trị rời rạc)

Dùng cho 0/1 (`up`, `ceph_osd_up`), mã HTTP, mã trạng thái. Khai `bad:` để nói state nào xấu; không có state
xấu thì lint báo lỗi (rule không bao giờ cảnh báo).

```yaml
# example: rule
rules:
  - id: w-osd-up
    title: OSD down
    query: ceph_osd_up
    states: {0: down, 1: up}
    bad: {0: critical}
    for: 1m
    message: "{{ labels.ceph_daemon }} is {{ state }}"
```

- `states: {giá trị: tên}`: khớp chính xác theo giá trị số.
- Key có thể là khoảng: `4xx` (400-499), hoặc `200-299`.
- `bad` là list (mọi phần tử mức `warning`) hoặc map `{giá trị|khoảng: severity}`.
- Khớp chính xác thắng khoảng. Giá trị không có trong `states`/`bad` = OK.
- `{{ state }}` trong message = tên state; khi `bad` có giá trị mà `states` không đặt tên thì tên = chính giá trị.
- Mọi lần đổi giữa hai state xấu khác nhau (ví dụ `503` → `404`) là leo thang (`band_up`, gửi tin).
  Không có khái niệm band_down cho `states`. Đổi sang state OK là hồi phục.

### `states: http`

Nạp sẵn toàn bộ mã HTTP chuẩn với tên (`Not Found`, `Service Unavailable`...). Bạn chỉ cần `bad`:

```yaml
# example: rule
rules:
  - id: w-http
    title: HTTP status
    query: probe_http_status_code
    states: http
    bad: [5xx, 404]
    for: 1m
    message: "{{ labels.target }}: {{ state }}"
```

Bổ sung/đổi tên: `states: {http: true, 418: teapot}`.

```yaml
# example: rule
rules:
  - id: w-http-custom
    title: HTTP status (custom)
    query: probe_http_status_code
    states: {http: true, 418: teapot}
    bad: {5xx: critical, 429: warning, 418: info}
    for: 1m
```

## 4. Hysteresis (chỉ `levels`)

`hysteresis: h` làm band "dính" khi đi xuống: đang ở band X thì giá trị phải xuống dưới `X − h` mới rời band
(với `<`/`<=` đối xứng). Resolved khi xuống dưới `ngưỡng thấp nhất − h`. Đi lên vẫn báo đúng từng mức.
Mặc định `0` = tắt. Khác flapping: flapping đếm reopen **sau** Resolved ([08](08-chong-spam.md)).

```yaml
# example: rule
rules:
  - id: w-pool-hyst
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {75: warning, 90: critical}
    unit: '%'
    hysteresis: 3
    for: 2m
```

Lint cảnh báo khi `hysteresis` ≥ khoảng cách nhỏ nhất giữa hai ngưỡng. Timeline minh hoạ ở
[07 §6](07-co-che-canh-bao.md#6-hysteresis).

## 5. Overrides: ngưỡng khác nhau theo label

`overrides` thay `levels` cho series có label khớp (regex, **khớp toàn phần**); override khớp đầu tiên thắng.
Label vắng được coi là chuỗi rỗng.

```yaml
# example: rule
rules:
  - id: w-pool-used
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {75: warning, 90: critical}
    unit: '%'
    for: 5m
    overrides:
      - match: {cluster: "ARCHIVE-.*"}
        levels: {90: warning, 97: critical}
      - match: {pool: "scratch"}
        levels: {95: critical}
        hysteresis: 1
```

- `levels` bỏ trống trong một override = dùng `levels` của rule; `hysteresis`/`unit` của override tuỳ chọn.
- Chỉ dùng với `levels`; kết hợp với `states` là lỗi.
- Lưu ý đã biết: khi series dùng override mà ngưỡng khác `levels` gốc, so sánh "leo thang hay giảm" giữa các
  band của override tính theo `levels` gốc nên có thể sai ([14 §7](14-van-hanh.md#7-hạn-chế-đã-biết-của-code-hiện-tại)).
  Band đầu tiên (alert) và Resolved không bị ảnh hưởng.

## 6. Thời gian: `for`, `every`, `repeat`

- `every`: rule được đánh giá mỗi `every` (không nhanh hơn `interval` của engine).
- `for`: engine quy đổi `N = max(1, ceil(for / every))` **mẫu liên tiếp**.
  - Mẫu xấu đầu tiên tạo entry `pending` với đếm = 1; đủ `N` mẫu liên tiếp thì `firing`.
  - Vì mẫu đầu tính là 1, thời gian thực từ mẫu xấu đầu tới khi gửi alert là `(N − 1) × every`, không phải `for`
    (ví dụ `for: 2m, every: 30s`: N = 4, gửi sau 90 s).
  - Đổi band khi đang pending **không** reset đếm; mẫu OK hoặc series vắng khi pending → bỏ entry im lặng.
  - Cùng `N` dùng cho hồi phục (N mẫu OK liên tiếp mới Resolved), cho đổi band khi đang firing, và cho đếm
    series vắng. Xem [07](07-co-che-canh-bao.md).
- `for: 0` → N = 1: báo ngay mẫu xấu đầu tiên.
- Lint cảnh báo khi `for` < `every` (báo sau 1 mẫu) hoặc `for` không chia hết `every` (làm tròn lên).
- `repeat`: khi `> 0`, entry firing đã gửi alert sẽ nhắc mỗi `repeat` kể từ `notified_at`; không nhắc khi
  quiet/mute/pending/nodata. Tin nhắc: `Reminder 🔔 (still alerting after ...)`.

```yaml
# example: rule
rules:
  - id: w-cpu
    title: CPU used
    query: 100 - avg by (hostname) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100
    levels: {85: warning, 95: critical}
    unit: '%'
    every: 1m
    for: 5m
    repeat: 6h
    groups: 'CEPH-.*'
```

`groups: 'CEPH-.*'` chỉ chạy rule trên group có tên khớp toàn phần regex. Lint cảnh báo nếu regex không khớp
group nào.

## 7. `on_absent`: series biến mất

Series "vắng" = datasource trả lời OK nhưng không có series (khác với lỗi fetch: lỗi fetch **không** tính).

| `on_absent` | Hành vi khi alert đang firing mà series vắng N mẫu liên tiếp |
|---|---|
| `nodata` (mặc định) | alert vẫn **mở**, state `nodata`, gửi tin `No data ❓` kèm giá trị cuối. Hết `expire` (mặc định 24h) mà chưa có data → **đóng im lặng** |
| `resolve` | gửi `Resolved ✅ ... (metric absent)`; lint cảnh báo vì che lỗi exporter chết |

Khai dạng ngắn `on_absent: resolve` hoặc dạng mapping `on_absent: {mode: nodata, expire: 2h}`. Data trở lại:
về `firing` (nếu còn xấu) hoặc đếm hồi phục (nếu OK); **không** gửi alert mới. Chi tiết và timeline:
[07 §7](07-co-che-canh-bao.md#7-nodata) và [16](16-flow-levels-states.md).

## 8. `depends_on` + `match_on`: chống spam khi node chết

Rule **cha** là một rule bình thường kiểm trạng thái target (ví dụ `up == 0`, `node_up`). Rule **con** khai
`depends_on: [id cha]` và `match_on: [label chung]`. Khi một series của cha **cùng group** và cùng giá trị
`match_on` đang `pending` hoặc `firing`:

- con ở `firing/pending/nodata`: **đóng băng** (không chuyển trạng thái, không đếm, không tin);
- con chưa có entry: không tạo entry (kể cả `pending`);
- chỉ cha `pending` (chưa firing): con vẫn đánh giá bình thường nhưng **bỏ qua mẫu vắng** (không đếm vắng/nodata).

Cha hết (OK/Resolved) hoặc cha ở `nodata`/`closed` (không còn pending/firing) → con đánh giá lại bình thường (còn xấu thì báo như mới). Rule cha được đánh giá trước
con trong cùng tick (thứ tự topo). `depends_on` nhận nhiều id; hold = cha nặng nhất.

```yaml
# example: rule
rules:
  - id: w-node-down
    title: Node down
    query: up{job="node"}
    states: {0: down, 1: up}
    bad: {0: critical}
    for: 1m
    notify: escalate
    hide_labels: [job, instance]
    message: "{{ labels.hostname }} is {{ state }}"
  - id: w-node-disk
    title: Disk used
    query: 100 * (1 - node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})
    levels: {80: warning, 90: critical}
    unit: '%'
    depends_on: [w-node-down]
    match_on: [hostname]
```

- `match_on` là các label **có mặt ở cả hai rule** (label bị `hide_labels` ẩn vẫn dùng để so khớp được). Thiếu `match_on`: một series cha giữ
  **mọi** series con cùng group (lint cảnh báo).
- Nếu series con thiếu một label của `match_on` thì không bị hold.
- Hold chỉ trong cùng datasource group.
- `depends_on` sai id, tự phụ thuộc, hoặc vòng: lỗi lint.

## 9. Notify, contacts, runbook

`notify` là tên **receiver hoặc group** trong `notify.yml` ([10](10-notify.md)). Có hai dạng
(dạng chuỗi là đích duy nhất của rule, không hợp nhất với `rule_defaults.notify`; export/import và web editor giữ
đúng dạng chuỗi khi lưu lại. Web editor giữ NGUYÊN các key khác của map gốc như `info`/`warning`/`error`, chỉ áp phần
`default`/`critical` người dùng chọn; bỏ trống cả hai thì key `notify` bị bỏ khỏi rule để kế thừa `rule_defaults.notify`):

```yaml
# example: rule
rules:
  - id: w-ceph-health
    title: Ceph health
    query: ceph_health_status
    states: {0: OK, 1: WARN, 2: ERR}
    bad: {1: warning, 2: critical}
    for: 2m
    notify: {default: ceph-team, critical: escalate}
    contacts: [hoanghd3, "@alice"]
    runbook: "https://wiki.example.com/runbooks/ceph-health"
    message: "Ceph cluster is {{ state }}"
    resolved_message: "Ceph cluster is back to HEALTH_OK"
```

- Chuỗi: mọi severity cùng nơi nhận.
- Mapping: khoá `default` và/hoặc từng severity (`warning`, `critical`...). Severity của **band hiện tại**
  quyết định nơi nhận: band_up lên `critical` được gửi tới `escalate`.
- Nơi nhận được **lưu vào entry** lúc alert/band_up; `Resolved`, `No data`, `Reminder` gửi tới đúng danh sách
  đã nhận trước đó (hợp nhất nếu band_up sang severity khác). Đổi `notify` trong config khi alert đang mở
  không đổi nơi nhận của alert đó.
- `contacts`: mỗi phần tử là `@handle` hoặc tên khai trong `contacts:` của `notify.yml` (in dạng
  `tên (@handle)`); tên lạ không phải `@...`: lint cảnh báo.
- `runbook`: in dòng `Runbook:` (không in ở Resolved). Có thể là chuỗi nhiều dòng (list sẽ nối bằng xuống dòng).

## 10. `message` và placeholder

`message` là mẫu cho nội dung dòng `Message:` của tin alert/band_up/improving/reminder/flapping.

| Placeholder | Giá trị |
|---|---|
| `{{ value }}` | giá trị mẫu (số nguyên in không có phần thập phân, còn lại tối đa 2 chữ số) |
| `{{ unit }}` | `unit` của rule |
| `{{ state }}` | tên state/band (rule `states`) |
| `{{ labels.<tên> }}` | label của series (kể cả label bị `hide_labels` ẩn); không có label = rỗng |
| `{{ rule }}` | `id` rule |
| `{{ group }}` | tên datasource group |

Placeholder lạ: ra chuỗi rỗng (lint cảnh báo). Lưu ý: bộ render có thay giá trị cho `title`, `severity`, `band`, `duration`, `flaps`; riêng `endpoint` hiện
ra rỗng — xem [14 §7](14-van-hanh.md#7-hạn-chế-đã-biết-của-code-hiện-tại).

Không khai `message`: dùng tên state, hoặc `<value> <unit>`. Tin `nodata`, `flap_muted` dùng câu cố định.
Mẫu thật: [10 §5](10-notify.md#5-mẫu-tin-thật).

## 11. `hide_labels`, `show_labels`, `rename_labels`, `max_series`

- `show_labels`: label in thành **dòng riêng** của tin (`Path: /etc/nginx/cert.pem`), sau dòng `Hostname:`/`Labels:`. Tên phải đúng bằng
  tên label của metric. Quy tắc dòng đầu: series có label host (`hostname`, `host`, `node`, `nodename`, `instance`, theo thứ tự đó) thì in
  `Hostname: <giá trị>` và **không** in `Labels:`; không có label host nào thì in `Labels:` liệt kê các label còn lại. Nếu chính label host
  được chọn làm dòng riêng (ví dụ `instance`) thì nó in ở dòng riêng (`Instance: ...`) thay cho `Hostname:`, và vẫn không in `Labels:`. Trên web, form rule có nút **Dò label** (Detect labels) dưới ô query: chạy query một lần trên Prometheus thật và liệt kê
  các label có thật thành chip để bấm chọn cho cả **Extra lines (show labels)** lẫn **Hide labels**, nên không gõ sai tên.
  Nút **Test query** hiện tối đa 10 series thật (series khớp một mức của rule xếp trước; nhiều group thì chọn group có series khớp mức trước, không có thì group đầu tiên có dữ liệu).
  **Bấm vào một nhãn** trong kết quả (ví dụ `cluster=BKK01-NVME-01`) để thêm điều kiện vào query: **Exclude** (`cluster!="..."`), **Only this** (`=`) hoặc **Exclude (regex)** (`!~`). Điều kiện được thêm vào MỌI metric trong query
  (`a - b` thành `a{...} - b{...}`), rồi query chạy lại ngay. Nhãn phải có ở metric gốc; nhãn do `label_join`/`label_replace` tạo ra thì không dùng được.
  Tab **Preview** bên phải form hiện nội dung tin sẽ nhận và cập nhật khi bạn sửa form. Form **tự dò label** (khoảng 1,5 giây sau khi query hoặc
  groups đổi, kể cả rule mới và sau Paste YAML) để preview bằng series thật; series đang khoẻ vẫn dùng nhãn thật + giá trị mẫu của mức cao nhất.
  Dò label / Preview / Send test hỏi lần lượt các group khớp `groups` cho tới khi gặp group có metric. Preview hiện **cùng lúc** tin Alert và tin
  Resolved của một mức; rule có nhiều mức thì bấm chip (ví dụ `warning >= 70`, `critical >= 90`) để chọn mức muốn xem. Khi query đang không trả về gì (ví dụ metric chỉ có lúc lỗi), giá trị ví dụ được lấy theo thứ tự:
  series mà query trả về trong 7 ngày qua, rồi series bất kỳ của cùng metric trong 7 ngày, cuối cùng là giá trị giả (`example-cluster`, giá trị lấy
  từ matcher `label="..."` trong query, host `test-host-01`). Dòng ghi chú trên preview nói rõ đang dùng nguồn nào. Chỉ để xem, không gửi, không lưu.
- `hide_labels`: label **chỉ ẩn khỏi tin nhắn** (dòng `Hostname:` / `Labels:`), ví dụ `[job, instance]`. Không đổi định danh series
  hay dữ liệu lưu trong DB nên sửa lúc nào cũng an toàn; `{{ labels.x }}` trong `message`/`title` vẫn dùng được cho label bị ẩn.
- Khoá cũ `drop_labels` đã **bỏ**: vẫn đọc được (kể cả `rule_defaults.drop_labels`) nhưng chỉ còn là bí danh của `hide_labels`, kèm cảnh báo lint.
  Nó không còn gộp series. Muốn gộp nhiều series thành một alert, gom trong query: `max by (hostname) (...)`.
- Định danh series = mọi label **trừ** `__name__` và nhãn replica Prometheus HA (`prometheus`, `prometheus_replica`, `__replica__`),
  để đổi leader giữa các replica không làm đổi `skey`. Nhiều series chỉ khác nhau ở các nhãn replica gộp thành một và giữ mẫu "tệ nhất"
  (levels `>=`: giá trị lớn nhất; `<`: nhỏ nhất). Với rule `states`, hiện giữ giá trị **lớn nhất**, có thể che state xấu ([14 §7](14-van-hanh.md#7-hạn-chế-đã-biết-của-code-hiện-tại)).
- `rename_labels` và `max_series` theo rule có tác dụng (xem bảng khoá ở trên).

## 12. `band_change`

Quyết định tin khi band của alert đang mở **giảm** (còn xấu, nhưng nhẹ hơn):

| Giá trị | Giảm band |
|---|---|
| `up_only` | im lặng (chỉ cập nhật band); chỉ báo leo thang |
| `improving` | gửi `Improving ⬇️ (was ≥ 90 → now ≥ 80)` |
| `both` | gửi như một alert mới của band mới |

Mặc định lấy từ `notify_band_change`. Timeline: [07 §3](07-co-che-canh-bao.md#3-đổi-band).

## 13. Lint kiểm gì

Lỗi (chặn nạp config): thiếu `id`/`query`; `id` sai định dạng hoặc trùng; `levels` rỗng/trùng ngưỡng; thiếu `unit`
ở rule levels; states không có state xấu; `notify` thiếu hoặc trỏ tên không tồn tại; `depends_on` sai/vòng;
regex `groups`/`overrides.match` sai; `when: !=` hoặc `==` (đã bỏ, dùng `states`); `notify` dạng mapping không có
`default` mà rule có severity chưa được khai;
`query` rỗng hoặc sai cấu trúc (ngoặc `()` `[]` `{}` / dấu nháy không đóng, danh sách nhãn sau `by`/`without`/`on`/
`ignoring`/`group_left`/`group_right` thiếu `)` hoặc thiếu dấu phẩy; chỉ kiểm cấu trúc, không phải parser PromQL, báo
vị trí ký tự đầu tiên bị lỗi); `message`/`resolved_message` có `{{ ... }}` không cân (thiếu `}}`, `}}` thừa, đóng bằng
một `}`; dấu `{` `}` đơn lẻ như JSON thì không lỗi). Các lỗi này cũng chặn ghi rule (change refused).

Cảnh báo: khoá lạ; khoá `drop_labels` đã bỏ (chỉ còn ẩn nhãn); query kết thúc bằng filter ngưỡng; `on_absent: resolve`; `for`/`every` không khớp; `every`
< `interval`; `hysteresis` ≥ khoảng cách ngưỡng; `depends_on` không có `match_on`; placeholder lạ; contact lạ;
`groups` không khớp group nào; cha của `depends_on` bị tắt hoặc `groups` không giao nhau với con; thứ tự severity ngược
với ngưỡng (vd `when: <` với `20: critical, 10: warning`).

## 14. Kiểm rule bằng CLI và web

| Cần | Lệnh / trang web |
|---|---|
| lint project hoặc một file rule | `alm rule lint [FILE]` (exit 0 sạch, 1 cảnh báo, 2 lỗi) · Rules → tab Lint |
| xem một rule và state hiện tại | `alm rule show ID`, `alm rule list`, `alm rule find TEXT` |
| chạy query một lần trên Prometheus thật (không đổi state, không gửi) | `alm rule test ID [--group G] [--all]` · Rules → *Test query* |
| xem timeline với giá trị giả, không cần Prometheus | `alm rule simulate ID --values "60, 76x4, -x4, 60x4"` · Rules → tab Simulate · Test lab |
| thử `depends_on` cha → con | `alm sim FILE.yml` · Test lab → Scenario |

`simulate` chạy đúng `statemachine.step()` của engine; cú pháp `--values` (`NxK`, `-` = vắng, `DOWN`) và đầu ra mẫu: [17 §5](17-cli-alm.md#5-rule).
