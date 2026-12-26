"""Viewer security, format compatibility and subprocess contract."""

import base64
import copy
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from context_replay_lab.engine import run, summarize
from context_replay_lab.protocol import checkpoints
from context_replay_lab.report import compare
from context_replay_lab.scenarios import builtin, message, probe
from context_replay_lab.viewer import MAX_BYTES, MAX_ISSUES, MAX_PROBES, render

ROOT = Path(__file__).resolve().parents[1]
ATTACK = '</script><svg onload="alert(1)"><image href="https://invalid.test/"/></svg>'


class Document(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.before = run(builtin(), window=100, top_k=1)
        self.after = run(builtin(), window=2, top_k=2)

    def test_single_has_native_disclosures_and_no_comparison_filter(self):
        html = render(self.after)
        self.assertEqual(html.count('<details class="probe">'), 12)
        self.assertNotIn('option value="regression"', html)
        self.assertIn('role="status"', html)
        self.assertIn('id="filters" hidden', html)
        self.assertEqual(html.count('data-state="unknown"'), 12)
        self.assertIn('Unobserved', html)
        self.assertEqual(html, render(self.after))

    def test_compare_by_name_and_match_cli_regression_rules(self):
        self.after["results"].reverse()
        changes = compare(self.before, self.after)
        html = render(self.before, self.after)
        self.assertEqual(html.count('class="flag"'), len(changes))
        self.assertEqual(html.count('>Regression</span>'), sum(c["regression"] for c in changes))
        self.assertIn("8 regressions", html)
        self.assertIn("9 status changes", html)
        self.assertIn("Missing</strong> <code>m13</code>", html)
        self.assertIn("Blocked</strong> <code>m14</code>", html)

    def test_lost_answer_telemetry(self):
        events = [message("m", "One"), probe("q", "Number?", ["m"], ["One"])]
        check = next(checkpoints(events))
        before = run(events, {"q": {"request_id": check.request["request_id"], "answer": "One"}})
        html = render(before, run(events, {}))
        self.assertIn("1 regression</strong> across 1 status change ", html)
        self.assertIn("Accepted answer", html)
        self.assertIn('data-key="answer" data-state="unknown"', html)

    def test_handoff_fact_is_stale_for_only_one_field(self):
        suite = json.loads((ROOT / "examples/handoff.json").read_text(encoding="utf-8"))
        checks = {c.name: c for c in checkpoints(suite)}
        traces = {}
        for key, answer in (("north-desk", "B-2"), ("north-pair", "蓝盒/B-2"),
                            ("south-check", "银盒/C-9")):
            traces[key] = {"request_id": checks[key].request["request_id"],
                           "retrieved": ["n1", "n2"], "answer": answer}
        report = run(suite, traces)
        rows = {r["probe"]: r for r in report["results"]}
        self.assertEqual(rows["north-desk"]["retrieval"]["blocked"], ["n1"])
        self.assertEqual(rows["north-pair"]["retrieval"]["status"], "pass")
        self.assertEqual(rows["south-check"]["retrieval"]["blocked"], ["n1", "n2"])
        self.assertEqual(rows["south-check"]["answer"]["status"], "pass")
        self.assertEqual(rows["north-stop"]["answer"]["status"], "unknown")
        html = render(report)
        self.assertIn("south-check", html)
        self.assertNotIn("银盒", html)

    def test_different_suites_are_not_comparable(self):
        with self.assertRaisesRegex(ValueError, "different suites"):
            render(self.before, run(builtin(0)))

    def test_content_security_policy_and_no_remote_resources(self):
        with patch("socket.socket", side_effect=AssertionError("network")):
            html = render(self.before, self.after)
        doc = Document(html)
        policy = next(a["content"] for t, a in doc.tags if t == "meta" and "http-equiv" in a)
        self.assertIn("default-src 'none'", policy)
        self.assertIn("connect-src 'none'", policy)
        self.assertNotIn("unsafe-inline", policy)
        for tag in ("script", "style"):
            sources = re.findall(f"<{tag}>(.*?)</{tag}>", html, flags=re.S)
            self.assertEqual(len(sources), 1)
            digest = base64.b64encode(hashlib.sha256(sources[0].encode()).digest()).decode()
            self.assertIn(f"{tag}-src 'sha256-{digest}'", policy)
        for tag, attrs in doc.tags:
            self.assertFalse({"src", "href", "style", "action"} & attrs.keys())
            self.assertFalse(any(key.startswith("on") for key in attrs))
        for token in ("http:", "https:", "fetch(", "innerHTML", "eval(", "url(", "@import"):
            self.assertNotIn(token, html)

    def test_raw_text_is_not_embedded(self):
        events = [message("m", ATTACK), probe("q", ATTACK, ["m"], [ATTACK])]
        check = next(checkpoints(events))
        trace = {"answer": ATTACK, "request_id": check.request["request_id"]}
        html = render(run(events, {"q": trace}))
        self.assertIn("Accepted answer", html)
        self.assertNotIn("alert(1)", html)
        self.assertNotIn("invalid.test", html)

    def test_reject_markup_and_unapproved_fields(self):
        for payload in (ATTACK, '<img src=x onerror=alert(1)>', '"><script>', "x\u2028y",
                        "&lt;svg&gt;", '{"status":"pass"}', "Z" * 65):
            for mutate in (
                lambda r: r.update(extra=payload),
                lambda r: r.update(suite=payload),
                lambda r: r["policy"].update(window=payload),
                lambda r: r["results"][0].update(probe=payload),
                lambda r: r["results"][0]["answer"].update(status=payload),
                lambda r: r["results"][1]["history"].update(missing=[payload]),
                lambda r: r["results"][-1]["retrieval"].update(blocked=[payload]),
            ):
                bad = copy.deepcopy(self.after)
                mutate(bad)
                with self.subTest(value=payload), self.assertRaises(ValueError):
                    render(self.before, bad)

    def test_reject_invalid_simulation_and_external_counts(self):
        self.after["policy"]["window"] = 0
        with self.assertRaisesRegex(ValueError, "simulation telemetry"):
            render(self.after)
        self.before["policy"] = {"mode": "external", "observations": 0}
        with self.assertRaisesRegex(ValueError, "observation count"):
            render(self.before)

    def test_oversized_probe_set(self):
        self.after["results"] = [self.after["results"][0]] * (MAX_PROBES + 1)
        with self.assertRaisesRegex(ValueError, "at most"):
            render(self.after)

    def test_too_many_diagnostic_ids(self):
        row = self.after["results"][0]
        row["history"].update(status="fail", hits=0, missing=[f"i{i}" for i in range(MAX_ISSUES + 1)])
        row["retrieval"] = row["available"] = {"status": "unknown"}
        self.after.update(results=[row], summary=summarize([row]))
        with self.assertRaisesRegex(ValueError, "evidence issues"):
            render(self.after)


class ViewCliTests(unittest.TestCase):
    def view(self, *args, data=b"", success=False):
        proc = subprocess.run([sys.executable, "-m", "context_replay_lab", "view", *args],
                              cwd=ROOT, input=data, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0 if success else 2, proc.stderr[:500])
        if success:
            self.assertTrue(proc.stdout.startswith(b"<!doctype html>"))
            self.assertEqual(proc.stderr, b"")
        else:
            self.assertEqual(proc.stdout, b"")
            self.assertNotIn(b"Traceback", proc.stderr)
            self.assertNotIn(b"alert(1)", proc.stderr)
        return proc.stdout

    def test_stdin_and_file(self):
        data = json.dumps(run(builtin())).encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "report.json")
            path.write_bytes(data)
            self.assertEqual(self.view("-", data=data, success=True), self.view(path, success=True))
            page = self.view(path, "-", data=data, success=True)
            self.assertIn(b"0 regressions", page)
            self.view(path, "-", data=b"null")
            self.view("-", "-")

    def test_bad_json_and_oversized_inputs_do_not_emit_partial_html(self):
        for bad in (b"null", b"[]", b'{"schema":"x","schema":"y"}', b"\xff",
                    b"[" * 5000, b" " * (MAX_BYTES + 1), b"9" * 100000,
                    b'{"value":NaN}', b'{"value":1e99999}', ATTACK.encode()):
            self.view("-", data=bad)

    def test_schema_and_summary(self):
        for kwargs in ({"schema": "v2"}, {"summary": {}}, {"results": []},
                       {"policy": None}, {"suite": None}, {"results": [1]}):
            self.view("-", data=json.dumps(dict(run(builtin()), **kwargs)).encode())
