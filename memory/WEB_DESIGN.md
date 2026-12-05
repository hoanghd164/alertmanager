# WEB_DESIGN — giao diện console mới (mock-up v1, 2026-12-05)

Mock-up tĩnh (HTML/CSS/JS thuần, không build, không CDN) trong `web-mockup/`; ảnh chụp trong `web-mockup/shots/`.
Chụp lại: `scratchpad/shoot.sh` (Chrome headless; mobile chụp qua iframe 390px vì Chrome headless có cửa sổ tối thiểu ~500px).
Mock-up CHƯA nối engine; code thật sẽ thay `assets/app.js` (shell, data giả) bằng template server + API.

## Quyết định thiết kế (người dùng đưa ảnh mẫu "FinOps": sidebar navy trái + topbar + card phẳng)
- Layout: sidebar navy trái (desktop 244px → tablet chỉ icon 74px → mobile off-canvas + nút hamburger), topbar có tiêu đề, search (phím `/`), đổi theme, nút panel, chuông.
- Panel phải = **drawer** trượt từ phải, 3 tab: Details (chi tiết dòng đang chọn) / Docs (ghi chú trang) / Live (sự kiện). Mở bằng nút panel hoặc click 1 dòng bảng.
- Theme: biến CSS `:root` (light) + `[data-theme=dark]`; 4 màu nhấn (`data-accent` blue/teal/violet/orange); lưu localStorage; `?theme=dark` để test.
- Màu trạng thái cố định: crit đỏ, warn cam, ok xanh lá, info xanh dương, nodata tím, gray cho inhibited/silenced.
- **Partial reload**: mọi thao tác lọc/phân trang/đổi tab chỉ thay nội dung khung bảng (`reload(target, render)`: làm mờ + progress bar mỏng trên cùng + đổi HTML của đúng khung), không load lại trang. Bản thật: dùng `fetch` JSON hoặc HTML fragment (`/ui/alerts/table?kind=crit&page=2`) rồi thay `innerHTML` của khung; cùng pattern, không cần framework.
- Responsive: ≥1280 2 cột (nội dung + cột phải 360px); ≤1280 cột phải xuống dưới; ≤1100 sidebar icon; ≤760 một cột, **bảng thành card xếp dọc** (td có `data-label`).
- Bảng: mọi `<td>` có `data-label` (bắt buộc cho mobile). Click dòng → drawer Details.
- Nút cuối drawer luôn có khối "Same from the CLI" (lệnh `alm` tương ứng) để người dùng học CLI.
- Icon: sprite inline trong JS (`icon(name)`), dùng `<i data-i="name">` rồi `hydrate()` (file:// không cho `<use href=file.svg>`).
- Font: system stack (Inter nếu có) — chạy offline.

## Trang đã làm (v1 + v2, 2026-12-05)
Batch 1 (khung): login · change-password · overview · logs · components · index.
Batch 2 (chức năng CRUD bấm được; dữ liệu mock lưu localStorage key `am-mock-v2`, nút "Reset demo data" ở Settings → Maintenance):
- **rules.html**: danh sách (bật/tắt, lọc, tìm), editor rộng (id/title/type levels|states, PromQL + test query, levels / states thêm-xoá dòng, unit, hysteresis, for/repeat/every, groups, on_absent + nodata_expire, depends_on + match_on, notify warning/critical, contacts, message, runbook), tab YAML (xem file sẽ ghi) / Lint (lỗi chặn lưu, cảnh báo cho phép) / Simulate (giả lập giá trị, không cần Prometheus); nhân bản, xoá (cảnh báo rule con phụ thuộc), import/export YAML.
- **notify.html**: tab Bots (token masked, proxy, test getMe) · Receivers (bot + chat id + topic, kiểm tra topic dương) · Groups (nhiều receiver, chặn xoá khi rule đang dùng) · Contacts; test gửi; YAML notify.yml hiển thị bên dưới (token che).
- **endpoints.html**: thẻ theo group (leader, canary, endpoints: thêm/sửa/xoá, bảo trì + kết thúc, probe), thêm/sửa/xoá group; tab Targets (summary, down, coverage), History (đổi endpoint), Stability.
- **silences.html**: thêm/sửa/xoá/expire, preview số series khớp. **alerts.html**: lọc, chọn nhiều → silence, drawer chi tiết + timeline.
- **testlab.html**: Rule simulation, Scenario cha→con (depends_on), Send [TEST].
- **settings.html**: Engine, Anti-spam, Sender, Datasource policy (leader election), Logging, Health, Console; Projects (bật/tắt, default, tạo, xoá→.trash); Users (chỉ đọc, quản lý bằng CLI); Maintenance (backup DB, orphans/prune, reset state có gõ RESET, danger zone).
Simulator (`crud.js: simulate`) mô tả đúng ngữ nghĩa thiết kế mới (for, hysteresis, nodata, band step-down) — KHÔNG phải code engine; engine thật phải viết lại theo LOGIC/PLAN rồi dùng cùng bộ ca này làm test.
Dữ liệu mẫu dùng token/chat id GIẢ (`1000000001:AAFAKE-…`). Không bao giờ chép token thật vào mock-up.

## Còn lại
EN/VI thật (nút EN/VI hiện chỉ minh hoạ), a11y (focus ring, aria cho drawer/modal), phân quyền viewer vs admin trên UI, trang Projects/Users riêng nếu cần, editor YAML thô cho Settings.

## Việc kỹ thuật khi làm bản thật
- C1–C8 trong REVIEW.md (auth fail-open, CSRF, lock ghi YAML, che token…) làm cùng.
- Giữ web đọc SQLite `mode=ro`; thay đổi ghi vào bảng `control` như CLI (một đường duy nhất).
- Stack đề xuất: Flask + Alpine (đang dùng) hoặc fetch thuần; không thêm bundler.
