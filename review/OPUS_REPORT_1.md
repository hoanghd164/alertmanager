# OPUS verification report — round 1 (alm rewrite), 2026-12-05

Verifier: Opus (read-only). No project file modified except this report. All experiments in
`/var/folders/05/k1_4g0cn5471wmwg1ssvgv3r0000gn/T/tmp.vGuxO1Buh8/x/` (scripts named below), localhost only.

## Verified OK

| Area | How |
|---|---|
| Test suite | `python -m unittest discover -s tests`: 376 tests, OK, 3 runs in a row (27-29 s). No flaky test seen. Only noise: ResourceWarnings in test_web (unclosed static files). |
| e2e | `bench/e2e_lab.py`: 21/21 checks PASS (supervisor, CLI, web login/CSRF/must-change, hot reload, kill -9 restart, state survives, SIGTERM clean). |
| State machine core | Randomized property test `prop_sm.py` (20 000 random rules/sequences incl. NaN, absent, holds, hysteresis, flap settings, on_absent modes). No "Resolved without an announced episode", no band_up/reminder/nodata outside an episode. Two violations found (V2, V3). |
| Hysteresis `<`/`<=`, overrides, states ranges | `hyst.py`: symmetric behaviour correct for `<` and `<=`; 404 exact beats `4xx` range; 404.5 falls in range. |
| Role checks on every route | `routes.py` enumerates `app.url_map`: anonymous → 401 on every `/api/*` (login 400); viewer → 403 on every mutation; must_change → 403 on everything except me/password/logout. Admin/viewer GET responses never contain the bot token or `scrypt$`. |
| Auth | fail-closed 503 path in `guard()`; scrypt N=2^14 r=8; constant-time compare; dummy hash for unknown users; password-change revokes other sessions (fingerprint). |
| CSRF / headers | JSON content-type + same-origin + per-session token (e2e checks); strict CSP without `unsafe-inline` scripts, nosniff, DENY. |
| XSS | Every `innerHTML/insertAdjacentHTML/outerHTML` sink grepped; data paths go through `esc()`, toasts use `textContent`, modal titles escaped; CSP blocks inline handlers anyway. Spot-check, not exhaustive. |
| Writers | `yinj.py`: newline/YAML-looking title and query round-trip as scalars (no injection), comments preserved, `../x` id refused, `file="../../etc/x.yml"` refused; project names via `NAME_RE` + realpath check. |
| Telegram | POST JSON, timeout (5,10), 400 no retry, 429 honours retry_after (cap 60), token scrubbed (`_clean` + urllib3 log filter); split: every chunk ≤ 4096 chars after wrapping; markdown backticks neutralised; html escaped (`split.py`). |
| Python 3.8 | `ast.parse(..., feature_version=(3,8))` on 46 files under alm/tests/bench: no error. Runtime on a real 3.8 interpreter: NOT VERIFIED. |
| Old defect list | A1 fixed (telegram.py:120-189). A2 fixed (db.py:149-161, one BEGIN IMMEDIATE tx). A3 fixed (baseline table, engine.py:483/517). A4 fixed (on_absent nodata default; seen in `grace.py` output). A5 fixed (statemachine.py:287-294; property test). A6 fixed (engine.py:370-375). A7 removed. A8 fixed (one leader per group). B1/B2 fixed (`split.py`). **B3 NOT fixed** (V12). B4 fixed (supervisor.py hang detection). **B5 NOT fixed** (V4). B7: healthcheck exceptions now propagate and abort the tick instead of being swallowed (engine.py:640-664, not inside try). C1/C2/C4/C5/C8 fixed (see rows above). C3 partially (V8). C6 partially (V13). |

## Findings

### BLOCKER

**V1 — No-data message sent for a group in failover grace (in-loop failover bypasses grace).**
`alm/engine.py:345` computes `usable` (excluding `in_grace`) BEFORE `fetch_all`; `alm/datasource.py:956-978` fails over inside `fetch_all` (note_failure → re-elect → `_grace[g]=2` at :889 → retry on the new leader) and the engine evaluates the retried result in the same tick. Absent series on a replica that has no data yet count immediately. Violates ARCH rule 8, docs/09 §5 and the AGENTS hard rule.
Repro `grace.py` (2 fake Prometheus, rule `for: 30s every: 30s`, leader A starts answering 503, replica B up but empty):
```
leader 127.0.0.1:65113 sent [('alert', 'Severity: Warning ⚠️')]
leader 127.0.0.1:65114 in_grace True sent [('nodata', 'Severity: No data ❓')]
```
Fix: after `fetch_all`, re-check `ds.in_grace(g)`/leader per group and skip evaluation (or at least skip absent stepping) for groups that switched during the fetch.

### MAJOR

**V2 — Announced flap episode is silently forgotten (Resolved never sent).**
`alm/statemachine.py:274-279` reopen of a `closed` entry with a deferred Resolved sets `announced=True` and drops `pending_resolved`; then `:287-289` (pending + OK sample) returns `None` → entry deleted, no Resolved. Needs `for` > `every` (N≥2) and flapping mute. Repro `trace.py 416`:
```
13 88 None [('flap_muted', '')] ('firing', '70', True, 1, 300, False)
15 50 None [] ('closed', '', True, 1, 240, True)      # Resolved deferred (muted)
17 72 None [] ('pending', '70', True, 2, 180, False)  # reopen, deferred Resolved dropped
18 10 None [] None                                    # entry deleted: receiver never gets Resolved
```
Fix: in the pending branch, if `e.announced` (deferred episode), go back to `closed` with the saved `pending_resolved` instead of deleting.

**V4 — Messages are lost on a transient Telegram/proxy outage; Resolved still sent for the lost alert (B5 not fixed).**
`alm/notify.py:402-431` gives each item one `send()`; `telegram.py:151-189` retries 3× over ~3 s, then the item is discarded (`failed++`). State is persisted with `announced=1` before the queue is even filled (`engine.py:393-398`), and the queue is RAM-only, so a kill after `_persist` also loses the messages. Repro `tgloss.py` (fake Telegram answers 500 three times):
```
delivery to ops failed: HTTP 500: Internal Server Error
stats {'sent': 1, 'failed': 1, 'queued': 0, ...}
POSTs 4 delivered texts: ['```\nRESOLVED disk full\n```']
```
Documented in docs/10 line 63, but for an alerting product a >3 s outage silently loses alerts. Fix: requeue retryable failures with backoff until `queue_max_age_seconds` (TTL) expires; optionally persist an outbox table.

**V5 — Wall-clock step backwards stops all evaluation until the clock catches up.**
`alm/engine.py:336-343` schedules with `time.time()`; `next_due` stays in the "future". Heartbeat keeps updating, so supervisor/health see a live engine. Repro `clock.py` (clock -1 h):
```
rules evaluated in the 10 ticks (5 min) after a -1h clock step: 0
after the clock catches up: 3
```
Fix: schedule with `time.monotonic()`, or clamp `next_due[r] = min(next_due[r], t0 + r.every_s)` each tick.

**V6 — `max_series` truncation produces false "No data" messages.**
`alm/engine.py:488-492` (rule cap) and the datasource cap (`datasource.py:434-436`, flag read at engine.py:380) drop series; entries of dropped series are then stepped as absent (`engine.py:513-516`). Prometheus result order is not guaranteed, and a growing set shifts the cut. Repro `cap.py` (`max_series: 1`, same 2 series returned in a different order):
```
firing: [('a', 'firing')]
after reorder: [('a', 'nodata'), ('b', 'firing')]
messages: [... 'Severity: No data ❓', 'Message: No data: metric stopped, last value 95 %' ...]
```
Fix: when the result was truncated, do not step unseen entries (treat like rule 8).

**V7 — Leader with failing canaries is still evaluated (cephadm mgr failover → false No data).**
`datasource.py:263` demotes the leader only after `nodata_after` probes; meanwhile `engine.py:345` keeps evaluating it, and its empty answers count as absent. With `for` ≤ `every` (N=1) this sends No data before the switch. Repro `canary.py` (canary `count(ceph_health_status)` goes empty on A, B has data):
```
leader 127.0.0.1:65286 in_grace False sent [('nodata', 'Severity: No data ❓')]
```
With the default `for: 2m` not reproduced. Fix: the engine should not count absent samples for a group whose leader's last probe had incomplete canaries (`nodata_n>0`).

**V8 — Secrets reach viewers through `/api/notify`: receiver-level `bot_token` and proxy credentials.**
`alm/service.py:1279-1285` returns `receivers` unmasked and `_mask_channel` masks only `bot_token`; `alm/notify.py:332-334` merges receiver keys over the channel, so a receiver `bot_token` works and leaks; `proxy: http://user:pass@host` is returned verbatim. Repro `leak.py` (viewer session):
```
viewer /api/notify contains receiver token: True | proxy password: True | channel token: False
```
Fix: reject unknown receiver keys (or mask them with the same `SECRET_KEY_RE`) and mask userinfo in proxy URLs (API, CLI `notify list`, `settings`).

**V9 — Catastrophic regex in `/api/logs` (any viewer can pin web threads).**
`alm/web/app.py:697-705`: the guard only catches nested quantifiers like `(a+)+`; `(.|.)*Z` passes and runs on up to 2000 lines × 2000 chars. Repro `redos.py` (one log line of N 'a'):
```
N=20 (.|.)*Z 200 0.14s ; N=22 0.55s ; N=24 2.13s   (x4 per 2 chars; a 40-char line ≈ hours)
```
Fix: no user regex (substring search) or run it with a hard time budget / RE2-like restriction (e.g. reject alternation inside a quantified group).

**V10 — Entries leak when a rule's `groups` regex changes or the rule is disabled (firing alerts never resolve).**
`alm/engine.py:125-133` prunes only removed rule ids / removed groups; `(rule, grp)` pairs no longer evaluated keep their entries forever (shown firing in status/health, no Resolved). Repro `orphan.py` (disk firing on G1, then `groups: G2`, 200 loops):
```
after groups: G2 + 200 loops: [(('disk', 'G1'), 'firing')] msgs: 0
db rows: 1
```
Fix: on reload also drop (or close/resolve) entries whose rule is disabled or whose regex no longer matches the group; drop their baseline too.

### MINOR

- **V3** `statemachine.py:269-270,390-391` — after a flap mute expires with a deferred Resolved still pending, a bad first sample reopens with `flaps=0, announced=True` and sends a second `alert` without the Resolved in between. Repro `trace.py 49` rows 23-26: `flap_muted` → (closed, deferred) → `alert`. Fix: flush the deferred Resolved before the reopen, or keep it as the same episode (no new alert).
- **V11** `engine.py:331` → `db.control_trim()` (db.py:341) and other unguarded writes before evaluation: a write lock > 5 s aborts the whole tick (then run_forever backs off up to 300 s). Repro `lock.py`: `tick raised after 5.2s: OperationalError: database is locked`. Trigger exists in product: `POST /api/db/vacuum` (app.py:743, service.py:2022) — also a breach of "web writes only control/silences/users". Fix: wrap control/reload/baseline writes in try; route vacuum through `control`.
- **V12** (B3) `engine.py:644-649` healthcheck matches the exact `HH:MM`; with interval > 60 s minutes are skipped. Repro `hc.py` (interval 90, schedule 08:01, ticks 07:59:10, 08:00:40, 08:02:10): `healthcheck messages: 0`. Text also always says `Status: RUNNING ✅`. Fix: fire when `now >= today@HH:MM` and not yet sent for that occurrence.
- **V13** `app.py:337-340` logout only clears the client cookie; a copied cookie keeps working and is refreshed on each use (`last` lives in the cookie). Repro `replay.py`: `replayed pre-logout cookie: 200`. Fix: server-side session id / per-user session generation bumped on logout.
- **V14** `engine.py:262-269` skey cache capped at 1 000 000 keys; measured 1186 B/key (`mem.py`, 6 typical ceph labels) ≈ 1.2 GB before the clear; even steady 200k series ≈ 240 MB. Fix: cap relative to series/loop (e.g. 2×) or LRU.
- **V15** `auth.py:106-110` throttle cleanup removes only expired locks; never-locked keys accumulate. Repro: 50 000 distinct failed usernames → `entries kept: 50000`. Fix: TTL on every key.
- **V16** ARCH rule 9 says the child "does not transition" while the parent is `pending`; code (`statemachine.py:233`) only ignores absent samples (docs/07 §9 documents the code behaviour). Decide which is the spec and align ARCH.

### NIT
- `requirements.txt` still lists `pymongo`. `Db(readonly)` builds `file:%s?mode=ro` without URI-escaping the path (`?`/`#` in path breaks). NaN is "OK" in `simulate` but dropped (=absent) by the datasource — simulator and engine differ for NaN. Pause swallows alerts permanently while Resolved still goes out (documented, operationally surprising). Lint does not warn when a `depends_on` parent's `groups` cannot overlap the child's.

## Test gaps
- In-loop failover + grace (V1); deferred-Resolved + reopen with N≥2 (V2/V3); clock jumps (V5); truncated results vs absent (V6); leader with failing canary while still leader (V7); receiver/proxy secret masking (V8); `/api/logs` regex cost (V9); groups regex change / disable orphans (V10); DB locked during tick (V11); healthcheck with interval > 60 s (V12); logout replay (V13).
- No test runs on Python 3.8 itself; no test of Telegram length counted in UTF-16 units (emoji-heavy texts measured 4408 UTF-16 units for a 4082-char chunk; whether Telegram rejects it is NOT VERIFIED).
- CLI destructive commands without `--yes`: verified by code reading only (cli.py:1179-1284 gate on `args.yes`); executing them was blocked by the sandbox permission policy — NOT VERIFIED at runtime. `alm config migrate`: only the existing unit tests, NOT VERIFIED further.

## Verdict per area
| Area | Verdict |
|---|---|
| 1 State machine | FAIL (V2 MAJOR, V3) |
| 2 Engine | FAIL (V1, V5, V6, V10, V11) |
| 3 Datasource | FAIL (V1, V7) |
| 4 Notify | FAIL (V4) |
| 5 Security | FAIL (V8, V9; V13 minor) — role/CSRF/auth core PASS |
| 6 Config/writers | PASS (lint gap NIT) |
| 7 CLI | NOT VERIFIED at runtime for destructive commands; read commands PASS (`alm status`) |
| 8 Docs vs code | FAIL on docs/09 §5 grace claim (V1); docs/10 retry claim matches code |
| 9 Portability | PASS (syntax); runtime 3.8 NOT VERIFIED |

## Chat summary
BLOCKER 1 · MAJOR 8 · MINOR 7 · NIT 5. Top 5: V1 failover grace bypassed (No data sent during failover), V4 alerts dropped after ~3 s Telegram outage (B5 still open), V5 clock step back freezes evaluation, V6/V7 false No data from truncation and canary-failing leader, V8 secrets visible to viewers via receivers/proxy URL.
