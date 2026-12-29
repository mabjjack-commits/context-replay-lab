"""Apply the same consistency checks before rendering or gating a report."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from context_replay_lab import trajectory as tr
from context_replay_lab.engine import run, summarize
from context_replay_lab.protocol import checkpoints
from context_replay_lab.report import compare
from context_replay_lab.scenarios import builtin, message, probe
from context_replay_lab.viewer import render

ROOT = Path(__file__).resolve().parents[1]


class TelemetryTests(unittest.TestCase):
    def reject(self, original, mutate, reason):
        bad = copy.deepcopy(original)
        mutate(bad)
        # Isolate the policy contradiction even if a status changed.
        bad["summary"] = summarize(bad["results"])
        with self.assertRaisesRegex(ValueError, reason):
            compare(original, bad, metrics=("answer",))
        with self.assertRaisesRegex(ValueError, reason):
            compare(bad, original)
        with self.assertRaisesRegex(ValueError, reason):
            render(bad)

    def accept(self, report):
        self.assertEqual(compare(report, report), [])
        self.assertIn("Replay report", render(report))

    def test_window_cli_rejects_even_with_metric_filter_and_allowance(self):
        def invoke(*args):
            return subprocess.run([sys.executable, "-m", "context_replay_lab", *args],
                                  cwd=ROOT, capture_output=True, timeout=15)

        with tempfile.TemporaryDirectory() as tmp:
            good, bad = Path(tmp, "good.json"), Path(tmp, "bad.json")
            generated = invoke("run", "--window", "100", "--format", "json")
            self.assertEqual(generated.returncode, 0)
            good.write_bytes(generated.stdout)
            report = json.loads(generated.stdout)
            report["policy"]["window"] = 0
            bad.write_text(json.dumps(report), encoding="utf-8")
            for args in (("compare", good, bad), ("compare", bad, good, "--format", "json",
                          "--metric", "answer", "--allow", "99"), ("view", bad), ("view", good, bad)):
                with self.subTest(args=args):
                    proc = invoke(*args)
                    self.assertEqual(proc.returncode, 2)
                    self.assertEqual(proc.stdout, b"")
                    self.assertIn(b"simulation telemetry", proc.stderr)
                    self.assertNotIn(b"Traceback", proc.stderr)

    def test_simulation_policy(self):
        report = run(builtin(), window=2, top_k=1)
        for change in (lambda r: r["policy"].update(top_k=0),
                       lambda r: r["policy"].update(top_k=None),
                       lambda r: r["policy"].update(window=100),
                       lambda r: r["results"][0]["answer"].update(status="pass"),
                       lambda r: r["results"][0].update(history={"status": "unknown"},
                                                        available={"status": "unknown"})):
            with self.subTest(change=change):
                self.reject(report, change, "simulation telemetry")
        self.reject(run(builtin()), lambda r: r["policy"].update(top_k=0), "simulation telemetry")
        for k in (None, 0, 2):
            self.accept(run(builtin(), window=0, top_k=k))

    def test_sparse_external_records_may_be_uninformative(self):
        checks = list(checkpoints(builtin()))[:2]
        records = {c.name: {"request_id": c.request["request_id"]} for c in checks}
        records[checks[0].name].update(history=[], answer=None)
        report = run(builtin(), records)
        self.accept(report)
        self.reject(report, lambda r: r["policy"].update(observations=0), "observation count")
        self.accept(run(builtin(), {}))

    def test_demo_retrieval_is_observed_and_uses_only_visible_messages(self):
        demo = tr.replay(tr.builtin(), adapter="first")

        def many(r):
            for metric in ("retrieval", "available"):
                r["results"][0][metric]["observed"] = 2

        self.reject(demo, many, "trajectory")
        self.reject(demo, lambda r: r["results"][0].update(
            retrieval={"status": "unknown"}, available={"status": "unknown"}), "trajectory")
        empty = tr.replay(tr.builtin(), window=0, adapter="first")
        self.accept(empty)
        self.reject(empty, lambda r: r["policy"].update(window=None), "trajectory")
        self.reject(empty, lambda r: r["policy"].update(window=1), "trajectory")

    def test_supplied_retrieval_can_be_unknown_or_outside_window(self):
        events = tr.builtin()
        replies = tr.replay(events, window=0, adapter="last", output="jsonl")
        replies[0].pop("retrieved")
        replies[2]["retrieved"] = ["n1", "turn-1-a"]
        report = tr.replay(events, replies=replies, window=0)
        self.assertEqual(report["results"][0]["retrieval"]["status"], "unknown")
        self.assertEqual(report["results"][2]["available"]["observed"], 2)
        self.accept(report)
        self.reject(report, lambda r: r["policy"].update(adapter="last"), "trajectory")

    def test_trajectory_limits_and_schema(self):
        report = tr.replay(tr.builtin(), adapter="first")
        for change in (lambda r: r.update(extra="unexpected"),
                       lambda r: r["policy"].update(transcript="0" * 63),
                       lambda r: r["policy"].update(window=tr.MAX_WINDOW + 1),
                       lambda r: r["policy"].update(adapter=False),
                       lambda r: r["results"][0]["answer"].update(status="unknown")):
            with self.subTest(change=change):
                self.reject(report, change, "report|trajectory")

        def overflow(r):
            for metric in ("history", "available"):
                r["results"][-1][metric]["observed"] += 1

        # Maximum prefix: each previous turn contributes a question and a reply.
        events = [message(f"m{i}", "x") for i in range(tr.MAX_EVENTS - tr.MAX_TURNS)]
        events += [probe(f"q{i}", "?", [], ["NONE"]) for i in range(tr.MAX_TURNS)]
        full = tr.replay(events, window=tr.MAX_WINDOW, adapter="first")
        self.accept(full)
        self.reject(full, overflow, "trajectory")

    def test_external_foreign_and_stale_ids_have_different_blocking_rules(self):
        events = [message("x", "foreign", "other"), message("y", "old"), message("z", "new"),
                  probe("p", "?", ["z"], ["new"], ["y"])]
        request = next(checkpoints(events)).request
        report = run(events, {"p": {"request_id": request["request_id"],
                                    "history": ["y", "z"], "retrieved": ["x", "y", "z"]}})
        row = report["results"][0]
        self.assertEqual(row["retrieval"]["blocked"], ["x", "y"])
        self.assertEqual(row["available"]["blocked"], ["x"])
        self.accept(report)
        self.reject(report, lambda r: r["results"][0]["available"].update(observed=5), "coverage")

    def test_union_cannot_count_a_shared_hit_twice(self):
        report = run(builtin(), window=100, top_k=1)
        self.reject(report, lambda r: r["results"][0]["available"].update(observed=2), "coverage")

    def test_channels_must_agree_on_required_evidence(self):
        report = run(builtin(), window=0, top_k=0)
        self.reject(report, lambda r: r["results"][0]["retrieval"].update(missing=["other"]),
                    "required")

        def conflict(r):
            row = r["results"][0]
            row["retrieval"].update(missing=[], blocked=["m01"], hits=1, observed=2)
            row["available"].update(missing=[], hits=1, observed=2, status="pass")

        self.reject(report, conflict, "required")

    def test_same_suite_cannot_change_the_number_of_requirements(self):
        before = run(builtin(), window=100)
        after = copy.deepcopy(before)
        after["results"][0]["history"]["hits"] = 0
        self.accept(after)  # An isolated row can legitimately have no requirements.
        with self.assertRaisesRegex(ValueError, "required"):
            compare(before, after, metrics=("answer",))
        with self.assertRaisesRegex(ValueError, "required"):
            render(before, after)
        self.assertTrue(compare(before, run(builtin(), {})))

    def test_simulation_histories_must_be_nested(self):
        events = [message("m1", "blue"), message("m2", "rain"),
                  probe("p", "colour?", ["m1"], ["blue"])]
        short, wide = run(events, window=1), run(events, window=2)
        self.assertEqual(compare(short, wide)[0]["to"], "pass")
        self.assertEqual(compare(wide, short)[0]["to"], "fail")
        bad = copy.deepcopy(wide)
        bad["results"][0]["history"]["observed"] = 1
        self.accept(bad)  # A single message could explain this report in isolation.
        for other in (short, wide):
            with self.assertRaisesRegex(ValueError, "inconsistent simulation histories"):
                compare(other, bad, metrics=("answer",))
            with self.assertRaisesRegex(ValueError, "inconsistent simulation histories"):
                render(bad, other)

        # An external adapter can choose an older message instead of the latest.
        request = next(checkpoints(events)).request
        external = run(events, {"p": {"request_id": request["request_id"], "history": ["m1"]}})
        self.assertEqual(compare(short, external)[0]["to"], "pass")

    def test_wider_simulation_cannot_lose_a_required_id(self):
        ids = ["m1", "m2", "m3"]
        events = [message(mid, mid) for mid in ids] + [probe("p", "IDs?", ids, ["all"])]
        short, wide = run(events, window=1), run(events, window=2)
        self.assertEqual(compare(short, wide), [])
        wide["results"][0]["history"]["missing"] = ["m3"]
        self.accept(wide)
        with self.assertRaisesRegex(ValueError, "inconsistent simulation histories"):
            compare(wide, short)

    def test_trajectory_label_bounds_and_foreign_ids(self):
        events = [message(f"m{i}", "x") for i in range(129)]
        ids = [m["id"] for m in events]
        events.append(probe("pick", "?", ids[:64], ["NONE"], ids[64:128]))
        replies = tr.replay(events, adapter="first", output="jsonl")
        replies[0]["retrieved"] = ids
        report = tr.replay(events, replies=replies)
        self.accept(report)

        def too_many_required(r):
            for metric in ("history", "retrieval", "available"):
                r["results"][0][metric]["hits"] = 65

        def foreign(r):
            for metric in ("history", "available"):
                r["results"][0][metric].update(status="fail", blocked=["m64"])

        self.reject(report, too_many_required, "trajectory")
        self.reject(report, lambda r: r["results"][0]["retrieval"]["blocked"].append("m128"),
                    "trajectory")
        self.reject(report, foreign, "trajectory")
