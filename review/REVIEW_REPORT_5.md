# Review report 5 — 2026-12-05

## Verified OK

- Full suite: `/tmp/alm-venv/bin/python -W ignore -m unittest discover -s tests` → `Ran 401 tests ... OK`.
- E2E: `/tmp/alm-venv/bin/python bench/e2e_lab.py` → `21 checks, 21 passed, 0 failed`; supervisor restart, state survival, web auth/CSRF, fake Telegram, and token-free API response checks passed.
- Web route smoke: enumerated 66 route/method pairs through `create_app`; anonymous, viewer, admin, and must-change users produced no 500 responses. Headers checked on HTML and API responses: CSP, nosniff, frame denial, no-referrer, and API `no-store` were present.
- CSRF/content checks: `Origin: null`, foreign origin, wrong token, and non-JSON mutation attempts were rejected (415 for the non-JSON cases); 1,100,000-byte JSON returned 413; deeply nested JSON returned 400.
- Static traversal: `/assets/../../alm/config.py`, encoded/double-encoded dot segments, backslash traversal, and NUL path probes all returned 404.
- Bounds/secrets: oversized `limit/offset/days` requests returned successfully with bounded results; `/api/notify`, `/api/settings`, `/api/status`, and `/api/db` did not contain the fixture bot token.
- Config writer refusal: invalid rule input raised `ConfigError` and the rule file remained byte-identical (`True`).
- Migration: `legacy-sample/vng` converted 13/13 with exit 0; `legacy-sample/demo` converted 15 and reported its expected one skipped legacy compare rule with exit 1. Neither migration report printed a token. Output was written under the requested `/tmp` targets.
- Portability: AST parse of all `alm/**/*.py` and `bench/**/*.py` with `feature_version=(3,8)` → `py38_ast 0 []`.
- Static XSS review covered all `innerHTML`/`insertAdjacentHTML` sinks in `alm/web/static/assets`; dynamic API fields used `esc()`/`textContent` at the inspected sinks, and the live fixture label `<img src=x onerror=alert(1)>` was returned as data rather than executed.
- Existing targeted tests cover datasource failover/cephadm/max-series/malformed responses, Telegram retry/429/400/500/UTF-16 splitting/outbox, engine crash ordering, config concurrency/backup limits, destructive CLI dry-runs, and SQLite schema/read-only behavior; the full suite passed.

## Findings

No reproducible product findings in this round.

## Not verified

I did not establish a reproducible result for every requested high-volume or fault-injection permutation: 5,000 rapid concurrent web requests with a large state, memory-growth measurement for the throttle dictionary, a leader `kill -9` precisely between notify flush and state persistence, a live slow-replica cross-group timing experiment, and exhaustive per-route anonymous/viewer/admin status-code assertions for every mutation payload. These are not reported as defects.

## Verdicts

- Web console/security: PASS for exercised routes, headers, CSRF, traversal, body limits, secret responses, and XSS sinks; NOT VERIFIED for exhaustive stress/concurrency permutations.
- Datasource/engine: PASS for the full suite and e2e coverage; NOT VERIFIED for every requested live clock/kill/timing permutation.
- Notify: PASS for the full suite/e2e coverage; NOT VERIFIED for every requested crash and 100-event digest stress permutation.
- CLI/service: PASS for the full suite and e2e coverage; NOT VERIFIED for exhaustive destructive-command filesystem snapshots.
- Config writers: PASS for the full suite plus invalid-write byte-preservation probe; NOT VERIFIED for a fresh 20-thread custom run in this round.
- SQLite: PASS for the full suite; NOT VERIFIED for a fresh sustained read-only/full-speed writer benchmark.
- Portability/migration: PASS.
