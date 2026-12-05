"""Keeps docs/*.md honest.

1. Every fenced ```yaml block whose first line is ``# example: rule|main|notify`` must load with
   alm.config.load_project and pass alm.config.lint with NO errors and NO warnings
   (add ``allow-warnings`` to the marker line when the doc explains the warning).
2. Every ``<!-- gen ... -->`` marker is followed by a fenced ```text block holding generated output
   (statemachine.simulate timelines, rendered notifier messages). The block must equal what the code
   produces today. Regenerate after a behaviour change with:

       ~/.venvs/alertmanager-demo/bin/python tests/test_docs_examples.py --regen

Marker syntax (one line, key=value, values with spaces in double quotes)::

    <!-- gen sim rule=<rule id> values="0 0 80 -" interval=30 [settings=flap_max:2,band_change:both]
         [hold=3:parent_pending,5:inhibited] [baseline=1] -->
    <!-- gen notify rule=<rule id> values="0 80" [interval=30] [labels=hostname:ceph-01,pool:rbd] [grp=CEPH-HCM01]
         [series=N] [settings=digest.threshold:2,band_change:improving] -->
    <!-- gen tg form=markdown|html|text [topic=12] [chat=-100123] [text="line1\\nline2"] -->

``rule=`` refers to the `id` of a ``# example: rule`` block anywhere in docs/. ``-`` in values = series absent.
"""
import glob
import os
import re
import shlex
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from alm import config as cfg  # noqa: E402
from alm import statemachine as sm  # noqa: E402
from alm.notify import Notifier  # noqa: E402
from alm.util import fmt_duration  # noqa: E402

DOCS = os.path.join(ROOT, "docs")

STUB_MAIN = """\
default:
  interval: 30
  rule_defaults:
    notify: team
datasources:
  prometheus:
    CEPH-HCM01: ["10.0.0.1:9095", "10.0.0.2:9095"]
    CEPH-HAN01: ["10.0.1.1:9095"]
    K8S-HCM01: ["10.0.2.1:9090"]
    WEB-HCM01: ["10.0.3.1:9090"]
  canary:
    CEPH-HCM01: ['count(ceph_health_status)']
"""

STUB_NOTIFY = """\
channels:
  tg-main: {type: telegram, bot_token: "123456:ABCDEFGHIJKLMNOPQRSTUVWX"}
receivers:
  ops: {channel: tg-main, chat_id: -1001234567890, topic_id: 12}
  oncall: {channel: tg-main, chat_id: -1001234567890, topic_id: 14}
  boss: {channel: tg-main, chat_id: -1009876543210}
groups:
  team: [ops]
  ceph-team: [ops]
  k8s-team: [ops]
  web-team: [ops]
  platform-ops: [ops]
  escalate: [ops, oncall, boss]
contacts:
  hoanghd3: "@hoanghd3"
  alice: "@alice"
"""

BLOCK_RE = re.compile(r"^```yaml[ \t]*\n(# example:[^\n]*)\n(.*?)^```[ \t]*$", re.S | re.M)
GEN_RE = re.compile(r"<!--\s*gen\s+(.*?)\s*-->\s*\n+```text\n(.*?)^```[ \t]*$", re.S | re.M)


# ---------------------------------------------------------------------------- extraction
def doc_files():
    return sorted(glob.glob(os.path.join(DOCS, "*.md")))


def read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def example_blocks():
    """[(file, kind, flags, body)]"""
    out = []
    for p in doc_files():
        for m in BLOCK_RE.finditer(read(p)):
            head = m.group(1)[len("# example:"):].split()
            if not head:
                continue
            out.append((os.path.basename(p), head[0], head[1:], m.group(2)))
    return out


def write_project(base, name, main, notify, rules=None):
    d = os.path.join(base, name)
    os.makedirs(os.path.join(d, "rules"))
    with open(os.path.join(d, "main.yml"), "w") as f:
        f.write(main)
    with open(os.path.join(d, "notify.yml"), "w") as f:
        f.write(notify)
    for i, body in enumerate(rules or []):
        with open(os.path.join(d, "rules", "r%02d.yml" % i), "w") as f:
            f.write(body)
    return d


def check_project(d):
    """-> (errors, warnings); load errors are returned as errors."""
    try:
        proj = cfg.load_project(d)
    except cfg.ConfigError as e:
        return list(e.problems), []
    return cfg.lint(proj)


def all_rule_dicts():
    import yaml
    out = {}
    for fname, kind, flags, body in example_blocks():
        if kind != "rule":
            continue
        data = yaml.safe_load(body)
        lst = data.get("rules") if isinstance(data, dict) else data
        for r in lst or []:
            if r["id"] in out and out[r["id"]] != r:
                raise AssertionError("rule id %r is defined twice in docs with different bodies" % r["id"])
            out[r["id"]] = r
    return out


# ---------------------------------------------------------------------------- generators
def parse_marker(s):
    kv = {}
    for tok in shlex.split(s):
        k, _, v = tok.partition("=")
        kv[k] = v
    return kv


def _settings(spec):
    st = sm.Settings()
    flat = {}
    for part in filter(None, (spec or "").split(",")):
        k, _, v = part.partition(":")
        flat[k] = v
    for k, v in flat.items():
        if k == "band_change":
            st.band_change = v
        elif k in ("flap_window", "flap_max", "flap_mute"):
            setattr(st, k, int(v))
    return st


def _values(s):
    out = []
    for tok in s.split():
        out.append(None if tok == "-" else float(tok))
    return out


def _num(v):
    if v is None:
        return "-"
    return str(int(v)) if float(v).is_integer() else str(v)


def _table(rows):
    widths = [len(h) for h in ("loop", "t", "value", "band", "state")]
    cells = []
    for r in rows:
        c = [str(r.loop), fmt_duration(r.t), _num(r.value), r.band, r.state]
        for i, x in enumerate(c):
            widths[i] = max(widths[i], len(x))
        cells.append((c, " | ".join(r.messages)))
    heads = ("loop", "t", "value", "band", "state")
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(heads)) + "  messages"]
    for c, msg in cells:
        lines.append("  ".join(x.ljust(widths[i]) for i, x in enumerate(c)) + "  " + msg)
    return "\n".join(l.rstrip() for l in lines)


def gen_sim(kv, rules):
    rule = cfg.Rule.from_dict(rules[kv["rule"]])
    hold = {}
    for part in filter(None, kv.get("hold", "").split(",")):
        i, _, k = part.partition(":")
        hold[int(i) - 1] = k
    rows = sm.simulate(rule, _values(kv["values"]), int(kv.get("interval", "30")), _settings(kv.get("settings")),
                       baseline=kv.get("baseline") == "1", hold_for=hold or None)
    return _table(rows)


def _nc():
    import yaml
    return cfg.NotifyConfig.from_dict(yaml.safe_load(STUB_NOTIFY))


def gen_notify(kv, rules):
    """Run the state machine for N series, hand every event to a real Notifier (sink, no network)."""
    rule_d = dict(rules[kv["rule"]])
    rule_d.setdefault("notify", "team")
    rule = cfg.Rule.from_dict(rule_d)
    values = _values(kv["values"])
    interval = int(kv.get("interval", "30"))
    grp = kv.get("grp", "CEPH-HCM01")
    labels = {}
    for part in filter(None, kv.get("labels", "").split(",")):
        k, _, v = part.partition(":")
        labels[k] = v
    n_series = int(kv.get("series", "1"))
    st = _settings(kv.get("settings"))
    msg_settings = {"digest": {"threshold": 5, "max_items": 20}, "msg": {}}
    for part in filter(None, kv.get("settings", "").split(",")):
        k, _, v = part.partition(":")
        if k.startswith("digest."):
            msg_settings["digest"][k.split(".", 1)[1]] = int(v)
    items = []
    cur = [0]
    nt = Notifier(_nc(), msg_settings, sink=lambda it: items.append((cur[0], it)))
    entries = {}
    recv = {}
    now = 1_800_000_000.0
    for loop, v in enumerate(values):
        cur[0] = loop
        for s in range(n_series):
            lab = dict(labels)
            if n_series > 1:
                lab["hostname"] = "ceph-%02d" % (s + 1)
            key = s
            ent, evs = sm.step(rule, entries.get(key), v, sm.Ctx(now, interval, st, False, None), lab, grp, "k%d" % s)
            if ent is None or ent.state == "gone":
                entries.pop(key, None)

            else:
                entries[key] = ent
            send = [e for e in evs if not e.quiet]
            for e in send:
                # same bookkeeping as Engine._dispatch: alert-like events route and remember, the rest reuse
                if e.kind in ("alert", "band_up", "improving", "flapping", "flap_muted"):
                    e.receivers = nt.route(rule, e.severity or "warning")
                    saved = recv.setdefault(key, [])
                    saved.extend(r for r in e.receivers if r not in saved)
                else:
                    e.receivers = list(recv.get(key, [])) or nt.route(rule, e.severity or "warning")
            if send:
                nt.submit(send, rule)
            if key not in entries:
                recv.pop(key, None)
        nt.flush()
        now += interval
    # one block per distinct text; the receivers that got it are listed on the header line
    blocks = []
    for loop, it in items:
        for b in blocks:
            if b[0] == loop and b[1] == it.kind and b[2] == it.text:
                b[3].append(it.receiver)
                break
        else:
            blocks.append((loop, it.kind, it.text, [it.receiver]))
    out = []
    for loop, kind, text, rcv in blocks:
        out.append("-> %s [%s] (loop %d)" % (", ".join(rcv), kind, loop + 1))
        out.append(text)
        out.append("")
    return "\n".join(out).rstrip()


def gen_tg(kv, rules):
    """Body that TelegramChannel.send() would POST (real code path, fake transport)."""
    import json
    from alm.channels.telegram import TelegramChannel
    ch = TelegramChannel({"msg": {"form_msg": kv.get("form", "markdown")}})
    seen = {}

    class R(object):
        status_code = 200

        def json(self):
            return {"ok": True}

    def fake_post(cfg, method, body, timeout):
        seen["method"], seen["body"] = method, body
        return R()
    ch._post = fake_post
    cfgd = {"bot_token": "123456:ABCDEFGHIJKLMNOPQRSTUVWX", "chat_id": kv.get("chat", "-1001234567890"), "name": "ops"}
    if kv.get("topic"):
        cfgd["topic_id"] = kv["topic"]
    res = ch.send(cfgd, kv.get("text", "---- Pool used ----\\nMessage: x").replace("\\n", "\n"))
    assert res.ok, res
    return "POST /bot<token>/%s\n%s" % (seen["method"], json.dumps(seen["body"], indent=2, ensure_ascii=False))


GENERATORS = {"sim": gen_sim, "notify": gen_notify, "tg": gen_tg}


def generated_blocks():
    """[(file, marker_kv, body)]"""
    out = []
    for p in doc_files():
        for m in GEN_RE.finditer(read(p)):
            kv = parse_marker(m.group(1).split(None, 1)[1] if " " in m.group(1) else "")
            kv["_kind"] = m.group(1).split()[0]
            out.append((p, kv, m.group(2)))
    return out


def regen():
    rules = all_rule_dicts()
    for p in doc_files():
        text = read(p)

        def sub(m):
            parts = m.group(1).split(None, 1)
            kv = parse_marker(parts[1] if len(parts) > 1 else "")
            body = GENERATORS[parts[0]](kv, rules)
            head = m.group(0)[:m.start(2) - m.start(0)]
            return head + body + "\n```"
        new = GEN_RE.sub(sub, text)
        if new != text:
            with open(p, "w", encoding="utf-8") as f:
                f.write(new)
            print("regenerated", p)


# ---------------------------------------------------------------------------- tests
class DocsExamples(unittest.TestCase):
    def test_there_are_examples(self):
        kinds = [k for _f, k, _fl, _b in example_blocks()]
        self.assertIn("rule", kinds)
        self.assertIn("main", kinds)
        self.assertIn("notify", kinds)
        self.assertTrue(generated_blocks())

    def test_rule_examples_load_and_lint(self):
        with tempfile.TemporaryDirectory() as base:
            n = 0
            for fname, kind, flags, body in example_blocks():
                if kind != "rule":
                    continue
                n += 1
                d = write_project(base, "r%d" % n, STUB_MAIN, STUB_NOTIFY, [body])
                errs, warns = check_project(d)
                self.assertEqual(errs, [], "%s rule block #%d:\n%s\n%s" % (fname, n, body, errs))
                if "allow-warnings" not in flags:
                    self.assertEqual(warns, [], "%s rule block #%d:\n%s\n%s" % (fname, n, body, warns))

    def test_rule_library_loads_together(self):
        """All blocks of 06-rule-mau.md in ONE project: ids must be unique across the library."""
        bodies = [b for f, k, fl, b in example_blocks() if k == "rule" and f.startswith("06-")]
        self.assertTrue(bodies)
        with tempfile.TemporaryDirectory() as base:
            d = write_project(base, "lib", STUB_MAIN, STUB_NOTIFY, bodies)
            errs, warns = check_project(d)
            self.assertEqual(errs, [])

    def test_main_examples(self):
        with tempfile.TemporaryDirectory() as base:
            n = 0
            for fname, kind, flags, body in example_blocks():
                if kind != "main":
                    continue
                n += 1
                d = write_project(base, "m%d" % n, body, STUB_NOTIFY)
                errs, warns = check_project(d)
                self.assertEqual(errs, [], "%s main block #%d:\n%s\n%s" % (fname, n, body, errs))
                if "allow-warnings" not in flags:
                    self.assertEqual(warns, [], "%s main block #%d:\n%s\n%s" % (fname, n, body, warns))

    def test_notify_examples(self):
        with tempfile.TemporaryDirectory() as base:
            n = 0
            for fname, kind, flags, body in example_blocks():
                if kind != "notify":
                    continue
                n += 1
                main = "default: {rule_defaults: {}}\ndatasources: {prometheus: {G1: ['10.0.0.1:9090']}}\n"
                d = write_project(base, "n%d" % n, main, body)
                errs, warns = check_project(d)
                self.assertEqual(errs, [], "%s notify block #%d:\n%s\n%s" % (fname, n, body, errs))
                if "allow-warnings" not in flags:
                    self.assertEqual(warns, [], "%s notify block #%d:\n%s\n%s" % (fname, n, body, warns))

    def test_generated_blocks_match_code(self):
        rules = all_rule_dicts()
        for p, kv, body in generated_blocks():
            want = GENERATORS[kv["_kind"]](kv, rules)
            self.assertEqual(body.rstrip("\n"), want,
                             "%s: stale generated block %r (run tests/test_docs_examples.py --regen)" % (os.path.basename(p), kv))


if __name__ == "__main__":
    if "--regen" in sys.argv:
        regen()
    else:
        unittest.main()
