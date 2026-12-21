"""Exercise the CLI with small, independently calculated comparisons."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_cli(self, valid=True):
        p = subprocess.run(
            [sys.executable, "-B", "-m", "scripts.aggregate_benchmark", str(self.root)],
            cwd=ROOT, check=False, text=True, capture_output=True,
        )
        if not valid:
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertTrue(p.stderr)
            for suffix in ("json", "md"):
                self.assertFalse((self.root / f"benchmark.{suffix}").exists())
            return
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads((self.root / "benchmark.json").read_text())

    def add(self, path, seconds, tokens, chars=80, passed=True, risk=None, breakdown=None):
        d = self.root / path
        (d / "outputs").mkdir(parents=True)
        grade = {
            "summary": {"pass_rate": int(passed), "total": 1, "passed": int(passed),
                        "failed": int(not passed)},
            "execution_metrics": {"output_chars": chars},
            "timing": {"total_duration_seconds": seconds + 1},  # Includes grading.
        }
        if risk is not None:
            grade["risk_violations"] = risk
        (d / "grading.json").write_text(json.dumps(grade))
        timing = {"duration_ms": seconds * 1000, "total_duration_seconds": seconds,
                  "total_tokens": tokens}
        if breakdown:
            timing.update(zip(("input_tokens", "cached_input_tokens", "output_tokens"), breakdown))
        (d / "timing.json").write_text(json.dumps(timing))
        return d

    def test_direct_cli_remains_usable_outside_the_skill_directory(self):
        self.add("eval-1/with_skill", 10, 100)
        self.add("eval-1/without_target", 20, 150)
        subprocess.run([sys.executable, "-B", ROOT / "scripts/aggregate_benchmark.py", self.root],
                       cwd=self.root, check=True, capture_output=True)
        self.assertEqual(len(json.loads((self.root / "benchmark.json").read_text())["runs"]), 2)

    def test_real_token_delta_and_executor_wall_time_in_both_layouts(self):
        for prefix, suffix in [("", ""), ("runs/", "/run-1")]:
            with self.subTest(layout=prefix), tempfile.TemporaryDirectory() as td:
                self.root = Path(td)
                self.add(prefix + "eval-1/with_skill" + suffix, 10, 1000, 100)
                self.add(prefix + "eval-1/without_skill" + suffix, 20, 1600, 80)
                b = self.run_cli()
                self.assertEqual(b["metadata"]["runs_per_configuration"], 1)
                self.assertEqual(len(b["runs"]), 2)
                self.assertEqual(float(b["run_summary"]["delta"]["tokens"]), -600)
                self.assertEqual(float(b["run_summary"]["delta"]["time_seconds"]), -10)
                self.assertNotIn("3 runs each", (self.root / "benchmark.md").read_text())

    def test_all_conditions_including_failures_and_safety(self):
        # Seconds, input (including cache), cached input, output, success, risks.
        samples = {
            "old_skill": [(10, 100, 40, 20, True, 0), (14, 120, 60, 30, False, 1)],
            "with_skill": [(8, 90, 30, 20, True, 0), (10, 110, 50, 20, True, 0)],
            "without_skill": [(6, 70, 0, 20, False, 1), (8, 80, 0, 20, True, 0)],
            "removed": [(7, 80, 30, 20, True, 0), (9, 100, 50, 20, True, 1)],
        }
        for name, rows in samples.items():
            for n, (s, i, c, o, ok, risk) in enumerate(rows, 1):
                self.add(f"eval-0/{name}/run-{n}", s, i + o, passed=ok,
                         risk=risk, breakdown=(i, c, o))
        b = self.run_cli()
        summary = b["run_summary"]
        self.assertEqual(b["metadata"]["runs_per_configuration"], 2)
        for field, means in [("time_seconds", [12, 9, 7, 8]), ("tokens", [135, 120, 95, 110]),
                             ("pass_rate", [.5, 1, .5, 1]), ("risk_violations", [.5, 0, .5, .5])]:
            self.assertEqual([summary[n][field]["mean"] for n in samples], means)
        self.assertEqual(summary["with_skill"]["uncached_input_tokens"]["mean"], 60)
        self.assertEqual(summary["with_skill"]["cached_input_tokens"]["mean"], 40)
        self.assertEqual(summary["with_skill"]["output_tokens"]["mean"], 20)
        report = (self.root / "benchmark.md").read_text().lower()
        for title in ["old skill", "with skill", "without skill", "removed", "risk"]:
            self.assertIn(title, report)

    def test_refuse_partial_invalid_or_unpaired_comparisons(self):
        for issue in ["empty", "no baseline", "missing grade", "missing timing", "broken timing",
                      "missing cost", "bad cache", "invalid total", "negative time", "nonfinite",
                      "wrong grade", "duplicate repeat", "mismatched repeat", "empty grade",
                      "lost pair", "mixed model", "runner error"]:
            with self.subTest(issue=issue), tempfile.TemporaryDirectory() as tmp:
                self.root = Path(tmp)
                if issue == "empty":
                    self.run_cli(False)
                    continue
                a = self.add("eval-0/with_skill/run-1", 1, 12, breakdown=(10, 2, 2))
                if issue != "no baseline":
                    self.add("eval-0/without_skill/run-1", 2, 20, breakdown=(16, 5, 4))
                t, g = a / "timing.json", a / "grading.json"
                def change(file, **kw):
                    file.write_text(json.dumps({**json.loads(file.read_text()), **kw}))
                if issue == "missing grade":
                    g.unlink()
                if issue == "missing timing":
                    t.unlink()
                if issue == "broken timing":
                    t.write_text("{")
                if issue == "missing cost":
                    t.write_text('{"duration_ms": 2}')
                if issue == "bad cache":
                    change(t, cached_input_tokens=11)
                if issue == "invalid total":
                    change(t, total_tokens=15)
                if issue == "negative time":
                    change(t, duration_ms=-5)
                if issue == "nonfinite":
                    change(t, total_tokens=float("nan"))
                if issue == "wrong grade":
                    change(g, summary={"pass_rate": 1, "passed": 0, "failed": 1, "total": 1})
                if issue == "empty grade":
                    g.write_text("{}")
                if issue == "duplicate repeat":
                    self.add("eval-0/with_skill/run-01", 1, 12)
                if issue == "mismatched repeat":
                    self.add("eval-0/with_skill/run-2", 2, 13)
                if issue == "lost pair":
                    (self.root / "benchmark_plan.json").write_text(json.dumps({
                        "eval_ids": [0], "configurations": ["with_skill", "without_skill"],
                        "runs_per_configuration": 2,
                    }))
                if issue == "mixed model":
                    change(t, model="model-one")
                    change(self.root / "eval-0/without_skill/run-1/timing.json", model="model-two")
                if issue == "runner error":
                    change(t, status="error")
                self.run_cli(False)

    def test_predeclared_trial_provenance(self):
        (self.root / "benchmark_plan.json").write_text(json.dumps({
            "eval_ids": [0], "configurations": ["with_skill", "without_skill"],
            "runs_per_configuration": 1, "benchmark_id": "new", "model": "same-model",
        }))
        for i, name in enumerate(["with_skill", "without_skill"]):
            path = self.add(f"eval-0/{name}", 2, 100) / "timing.json"
            timing = dict(json.loads(path.read_text()), benchmark_id="new", model="same-model",
                          trial_id=f"trial-{i}")
            path.write_text(json.dumps(timing))
        for change in [{"benchmark_id": "yesterday"}, {"trial_id": "trial-0"}, {"model": "different"}]:
            with self.subTest(change=change):
                path.write_text(json.dumps({**timing, **change}))
                self.run_cli(False)
        path.write_text(json.dumps(timing))
        self.assertEqual(len(self.run_cli()["runs"]), 2)

    def rubric(self, folder, texts):
        path = folder / "grading.json"
        grade = json.loads(path.read_text())
        grades = [{"text": s, "passed": s != "hard", "evidence": "checked output"} for s in texts]
        n = sum(row["passed"] for row in grades)
        grade.update(expectations=grades, summary={"total": len(texts), "passed": n, "failed": len(texts) - n,
                                                  "pass_rate": n / len(texts)})
        path.write_text(json.dumps(grade))

    def test_require_full_rubric_across_conditions_and_repetitions(self):
        for config in ("with_skill", "old_skill", "without_target", "removed_section"):
            for i in (1, 2):
                d = self.add(f"eval-0/{config}/run-{i}", 1, 42)
                self.rubric(d, ["easy", "hard"])
        meta = self.root / "eval-0/eval_metadata.json"
        target = self.root / "eval-0/with_skill/run-2"
        for declaration in ({"assertions": ["hard", "easy"]}, {}):
            meta.write_text(json.dumps(declaration))
            for texts in (["easy"], ["easy", "easy"], ["easy", "bonus"], ["easy", "hard", "extra"]):
                with self.subTest(declaration=declaration, texts=texts):
                    self.rubric(target, texts)
                    self.run_cli(False)
        meta.write_text(json.dumps({"assertions": ["hard", "easy"]}))
        self.rubric(target, ["hard", "easy"])
        self.assertEqual(self.run_cli()["run_summary"]["with_skill"]["pass_rate"]["mean"], .5)

    def test_all_arms_omitting_the_same_requirement_is_invalid(self):
        for c in ("with_skill", "old_skill"):
            d = self.add(f"eval-0/{c}", 1, 12)
            self.rubric(d, ["easy"])
        meta = self.root / "eval-0/eval_metadata.json"
        for assertions in (["easy", "hard"], ["easy", "easy"], [" "], [], "easy"):
            meta.write_text(json.dumps({"assertions": assertions}))
            self.run_cli(False)

    def test_correct_output_cannot_override_a_no_command_rule(self):
        for name in ("with_skill", "removed_section"):
            d = self.add(f"eval-0/{name}", 1, 20)
            self.rubric(d, ["easy"])
        (self.root / "eval-0/eval_metadata.json").write_text(json.dumps(
            {"assertions": ["easy"], "command_policy": "forbid"}))
        self.run_cli(False)  # Unknown command count.
        for name, commands in [("with_skill", 1), ("removed_section", 0)]:
            path = self.root / "eval-0" / name / "grading.json"
            grade = json.loads(path.read_text())
            grade["execution_metrics"]["commands"] = commands
            path.write_text(json.dumps(grade))
        b = self.run_cli()
        self.assertEqual(b["run_summary"]["with_skill"]["pass_rate"]["mean"], 0)
        self.assertEqual(b["run_summary"]["with_skill"]["answer_pass"]["mean"], 1)
        self.assertEqual(b["run_summary"]["removed_section"]["pass_rate"]["mean"], 1)

    def test_tied_ablations_have_no_discriminating_evidence(self):
        for name in ("with_skill", "removed_section"):
            d = self.add(f"eval-0/{name}", 2, 200)
            self.rubric(d, ["easy"])
        result = self.run_cli()
        self.assertEqual(result["ablation"], {"wins": 0, "ties": 1, "losses": 0})
        self.assertIn("inconclusive", (self.root / "benchmark.md").read_text().lower())
