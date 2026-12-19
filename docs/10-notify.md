# 10 · Notify: kênh, nơi nhận, định dạng tin

Code: `alm/notify.py` (route, render, digest, queue, pacing), `alm/channels/telegram.py`, `alm/config.py` (`NotifyConfig`).
Hiện chỉ có kênh `telegram`. Kiến trúc kênh là plugin (`alm/channels/<type>.py`) để thêm kênh sau.

## 1. `notify.yml`

```yaml
# example: notify
channels:
  tg-main:
    type: telegram
    bot_token: "123456:REPLACE-WITH-YOUR-BOT-TOKEN"
    proxy: default                 # default | none | http(s)://... | socks5(h)://...
receivers:
  ops:      {channel: tg-main, chat_id: -1001234567890, topic_id: 12}
  oncall:   {channel: tg-main, chat_id: -1001234567890, topic_id: 14}
  boss:     {channel: tg-main, chat_id: -1009876543210}
groups:
  ceph-team: [ops]
  escalate: [ceph-team, oncall, boss]      # nhóm lồng nhóm được
contacts:
  hoanghd3: "@hoanghd3"
  alice: "@alice"
```

| Phần | Khoá | Ý nghĩa |
|---|---|---|
| `channels.<tên>` | `type` | `telegram` (đã làm). `slack`, `email`, `webhook`, `discord`, `teams` được nhận diện nhưng **chưa cài đặt**: lint cảnh báo, receiver dùng chúng không gửi được |
| | `bot_token` | token bot. Rỗng: lint cảnh báo, không gửi được |
| | `proxy` | `default` (theo `telegram_proxies` trong `main.yml`), `none` (không proxy), hoặc URL `http(s)://` / `socks5://` / `socks5h://`. `socks5` cần thư viện hỗ trợ SOCKS của `requests` (chưa kiểm chứng) |
| `receivers.<tên>` | `channel` | tên channel (phải tồn tại) |
| | `chat_id` | **số** (nhóm/supergroup có dạng `-100...`); lint từ chối `@tên` |
| | `topic_id` | số nguyên **dương** (forum topic). Lấy từ link `t.me/c/<group>/<topic>`. Số âm bị từ chối kèm gợi ý vì thường là nhầm `chat_id` |
| `groups.<tên>` | list | tên receiver hoặc group khác; không rỗng, không lặp, không vòng, không trùng tên receiver |
| `contacts.<tên>` | chuỗi | chuỗi bất kỳ (`@handle`, user Teams...), chỉ để khai báo; rule gọi bằng tên, tin chỉ in `tên` |

Tên (channel/receiver/group): chữ, số, `_`, `-`, `.`; bắt đầu bằng chữ/số; tối đa 64 ký tự.

Rule `notify: <tên>` và `datasource_notify`/`healthcheck.notify` nhận **tên receiver hoặc group**; group được mở rộng đệ quy,
khử trùng lặp, giữ thứ tự (`NotifyConfig.resolve`).

## 2. Route: tin đi đâu

- Rule chọn nơi theo **severity của band hiện tại**: `notify: {default: X, critical: Y}` ([05 §9](05-viet-rule.md#9-notify-contacts-runbook)).
- Engine lưu danh sách receiver vào entry khi gửi `alert`/`band_up`/`improving`/`flapping`/`flap_muted`; `Resolved`,
  `No data`, `Reminder` dùng danh sách đã lưu (nếu rỗng thì route lại). Nhờ vậy Resolved luôn tới nơi đã nhận alert, kể cả khi
  `notify.yml` đổi trong lúc alert mở.
- Tên không tồn tại: lint **lỗi** ngay khi nạp (không chờ đến lúc gửi).
- Event không có receiver (ví dụ route ra rỗng): ghi cảnh báo log `no receivers for rule ...`, tin không gửi.
- Một tin được nhân bản tới **từng** receiver; mỗi receiver là một phần tử queue riêng, pacing riêng theo chat.

## 3. Telegram cụ thể

| Chủ đề | Hành vi |
|---|---|
| Endpoint | `POST {telegram_api_base}/bot<token>/sendMessage`, body JSON, `disable_web_page_preview: true`, timeout (connect 5 s, đọc 10 s) |
| Topic | `topic_id` ⇒ `message_thread_id`. `chat_id` là của supergroup (có bật Topics), không phải của topic |
| Parse mode | `msg.form_msg`: `markdown` (tin gói trong khối ```` ``` ````, parse_mode `Markdown`; dấu backtick trong nội dung đổi thành `ˋ`), `html` (gói `<pre>`, escape `< > &`, parse_mode `HTML`), `text` (không parse_mode) |
| Tin dài | giới hạn 4096 **đơn vị UTF-16** (emoji = 2) **sau khi gói**; tách theo dòng thành nhiều tin liên tiếp, dòng quá dài bị cắt cứng; log `ok (N parts)` |
| 429 | đọc `retry_after`, chờ (tối đa 60 s), thử lại; tối đa 3 lần/tin; đếm `rate_limited`. Nếu vẫn 429, tin được xếp lại với `retry_at = now + max(backoff, retry_after)` (không cắt 60 s) |
| HTTP 200 body lạ | body không phải JSON `{"ok": true, ...}` (proxy, captive portal, trang HTML) **không** tính là đã gửi: lỗi tạm thời, thử lại |
| 400 `can't parse entities` | thử lại **một lần** dạng plain text (bỏ parse_mode) rồi mới bỏ |
| 400 `migrate_to_chat_id` | nhóm đã nâng cấp thành supergroup: log/`last_error` ghi `chat_id` mới cần đặt |
| 407/408 | thử lại như 5xx |
| 400/401/403/404 | **không** thử lại; `description` của Telegram được giữ trong `last_error`. Gặp thường: `chat not found` (sai `chat_id`/bot chưa vào nhóm), `message thread not found` (sai `topic_id`), `Unauthorized` (token sai), `Forbidden: bot was kicked` |
| 5xx / mạng / timeout | kênh thử 3 lần (chờ 1 s rồi 2 s); nếu vẫn lỗi, **tin được xếp lại** và thử tiếp với backoff 5/10/20/40/60 s cho tới khi quá `msg.queue_max_age_seconds` (mặc định 900 s) rồi mới bỏ (`dropped`). Tin còn được ghi vào bảng `outbox` của SQLite trước khi gửi: engine restart/crash thì tin chưa xác nhận được gửi lại (at-least-once: có thể lặp, không mất). `stats().retried` đếm số lần xếp lại. Tin nhiều phần: nhớ số phần đã gửi, lần thử lại gửi tiếp từ phần chưa gửi (không lặp; số phần đã gửi được ghi vào `outbox.sent_parts` kèm `sent_sig`, sau restart gửi tiếp nếu chữ ký cách chia không đổi, ngược lại gửi lại từ phần 1). Lỗi không thể thử lại ở phần k: log ERROR ghi rõ các phần bị mất. Khi engine đang tắt mà lỗi tạm thời: tin **giữ nguyên trong outbox** (ghi `kept in outbox`), gửi lại ở lần khởi động sau. Hàng đợi đầy (`queue_max_size`): bỏ tin ưu tiên thấp cũ nhất trước (reminder, improving, flapping, severity info), không có thì bỏ tin cũ nhất; Resolved/critical mới không bị bỏ khi còn tin thấp hơn |
| Proxy | `channels.<ch>.proxy`: `default` dùng `telegram_proxies` (`enable: true` + `ipaddr` + `port`), `none` tắt, URL dùng URL đó. Session `trust_env=False` (biến `HTTP_PROXY` của môi trường **không** có tác dụng) |
| Token | không bao giờ vào log, exception, API: chuỗi `bot<digits>:<secret>` được che thành `bot<token>`; log của `urllib3`/`requests` và traceback của `log.exception` cũng bị lọc (bộ lọc gắn ở mọi handler) |
| Pacing | token bucket mỗi (channel, chat_id) theo `msg.per_chat_rate` (burst tối đa 10, mỗi phần của tin dài tốn 1 token); xem [08 §5](08-chong-spam.md#5-pacing-theo-chat) |

Tin dài chia nhiều phần: `sent_parts` đi kèm chữ ký của cách chia (form_msg + nội dung các phần). Nếu cấu hình/khởi động lại làm cách chia đổi (hoặc hàng cũ không có chữ ký), tin gửi lại từ phần 1 (chấp nhận trùng hơn là mất). Token pacing của phần chưa gửi được hoàn lại khi lần gửi lỗi. `stop()` chỉ chờ các tin đến hạn; tin hẹn retry vẫn nằm trong outbox.

Body thật mà kênh Telegram gửi (sinh bằng code `TelegramChannel.send` với transport giả, token không nằm trong body):

<!-- gen tg form=markdown topic=12 text="---- Pool used ----\nMessage: Pool rbd is 95% full" -->
```text
POST /bot<token>/sendMessage
{
  "chat_id": -1001234567890,
  "text": "```\n---- Pool used ----\nMessage: Pool rbd is 95% full\n```",
  "disable_web_page_preview": true,
  "parse_mode": "Markdown",
  "message_thread_id": 12
}
```

`form_msg: html`:

<!-- gen tg form=html text="---- Pool used ----\nMessage: a < b & c" -->
```text
POST /bot<token>/sendMessage
{
  "chat_id": -1001234567890,
  "text": "<pre>---- Pool used ----\nMessage: a &lt; b &amp; c</pre>",
  "disable_web_page_preview": true,
  "parse_mode": "HTML"
}
```

## 4. Tin test

`Notifier.send_test(target, text)` gửi `[TEST] <text>` tới receiver hoặc group, trả về `(receiver, ok, detail)` cho từng
receiver, **luôn gửi thật** kể cả khi `send_msg: false` (công tắc đó chỉ chặn cảnh báo của engine). Tin test chờ pacing và cùng khoá theo chat với hàng đợi, tối đa 30 s; 429 chỉ chờ tối đa 10 s rồi báo lỗi (không treo request web). Kiểm tra token bằng `getMe` (`channels.telegram.getMe`).

CLI: `alm notify list` (bot — token che —, receiver, group, contact), `alm notify show NAME` (kèm rule đang dùng), `alm notify test NAME [--message TEXT]` (gửi tin `[TEST]` thật
tới receiver hoặc group; exit 2 nếu có receiver lỗi). Web: trang Notify có nút **Send test** và **Check (getMe)** cho bot; Test lab → *Send a [TEST] message*. Token không bao giờ hiện lại sau khi lưu
(`123456...UVWX`); khi sửa bot, để trống token = giữ token cũ. Đầu ra mẫu: [17 §8](17-cli-alm.md#8-notify-và-silence).

## 5. Mẫu tin thật

Mọi mẫu dưới đây do `Notifier` sinh ra (sink thay cho mạng) từ các rule này:

```yaml
# example: rule
rules:
  - id: t-msg
    title: Pool used
    query: ceph_pool_percent_used * 100
    levels: {75: warning, 90: critical}
    unit: '%'
    for: 30s
    every: 30s
    repeat: 1m
    notify: {default: ceph-team, critical: escalate}
    contacts: [hoanghd3, "@alice"]
    runbook: "https://wiki.example.com/runbooks/pool-used"
    message: "Pool {{ labels.name }} is {{ value }}{{ unit }} full"
    resolved_message: "Pool {{ labels.name }} is back to {{ value }}{{ unit }}"
```

Cấu trúc tin (`Notifier.render`): dòng tiêu đề `---- <title> ----`, `Datasource_group`, `Hostname` (lấy từ label
`hostname`, `host`, `node`, `nodename`, `instance` theo thứ tự; nếu không có thì dòng `Labels: k=v, ...`), `Severity`
(đồng thời là loại tin), `Message`, `Duration` (chỉ Resolved), `Runbook` (không có ở Resolved), `Contacts`.

Chuỗi: alert Warning → band_up Critical (gửi tới `escalate`: nhiều receiver) → reminder → No data → data về → Resolved.
Mỗi khối là một loại tin; dòng `->` cho biết receiver nhận, loại tin và loop phát sinh (số loop của chuỗi giá trị).

<!-- gen notify rule=t-msg values="80 95 95 95 - 95 70" labels=hostname:ceph-01,name:rbd -->
```text
-> ops [alert] (loop 1)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Warning ⚠️
Message: Pool rbd is 80% full
Runbook: https://wiki.example.com/runbooks/pool-used
Contacts: hoanghd3, @alice

-> ops, oncall, boss [band_up] (loop 2)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Critical 🔥
Message: Pool rbd is 95% full
Runbook: https://wiki.example.com/runbooks/pool-used
Contacts: hoanghd3, @alice

-> ops, oncall, boss [reminder] (loop 4)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Reminder 🔔 (still alerting after 1m 30s) · Critical 🔥
Message: Pool rbd is 95% full
Runbook: https://wiki.example.com/runbooks/pool-used
Contacts: hoanghd3, @alice

-> ops, oncall, boss [nodata] (loop 5)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: No data ❓
Message: No data: metric stopped, last value 95 %
Runbook: https://wiki.example.com/runbooks/pool-used
Contacts: hoanghd3, @alice

-> ops, oncall, boss [reminder] (loop 6)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Reminder 🔔 (still alerting after 2m 30s) · Critical 🔥
Message: Pool rbd is 95% full
Runbook: https://wiki.example.com/runbooks/pool-used
Contacts: hoanghd3, @alice

-> ops, oncall, boss [resolved] (loop 7)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Resolved ✅
Message: Pool rbd is back to 70%
Duration: 3m
Contacts: hoanghd3, @alice
```

Các loại còn lại (rule `t-flap` của [07](07-co-che-canh-bao.md)): flapping và flap muted.

<!-- gen notify rule=t-flap values="90 50 90 50 90 50 90" settings=flap_window:600,flap_max:3,flap_mute:150 labels=hostname:ceph-01 -->
```text
-> ops [alert] (loop 1)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Warning ⚠️
Message: 90 %

-> ops [resolved] (loop 2)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Resolved ✅
Message: Back to normal
Duration: 30s

-> ops [flapping] (loop 3)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Flapping 🔁 (1 reopens in 10 min) · Warning ⚠️
Message: 90 %

-> ops [resolved] (loop 4)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Resolved ✅
Message: Back to normal
Duration: 30s

-> ops [flapping] (loop 5)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Flapping 🔁 (2 reopens in 10 min) · Warning ⚠️
Message: 90 %

-> ops [resolved] (loop 6)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Resolved ✅
Message: Back to normal
Duration: 30s

-> ops [flap_muted] (loop 7)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Flap muted ⏸ (muted for 2m 30s)
Message: Alert is flapping; notifications muted for 2m 30s
```

`band_change: improving`:

<!-- gen notify rule=t-msg values="95 80 70" settings=band_change:improving labels=hostname:ceph-01,name:rbd -->
```text
-> ops, oncall, boss [alert] (loop 1)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Critical 🔥
Message: Pool rbd is 95% full
Runbook: https://wiki.example.com/runbooks/pool-used
Contacts: hoanghd3, @alice

-> ops [improving] (loop 2)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Improving ⬇️ (was ≥ 90 → now ≥ 75) · Warning ⚠️
Message: Pool rbd is 80% full
Runbook: https://wiki.example.com/runbooks/pool-used
Contacts: hoanghd3, @alice

-> ops, oncall, boss [resolved] (loop 3)
---- Pool used ----
Datasource_group: CEPH-HCM01
Hostname: ceph-01
Severity: Resolved ✅
Message: Pool rbd is back to 70%
Duration: 1m
Contacts: hoanghd3, @alice
```

Digest (nhiều series cùng tick): [08 §1](08-chong-spam.md#1-gộp-tin-digest).

Placeholder: `{{ value }}`, `{{ unit }}`, `{{ state }}`, `{{ labels.x }}`, `{{ rule }}`, `{{ group }}` có giá trị; tên khác ra rỗng
([05 §10](05-viet-rule.md#10-message-và-placeholder)).

## 6. Tin hệ thống (không đi qua rule)

| Tin | Khi nào | Tới đâu | Định dạng (từ `engine.py`) |
|---|---|---|---|
| Datasource | đổi leader (`switch`), endpoint standby down (`down`), group down/up, thiếu data (`nodata`) | `datasource_notify` | `---- Datasource ----` rồi mỗi dòng `🔀 GROUP: from -> to · reason (detail)`; tối đa 20 dòng, dư ghi `... and N more`; nhiều sự kiện cùng tick = một tin |
| Health Check | đúng `HH:MM` trong `healthcheck.schedules` (giờ máy chủ), mỗi mốc một lần/ngày | `healthcheck.notify`, rỗng thì `datasource_notify` | `---- Alertmanager Health Check ----`, Project, Time, Rules, Alerts (firing/no data), Datasources (số group có leader, danh sách DOWN), `Status: RUNNING ✅` |

Icon datasource: `🔀` switch, `🔴` down, `🔥` group down, `✅` group up, `❓` nodata. Đổi leader lúc khởi động (bầu lần đầu)
**không** gửi tin.

## 7. Trạng thái queue

`Notifier.stats()`: `sent`, `failed`, `queued`, `dropped` (queue đầy/hết TTL), `rate_limited`, `last_error`, và (từ 2026-12-19) `sent_15m`, `failed_15m`, `rate_limited_15m` (đếm 15 phút gần nhất; cảnh báo sức khoẻ `TG_SEND_FAILING` dùng các khoá này thay cho tổng cộng dồn). TTL và `retry_at` của hàng đợi dùng đồng hồ đơn điệu, nên NTP nhảy giờ không làm hết hạn cả hàng đợi. Engine ghi vào
`meta['status'].notifier`; CLI/web đọc từ đó. `recent()` giữ vòng 200 kết quả gần nhất (receiver, ok, detail đã che token).
