# Review report — Round 6

## Verified OK

- Full suite: `/tmp/alm-venv/bin/python -W ignore -m unittest discover -s tests` — `Ran 403 tests in 38.203s`, `OK`.
- End-to-end lab: `/tmp/alm-venv/bin/python bench/e2e_lab.py` — `21 checks, 21 passed, 0 failed`.
- Service snapshot-cache mutation: making `_db_fingerprint()` constant caused the snapshot test to fail (`AssertionError: 0 not greater than 0`).
- Crash/outbox mutation: replacing the injected `_persist` crash with a no-op caused the crash test to fail because `KeyboardInterrupt` was not raised.
- Migration mutation: changing the product’s `main.yml` lookup to `missing.yml` caused both legacy-project tests to error with `MigrateError`.
- Cache single-flight, 16-path cap, row-identity memoization, alert filtering/paging, web guards, engine grace/incomplete-fetch/clock handling, healthcheck window, control tolerance, and outbox paths were exercised by tests/e2e and inspection.

## Findings

### R6-AUTH-001 — MINOR

- File: `alm/auth.py:110-116`
- The throttle’s stated hard cap of 50,000 entries is not a hard cap: locked entries are deliberately skipped by the cap loop. A flood of distinct usernames can retain more than 50,000 locked keys until expiry. Repeated full-dictionary cleanup also creates quadratic CPU cost.
- Reproduction actually run:

  ```sh
  PYTHONPATH=. /tmp/alm-venv/bin/python - <<'PY'
  from alm.auth import Throttle
  import time
  th = Throttle(max_fails=1)
  t = time.monotonic()
  for i in range(50001):
      th.fail('u', 'x%d' % i)
  print('elapsed_s', round(time.monotonic()-t, 2),
        'entries', len(th._d),
        'locked', sum(bool(v[1]) for v in th._d.values()))
  PY
  ```

  Output: `elapsed_s 41.94 entries 50001 locked 50001`.

- Suggested fix: enforce bounded admission/storage for locked and idle keys, and replace repeated full-dictionary scans with an amortized bounded cleanup strategy.

## Not verified

- Exact same main-file/WAL metadata replacement/restoration for the service fingerprint.
- A true process-level kill at every notify/persist interleaving.
- 16-path memory profiling and 5,000-request stress.

## Verdicts

- Service cache and alert pagination: PASS for exercised checks; NOT VERIFIED for exact-fingerprint replacement stress.
- Auth throttle: FAIL.
- Web/CLI: PASS for exercised paths; NOT VERIFIED for exhaustive stress.
- Notify/outbox: PASS for exercised paths; NOT VERIFIED for every crash permutation.
- Engine: PASS for suite/e2e and mutation checks; NOT VERIFIED for every live kill point.
- Added-test quality: PASS.

