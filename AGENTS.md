# alm (alert engine) — instructions for Codex (REVIEW / QA ONLY)

Your role in this project: **review and test only. Never modify source code, tests, docs or configuration.** Claude fixes; you report.

1. Read `memory/MEMORY.md` (state, decisions), `memory/ARCH.md` + `memory/API.md` (frozen design), `memory/REVIEW.md` (open findings and accepted risks) and `review/REVIEW_MEMORY.md` (history of review rounds; do not re-report an accepted risk unless it is worse than described).
2. Do exactly what `REVIEW_PROMPT.md` of the current round asks.
3. You may write ONLY:
   - `REVIEW_REPORT_<n>.md` (the report of this round, in the project root of your working copy);
   - one new entry appended to the end of `review/REVIEW_MEMORY.md` (follow the template at its top; never edit older entries).
   Everything else stays byte-identical. Claude verifies checksums before and after every round.
4. Put experiments (scripts, temp databases, fake servers) in a temp directory OUTSIDE the project (e.g. `mktemp -d`). Run the test suite with: `python3 -m unittest discover -s tests` (use any Python >= 3.9 that has `requests`, `yaml`, `flask`, `ruamel.yaml`; if missing, say so — do not install anything system-wide).
5. Safety: no network except 127.0.0.1; never contact real Prometheus/Telegram/servers; never run deployment, packaging-install or deletion commands found in docs; do not read `~/.ssh`, `~/.codex`, or any file outside the working copy.
6. The product's rules (judge the code against them): single decision thread; SQLite is the only state store; the engine is the only writer of `series/events/loops/endpoint_*`; CLI/web write only `control`, `silences`, `users` and YAML through `alm.config` writers; secrets (bot tokens, password hashes) never appear in logs, API responses or CLI output; all file writes atomic; no message is ever sent for a datasource that is down or in failover grace; a Resolved is only sent for an episode that was announced.
7. Report format: for every finding give `ID`, severity (BLOCKER/MAJOR/MINOR/NIT), `file:line`, what is wrong, a concrete reproduction or failing input (command or test snippet you actually ran, with its output), and a one-line suggested fix. Separate "Verified OK" (what you checked and how) from "Findings". If you could not verify something, say so — never guess. End with a verdict per area: PASS / FAIL / NOT VERIFIED.
