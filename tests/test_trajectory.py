"""Closed-loop selector, typed timeline and black-box JSONL client checks."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from context_replay_lab import trajectory as tr
from context_replay_lab.engine import run
from context_replay_lab.report import compare
from context_replay_lab.scenarios import message, probe
from context_replay_lab.viewer import render

ROOT = Path(__file__).resolve().parents[1]


def invoke(*args, stdin=b"", code=0):
    proc = subprocess.run([sys.executable, "-m", "context_replay_lab", *args],
                          input=stdin, cwd=ROOT, capture_output=True, timeout=20)
    if proc.returncode != code or b"Traceback" in proc.stderr or (code == 2 and proc.stdout):
        raise AssertionError((proc.returncode, proc.stdout[:100], proc.stderr[:300]))
    return (proc.stderr if code == 2 else proc.stdout).decode("utf-8")


def respond(request, answer, **extra):
    return {"turn": request["turn"], "request_id": request["request_id"],
            "answer": answer, **extra}


def next_request(events, replies, **kwargs):
    return tr.replay(events, replies=replies, output="next", **kwargs)


class TrajectoryTests(unittest.TestCase):
    def setUp(self):
        self.events = tr.builtin()
        self.replies = tr.replay(self.events, adapter="first", output="jsonl")

    def test_snapshot_and_noninterference(self):
        first = next_request(self.events, [])
        self.assertEqual(first["request_id"],
                         "73fba5e187f301ee7d349996d80efdf1a52ca5a4078228de30a89c3d3bd9bd1d")
        self.assertEqual(set(first), {"protocol", "session", "turn", "messages",
                                      "question", "request_id"})
        self.assertEqual(set(first["messages"][0]), {"id", "text", "role"})
        self.events[1].update(probe="hidden-name", answers=["hidden-answer"], required=[])
        self.events[2]["text"] = "unseen future"
        self.assertEqual(first, next_request(self.events, []))

    def test_other_session_cannot_influence_request_or_digest(self):
        third = next_request(self.events, self.replies[:2])
        altered = [self.replies[0], dict(self.replies[1], answer="PRIVATE-SOUTH")]
        self.assertEqual(third, next_request(self.events, altered))
        self.assertEqual([m["id"] for m in third["messages"]], ["n1", "turn-1-q", "turn-1-a"])
        self.assertEqual(third["messages"][-1]["text"], self.replies[0]["answer"])
        self.assertNotIn("south", json.dumps(third))

    def test_chain_binds_even_dropped_answers(self):
        records = tr.replay(self.events, adapter="first", output="jsonl", window=0)
        records[0]["answer"] = "different"
        third = next_request(self.events, records[:2], window=0)
        self.assertEqual(third["messages"], [])
        with self.assertRaisesRegex(ValueError, "turn 3 request_id mismatch"):
            tr.replay(self.events, replies=records, window=0)

    def test_reconstructed_path_fingerprint_ignores_key_order(self):
        records = [dict(reversed(list(r.items()))) for r in self.replies]
        demo = tr.replay(self.events, adapter="first")
        scored = tr.replay(self.events, replies=records)
        other = tr.replay(self.events, adapter="last")
        self.assertEqual(demo["policy"]["transcript"], scored["policy"]["transcript"])
        self.assertNotEqual(demo["policy"]["transcript"], other["policy"]["transcript"])
        self.assertEqual(compare(demo, scored), [])
        self.assertEqual(compare(demo, other), [])
        self.assertIn("reconstructed history", render(scored))

    def test_two_valid_paths_and_wrong_echo(self):
        first = self.replies
        last = tr.replay(self.events, adapter="last", output="jsonl")
        self.assertNotEqual(first[0]["answer"], last[0]["answer"])
        self.assertNotEqual(first[2]["request_id"], last[2]["request_id"])
        for records in (first, last):
            self.assertEqual(tr.replay(self.events, replies=records)["summary"]["answer"]["pass"], 7)
        # The third turn must echo the actual choice, not another valid lot.
        altered = first[:2] + [dict(first[2], answer=last[0]["answer"])]
        report = tr.replay(self.events[:5], replies=altered)
        self.assertEqual(report["results"][2]["answer"]["status"], "fail")

    def test_correction_can_fail_even_if_the_followup_is_consistent(self):
        baseline = tr.replay(self.events, adapter="first")
        stale = tr.replay(self.events, adapter="stale")
        self.assertEqual(stale["results"][4]["retrieval"]["blocked"], ["turn-3-a"])
        self.assertEqual(stale["results"][5]["answer"]["status"], "pass")
        changes = compare(baseline, stale)
        self.assertEqual([(c["probe"], c["metric"]) for c in changes],
                         [("north-edit", "retrieval"), ("north-edit", "answer")])
        self.assertEqual(stale["suite"], baseline["suite"])
        html = render(baseline, stale)
        self.assertIn("2 regressions", html)
        self.assertNotIn("MICA-5", html)

    def test_harness_history_cannot_be_forged(self):
        first = next_request(self.events, [], window=0)
        reply = respond(first, "PINE-7", history=["n1"])
        with self.assertRaisesRegex(ValueError, "invalid reply fields"):
            tr.replay(self.events[:2], replies=[reply], window=0)
        del reply["history"]
        row = tr.replay(self.events[:2], replies=[reply], window=0)["results"][0]
        self.assertEqual(row["history"]["missing"], ["n1"])
        self.assertEqual(row["answer"]["status"], "pass")
        self.assertEqual(row["available"]["status"], "unknown")

    def test_reject_unknown_foreign_duplicate_and_future_retrieval(self):
        for bad in (["not-seen"], ["s1"], ["n1", "n1"], ["turn-3-a"], ["n2"]):
            records = self.replies[:2] + [dict(self.replies[2], retrieved=bad)]
            with self.subTest(ids=bad), self.assertRaises(ValueError):
                next_request(self.events, records)

    def test_reject_malformed_timeline_before_first_call(self):
        for tail in (
            message("turn-1-a", "collision"),
            dict(self.events[4], copy="turn-2-a", required=["turn-2-a"]),
            dict(self.events[4], copy="turn-3-a", required=["turn-3-a"]),
            dict(self.events[4], copy="n1", required=["n1"]),
            dict(self.events[4], required=[]), dict(self.events[4], answers=["x"]),
            dict(self.events[4], required=["n2"]), self.events[1],
        ):
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                next_request(self.events[:4] + [tail], [])

    def test_no_score_during_request_generation(self):
        with patch.object(tr, "score", side_effect=AssertionError("label access")):
            self.assertEqual(next_request(self.events, self.replies), {"done": True})
            tr.replay(self.events, adapter="last", output="jsonl")

    def test_different_protocols_never_compare(self):
        events = [message("id", "Earlier"), probe("p", "Q?", ["id"], ["X"])]
        independent = run(events)
        trajectory = tr.replay(events, adapter="first")
        self.assertNotEqual(independent["suite"], trajectory["suite"])
        trajectory["suite"] = independent["suite"]
        with self.assertRaisesRegex(ValueError, "different suites"):
            compare(independent, trajectory)

    def test_injected_policy_is_rejected(self):
        report = tr.replay(self.events, adapter="first")
        for field, value in (("adapter", "<script>"), ("window", True), ("window", 321)):
            broken = copy.deepcopy(report)
            broken["policy"][field] = value
            with self.assertRaisesRegex(ValueError, "trajectory policy"):
                render(broken)

    def test_invalid_replies(self):
        for invalid in ({"turn": True}, {"turn": 0}, {"request_id": "stale"}, {"answer": None},
                        {"answer": " "}, {"answer": "a" * 4097}, {"answer": "\ud800"},
                        {"retrieved": "n1"}, {"extra": "field"}):
            with self.subTest(field=list(invalid)), self.assertRaises(ValueError):
                next_request(self.events, [dict(self.replies[0], **invalid)])

    def test_bounded_timeline(self):
        for events in ([message("id", "x")] * 257,
                       [probe(f"p{i}", "?", [], ["a"]) for i in range(65)],
                       [message("x", "x" * 4097), self.events[1]],
                       [dict(self.events[1], required=["x"] * 65)]):
            with self.assertRaises(ValueError):
                next_request(events, [])


class TrajectoryCliTests(unittest.TestCase):
    def test_real_feedback_loop_via_stdin(self):
        # The client sees only next's one-line wire payload, never the labeled suite.
        stream = b""
        for index, answer in enumerate(("LIME-3", "REED-4", "LIME-3", "REED-4",
                                        "MICA-5", "MICA-5", "REED-4"), 1):
            raw = invoke("trajectory", "next", "--replies", "-", stdin=stream)
            self.assertEqual(len(raw.splitlines()), 1)
            request = json.loads(raw)
            self.assertEqual(request["turn"], index)
            if index == 3:
                self.assertEqual(request["messages"][-1]["text"], "LIME-3")
                self.assertNotIn("REED-4", raw)
                self.assertNotIn("MICA-5", raw)
            stream += (json.dumps(respond(request, answer)) + "\n").encode()
        self.assertEqual(json.loads(invoke("trajectory", "next", "--replies", "-", stdin=stream)),
                         {"done": True})
        output = invoke("trajectory", "score", "--replies", "-", "--require-pass", "answer",
                        "--format", "json", stdin=stream)
        self.assertEqual(json.loads(output)["summary"]["answer"]["pass"], 7)
        self.assertNotIn("LIME-3", output)
        invoke("trajectory", "score", "--replies", "-", "--require-pass", "retrieval",
               stdin=stream, code=1)

    def test_duplicate_missing_reordered_extra_and_blank_replies(self):
        data = invoke("trajectory", "demo", "--format", "jsonl").encode()
        lines = data.splitlines(keepends=True)
        for wrong in (b"", b"".join(lines[:-1]), lines[0] + data, data + lines[-1],
                      lines[1] + lines[0] + b"".join(lines[2:]), data + b"\n",
                      b'{"turn":1,"turn":1}', b"9" * 65537, b"\xff", b"{}\n" * 65):
            invoke("trajectory", "score", "--replies", "-", stdin=wrong, code=2)

    def test_real_decision_gates_and_viewer(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp, "a.json"), Path(tmp, "b.json")
            a.write_text(invoke("trajectory", "demo", "--format", "json"), encoding="utf-8")
            b.write_text(invoke("trajectory", "demo", "--adapter", "stale", "--format", "json",
                                "--require-pass", "answer", code=1), encoding="utf-8")
            self.assertIn("2 regressions", invoke("compare", a, b, code=1))
            self.assertIn("2 regressions", invoke("view", a, b))
            invoke("compare", a, b, "--metric", "answer", "--allow", "1")

    def test_custom_suite_file_and_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "suite.json")
            path.write_text(invoke("trajectory", "suite"), encoding="utf-8")
            self.assertEqual(invoke("trajectory", "demo", "--suite", path),
                             invoke("trajectory", "demo"))
            path.write_bytes(b" " * 262145)
            invoke("trajectory", "next", "--suite", path, code=2)
        invoke("trajectory", "demo", "--adapter", "not-a-command", code=2)
        invoke("trajectory", "demo", "--window", "321", code=2)
        invoke("trajectory", "demo", "--format", "jsonl", "--require-pass", "history", code=2)
