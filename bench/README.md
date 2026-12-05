# alm bench

Measures the real `alm` engine (real Clock, threads, SQLite) against a fake Prometheus farm at the target scale
(10-20 Ceph groups x 3 replicas, 60-200 rules, 50k-200k series per loop, with churn so the state machine and notifier work).

| file | role |
|---|---|
| `gen_project.py` | writes a complete project dir (main.yml, notify.yml, rules/*.yml, queries.json) for N groups x R replicas |
| `fake_prom_scale.py` | multi-process fake Prometheus farm (one worker process per group, R ports each), pre-serialised responses |
| `fake_tg.py` | lean fake Telegram (counts and discards messages), separate process |
| `leanhttp.py` | shared minimal keep-alive HTTP server |
| `run_bench.py` | builds project, starts farm + fake Telegram, runs the engine, prints summary / JSON, `--sweep` |
| `lab.sh` | rsync + run on the lab server with resource limits and cleanup |

## Run

```
python bench/run_bench.py --groups 10 --rules 60 --total-series 50000 --duration 60 --interval 10 --profile
python bench/run_bench.py --groups 20 --rules 200 --total-series 200000 --duration 90 --interval 15
python bench/run_bench.py --sweep workers=4,8,16,32 --duration 40
python bench/run_bench.py --ceph-only-leader --flap-replica --duration 120      # failover + cephadm-style single ceph replica
python bench/run_bench.py --no-notify ...                                       # isolate engine from notifier
```

Key options: `--workers` (datasource_policy.max_workers), `--rules`, `--groups`, `--replicas`, `--total-series`, `--duration`/`--loops`,
`--interval` (engine tick), `--time-scale` (rule `every`/`for` are divided by it; default 30/interval so a 30s rule runs every tick),
`--warmup` (loops excluded from steady-state stats), `--fine-timing` (time step/skey/parse/json/http; thread-seconds for worker-thread items),
`--profile` (cProfile of loop `--profile-loop`, default 4), `--json-out FILE`, `--quiet`.
Ports: `--base-port 0` picks a free consecutive range in 19100-19900 (groups*replicas + 1 for the fake Telegram).

Local vs lab: `bench/lab.sh <same args>` (never run by tooling; the lead runs it). Env `CPUS`, `MEM`, `SSH_HOST/PORT/KEY`.

## What is measured

- Loop duration p50/p95/max (steady loops only; "full-loop" = loops where nearly all rules were due).
- Phases per loop (wrappers installed from the bench, engine untouched): `fetch` (ds.fetch_all), `evaluate`/`evaluate_net` (evaluate minus
  notifier submit), `persist` (+ `sql_*` breakdown), `notify_submit`, `notify_flush`, `publish` (status blob), `reload` (config signature stat),
  `other`, `probe_thread` (runs in a side thread, not part of the tick). `sqlite_total` = all SQLite writes per loop.
- Series/s (busy = series per loop / loop duration), queries per loop, RSS (start/end/peak), engine CPU vs wall, farm and fake Telegram CPU
  (separate processes, subtract nothing), DB size, messages (notifier vs fake Telegram), lag, GC collections and pause time, load average before/after.
- Series per loop is lower than the all-due total because rules have `every` 30s/60s/5m (scaled); the 5m rules run rarely in short runs.

## Notes / caveats

- The farm rotates 6 pre-built response variants by wall clock (`--rotate`, default 2 x interval): ~1% of series cross 72/83/93/85 levels
  and back (alerts fire and resolve), ~0.5% vanish for two phases (nodata path), parent rules flip (depends_on inhibition).
- `--profile` on Python 3.12 profiles all threads (sys.monitoring); on 3.8-3.10 cProfile only sees the main thread, so use `--fine-timing` for worker-thread cost.
- `--flap-replica` makes replica 0 answer 503 periodically (not connection refused). With `--ceph-only-leader` the ceph owner is the first live replica.
- Shared lab host is noisy (load ~7.5): compare runs by `load_avg`, repeat, prefer p50 over max.
- Smoke test: `python -m unittest tests.test_bench_smoke` (~6 s).
