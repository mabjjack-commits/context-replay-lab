"""Independent subset oracle, planning invariants and public CLI contract."""

import copy
import itertools
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from context_replay_lab import budget
from context_replay_lab.scenarios import budget_case

ROOT = Path(__file__).resolve().parents[1]


def item(mid, cost=1, priority=1, **extra):
    return dict(id=mid, cost=cost, priority=priority, **extra)


def case(*messages, limit=5):
    return {"schema": budget.SCHEMA, "limit": limit, "messages": list(messages)}


def enumerate_plans(data):
    # Deliberately enumerate individual messages, without using the planner's
    # grouping, ordering, DP, scoring or integer masks.
    messages = data["messages"]
    retired = {mid for m in messages for mid in m.get("supersedes", [])}
    feasible = {}
    for flags in itertools.product([False, True], repeat=len(messages)):
        chosen = [m for m, keep in zip(messages, flags) if keep]
        ids = tuple(m["id"] for m in chosen)
        if retired.intersection(ids) or any(m.get("must_keep") and m["id"] not in ids
                                           for m in messages):
            continue
        if any(a.get("group") and a["group"] == b.get("group")
               and (a["id"] in ids) != (b["id"] in ids) for a in messages for b in messages):
            continue
        choices = [(m["choice"], m.get("group"), None if "group" in m else m["id"])
                   for m in chosen if "choice" in m]
        if len(set(choices)) != len({key[0] for key in choices}):
            continue
        spent = sum(m["cost"] for m in chosen)
        if spent <= data["limit"]:
            feasible[ids] = (sum(m["priority"] for m in chosen), -spent, flags[::-1])
    return feasible


class BudgetTests(unittest.TestCase):
    def test_seeded_exhaustive_reference_and_forced_losses(self):
        rng = random.Random(46021)
        valid = invalid = 0
        for trial in range(240):
            rows = []
            choices = {key: rng.choice([None, "a", "b"]) for key in ("g1", "g2")}
            for i in range(rng.randint(1, 8)):
                m = item(f"i{i}", rng.randint(1, 6), rng.randint(0, 8), must_keep=rng.random() < .12)
                group = rng.choice([None, None, "g1", "g2"])
                if group:
                    m["group"] = group
                choice = choices[group] if group else rng.choice([None, "a", "b"])
                if choice:
                    m["choice"] = choice
                earlier = [a["id"] for a in rows if not group or group != a.get("group")]
                if earlier and rng.random() < .15:
                    m["supersedes"] = [rng.choice(earlier)]
                rows.append(m)
            data = case(*rows, limit=rng.randrange(17))
            feasible = enumerate_plans(data)
            with self.subTest(trial=trial):
                if not feasible:
                    invalid += 1
                    with self.assertRaisesRegex(ValueError, "infeasible"):
                        budget.run(data)
                    continue
                valid += 1
                winner = max(feasible, key=feasible.get)
                optimum = feasible[winner][0]
                report = budget.run(data)
                for row in report["results"]:
                    kept = tuple(row["kept"])
                    self.assertIn(kept, feasible)
                    score, cost, _ = feasible[kept]
                    self.assertEqual((row["priority"], row["spent"]), (score, -cost))
                    self.assertEqual(row["remaining"], data["limit"] + cost)
                    self.assertEqual(row["gap"], optimum - score)
                    self.assertCountEqual([mid for d in row["decisions"] for mid in d["ids"]],
                                          [m["id"] for m in rows])
                    for decision in row["decisions"]:
                        selected = decision["reason"] in ("mandatory", "selected")
                        self.assertTrue(all((mid in kept) == selected for mid in decision["ids"]))
                        mid = decision["ids"][0]
                        forced = [v[0] for ids, v in feasible.items() if mid in ids]
                        expected = None
                        if row["strategy"] == "exact" and not selected and forced:
                            expected = optimum - max(forced)
                        self.assertEqual(decision["forced_loss"], expected)
                self.assertEqual(tuple(report["results"][-1]["kept"]), winner)
        self.assertGreater(valid, 100)
        self.assertGreater(invalid, 20)

    def test_conflict_and_cost_of_forcing(self):
        report = budget.run(budget_case("conflict"))
        self.assertEqual(report["suite"], "ed4c096d4ea83b5a221e58bf0c5aa9cd4d9861de60df5d2a0cd21f1946fc59af")
        recent, greedy, exact = report["results"]
        self.assertEqual([r["priority"] for r in (recent, greedy, exact)], [13, 15, 20])
        self.assertEqual([r["gap"] for r in (recent, greedy, exact)], [7, 5, 0])
        self.assertEqual(exact["kept"], ["policy", "request", "result", "route"])
        self.assertEqual([d["forced_loss"] for d in exact["decisions"]], [None, None, None, 5, 7])

    def test_larger_priority_can_lose_evidence(self):
        data = budget_case("correction")
        recent, _, exact = budget.run(data)["results"]
        self.assertGreater(exact["priority"], recent["priority"])
        self.assertEqual(recent["evidence"]["status"], "pass")
        self.assertEqual(exact["evidence"]["missing"], ["terms"])
        self.assertEqual(exact["decisions"][0]["reason"], "superseded")
        self.assertEqual(exact["decisions"][0]["superseded_by"], ["update"])
        data["check"] = {"required": [], "avoid": ["poster"]}
        new = budget.run(data)["results"][-1]
        self.assertEqual(new["evidence"]["blocked"], ["poster"])
        self.assertEqual(new["decisions"], exact["decisions"])

    def test_interleaved_group_and_distinct_id_namespace(self):
        data = case(item("old", group="pair"), item("pair"), item("new", group="pair"), limit=2)
        for row in budget.run(data)["results"]:
            self.assertEqual(row["kept"], ["old", "new"])
        data["messages"][0]["must_keep"] = True
        for row in budget.run(data, limit=3)["results"]:
            self.assertEqual(row["kept"], ["old", "pair", "new"])
            self.assertEqual(row["decisions"][-1]["reason"], "mandatory")
        with self.assertRaisesRegex(ValueError, "mandatory cost 2 exceeds limit 1"):
            budget.run(data, limit=1)

    def test_retirement_is_permanent_and_never_implied_by_text(self):
        data = case(item("a"), item("b", supersedes=["a"]), item("c", cost=9, supersedes=["b"]))
        for row in budget.run(data)["results"]:
            self.assertEqual(row["kept"], [])
            self.assertEqual(row["decisions"][-1]["reason"], "exceeds-free-budget")
        data["messages"][0]["must_keep"] = True
        with self.assertRaisesRegex(ValueError, "mandatory group was superseded"):
            budget.run(data)

    def test_mandatory_choice_consumes_one_slot(self):
        data = case(item("a", must_keep=True, choice="v"), item("b", choice="v", priority=100))
        for row in budget.run(data)["results"]:
            self.assertEqual(row["kept"], ["a"])
            self.assertEqual(row["decisions"][1]["reason"], "alternative-kept")
            self.assertIsNone(row["decisions"][1]["forced_loss"])
        data["messages"][1]["must_keep"] = True
        with self.assertRaisesRegex(ValueError, "conflicting mandatory"):
            budget.run(data)

    def test_zero_budget_and_zero_priority_tie_break(self):
        data = case(item("a", priority=0), limit=0)
        for row in budget.run(data)["results"]:
            self.assertEqual(row["kept"], [])
            self.assertEqual(row["evidence"], {"status": "unknown"})
        exact = budget.run(data, limit=1)["results"][-1]
        self.assertEqual(exact["kept"], [])
        self.assertEqual(exact["decisions"][0]["reason"], "tie-break")
        self.assertEqual(exact["decisions"][0]["forced_loss"], 0)
        data = case(item("old", 1, 4), item("new", 2, 4), limit=2)
        self.assertEqual(budget.run(data)["results"][-1]["kept"], ["old"])

    def test_long_case_no_input_mutation_or_text_in_reports(self):
        data = budget_case("long")
        original = copy.deepcopy(data)
        report = budget.run(data)
        self.assertEqual(data, original)
        self.assertEqual([r["evidence"]["status"] for r in report["results"]],
                         ["fail", "pass", "pass"])
        self.assertNotIn("RIVER-34", json.dumps(report) + budget.markdown(report))
        self.assertNotEqual(report["suite"], budget.run(data, limit=11)["suite"])

    def test_strict_complexity_limits_and_explicit_heuristics(self):
        messages = [item(f"x{i}") for i in range(1024)]
        data = case(*messages[:128], limit=8192)
        self.assertEqual(budget.run(data)["results"][-1]["spent"], 128)
        for other in (case(*messages[:129]), case(item("x"), limit=8193)):
            with self.assertRaisesRegex(ValueError, "exact needs"):
                budget.run(other)
        big = case(*messages, limit=1_000_000)
        rows = budget.run(big, strategies=["density", "recent"])["results"]
        self.assertTrue(all(r["gap"] is None and r["spent"] == 1024 for r in rows))
        big["messages"].append(item("overflow"))
        with self.assertRaises(ValueError):
            budget.run(big, strategies=["recent"])

    def test_heuristics_skip_large_messages_and_continue(self):
        data = case(item("fill", 1, 1), item("large", 3, 6), item("first", 2, 8), limit=3)
        for row in budget.run(data, strategies=["recent", "density"])["results"]:
            self.assertEqual(row["kept"], ["fill", "first"])
            self.assertEqual(row["decisions"][1]["reason"], "insufficient-remaining")

    def test_invalid_cases(self):
        bad = [None, [], {}, case(), case(item("a"), item("a")), case(item("a", group="x"),
               item("b", group="x", choice="y")), case(item("a", group="g"),
               item("b", group="g", supersedes=["a"])), case(item("x", supersedes=["y"]), item("y")),
               dict(case(item("a")), schema="v0"), dict(case(item("a")), extra=True)]
        for key, values in {
            "id": ["bad | ID", "", True], "priority": [True, 1.2, -1, 1000001],
            "cost": [0, -1, 1.0, False, 1000001], "must_keep": [1, None, "yes"],
            "group": ["", None], "choice": [[], 1], "text": ["", "x" * 2049, "\ud800"],
            "supersedes": [["a", "a"], ["b"], "a"], "other": [5],
        }.items():
            bad.extend(case(item("a"), dict(item("b"), **{key: v})) for v in values)
        for check in (None, {}, {"required": ["a"], "avoid": ["a"]},
                      {"required": ["absent"], "avoid": []}):
            bad.append(dict(case(item("a")), check=check))
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ValueError):
                budget.run(data)
        for limit in (False, 1.5, -1, 1000001):
            with self.assertRaises(ValueError):
                budget.run(case(item("a")), limit=limit)


def cli(*args, code=0, data=b"", seed="0"):
    proc = subprocess.run([sys.executable, "-m", "context_replay_lab", "budget", *args],
                          input=data, capture_output=True, cwd=ROOT, timeout=15,
                          env={"PYTHONHASHSEED": seed})
    if proc.returncode != code or b"Traceback" in proc.stderr or (code == 2 and proc.stdout):
        raise AssertionError((proc.returncode, proc.stdout[:120], proc.stderr[:300]))
    return proc.stderr if code == 2 else proc.stdout


class BudgetCliTests(unittest.TestCase):
    def test_round_trip_stdin_file_and_hash_seed(self):
        raw = cli("example", "conflict")
        expected = cli("run", "--format", "json")
        args = ("run", "--format", "json", "--input")
        self.assertEqual(cli(*args, "-", data=raw, seed="73"), expected)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "case.json")
            path.write_bytes(raw)
            self.assertEqual(cli(*args, path, seed="911"), expected)
        self.assertIn(b"forcing costs 5 priority", cli("run"))

    def test_gates_preserve_output(self):
        args = ("run", "--format", "json")
        baseline = cli(*args)
        self.assertEqual(cli(*args, "--max-gap", "7"), baseline)
        self.assertEqual(cli(*args, "--max-gap", "6", code=1), baseline)
        self.assertEqual(cli(*args, "--require-evidence", code=1), baseline)
        cli(*args, "--strategy", "exact", "--require-evidence")
        data = json.dumps(case(item("x"))).encode()
        cli(*args, "--input", "-", "--require-evidence", data=data, code=1)
        for strategy in ("exact", "recent"):
            cli(*args, "--strategy", strategy, "--max-gap", "1", code=2)

    def test_gap_boundary_and_duplicate_spellings(self):
        args = ("run", "--strategy", "density", "--strategy=exact", "--format=json")
        raw = cli(*args)
        self.assertEqual(json.loads(raw)["results"][0]["gap"], 5)
        self.assertEqual(cli(*args, "--max-gap", "4", code=1), raw)
        self.assertEqual(cli(*args, "--max-gap=5"), raw)
        for flags in (("--max-gap", "4", "--max-gap=5"), ("--max-gap=5", "--max-gap", "4"),
                      ("--max-gap=4", "--max-gap=4"), ("--max-gap", "0", "--max", "5"),
                      ("--max-g=5", "--max-gap", "5")):
            with self.subTest(flags=flags):
                self.assertIn(b"--max-gap", cli(*args, *flags, code=2))

    def test_single_use_budget_options(self):
        for flags in (("--require-evidence", "--require-evidence"),
                      ("--require-evidence", "--req"), ("--limit", "11", "--limit=8"),
                      ("--case", "conflict", "--case=correction"),
                      ("--format", "md", "--format=json"),
                      ("--input", "absent", "--input=-")):
            with self.subTest(flags=flags):
                error = cli("run", *flags, code=2)
                self.assertIn(b"only once", error)
                self.assertNotIn(b"absent", error)

    def test_bad_inputs_never_print_a_partial_report(self):
        for raw in (b'{"limit":0,"limit":1}', b'{"a":NaN}', b'[1.0]', b'9' * 50000, b'\xff',
                    b'[' * 5000, b' ' * (budget.MAX_BYTES + 1)):
            self.assertIn(b"error:", cli("run", "--input", "-", data=raw, code=2))
        self.assertIn(b"mandatory cost", cli("run", "--limit", "0", code=2))
        self.assertIn(b"exact needs", cli("run", "--limit", "8193", code=2))
        cli("run", "--limit", "8193", "--strategy", "density")
