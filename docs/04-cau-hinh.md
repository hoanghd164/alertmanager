# 04 · Tham chiếu `main.yml`

`config/<project>/main.yml` có ba khoá top-level; khoá khác bị lint cảnh báo.

| Khoá | Nội dung |
|---|---|
| `default:` | mọi setting (bảng ở §2). **Mọi khoá đều có mặc định**; chỉ khai cái cần đổi |
| `datasources:` | group Prometheus + canary (§4) |
| `rules:` | (tuỳ chọn) rule viết thẳng trong `main.yml`, nạp trước các file |

Khoá lạ trong `default:` bị lint cảnh báo "unknown setting ... it is ignored". Sai kiểu/giá trị
(`interval: 30s`, `notify_band_change: sometimes`...) là **lỗi** và engine không nạp.
Section dạng mapping để trống/null (`database:`, `msg:`...) là lỗi "default.<section> must be a mapping"; khoá scalar
để null thì giữ giá trị mặc định. `nan`/`inf` không được chấp nhận ở bất kỳ số nào.

## 1. Kiểu giá trị

- **duration**: `30s`, `2m`, `6h`, `1d`, `1w`; số trần = giây; `0`, `off`, `none`, `never`, `false`, rỗng = 0.
- Chỗ nào ghi "number" thì phải là số (không nhận `30s`): `interval`, các `*_seconds`, `max_mb`...
- Merge: giá trị bạn khai được **gộp sâu** vào mặc định (khai `flapping: {mute_seconds: 60}` giữ nguyên hai
  khoá còn lại). Riêng list (`config_files`, `schedules`, `hide_labels`) thay thế nguyên list.

## 2. Bảng setting (`default:`)

Cột "Nóng": **có** = engine áp dụng khi hot reload (đổi file là xong, ≤ một tick); **restart** = chỉ đọc lúc
khởi động engine.

### Vòng lặp và khởi động

| Khoá | Mặc định | Ý nghĩa | Nóng |
|---|---|---|---|
| `interval` | `30` | tick tối thiểu của engine (giây, number ≥ 1). Rule có `every` nhỏ hơn `interval` vẫn chỉ chạy mỗi `interval` | có |
| `timeline_keep` | `7d` | giữ **timeline** (từng bước, cả lần chưa đủ `for`) của alert thêm bao lâu sau khi resolve; `0` = xoá ngay (trong vòng 1 phút), tối đa `90d`. Alert đang mở không bao giờ bị xoá. [11](11-giao-dien-web.md) | có |
| `startup.silence_existing` | `true` | lần đánh giá đầu tiên của (rule, group): series đã xấu sẵn được ghi nhận im lặng (quiet), chỉ leo thang mới báo. [07 §8](07-co-che-canh-bao.md#8-baseline-và-quiet) | có |
| `notify_band_change` | `up_only` | band đổi khi alert đang mở: `up_only` (chỉ báo leo thang), `improving` (leo thang + tin "Improving" khi giảm), `both` (giảm cũng báo như alert). Rule ghi đè bằng `band_change` | có |

### Chống spam

| Khoá | Mặc định | Ý nghĩa | Nóng |
|---|---|---|---|
| `flapping.window_seconds` | `600` | sau Resolved, entry giữ dạng `closed` trong khoảng này; xấu lại trong khoảng = reopen (đếm `flaps`). `0` = tắt hẳn phát hiện flapping | có |
| `flapping.max_reopens` | `3` | số reopen để chuyển sang mute | có |
| `flapping.mute_seconds` | `1800` | thời gian mute sau khi đạt `max_reopens` | có |
| `digest.threshold` | `5` | một vòng có **nhiều hơn** số này tin cùng (rule, loại, severity, nơi nhận) thì gộp thành 1 tin | có |
| `digest.max_items` | `20` | số dòng tối đa trong tin digest (phần dư ghi "… and N more") | có |

### Gửi tin

| Khoá | Mặc định | Ý nghĩa | Nóng |
|---|---|---|---|
| `query_api.enable` | `false` | cho phép client có token chạy PromQL chỉ-đọc qua `/api/ext/*` (xem [11 §9](11-giao-dien-web.md)); tắt = mọi token bị từ chối | có |
| `query_api.debug_enable` | `false` | cho phép token phạm vi `debug` đọc log, alert, trạng thái, DB của alm qua `/api/ext/debug/*` (xem [11 §9.1](11-giao-dien-web.md)); chỉ có tác dụng khi `query_api.enable` bật | có |
| `query_api.rate_per_min` | `60` | số request/phút/token; `0` = không giới hạn | có |
| `msg.send_msg` | `true` | công tắc tổng cho **cảnh báo**; `false` = vẫn render, ghi nhận, **không gửi**. Tin `[TEST]` (CLI `notify test`, nút Send test) vẫn gửi thật | có |
| `msg.show_group` | `true` | `false` = tin cảnh báo không có dòng `Datasource_group:`. Chỉ đổi nội dung tin, không đổi routing hay bộ lọc `groups` của rule | có |
| `msg.form_msg` | `markdown` | `markdown` (khối ```` ``` ````), `html` (`<pre>` + escape), `text` (không parse_mode) | có |
| `msg.queue_max_size` | `1000` | hàng đợi đầy thì **loại tin ưu tiên thấp cũ nhất** (reminder, improving, flapping, info) để lấy chỗ; tin mới chỉ bị **bỏ** (đếm `dropped`) khi chính nó ưu tiên thấp hoặc không còn gì để loại (xem [08 §6](08-chong-spam.md)) | có |
| `msg.queue_max_age_seconds` | `900` | tin nằm trong queue quá lâu thì bị bỏ khi tới lượt (đếm `dropped`) | có |
| `msg.telegram_workers` | `8` | số luồng gửi | **restart** |
| `msg.per_chat_rate` | `20` | tin/phút/chat (token bucket, dung lượng burst = `min(giá trị này, 10)`, tối thiểu 1). Phải ≥ 0.01, không tắt được | có |
| `telegram_proxies.enable` | `false` | dùng proxy cho receiver có `proxy: default` | có |
| `telegram_proxies.ipaddr` / `.port` | `x` / `3128` | proxy HTTP `http://ipaddr:port` | có |
| `telegram_api_base` | `https://api.telegram.org` | base URL Bot API (test trỏ vào server giả) | có |
| `datasource_notify` | `''` | tên receiver/group nhận tin "Datasource switched/down"; rỗng = không gửi | có |
| `healthcheck.enable` | `true` | gửi tin "Health Check" theo lịch | có |
| `healthcheck.schedules` | `["08:00", "23:00"]` | giờ `HH:MM` theo **giờ máy chủ**; mỗi mốc gửi tối đa một lần/ngày (khoá `hc:HH:MM` trong `meta`) | có |
| `healthcheck.notify` | `''` | nơi nhận; rỗng thì dùng `datasource_notify`; cả hai rỗng = không gửi | có |

### Nguồn dữ liệu: `datasource_policy`

Chi tiết và đánh đổi từng núm: [09 §6](09-nguon-du-lieu.md#6-bảng-policy). **Cả khối được hot reload**
(`DatasourceManager.update_groups(settings=...)`: dựng lại policy và session HTTP; giá trị lỗi thì giữ cấu hình cũ, không cần restart).

| Khoá | Mặc định | Ý nghĩa |
|---|---|---|
| `timeout_seconds` | `5` | timeout HTTP mỗi request (connect = min(3, giá trị)) |
| `max_workers` | `16` | kích thước thread pool cho fetch + probe |
| `probe_interval` | `15s` | chu kỳ probe sức khoẻ mỗi endpoint (duration) |
| `promote_after` | `3` | số probe tốt liên tiếp để ứng viên được thay leader |
| `promote_min_seconds` | `120` | ... và đã tốt liên tục tối thiểu từng này giây |
| `unhealthy_after` | `2` | số probe lỗi liên tiếp → endpoint `down` |
| `nodata_after` | `2` | số probe liên tiếp "up nhưng canary rỗng" → leader bị coi `nodata` |
| `latency_ratio` | `2.0` | leader "chậm" khi ewma latency > ratio × ứng viên tốt nhất |
| `latency_min_diff_ms` | `200` | ... và chậm hơn tối thiểu từng này ms |
| `latency_for` | `5m` | ... liên tục tối thiểu thời gian này mới đổi vì latency |
| `min_active_seconds` | `600` | giữ leader tối thiểu từng này giây trước khi đổi vì lý do mềm (priority/flapping/latency) |
| `failover_grace_loops` | `2` | số tick sau khi đổi leader mà group không được đánh giá |
| `max_series` | `200000` | trần series mỗi query (vượt: cắt + đánh dấu `truncated`) |
| `proxies` | `{enable: false}` | proxy cho query Prometheus: `{enable: true, ipaddr: x, port: 3128}` hoặc `{enable: true, http: URL, https: URL}` |

Núm "ẩn": `Policy.from_settings` (và engine, với `targets_refresh`) còn đọc các khoá sau nếu bạn khai trong `datasource_policy`
(đã kiểm với `flap_*`, `ewma_alpha`, `targets_ttl`: load + lint không báo, `Policy` nhận giá trị), nhưng chúng không nằm trong
`default_settings()`:

| Khoá | Mặc định | Ý nghĩa |
|---|---|---|
| `flap_window` | `20` | số probe giữ lại để tính tỉ lệ lỗi |
| `flap_min_samples` | `10` | cần tối thiểu từng này mẫu mới kết luận endpoint "flapping" |
| `flap_error_rate` | `0.3` | tỉ lệ lỗi trong cửa sổ để coi là flapping |
| `ewma_alpha` | `0.3` | hệ số làm mượt latency |
| `targets_ttl` | `60s` | cache `/api/v1/targets` trong `DatasourceManager` |
| `targets_refresh` | `300` (giây/duration) | **engine** đọc khoá này: mỗi chừng ấy engine lưu `/api/v1/targets` của leader từng group vào bảng `targets_cache` (cho CLI/web); `0` = tắt. Không validate, không nằm trong `default_settings()` |

### Log, DB, rule

| Khoá | Mặc định | Ý nghĩa | Nóng |
|---|---|---|---|
| `logging.dir` | `log` | thư mục log (tương đối so với `ALM_HOME`) | restart |
| `logging.level` | `info` | ngưỡng tối thiểu: ghi mức này **và mọi mức cao hơn** (`debug` < `info` < `warning` < `error` < `critical`). Bị `levels` ghi đè khi `levels` không rỗng | restart |
| `logging.levels` | `[]` | danh sách `debug`/`info`/`warning`/`error`/`critical` (không phân biệt hoa thường): ghi **đúng các loại đã chọn**, ví dụ `[info, error]` bỏ warning. Rỗng = dùng ngưỡng `level`. Trên web (Settings → Logging) là các chip chọn nhiều + nút **All** | restart |
| `logging.rotate` | `size` | `size`, `daily` hoặc `none` (không xoay) | restart |
| `logging.max_mb` | `10` | dung lượng mỗi file log trước khi xoay | restart |
| `logging.backups` | `7` | số file log giữ lại | restart |
| `logging.console` | `true` | ghi thêm ra stderr | restart |
| `database.path` | `db/<project>.sqlite` | đường dẫn DB; `<project>` được thay bằng tên project; tương đối so với `ALM_HOME` | restart |
| `config_files` | `[]` | file rule (tương đối thư mục project, cho phép `../shared/x.yml`); rỗng = mọi `rules/*.yml` | có |
| `rule_defaults` | xem dưới | giá trị rule thừa hưởng khi không tự khai | có |

Kiểm tra bổ sung (vòng review 1): hai project cùng trỏ một `database.path` là **lỗi** (`config check`); khoá lạ trong các
mục lồng (`flapping`, `datasource_policy`, `msg`, ...) chỉ **cảnh báo**; `telegram_proxies.enable: true` mà `ipaddr` còn là `x`
là lỗi; `datasource_policy.proxies.enable` phải là boolean thật; `hysteresis` (cả trong `overrides`) phải ≥ 0 và ≤ 1e15;
`repeat` nhỏ hơn `every` hoặc `interval` thì cảnh báo (nhắc tối đa một lần mỗi vòng). Sửa `database.path`, `logging.*`,
`msg.telegram_workers` qua web/CLI sẽ kèm cảnh báo "restart required". `type` của channel không phân biệt hoa thường
(`Telegram` = `telegram`). `projects.yml` rỗng/hỏng: ghi bị từ chối (không tự đặt mọi project về disabled); project tạm
thời mất `main.yml` không bị xoá khỏi registry khi lưu. Thời lượng dưới 1 giây (`0.5s`) được làm tròn lên 1s.

### `rule_defaults`

Các khoá được phép đặt mặc định: `for`, `repeat`, `every`, `groups`, `on_absent`, `notify`, `contacts`,
`runbook`, `hide_labels` (và `drop_labels` cũ, chỉ còn là bí danh của `hide_labels`), `show_labels`, `rename_labels`, `band_change`, `max_series`, `hysteresis`, `message`,
`resolved_message`. Khoá khác trong `rule_defaults` bị lint cảnh báo.

| Khoá | Mặc định | Ghi chú |
|---|---|---|
| `for` | `2m` | rule không khai `for` sẽ có `for: 2m`, **không phải 0** |
| `every` | `30s` | chu kỳ đánh giá |
| `repeat` | `0` | tắt nhắc lại |
| `notify` | `''` | rule bật mà không có notify (kể cả mặc định) là **lỗi lint** |
| `contacts` | `[]` | |
| `groups` | `.*` | regex khớp toàn phần tên group |
| `hide_labels` | `[]` | label **chỉ ẩn khỏi tin nhắn** (ví dụ `job`), không đổi định danh series nên sửa lúc nào cũng an toàn; `{{ labels.x }}` trong message/title vẫn dùng được cho label bị ẩn. Muốn tin gọn thì dùng key này. Thêm tên `datasource_group` (không phân biệt hoa thường) để ẩn dòng `Datasource_group:` của riêng rule đó (dòng này không phải label; muốn ẩn cho mọi rule thì tắt `msg.show_group`) |
| `drop_labels` | (đã bỏ) | khoá cũ vẫn đọc được nhưng chỉ còn là bí danh của `hide_labels` (kèm cảnh báo lint); không còn đổi định danh hay gộp series. Mặc định cũ `[job, instance, ...]` đã bỏ: giờ `job`/`instance` nằm trong định danh series |
| `on_absent` | `{mode: nodata, expire: 24h}` | rule khai `on_absent: resolve` hay `{expire: 2h}`; `expire` bỏ trống thì lấy từ đây |

`notify` trong `rule_defaults` có thể là một tên hoặc `{default: ..., critical: ...}`. Rule tự khai
`notify` dạng mapping thì toàn bộ mapping của `rule_defaults.notify` được gộp vào, khoá của rule thắng
(thiếu `default` thì lấy `default` từ defaults). Rule khai `notify` là một tên (chuỗi) thì đó là đích duy nhất của rule,
**không** gộp map của defaults (critical cũng đi vào tên đó). `every: 0`/`"0"`/`off` là lỗi như nhau (không có "tắt").

## 3. Ví dụ `main.yml` đầy đủ

```yaml
# example: main
default:
  interval: 30
  startup: {silence_existing: true}
  notify_band_change: up_only
  flapping: {window_seconds: 600, max_reopens: 3, mute_seconds: 1800}
  digest: {threshold: 5, max_items: 20}
  msg:
    send_msg: true
    form_msg: markdown
    queue_max_size: 1000
    queue_max_age_seconds: 900
    telegram_workers: 8
    per_chat_rate: 20
  telegram_proxies: {enable: false}
  datasource_policy:
    timeout_seconds: 5
    probe_interval: 15s
    promote_after: 3
    max_series: 200000
  datasource_notify: platform-ops
  healthcheck: {enable: true, schedules: ["08:00", "23:00"], notify: platform-ops}
  logging: {dir: log, level: info, rotate: size, max_mb: 10, backups: 7}
  database: {path: "db/<project>.sqlite"}
  rule_defaults:
    for: 2m
    every: 30s
    notify: team
    contacts: [hoanghd3]
    on_absent: {mode: nodata, expire: 24h}
datasources:
  prometheus:
    CEPH-HCM01: ["10.0.0.1:9095", "10.0.0.2:9095", "10.0.0.3:9095"]
    CEPH-HAN01: ["10.0.1.1:9095"]
  canary:
    CEPH-HCM01: ['count(ceph_health_status)']
```

## 4. `datasources:`

```yaml
# example: main
datasources:
  prometheus:
    CEPH-HCM01:
      - "10.0.0.1:9095"                                  # dạng ngắn
      - endpoint: "10.0.0.2:9095"                        # dạng đầy đủ
        priority: 10                                     # số lớn hơn = ưu tiên hơn (mặc định 0)
        note: "replica ở rack B"
        maintenance_until: "2099-01-01T00:00:00"         # bỏ qua endpoint này tới thời điểm đó (giờ máy chủ)
      - {endpoint: "10.0.0.3:9095", maintenance: true}   # bảo trì không hạn
    WEB-HCM01: ["https://prom.example.com"]              # có scheme thì dùng nguyên, không thì thêm http://
  canary:
    CEPH-HCM01: ['count(ceph_health_status)']            # mỗi query phải trả >= 1 series
```

| Khoá | Ý nghĩa |
|---|---|
| `prometheus.<group>` | list endpoint. Tên group là chuỗi tuỳ ý; rule chọn group bằng regex `groups` |
| `endpoint` (hoặc `addr`/`url`) | `host:port` hoặc URL đầy đủ; không được chứa khoảng trắng; không trùng trong cùng group |
| `priority` | mặc định 0; endpoint ưu tiên cao hơn, đủ điều kiện và đã "promote" sẽ giành leader (kể cả khi leader hiện tại khoẻ) |
| `note` | ghi chú hiển thị |
| `maintenance_until` | ISO `YYYY-MM-DDTHH:MM:SS` (giờ máy chủ) hoặc số epoch; hết hạn tự quay lại |
| `maintenance: true` | bảo trì không hạn (tương đương `maintenance_until` năm 9999) |
| `canary.<group>` | list query; endpoint chỉ "có data" khi **mọi** canary trả ≥ 1 series. Không khai = không kiểm data |

Vị trí cũ `default.datasources` vẫn được đọc nếu top-level `datasources:` vắng.

Hot reload với datasources: group/endpoint thêm hoặc xoá có hiệu lực không cần restart; trạng thái của
endpoint không đổi được giữ; endpoint bị xoá thì bỏ quên. Entry của group bị xoá khỏi config bị **xoá im
lặng** (không resolved).

## 5. Lỗi config thường gặp

| Thông báo | Nguyên nhân |
|---|---|
| `default.interval must be a finite number (got '30s')` | `interval` là number, không nhận duration |
| `default.logging.rotate must be one of size, daily, none` | giá trị khác `size`/`daily`/`none` (code hiện chấp nhận cả `daily`) |
| `default.logging.levels must be a list of debug\|info\|warning\|error\|critical` | `levels` không phải danh sách, hoặc có tên không hợp lệ |
| `rule 'x': no notify target` | rule bật mà thiếu `notify` và `rule_defaults.notify` rỗng |
| `notify default 'x' is not a receiver or group in notify.yml` | tên sai chính tả |
| `datasource_notify 'x' is not a receiver or group` | như trên, cho `datasource_notify` / `healthcheck.notify` |
| `a `levels` rule needs `unit`` | thiếu `unit` (dùng `unit: ''` nếu không có đơn vị) |
| `unknown setting default.xxx (typo? it is ignored)` | cảnh báo, không chặn |

### Ghi file qua CLI/web (writer)

Writer (`rule set/edit/rm`, `config set`, web editor) dùng ruamel round-trip và **giữ nguyên**: comment, thứ tự key,
kiểu EOL (CRLF hay LF), BOM, độ thụt của mapping/sequence (lấy mẫu từ chính file: 2 hay 4 space, `- id:` ở offset 0
hay 2), dòng `---` đầu file, `...` cuối file, có/không có newline cuối. Một thay đổi 1 key chỉ làm khác đúng dòng đó.
`delete_rule` xoá luôn comment tiêu đề của rule bị xoá, comment tiêu đề của rule kế tiếp ở lại với rule kế tiếp;
danh sách endpoint/override được ghép theo định danh (`endpoint`/`id`/`match`/giá trị) nên comment đi theo đúng item.
Merge key (`<<: *base` kèm key tường minh ghi đè) hợp lệ, không bị báo duplicate key; duplicate chỉ tính giữa các key
tường minh của cùng một mapping.

Giữ thêm (vòng 4): comment/directive `%YAML`/`--- # c` phía trên `---`, `... # c` cuối file, file list trần có dấu `-` ở cột 0,
EOL theo đa số dòng khi file lẫn LF/CRLF (chuẩn hoá về EOL đa số). File symlink được ghi QUA link (link giữ nguyên, file đích
được cập nhật, backup/rollback theo đường dẫn thật). Xoá rule luôn kiểm tra lại: nếu rule vẫn còn sau khi xoá thì báo lỗi và
không ghi gì; xoá bằng text mà kết quả không parse được hoặc không bỏ đúng rule đó thì tự chuyển sang xoá theo cấu trúc.
Làm rỗng một list (`depends_on: []`, group endpoint) bỏ luôn comment gắn với list cũ để không sinh YAML hỏng.
`update_datasources` giữ key lạ của endpoint (ví dụ `weight: 5`) và `canary: {G1: []}` tường minh.

Rule dạng `<<: *base`: nếu dict mới thiếu một key chỉ có nhờ merge và key đó tuỳ chọn (ví dụ `for`, `repeat`), writer ghi
override `key:` (null) vào rule, nên rule quay về `rule_defaults` / mặc định built-in; với key bắt buộc (`id`, `query`, `levels`,
`states`, `bad`, `unit`) giá trị kế thừa được giữ và kết quả ghi có cảnh báo `key X is inherited through <<`. Dict mới có key
tường minh trùng giá trị base vẫn được ghi lại. Comment đứng sau rule cuối của file được giữ cùng rule đó khi thêm rule mới
(không bị đẩy xuống sau rule mới). Khi `main.yml` không parse được, `rule enable/disable/set` quét thẳng `rules/*.yml`; id trùng
ở nhiều file hoặc không có thì từ chối với thông báo rõ. File thụt lề lẫn lộn (nhiều kiểu trong một file) bị thụt lại theo kiểu
phổ biến nhất cho phần bị ghi lại (chưa tách riêng từng rule, giới hạn còn lại của ruamel round-trip);
dòng EOL thiểu số bị đổi theo EOL đa số. Anchor không còn được tham chiếu bị mất, khoảng trắng cuối dòng bị xoá ở phần file bị ghi lại,
file có nhiều document YAML không được hỗ trợ. File backup trong `.backup/` (thư mục 0700) là bản sao nguyên byte;
backup của `notify.yml` hoặc file không có quyền group/other luôn là 0600.

`datasource_policy.groups.<group>.*` (override theo group) được kiểm tra bằng đúng validator của khoá toàn cục
(kiểu, khoảng, hữu hạn): giá trị sai bị từ chối khi load/ghi.

Khi hot reload gặp lỗi, engine giữ config cũ và ghi event `config_error` (xem [14](14-van-hanh.md)).
