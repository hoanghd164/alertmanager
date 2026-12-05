# Alertmanager (Prometheus → Telegram) — đọc trước khi làm

1. Đọc `memory/README.md` (mục lục + thứ tự đọc), rồi `memory/MEMORY.md` (trạng thái, quyết định, nhật ký).
2. Lỗi còn mở / lịch sử review: `memory/REVIEW.md`. Kế hoạch đang làm: `memory/PLAN.md`.
3. Logic engine (flow, state machine, các dạng compare): `memory/LOGIC.md` + `docs/16-flow-compare.md`.

Quy tắc cứng:
- Ưu tiên **ổn định và performance** trước, web/tính năng sau (người dùng chốt 2026-12-05).
- Mọi thay đổi hành vi engine phải có `Case` mới trong `demo/test_rules.py`; chạy `./demo/run_demo.sh test` (hoặc `~/.venvs/alertmanager-demo/bin/python demo/test_rules.py`) trước khi báo xong.
- Thay đổi hành vi → cập nhật `docs/*.md` tương ứng (tiếng Việt) và README nếu cần.
- Kết thúc mỗi chat có thay đổi (code, config, quyết định, review): **cập nhật `memory/MEMORY.md`** (Trạng thái + 1 dòng Nhật ký) và `memory/REVIEW.md` nếu đụng tới lỗi.
- Code, comment, log, chuỗi echo bằng **tiếng Anh**. Trả lời người dùng bằng tiếng Việt.
- `config/test` là config CỐ ĐỊNH cho test suite — không sửa để thử nghiệm. `config/demo` là sân chơi của người dùng (có thể gửi Telegram thật).
- Không đưa bot token / mật khẩu vào git, memory, docs. tar từ Mac phải có `COPYFILE_DISABLE=1`.
- Không chạy `run.py --project X` song song với supervisor đã bật X (gửi trùng).
