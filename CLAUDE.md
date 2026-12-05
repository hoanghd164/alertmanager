# alm (Prometheus -> Telegram alert engine) - read before working

1. Read `memory/README.md` (index + reading order), then `memory/MEMORY.md` (state, decisions, journal).
2. Open issues / review history: `memory/REVIEW.md`. Plan: `memory/PLAN.md`. Frozen spec: `memory/ARCH.md`, `memory/API.md`, `memory/CLI_DESIGN.md`, `memory/WEB_DESIGN.md`.
3. Admin docs (Vietnamese): `docs/`. Flow/levels/states: `docs/16-flow-levels-states.md`. CLI: `docs/17-cli-alm.md`.
4. `memory/LOGIC.md` describes the OLD engine (removed from the tree; kept only as history).

Hard rules:
- Stability and performance first, features after (user decision 2026-12-05).
- Any engine behaviour change needs a new test (`tests/test_statemachine.py` / `tests/test_engine.py`). Run
  `python3.12 -m unittest discover -s tests` (needs flask, requests, pyyaml, ruamel.yaml, `hashlib.scrypt`) before reporting done.
- Behaviour change -> update the matching `docs/*.md` (Vietnamese) and README if needed.
- At the end of every chat that changes code, config, decisions or review state: update `memory/MEMORY.md` (state + one journal line), and `memory/REVIEW.md` if it touches a defect.
- Code, comments, logs, echo strings in English. Reply to the user in Vietnamese.
- Never put bot tokens or passwords into git, memory or docs. `config/` (real projects) is git-ignored. `tar` from the Mac needs `COPYFILE_DISABLE=1`.
- Never run two engines for the same project at once (duplicate sends).
- The old engine (run.py, web.py, Mongo/JSON state), demo/, packaging (.deb), web mock-ups and Codex review harness were removed on 2026-12-05;
  a backup tarball lives outside the repo. Git history holds the tracked parts.
