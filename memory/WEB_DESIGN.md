# WEB_DESIGN — web console của alm (cập nhật 2026-12-07 theo code `alm/web/`)

Console = Flask JSON API (`alm/web/app.py`, xem `memory/API.md`) + trang tĩnh `alm/web/static/*.html` + `assets/*.js|css`. KHÔNG build, KHÔNG CDN, KHÔNG framework (JS thuần, IIFE `'use strict'`), chạy offline. Mỗi trang HTML chỉ có `<main id="content" class="content">` rỗng và 5 thẻ script: `i18n.js`, `api.js`, `app.js`, `common.js` (thứ tự quan trọng: `api.js` định nghĩa `window.store`, `app.js` dùng nó), rồi `p-<page>.js`. Trang login/đổi mật khẩu chỉ cần i18n/api/app/(p-login|p-change-password). Mock-up cũ (`web-mockup/`, localStorage `am-mock-v2`) đã được GỠ khỏi repo; mô tả dưới đây là bản thật.
Tài liệu người dùng: `docs/11-giao-dien-web.md` (tiếng Việt, đã đồng bộ với code); API: `memory/API.md`; hướng dẫn theo việc: `docs/19-huong-dan-theo-viec.md`.

## 1. Quyết định thiết kế (giữ từ lượt mock-up 2026-12-05, vẫn đúng)
- Layout kiểu "FinOps": sidebar navy trái (≥1280px: 244px; hẹp dần -> icon; ≤760px off-canvas + hamburger) + topbar (tiêu đề, ô tìm kiếm phím `/` -> `alerts.html?q=`, nút EN/VI, theme, panel) + card phẳng.
- Panel phải = **drawer** 3 tab Details / Docs / Live (30 sự kiện `GET /api/events?limit=30`). Mở bằng nút panel hoặc click 1 dòng bảng (`openDrawer({title,details,docs,tab})`).
- Theme: biến CSS `:root` (light) + `:root[data-theme=dark]`; 4 màu nhấn `data-accent` blue(mặc định)/teal/violet/orange; lưu localStorage `alm-theme`/`alm-accent`; `?theme=dark` để thử; `auto` theo `prefers-color-scheme`. Token chính: `--bg --card --card-2 --text --muted --line --primary --primary-soft --navy --navy-2 --navy-text --navy-active --ok/-soft --warn/-soft --crit/-soft --info/-soft --nodata/-soft --gray-soft --shadow --radius --radius-sm --side-w --top-h --accent --mono --sans`. Màu trạng thái cố định: crit đỏ, warn cam, ok xanh lá, info xanh dương, nodata tím, gray cho inhibited/silenced/quiet/closed.
- **Partial reload**: lọc/phân trang/đổi tab chỉ thay HTML đúng khung bảng bằng `reload(target, render)`; không load lại trang.
- Responsive: ≥1280 hai cột; ≤1280 cột phải xuống dưới; ≤1100 sidebar icon, `.formgrid` 4 -> 2 cột; ≤760 một cột và **bảng thành card dọc** (mọi `<td>` có `data-label`, do helper `table()` tự thêm).
- Khối "Same from the CLI" (`cliBlock(lines)`) ở cuối drawer chi tiết để người dùng học lệnh `alm` tương ứng.
- Icon: sprite inline trong `app.js` (`icon(name)`; dùng `<i data-i="name">` + `hydrate(root)`); font system stack (Inter nếu có).
- Phân quyền UI: `isAdmin()`; viewer thấy nút ghi bị ẩn/disabled (API vẫn là chốt chặn thật: 403 `read-only account`).

## 2. Các trang (file `p-*.js`) và việc của chúng
| Trang | File | Làm gì |
|---|---|---|
| login | `p-login.js` | `POST /api/login`, `?next=` chuyển hướng sau login, hiện lỗi 401/429 (Retry-After) |
| change-password | `p-change-password.js` | `POST /api/password`; bắt buộc khi `me.user.must_change` (ALM.start tự chuyển tới) |
| overview | `p-overview.js` | thẻ alert/datasource/loop, 3 tab Alerts/Datasources/Rules, biểu đồ, bảng alert đang mở; tự làm mới 30 s khi tab hiện (`document.hidden`) |
| alerts | `p-alerts.js` | mọi series + lọc (state/group/rule/severity/q), phân trang qua `limit/offset`, drawer timeline (`openAlert` ở common.js), chọn nhiều -> silence; làm mới 30 s nếu không có modal mở |
| rules | `p-rules.js` | danh sách + editor rule (levels/states, YAML/Lint/Simulate tab), nhân bản, xoá, Import YAML / Export, menu hàng gồm **Send test** (`sendTest()`: preview `POST …/send-test {preview:true}` -> modal chọn target/band/kind, preview tự cập nhật, gửi thật) |
| endpoints | `p-endpoints.js` | tab Datasources (thẻ group, thêm/sửa/xoá group & endpoint, bảo trì, probe; xoá/đổi tên group gặp 409 thì hiện dialog liệt kê rule + nút Force), Targets (ô **Look up a host** -> `/api/targets/host`, summary, down, coverage "unknown"), History, Stability |
| notify | `p-notify.js` | tab Bots/Receivers/Groups/Contacts, Send test, YAML `notify.yml` (che token) |
| silences | `p-silences.js` | danh sách + `silenceForm` (common.js; preview số series khớp debounce 350 ms), Expire, xoá |
| logs | `p-logs.js` | chọn nguồn engine/supervisor/web, lọc level + `q` (substring), **Live tail** poll 2 s bằng `after=<ts>&meta=1`, khử trùng theo (ts, seq, hash), giữ tối đa 5000 dòng, hiện cảnh báo khi `truncated`, Wrap |
| testlab | `p-testlab.js` | Rule simulation, Scenario cha->con, Send [TEST] message (viewer chỉ đọc) |
| settings | `p-settings.js` | mục Engine/Anti-spam/Sender/Datasource policy/Logging/Health/Console, Projects, Users (chỉ đọc), Maintenance (check config, backup, vacuum, orphans/prune, reset gõ `RESET`); nút `?` cho từng option (map `HELP`) |
| components | `p-components.js` | thư viện thành phần (badge, form, confirm, toast, drawer, theme/accent) để dev tham chiếu |

## 3. Kiến trúc JS
Thứ tự nạp: `i18n.js` (T, I18N) -> `api.js` (API, store) -> `app.js` (runtime) -> `common.js` (helper dùng chung) -> `p-<page>.js` gọi `ALM.start(...)`.
- **`ALM.start({page,title,sub,doc,init})`** (app.js): gọi `API.me()` (lấy csrf, projects, ui); nếu chưa chọn ngôn ngữ thì lấy `me.ui.language` rồi reload; nếu `must_change` chuyển `/change-password.html`; đặt `document.title`; `buildShell(cfg)` (sidebar NAV, project select lưu `alm-project`, trạng thái engine `GET /api/status`, topbar, scrim, modal, drawer, phím `/` và `Esc`); rồi `cfg.init(me)` điền `#content`. `ALM.plain(fn)` cho trang không shell. 401 đã được `API` tự chuyển `login.html?next=`.
- **`API`** (api.js): `API.get(path, params, opts)`, `post/put/del(path, body, opts)`; thêm `?project=` từ `alm-project`; mutation gắn `Content-Type: application/json` + `X-ALM-CSRF` (token từ `API.me()`); trả `ApiError{status,code,message,details}`; tự toast lỗi trừ `opts.quiet`; 401 -> trang login (trừ `noRedirect`); `must_change_password` -> change-password; lỗi mạng -> `code:'network'`. Với GET, tham số `false/''/null` bị bỏ, `true` -> `1`. `window.store.get/set` bọc localStorage trong try/catch (có thể bị chặn).
- **`reload(target, render)`** (app.js): thêm class `loading` + progress bar mỏng; `render` có thể async và trả chuỗi HTML (đã `esc`) -> thay `innerHTML` của đúng khung + `hydrate`; mỗi khung có bộ đếm `_seq` nên kết quả muộn của yêu cầu cũ bị bỏ; lỗi -> khối `.empty` với message. Cập nhật phần tử `[data-updated]`.
- **Helper HTML**: `table(heads, rows)` (heads: `label` hoặc `[label,'num'|'act']`; hàng `{a:attrs, s:style, c:[html cell]}`; ô là HTML TIN CẬY nên caller phải `esc`), `pager(total,page,per)`, `rowMenu([[title,act,cls,icon]])`, `badge(kind,label)`, `alertBadge(alert)`, `spark`, `donut`, `skeleton(rows,cols)`, `yamlBlock`, `cliBlock`, `labelsHtml`, `fmtTs/fmtDur/fmtAgo/fmtVal/num`, `toLocalInput`/`parseLocalInput` (nghiêm ngặt: ngày không tồn tại như 31/02 hoặc giờ bị nhảy do DST -> null), `debounce`, `act(promise, okMsg, after)` (toast kết quả rồi refresh; lỗi API đã toast sẵn), `confirmBox(title, bodyHtml, onYes, btnLabel, safe)` (nút đỏ trừ khi `safe`).
- **`formModal(o)`** (app.js) — spec: `{title, values, fields, onSave(vals), okLabel, danger, wide, banner(html), extra(vals)->html, test:{label,run}, live(m,vals), redraw, bind(m,vals,draw)}`. Mỗi field: `{k, label, type: text(mặc định)|password|select|switch|textarea|multi, options:[[v,label]], hint(HTML tin cậy), ph, span (1..4, mặc định 2 trên lưới 4 cột -> 2 ô/hàng), req, mono, show(vals), validate(v,vals)->msg, swLabel, rows, hk, nohelp}`. Nhấn OK: kiểm `req` + `validate` (hiện lỗi dưới ô), rồi `onSave(vals)`; nếu trả promise thì khoá nút tới khi xong. `select` + `redraw` vẽ lại form (field có `show`). Label mà trùng bảng `FH` sẽ tự có nút `?` + dòng key YAML (xem §4); `hk` = khoá tra cứu EN chưa dịch khi label khác khoá FH; `nohelp:true` = tắt help (nhãn trông giống khoá có tài liệu nhưng không phải, vd "Until" của silence, "Name" của project).
- **Modal/drawer**: `openModal(html, wide)`, `closeAll()` (đóng modal/drawer/sidebar + scrim), `openDrawer(o)`. `Esc` đóng popover `?` trước, nhấn lần nữa mới đóng hộp thoại (tránh mất dữ liệu form đang gõ).
- **common.js**: `reEsc`, `matchToText/textToMatch` (silence match <-> `label=regex, ...`), `alertsTable`, `silenceAlertQuick`, `openAlert`, `silenceForm(s, done, preset)`, `simTable`.

## 4. Hệ thống help `?` (qlabel / RH / FH / HELP) và ánh xạ key YAML
- `qlabel(labelHtml, yamlKey, helpText, under)` (app.js): trả `<span class="qw">label + <button class="qbtn" data-q>? + <span class="hx">help</span></span>` và dòng `<code class="kp">yamlKey</code>` (key trong file config). `under=true` đặt popover ngay dưới nhãn (form), mặc định bên phải (Settings). Một listener `click` toàn cục mở/đóng `.hx.open`; bấm ra ngoài hoặc `Esc` để đóng; ≤700px popover thành khối tĩnh.
- **Settings** (`p-settings.js`): `HELP[optionPath]` (EN, `T("...")`), key hiển thị = `keyOf(path)`: `main.yml › default.<path>` hoặc `projects.yml › web.<x>` (path bắt đầu `#`). Thêm option = thêm dòng vào bảng `rows` của `sec(...)` + `HELP` + bản dịch VI.
- **Rule form** (`p-rules.js`): bảng `RH[name] = [yamlKey, helpEN]`; hàm `field(label, html, span, hint)` suy `name` từ thuộc tính `data-f|data-multi|data-swf` (hoặc `data-lv` -> `levels`, `data-st` -> `states`) rồi tra `RH`. Ví dụ ánh xạ: `on_absent` -> `on_absent.mode`, `expire` -> `on_absent.expire`, `notify_crit` -> `notify.critical`, `unit` -> `unit, hysteresis`, `type` -> `levels | states` (YAML không có khoá `type`).
- **Notify / Endpoints / formModal chung**: bảng `FH` trong app.js, khoá = nhãn EN (`"Bot token"`, `"Chat id"`, `"Canary queries (one per line)"`...), giá trị `[yamlKey, helpEN]`; `window.FH_LOOKUP(x)` được `formModal` gọi cho từng field (tra `x.hk || x.label`, nếu không thấy thì so `T(k) === x.label` để chạy cả khi đã dịch).
- Thêm help cho một field: (1) thêm mục vào đúng bảng (`HELP`/`RH`/`FH`) với `T("…")`; (2) thêm bản dịch VI vào `i18n.js`; (3) kiểm field có `hk` hoặc nhãn trùng khoá; (4) nếu nhãn trùng khoá mà không muốn help -> `nohelp:true`.

## 5. i18n: `T()` và từ điển
- `i18n.js` có hai object: `EN` (chỉ các chuỗi `doc.<page>`: HTML trợ giúp của drawer tab Docs) và `VI` (từ điển thật). **Khoá = chuỗi tiếng Anh**; `T(s, vars)` trả `VI[s]` khi ngôn ngữ vi (không có thì giữ nguyên EN), `EN[s]` (hoặc `s`) khi en; thay `{name}` bằng `vars.name` (caller tự `esc` giá trị đưa vào HTML).
- Ngôn ngữ: `localStorage alm-lang` (en|vi) -> không có thì `navigator.language` bắt đầu `vi` -> trong `ALM.start` còn lấy `web.language` của projects.yml nếu chưa chọn. Nút EN/VI đổi rồi `location.reload()`.
- Quy tắc cứng (test `StaticScan.test_i18n_covers_every_literal` trong `tests/test_web.py`): mọi literal `T('...')` (dấu nháy ĐƠN) trong mọi `.js` trừ i18n.js phải có trong `VI`; placeholder `{x}` của khoá và bản dịch phải trùng tập; khoá `doc.*` phải có trong `EN`; tối thiểu 300 khoá. Lưu ý: regex chỉ quét `T('...')` nháy đơn, nên `T("...")` nháy kép (các bảng HELP/RH/FH) KHÔNG bị test kiểm; vẫn phải thêm VI thủ công. Một literal có `'` hoặc ký tự đặc biệt phải escape đúng như test giải (`\'`, `\uXXXX`, `\n`).
- Thêm chuỗi: viết `T('English text')` ở code -> thêm `"English text": "Tiếng Việt"` vào `VI` (giữ thứ tự chữ cái cho dễ tìm) -> chạy `tests/test_web.py`. Không ghép chuỗi bằng `+` cho phần cần dịch; dùng `{var}`.

## 6. Bảo mật khi viết UI (test `StaticScan` ép buộc)
- Mọi dữ liệu động chèn vào HTML phải qua `esc()` (hoặc `num()`, `fmtTs/fmtVal/fmtDur`, `labelsHtml`, `badge`, `alertBadge`, `icon`, `T`); template literal `${}` chỉ cho phép `esc(...)|icon(...)|T(...)|num(...)|raw(...)` hoặc ternary giữa hai literal; heuristic quét các dòng có `innerHTML`/`insertAdjacentHTML` mà còn `a.labels|message|title|rule|group|name|addr|id|msg|query|...` trần.
- KHÔNG inline handler (`onclick=`...), KHÔNG `<script>` inline, KHÔNG `<style>`, KHÔNG `javascript:`, KHÔNG `eval`/`new Function`/`document.write` — CSP `script-src 'self'` chặn sẵn; gắn sự kiện bằng `addEventListener`/`onclick = fn` trong JS, dùng `data-*` để định danh.
- **Test cấm chuỗi `http://` và `https://` trong mọi `.js`/`.css`/`.html`** (kể cả trong help text/ví dụ proxy: viết `scheme://host:port` hoặc nối chuỗi; ví dụ nginx để trong docs, không để trong static).
- Không thêm CDN/font ngoài; CSP `connect-src 'self'`, `img-src 'self' data:`.
- Token bot không bao giờ có trong response API (admin thấy dạng che); UI để trống khi sửa = giữ token cũ.
- `style-src-attr 'unsafe-inline'` được bật vì code dùng `style="..."` ngắn ở vài chỗ; không dùng `<style>` hay `style` chứa dữ liệu người dùng chưa `esc`.

## 7. Quy ước layout (ý người dùng, áp dụng cho mọi UI mới)
- **Ưu tiên bố cục ngang / xếp gọn**: form dùng lưới `.formgrid` 4 cột với `span` 2 mặc định (hai ô cạnh nhau mỗi hàng), field ngắn (Priority, port, số) dùng `span:1`; các card anh em xếp cạnh nhau (`.split`, `.kpis`, `.g-main`) thay vì chồng dọc; admin panel cũng theo. Chỉ field dài (textarea, YAML, hint) mới `span:4`.
- **`.content` có `padding-bottom: 220px`** (theme.css): các `<select>` ở đáy trang (Test lab) làm popup native của Chrome/macOS bật sai chỗ (lên đỉnh màn hình) khi không đủ khoảng trống phía dưới viewport; padding đệm cho popup. KHÔNG bỏ.
- Popover `?`: mở bằng click (không hover), đóng bằng click ngoài/`Esc`; vị trí `left: calc(100% + 8px)` (Settings) hoặc `.under` (form); trên màn ≤700px thành khối tĩnh dưới nhãn.
- Nguy hiểm -> `confirmBox` có cảnh báo hậu quả (xoá rule/group/project/user, reset state gõ `RESET`, đóng im lặng alert). Group 409 -> dialog liệt kê rule + Force.
- Sidebar project card chữ trắng đọc rõ trên nền navy (cuối theme.css).
- Bảng: mọi `<td>` phải có `data-label` (dùng `table()`), click dòng -> drawer Details.

## 8. Cách thêm...
**Một trang mới `foo`**: (1) `alm/web/static/foo.html` sao từ `rules.html` (đổi `<title>`, `data-page`, script `p-foo.js`); (2) `assets/p-foo.js`: IIFE, `ALM.start({page:'foo', title:T('Foo'), sub:T('...'), doc:T('doc.foo'), init:function(me){ ... }})`, vẽ vào `#content`, dùng `API.get/...`, `reload('#tbl', fn)`; (3) thêm mục vào mảng `NAV` trong `app.js` (`['foo', T('Foo'), 'icon', 'foo.html']`); (4) thêm `"doc.foo"` vào `EN` và mọi `T('...')` mới vào `VI`; (5) route API mới trong `app.py` (`@api(...)`) + `memory/API.md` + test; (6) `docs/11` mục §4 + `docs/19` nếu là thao tác người dùng. Test `test_every_page_script_exists` kiểm các `src/href` trong HTML tồn tại.
**Một route API mới**: viết hàm `service.*` trước (có test), rồi `@api("/api/…", ("POST",))` trong `create_app`; dùng `body()`, `bfield`, `sfield`, `str_list`, `check_until`, `num_field`; trả dict (hoặc `(dict, 201)`); mutation tự được audit trừ khi `audited=False`; viewer phải được redaction nếu trả đường dẫn/secret.
**Một option Settings**: thêm mặc định/validate ở `alm/config.py` (+ test, + `docs/04-cau-hinh.md` cột "Nóng"), dòng trong `sec(...)` của `p-settings.js` (path, nhãn, mô tả, kiểu `sw|num|text|[liệt kê]`), `HELP[path]`, bản dịch VI; nếu thay đổi cần script/deploy thì cập nhật `DEPLOY.md`.
**Một i18n string / một field help**: xem §4 và §5.

## 9. Việc còn lại / chưa kiểm
- Chưa kiểm bằng trình duyệt thật ngoài smoke headless Chrome (10 trang, 0 lỗi JS, 2026-12-07) và test API: cần người dùng mở thử các UI mới (help `?`, send-test, host lookup, coverage "unknown", dialog Force của group, sửa silence).
- JS chỉ được kiểm cú pháp bằng JavaScriptCore/Chrome headless; chưa có test e2e trình duyệt.
- Ý tưởng chưa làm: a11y (focus ring, aria cho drawer/modal), screenshot cho hướng dẫn, trang Projects/Users riêng, editor YAML thô cho Settings.
