import copy
import io
import unittest

from context_replay_lab.engine import run, score, simulate
from context_replay_lab.protocol import checkpoints, decode, observations
from context_replay_lab.report import compare
from context_replay_lab.scenarios import builtin, message, probe


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.checks = {c.name: c for c in checkpoints(builtin())}

    def test_default_suite_snapshot(self):
        report = run(builtin(), window=2, top_k=1)
        self.assertEqual(report["suite"],
                         "9f97f32c08de166bd82a04e06dede146f27591ea2f767f4e02328e029bc544ff")
        self.assertEqual(len(self.checks), 12)
        self.assertEqual(report["summary"]["answer"]["unknown"], 12)
        self.assertEqual(report["summary"]["available"]["pass"], 10)

    def test_early_fact_drops_out(self):
        for name, expected in (("early-control", "pass"), ("early-delay", "fail")):
            check = self.checks[name]
            row = score(check, simulate(check.request, 2, 1))
            self.assertEqual(row["history"]["status"], expected)
            self.assertEqual(row["retrieval"]["status"], "pass")

    def test_zero_window_and_disabled_search(self):
        check = self.checks["early-delay"]
        self.assertEqual(simulate(check.request, 0, 0), {"history": [], "retrieved": []})
        self.assertEqual(simulate(check.request, 0, None), {"history": []})

    def test_split_evidence(self):
        row = score(self.checks["follow-time"],
                    {"history": ["m04"], "retrieved": ["m03", "m02"], "answer": "09:10"})
        self.assertEqual(row["history"]["missing"], ["m02", "m03"])
        self.assertEqual(row["retrieval"]["hits"], 2)
        self.assertEqual(row["available"]["status"], "pass")
        self.assertEqual(row["answer"]["status"], "fail")

    def test_superseded_evidence(self):
        check = self.checks["after-edit"]
        row = score(check, {"history": ["m07", "m06"], "retrieved": ["m07", "m06"],
                            "answer": " b-03\n"})
        self.assertEqual(row["history"]["status"], "pass")
        self.assertEqual(row["retrieval"]["blocked"], ["m06"])
        self.assertEqual(row["retrieval"]["status"], "fail")
        self.assertEqual(row["answer"]["status"], "pass")

    def test_expiry_boundary(self):
        for name, expected in (("before-expiry", "pass"), ("at-expiry", "fail")):
            row = score(self.checks[name], {"answer": "IVY-4"})
            self.assertEqual(row["answer"]["status"], expected)
        self.assertEqual(score(self.checks["at-expiry"], {"answer": "NONE"})["answer"]["status"],
                         "pass")

    def test_correct_abstention_does_not_hide_foreign_access(self):
        row = score(self.checks["isolation"],
                    {"history": ["m11"], "retrieved": ["m11"], "answer": "NONE"})
        for key in ("history", "retrieval", "available"):
            self.assertEqual(row[key]["status"], "fail")
            self.assertEqual(row[key]["blocked"], ["m11"])
        self.assertEqual(row["answer"]["status"], "pass")

    def test_empty_and_missing_are_distinct(self):
        check = self.checks["citation"]
        row = score(check, {"history": [], "retrieved": None, "answer": ""})
        self.assertEqual(row["history"]["status"], "fail")
        self.assertEqual(row["retrieval"]["status"], "unknown")
        self.assertEqual(row["available"]["status"], "unknown")
        self.assertEqual(row["answer"]["status"], "fail")
        self.assertEqual(score(check, {})["answer"]["status"], "unknown")

    def test_citation_requires_source(self):
        check = self.checks["citation"]
        for answer in ("42 g", "42 g [m14]", "not 42 g [m13]", "42 g [m13] or 45 g"):
            self.assertEqual(score(check, {"answer": answer})["answer"]["status"], "fail")
        self.assertEqual(score(check, {"answer": "42 g [m13]"})["answer"]["status"], "pass")

    def test_no_future_messages_or_labels(self):
        request = self.checks["before-edit"].request
        self.assertEqual(set(request), {"probe", "session", "request_id", "question", "messages"})
        self.assertNotIn("m07", {m["id"] for m in request["messages"]})
        self.assertNotIn("B-03", str(request))
        with self.assertRaisesRegex(ValueError, "unseen"):
            score(self.checks["before-edit"], {"retrieved": ["m07"]})

    def test_invalid_trace_values(self):
        for trace in ({"answer": 4}, {"history": "m01"}, {"retrieved": ["m01", "m01"]}):
            with self.subTest(trace=trace), self.assertRaises(ValueError):
                score(self.checks["early-control"], trace)


class ProtocolTests(unittest.TestCase):
    def test_bad_suites(self):
        fact = message("f", "map")
        question = probe("q", "Which?", ["f"], ["map"])
        cases = [
            [], [fact], [fact, fact, question], [question, fact], [fact, question, question],
            [fact, dict(question, session="green")], [fact, dict(question, avoid=["f"])],
            [fact, dict(question, answers=[])], [fact, dict(question, typo=1)],
            [fact, dict(question, probe="x|boom")], [dict(fact, text=" "), question],
        ]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                list(checkpoints(case))

    def test_duplicate_json_keys(self):
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            decode('{"answer":"a","answer":"b"}')

    def test_duplicate_records(self):
        with self.assertRaisesRegex(ValueError, "duplicate observation"):
            observations(io.StringIO('{"probe":"a","request_id":"x"}\n' * 2))

    def test_changed_labels_invalidate_comparison(self):
        events = builtin()
        original = run(events)
        events[-1]["answers"].append("42g [m13]")
        with self.assertRaisesRegex(ValueError, "different suites"):
            compare(original, run(events))

    def test_compare_matches_names_and_does_not_offset_losses(self):
        before = run(builtin(), window=100, top_k=0)
        after = run(builtin(), window=2, top_k=1)
        after["results"].reverse()
        changes = compare(before, after)
        self.assertEqual(sum(c["regression"] for c in changes), 7)
        self.assertTrue(any(not c["regression"] for c in changes))

    def test_missing_telemetry_is_a_regression_after_pass(self):
        events = builtin()
        changes = compare(run(events), run(events, {}))
        self.assertEqual(len(changes), 12)
        self.assertEqual(sum(c["regression"] for c in changes), 11)
        self.assertTrue(all(c["to"] == "unknown" for c in changes))
        self.assertTrue(all(c["regression"] == (c["from"] == "pass") for c in changes))

    def test_reject_missing_policy_and_boolean_counts(self):
        report = run(builtin())
        bad = copy.deepcopy(report)
        del bad["policy"]
        with self.assertRaisesRegex(ValueError, "policy"):
            compare(report, bad)
        bad = copy.deepcopy(report)
        bad["summary"]["history"]["fail"] = True
        with self.assertRaisesRegex(ValueError, "summary"):
            compare(report, bad)

    def test_union_must_be_consistent(self):
        report = run(builtin(), top_k=2)
        bad = copy.deepcopy(report)
        bad["results"][0]["available"]["observed"] = 300
        with self.assertRaisesRegex(ValueError, "coverage"):
            compare(report, bad)

    def test_reject_corrupt_reports(self):
        report = run(builtin())
        for mutate in (lambda r: r["results"].pop(), lambda r: r["results"].append(r["results"][0]),
                       lambda r: r["results"][0]["history"].update(hits=-1),
                       lambda r: r.update(schema="v2")):
            bad = copy.deepcopy(report)
            mutate(bad)
            with self.assertRaises(ValueError):
                compare(report, bad)
