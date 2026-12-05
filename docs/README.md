# Tài liệu quản trị `alm` (alert engine)

Bộ tài liệu cho người cài đặt, vận hành và viết rule cho engine cảnh báo `alm`: Prometheus → state machine → Telegram.
Engine cũ (`run.py`, Mongo/JSON, rule `!=`/compare, `verify`) không còn được mô tả ở đây.

Quy ước: `(chưa kiểm chứng)` = không xác nhận được trong code/test. Các ví dụ YAML, bảng timeline và mẫu tin trong tài liệu
được `tests/test_docs_examples.py` kiểm tra tự động ([13](13-kiem-thu.md)).

| # | Tài liệu | Đọc khi cần |
|---|---|---|
| 01 | [Tổng quan và kiến trúc](01-tong-quan.md) | hệ thống gồm gì, một tick làm gì, khái niệm |
| 02 | [Cài đặt và chạy](02-cai-dat-va-chay.md) | yêu cầu, cấu hình tối thiểu, kiểm tra config, các cách chạy |
| 03 | [Quản lý project](03-project.md) | `projects.yml`, tạo/xoá project, file dùng chung |
| 04 | [Tham chiếu `main.yml`](04-cau-hinh.md) | **mọi** setting: ý nghĩa, mặc định, nóng hay cần restart |
| 05 | [Viết rule v2](05-viet-rule.md) | `levels`, `states`, `http`, overrides, hysteresis, `for`, `on_absent`, `depends_on`, notify |
| 06 | [Thư viện rule mẫu](06-rule-mau.md) | HTTP, disk/CPU, Ceph, node-down + con, RGW, k8s (đều nạp được) |
| 07 | [Cơ chế cảnh báo](07-co-che-canh-bao.md) | state machine, timeline từng tình huống do code sinh ra |
| 08 | [Chống spam](08-chong-spam.md) | digest, flapping, silence, baseline, pacing, queue |
| 09 | [Nguồn dữ liệu](09-nguon-du-lieu.md) | group, leader, canary, cephadm, failover, bảng policy |
| 10 | [Notify](10-notify.md) | channels/receivers/groups/contacts, Telegram, mẫu tin thật |
| 11 | [Giao diện web](11-giao-dien-web.md) | các trang console, vai trò, bảo mật, reverse proxy nginx |
| 12 | [Log và lưu trữ](12-log-va-luu-tru.md) | file, schema SQLite, retention, sao lưu, kích thước |
| 13 | [Kiểm thử](13-kiem-thu.md) | bộ test, test ví dụ tài liệu, `simulate` |
| 14 | [Vận hành và xử lý sự cố](14-van-hanh.md) | health, bảng sự cố, nâng cấp, năng lực (số đo ở 19), hạn chế đã biết |
| 15 | [Cài đặt thủ công (chưa có .deb)](15-goi-deb.md) | bố cục cài đặt, systemd unit mẫu có hardening |
| 16 | [Flow `levels` và `states`](16-flow-levels-states.md) | vì sao có/không có tin, khởi động lại, `silence_existing`, No data |
| 17 | [CLI `alm`](17-cli-alm.md) | mọi lệnh, cờ, exit code, đầu ra thật |
| 18 | [Chuyển từ engine cũ](18-migrate-tu-ban-cu.md) | `alm config migrate`, không chuyển được gì, cutover, rollback |
| 19 | [Kiểm thử và benchmark](19-kiem-thu-va-benchmark.md) | chạy test, bench, e2e, quy trình máy lab, số đo thật |

## Tra nhanh

| Tôi muốn… | Xem |
|---|---|
| kiểm tra config trước khi chạy | [02 §3](02-cai-dat-va-chay.md#3-kiểm-tra-cấu-hình-trước-khi-chạy) |
| một rule nhiều ngưỡng 75/90, có đệm hysteresis | [05 §2, §4](05-viet-rule.md#2-rule-levels-số-so-với-ngưỡng) |
| ngưỡng khác nhau theo cluster/pool | [05 §5](05-viet-rule.md#5-overrides-ngưỡng-khác-nhau-theo-label) |
| cảnh báo mã HTTP | [06 §1](06-rule-mau.md#1-http), [05 §3](05-viet-rule.md#3-rule-states-giá-trị-rời-rạc) |
| chống spam khi node chết | [06 §4](06-rule-mau.md#4-node-down-cha-và-rule-con) |
| gửi theo severity (critical lên nhóm khác) | [05 §9](05-viet-rule.md#9-notify-contacts-runbook) |
| gửi vào topic Telegram | [10 §1, §3](10-notify.md#1-notifyyml) |
| hiểu vì sao có / không có tin | [16 §4](16-flow-levels-states.md#4-vì-sao-tin-được-gửi--không-được-gửi), [14 §3](14-van-hanh.md#3-bảng-sự-cố-thường-gặp) |
| restart có làm báo lại không | [16 §5](16-flow-levels-states.md#5-khi-engine-khởi-động-lại) |
| tạm tắt cảnh báo khi bảo trì | [08 §3](08-chong-spam.md#3-silence), [09 §5](09-nguon-du-lieu.md#5-grace-group-down-bảo-trì) |
| cephadm (3 Prometheus, 1 con có data) | [09 §3](09-nguon-du-lieu.md#3-canary-và-trường-hợp-cephadm) |
| sao lưu / khôi phục DB | [12 §5](12-log-va-luu-tru.md#5-sao-lưu-và-khôi-phục) |
| tra một lệnh `alm` / exit code | [17](17-cli-alm.md) |
| chuyển từ engine cũ | [18](18-migrate-tu-ban-cu.md) |
| số đo hiệu năng (loop, RSS) | [14 §5](14-van-hanh.md#5-năng-lực), [19 §3.1](19-kiem-thu-va-benchmark.md#31-số-đo-đã-có-điều-kiện-ghi-rõ-không-ngoại-suy-ra-ngoài-chúng) |
| đặt console sau nginx HTTPS | [11 §7](11-giao-dien-web.md#7-reverse-proxy-ví-dụ-nginx-chưa-kiểm-chứng) |
| hạn chế/bug đã biết của code | [14 §7](14-van-hanh.md#7-hạn-chế-đã-biết-của-code-hiện-tại) |

## Quy ước thuật ngữ

- **loop / tick**: một lần engine chạy, cách nhau `interval` giây; mỗi rule được đánh giá theo `every` của nó.
- **series**: một chuỗi số liệu Prometheus xác định bởi bộ nhãn; mỗi series xấu là một entry trong DB.
- **band**: mức hiện tại của series (ngưỡng đã đạt hoặc state xấu).
- **N**: số mẫu liên tiếp `max(1, ceil(for / every))`.
- `<project>`: tên project (`config/<project>/`), ví dụ `vng`.
