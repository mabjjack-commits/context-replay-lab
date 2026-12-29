"""Exercise the real module entry point in fresh processes."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def invoke(*args, stdin="", code=0):
    proc = subprocess.run([sys.executable, "-m", "context_replay_lab", *args],
                          input=stdin, capture_output=True, text=True, cwd=ROOT, timeout=15)
    if proc.returncode != code or "Traceback" in proc.stderr:
        raise AssertionError((proc.returncode, proc.stderr))
    if code == 2 and proc.stdout:
        raise AssertionError("invalid inputs must leave stdout empty")
    return proc.stderr if code == 2 else proc.stdout


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def write(self, name, contents):
        path = self.work / name
        path.write_text(contents, encoding="utf-8")
        return str(path)

    def test_docs_smoke(self):
        output = invoke("run", "--window", "2", "--top-k", "1")
        self.assertIn("No model was run", output)
        self.assertIn("| early-delay | fail | pass | pass | unknown |", output)
        self.assertIn("history missing m13", output)

    def test_roundtrip_suite_and_policy(self):
        path = self.write("suite.json", invoke("suite", "--gap", "0"))
        self.assertEqual(invoke("run", "--gap", "0"), invoke("run", "--suite", path))
        self.assertEqual(invoke("export", "--gap", "0"), invoke("export", "--suite", path))

    def test_adapter_pipeline(self):
        requests = invoke("export")
        traces = subprocess.run([sys.executable, "examples/adapter.py"], input=requests,
                                text=True, capture_output=True, cwd=ROOT, check=True, timeout=15)
        output = invoke("run", "--observations", "-", "--format", "json", stdin=traces.stdout)
        report = json.loads(output)
        self.assertEqual(report["summary"]["answer"], {"pass": 3, "fail": 0, "unknown": 9})
        self.assertNotIn("PEAR-8", output)
        self.assertNotIn("callsign", output)
        self.assertEqual(output, invoke("run", "--observations", self.write("traces", traces.stdout),
                                        "--format", "json"))

    def test_empty_trace_is_unknown_and_fails_a_history_gate(self):
        # A failed producer can leave an empty file. It does not prove retention.
        empty = self.write("empty.jsonl", "")
        args = ("run", "--observations", empty, "--format", "json")
        report = invoke(*args)
        self.assertEqual(report, invoke(*args, "--require-pass", "history", code=1))
        for counts in json.loads(report)["summary"].values():
            self.assertEqual(counts, {"pass": 0, "fail": 0, "unknown": 12})

    def test_partial_reordered_answers_and_gate(self):
        requests = [json.loads(line) for line in invoke("export").splitlines()]
        traces = "\n".join(json.dumps({"probe": r["probe"], "request_id": r["request_id"],
                                       "answer": "LARCH-6"}) for r in requests[1::-1])
        result = invoke("run", "--observations", "-", "--require-pass", "answer",
                        "--format", "json", stdin=traces, code=1)
        self.assertEqual(json.loads(result)["summary"]["answer"]["pass"], 2)
        self.assertNotIn("LARCH-6", result)

    def test_compare_thresholds(self):
        before = self.write("before", invoke("run", "--window", "100", "--format", "json"))
        after = self.write("after", invoke("run", "--window", "2", "--format", "json"))
        args = ("compare", before, after, "--metric", "history")
        self.assertIn("5 regressions", invoke(*args, code=1))
        self.assertEqual(json.loads(invoke(*args, "--allow", "5", "--format", "json"))[
            "regressions"], 5)
        self.assertIn("0 regressions", invoke("compare", before, after, "--metric", "answer"))

    def test_compare_and_view_reject_impossible_window_improvement(self):
        suite = self.write("suite.json", json.dumps([
            {"session": "x", "id": "m1", "role": "user", "text": "Blue."},
            {"session": "x", "id": "m2", "role": "user", "text": "Rain."},
            {"session": "x", "probe": "p", "question": "Colour?",
             "required": ["m1"], "avoid": [], "answers": ["blue"]},
        ]))
        args = ("run", "--suite", suite, "--format", "json", "--window")
        short = self.write("short.json", invoke(*args, "1"))
        wide = json.loads(invoke(*args, "2"))
        wide["results"][0]["history"]["observed"] = 1
        bad = self.write("wide.json", json.dumps(wide))
        invoke("compare", short, bad, "--metric", "answer", "--allow", "5", code=2)
        invoke("view", bad, short, code=2)

    def test_compare_allowance_is_single_use_but_metrics_accumulate(self):
        a = self.write("before", invoke("run", "--window", "100", "--format", "json"))
        b = self.write("after", invoke("run", "--window", "2", "--format", "json"))
        args = ("compare", a, b, "--metric", "answer", "--metric=history")
        self.assertIn("5 regressions", invoke(*args, "--allow=4", code=1))
        self.assertIn("5 regressions", invoke(*args, "--allow", "5"))
        for flags in (("--allow", "4", "--allow=5"), ("--all=5", "--allow", "4"),
                      ("--allow=0", "--allow=0")):
            with self.subTest(flags=flags):
                self.assertIn("only once", invoke(*args, *flags, code=2))
        invoke("run", "--require-pass", "answer", "--require-pass", "available",
               "--top-k", "2", code=1)

    def test_second_observations_file_cannot_hide_bad_evidence(self):
        suite = self.write("desk.json", json.dumps([
            {"session": "annex", "id": "old", "role": "user", "text": "Desk 8."},
            {"session": "annex", "id": "edit", "role": "user", "text": "Use desk 12 instead."},
            {"session": "annex", "probe": "desk", "question": "Which desk?",
             "required": ["edit"], "avoid": ["old"], "answers": ["12"]},
        ]))
        request = json.loads(invoke("export", "--suite", suite))
        trace = dict(probe="desk", request_id=request["request_id"], answer="12",
                     history=["edit"], retrieved=["edit"])
        clean = self.write("clean.jsonl", json.dumps(trace))
        args = ("run", "--suite", suite, "--require-pass", "history",
                "--require-pass", "retrieval", "--format", "json")
        invoke(*args, "--observations", clean)
        for metric, data in (("history", dict(trace, history=[])),
                             ("retrieval", dict(trace, retrieved=["edit", "old"]))):
            with self.subTest(metric=metric):
                bad = self.write("bad.jsonl", json.dumps(data))
                report = json.loads(invoke(*args, "--observations", bad, code=1))
                self.assertEqual(report["results"][0][metric]["status"], "fail")
                for first, second in ((bad, clean), (clean, bad)):
                    error = invoke(*args, "--observations", first, "--obs=" + second, code=2)
                    self.assertIn("only once", error)

    def test_single_value_inputs_are_checked_before_reading_or_exporting(self):
        for args in (
            ("suite", "--gap=32", "--gap", "32"),
            ("export", "--suite", "missing", "--su=examples/handoff.json"),
            ("run", "--window", "1", "--win=100", "--require-pass", "history"),
            ("run", "--top-k=0", "--top-k", "2"),
            ("run", "--format", "md", "--format=json"),
            ("trajectory", "demo", "--adapter=stale", "--ad", "first", "--require-pass", "answer"),
            ("trajectory", "next", "--window=0", "--window=4"),
            ("trajectory", "next", "--suite", "missing", "--suite=other"),
            ("trajectory", "score", "--replies", "missing", "--rep=-"),
            ("compare", "a", "b", "--format=text", "--format", "json"),
        ):
            with self.subTest(args=args):
                self.assertIn("only once", invoke(*args, code=2))

    def test_explicit_default_gap_conflicts_with_custom_suite(self):
        for command in ("run", "export"):
            self.assertEqual(invoke(command), invoke(command, "--gap=32"))
            suite = ("--suite", "examples/handoff.json")
            for flags in (("--gap=32", *suite), (*suite, "--gap", "32")):
                with self.subTest(command=command, flags=flags):
                    invoke(command, *flags, code=2)

    def test_compare_rejects_different_gap(self):
        a = self.write("a", invoke("run", "--format", "json"))
        b = self.write("b", invoke("run", "--format", "json", "--gap", "1"))
        self.assertIn("different suites", invoke("compare", a, b, code=2))

    def test_invalid_flags_and_files(self):
        for args in (("run", "--window", "-1"), ("export", "--gap", "10001"),
                     ("run", "--observations", "-", "--top-k", "0"),
                     ("run", "--observations", str(self.work / "absent")),
                     ("export", "--suite", self.write("broken", "[1,null]")),
                     ("compare", self.write("bad", "{}"), self.write("bad2", "[]"))):
            with self.subTest(args=args):
                self.assertIn("error:", invoke(*args, code=2))

    def test_invalid_observations(self):
        for data in ("not-json", '["a"]', '{"probe":"early-control","request_id":"stale"}',
                     '{"probe":"wrong","request_id":"x"}', '{"probe":"x","answer":"secret"}'):
            with self.subTest(data=data):
                error = invoke("run", "--observations", "-", stdin=data, code=2)
                self.assertNotIn("secret", error)
                self.assertIn("error:", error)

    def test_changed_request_cannot_reuse_trace(self):
        request = json.loads(invoke("export", "--gap", "1").splitlines()[1])
        record = {key: request[key] for key in ("probe", "request_id")}
        self.assertIn("mismatch", invoke("run", "--observations", "-",
                                         stdin=json.dumps(record), code=2))

    def test_custom_unicode_suite(self):
        events = [
            {"id": "a", "role": "user", "session": "x", "text": "样本代号是松果。"},
            {"probe": "fruit", "session": "x", "question": "代号？", "required": ["a"],
             "avoid": [], "answers": ["松果", "pinecone"]},
        ]
        suite = self.write("case", json.dumps(events, ensure_ascii=False))
        request = json.loads(invoke("export", "--suite", suite))
        record = dict(probe="fruit", request_id=request["request_id"], answer="松果")
        output = invoke("run", "--suite", suite, "--observations", "-", "--require-pass", "answer",
                        stdin=json.dumps(record))
        self.assertIn("| fruit | unknown | unknown | unknown | pass |", output)
