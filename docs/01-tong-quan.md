# 01 · Tổng quan và kiến trúc

Tài liệu này mô tả engine cảnh báo `alm` (package `alm/`): đọc số liệu từ Prometheus, quyết định
trạng thái cảnh báo bằng state machine, gửi tin qua Telegram. Engine cũ (`run.py`, `web.py`,
`store.py`, JSON/Mongo, rule `!=`/compare, `verify N`) đã bị thay thế; không còn trong tài liệu này.

Quy ước: điều gì chưa kiểm chứng trong code/test được ghi `(chưa kiểm chứng)`.

## 1. Thành phần

```mermaid
flowchart LR
  subgraph Prom["Prometheus (mỗi group = nhiều replica của 1 cluster)"]
    P1[replica 1]
    P2[replica 2]
    P3[replica 3]
  end
  subgraph Eng["Engine (1 process / project)"]
    DS[DatasourceManager<br/>probe + leader election + fetch]
    SM[State machine<br/>1 luồng quyết định]
    NT[Notifier<br/>route + render + digest + queue]
    W[Sender workers<br/>telegram_workers luồng]
  end
  DB[(SQLite WAL<br/>db/project.sqlite)]
  TG[Telegram Bot API]
  P1 & P2 & P3 --> DS
  DS --> SM
  SM -->|events| NT
  NT --> W --> TG
  SM <-->|series, events, loops| DB
  DS <-->|endpoint_*| DB
  CLI[alm CLI / web console] -.->|đọc: mode=ro| DB
  CLI -.->|ghi: control, silences, users| DB
  DB -.->|engine poll control mỗi tick| SM
```

| Thành phần | File | Vai trò |
|---|---|---|
| Engine | `alm/engine.py` | vòng lặp `tick()`: control queue, hot reload, probe, fetch, state machine, persist, gửi |
| State machine | `alm/statemachine.py` | hàm thuần `step()`: 1 mẫu vào, trạng thái mới + danh sách event ra. Không I/O, không đọc đồng hồ |
| Datasource | `alm/datasource.py` | probe mọi replica, chọn 1 leader mỗi group, fetch query từ leader |
| Notifier | `alm/notify.py`, `alm/channels/telegram.py` | route theo tên, render, digest, queue, pacing, gửi |
| Config | `alm/config.py` | load, lint, ghi YAML an toàn (ruamel, atomic, backup, flock) |
| DB | `alm/db.py` | SQLite, một writer duy nhất là engine |
| Registry | `alm/projects.py` | `config/projects.yml`, tạo/xoá/bật/tắt project |

## 2. Các quy tắc kiến trúc (đúng với code hiện tại)

- **Một luồng quyết định.** `Engine.tick()` và `statemachine.step()` chạy trong một luồng. Đa luồng chỉ
  cho I/O: fetch HTTP và probe (`ThreadPoolExecutor`, `datasource_policy.max_workers`), gửi tin
  (`msg.telegram_workers`). Probe chạy ở luồng riêng khi dùng đồng hồ thật nên replica chậm không làm
  trễ vòng đánh giá.
- **SQLite là nguồn state duy nhất.** Không còn file JSON hay MongoDB. WAL, `synchronous=NORMAL`,
  `busy_timeout=5000`. Chỉ lưu series **không OK** (pending/firing/nodata/closed); series bình thường
  không có dòng nào (xem [12](12-log-va-luu-tru.md)).
- **Engine là writer duy nhất** của `series`, `events`, `loops`, `endpoint_*`. CLI và web mở DB
  `mode=ro`. Thao tác thay đổi (reload, pause, prune, reset, probe, maintenance, backup) được ghi vào
  bảng `control`; engine đọc ở đầu mỗi tick (trễ tối đa một `interval`) và ghi kết quả lại.
  Ngoại lệ: bảng `silences` và `users` do CLI/web ghi trực tiếp.
- **Không bao giờ ném exception ra ngoài vòng lặp.** Lỗi ở một rule/group chỉ ghi log + event
  `rule_error`; rule khác vẫn chạy. Lỗi cả vòng: log, backoff chờ `interval × (1 + số lần lỗi liên tiếp)`
  tối đa 300 s.
- **Hot reload.** Mỗi tick engine so `signature` (path, mtime, size của `main.yml`, `notify.yml`, các
  file rule). Khác thì load + lint lại; nếu có lỗi, **giữ config cũ**, ghi event `config_error`.
  Setting nào áp dụng nóng, setting nào cần restart: bảng ở [04](04-cau-hinh.md).
- **Tên + id ổn định.** Một series = một entry, khoá = (rule id, group, labels sau `drop_labels`).
  Khoá không chứa endpoint hay giá trị, nên đổi leader không tạo alert mới.

## 3. Một tick làm gì

```mermaid
flowchart TD
  A[tick bắt đầu] --> B[control queue: reload / pause / prune / reset ...]
  B --> C[hot reload nếu signature đổi]
  C --> D[probe replica đến hạn - luồng riêng]
  D --> E[chọn rule đến hạn theo every, thứ tự topo theo depends_on]
  E --> F[mỗi group có leader và không trong grace: fetch các query]
  F --> G[mỗi rule x group: step cho từng series + series vắng]
  G --> H[events: silences / pause / digest]
  H --> I[persist 1 transaction: series, events]
  I --> J[notifier.flush: gom digest, đưa vào queue]
  J --> K[healthcheck theo lịch, ghi loops + meta status/heartbeat]
```

Điểm cần biết:

- Rule chạy theo `every` riêng (mặc định `30s`); tick chạy mỗi `interval`. `every` nhỏ hơn `interval`
  không chạy nhanh hơn `interval` (lint cảnh báo).
- Group không có leader, hoặc đang trong `failover_grace_loops` sau khi đổi leader, **không được đánh giá**:
  state giữ nguyên, không đếm vắng, không resolved giả.
- Fetch lỗi (timeout, 5xx, replica chết) → `ok=False`: **không đổi state**. Query bị Prometheus từ chối
  (HTTP 4xx) → `ok=None`: tính lỗi rule (`rule_error`), không đổi state.
- Series bị gộp bởi `drop_labels` thành cùng khoá: giữ mẫu "tệ nhất" (xem lưu ý ở [14](14-van-hanh.md#7-hạn-chế-đã-biết-của-code-hiện-tại)).
- Trạng thái ổn định (firing lâu) không bị ghi lại mỗi vòng: chỉ ghi khi trạng thái đổi, có event, hoặc
  mỗi 300 s để làm mới `value`/`last_seen`.
- Mỗi tick ghi `meta['status']` (JSON) và `meta['heartbeat']`; CLI/web đọc từ đó. "Engine còn sống" =
  heartbeat trẻ hơn 3 × `interval`.

## 4. Khái niệm

| Thuật ngữ | Ý nghĩa |
|---|---|
| project | thư mục `config/<tên>/`, một engine, một DB. [03](03-project.md) |
| group (datasource group) | một cluster logic; chứa nhiều replica Prometheus giống nhau. [09](09-nguon-du-lieu.md) |
| endpoint | một replica Prometheus (`host:port`) trong group |
| leader | endpoint duy nhất được hỏi cho group đó |
| canary | query khai theo group, phải trả > 0 series thì endpoint mới "có data" |
| rule | một query + cách phân loại + nơi gửi. [05](05-viet-rule.md) |
| `levels` rule | giá trị số, so với các ngưỡng (`>=` mặc định) |
| `states` rule | giá trị rời rạc (0/1, mã HTTP...), ánh xạ sang tên + severity |
| band | "mức" hiện tại của series: ngưỡng cao nhất đã đạt (levels) hoặc state xấu khớp (states) |
| series / entry | một chuỗi số liệu / dòng state của nó trong bảng `series` |
| `for` | số mẫu **liên tiếp** xấu trước khi firing; quy đổi `N = max(1, ceil(for / every))` |
| hysteresis | khoảng đệm khi đi xuống: chỉ rời band khi giá trị thấp hơn ngưỡng band đó trừ `h` |
| nodata | series đang alert biến mất; alert vẫn mở, tin "No data" |
| baseline / quiet | lần đánh giá đầu tiên của (rule, group): series đã xấu sẵn được ghi nhận im lặng |
| hold / inhibit | rule con bị chặn khi rule cha (`depends_on`) của cùng host đang pending/firing |
| flapping | cùng series resolved rồi xấu lại nhiều lần trong `window_seconds` |
| digest | nhiều tin cùng rule/loại/severity/nơi nhận trong một vòng gộp thành một tin |
| receiver / group (notify) | nơi nhận cụ thể (bot + chat + topic) / tên gộp nhiều receiver. [10](10-notify.md) |

## 5. Bố cục thư mục

```
config/
  projects.yml            registry: default, projects{enabled}, web{...}
  <project>/
    main.yml              default: (settings), datasources:, rules: (tuỳ chọn)
    rules/*.yml           mỗi file: rules: [...]  (hoặc config_files liệt kê file, cho phép ../shared/x.yml)
    notify.yml            channels / receivers / groups / contacts
  shared/                 file rule dùng chung nhiều project
db/<project>.sqlite       state (WAL: kèm -wal, -shm)
log/<project>.log         log engine (xoay vòng)
```

Đường dẫn gốc: `$ALM_HOME` (mặc định thư mục chứa package `alm`), `$ALM_CONFIG` (mặc định
`<base>/config`). Chọn project: `-p/--project` hoặc `$ALM_PROJECT`, nếu không thì project `default` trong
registry (`alm/paths.py`).

## 6. Đọc tiếp

Công cụ vận hành:

- **CLI `alm`**: `status`, `health`, `rule`, `alert`, `endpoint`, `target`, `notify`, `silence`, `state`, `engine`, `project`, `user`, `db`, `logs`...
  Tham chiếu đầy đủ kèm đầu ra thật: [17](17-cli-alm.md).
- **Web console** (`alm web`): overview, alerts, rules (editor + lint + simulate), endpoints/targets, notify, silences, logs, test lab, settings:
  [11](11-giao-dien-web.md). Web và CLI dùng chung lớp `alm/service.py`.
- Cài đặt thủ công và systemd unit mẫu: [15](15-goi-deb.md) (chưa có gói `.deb`). Chuyển từ engine cũ: [18](18-migrate-tu-ban-cu.md).
  Kiểm thử và số đo benchmark: [19](19-kiem-thu-va-benchmark.md).


Đi theo thứ tự: [04](04-cau-hinh.md) cấu hình → [05](05-viet-rule.md) viết rule →
[07](07-co-che-canh-bao.md) cơ chế (đọc kỹ) → [10](10-notify.md) nơi gửi.
