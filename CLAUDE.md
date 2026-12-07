# alm (Prometheus -> Telegram alert engine) - read before working

Reading order (new chat, zero context):
1. `memory/README.md` (index of the memory files), then `memory/MEMORY.md` (top block "STATE NOW", then the journal).
2. `memory/ARCH.md` (architecture), `memory/LOGIC.md` (loop / state machine / anti-spam), `memory/HISTORY.md` (why things are the way they are), `memory/REVIEW.md` (defects and review rounds), `memory/PLAN.md` (status board, next steps, backlog, risks).
3. Surfaces: `memory/API.md` (HTTP API), `memory/CLI_DESIGN.md` (CLI), `memory/WEB_DESIGN.md` (console UI). Admin docs (Vietnamese): `docs/` (flow: `docs/16`, CLI: `docs/17`, web: `docs/11`, how-to: `docs/19`).

Hard rules:
- Stability and performance first, features after (user decision 2026-12-05). One engine per project, never two (duplicate sends).
- Edit files ONLY with the Edit tool on files that already exist. Never rewrite a file by shell redirection (`>`, `tee`) or `open(p, 'w')`: a fix agent once truncated `alm/supervisor.py` that way.
- Run the whole suite before reporting done: `~/.venvs/alertmanager-demo/bin/python -m unittest discover -s tests` (needs flask, requests, pyyaml, ruamel.yaml, `hashlib.scrypt`; 811 tests pass on Mac py3.12). The system python lacks the deps and fails massively.
- Behaviour change => a test (engine: `tests/test_statemachine.py` / `tests/test_engine.py`; web: `tests/test_web.py`; CLI: `tests/test_cli*.py`) + the matching `docs/*.md` (Vietnamese) + README if needed + a note in `memory/` (see next rule).
- At the end of every chat that changes code, config, decisions or review state: update `memory/MEMORY.md` (STATE NOW + one journal line), `memory/REVIEW.md` if a defect is touched, `memory/PLAN.md` if status or next steps change.
- API/CLI go through `alm/service.py` only; the engine is the only writer of alert state. Validation is strict (real booleans, lists, finite numbers).
- Web JS: `esc()` all dynamic HTML, no inline handlers, no `http://` or `https://` string in static files (StaticScan test), every `T('...')` needs a Vietnamese entry in `alm/web/static/assets/i18n.js`.
- Code, comments, logs, echo strings in English. Reply to the user in Vietnamese.
- Never put bot tokens or passwords into git, memory or docs (use fake tokens). `config/` (real projects) is git-ignored. `tar` from the Mac needs `COPYFILE_DISABLE=1`.
- Lab 248 is a shared host: only touch `/opt/alm-test`, never other processes; do not push to Telegram/Prometheus for real without the user's go-ahead.
