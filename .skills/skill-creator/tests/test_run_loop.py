"""Observe which tasks reach optimization and the final evaluation."""
import itertools
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import run_loop as loop
from scripts.generate_report import generate_html


def tasks():
    return [{"query": f"case {i} variant {j}", "should_trigger": i % 2 == 0, "group": f"case {i}"}
            for i in range(8) for j in range(2)]


class SelectionTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / "SKILL.md").write_text("---\nname: demo\ndescription: first\n---\nBody\n")
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.batches = []
        self.improvements = []

    def evaluate(self, eval_set, description, **_):
        self.batches.append((description, [q["query"] for q in eval_set]))
        rows = [{**q, "pass": description == "second" and i != 0, "triggers": 0, "runs": 1}
                for i, q in enumerate(eval_set)]
        n = sum(r["pass"] for r in rows)
        return {"results": rows, "summary": {"total": len(rows), "passed": n, "failed": len(rows) - n}}

    def improve(self, **kwargs):
        self.improvements.append(str(kwargs))
        return ["second", "third"][len(self.improvements) - 1]

    def optimize(self, cases, holdout=.4, rounds=3):
        with patch.object(loop, "run_eval", self.evaluate), patch.object(loop, "improve_description", self.improve):
            return loop.run_loop(cases, self.root, None, 1, 10, rounds, 1, .5, holdout, "fixture", False,
                                 live_report_path=self.root / "live.html")

    def test_freeze_before_testing_and_keep_paraphrases_together(self):
        result = self.optimize(tasks())
        self.assertEqual([d for d, _ in self.batches], ["first", "second", "third", "second"])
        train = set(self.batches[0][1])
        final = set(self.batches[-1][1])
        self.assertTrue(all(set(batch) == train for _, batch in self.batches[:-1]))
        self.assertFalse({s[:6] for s in train} & {s[:6] for s in final})
        self.assertEqual(train | final, {r["query"] for r in tasks()})
        self.assertFalse(any(q in h for q in final for h in self.improvements))
        self.assertEqual(result["best_description"], "second")
        self.assertEqual(result["best_iteration"], 2)
        self.assertTrue(all(q in generate_html(result) for q in final))
        self.assertFalse(any(q in (self.root / "live.html").read_text() for q in final))
        self.assertNotIn("0/0", generate_html(result))

    def test_mixed_scenarios_split_when_and_only_when_feasible(self):
        for n in range(1, 7):
            for groups in itertools.product(((True,), (False,), (True, False)), repeat=n):
                rows = [{"query": f"{i} {label}", "group": str(i), "should_trigger": label}
                        for i, group in enumerate(groups) for label in group]
                possible = all(sum(label in group for group in groups) >= 2 for label in (True, False))
                for fraction in (.01, .4, .99):
                    if not possible:
                        with self.assertRaises(ValueError):
                            loop.split_eval_set(rows, fraction)
                        continue
                    a, b = loop.split_eval_set(rows, fraction)
                    self.assertFalse({q["group"] for q in a} & {q["group"] for q in b})
                    self.assertCountEqual([q["query"] for q in a + b], [q["query"] for q in rows])
                    for part in (a, b):
                        self.assertEqual({q["should_trigger"] for q in part}, {True, False})

    def test_invalid_splits_and_normalized_duplicates_fail_before_calls(self):
        bad = tasks() + [{"query": "  CASE  0  variant 0   ", "should_trigger": False}]
        for rows, fraction in [(tasks()[::3][:2], .4), (tasks()[:4], .4), ([], .4),
                               (bad, .4), (tasks(), 1), (tasks(), -.2)]:
            with self.subTest(n=len(rows), fraction=fraction), self.assertRaises(ValueError):
                self.optimize(rows, fraction, rounds=1)
        self.assertFalse(self.batches)

    def test_previously_seen_final_queries_do_not_reach_the_model_again(self):
        self.optimize(tasks(), rounds=1)
        self.batches.clear()
        with self.assertRaisesRegex(ValueError, "reused"):
            self.optimize(tasks(), rounds=1)
        self.assertFalse(self.batches)

    def test_training_only_never_claims_final_test(self):
        result = self.optimize(tasks(), holdout=0)
        self.assertEqual(len(self.batches), 3)
        self.assertIsNone(result["best_test_score"])
        self.assertIn("training only", generate_html(result).lower())

    def test_rejected_attempts_and_heldout_data_in_optimizer_feedback(self):
        import scripts.improve_description as improver
        rows = [{"query": "Unrelated request", "should_trigger": False, "pass": False,
                 "runs": 1, "triggers": 0, "attempts": 1, "denied": 1}]
        train = {"results": rows, "summary": {"passed": 0, "total": 1}}
        history = [{"description": "before", "results": rows, "train_passed": 0, "train_total": 1,
                    "test_passed": 61, "test_total": 67, "test_results": [{"query": "unseen-query"}]}]
        with patch.object(improver, "_call_claude", return_value="<new_description>next</new_description>") as cli:
            improver.improve_description("demo", "body", "first", train, history, "fixture")
        prompt = cli.call_args.args[0]
        for term in ("loads=0/1", "attempts=1", "denied=1"):
            self.assertIn(term, prompt)
        self.assertNotIn("61/67", prompt)
        self.assertNotIn("unseen-query", prompt)
