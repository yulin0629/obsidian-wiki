"""Evaluation history is private and scoped to the test home."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import trial_plan


class PlanTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)

    def batch(self, suffix, query, group, ident=1):
        root = self.root / suffix
        case = root / f"eval-{ident}-test"
        case.mkdir(parents=True)
        meta = {"eval_id": ident, "prompt": query, "group": group, "command_policy": "forbid",
                "assertions": ["exact key", "exact count"],
                "controls": {"valid": "1", "near_miss": "2", "fails": "exact count"}}
        (case / "eval_metadata.json").write_text(json.dumps(meta))
        (root / "benchmark_plan.json").write_text(json.dumps({
            "benchmark_id": suffix, "model": "fixture", "eval_ids": [ident],
            "configurations": ["with_skill", "old_skill"], "runs_per_configuration": 1}))
        return root, case

    def test_matching_families_and_reworded_spacing_cannot_enter_final_twice(self):
        root, _ = self.batch("dev", "Fresh private question", "example")
        trial_plan.freeze(root, "development", "demo")
        for i, (query, group) in enumerate([(" FRESH PRIVATE   question ", "other"), ("New words", "example")]):
            repeat, _ = self.batch(str(i), query, group, i + 3)
            with self.assertRaisesRegex(ValueError, "reused"):
                trial_plan.freeze(repeat, "holdout", "demo")
        final, _ = self.batch("final", "New task", "separate")
        trial_plan.freeze(final, "holdout", "demo")
        repeat, _ = self.batch("repeat", "New task", "separate")
        with self.assertRaisesRegex(ValueError, "reused"):
            trial_plan.freeze(repeat, "holdout", "demo")
        for f in (self.root / "state").rglob("*"):
            if f.is_file():
                self.assertNotIn(b"private question", f.read_bytes().lower())

    def test_edits_after_freeze_and_late_registration_fail(self):
        root, case = self.batch("base", "Count records", "count")
        trial_plan.freeze(root, "development", "demo")
        meta = case / "eval_metadata.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "prompt": "different"}))
        with self.assertRaisesRegex(ValueError, "changed"):
            trial_plan.verify(root)
        root, case = self.batch("late", "Record count", "count")
        (case / "old_skill").mkdir()
        with self.assertRaises(ValueError):
            trial_plan.freeze(root, "holdout", "demo")

    def test_development_cannot_be_relabeled_as_unseen(self):
        root, _ = self.batch("before", "Count records", "totals")
        trial_plan.freeze(root, "development", "demo")
        f = root / "frozen.json"
        obj = json.loads(f.read_text())
        obj["exposure"]["stage"] = "holdout"
        f.write_text(json.dumps(obj))
        with self.assertRaisesRegex(ValueError, "changed"):
            trial_plan.verify(root)
