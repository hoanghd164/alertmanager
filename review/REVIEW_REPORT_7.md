# Review report — Round 7

## Verified OK

- Full prescribed suite with the project runtime: `/tmp/alm-venv/bin/python -W ignore -m unittest discover -s tests` — `Ran 405 tests in 41.795s`, `OK`.
- Round-6 reproduction: 50,001 distinct locked usernames with `Throttle(max_fails=1)` — `elapsed_s 0.04 entries 50000 n {'user': 50000} locked 50000`.
- Per-kind cap and admission: a full user budget rejects a new user key without changing `_n`; a separate IP key is independently admitted.
- Lock preservation: a tracked key remains locked at capacity; `ok()` removes it and decrements `_n`; expiry sweep and `reset()` leave dictionary contents and counters consistent.
- Concurrent updates: 800 concurrent failures on one key produced one tracked key and the expected lock state.
- Clock movement: failures remain cumulative when time moves backwards, and a locked key is not unlocked early; the remaining lock duration increases while the clock is behind.
- Service integration: `tests.test_auth` — 20 tests, `OK`; user and IP throttles are checked independently, successful authentication resets both keys, and password/session behavior remains correct.

The mandated system `python3 -m unittest discover -s tests` was also attempted. That interpreter lacks `hashlib.scrypt`, `ruamel.yaml`, and Flask, so it ran 355 tests with dependency-driven failures/errors. This is an environment limitation; the complete suite passed under the documented Python 3.12 environment above.

## Findings

None.

## Not verified

- Long-duration production memory profiling and multi-process deployment behavior were not measured.
- The test environment used a fake clock and in-process threads; no wall-clock NTP adjustment was performed.

## Verdicts

- Throttle cap, sweep, counters, expiry, reset, lock preservation, and concurrency: PASS.
- Time/window semantics: PASS for the focused fake-clock checks; NOT VERIFIED for real NTP adjustments.
- `service.authenticate` integration: PASS.
- Full regression suite: PASS under the documented runtime.
