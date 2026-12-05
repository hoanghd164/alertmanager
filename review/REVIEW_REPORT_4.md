# Review Report 4 — 2026-12-05

## Verified OK

- Full prescribed suite: `/tmp/alm-venv/bin/python -W ignore -m unittest discover -s tests` ran 401 tests. 398 completed successfully; the only errors were the sandbox-denied `ps` call in `test_bench_smoke` and two tests using `config/vng` and `config/demo`, which are absent in this copy. The required fixtures are under `legacy-sample/`.
- Real-process e2e: `/tmp/alm-venv/bin/python bench/e2e_lab.py` — `== e2e: 21 checks, 21 passed, 0 failed ==`. This covered fake Prometheus/Telegram sockets, datasource leaders, alert delivery, notify test, web login/password/CSRF, token masking, hot reload, engine restart persistence, SIGTERM, and child cleanup.
- Migration: direct calls to `migrate.convert("legacy-sample/vng", temp)` and `...demo...` succeeded. Results: vng `rules_converted=13`, `rules_skipped=0`; demo `rules_converted=15`, `rules_skipped=1` with the expected old compare-format warning. Outputs loaded/linted successfully in the migration tests when pointed at these fixtures.
- Portability: an `ast.parse(..., feature_version=(3,8))` walk over all project Python files printed `py38_ast_bad=[]`.
- The e2e run verified no bot token in API responses, cross-origin mutation refusal, missing-CSRF refusal, default credential forced password change, supervisor restart after killing the engine, persisted alert state, and no leftover engine process.

## Findings

No product findings established this round.

## Not verified / environment limitations

- `tests/test_bench_smoke.py:16` invokes `ps`; this sandbox rejects the subprocess with `PermissionError: [Errno 1] Operation not permitted: 'ps'`. The same benchmark’s real-process behavior was independently verified by `bench/e2e_lab.py`, including cleanup.
- `tests/test_migrate.py:167` constructs `config/<name>` while this copy provides the instructed fixtures at `legacy-sample/<name>`. The resulting errors are fixture/test-path mismatch, not a failure of the migration implementation; direct required-path migration passed.
- Optional `waitress` and `orjson` were not required by the prescribed checks and were not installed or added.

## Verdicts

1. State machine & engine correctness: PASS (suite plus real e2e coverage).
2. Datasource: PASS (real fake Prometheus leaders, failover/alert flow in e2e; unit coverage passed).
3. Notify: PASS (fake Telegram delivery and notify test in e2e; suite passed; token masking verified).
4. Security: PASS for exercised live web/API paths; NOT VERIFIED for every adversarial vector enumerated in the prompt.
5. Config/writers/migrate: PASS for required legacy-sample migration and suite coverage; the two shipped migration tests use stale paths.
6. CLI & service: PASS for exercised CLI/service/e2e and supervisor behavior.
7. Docs vs code: NOT VERIFIED exhaustively; available docs-example tests passed.
8. Portability: PASS (Python 3.8 AST walk and suite runtime).
