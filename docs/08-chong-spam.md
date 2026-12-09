# 08 · Chống spam

Các lớp chống spam, theo thứ tự một mẫu đi qua. Mỗi lớp nói rõ **nó nuốt cái gì** và **cái giá**.

| Lớp | Nuốt gì | Giá phải trả | Chỉnh ở |
|---|---|---|---|
| `for` (N mẫu liên tiếp) | spike ngắn hơn `(N − 1) × every` | alert chậm `(N − 1) × every` | rule `for`, `every` |
| hysteresis | dao động quanh ngưỡng khi đi xuống | band hạ/Resolved chậm | rule `hysteresis` |
| `band_change: up_only` | tin khi band giảm | không biết mức đã giảm | `notify_band_change`, rule `band_change` |
| flapping | reopen liên tục | tin Resolved bị hoãn khi mute | `flapping.*` |
| hold (`depends_on`) | tin của rule con khi cha đang xấu | con không báo trong lúc cha firing | rule `depends_on` |
| baseline | series đã xấu lúc engine bắt đầu | sự cố có sẵn không được báo | `startup.silence_existing` |
| digest | N tin cùng loại trong một vòng | mất chi tiết từng tin (có liệt kê) | `digest.*` |
| silence / pause | mọi tin khớp | alert bị nuốt không gửi lại khi hết silence | bảng `silences`, `control pause` |
| nodata expire | tin cho series mất vĩnh viễn | không có tin "đóng" | rule `on_absent.expire` |
| grace / group down | đánh giá rule khi datasource bất ổn | tin trễ | `failover_grace_loops` |
| pacing theo chat | burst tin vào một chat | tin có thể nằm trong queue | `msg.per_chat_rate` |
| TTL + trần queue | tin quá cũ / hàng đợi tràn | **mất tin** | `msg.queue_max_*` |

Lưu ý: với `up_only`, khi band hạ xuống engine chỉ ghi nhận im lặng; **tin nhắc lại (`repeat`) sau đó nêu band hiện tại** (thấp hơn mức đã báo lúc đầu), nên alert báo `critical` rồi reminder ghi `warning` là đúng thiết kế (phản ánh mức hiện tại, không phải lỗi).

## 1. Gộp tin (digest)

Cuối mỗi tick, `Notifier.flush()` nhóm các tin theo khoá **(rule id, loại event, severity, receiver)**. Nhóm có
**nhiều hơn** `digest.threshold` (mặc định 5) tin ⇒ gộp thành **một** tin với tối đa `digest.max_items` dòng
(mặc định 20), phần dư ghi `… and N more`. Bằng hoặc ít hơn ngưỡng: gửi riêng từng tin.

- Gộp theo **một tick**, không gộp qua nhiều tick. Hàng loạt series xấu rải rác nhiều loop vẫn là nhiều tin.
- `digest.threshold` tối thiểu 1 (validate từ chối 0). Muốn gần như tắt digest, đặt số rất lớn.
- Mỗi dòng trong tin digest là `labels · message` của một series.
- Tin datasource (switch/down) và healthcheck không đi qua digest này; chúng tự gom nhiều sự kiện của một tick
  thành một tin (tối đa 20 dòng).

```yaml
# example: rule
rules:
  - id: t-disk
    title: Disk used
    query: 100 * (1 - node_filesystem_avail_bytes / node_filesystem_size_bytes)
    levels: {80: warning, 90: critical}
    unit: '%'
    for: 30s
    every: 30s
    notify: team
    message: "{{ value }}{{ unit }} used"
```

8 node cùng vượt 90% trong một tick (output thật của Notifier, không gửi mạng):

<!-- gen notify rule=t-disk values="95" series=8 -->
```text
-> ops [alert] (loop 1)
---- Disk used ----
Datasource_group: CEPH-HCM01
Severity: Critical 🔥
Count: 8
 - ceph-01 · 95% used
 - ceph-02 · 95% used
 - ceph-03 · 95% used
 - ceph-04 · 95% used
 - ceph-05 · 95% used
 - ceph-06 · 95% used
 - ceph-07 · 95% used
 - ceph-08 · 95% used
```

Với `digest.threshold: 2` và 3 node, cũng gộp:

<!-- gen notify rule=t-disk values="95" series=3 settings=digest.threshold:2 -->
```text
-> ops [alert] (loop 1)
---- Disk used ----
Datasource_group: CEPH-HCM01
Severity: Critical 🔥
Count: 3
 - ceph-01 · 95% used
 - ceph-02 · 95% used
 - ceph-03 · 95% used
```

## 2. Flapping

Chi tiết ở [07 §5](07-co-che-canh-bao.md#5-flapping). Mặc định: reopen trong 10 phút; reopen thứ 3 ⇒ một tin
`Flap muted` rồi mute 30 phút.

| Khoá | Tác dụng khi tăng | Khi giảm |
|---|---|---|
| `window_seconds` | nhận ra flapping rộng hơn; entry `closed` tồn tại lâu hơn | `0` tắt hoàn toàn; Resolved gửi ngay |
| `max_reopens` | chịu thêm vài lần dao động trước khi mute | mute sớm hơn |
| `mute_seconds` | mất alert lâu hơn nếu sự cố thật sự xảy ra trong lúc mute | |

Đánh đổi: trong thời gian mute, một sự cố **thật** và nặng hơn (band_up) cũng bị nuốt (tin bị `quiet`).
Chưa có override theo rule cho `flapping`.

## 3. Silence

Bảng `silences` (SQLite): `rule` (regex, khớp toàn phần với id), `match` {label: regex khớp toàn phần}, `until`,
`reason`, `created_by`, `hits`. Engine nạp lại danh sách mỗi 5 giây. Nhãn so khớp là **mọi label của series** (kể cả label bị `hide_labels` ẩn)
cộng `group` / `group_name` (tên datasource group).

- Tin bị giữ, ghi event `silenced`, tăng `hits`.
- Alert bị silence mà band không đổi sẽ **không** được gửi sau khi silence hết hạn; Resolved cũng không gửi. Nếu cần
  biết, đặt `until` ngắn và theo dõi, hoặc `state reset` rule sau khi hết silence (xem [14](14-van-hanh.md)).
- Silence không áp dụng cho Resolved (nhưng xem trên) và không chặn datasource/healthcheck.

Tạo và xoá silence:

```bash
alm silence add --rule disk --match host=a --for 2h --reason maint     # đúng một trong --for / --until
alm silence list [--all]                                               # --all gồm cả silence đã hết hạn
alm silence rm s-1
```

`--rule` là regex khớp toàn phần với id rule (mặc định `.*`); `--match LABEL=REGEX` lặp được. Lệnh in **số series đang khớp** (preview) lúc tạo. Trên web: trang Silences
(thêm/sửa/xoá/*Expire now*, preview số series khớp trước khi lưu, cột `hits`) và Alerts → chọn nhiều dòng → *Silence selected*. Đầu ra mẫu: [17 §8](17-cli-alm.md#8-notify-và-silence).

## 4. Baseline

Mặc định lần đầu đánh giá (rule, group) ghi nhận series xấu sẵn **im lặng**; khởi động lại engine không làm mất
dấu này. Cái giá: sự cố đang xảy ra lúc **thêm rule/group lần đầu** không được báo cho tới khi leo thang. Tắt bằng
`startup.silence_existing: false`. Chi tiết: [07 §8](07-co-che-canh-bao.md#8-baseline-và-quiet).

## 5. Pacing theo chat

Telegram giới hạn khoảng 20 tin/phút cho một group. Notifier giữ **token bucket cho mỗi (channel, chat_id)**:

- dung lượng (burst) tối đa = `min(msg.per_chat_rate, 10)` (tối thiểu 1; `per_chat_rate` mặc định 20), nạp lại `per_chat_rate / 60` token mỗi giây; mỗi chunk gửi tốn một token (có thể âm rồi trả dần), token không dùng được hoàn lại;
- topic khác nhau trong cùng chat dùng chung một bucket (khoá là `chat_id`);
- một chat chỉ được một worker gửi tại một thời điểm (giữ thứ tự tin trong chat);
- tin chưa tới lượt nằm trong queue, đếm `rate_limited` một lần cho mỗi tin bị hoãn.

## 6. Queue: TTL và trần

| Tình huống | Hành vi | Đếm |
|---|---|---|
| queue đầy (`queue_max_size`) | bỏ tin ưu tiên thấp cũ nhất (reminder, improving, flapping, info) để nhường chỗ; không có thì bỏ tin cũ nhất; tin mới ưu tiên thấp mà queue toàn tin cao thì chính nó bị bỏ | `dropped`, `last_error = "queue full"` |
| tin nằm quá `queue_max_age_seconds` | bị bỏ khi tới lượt | `dropped`, `last_error = "expired in queue"` |
| gửi lỗi tạm thời (mạng, 5xx) | kênh thử 3 lần (1 s, 2 s); vẫn lỗi thì tin xếp lại, retry backoff 5-60 s **cho tới hết TTL** rồi mới bỏ | `retried`, hết TTL: `dropped` |
| 429 | xếp lại với `max(backoff, retry_after)` (không cắt 60 s) | `rate_limited` |
| 400 `can't parse entities` | thử lại một lần dạng plain text | |
| 400/401/403/404 khác | **không** thử lại, bỏ | `failed`, lý do trong `last_error` |

Tin được ghi vào bảng `outbox` trước khi gửi nên sống qua restart/crash (at-least-once: có thể lặp, không mất); tin nhiều chunk nhớ `sent_parts` + chữ ký cách chia để gửi tiếp từ chunk chưa gửi. Chi tiết: [10](10-notify.md). Tin hết TTL hoặc lỗi không thể thử lại bị bỏ và chỉ còn dấu vết ở event/log. Giá trị mặc định (900 s) hợp lý để tin về "alert
đã hết hạn" không tới sau khi sự cố đã qua. Tăng nếu muốn chịu được Telegram ngưng lâu; giảm nếu muốn tin luôn mới.

## 7. Các lớp còn lại

- **Hold**: [07 §9](07-co-che-canh-bao.md#9-inhibit-và-hold) và [05 §8](05-viet-rule.md#8-depends_on--match_on-chống-spam-khi-node-chết).
- **Nodata expire**: tin cuối cùng cho một series mất vĩnh viễn là `No data`; sau `expire` đóng im lặng.
- **Grace khi đổi leader / group down**: [09](09-nguon-du-lieu.md). Không có alert nào bị tạo hoặc resolve giả vì
  datasource bất ổn.
- **Datasource events**: đổi leader/down/group down gửi **ngay** tới `datasource_notify`, nhiều sự kiện cùng tick
  gộp một tin.
