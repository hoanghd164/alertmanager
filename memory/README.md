# memory/ — trí nhớ dự án cho các phiên chat sau

Mục đích: một model mới mở chat là làm tiếp được, không cần đọc lại lịch sử chat hay toàn bộ code.

| File | Nội dung | Khi nào cập nhật |
|---|---|---|
| [MEMORY.md](MEMORY.md) | Dự án là gì, file nào làm gì, môi trường, quy mô hạ tầng, quyết định đã chốt, **trạng thái hiện tại**, **nhật ký** | Cuối mỗi chat có thay đổi |
| [LOGIC.md](LOGIC.md) | Flow 1 loop, state machine của 1 series, các dạng compare, các trường của entry, anti-spam, chọn endpoint | Khi đổi hành vi engine |
| [REVIEW.md](REVIEW.md) | Các lần review: phát hiện, mức độ, trạng thái (open/fixed/won't fix) | Sau mỗi review / mỗi lần sửa lỗi |
| [CLI_DESIGN.md](CLI_DESIGN.md) | Thiết kế CLI `tgalert`: cây lệnh, mã health, output mẫu | Khi đổi thiết kế CLI |
| [WEB_DESIGN.md](WEB_DESIGN.md) | Thiết kế giao diện web mới + mock-up (`web-mockup/`) | Khi đổi thiết kế web |
| [PLAN.md](PLAN.md) | Kế hoạch theo giai đoạn, câu hỏi chờ người dùng chốt | Khi chốt quyết định / xong giai đoạn |

Thứ tự đọc cho chat mới: `MEMORY.md` (mục 6 Trạng thái + 8 Nhật ký) → `PLAN.md` → `REVIEW.md` → `LOGIC.md` khi cần sửa engine.

Quy ước:
- Ghi ngày tuyệt đối (YYYY-MM-DD), không ghi "hôm qua", "tuần trước".
- Mỗi lỗi trong REVIEW.md có mã (A1, C3, …) để nhật ký và commit tham chiếu.
- Không ghi secret (token, password) vào đây.
- Thư mục này là tài liệu nội bộ: không đóng vào gói `.deb` / release.
