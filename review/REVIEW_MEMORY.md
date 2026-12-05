# REVIEW_MEMORY — history of Codex review rounds (append only)

Template for a new entry (Codex appends one at the end of every round):

## Round <n> — <date>
- Scope reviewed:
- Verdicts: <area>: PASS|FAIL|NOT VERIFIED ...
- Findings still open after this round (IDs):
- Accepted risks (do not re-report unless worse):
- Notes for the next round:

---

## Round 1 — 2026-12-05
- Scope reviewed: Round 1 review prompt; baseline suite, isolated imports, Python 3.8 AST parsing, and sanitized legacy migration samples.
- Verdicts: state machine & engine NOT VERIFIED; datasource NOT VERIFIED; notify NOT VERIFIED; security FAIL; config/writers/migrate NOT VERIFIED; CLI & service FAIL; docs vs code NOT VERIFIED; portability PASS.
- Findings still open after this round (IDs): C1, C2.
- Accepted risks (do not re-report unless worse): none added.
- Notes for the next round: Restore `alm/projects.py` and `alm/web/` before rerunning the blocked integration/security review. The test runner also denied localhost socket binds, so rerun in an environment permitting 127.0.0.1 test servers.

## Round 1 — VOID (note added by the maintainer, 2026-12-05)
The review copy sent to the reviewer was incomplete because of a bug in `review/run_codex.sh` (unanchored rsync excludes also removed `alm/projects.py` and `alm/web/`). Findings C1/C2 of that round are harness errors, not product defects. The reviewer's sandbox also refused localhost socket binds, so most behaviour could not be verified. Round 2 is the first valid review.

## Round 2 — 2026-12-05
- Scope reviewed: Round 2 prompt; full prescribed unittest discovery, dependency-free core tests, Python 3.8 AST parsing, and static web/CLI/security inspection.
- Verdicts: state machine & engine NOT VERIFIED; datasource NOT VERIFIED; notify NOT VERIFIED; security FAIL; config/writers/migrate NOT VERIFIED; CLI & service NOT VERIFIED; docs vs code NOT VERIFIED; portability PASS for syntax only.
- Findings still open after this round (IDs): R2-SEC-001.
- Accepted risks (do not re-report unless worse than described): localhost socket denial and missing optional/runtime dependencies prevented live verification; these are environment limitations, not product findings.
- Notes for the next round: remove the literal `admin/admin` from the web startup warning, then rerun in an environment with declared dependencies and localhost binding permitted.

## Round 3 — 2026-12-05
- Scope reviewed: Round 3 prompt with `/tmp/alm-venv/bin/python`; full unittest discovery, runnable core tests, Python 3.8 AST parsing, and static checks of startup logging and static-file traversal.
- Verdicts: state machine & engine: PASS for runnable core / NOT VERIFIED for socket integration; datasource: NOT VERIFIED; notify: NOT VERIFIED; security: NOT VERIFIED for live routes, PASS for checked auth core; config/writers/migrate: PASS for runnable config / NOT VERIFIED for specified legacy samples; CLI & service: NOT VERIFIED for live paths; docs vs code: NOT VERIFIED; portability: PASS for syntax/runtime availability.
- Findings still open after this round (IDs): none newly established; R2-SEC-001 verified fixed.
- Accepted risks (do not re-report unless worse than described): localhost socket denial, benchmark port exhaustion, and missing optional waitress/orjson remain environment or previously accepted limitations.
- Notes for the next round: rerun socket-dependent coverage in an environment permitting 127.0.0.1 binds, and explicitly invoke migration on `legacy-sample/vng` and `legacy-sample/demo`.

## Maintainer note (2026-12-05): from round 4 the reviewer sandbox has network access enabled (approved by the project owner) so localhost-socket tests can run. Policy unchanged: localhost only, no real services.

## Round 4 — 2026-12-05
- Scope reviewed: Round 4 socket-enabled review; prescribed unittest suite, real-process `bench/e2e_lab.py`, required legacy-sample migrations, and Python 3.8 AST parsing.
- Verdicts: state machine & engine PASS; datasource PASS; notify PASS; security PASS for exercised live paths / NOT VERIFIED for exhaustive adversarial enumeration; config/writers/migrate PASS for required fixtures; CLI & service PASS; docs vs code NOT VERIFIED exhaustively; portability PASS.
- Findings still open after this round (IDs): none newly established.
- Accepted risks (do not re-report unless worse than described): sandbox denial of `ps`; optional waitress/orjson absence; stale test references to `config/vng` and `config/demo` while required fixtures are in `legacy-sample/`.
- Notes for the next round: if another review is needed, align `tests/test_migrate.py` with `legacy-sample/` and replace the `ps`-dependent cleanup assertion with an allowed process-observation mechanism.

## Round 5 — 2026-12-05
- Scope reviewed: Round 5 adversarial prompt; full 401-test suite, 21-check e2e smoke, web route/header/CSRF/body/traversal/secret probes, config refusal, legacy migrations, static XSS sink review, and Python 3.8 AST parsing.
- Verdicts: web console/security PASS for exercised paths / NOT VERIFIED for exhaustive stress; datasource/engine PASS for suite/e2e / NOT VERIFIED for every live timing and kill permutation; notify PASS for suite/e2e / NOT VERIFIED for every crash/digest stress permutation; CLI/service PASS for suite/e2e / NOT VERIFIED for exhaustive filesystem snapshots; config/writers PASS for suite and refusal probe / NOT VERIFIED for a fresh 20-thread run; SQLite PASS for suite / NOT VERIFIED for a fresh sustained benchmark; portability/migration PASS.
- Findings still open after this round (IDs): none newly established.
- Accepted risks (do not re-report unless worse): none added; previously accepted optional dependencies and stale fixture references remain unchanged.
- Notes for the next round: prioritize exhaustive concurrent web/throttle stress and precise engine kill-point fault injection if another round is requested.

## Round 6 — 2026-12-05
- Scope reviewed: Round 6 final delta; 403-test suite, e2e lab (21/21), service cache and alert pagination inspection, throttle flood/lock tests, web/CLI/notify/engine delta inspection, and mutation tests for the three added test areas.
- Verdicts: service cache and alert pagination PASS for exercised checks / NOT VERIFIED for exact-fingerprint replacement stress; auth throttle FAIL; web/CLI PASS for exercised paths / NOT VERIFIED for exhaustive stress; notify/outbox PASS for exercised paths / NOT VERIFIED for every crash permutation; engine PASS for suite/e2e and mutation checks / NOT VERIFIED for every live kill point; added-test quality PASS.
- Findings still open after this round (IDs): R6-AUTH-001.
- Accepted risks (do not re-report unless worse than described): optional dependencies and exhaustive stress limitations remain unchanged; delivery remains at-least-once as documented.
- Notes for the next round: fix the throttle’s locked-key admission/cap behavior and replace repeated full-dictionary cleanup with an amortized bounded strategy; rerun the 50,001-key flood and lock-preservation checks.

## Round 7 — 2026-12-05
- Scope reviewed: R6-AUTH-001 fix; 50,001-key flood reproduction, throttle counter/expiry/reset/concurrency/clock checks, service authentication integration, and the full 405-test suite.
- Verdicts: auth throttle: PASS; service authentication: PASS; regression suite: PASS under `/tmp/alm-venv/bin/python`.
- Findings still open after this round (IDs): none.
- Accepted risks (do not re-report unless worse than described): system `python3` lacks required runtime dependencies; long-duration production memory profiling and real NTP adjustment were not verified.
- Notes for the next round: no throttle-specific follow-up required.
