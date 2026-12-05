# 18 · Chuyển từ engine cũ sang `alm`

Phạm vi: engine cũ (`run.py`, project dạng `config/<project>/main.yml` với rule không có `id`, `verify`/`resend`, notify `bot_id`/`chat_id`, state ở
Mongo/JSON). `alm` dùng định dạng mới ([04](04-cau-hinh.md), [05](05-viet-rule.md), [10](10-notify.md)), state ở SQLite. Việc chuyển **không** mang state sang:
state được dựng lại và lần chạy đầu im lặng (§4).

## 1. `alm config migrate`

```bash
alm config migrate --from <thư mục project của engine cũ> --to <thư mục project mới> [--overwrite]
```

- Đọc `main.yml` (và các file `config_files` mà nó liệt kê) của project cũ; **không sửa** gì ở nguồn.
- Ghi vào `--to`: `main.yml` (settings + datasources), `rules/*.yml` (rule có `id` sinh từ `title`), `notify.yml` (mode `0600`, **chứa bot token**).
- Từ chối ghi nếu `--to` đã có `main.yml` (exit 3) trừ khi có `--overwrite`; `--from` và `--to` phải khác nhau.
- Không in token. Sau khi ghi, tự nạp và lint kết quả rồi in `[FAIL]/[WARN]` kèm gợi ý lệnh kế (`alm -c <config> -p <tên> config check`).
- Exit: 0 chuyển hết; 1 có mục **không** chuyển được hoặc ghi chú cần đọc; 2 kết quả không qua lint; 3 lỗi cách dùng.

Ví dụ thật (nguồn có hai rule: một rule dạng `compare`/`values` cũ, một rule `levels` có `verify: 3`, `resend: 4`):

```text
$ alm config migrate --from /srv/legacy --to /srv/alm-demo/new/mig
converted 1 rule(s), skipped 1; wrote main.yml, rules/main-rules.yml, notify.yml into /srv/alm-demo/new/mig
notify.yml holds the bot tokens (mode 0600); they are not shown here
  NOT CONVERTED: rule 'Old Style' (main.yml) uses the old compare/values/alerts format: rewrite it as `levels` (numbers) or `states`+`bad` (names) - skipped
next: alm -c /srv/alm-demo/new -p mig config check
(exit 1)
```

### Quy đổi

| Cũ | Mới |
|---|---|
| rule không có `id` | `id` sinh từ `title` (chữ thường, `-`; trùng thì thêm `-2`...). **`id` định danh state**: đổi `title` về sau không đổi `id` |
| `verify: N` | `for: N × every` (ví dụ `verify: 3` với `every` 30 s ⇒ `for: 90s`) |
| `resend: N` | `repeat: N × every` (nếu `N > 0`; `resend: 4` ⇒ `repeat: 2m`) |
| `notify: {bot_id, chat_id[, topic_id]}` | channel (theo token) + receiver trong `notify.yml`; rule trỏ tên receiver; giống mặc định thì bỏ qua |
| `rule_defaults.notify` | receiver mặc định (`default-chat`) |
| `notify_band_change`, `levels`, `states`, `bad`, `hysteresis`, `groups`, `depends_on`, `match_on`, `drop_labels`, `overrides`, `on_absent`, `every`, `contacts`... | giữ nguyên (danh sách `RULE_COPY` trong `alm/migrate.py`) |
| `datasources.prometheus` | giữ; `cooldown_seconds` được thay bằng bầu leader theo health/latency ([09](09-nguon-du-lieu.md)) |
| `logging`, `interval`, `healthcheck` (HH:MM hằng ngày) | giữ |
| `levels` không có `unit` | `unit: ""` (định dạng mới bắt buộc khai báo) |

### Không được chuyển (liệt kê trong đầu ra, không im lặng)

- Rule dạng cũ `compare` / `values` / `alerts`: bị **bỏ qua**, phải viết lại thành `levels` hoặc `states` + `bad`.
- `msg.default_bot.enable: true` (ghi đè notify của mọi rule) và các `msg.*` đã bỏ: không có tương đương.
- `datasource_policy.active_per_group`: engine mới luôn hỏi đúng một leader mỗi group.
- Lịch healthcheck theo tuần/tháng: chỉ hỗ trợ `HH:MM` hằng ngày.
- Silence trong `main.yml`: silence nay nằm trong DB; tạo lại bằng `alm silence add`.
- Cấu hình Mongo/JSON (`database`): thay bằng SQLite; **state cũ không chuyển**.
- `silence_existing: false` theo rule: không có tương đương theo rule (chỉ `startup.silence_existing` toàn cục).
- Khoá không dùng nữa (`debug`, `duration`, `banner`, `web`...) và khoá rule lạ: bị bỏ, kèm ghi chú `note:`.
- Rule có `notify` thiếu `bot_id`/`chat_id` dùng được: dùng notify mặc định, kèm cảnh báo.
- Lệnh `alm db migrate-legacy` **không tồn tại**; không có công cụ chuyển state.

Luôn đọc đầu ra từng dòng và sau đó chạy `alm config check`, `alm rule lint`: việc chuyển chỉ đảm bảo định dạng, không đảm bảo ngữ nghĩa giống hệt (đặc biệt `for`
tính theo mẫu, xem [05 §6](05-viet-rule.md#6-thời-gian-for-every-repeat)).

## 2. Quy trình cutover (checklist)

Mục tiêu: không gửi trùng, không bỏ sót, quay lại được.

1. **Chuẩn bị song song, chưa bật.** Cài `alm` ([15](15-goi-deb.md)); `alm config migrate` vào một project mới ở trạng thái tắt; `alm project create` hoặc thư mục tay.
2. **Sửa phần không chuyển được** (rule dạng cũ, `msg.*`...). Chạy `alm config check`, `alm rule lint` tới khi không còn lỗi; cân nhắc từng cảnh báo.
3. **Thử không gửi:** đặt `msg.send_msg: false`, bật project trên máy thử hoặc chạy `alm engine run -p <p>` ở foreground. Xem `alm status`, `alm alert list`, `alm rule test <id>` (cần Prometheus thật), `alm rule simulate`.
4. **Thử gửi có kiểm soát:** trỏ receiver vào một chat thử; `alm notify test <receiver>`.
5. **Đối chiếu** với engine cũ trong vài chu kỳ: cùng series xấu có xuất hiện không (`alm alert list`), số tin dự kiến (`alm rule test`).
6. **Cutover:** (a) dừng engine cũ **của project đó** (hai engine cùng chat ⇒ tin trùng); (b) đặt `msg.send_msg: true`, receiver thật; (c) `alm project enable <p>` (supervisor khởi động engine) hoặc khởi động `alm-supervisor`.
   Lần chạy đầu **im lặng** với series đã xấu sẵn (§4); sự cố mới sau đó báo bình thường.
7. **Sau cutover:** `alm health`, `alm status`, quan sát `alm watch` vài chu kỳ; kiểm `alm logs`.
8. **Chỉ gỡ engine cũ** sau khi chạy ổn đủ lâu.

## 3. Quay lại (rollback)

- Giữ nguyên thư mục project cũ và dữ liệu Mongo/JSON của engine cũ, **không xoá** cho tới khi chắc chắn. Rollback = dừng `alm` cho project (`alm project disable <p>` hoặc dừng supervisor), khởi động lại engine cũ.
- Engine cũ và mới có state riêng, nên khi quay lại engine cũ sẽ dùng state cũ của nó (có thể cũ hơn thực tế); alert mở trong thời gian chạy `alm` sẽ không được engine cũ biết.
- Ý tưởng "snapshot" cho phía `alm`: trước mọi thay đổi lớn, `alm db backup` và sao chép `config/<project>/`. `alm` chưa có lệnh snapshot tự động; `config/<project>/.backup/` chỉ giữ bản cũ của file mà web/CLI ghi
  ([12 §5](12-log-va-luu-tru.md#5-sao-lưu-và-khôi-phục)). Muốn quay về cấu hình trước, khôi phục thư mục `config/<project>/` từ bản sao.

## 4. State được dựng lại (lần chạy đầu im lặng)

- DB `db/<project>.sqlite` mới trống ⇒ mọi (rule, group) là "lần đầu".
- Với `startup.silence_existing: true` (mặc định), series **đã xấu sẵn** ở lần đánh giá đầu được ghi nhận im lặng (*baseline*): không có tin `Firing`, không có tin `Resolved` khi chúng hết xấu
  ([07 §8](07-co-che-canh-bao.md#8-baseline-và-quiet), [16](16-flow-levels-states.md)). Series chuyển xấu **sau đó** báo bình thường.
- Hệ quả: sự cố đang mở lúc cutover sẽ **không** được báo lại bởi `alm` (người trực phải tự biết). Muốn báo hết, đặt `startup.silence_existing: false` trước lần chạy đầu (sẽ có một loạt tin; xem `digest`).
- `alm state reset [--rule ID] --yes` đưa một rule (hoặc tất cả) về "lần đầu" sau này ([17 §9](17-cli-alm.md#9-state)).
- Lịch sử endpoint (`endpoint_events`), silence, user của `alm` bắt đầu rỗng; đây là dữ liệu mới, không chuyển từ bản cũ.
