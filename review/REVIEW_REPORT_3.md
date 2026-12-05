# Codex review report — Round 3

Date: 2026-12-05

## Verified OK

- The mandated command `/tmp/alm-venv/bin/python -W ignore -m unittest discover -s tests` ran with the requested Python 3.12 environment and discovered 401 tests. The complete environment was available; failures caused by the review sandbox are listed under Not verified.
- The Round 2 startup-credential finding is fixed. `alm/web/app.py:793` logs only that the default account was created and that its password must be changed; it does not print `admin/admin` or the credential value. A repository search found no startup log containing the default credential.
- Non-socket core coverage was exercised with `tests.test_statemachine`, `tests.test_engine`, `tests.test_config`, `tests.test_auth`, and `tests.test_supervisor`; these completed without product test failures. The command also exercised lock-tolerant engine ticks and supervisor restart/hang paths.
- Python 3.8 syntax parsing passed for all repository Python files using `ast.parse(..., feature_version=(3,8))` (`py38_bad []`).
- Static-file traversal guard was inspected at `alm/web/app.py:765-767`; dot-path components and API paths are rejected before `send_from_directory`.
- Password hashing and policy paths were exercised by the auth tests; `hashlib.scrypt` was available in the requested interpreter.

## Findings

No product findings established in this round.

## Not verified

- Socket-dependent datasource, live service/CLI, web integration, notify delivery, and end-to-end tests could not run: the sandbox rejects every localhost bind with `PermissionError: [Errno 1] Operation not permitted`. The full suite reported 62 such errors. This is an environment limitation, not a product finding.
- `test_bench_smoke.BenchSmoke.test_end_to_end` could not allocate its requested seven-port range (`RuntimeError: no free port range of 7 in 19100-19900`); no product conclusion was drawn.
- The selected direct non-socket invocation reported `test_web` import failure (`ModuleNotFoundError: helpers_web`) because that test expects discovery with `tests` on `sys.path`; it was not treated as a product failure.
- The two real-project migration tests target `config/vng` and `config/demo`, which have no legacy `main.yml` in this copy. The round prompt instead identifies sanitized inputs under `legacy-sample/vng` and `legacy-sample/demo`; migration of those samples was therefore not verified by the existing tests.
- Live endpoint election/failover, Telegram rendering/splitting/retry/outbox, Flask route authorization/CSRF, SSRF controls, and supervisor subprocess behavior under real sockets remain NOT VERIFIED here.

## Verdicts by task

1. State machine & engine correctness: PASS for the runnable core tests; NOT VERIFIED for socket-backed engine integration and the full randomized/property scope.
2. Datasource: NOT VERIFIED.
3. Notify: NOT VERIFIED.
4. Security: NOT VERIFIED for live Flask routes and network-facing paths; PASS for the checked password/auth core and static traversal guard.
5. Config/writers/migrate: PASS for runnable config tests; NOT VERIFIED for the specified sanitized legacy-sample migration.
6. CLI & service: NOT VERIFIED for live/network paths; PASS for runnable core service/auth/supervisor coverage.
7. Docs vs code: NOT VERIFIED.
8. Portability: PASS for Python 3.8 syntax and the declared runtime environment used; optional live behavior not verified.
