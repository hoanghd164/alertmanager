# 03 · Quản lý project

## 1. Project là gì

Một project là thư mục `config/<tên>/` có file `main.yml`. Mỗi project có riêng:

- nguồn dữ liệu (các group Prometheus),
- rule và mặc định cho rule,
- `notify.yml` (bot, receiver, group, contacts),
- DB `db/<tên>.sqlite` (state, events, lịch sử endpoint, silences, users),
- log `log/<tên>.log`,
- một process engine.

Dùng nhiều project khi có nhiều môi trường độc lập (prod, staging) hoặc nhiều nhóm vận hành nhận cảnh
báo riêng. State của các project không liên quan nhau.

Tên project: chữ, số, `-`, `_`, `.`; bắt đầu bằng chữ/số; tối đa 41 ký tự; `shared` là tên dành riêng.

## 2. Registry `config/projects.yml`

```yaml
default: vng                  # project web mở đầu tiên
projects:
  vng:  {enabled: true}       # supervisor chạy engine cho project này
  stg:  {enabled: true}
  demo: {enabled: false}      # có cấu hình nhưng không chạy
web:                          # tuỳ chọn web, dùng chung cho mọi project
  title: Alertmanager
  language: en                # en | vi
  theme: auto                 # auto | light | dark
```

| Khoá | Ý nghĩa |
|---|---|
| `default` | project được chọn sẵn khi mở web / CLI không có `-p` |
| `projects.<tên>.enabled` | `true` = supervisor chạy engine cho project này |
| `web.title` | tên hiện trên thanh trên (1-80 ký tự) |
| `web.language` | ngôn ngữ mặc định (`en`, `vi`) |
| `web.theme` | `auto`, `light`, `dark` |

Quy tắc tự động của `alm/projects.py`:

- File được tạo ở lần dùng đầu từ các thư mục có `main.yml` trong `config/`; project nào cũng ở trạng thái
  tắt trừ khi chỉ định.
- Thư mục thêm tay xuất hiện trong registry ở trạng thái tắt; thư mục bị xoá tay biến khỏi registry.
- Ghi registry dùng khoá `fcntl` (`config/.projects.lock`) + ghi atomic.
- Tài khoản đăng nhập web không còn nằm trong `projects.yml`: lưu ở bảng `users` của SQLite
  (xem [11](11-giao-dien-web.md)). `set_auth` trong `projects.py` là phần còn lại của bản cũ.

## 3. Tạo, sao chép, xoá

| Thao tác | Hành vi (từ `projects.py`) |
|---|---|
| tạo từ mẫu trống | tạo `main.yml` + `notify.yml` + `rules/common.yml` tối thiểu; project ở trạng thái **tắt** |
| tạo bằng sao chép | `shutil.copytree` toàn bộ thư mục nguồn, bỏ `.backup`, `.lock`, `*.tmp`, `._*`; ở trạng thái tắt. Sao chép cả `notify.yml` (có bot token), nhớ sửa receiver |
| xoá | phải tắt trước; thư mục được **chuyển** vào `config/.trash/<tên>.<yyyymmdd-hhmmss>`, không xoá hẳn. DB `db/<tên>.sqlite` không bị đụng tới |
| đặt mặc định / bật / tắt | sửa `default` / `enabled` trong `projects.yml`; supervisor đọc lại registry định kỳ (chưa kiểm chứng: supervisor chưa có code) |

Chặn thoát khỏi thư mục config: tên project được kiểm bằng regex và đường dẫn đã resolve phải nằm trong
`config/` (`project_dir()`); `config_files` chỉ cho phép đường dẫn tương đối trong thư mục project hoặc
`../shared/`, đuôi `.yml/.yaml` (`safe_config_path`).

## 4. File dùng chung giữa project

`config/shared/*.yml` có thể được nhiều project nạp:

```yaml
# main.yml của project
default:
  config_files: [rules/common.yml, ../shared/latency.yml]
```

- Khi `config_files` có mặt, **chỉ** các file liệt kê được nạp (không quét `rules/`).
- Khi không có `config_files` (hoặc `[]`), nạp mọi `rules/*.yml` theo thứ tự tên.
- Rule inline trong `main.yml` (`rules:` ở top level) được nạp trước, rồi tới các file.
- `id` rule phải duy nhất trong **một project** (lint báo lỗi nếu trùng giữa các file).

## 5. Xoá project và state

Xoá thư mục project không xoá `db/<tên>.sqlite`. Muốn dọn: tắt engine, xoá file DB (cùng `-wal`, `-shm`)
khi chắc chắn không cần lịch sử endpoint (bảng `endpoint_events` không bao giờ tự dọn).

## 6. Quản lý bằng CLI và web

```bash
alm project list                                # PROJECT / ENABLED / DEFAULT
alm project create q [--copy-from p]            # thư mục mới ở trạng thái TẮT (copy cả notify.yml có token)
alm project enable q | disable q | default q    # sửa projects.yml; supervisor áp dụng khi đọc lại registry
```

Tên project phải khớp `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` (sai ⇒ exit 3). `alm project delete NAME --yes` (mặc định chỉ chạy thử; project phải đang tắt) và web (Settings → Projects) chuyển thư mục vào
`config/.trash/<tên>.<yyyymmdd-hhmmss>`. Trên web (Settings → Projects): bật/tắt, đặt mặc định, tạo (trống hoặc sao chép), xoá; ô **Project** ở sidebar đổi project đang xem
([11](11-giao-dien-web.md)). Đầu ra mẫu: [17 §11](17-cli-alm.md#11-quản-trị).
