# alm - Prometheus alert engine

**English** · [Tiếng Việt](README.vi.md) · Administrator guide (Vietnamese, detailed): [docs/](docs/README.md)

`alm` polls Prometheus with your PromQL rules, keeps a per-series alert state machine in SQLite, and sends Telegram messages.
It has a CLI (`alm`) and a bilingual (EN/VI) web console. There is no Prometheus Alertmanager and no rule file in Prometheus:
rules are YAML files of this project, hot reloaded when you edit them (by hand, through the CLI, or in the console).

Install from source: see [DEPLOY.md](DEPLOY.md) (step by step) and [docs/15](docs/15-cai-dat-thu-cong.md).

## Concepts in ten lines

1. **Project** = one folder `config/<project>/` (`main.yml`, `notify.yml`, `rules/*.yml`) with its own SQLite DB `db/<project>.sqlite`; registry in `config/projects.yml`.
2. **Datasource group** = interchangeable Prometheus replicas of one cluster; the engine elects one leader per group (health, latency, canary queries).
3. Every `interval` seconds the engine runs each due rule's query once per group and classifies every returned series.
4. **Rule** = query + classification: `levels` (numbers vs thresholds, with hysteresis) or `states` (discrete codes) + who to notify.
5. A series goes `pending` for `for` (counted in samples), then `firing`; band changes, recovery, reminders (`repeat`), and **No data** (vanished series) are decided by one state machine.
6. Anti-spam: digest, flapping mute, silences, `depends_on` (parent down mutes children), baseline (first run is quiet), paced send queue.
7. **Notify** = bot (token) -> receiver (chat + topic) -> group (several receivers); rules point at a group or receiver.
8. State lives only in SQLite; the engine is its only writer. CLI and web read it and write requests to a `control` table or the YAML files.
9. `alm supervisor` runs one engine process per enabled project; `alm web` serves the console.
10. Everything you can do in the console you can do with `alm` (rules, notify, datasources, settings, silences, state, projects, DB, logs). Managing console users is CLI-only (`alm user ...`); the console only lets each person change their own password.

## Quick start on a laptop (no real Prometheus or Telegram)

Requirements: Python 3.8+ with `flask`, `requests`, `pyyaml`, `ruamel.yaml` (`waitress` optional). Tested on Python 3.10 and 3.12.

```bash
python3 -m venv venv && ./venv/bin/pip install flask requests pyyaml ruamel.yaml waitress
export ALM_HOME="$PWD"                      # base dir: config/, db/, log/
alias alm="$PWD/bin/alm"                    # launcher: python -m alm from this directory
```

Try the CLI on the test fixtures (a project with a Telegram bot token that is fake and rules that never touch the network):

```bash
mkdir -p /tmp/alm-demo/config
cp -R tests/fixtures/proj_ok /tmp/alm-demo/config/demo
cp -R tests/fixtures/shared  /tmp/alm-demo/config/shared
printf 'default: demo\nprojects:\n  demo: {enabled: true}\n' > /tmp/alm-demo/config/projects.yml
export ALM_HOME=/tmp/alm-demo

alm config check --no-network               # PASS/WARN/FAIL per area, exit 0/1/2
alm rule lint                               # semantic lint of the rules
alm rule list
alm rule simulate pool-used --values "50, 80x4, 50x3"     # state machine with fake values, no Prometheus
alm sim scenario.yml                        # parent -> child scenario (see docs/17)
```

See the engine under load against a fake Prometheus farm and a fake Telegram (all local processes, free ports):

```bash
python bench/run_bench.py --groups 10 --rules 60 --total-series 50000 --duration 60 --interval 10
python bench/e2e_lab.py                     # whole system with real processes: 21 checks, exit 0 = all passed
```

Run the real thing against your own Prometheus: create a project (`alm project create NAME`, edit its `main.yml` datasources and `notify.yml`),
then `alm config check`, `alm engine run -p NAME` in the foreground (set `msg.send_msg: false` to dry-run), and `alm web` for the console
(first login `admin` / `admin`, you must change the password; the console binds `127.0.0.1:8080` by default).

## Install from source

```bash
sudo useradd --system --home-dir /opt/alm --shell /usr/sbin/nologin alm
# put the source in /opt/alm, then:
sudo -u alm python3 -m venv /opt/alm/venv
sudo -u alm /opt/alm/venv/bin/pip install flask requests pyyaml ruamel.yaml waitress
sudo -u alm env ALM_HOME=/opt/alm /opt/alm/bin/alm config check
```

Layout, and example systemd units for `alm supervisor` and `alm web` with a dedicated user and hardening options (examples, not tested): [docs/15](docs/15-cai-dat-thu-cong.md).
Do not run `alm engine run -p X` next to a supervisor that already runs project `X` (duplicate messages).

## Run the tests

```bash
python -m unittest discover -s tests          # 375 tests passed on Python 3.12 (Mac) and 3.10 (lab server) when this was written
python tests/test_docs_examples.py --regen    # regenerate generated example blocks in docs/ after a behaviour change
```

## Measured performance (indicative)

Real engine against a fake Prometheus farm (`bench/`): on a Mac (Python 3.12) 10 groups x 3 replicas, 60 rules, ~50k series every 10 s took p50 0.52 s / p95 0.76 s per loop
at ~7 % of one core and 44-95 MB RSS; 20 x 3, 200 rules, ~199k series every 15 s took p50 2.23 s / p95 3.56 s (3 steady loops) and up to 259 MB RSS.
On the shared lab server the same shapes were slower (1.92 s mean and 9.9 s mean per loop). Fetching (HTTP + JSON parse) dominates, evaluation is single-threaded and linear in series.
Conditions and caveats: [docs/18](docs/18-kiem-thu-va-benchmark.md).

## Documentation (Vietnamese)

| Doc | Topic |
|---|---|
| [docs/README.md](docs/README.md) | index and quick lookup |
| [docs/17](docs/17-cli-alm.md) | CLI reference with real output and exit codes |
| [docs/11](docs/11-giao-dien-web.md) | web console: pages, roles, security, nginx reverse proxy |
| [docs/04](docs/04-cau-hinh.md), [05](docs/05-viet-rule.md) | `main.yml` reference, writing rules |
| [docs/07](docs/07-co-che-canh-bao.md), [08](docs/08-chong-spam.md), [16](docs/16-flow-levels-states.md) | state machine, anti-spam, why a message was or was not sent |
| [docs/09](docs/09-nguon-du-lieu.md), [10](docs/10-notify.md) | datasources and failover, notify |
| [docs/12](docs/12-log-va-luu-tru.md), [14](docs/14-van-hanh.md) | logs and storage, operations and troubleshooting |
| [docs/15](docs/15-cai-dat-thu-cong.md), [18](docs/18-kiem-thu-va-benchmark.md) | manual install, tests and benchmark |
| [docs/19](docs/19-huong-dan-theo-viec.md) | task guide: how to do each job in the console and with the CLI (Vietnamese) |
