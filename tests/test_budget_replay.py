"""Replay prefixes are anonymous at selection time and scored only after planning."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from context_replay_lab import budget, budget_replay as br
from context_replay_lab.scenarios import budget_replay_example, message, probe

ROOT = Path(__file__).resolve().parents[1]


def large_case(size, probes=1, limit=8):
    events = [message(f"x{i}", "Synthetic") for i in range(size)]
    settings = {m["id"]: {"priority": 1, "cost": 1} for m in events}
    events += [probe(f"q{i}", "Which?", [], ["NONE"]) for i in range(probes)]
    return events, {"schema": br.POLICY, "limit": limit, "messages": settings}


def cli(*args, data=b"", code=0, seed="42"):
    p = subprocess.run([sys.executable, "-m", "context_replay_lab", *args], input=data,
                       cwd=ROOT, capture_output=True, timeout=15, env={"PYTHONHASHSEED": seed})
    if p.returncode != code or b"Traceback" in p.stderr or (code == 2 and p.stdout):
        raise AssertionError((p.returncode, p.stdout[:100], p.stderr[:250]))
    return p.stderr if code == 2 else p.stdout


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.events, self.policy = budget_replay_example()

    def test_same_prefix_opposite_labels(self):
        report = br.run(self.events, self.policy)
        self.assertEqual([s["pass"] for s in report["summary"].values()], [2, 3, 4])
        self.assertEqual(report["summary"]["exact"],
                         {"pass": 4, "fail": 1, "hits": 8, "required": 8, "blocked": 1})
        _, current, audit, pickup, tool = report["results"]
        for name in budget.STRATEGIES:
            self.assertEqual(current["plans"][name]["kept"], audit["plans"][name]["kept"])
        self.assertEqual(current["plans"]["exact"]["evidence"]["blocked"], ["r1"])
        self.assertEqual(audit["plans"]["recent"]["evidence"]["missing"], ["r1"])
        self.assertEqual(pickup["plans"]["density"]["evidence"]["missing"], ["t1"])
        self.assertEqual(tool["plans"]["recent"]["kept"], ["u3", "u4"])
        self.assertEqual(tool["plans"]["exact"]["kept"], ["u1", "u2", "u3"])

    def test_selector_receives_only_anonymous_prefixes_before_any_grades(self):
        timeline = []
        real_select, real_grade = budget._select, br.evidence

        def select(units, limit, strategy):
            timeline.append("select")
            self.assertIsInstance(units, tuple)
            self.assertEqual(limit, 8)
            self.assertIn(strategy, budget.STRATEGIES)
            for u in units:
                self.assertEqual(set(asdict(u)), {"ids", "cost", "priority", "must_keep",
                                                 "group", "choice", "superseded_by"})
                for alias in u.ids + u.superseded_by:
                    self.assertRegex(alias, r"^m[0-9]+$")
                if u.group:
                    self.assertRegex(u.group, r"^g[0-9]+$")
                if u.choice:
                    self.assertRegex(u.choice, r"^c[0-9]+$")
            if len(timeline) <= 3:
                self.assertEqual(units, (budget.Unit(("m0",), None, None, 3, 12, False, ()),))
            return real_select(units, limit, strategy)

        def grade(*args):
            timeline.append("grade")
            return real_grade(*args)

        self.policy["messages"]["r2"].update(choice="private-choice", supersedes=["r1"])
        with patch.object(budget, "_select", side_effect=select), patch.object(br, "evidence", grade):
            br.run(self.events, self.policy)
        self.assertEqual(timeline, ["select"] * 15 + ["grade"] * 15)

    def test_oracle_mutation_changes_grades_without_changing_planner_inputs(self):
        def inspect():
            with patch.object(br, "_plan", wraps=br._plan) as spy:
                report = br.run(self.events, self.policy)
                return spy.call_args_list, report

        inputs, original = inspect()
        for e in self.events:
            if "probe" in e:
                e.update(question="Private question", answers=["Private answer"],
                         required=e["avoid"], avoid=e["required"])
            else:
                e["text"] = "Private text"
        changed_inputs, altered = inspect()
        self.assertEqual(inputs, changed_inputs)
        self.assertNotEqual(original["summary"], altered["summary"])
        self.assertNotEqual(original["suite"], altered["suite"])
        self.assertNotIn("Private", json.dumps(altered) + br.markdown(altered))
        for a, b in zip(original["results"], altered["results"]):
            for strategy in budget.STRATEGIES:
                self.assertEqual(a["plans"][strategy]["kept"], b["plans"][strategy]["kept"])

    def test_foreign_and_later_events_do_not_adjust_prior_plan(self):
        before = br.run(self.events, self.policy)
        self.policy["messages"]["t1"].update(priority=9999, group="reading")
        self.policy["messages"]["r2"].update(supersedes=["r1"])
        self.events.append(message("future", "Do not include", "class"))
        self.policy["messages"]["future"] = {"cost": 1, "priority": 9999, "supersedes": ["r2"]}
        after = br.run(self.events, self.policy)
        self.assertEqual(before["results"][0], after["results"][0])
        self.assertEqual(before["results"][-1], after["results"][-1])
        for plan in after["results"][1]["plans"].values():
            self.assertEqual(plan["kept"], ["r2", "r3"])

    def test_interleaved_noncontiguous_group_preserves_chronology(self):
        events, policy = large_case(4)
        policy["messages"]["x0"].update(group="pair", must_keep=True)
        policy["messages"]["x2"].update(group="pair")
        for plan in br.run(events, policy)["results"][0]["plans"].values():
            self.assertEqual(plan["kept"], ["x0", "x1", "x2", "x3"])
        events.insert(1, probe("split", "?", [], ["NONE"]))
        with self.assertRaisesRegex(ValueError, "span a probe"):
            br.run(events, policy)

    def test_permutations_and_effective_limit(self):
        original = copy.deepcopy(self.policy)
        expected = br.run(self.events, self.policy)
        self.assertEqual(self.policy, original)
        self.policy["messages"] = dict(reversed(self.policy["messages"].items()))
        self.policy["limit"] = 1
        new = br.run(self.events, self.policy, limit=8,
                     strategies=["exact", "density", "recent", "exact"])
        self.assertEqual(expected, new)
        self.assertNotEqual(expected["policy"], br.run(self.events, self.policy, limit=9)["policy"])

    def test_no_grade_or_partial_result_on_late_infeasibility(self):
        with patch.object(br, "evidence", side_effect=AssertionError("premature score")):
            with self.assertRaisesRegex(ValueError, "mandatory cost"):
                br.run(self.events, self.policy, limit=1)
            rows = br.run(self.events, self.policy, strategies=["density"], observations=True)
        self.assertEqual(len(rows), 5)
        self.assertEqual(set(rows[0]), {"probe", "request_id", "history"})

    def test_strict_policy_and_suite(self):
        for change in (
            lambda e, p: p.update(check={}), lambda e, p: p.update(limit=True),
            lambda e, p: p.update(schema=budget.SCHEMA),
            lambda e, p: p["messages"].pop("r3"),
            lambda e, p: p["messages"].update(extra={"priority": 9, "cost": 1}),
            lambda e, p: p["messages"]["r1"].update(supersedes=["r2"]),
            lambda e, p: p["messages"]["r2"].update(supersedes=["t1"]),
            lambda e, p: p["messages"]["r2"].update(group=[]),
            lambda e, p: p["messages"]["r1"].update(answers=["oracle"]),
            lambda e, p: p["messages"]["r1"].update(text="extra"),
            lambda e, p: p["messages"]["r1"].update(cost=0),
            lambda e, p: p["messages"]["u4"].update(priority=False),
            lambda e, p: e[2].update(required=["t1"]),
            lambda e, p: e[2].update(avoid=["r2"]),
            lambda e, p: e.insert(0, probe("early", "?", [], ["NONE"])),
        ):
            events, policy = budget_replay_example()
            change(events, policy)
            with self.subTest(change=change), self.assertRaises(ValueError):
                br.run(events, policy)
        self.events.append(message("after", "ignored?"))
        self.policy["messages"]["after"] = {"cost": -1, "priority": 5}
        with self.assertRaisesRegex(ValueError, "cost"):
            br.run(self.events, self.policy)

    def test_planner_and_aggregate_bounds(self):
        for size, n, limit in ((129, 1, 8), (1, 1, 8193), (128, 5, 8192)):
            events, policy = large_case(size, n, limit)
            with self.assertRaisesRegex(ValueError, "exact"):
                br.run(events, policy)
            self.assertEqual(len(br.run(events, policy, strategies=["recent"])["results"]), n)
        for size, n in ((1025, 1), (1, 33)):
            with self.assertRaises(ValueError):
                br.run(*large_case(size, n), strategies=["recent"])
        zero = br.run(*large_case(1, 32, 0))
        self.assertEqual(zero["summary"]["exact"]["pass"], 32)


class ReplayCliTests(unittest.TestCase):
    def test_export_to_original_replay_and_view(self):
        with tempfile.TemporaryDirectory() as directory:
            suite = Path(directory, "suite.json")
            suite.write_bytes(cli("budget", "replay-example", "suite"))
            paths = []
            for strategy in ("exact", "recent"):
                rows = cli("budget", "replay", "--strategy", strategy, "--format", "observations")
                report = cli("run", "--suite", suite, "--observations", "-", "--format", "json",
                             data=rows)
                parsed = json.loads(report)
                self.assertEqual(parsed["summary"]["history"]["pass"], 5 if strategy == "exact" else 2)
                for metric in ("retrieval", "available", "answer"):
                    self.assertEqual(parsed["summary"][metric]["unknown"], 5)
                path = Path(directory, strategy)
                path.write_bytes(report)
                paths.append(path)
            self.assertIn(b"3 regressions", cli("compare", *paths, code=1))
            self.assertIn(b"3 regressions", cli("view", *paths))

    def test_roundtrip_gate_and_order(self):
        args = ("budget", "replay", "--format", "json")
        raw = cli(*args)
        self.assertEqual(raw, cli(*args, "--require-evidence", code=1))
        self.assertIn(b"| exact | 4 | 1 | 8/8 | 1 |", cli("budget", "replay"))
        policy = cli("budget", "replay-example", "policy")
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp, "suite")
            suite.write_bytes(cli("budget", "replay-example", "suite"))
            self.assertEqual(raw, cli(*args, "--suite", suite, "--policy", "-", "--strategy=exact",
                                      "--strategy", "recent", "--strategy=density", seed="8", data=policy))
            cli(*args, "--suite", suite, "--policy", "-", data=policy + b" " * budget.MAX_BYTES, code=2)
            cli(*args, "--suite", suite, "--policy", "-", data=b'{"limit":0,"limit":1}', code=2)

    def test_reject_ambiguous_gates_and_partial_exports(self):
        for flags in (("--require-evidence", "--req"), ("--limit", "1", "--limit=8"),
                      ("--format", "observations"), ("--suite", "-"), ("--policy", "-"),
                      ("--suite", "-", "--policy", "-"), ("--format", "json", "--format=md"),
                      ("--strategy", "recent", "--format", "observations", "--require-evidence"),
                      ("--strategy", "recent", "--format", "observations", "--limit", "1")):
            with self.subTest(flags=flags):
                self.assertIn(b"error:", cli("budget", "replay", *flags, code=2))
