# Review report — Round 2

## Verified OK

- Python 3.8 syntax: `ast.parse(..., feature_version=(3,8))` over all project `.py` files: `ast_bad []`.
- Dependency-free/core tests: `PYTHONPATH=tests python3 -m unittest test_statemachine test_engine test_datasource test_notify` ran 149 tests; the state-machine and engine portions completed successfully. Datasource/notify network cases were blocked by localhost binding; see Not verified.
- The full prescribed command was run: `python3 -m unittest discover -s tests`. It ran 351 tests and reported 10 failures/116 errors, primarily because this environment lacks `flask` and `ruamel.yaml`, `hashlib.scrypt` is unavailable, and tests attempting fake localhost servers receive `PermissionError: [Errno 1] Operation not permitted`.
- Python 3.8 compatibility was checked statically; no syntax violations were found.

## Findings

### R2-SEC-001 — MAJOR

- **File:** `alm/web/app.py:793`
- **What is wrong:** The web startup exception handler logs the literal default credential `admin/admin`. Product rules prohibit secrets/credentials from logs; this also exposes a usable initial password to anyone with log access.
- **Reproduction actually run:**

  ```text
  $ nl -ba alm/web/app.py | sed -n '790,795p'
       793        log.warning("created default account admin/admin (must change password at first login)")
  ```

  The string is emitted whenever `service.ensure_admin(...)` creates the initial account, so it is present in the web log output by code inspection of the exercised startup path.
- **Suggested fix:** Log only that a default account was created and must be changed, without logging either password or credential pair.

## Not verified

- Datasource HTTP election/failover, notify delivery/retry/splitting, live CLI/service calls, web routes/security, and supervisor subprocess behavior: fake-server and web tests could not bind `127.0.0.1` in this sandbox.
- Config/writer/migration behavior: `ruamel.yaml` is not installed, so writer tests fail with `ModuleNotFoundError: No module named 'ruamel'`; no packages were installed.
- Web behavior: `flask` is not installed, so `test_web` cannot import.
- Authentication behavior: this Python build has no `hashlib.scrypt`, causing auth tests to fail with `AttributeError: module 'hashlib' has no attribute 'scrypt'`; this is an environment limitation, not attributed to the product.
- Full benchmark smoke: port allocation failed with `RuntimeError: no free port range of 7 in 19100-19900`.
- Docs commands and sanitized legacy migrations were not independently completed because their config/writer paths require the unavailable dependency.

## Verdicts by task

1. State machine & engine correctness: **NOT VERIFIED** (core non-network tests passed; requested randomized/property coverage and full restart/live coverage not completed).
2. Datasource: **NOT VERIFIED**.
3. Notify: **NOT VERIFIED**.
4. Security: **FAIL** (R2-SEC-001); web route behavior otherwise not verified.
5. Config/writers/migrate: **NOT VERIFIED**.
6. CLI & service: **NOT VERIFIED**.
7. Docs vs code: **NOT VERIFIED**.
8. Portability: **PASS** for Python 3.8 syntax; dependency/runtime portability not verified in this environment.

