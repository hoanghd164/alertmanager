# 11 · Giao diện web (console)

Console là một ứng dụng Flask (`alm/web/app.py`) phục vụ JSON API (`/api/...`) và các trang tĩnh (`alm/web/static/*.html` + `assets/*.js`,
không build, không CDN, chạy offline). Mọi route là lớp bọc mỏng trên `alm/service.py` (cùng lớp mà [CLI `alm`](17-cli-alm.md) dùng), nên
mọi thao tác trên web đều có lệnh CLI tương ứng ([17](17-cli-alm.md); một số panel có khối "Same from the CLI"). Chiều ngược lại: **quản lý user** (thêm, đổi mật khẩu, khoá, xoá) chỉ có trên CLI; web chỉ cho mỗi người đổi mật khẩu của mình.

Mô tả dưới đây lấy từ code của `alm/web/` (các bản mock-up thiết kế đã được gỡ khỏi repo).

## 1. Chạy

```bash
alm web                         # 127.0.0.1:8080
alm web --host 127.0.0.1 --port 8080
```

- Cần `flask`. Có `waitress` thì dùng (8 thread); không thì máy chủ threaded của werkzeug (chỉ hợp tải nhẹ).
- Mặc định bind `127.0.0.1`. Mở ra ngoài **chỉ** qua reverse proxy HTTPS (§7).
- `/` chuyển tới `/overview.html`. Trang chưa đăng nhập chuyển tới `/login.html?next=...`.
- Web đọc SQLite chỉ-đọc, ghi vào bảng `control`/`silences`/`users` và các file YAML qua `alm.config` (có backup, hot reload); engine là bên duy nhất ghi state.
- Có thể chạy web mà không có engine: các trang hiện "engine not running", thao tác `control` xếp hàng chờ.

## 2. Đăng nhập, vai trò, mật khẩu

| Điều | Hành vi |
|---|---|
| Tài khoản đầu tiên | nếu bảng `users` (DB của project mặc định) rỗng, web tạo **`admin` / `admin`** với cờ *must change* và ghi cảnh báo vào log |
| Đổi mật khẩu lần đầu | tài khoản *must change* chỉ gọi được `/api/me`, `/api/password`, `/api/logout`; mọi trang khác chuyển tới `change-password.html` |
| Chính sách mật khẩu | ≥ 12 ký tự, có chữ hoa, chữ thường, chữ số; không phải `admin` hoặc tên user; khác mật khẩu cũ (tối đa 256 ký tự) |
| Vai trò `admin` | đọc + ghi mọi thứ |
| Vai trò `viewer` | chỉ đọc. Mọi request ghi (trừ đổi mật khẩu/đăng xuất của chính mình) trả 403 `read-only account`; nút ghi bị ẩn hoặc vô hiệu; Test lab chỉ đọc |
| Quản lý user | **chỉ bằng CLI** (`alm user add|passwd|del|lock|unlock`, [17 §11](17-cli-alm.md#11-quản-trị)); trang Settings chỉ liệt kê |
| Khoá đăng nhập | 5 lần sai liên tiếp khoá cặp (user, IP) và khoá riêng theo IP 60 s, trả 429 + `Retry-After`; KHÔNG có khoá toàn cục theo user: bộ đếm theo user (50 lần/10 phút) chỉ ghi cảnh báo `possible password spraying on <user>` vào log và event `audit`, nên kẻ tấn công từ xa không thể khoá admin thật; tài khoản bị khoá thủ công trả cùng lỗi "sai mật khẩu" (không lộ mật khẩu đúng hay sai); bộ đếm nằm trong bộ nhớ tiến trình (restart là reset); `alm user unlock` chỉ reset bộ đếm của chính tiến trình CLI đó, KHÔNG xoá khoá đang nằm trong tiến trình web (chờ hết 60 s hoặc restart web); tên user do client gửi được làm sạch (repr, bỏ ký tự điều khiển, cắt 64 ký tự) trước khi ghi log/audit |
| Hết phiên | phiên hết hạn sau 12 giờ không hoạt động, và tối đa 7 ngày kể từ lúc đăng nhập dù vẫn đang dùng (`SESSION_MAX_SECONDS`, hết hạn thì 401 và phải đăng nhập lại); viewer thấy `/api/status`, `/api/overview`, kết quả debug-token đã bị rút gọn đường dẫn tuyệt đối về tên file (không lộ cách cài đặt), `GET /api/users` của viewer chỉ trả tài khoản của chính họ; debug token không đọc được `pragma_*` trong SQL; kết quả SQL debug cắt ở 4 MiB (`truncated=true`); `/api/ext/*`: sai token/project quá 30 lần/phút từ một IP bị 429, log cảnh báo tối đa 1 dòng/IP/phút; đổi mật khẩu/khoá/xoá user làm mọi phiên cũ của user đó mất hiệu lực (cookie gắn với dấu vân tay của password hash) |

Đăng nhập sai không phân biệt "sai tên" hay "sai mật khẩu" (cùng thông báo `invalid username or password`).

## 3. Bố cục chung

- **Sidebar** (trái): Overview, Alerts (kèm số alert đang firing), Rules, Endpoints & targets, Notify, Silences, Logs, Test lab, Settings, UI components. Dưới cùng:
  ô **Project** (đổi project, nhớ trong `localStorage`; chỉ liệt kê project `enabled`), trạng thái engine (`engine up 3d 4h · loop 30s` hoặc `engine not running`), người dùng, đổi mật khẩu, đăng xuất.
- **Topbar**: tiêu đề trang, ô tìm kiếm (phím **`/`** để nhảy vào; Enter chuyển sang trang Alerts với `?q=`), nút **EN/VI**, nút **theme**, nút **panel**.
- **Panel phải (drawer)**, 3 tab: *Details* (chi tiết dòng đang chọn; click một dòng bảng để mở), *Docs* (ghi chú của trang), *Live* (30 sự kiện gần nhất). Phím **Esc** đóng modal/drawer.
- **Partial reload**: lọc, phân trang, đổi tab, làm mới chỉ thay nội dung đúng khung bảng (làm mờ + thanh tiến trình mỏng trên cùng), không tải lại trang; kết quả đến muộn của yêu cầu cũ bị bỏ. Overview và Alerts tự làm mới mỗi 30 s khi tab đang hiện và không có hộp thoại mở; Logs có *Live tail* poll 2 s.
- **Responsive**: ≥ 1280 px hai cột; hẹp dần thì sidebar thu thành icon, rồi menu hamburger; ≤ 760 px bảng thành thẻ xếp dọc.
- **Thao tác nguy hiểm** luôn qua hộp xác nhận kèm cảnh báo hậu quả (xoá rule/group/project, reset state, đóng im lặng, xoá silence...); reset state đòi gõ `RESET`.

### Ngôn ngữ và theme

- **i18n**: EN (khoá) và VI (từ điển thật, `assets/i18n.js`). Nút EN/VI đổi và nhớ trong `localStorage` (`alm-lang`) rồi tải lại trang; chưa chọn thì lấy `web.language` trong `projects.yml`.
  Chuỗi nào thiếu bản dịch VI thì hiện nguyên văn tiếng Anh.
- **Theme**: `light` / `dark` / `auto` (theo hệ điều hành); nút topbar đổi sáng/tối, nhớ trong `localStorage` (`alm-theme`); `?theme=dark` để thử; chưa chọn thì lấy `web.theme`. Màu nhấn (`alm-accent`) đổi ở trang UI components.
- `localStorage` có thể bị chặn (cửa sổ riêng tư): console vẫn chạy, chỉ không nhớ lựa chọn.

**Chuông "New alerts"** (thanh trên, mọi trang): số alert mới bạn chưa đọc (alert mới, nặng hơn, no data, flapping, cả group datasource mất). Silenced, baseline im lặng và đã Acknowledge không tính. Mở chuông để xem, bấm một dòng (hoặc mở alert đó ở bảng) là đã đọc; **Mark all read** xoá hết. Alert đã hồi phục hiện thành dòng **Resolved** (viền xanh, tính vào số chưa đọc nhưng không bật popup). Hàng nút lọc **All / Critical / Warning / Info / No data / Resolved** (mở trang luôn ở All; All là mọi alert chưa đọc theo thời gian, mỗi alert một dòng với trạng thái mới nhất); khi đang lọc, nút đọc chỉ đánh dấu các mục của loại đó. Trong bảng Alerts, dòng chưa đọc có nhãn **NEW**; tab trình duyệt hiện số `(n)`; có alert mới thì hiện popup nhỏ (kiểm tra mỗi 20 s). Trạng thái đọc lưu theo từng user và từng project; lần đầu dùng tính 24 giờ gần nhất.

**Timeline của một alert** (bấm vào alert ở bảng Alerts, Overview hoặc chuông): bảng chi tiết hiện vài bước gần nhất, nút **Full timeline** mở cửa sổ gồm luồng diễn tiến, biểu đồ giá trị kèm ngưỡng, và bảng từng bước (giá trị, số lần đo đã đạt, có gửi tin không). Engine ghi: bắt đầu xấu, nổ, đổi mức, những lần chuyển **chưa đủ `for`** nên bị bỏ qua, resolved. Chỉ có từ lúc chạy bản này; alert mở từ trước chỉ hiện các lần đổi đã xác nhận. Spike ngắn không thành alert thì không lưu. Đường biểu đồ được hỏi Prometheus lúc xem (không lưu DB); không hỏi được thì nối các điểm đã ghi. Resolve xong vẫn xem được trong `timeline_keep` (Settings, mặc định `7d`): chip **Closed** ở trang Alerts liệt kê mọi đợt đã resolve trong thời gian đó (mới nhất trước, mỗi đợt một dòng, không có ô chọn), bấm vào mở timeline; hoặc qua dòng Resolved trong chuông. Menu bên trái không còn đếm tổng alert (đã có chuông). Cửa sổ timeline có nút **Open rule** (góc trên) mở thẳng rule của alert đó để sửa, vd đổi ngưỡng (viewer chỉ xem; rule đã xoá thì không có nút).

**Mốc sửa rule trong timeline:** nếu rule bị sửa (ngưỡng, `when`, hysteresis, `for`, query, states) trong lúc alert đang mở, timeline có bước **Sửa rule** kèm cũ → mới (vd `warning > 75 → warning > 85`), biểu đồ vẽ vạch dọc tại thời điểm đó và ngưỡng trước/sau. Khi alert resolve (hoặc đổi mức) **do** sửa ngưỡng, cửa sổ có thêm dòng cảnh báo giải thích: giá trị lúc đó vẫn xấu theo ngưỡng cũ. Áp cho sửa từ web lẫn sửa tay file (kể cả lúc engine đang tắt). Không ghi lại được các lần sửa trước khi chạy bản này. Timeline không ghi ai sửa (xem trang Logs, loại `audit`). Tin Telegram Resolved không đổi.

## 4. Các trang

| Trang | Làm gì | Ghi chú |
|---|---|---|
| **Overview** `overview.html` | thẻ: alert đang mở (firing/critical/warning), sức khoẻ datasource (leader, latency, endpoint cooldown), thời gian loop (p95, queue); biểu đồ alert theo cluster; bảng alert đang mở có lọc theo mức/tìm; sức khoẻ từng group; sự kiện gần đây; chọn khoảng 1 h / 6 h / 24 h / 7 ngày | 3 tab Alerts / Datasources / Rules; tự làm mới 30 s |
| **Alerts** `alerts.html` | mọi series engine đang theo dõi kèm trạng thái; lọc theo trạng thái, group, rule, mức, tìm; hai hàng nút lọc nhanh **Rule type** (chữ đầu của rule id: ceph, net, node…) và **Group**, kèm số lượng; bấm tiêu đề cột Severity / Rule / Group / Value / Since để sắp xếp (bấm lại đảo chiều, bấm lần ba về mặc định; màn hình hẹp dùng ô chọn sắp xếp); click dòng xem timeline; chọn nhiều dòng rồi **Silence selected** (mỗi series một silence, thời hạn 1 h / 4 h / 24 h / 7 ngày, có lý do) | tương đương `alm alert list|show`, `alm silence add` · **Acknowledge** (nút trong drawer hoặc **Acknowledge selected**, bắt buộc có lý do, tuỳ chọn hạn 1 h / 24 h / 7 ngày): alert đã biết ẩn khỏi All/Firing, xem ở chip **Acknowledged**, tự hết khi hồi phục; không đổi việc gửi tin |
| **Rules** `rules.html` | danh sách rule (bật/tắt, lọc, tìm id/title/query); **editor** (id ổn định, title, loại `levels` hoặc `states`, PromQL + nút *Test query*, bảng levels/states, unit, hysteresis, `for`/`every`/`repeat`, `groups`, `on_absent` + `expire`, `depends_on` + `match_on`, notify theo mức, contacts, message, runbook); tab **YAML** (file sẽ ghi) / **Lint** (lỗi chặn lưu, cảnh báo cho phép) / **Simulate** (giá trị giả, không cần Prometheus); nhân bản, xoá (cảnh báo rule con phụ thuộc, lưu backup), **Import YAML** (khi gõ/dán, sau 400 ms gọi `POST /api/rules/check-yaml`: hiện "YAML OK · N rule" hoặc lỗi cú pháp "dòng L, cột C" và lỗi/cảnh báo từng rule, tối đa 8 dòng; nút Import bị khoá khi có lỗi cú pháp hoặc lỗi rule, chỉ cảnh báo thì vẫn nhập được; lint trước; một lần backup + một lần reload cho cả lô; id đã có bị bỏ qua trừ khi chọn overwrite; lỗi từng rule hiện đủ id + lý do; tối đa 500 rule, từ chối YAML dùng quá nhiều alias), **Export** | ghi vào file rule có backup rồi hot reload; *Test query* (admin) chạy query đang gõ, chưa cần lưu, và hiện tối đa 10 series thật dưới ô query: giá trị, mức theo rule, mọi label, cảnh báo label mà `message`/`title`/`show_labels`/`match_on` dùng nhưng không series nào có; query đang rỗng thì hiện một series ví dụ trong 7 ngày qua (viewer chỉ xem được số series của query đã lưu). Tương đương `alm rule ...` |
| **Endpoints & targets** `endpoints.html` | tab **Datasources** (thẻ theo group: leader, canary, từng endpoint; thêm/sửa/xoá group và endpoint, ưu tiên, ghi chú, **bảo trì** + kết thúc, **Probe**), **Targets** (ô **Look up a host**: một host thuộc target nào, rule cha nào giám sát; tổng up/down theo job, đang down, **Coverage**: job không có rule cha; job mà rule không có matcher `job` hiện **unknown** kèm danh sách rule có thể áp dụng, không báo động), **History** (đổi leader, giữ vô hạn), **Stability** (khả dụng %, tỉ lệ leader, số lần đổi, latency p95, verdict) | tương đương `alm endpoint ...`, `alm target ...`; xoá group đóng alert của nó **im lặng** |
| **Notify** `notify.html` | tab **Bots** (token che, proxy, nút *Check getMe*), **Receivers** (bot + chat id + topic), **Groups** (nhiều receiver; chặn xoá khi rule đang dùng), **Contacts**; nút **Send test** (gửi tin thật); hiển thị YAML `notify.yml` (token che) | token chỉ ghi vào `notify.yml`, không bao giờ trả lại qua API; để trống khi sửa = giữ token cũ. Tương đương `alm notify ...` |
| **Silences** `silences.html` | thêm/sửa/xoá/**Expire now**; nhập rule (regex) + label (regex) + thời hạn; **preview** số series khớp trước khi lưu; hiện số lần chặn (`hits`) | silence hết hạn: alert tiếp tục gửi ở loop sau, nhưng alert bị nuốt không tự báo lại nếu band không đổi ([08 §3](08-chong-spam.md#3-silence)). Tương đương `alm silence ...` |
| **Logs** `logs.html` | đọc log `engine` / `supervisor` / `web` (chỉ đọc): lọc mức, tìm (chuỗi con, không phân biệt hoa thường; không dùng regex để tránh ReDoS), *Live tail* (không mất dòng cùng giây, giữ tối đa 5000 dòng ở trình duyệt), *Wrap* | giới hạn 2000 dòng/lần; nguồn `web` đọc `log/web.log`. Tương đương `alm logs` |
| **Test lab** `testlab.html` | *Rule simulation* (giá trị giả qua state machine thật, như `alm rule simulate`), *Scenario parent → child* (như `alm sim`), *Send a [TEST] message* (gửi thật tới receiver/group) | mô phỏng không đụng Prometheus và state thật; viewer chỉ đọc |
| **Settings** `settings.html` | mục **Engine**, **Anti-spam** (digest, flapping, baseline, band step-down), **Sender** (Telegram: workers, pacing, queue, proxy), **Datasource policy** (bầu leader), **Logging**, **Health** (healthcheck), **Console** (tiêu đề, ngôn ngữ, theme mặc định); **Projects** (bật/tắt, đặt mặc định, tạo, copy, xoá → `config/.trash`); **Users** (chỉ đọc); **Maintenance** (kiểm config, **Export config** tải 1 file `.tar.gz` gồm `main.yml`, `notify.yml`, mọi file rule, `projects.yml` (project bật/tắt, mặc định, tiêu đề/ngôn ngữ/theme console; đã bỏ tài khoản console cũ) + MANIFEST — không gồm DB; **Restore config from file** nạp lại file tar đó vào project đang chọn (xem trước danh sách Mới/Thay đổi/Sẽ xoá rồi xác nhận; file cũ vào `.backup`; chỉ áp title/language/theme của `projects.yml`, không đổi project nào đang bật; không đụng DB/user), chứa bot token nên chỉ admin và có audit; sao lưu DB, vacuum, orphans/prune, reset state gõ `RESET`, vùng nguy hiểm, trong đó **Restore default config** (gõ `RESET`): đưa project đang chọn về mặc định — settings mặc định, không datasource, notify trống, chỉ 1 rule `node-down` (`up`) đang tắt cho tới khi có receiver, làm trống state alert và log engine của project; file cũ vào `.backup`; giữ tên project, user, token và việc project nào đang bật) | đây là khối `default:` của `main.yml`; lưu có validate + backup. Mục không hot reload (xem [04](04-cau-hinh.md) cột "Nóng") cần restart engine |
| **UI components** `components.html` | thư viện thành phần giao diện dùng chung (badge, nút, form, hộp xác nhận, toast, drawer, theme/accent) | trang tham chiếu cho người phát triển; không đổi cấu hình |
| **Login / Change password** | xem §2 | |

## 5. Cấu hình console (`projects.yml`, khoá `web:`)

```yaml
web:
  title: Alertmanager        # tiêu đề hiện ở sidebar và tab trình duyệt (1-80 ký tự)
  language: en               # en | vi - ngôn ngữ mặc định khi trình duyệt chưa chọn
  theme: auto                # auto | light | dark
  cookie_secure: false       # true: cookie phiên có cờ Secure (bắt buộc khi qua HTTPS)
  trust_proxy: false         # true: tin X-Forwarded-For/Proto/Host của reverse proxy (1 tầng)
```

`title`, `language`, `theme` sửa được ở Settings → Console. `cookie_secure` và `trust_proxy` **chỉ sửa tay** trong file và cần **restart `alm web`** (đọc một lần lúc khởi động).

## 6. Bảo mật

| Lớp | Cơ chế |
|---|---|
| Xác thực | fail-closed: lỗi khi xác thực = 503 và xoá phiên, không bao giờ cho qua; mọi `/api/*` (trừ `login`) cần phiên |
| Phiên | cookie `alm_session` ký (`HttpOnly`, `SameSite=Lax`, `Secure` theo §5), khoá ký 32 byte ngẫu nhiên lưu ở `db/.web_secret` (mode `0600`, tạo lần đầu; mất file hoặc file rỗng/cắt cụt sau crash thì được tạo lại tự động, mọi phiên cũ hết hiệu lực); hết hạn sau 12 h không hoạt động |
| CSRF | request ghi phải có `Content-Type: application/json`, `Origin` (nếu có) cùng host (`Origin: null` bị từ chối) **và** header `X-ALM-CSRF` bằng token của phiên (lấy từ `/api/me`) |
| Mật khẩu | `scrypt` (N=2^14, r=8, p=1) + salt; so sánh hằng thời gian; hash không bao giờ ra API/log |
| Throttle | 5 lần sai → khoá 60 s theo cặp (user, IP) và theo IP; thêm bộ đếm theo user 50 lần/10 phút chỉ để cảnh báo (log WARNING + event audit), không khoá. **Đứng sau proxy mà không bật `trust_proxy` thì mọi người cùng một IP** (một người gõ sai 5 lần là khoá cả nhóm 60 s): mỗi lần đăng nhập sai ghi log WARNING `login failed user=... ip=...`, kèm cảnh báo nếu thấy header `X-Forwarded-For` mà `trust_proxy` đang tắt |
| Header | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, CSP chặt (`default-src 'none'`, script/style chỉ `'self'`), `Cache-Control: no-store` cho `/api/*` |
| Đầu vào | body ≤ 1 MB; tên project/regex/tham số được kiểm; project lạ trả 404 trước khi tới service; đường dẫn tĩnh bỏ qua file ẩn |
| Lỗi | không trả stack trace; lỗi nội bộ chỉ ghi log |
| `until` của silence / maintenance | HTTP 400 nếu không phải thời điểm hợp lệ, nếu **không nằm trong tương lai**, hoặc **xa hơn 10 năm**; chỉ `forever` / `true` / `indefinitely` là không giới hạn. Sửa silence (PUT) mà không đổi `until` (UI không gửi trường này) thì giữ nguyên giá trị cũ và không kiểm lại, nên silence `forever` vẫn đổi được lý do. Form nhập `YYYY-MM-DD HH:MM` từ chối ngày không tồn tại (31/02) và giờ không có do đổi DST |
| Viewer | `/api/logs`, `/api/events`, `/api/health`, `/api/overview`, `/api/config/check` chỉ trả tên file (không có thư mục) cho đường dẫn tuyệt đối; `/api/settings` và `/api/notify` che token, và che `://user:pass@` trong mọi chuỗi; `user:pass@host` không có scheme chỉ bị che dưới khoá giống endpoint (chứa proxy, url, uri, endpoint, addr, host, dsn), nên văn bản tự do như `job:node@host` giữ nguyên (admin cũng thấy `://user:pass@` bị che trong `/api/settings`) |
| Editor rule: notify | khi `rule_defaults.notify` là map, editor giữ `notify` của rule ở dạng map (không gộp thành chuỗi) nên mức `critical` mặc định vẫn được merge; chuỗi thuần chỉ giữ nguyên là chuỗi |
| Live tail | `GET /api/logs?after=<ts>&meta=1` trả `{items, truncated}`; `truncated` = log có hơn 5000 dòng mới nên một số dòng đã bị bỏ (UI hiện cảnh báo); trình duyệt khử trùng theo (ts, seq, hash dòng đầu); `Esc` đóng popover trợ giúp trước, nhấn lần nữa mới đóng hộp thoại |
| Nhật ký | mỗi thao tác ghi được ghi một sự kiện `audit` (`user METHOD path project=...`), **không** ghi nội dung request (có thể chứa token) |
| Bí mật | bot token luôn bị che (`123456...UVWX`) trong API, CLI và YAML hiển thị |

Tài khoản `admin/admin` tồn tại từ lúc `alm web` khởi động lần đầu cho tới khi ai đó đăng nhập và đổi mật khẩu (API cũng từ chối mọi thao tác khác trong lúc đó, nhưng đăng nhập vẫn được bằng mật khẩu mặc định): đổi ngay, hoặc tạo trước tài khoản riêng bằng `alm user add` rồi `alm user del admin --yes` (chưa kiểm chứng quy trình này), và đừng mở cổng ra mạng trước khi đổi.
Đặt `web.cookie_secure: true` khi dùng HTTPS. TLS do reverse proxy làm; `alm web` không tự nói HTTPS.

## 7. Reverse proxy (ví dụ nginx, chưa kiểm chứng)

`projects.yml`:

```yaml
web: {cookie_secure: true, trust_proxy: true}
```

`/etc/nginx/conf.d/alm.conf` (ví dụ; chứng chỉ và `server_name` là của bạn):

```nginx
server {
    listen 443 ssl;
    server_name alm.example.com;
    ssl_certificate     /etc/ssl/alm/fullchain.pem;
    ssl_certificate_key /etc/ssl/alm/privkey.pem;

    client_max_body_size 1m;                 # khớp giới hạn 1 MB của web

    location / {
        proxy_pass         http://127.0.0.1:8080;
        proxy_set_header   Host              $host;
        proxy_set_header   X-Forwarded-For   $remote_addr;
        proxy_set_header   X-Forwarded-Proto $scheme;
        proxy_set_header   X-Forwarded-Host  $host;
        proxy_read_timeout 60s;
    }
}
server { listen 80; server_name alm.example.com; return 301 https://$host$request_uri; }
```

Lưu ý:

- Đặt `X-Forwarded-For` bằng `$remote_addr` (không nối thêm `$proxy_add_x_forwarded_for`) để client không giả IP; `trust_proxy` chỉ tin **một** tầng proxy.
- `Host` phải chuyển nguyên vẹn: kiểm tra `Origin` so với `Host`.
- Bật `trust_proxy: true` mà để `alm web` nghe ra ngoài (không phải `127.0.0.1`) cho phép ai kết nối thẳng giả header: giữ bind `127.0.0.1`.
- Console chạy dưới gốc `/` (đường dẫn tuyệt đối `/api/...`, `/login.html`); đặt dưới tiền tố (`/alm/`) chưa được hỗ trợ.

## 8. API

Danh sách route, mã lỗi và mô hình bảo mật: `memory/API.md` (thiết kế) và `alm/web/app.py` (thực tế). Lỗi luôn có dạng
`{"error": {"code", "message", "details"}}` với mã HTTP: `invalid` 400, `unauthorized` 401, `forbidden` 403, `not_found` 404, `conflict` 409, `unavailable` 503, `internal` 500,
`too_many_attempts` 429, `must_change_password` 403. Mọi route nhận `?project=NAME` (mặc định: project mặc định).

## 9. API truy vấn chỉ đọc cho máy client (`/api/ext/`)

Cho phép một máy khác chạy PromQL qua alm (cùng cổng 443 của console) để xem output, label, latency. **Mặc định tắt.**

1. **Settings → API truy vấn (chỉ đọc)** → bật **Cho phép truy vấn qua API** → Save (có hộp xác nhận). Key: `main.yml › default.query_api.enable`.
2. Thẻ **Token API** → **Tạo token**: đặt tên, chọn hạn (1 giờ đến 30 ngày; token nào cũng có hạn). Token chỉ hiện một lần, server chỉ lưu hash.
   **Thu hồi** có hiệu lực ngay. Tắt công tắc thì mọi token bị từ chối (403). Token theo từng project.

| Endpoint (chỉ `GET`) | Tham số |
|---|---|
| `/api/ext/groups` | |
| `/api/ext/query` | `query`, `time` |
| `/api/ext/query_range` | `query`, `start`, `end`, `step` (mặc định 1 giờ gần nhất) |
| `/api/ext/series` | `match`, `start`, `end` |

Chung: `Authorization: Bearer <token>`, `?project=`, `group` (không chọn thì thử lần lượt tới group có dữ liệu), `limit` (số series trả về, mặc định 100, tối đa 1000),
`timeout` (giây, mặc định 10, tối đa 30). Kết quả: `group`, `endpoint`, `took_ms` (thời gian Prometheus trả lời), `status`, `series_count`, `truncated`, `data`, `error` (lỗi PromQL).

Giới hạn: mặc định 60 request/phút mỗi token (đổi ở **Settings → API truy vấn → Requests per minute**, hoặc `query_api.rate_per_min`; `0` = không giới hạn, đặt lại sau khi dùng xong), query tối đa 4000 ký tự, khoảng thời gian tối đa 31 ngày, 1000 điểm mỗi series, câu trả lời tối đa 8 MB, tối đa 20 token.
Token **không đăng nhập được** vào console và không gọi được route nào khác; method khác `GET` bị trả 405. Mỗi query được ghi vào log `web` (tên token, IP, group, thời gian, query).
Token đọc được **mọi metric** của project (không lọc theo label): chỉ cấp cho người được phép xem toàn bộ.

### 9.1 Token phạm vi `debug` (đọc chính alm để debug)

Token có hai phạm vi, chọn lúc tạo: **metric** (như trên, chỉ Prometheus) và **debug** (metric **cộng** đọc log, alert, trạng thái và database của alm, giống những gì web/CLI hiển thị).
Phải bật thêm công tắc riêng **Settings → API truy vấn → Cho phép token debug** (`query_api.debug_enable`, mặc định tắt, có hộp xác nhận); công tắc này chỉ có tác dụng khi `query_api.enable` cũng bật. Token metric **không** gọi được `/api/ext/debug/*` (403). Hạn, thu hồi, rate limit dùng chung với token metric.

| Endpoint `/api/ext/debug/…` (chỉ `GET`) | Tương đương | Tham số |
|---|---|---|
| `status` | trang Overview (status + health) | |
| `alerts`, `alerts/<id>/timeline` | trang Alerts, timeline | `state`, `severity`, `rule`, `group`, `q`, `cat`, `sort`, `dir`, `limit`, `offset`; `episode` |
| `events` | trang Logs (loại sự kiện, gồm `audit`) | `kind`, `rule`, `group`, `limit`, `before_id` |
| `logs` | log file của alm | `source` (`engine`, `supervisor`, `web`), `level`, `q`, `limit`, `before` |
| `rules`, `rules/<id>` | trang Rules | |
| `silences`, `endpoints`, `targets`, `notify`, `settings`, `config-check` | các trang cùng tên (`targets` đọc cache của engine, `config-check` không probe mạng) | `active_only`; `since`, `group`, `days`; `group`, `host`, `job`, `down_only` |
| `db` | thông tin DB + danh sách bảng đọc được | |
| `db/<bảng>` | xem bảng, dòng mới nhất trước | `limit` (tối đa 2000), `before_id`, `where_<cột>=giá trị` |
| `db/sql` | câu `SELECT` tự do | `sql`, `limit` (tối đa 2000) |

Quyền chỉ đọc được giữ nhiều lớp: chỉ `GET`; chỉ gọi hàm đọc của `service.py`; secret (token Telegram, mật khẩu, `user:pass@`) bị che như tài khoản viewer;
database mở bằng kết nối riêng `mode=ro` + `query_only` + authorizer của SQLite chỉ cho `SELECT`. Hai bảng **`users`** (hash mật khẩu) và **`meta`** (hash token, dấu đã đọc của chuông) **không bao giờ đọc được**, kể cả qua `db/sql`.
Một câu SQL chạy quá 5 giây bị dừng; mỗi lần trả tối đa 2000 dòng, ô văn bản dài bị cắt ở 20000 ký tự. Mỗi lần gọi ghi một dòng vào log `web` (`debug API: token=… ip=… what=…`).
Ví dụ: `curl -H "Authorization: Bearer $TOKEN" "https://alm.example/api/ext/debug/logs?source=engine&level=warning&limit=200"`.

Client dùng sẵn `bin/alm-query` (Python chuẩn, copy sang máy client được):

```bash
mkdir -p ~/.config/alm && chmod 700 ~/.config/alm
echo 'https://alm.example.com' > ~/.config/alm/url
(umask 077; cat > ~/.config/alm/token)   # dán token, Enter, Ctrl-D
bin/alm-query query 'ceph_mgr_status'
bin/alm-query range 'sum by (cluster)(swift_handoff_parts)' --since 6h --step 300
```

Ghi chú (vòng review 2): token hợp lệ được kiểm tra TRƯỚC khi áp giới hạn 429 (30 lần token sai/phút/IP), nên token đúng không bao giờ bị khoá vì IP đã có nhiều lần sai; chỉ request có token sai mới bị 429 và mới được tính. Gõ nhầm `?project=` với token đúng chỉ trả 401, không tính lần sai. Token `debug` và danh sách event của viewer chỉ che các đường dẫn cài đặt đã biết (thư mục gốc, config, file DB, thư mục log, home); mount point như `/var/lib/ceph` hay `/dev/sda1` giữ nguyên. Vòng review 3: mỗi đường dẫn đã biết được che cả dạng `realpath` và `abspath` (symlink, `/private/var` vs `/var`, base tương đối), bỏ qua đường dẫn ngắn dưới 4 ký tự; khớp có ranh giới hai đầu nên `/mnt/opt/alm` và `/opt/almost` không bị che nhầm. `alm project enable` từ chối bật project có file database trùng với project khác đang bật. Truy vấn SQL debug từ chối thêm `zeroblob`/`randomblob`.

## Nút `?` và key cấu hình

Trong **Settings**, form **Rule**, form **Notify** và **Endpoints**, mỗi mục quan trọng có nút `?` cạnh tên: bấm để xem giải thích (bấm ra ngoài hoặc Esc để đóng). Dưới tên mục là **key tương ứng trong file config** (ví dụ `main.yml › default.digest.threshold`, `receivers.<name>.chat_id`, `on_absent.mode`), dùng để đối chiếu khi sửa tay YAML hoặc dùng CLI.
