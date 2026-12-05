# Review report 1

## Verified OK

- `python3` AST parsing with `feature_version=(3,8)` passed for every Python file found (`python38_bad []`).
- Isolated imports passed for `alm.statemachine`, `alm.datasource`, `alm.notify`, and `alm.engine`.
- Legacy migration ran for both `legacy-sample/vng` and `legacy-sample/demo` into temporary directories. The results were: vng `rules 13 skipped 0 problems 0`; demo `rules 15 skipped 1 problems 3`. No real network was used.
- The required test command was executed exactly: `python3 -m unittest discover -s tests`.

## Findings

### C1 — BLOCKER

- **file:line:** `alm/service.py:23` (also `alm/supervisor.py:20`)
- **What is wrong:** The package imports `projects`, but there is no `alm/projects.py` in the checkout. This prevents all service, CLI, and supervisor test modules from importing and prevents those product entry points from running.
- **Reproduction:** `python3 -m unittest discover -s tests`
- **Observed output:** `ImportError: cannot import name 'projects' from 'alm'` in `test_auth`, `test_cli`, `test_config`, `test_service`, `test_supervisor`, and `test_web`; the complete run ended `Ran 171 tests ... FAILED (failures=1, errors=60)`. Directly, `python3 -c 'import alm.service'` produces the same ImportError.
- **Suggested fix:** Restore/ship `alm/projects.py` (and its required API) or remove/update all imports and callers consistently, then rerun the full suite.

### C2 — BLOCKER

- **file:line:** `alm/cli.py:1380-1382`; expected package path `alm/web/`
- **What is wrong:** The web package is absent: there is no `alm/web` directory, while the web test imports `from alm.web import app as webapp`. Consequently the web console and all web security/route checks cannot run; the CLI explicitly reports it as unavailable.
- **Reproduction:** `python3 -c 'import alm.web'`
- **Observed output:** `ModuleNotFoundError: No module named 'alm.web'`. The test loader fails at `tests/test_web.py:14` with the same error. `find alm -type f` lists no `alm/web` files.
- **Suggested fix:** Restore/ship the implemented `alm.web` package and static assets, then execute the web test and route/security review.

## Not verified

- State-machine randomized/property testing and full engine fake-datasource invariants: not completed because the prescribed suite’s dependent integration surface is unavailable; only isolated imports were checked.
- Datasource live election, notify delivery, and supervisor subprocess behavior: the test fakes could not bind localhost sockets in this restricted runner (`PermissionError: [Errno 1] Operation not permitted`), and service imports are also blocked by C1.
- Web security, config concurrency/writers, CLI happy/error paths, and docs behavior: blocked by C1/C2 and therefore not inferred from source inspection.
- Migration output semantic validation beyond successful conversion counts: not verified.

## Verdicts

1. State machine & engine: NOT VERIFIED
2. Datasource: NOT VERIFIED
3. Notify: NOT VERIFIED
4. Security: FAIL
5. Config/writers/migrate: NOT VERIFIED
6. CLI & service: FAIL
7. Docs vs code: NOT VERIFIED
8. Portability: PASS (Python 3.8 AST parse passed; runtime dependency behavior not fully verified)

