# 19 · Hướng dẫn theo việc (web và CLI)

Dành cho người vận hành và người support: **muốn làm việc X thì bấm gì trên web, gõ lệnh gì trên CLI**. Mỗi bài có hai cách làm cùng một việc.
Tra cứu đầy đủ từng lệnh: [17](17-cli-alm.md); từng trang web: [11](11-giao-dien-web.md).

Quy ước:
- Tài khoản **viewer** chỉ xem được (mọi nút ghi bị khoá). Thao tác ghi cần tài khoản **admin** trên web, hoặc chạy `alm` bằng user của dịch vụ.
- Mọi thay đổi config (rule, notify, datasource, cài đặt) được **kiểm lỗi trước khi lưu**, lưu kèm bản sao lưu, rồi engine **tự nạp lại**: không cần restart.
- Lệnh xoá trên CLI mặc định **chạy thử** (dry-run), thêm `--yes` mới xoá thật. Trên web có hộp xác nhận.
- Thêm `-p <project>` vào lệnh CLI nếu máy có nhiều project (web: chọn project ở thanh trên).

## Mục lục

1. [Xem tình trạng chung](#1-xem-tình-trạng-chung)
2. [Xem alert đang mở và lý do](#2-xem-alert-đang-mở-và-lý-do)
3. [Tạm tắt cảnh báo khi bảo trì (silence)](#3-tạm-tắt-cảnh-báo-khi-bảo-trì-silence)
4. [Bảo trì một Prometheus](#4-bảo-trì-một-prometheus)
5. [Thêm rule mới](#5-thêm-rule-mới)
6. [Sửa ngưỡng, thời gian, người nhận của rule](#6-sửa-ngưỡng-thời-gian-người-nhận-của-rule)
7. [Thử rule: giá trị giả và query thật](#7-thử-rule-giá-trị-giả-và-query-thật)
8. [Bật, tắt, nhân bản, xoá rule](#8-bật-tắt-nhân-bản-xoá-rule)
9. [Thêm bot, chat nhận tin và gửi tin thử](#9-thêm-bot-chat-nhận-tin-và-gửi-tin-thử)
10. [Thêm, sửa, xoá Prometheus (datasource)](#10-thêm-sửa-xoá-prometheus-datasource)
11. [Tra một host: thuộc target nào, ai giám sát](#11-tra-một-host-thuộc-target-nào-ai-giám-sát)
12. [Job nào chưa có rule giám sát](#12-job-nào-chưa-có-rule-giám-sát)
13. [Dọn alert mồ côi và state](#13-dọn-alert-mồ-côi-và-state)
14. [Đổi cài đặt (chống spam, bật/tắt gửi tin)](#14-đổi-cài-đặt)
15. [Xem log](#15-xem-log)
16. [Sao lưu và kiểm tra DB](#16-sao-lưu-và-kiểm-tra-db)
17. [Quản lý người dùng console](#17-quản-lý-người-dùng-console)
18. [Nhiều project](#18-nhiều-project)

## 1. Xem tình trạng chung

| Web | CLI |
|---|---|
| **Overview**: thẻ alert đang mở, sức khoẻ datasource, thời gian loop; tự làm mới 30 s | `alm status` (tổng quan), `alm health detail` (từng vấn đề kèm mã) |

`alm status` thoát với mã 0/1/2 = OK/WARN/ERR nên dùng được trong script giám sát. Mã vấn đề và cách xử lý: [14](14-van-hanh.md).

## 2. Xem alert đang mở và lý do

| Web | CLI |
|---|---|
| **Alerts**: lọc theo trạng thái, group, rule, mức, từ khoá; bấm một dòng để xem timeline của series | `alm alert list --firing` (thêm `--pending --nodata --silenced --inhibited`), `alm alert show ID` |

Muốn biết *vì sao* có hoặc không có tin: xem timeline trong `alert show` và đọc [16](16-flow-levels-states.md) (khởi động lại, baseline, `for`, No data).
Theo dõi trực tiếp: `alm watch` (sự kiện chạy theo thời gian thực), `alm top` (bảng loop/queue).

## 3. Tạm tắt cảnh báo khi bảo trì (silence)

| Web | CLI |
|---|---|
| **Alerts**: chọn nhiều dòng rồi **Silence selected** (1 h / 4 h / 24 h / 7 ngày + lý do).<br>**Silences** → **New silence**: nhập rule (regex), nhãn (regex), thời hạn; xem trước số series khớp; **Expire now** để kết thúc sớm | `alm silence preview --rule 'disk.*' --match host=ceph-0.*`<br>`alm silence add --rule 'disk.*' --match host=ceph-0.* --for 2h --reason "thay đĩa"`<br>`alm silence set s-1 --for 4h` · `alm silence expire s-1` · `alm silence list` |

Series bị silence vẫn được theo dõi, chỉ không gửi tin. Hết hạn silence thì tin tiếp tục ở vòng sau; tin đã bị nuốt trong lúc silence **không** tự báo lại nếu mức không đổi ([08](08-chong-spam.md)).

## 4. Bảo trì một Prometheus

| Web | CLI |
|---|---|
| **Endpoints & targets** → tab Datasources → menu của endpoint → **Maintenance** (chọn đến khi nào); **End maintenance** để kết thúc | `alm endpoint maintenance G1 10.0.0.1:9095 --until 2h`<br>`alm endpoint clear G1 10.0.0.1:9095` |

Trong lúc bảo trì engine không truy vấn endpoint đó và tự chuyển sang replica khác (có báo tin chuyển datasource). Xem tình trạng: `alm endpoint list`, thử kết nối ngay: **Probe all** hoặc `alm endpoint check`.

## 5. Thêm rule mới

| Web | CLI |
|---|---|
| **Rules** → **New rule**: điền id, tiêu đề, loại (`levels` hay `states`), PromQL, ngưỡng, `for`, người nhận. Tab **Lint** báo lỗi (chặn lưu) và cảnh báo, tab **Simulate** thử giá trị giả, tab **YAML** cho xem file sẽ ghi. Bấm **Create rule** | Viết file `rule.yml` (một rule), rồi:<br>`alm rule add -f rule.yml`<br>Có thể nhập nhiều rule: `alm rule import rules.yml` |

Ví dụ `rule.yml`:

```yaml
id: mem-used
title: Memory used
query: 100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)
levels: {80: warning, 95: critical}
unit: '%'
for: 2m
notify: {default: team}
message: "RAM {{ labels.hostname }} {{ value }}{{ unit }}"
```

Rule có lỗi lint thì không được ghi (`-v` xem từng lỗi). Cú pháp đầy đủ và rule mẫu: [05](05-viet-rule.md), [06](06-rule-mau.md). Rule mới có chạy ở lần đầu thì series đã xấu sẵn được ghi **im lặng** (baseline), chỉ chuyển trạng thái sau đó mới báo.

## 6. Sửa ngưỡng, thời gian, người nhận của rule

| Web | CLI |
|---|---|
| **Rules** → bấm rule (hoặc menu **Edit**) → sửa → **Save changes** | `alm rule set mem-used for=5m`<br>`alm rule set mem-used 'levels={75: warning, 90: critical}'`<br>`alm rule set mem-used notify.default=escalate`<br>`alm rule edit mem-used` (mở trình soạn thảo, cần `$EDITOR`) |

`rule set KEY=VALUE`: VALUE là YAML, khoá lồng nhau dùng dấu chấm; `--unset KEY` để bỏ một khoá; `KEY:=RAW` hoặc `--str` giữ giá trị là chuỗi (`10:30`, `0123`); chỉ các khoá đang có trong file được ghi lại, default không bị ghim. Đổi `id`: `alm rule set mem-used id=mem-pct` (rule đang được rule khác `depends_on` thì không đổi tên được).

`every` là chu kỳ chạy của rule và **không nhanh hơn** `interval` của engine (30 s); `for` được đổi thành số mẫu liên tiếp. Chi tiết: [05 §6](05-viet-rule.md).

## 7. Thử rule: giá trị giả và query thật

| Web | CLI |
|---|---|
| **Test lab** → *Rule simulation*, hoặc **Rules** → rule → tab **Simulate**: chọn rule, nhập `65, 77x4, 74, 96x4, -x4, 65x4`, chạy<br>**Rules** → rule → **Test query**: chạy query **đang gõ** (chưa cần lưu) trên Prometheus thật, hiện tối đa 10 series (giá trị, mức theo rule, toàn bộ label; series đang cảnh báo xếp trước) và báo label rule có dùng mà series không có | `alm rule simulate mem-used --values "65, 77x4, 74, 96x4, -x4, 65x4"`<br>`alm rule test mem-used` (query thật; thêm `--group G1`, `--all`) |

**Gửi thử một alert mẫu ra Telegram để xem nội dung thật:** Web **Rules** → menu `⋯` của rule → **Send test…** (chọn nơi nhận, chọn loại tin **Alert** hoặc **Resolved** (Resolved có dòng Duration mẫu 3h25m), chọn mức/trạng thái, xem trước, bấm **Send now**); CLI `alm rule send-test mem-used --to ops [--band 80] [--kind resolved] [--preview]`. Tin được gửi **thật** kể cả khi `send_msg: false` (do admin chủ động), dùng host giả `test-host-01`, bắt đầu bằng `[TEST]`, không tạo alert và không đổi state. Chỉ admin dùng được. **Cập nhật:** trên web, nút Send test của Rule giờ cũng dùng series THẬT (query trực tiếp tới Prometheus: nhãn + giá trị của series xấu nhất; nếu chưa series nào báo thì dùng nhãn thật + giá trị mẫu của mức đã chọn, có ghi chú dưới phần xem trước; không có series thì báo lỗi, không dựng tin giả). Chỉ CLI và API với `sample: true` mới dùng host giả `test-host-01`.

**Gửi thử đúng một alert đang có ra Telegram:** Web **Alert** → bấm dòng alert → nút **Send test** → chọn nơi nhận và loại tin (Alert / Resolved) → xem trước → **Send now**. Tin dùng nhãn, giá trị và group THẬT của series: engine truy vấn Prometheus ngay lúc đó, tìm series đang chạy có chứa đủ nhãn của alert và dùng nhãn + giá trị hiện tại (giống tab Rule, hộp thoại ghi "lấy từ truy vấn trực tiếp"). Không truy vấn được hoặc series đã biến mất thì dùng nhãn/giá trị lưu trong DB và hộp thoại hiện cảnh báo vàng "có thể đã cũ". Tin gắn `[TEST]`, gửi dù `send_msg: false`, và KHÔNG ghi gì vào DB (trạng thái, lịch sử, outbox giữ nguyên). Series đang OK thì không có tin để dựng.

**Thử cảnh báo bằng cách xoá một alert đang có (rule giữ nguyên):** Web **Alert** → bấm dòng alert → nút **Reset alert** (có hộp xác nhận); CLI `alm alert reset ID` (chạy thử) rồi `alm alert reset ID --yes`. Engine quên series đó ở vòng lặp kế tiếp (không gửi tin, không có Resolved). Nếu metric vẫn xấu, ở lần đánh giá kế nó thành **alert mới**: pending rồi firing sau thời gian `for` của rule, và được gửi bình thường (tin thật tới receiver thật). Khác với `alm state reset`: lệnh đó xoá cả baseline nên mọi alert đang xấu lại bị ghi im lặng; Reset alert chỉ xoá đúng một series và **giữ baseline**, nên alert quay lại KHÔNG im lặng. Tổng thời gian chờ tin ≈ một vòng lặp của engine (tối đa ~30 giây) + `for`.

Cú pháp giá trị: số, `NxK` lặp K lần, `-` là series vắng, `DOWN` là datasource chết. Mô phỏng chạy đúng state machine của engine, **không gửi tin** và không đụng state thật; cột `MESSAGE` chỉ là bản xem trước tin sẽ gửi. Thử nhiều rule cha–con: **Test lab** → *Scenario* hoặc `alm sim file.yml`.

## 8. Bật, tắt, nhân bản, xoá rule

| Web | CLI |
|---|---|
| **Rules**: công tắc bật/tắt; menu **Duplicate**, **Delete** (cảnh báo nếu còn rule con phụ thuộc); **Import YAML** / **Export** | `alm rule disable mem-used` · `alm rule enable mem-used`<br>`alm rule copy mem-used mem-used-2` (bản sao **tắt**; thêm `--enable` nếu muốn bật ngay)<br>`alm rule rm mem-used` (chạy thử) rồi `alm rule rm mem-used --yes`<br>`alm rule export [ID...] -o rules.yml` · `alm rule import rules.yml [--overwrite]` |

Xoá rule: các alert đang mở của nó đóng **im lặng** (không có tin Resolved). Rule đang là cha của rule khác thì không xoá được.

Mặc định xoá rule **giữ lại lịch sử** (bảng `events`: tab Log, timeline; chỉ bị cắt theo giới hạn 200.000 dòng). Muốn xoá luôn: tick **Also delete its history** trong hộp xác nhận (web) hoặc `alm rule rm ID --yes --purge-history`. Phần này xoá `events`, `baseline` và các silence có `rule` đúng bằng id này (silence dạng regex rộng như `.*` hay `disk.*` **không** bị xoá); tin đang nằm trong outbox không bị đụng. Không thể hoàn tác. Engine thực hiện việc xoá sau lần reload, và chỉ xoá khi rule thật sự không còn trong cấu hình.

## 9. Thêm bot, chat nhận tin và gửi tin thử

Chuỗi nhận tin: **bot** (token) → **receiver** (chat id + topic) → **group** (nhiều receiver). Rule trỏ vào tên group hoặc receiver; hai loại này **không được trùng tên**.

| Web | CLI |
|---|---|
| **Notify** → tab Bots → **Add bot** (dán token, để trống ô token khi sửa = giữ token cũ), nút **Check (getMe)** kiểm token<br>tab Receivers → **Add receiver** (bot, chat id, topic)<br>tab Groups → **Add group**; tab Contacts → **Add contact**<br>**Send test** gửi một tin `[TEST]` thật | `echo 'TOKEN' \| alm notify add bot tg2 --token-stdin`<br>`alm notify check tg2`<br>`alm notify add receiver dev --bot tg2 --chat-id -1001234567890 --topic-id 7`<br>`alm notify add group devs --members dev ops`<br>`alm notify add contact alice --value @alice`<br>`alm notify set receiver dev --chat-id -1009` · `alm notify rm receiver dev --yes`<br>`alm notify test devs --message "thử"` |

- Token **chỉ nhận qua stdin** trên CLI, không bao giờ hiện lại ở web hay CLI (`123456...UVWX`).
- Tin `[TEST]` luôn gửi thật, kể cả khi công tắc gửi tin (`send_msg`) đang tắt.
- Xoá bot, receiver hay group đang được dùng bị từ chối (hiện danh sách nơi dùng).
- Máy không ra thẳng Telegram: đặt proxy trong cài đặt (mục 14, khoá `telegram_proxies`) rồi `alm notify check`.

## 10. Thêm, sửa, xoá Prometheus (datasource)

Một **group** là các replica Prometheus của cùng một cluster; engine chọn một con làm leader. Có thể kèm truy vấn **canary** (kiểm con đó có dữ liệu).

| Web | CLI |
|---|---|
| **Endpoints & targets** → tab Datasources: **Add group**, menu của group (Edit, Delete), **Add endpoint**, menu của endpoint (Edit, Remove, Maintenance) | `alm endpoint group add G3 10.0.3.1:9090 10.0.3.2:9090 --canary 'count(up)'`<br>`alm endpoint add G3 10.0.3.3:9090 --priority 5 --note spare`<br>`alm endpoint set G3 10.0.3.3:9090 --priority 9`<br>`alm endpoint rm G3 10.0.3.3:9090 --yes`<br>`alm endpoint group set G3 --rename G3b` · `alm endpoint group rm G3b --yes` |

Xoá cả group: alert của nó đóng **im lặng** và rule chỉ khớp group đó ngừng được đánh giá. Không xoá được endpoint cuối cùng của một group (xoá group thay vì).

## 11. Tra một host: thuộc target nào, ai giám sát

| Web | CLI |
|---|---|
| **Endpoints & targets** → tab **Targets** → ô **Look up a host**: nhập hostname hoặc instance (`ceph-01`, `10.0.0.5:9100`), bấm **Look up** hoặc Enter | `alm target show ceph-01` (thêm `--group G1`, `--cached` dùng bản cache của engine) |

Kết quả: các target của host (job, instance, up hay down, lỗi gần nhất), các **rule cha** đang giám sát job đó, alert đang mở của chúng và alert con đang bị giữ. Không có rule nào giám sát job của host thì có cảnh báo "target có thể chết mà không ai biết". Liệt kê: `alm target list --host ceph-01 | --job node | --down`.

## 12. Job nào chưa có rule giám sát

| Web | CLI |
|---|---|
| **Endpoints & targets** → tab Targets → khối **Coverage** | `alm target coverage` (thoát mã 1 nếu có job không ai giám sát), `alm target summary` |

Dòng `HEALTH_WARN: N scrape job(s) without a parent rule` trong `alm status` chính là kết quả này. Cách xử lý: thêm một rule trên `up{job="..."}` (mục 5).

## 13. Dọn alert mồ côi và state

"Mồ côi" là alert của rule đã xoá hoặc tắt, group đã xoá, hoặc entry No data lâu không ai đánh giá.

| Web | CLI |
|---|---|
| **Settings** → **Maintenance** → danh sách orphans, nút **Close silently…**; vùng **Danger zone** để reset toàn bộ state (gõ `RESET` để xác nhận) | `alm state orphans --older 1d`<br>`alm state prune --older 24h` (chạy thử) rồi thêm `--yes`<br>`alm state reset [--rule ID] --yes` |

`prune` đóng im lặng, không gửi Resolved. `reset` xoá state: lần chạy kế tiếp coi như lần đầu (series đã xấu ghi im lặng như baseline).

## 14. Đổi cài đặt

| Web | CLI |
|---|---|
| **Settings**: mục Engine, Anti-spam, Sender (công tắc **Send messages**, proxy Telegram, hàng đợi), Datasource policy, Logging, Console. Lưu là có hiệu lực | `alm config get msg.send_msg`<br>`alm config set msg.send_msg=true flapping.max_reopens=5`<br>`alm config unset flapping.max_reopens`<br>`alm config console --title "Ops Alerts" --theme dark` |

Các khoá nằm ở khối `default:` của `main.yml` ([04](04-cau-hinh.md)); cột "Nóng" cho biết khoá nào cần restart engine. `msg.send_msg: false` chỉ chặn **cảnh báo** của engine (chế độ chạy thử), tin `[TEST]` vẫn gửi. Kiểm lại toàn bộ config: **Settings → Maintenance → Check configuration** hoặc `alm config check`.

## 15. Xem log

| Web | CLI |
|---|---|
| **Logs**: chọn nguồn Engine / Supervisor / Web, lọc mức, tìm (chuỗi con, không phân biệt hoa/thường), **Live tail** | `alm logs engine -n 100`<br>`alm logs engine --level warning --grep telegram`<br>`alm logs web -f` (theo dõi) |

Nguồn `supervisor` và `web` cũng ra journald: `journalctl -u alm-supervisor -u alm-web`.

## 16. Sao lưu và kiểm tra DB

| Web | CLI |
|---|---|
| **Settings** → **Maintenance**: **Back up DB now**, **Check & vacuum** | `alm db backup` (ghi `db/backup/<project>-<thời gian>.sqlite`)<br>`alm db info` (kích thước, integrity)<br>`alm db vacuum` (chạy thử) rồi `--yes`<br>`alm db prune-history --older 90d --yes` (dọn lịch sử đổi leader, mặc định giữ vô hạn) |

Sao lưu an toàn khi engine đang chạy. Kèm sao lưu thư mục `config/` (có token). Khôi phục: [12 §5](12-log-va-luu-tru.md#5-sao-lưu-và-khôi-phục).

## 17. Quản lý người dùng console

**Chỉ làm được trên CLI** (web chỉ cho mỗi người tự đổi mật khẩu của mình ở trang đổi mật khẩu).

```bash
printf '%s\n' 'MatKhau-Manh-12' | alm user add linh --role viewer --password-stdin     # viewer: chỉ xem; admin: xem và ghi
alm user list
printf '%s\n' 'MatKhau-Moi-34' | alm user passwd linh --password-stdin --must-change   # bắt đổi ở lần đăng nhập đầu
alm user lock linh ; alm user unlock linh
alm user del linh --yes
```

Mật khẩu ≥ 12 ký tự, có chữ hoa, chữ thường và chữ số, không phải `admin` hay tên user; không bao giờ nhập trên dòng lệnh. Đăng nhập sai 5 lần thì khoá 60 giây cho **cặp (user, IP)** đó và cho **IP** đó (không khoá cả tài khoản, để kẻ ngoài không khoá được admin thật); đăng nhập đúng không xoá bộ đếm theo IP, bộ đếm này tự hết hạn theo cửa sổ.

## 18. Nhiều project

| Web | CLI |
|---|---|
| **Settings** → **Projects**: bật/tắt, đặt mặc định, tạo mới (rỗng hoặc sao chép), xoá (chuyển vào `config/.trash`) | `alm project list`<br>`alm project create vng2 [--copy-from vng]` (tạo ở trạng thái **tắt**)<br>`alm project enable vng2` · `alm project default vng2` · `alm project delete vng2 --yes` |

Project mới tắt cho tới khi `enable`; supervisor tự khởi động engine mới, không cần restart. Chọn project cho lệnh CLI: `alm -p vng2 status`.
