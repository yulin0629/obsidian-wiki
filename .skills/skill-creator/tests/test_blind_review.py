import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import blind_review, trial_plan
from scripts.aggregate_benchmark import generate_benchmark


def write(path, value):
    path.write_text(json.dumps(value))


class BlindReviewTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.case = self.root / "eval-1"
        self.case.mkdir()
        self.plan = {"benchmark_id": "new", "model": "fixture", "eval_ids": [1],
                     "configurations": ["with_skill", "removed_section"], "runs_per_configuration": 1}
        write(self.root / "benchmark_plan.json", self.plan)
        self.meta = {"eval_id": 1, "prompt": "Give the route to hall 5.", "command_policy": "forbid",
                     "assertions": ["Right number", "Right direction"],
                     "controls": {"valid": "Room 5, turn left", "near_miss": "Room 6, turn left", "fails": "Right number"}}

    def collect(self):
        write(self.case / "eval_metadata.json", self.meta)
        trial_plan.freeze(self.root, "holdout", "demo")
        for arm, answer in zip(self.plan["configurations"], ["5, turn left", "Hall number 6, turn left", "5, turn left"]):
            run = self.case / arm / "run-1"
            (run / "outputs").mkdir(parents=True)
            (run / "outputs/answer.txt").write_text(answer)
            write(run / "execution.json", {"total_tool_calls": 0, "commands": 0})
            write(run / "timing.json", {"model": "fixture", "benchmark_id": "new", "trial_id": arm,
                                        "duration_ms": 1000, "total_tokens": 10})
        blind_review.prepare(self.root)

    def vote(self, name, flip=None):
        packet = (self.root / "blind.json").read_text()
        for label in ["with_skill", "removed_section", "controls", "near_miss", "valid", "fails"]:
            self.assertNotIn(label, packet)
        items, = json.loads(packet)
        self.assertEqual(len(items["answers"]), 4)
        votes = {}
        for key, answer in items["answers"].items():
            passed = ("5" in answer) != (flip == answer)
            votes[key] = {"passed": [passed, True], "evidence": ["Check the number", "Check the direction"]}
        write(self.root / f"review-{name}.json", {"reviewer": name, "votes": votes})

    def test_disguised_control_and_full_rubric(self):
        self.collect()
        with self.assertRaises(ValueError):
            generate_benchmark(self.root)
        self.vote("judge")
        result = generate_benchmark(self.root)
        self.assertEqual(result["ablation"]["wins"], 1)
        self.assertEqual(result["run_summary"]["removed_section"]["pass_rate"]["mean"], .5)
        self.assertEqual(len(result["runs"]), 2)
        self.assertEqual(result["metadata"]["controls_checked"], 2)
        (self.case / "with_skill/run-1/outputs/answer.txt").write_text("swapped")
        with self.assertRaises(ValueError):
            generate_benchmark(self.root)

    def test_failed_control_or_disagreement_withholds_result(self):
        self.collect()
        for answer in ("Room 6, turn left", "Room 5, turn left"):
            self.vote("judge", flip=answer)
            with self.assertRaisesRegex(ValueError, "control"):
                generate_benchmark(self.root)
        self.vote("judge")
        self.vote("another", flip="5, turn left")
        with self.assertRaisesRegex(ValueError, "disagree"):
            generate_benchmark(self.root)
        self.vote("tie-breaker")
        self.assertEqual(generate_benchmark(self.root)["ablation"]["wins"], 1)

    def test_shortest_negative_and_missing_controls_rejected(self):
        self.meta["controls"]["near_miss"] = "6"
        with self.assertRaisesRegex(ValueError, "length"):
            self.collect()

    def test_identical_answers_cannot_create_a_win(self):
        self.plan["configurations"].append("old_skill")
        write(self.root / "benchmark_plan.json", self.plan)
        self.collect()
        panel, = json.loads((self.root / "blind.json").read_text())
        labels = [k for k, a in panel["answers"].items() if a == "5, turn left"]
        self.assertEqual(len(labels), 1)
        self.vote("judge")
        scores = generate_benchmark(self.root)
        self.assertEqual(len(scores["runs"]), 3)
        for arm in ("old_skill", "with_skill"):
            self.assertEqual(scores["run_summary"][arm]["pass_rate"]["mean"], 1)

    def test_unreviewed_holdout_never_starts(self):
        del self.meta["controls"]
        with self.assertRaisesRegex(ValueError, "controls"):
            self.collect()
