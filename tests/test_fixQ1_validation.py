"""Q1-Q4: lint of template braces and PromQL structure, rule_check_text, /api/rules/check-yaml, import-modal static checks."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alm import config as C          # noqa: E402
from alm import service              # noqa: E402
from alm.web import app as webapp    # noqa: E402
from helpers_web import ADMIN_PW, VIEWER_PW, Client, Env   # noqa: E402

warnings.simplefilter("ignore", ResourceWarning)
STATIC = os.path.join(os.path.dirname(os.path.abspath(webapp.__file__)), "static", "assets")

BAD_Q = '100 - avg by (hostname rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100'
GOOD_Q = '100 - avg by (hostname) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100'
BAD_M = "CPU {{ labels.hostname } {{ value }}{{ unit }}"
GOOD_M = "CPU {{ labels.hostname }} {{ value }}{{ unit }}"

NOTIFY = """channels: {tg: {type: telegram, bot_token: "1:abcdefghijklmnop"}}
receivers: {ops: {channel: tg, chat_id: -100123}}
groups: {team: [ops]}
"""
MAIN = """default:
  rule_defaults: {notify: team}
datasources:
  prometheus:
    G1: ["10.0.0.1:9090"]
"""


def rule(**kw):
    d = {"id": "cpu-used", "title": "CPU", "query": GOOD_Q, "levels": {80: "warning"}, "unit": "%", "message": GOOD_M}
    d.update(kw)
    return d


class QueryCheck(unittest.TestCase):
    def test_user_example_is_caught(self):
        p = C.promql_structure_problem(BAD_Q)
        self.assertIsNotNone(p)
        self.assertIn("by (", p)
        self.assertIn("position 10", p)

    def test_corrected_example_is_clean(self):
        self.assertIsNone(C.promql_structure_problem(GOOD_Q))

    def test_unbalanced(self):
        self.assertIn("unclosed `(` at position 3", C.promql_structure_problem("up (rate(x[5m])"))
        self.assertIn("unexpected `)` at position", C.promql_structure_problem("up)"))
        self.assertIn("unclosed `[`", C.promql_structure_problem("rate(x[5m"))
        self.assertIn("does not match", C.promql_structure_problem("rate(x[5m)"))
        self.assertIn("unclosed `{`", C.promql_structure_problem('up{job="a"'))

    def test_empty(self):
        for q in ("", "   \n"):
            self.assertEqual(C.promql_structure_problem(q), "query is empty")

    def test_unclosed_quote(self):
        self.assertIn("unclosed \" at position", C.promql_structure_problem('up{job="a}'))
        self.assertIn("unclosed ' at position 7", C.promql_structure_problem("up{job='a}"))

    def test_false_positive_guards(self):
        for q in ('up{job="a(b"}', "up{job='a)b'}", 'up{job="a\\"(b"}', "up{job=`a(b`}",
                  "sum(up) # trailing (comment\n", "# (\nup", 'sum by (a, b) (up{x=~"(a|b"})', "sum without () (up)",
                  "sum(up) by (hostname)", "a / on(host) group_left(role) b", 'sum by ("a.b") (up)', "up offset 5m",
                  "sum(rate(x[5m])) by (a,)"):
            self.assertIsNone(C.promql_structure_problem(q), q)

    def test_label_list_must_be_closed(self):
        self.assertIn("malformed `by (...)`", C.promql_structure_problem("sum by (a b) (up)"))
        self.assertIn("malformed `on (...)`", C.promql_structure_problem("a / on (x y) b"))


class BraceCheck(unittest.TestCase):
    def test_user_example_is_caught(self):
        p = C.template_brace_problems(BAD_M)
        self.assertEqual(len(p), 1)
        self.assertIn("`{{ labels.hostname }` is not closed with `}}`", p[0])

    def test_corrected_example_is_clean(self):
        self.assertEqual(C.template_brace_problems(GOOD_M), [])

    def test_unclosed_and_stray(self):
        self.assertIn("no closing `}}`", C.template_brace_problems("x {{ value")[0])
        self.assertIn("no opening `{{`", C.template_brace_problems("x value }}")[0])
        self.assertTrue(C.template_brace_problems("{{ a {{ b }}"))

    def test_literal_braces_are_fine(self):
        for t in ('{"a": 1}', '{"a": {"b": 1}}', "a { b } c", "{ {{ value }} }", '{"v": {{ value }}}', "{{ value | round }}",
                  "{{ labels.x }}{{ unit }}", ""):
            self.assertEqual(C.template_brace_problems(t), [], t)


class LintAndTransaction(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        for n, t in (("main.yml", MAIN), ("notify.yml", NOTIFY)):
            with open(os.path.join(self.d, n), "w") as f:
                f.write(t)

    def test_lint_errors_use_the_rule_prefix(self):
        C.write_rule(self.d, rule())
        proj = C.load_project(self.d)
        self.assertEqual(C.lint(proj)[0], [])
        r = proj.rule("cpu-used")
        r.query, r.message, r.resolved_message = BAD_Q, BAD_M, "ok {{ value"
        errs, _w = C.lint(proj)
        self.assertTrue(any(e.startswith("rule 'cpu-used': query: malformed `by (...)`") for e in errs), errs)
        self.assertTrue(any("message: unbalanced template braces: `{{ labels.hostname }`" in e for e in errs), errs)
        self.assertTrue(any("resolved_message: unbalanced template braces" in e for e in errs), errs)

    def test_unknown_placeholder_warning_kept(self):
        C.write_rule(self.d, rule(message="x {{ nope }}"))
        errs, warns = C.lint(C.load_project(self.d))
        self.assertEqual(errs, [])
        self.assertTrue(any("unknown placeholder" in w for w in warns))

    def test_transaction_refuses_bad_query_and_message(self):
        for kw in ({"query": BAD_Q}, {"message": BAD_M}):
            with self.assertRaises(C.ConfigError) as cm:
                C.write_rule(self.d, rule(**kw))
            self.assertIn("change refused, it would break the project", str(cm.exception.problems[0]))
            self.assertTrue(len(cm.exception.problems) > 1)
        self.assertFalse(os.path.exists(os.path.join(self.d, "rules")) and C.load_project(self.d).rules)

    def test_service_lint_and_save(self):
        ctx = service.Context(project_dir=self.d)
        res = service.rule_lint(ctx, rule(query=BAD_Q, message=BAD_M))
        self.assertEqual(len(res["errors"]), 2, res["errors"])
        self.assertEqual(service.rule_lint(ctx, rule())["errors"], [])
        with self.assertRaises(service.ServiceError) as cm:
            service.rule_save(ctx, rule(query=BAD_Q))
        self.assertIn("refused", cm.exception.message)


class CheckText(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        for n, t in (("main.yml", MAIN), ("notify.yml", NOTIFY)):
            with open(os.path.join(self.d, n), "w") as f:
                f.write(t)
        self.ctx = service.Context(project_dir=self.d)

    def test_yaml_error_line_column(self):
        r = service.rule_check_text(self.ctx, "rules:\n  - id: a\n    title: [unclosed\n")
        self.assertFalse(r["ok"])
        ye = r["yaml_error"]
        self.assertIsInstance(ye["line"], int)
        self.assertGreaterEqual(ye["line"], 3)
        self.assertGreaterEqual(ye["column"], 1)
        self.assertNotIn("\n", ye["message"])
        self.assertNotIn("<unicode", ye["message"])

    def test_per_rule_errors_and_shapes(self):
        good = "id: cpu-used\ntitle: CPU\nquery: '%s'\nlevels: {80: warning}\nunit: '%%'\nmessage: '%s'\n" % (GOOD_Q, GOOD_M)
        r = service.rule_check_text(self.ctx, good)                      # single mapping
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["count"], 1)
        r = service.rule_check_text(self.ctx, "- id: cpu-used\n  title: CPU\n  query: '%s'\n  levels: {80: warning}\n  unit: '%%'\n" % GOOD_Q)
        self.assertTrue(r["ok"], r)                                       # bare list
        import yaml
        txt = yaml.safe_dump({"rules": [rule(), rule(id="cpu-bad", query=BAD_Q, message=BAD_M), rule()]})
        r = service.rule_check_text(self.ctx, txt)
        self.assertFalse(r["ok"])
        by = {x["id"]: x for x in r["rules"]}
        self.assertEqual(len(by["cpu-bad"]["errors"]), 2)
        self.assertTrue(any("query: " in e for e in by["cpu-bad"]["errors"]))
        self.assertTrue(any("duplicate rule id" in e for e in by["cpu-used"]["errors"]))

    def test_existing_id_is_a_warning(self):
        C.write_rule(self.d, rule())
        r = service.rule_check_text(self.ctx, "- id: cpu-used\n  title: CPU\n  query: up\n  levels: {80: warning}\n  unit: '%'\n")
        self.assertTrue(r["ok"], r)
        self.assertIn("exists: will be skipped unless overwrite", r["rules"][0]["warnings"])

    def test_bad_shapes_and_caps(self):
        for t in ("42", "- 1\n- 2\n", "rules: 5"):
            with self.assertRaises(service.ServiceError):
                service.rule_check_text(self.ctx, t)
        with self.assertRaises(service.ServiceError):
            service.rule_check_text(self.ctx, "- {id: a}\n" * 501)
        with self.assertRaises(service.ServiceError):
            service.rule_check_text(self.ctx, "x" * 500001)
        with self.assertRaises(service.ServiceError):
            service.rule_check_text(self.ctx, 5)

    def test_cli_style_yaml_error_has_line_column(self):
        with self.assertRaises(service.YamlError) as cm:
            service.load_yaml12("a: [1\nb: 2\n")
        self.assertRegex(str(cm.exception), r"line \d+, column \d+")


class WebCheckYaml(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.close)
        self.app = webapp.create_app(base=self.env.base)
        self.admin = Client(self.app, "admin", ADMIN_PW)

    def test_endpoint(self):
        r = self.admin.post("/api/rules/check-yaml", json={"text": "a: [1\n"})
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertFalse(j["ok"])
        self.assertTrue(j["yaml_error"]["line"])
        import yaml
        txt = yaml.safe_dump({"rules": [rule(id="new-one", query=BAD_Q, message=BAD_M), rule(id="disk", query="up")]})
        j = self.admin.post("/api/rules/check-yaml", json={"text": txt}).get_json()
        self.assertFalse(j["ok"])
        self.assertEqual(j["count"], 2)
        self.assertEqual(len(j["rules"][0]["errors"]), 2)
        self.assertTrue(any(w.startswith("exists:") for w in j["rules"][1]["warnings"]))
        # no state change
        self.assertEqual({x["id"] for x in self.admin.get("/api/rules").get_json()}, {"disk", "node-down"})

    def test_bad_bodies_and_auth(self):
        for body in ({}, {"text": 5}, {"text": None}, {"text": ["x"]}):
            self.assertEqual(self.admin.post("/api/rules/check-yaml", json=body).status_code, 400, body)
        self.assertEqual(self.admin.post("/api/rules/check-yaml", json={"text": "x" * 500001}).status_code, 400)
        self.assertEqual(self.admin.post("/api/rules/check-yaml", json={"text": "42"}).status_code, 400)
        c = self.app.test_client()
        self.assertEqual(c.post("/api/rules/check-yaml", json={"text": "a: 1"}, headers={"Origin": "http://localhost"}).status_code, 401)

    def test_viewer_may_validate(self):
        v = Client(self.app, "viewer", VIEWER_PW)
        self.assertEqual(v.post("/api/rules/check-yaml", json={"text": "a: [1\n"}).status_code, 200)
        self.assertEqual(v.post("/api/rules/import", json={"text": "- {id: x}"}).status_code, 403)

    def test_import_refuses_broken_rule(self):
        import yaml
        txt = yaml.safe_dump({"rules": [rule(id="cpu-bad", query=BAD_Q)]})
        j = self.admin.post("/api/rules/import", json={"text": txt}).get_json()
        self.assertEqual(j["imported"], [])
        self.assertTrue(j["errors"])


class WebCheckYamlWithRules(WebCheckYaml):
    """with_rules=true returns the parsed rule so the editor can fill its form (Paste YAML)."""
    def test_with_rules_returns_parsed_rule(self):
        txt = "- id: ssl-x\n  title: T\n  query: up\n  when: '<='\n  levels: {5: critical, 15: warning}\n"
        j = self.admin.post("/api/rules/check-yaml", json={"text": txt, "with_rules": True}).get_json()
        self.assertEqual(j["count"], 1)
        self.assertEqual(j["rules"][0]["rule"]["when"], "<=")
        self.assertEqual(j["rules"][0]["rule"]["id"], "ssl-x")
        j = self.admin.post("/api/rules/check-yaml", json={"text": txt}).get_json()
        self.assertNotIn("rule", j["rules"][0])

    def test_static_paste_buttons(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-rules.js"), encoding="utf-8").read()
        for needle in ("data-ycopy", "data-ypaste", "data-yapply", "with_rules: true"):
            self.assertIn(needle, js)

    def test_preview_and_detect_endpoints(self):
        import yaml
        base = rule(id="prev-new", query="up")
        base["show_labels"] = ["path"]
        r = self.admin.post("/api/rules/preview", json={"rule": base, "labels": {"host": "h1", "path": "/etc/x.pem"}, "value": 1}).get_json()
        self.assertTrue(r.get("ok") or r.get("errors"), r)                              # always a verdict, never a 500
        bad = self.admin.post("/api/rules/preview", json={"rule": dict(base, query="")}).get_json()
        self.assertFalse(bad["ok"])
        self.assertEqual(self.admin.post("/api/rules/preview", json={"rule": "x"}).status_code, 400)
        self.assertEqual(self.admin.post("/api/rules/preview", json={"rule": dict(base, show_labels="path")}).status_code, 400)   # a list is required
        self.assertEqual(self.admin.post("/api/rules/detect-labels", json={"query": "   "}).status_code, 400)
        v = Client(self.app, "viewer", VIEWER_PW)
        self.assertEqual(v.post("/api/rules/preview", json={"rule": base}).status_code, 403)
        self.assertEqual(v.post("/api/rules/detect-labels", json={"query": "up"}).status_code, 403)
        self.assertEqual(v.post("/api/rules/test-query", json={"rule": base}).status_code, 403)
        self.assertEqual(self.admin.post("/api/rules/test-query", json={"rule": "x"}).status_code, 400)
        self.assertEqual(self.admin.post("/api/rules/test-query", json={"rule": dict(base, query=" ")}).status_code, 400)

    def test_static_rule_editor_has_preview_and_pickers(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-rules.js"), encoding="utf-8").read()
        for needle in ("data-detect", "data-pk", "/api/rules/preview", "/api/rules/detect-labels", "data-t=\"preview\"", "pk_show", "pk_hide", "show_labels"):
            self.assertIn(needle, js)

    def test_static_endpoints_probe_redraws_panel_only(self):
        """Every Probe click goes through probeAndShow (remembers the result, redraws #panel only, no page reload)."""
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-endpoints.js"), encoding="utf-8").read()
        self.assertEqual(js.count("API.post('/api/endpoints/probe'"), 1)            # only inside probeAndShow
        for needle in ("function probeAndShow", "withProbe(", "PROBED[", "probeAndShow(g.name, v.ep, false)", "probeAndShow(v.name, null, true)"):
            self.assertIn(needle, js)
        self.assertNotIn("location.reload", js)

    def test_alert_reset_endpoint_permissions(self):
        self.assertEqual(self.admin.post("/api/alerts/disk~nope~G1/reset", json={}).status_code, 404)
        v = Client(self.app, "viewer", VIEWER_PW)
        self.assertEqual(v.post("/api/alerts/disk~nope~G1/reset", json={}).status_code, 403)

    def test_logging_levels_round_trip_through_settings_save(self):
        """The server stores and returns exactly the list the chips send, in order, for every selection."""
        for lv in (["info", "error"], ["debug"], ["warning", "critical", "info"], ["debug", "info", "warning", "error", "critical"], ["error"]):
            r = self.admin.put("/api/settings", json={"patch": {"logging": {"levels": lv}}})
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:200])
            got = self.admin.get("/api/settings").get_json()["default"]["logging"]["levels"]
            self.assertEqual(got, lv)

    def test_static_notify_used_by_opens_a_list(self):
        d = os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets")
        js = open(os.path.join(d, "p-notify.js"), encoding="utf-8").read()
        for needle in ("data-act=\"used\"", "function showUsed", "what === 'used'", "rules.html?edit="):
            self.assertIn(needle, js)
        vi = open(os.path.join(d, "i18n.js"), encoding="utf-8").read()
        self.assertIn("Rule defaults (default notify)", vi)                  # a runtime-translated label (T of a variable): not covered by the literal scan
        notify = self.admin.get("/api/notify").get_json()
        self.assertIn("used_by", notify)                                      # the API already lists who references each name

    def test_static_settings_has_rule_defaults_notify(self):
        """`team` could not be removed from the web because rule_defaults.notify had no Settings field."""
        d = os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets")
        js = open(os.path.join(d, "p-settings.js"), encoding="utf-8").read()
        self.assertIn("['rule_defaults.notify', T('Default notify')", js)
        self.assertIn("'notify']", js)
        css = open(os.path.join(d, "theme.css"), encoding="utf-8").read()
        self.assertIn("button.pill", css)                                    # the flat clickable pill of the Notify "use(s)" button
        r = self.admin.put("/api/settings", json={"rule_defaults": {"notify": "nope-not-a-group"}})
        self.assertGreaterEqual(r.status_code, 400)                          # a name that does not exist is refused, never saved

    def test_static_settings_datasource_notify_is_a_select(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-settings.js"), encoding="utf-8").read()
        self.assertIn("T('Datasource notices go to'), T('Receiver or group that hears about leader switches.'), 'notify']", js)      # not a free-text field
        self.assertIn("['healthcheck.notify', T('Send to'), T('Receiver or group.'), 'notify']", js)                              # the heartbeat target too
        self.assertNotIn("T('Receiver or group.'), 'text']", js)
        for needle in ("t === 'notify'", "/api/notify", "optgroup"):
            self.assertIn(needle, js)

    def test_static_alert_drawer_has_reset(self):
        d = os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets")
        c, p = open(os.path.join(d, "common.js"), encoding="utf-8").read(), open(os.path.join(d, "p-alerts.js"), encoding="utf-8").read()
        for needle in ("id=\"dreset\"", "/reset", "alm:alerts-changed"):
            self.assertIn(needle, c)
        self.assertIn("alm:alerts-changed", p)
        for needle in ("id=\"breset\"", "document.getElementById('breset').onclick", "/reset"):         # the bulk "Reset selected" in the selection bar
            self.assertIn(needle, p)

    def test_static_rule_delete_uses_params_and_updates_the_list_at_once(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-rules.js"), encoding="utf-8").read()
        self.assertNotIn("'?purge_history=1'", js)                  # the client builds the query string itself (project=...)
        for needle in ("params: { purge_history: true }", "LIST = LIST.filter(function (x) { return x.id !== id; })"):
            self.assertIn(needle, js)

    def test_static_rule_form_has_no_drop_labels_field(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-rules.js"), encoding="utf-8").read()
        self.assertNotIn("inp('drop'", js)
        self.assertIn("delete d.drop_labels", js)


class LogLevelsChoice(unittest.TestCase):
    """`logging.levels` writes exactly the picked levels; empty/absent keeps the older "this level and above" threshold."""
    def _run(self, logging_cfg):
        import logging
        from types import SimpleNamespace
        from alm import runtime
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        proj = SimpleNamespace(settings={"logging": dict({"dir": d, "rotate": "none", "console": False}, **logging_cfg)}, name="p", dir=d)
        runtime._ident = lambda p: "p"
        path = runtime.setup_logging(proj, base=d, console=False)
        lg = logging.getLogger("alm.levelstest")
        for name in ("debug", "info", "warning", "error", "critical"):
            getattr(lg, name)("line-" + name)
        for h in list(logging.getLogger().handlers):
            h.flush()
            logging.getLogger().removeHandler(h)
        return open(path, encoding="utf-8").read()

    def test_exact_levels(self):
        out = self._run({"levels": ["info", "error"]})
        self.assertIn("line-info", out)
        self.assertIn("line-error", out)
        for gone in ("line-debug", "line-warning", "line-critical"):
            self.assertNotIn(gone, out, gone)

    def test_all_levels_and_threshold_fallback(self):
        out = self._run({"levels": ["debug", "info", "warning", "error", "critical"]})
        self.assertTrue(all(("line-" + n) in out for n in ("debug", "info", "warning", "error", "critical")))
        out = self._run({"level": "warning", "levels": []})               # no list: the old threshold (warning and above)
        self.assertNotIn("line-info", out)
        self.assertIn("line-warning", out)
        self.assertIn("line-critical", out)

    def test_lint_rejects_unknown_level_names(self):
        from alm import config as C
        for bad in (["info", "loud"], "info", [1]):
            errs = []
            C._validate_settings({"logging": {"levels": bad}}, errs)
            self.assertTrue(any("logging.levels" in e for e in errs), (bad, errs))
        errs = []
        C._validate_settings({"logging": {"levels": ["info", "Error"]}}, errs)          # names are case-insensitive
        self.assertFalse(any("logging.levels" in e for e in errs), errs)

    def test_static_settings_has_level_chips(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "alm", "web", "static", "assets", "p-settings.js"), encoding="utf-8").read()
        for needle in ("'logging.levels'", "t === 'levels'", "data-lvl", "Keep at least one log level."):
            self.assertIn(needle, js)
        # wire() runs after every repaint: the chip click handler must be bound once, or a click toggles several times and the chips jump around
        self.assertIn("if (!s._lvlBound)", js)
        self.assertEqual(js.count("s.addEventListener('click'"), 1)


class StaticImportModal(unittest.TestCase):
    def test_p_rules_calls_check_yaml_and_escapes(self):
        with open(os.path.join(STATIC, "p-rules.js"), encoding="utf-8") as f:
            s = f.read()
        self.assertIn("/api/rules/check-yaml", s)
        self.assertIn("ckSeq", s)                                   # stale response guard
        self.assertIn("400", s)
        i = s.index("function renderCheck")
        body = s[i:s.index("function checkNow")]
        self.assertIn("textContent", body)
        self.assertNotIn("innerHTML", body)
        self.assertIn("ok.disabled = bad", body)


if __name__ == "__main__":
    unittest.main()
