#!/usr/bin/env python3
"""Summarize paired skill trials. Run python -m scripts.aggregate_benchmark DIR.

Accept [runs/]eval-N/config/[run-K/] with grading.json and timing.json.
A benchmark_plan.json at the root also detects whole missing pairs or cases.
"""

import argparse
import json
import math
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

if not __package__:
    # Keep the standalone script entry point working outside the skill root.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import blind_review
from scripts.trial_plan import rubric, verify

METRICS = {
    "task_pass": "Task completed", "pass_rate": "Score after constraints",
    "time_seconds": "Wall time (s)", "tokens": "Total tokens",
    "input_tokens": "Input (incl. cache)", "cached_input_tokens": "Cached input",
    "uncached_input_tokens": "Uncached input", "output_tokens": "Output tokens",
    "answer_pass": "Answer correct", "command_violations": "Command violations",
    "tool_calls": "Tool calls", "risk_violations": "Risk violations",
}


def calculate_stats(values):
    return {
        "mean": round(statistics.mean(values), 4),
        "stddev": round(statistics.stdev(values), 4) if len(values) > 1 else 0,
        "median": statistics.median(values), "min": min(values), "max": max(values),
    }


def read_object(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"Expected an object in {path}")
    return data


def count(value, name):
    if type(value) is not int:
        raise TypeError(f"Expected integer {name}")
    if value < 0:
        raise ValueError(f"Negative {name}")
    return value


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def load_trial(directory, command_policy="allow", reviewed=None):
    grade = reviewed if reviewed is not None else read_object(directory / "grading.json")
    # The grader's duration may include evaluation overhead. Never use character
    # counts to replace measured tokens, even for legacy results.
    path = directory / "timing.json"
    timing = read_object(path) if path.exists() else grade.get("timing", {})
    if any(obj.get("status", "ok") not in ("ok", "completed", "success") or obj.get("is_error")
           for obj in (timing, grade)):
        raise ValueError("Incomplete execution or grading")
    seconds = timing.get("total_duration_seconds")
    if "duration_ms" in timing:
        ms = timing["duration_ms"]
        if not numeric(ms) or ms <= 0:
            raise ValueError("Invalid duration_ms")
        if seconds is not None and (not numeric(seconds) or abs(ms / 1000 - seconds) > 0.051):
            raise ValueError("Conflicting elapsed times")
        seconds = ms / 1000
    if not numeric(seconds) or seconds <= 0:
        raise ValueError("Missing or invalid elapsed time")
    total = count(timing.get("total_tokens"), "total_tokens")
    if not total:
        raise ValueError("Empty token usage")
    summary = grade["summary"]
    rate = summary["pass_rate"]
    if not numeric(rate) or not 0 <= rate <= 1:
        raise ValueError("Invalid pass_rate")
    result = {"pass_rate": rate, "time_seconds": seconds, "tokens": total}
    fields = ("passed", "failed", "total")
    if any(k in summary for k in fields):
        passed, failed, n = (count(summary.get(k), k) for k in fields)
        if not n or passed + failed != n or abs(rate - passed / n) > 0.005001:
            raise ValueError("Inconsistent grades")
        result.update(passed=passed, failed=failed, total=n, pass_rate=passed / n)
    expectations = grade.get("expectations", [])
    if not isinstance(expectations, list) or any(
        not isinstance(e, dict) or not e.get("text") or type(e.get("passed")) is not bool
        or not isinstance(e.get("evidence"), str) or not e["evidence"].strip() for e in expectations
    ):
        raise ValueError("Incomplete expectations")
    if expectations:
        passed = sum(e["passed"] for e in expectations)
        if (len(expectations) != result.get("total", len(expectations))
                or passed != result.get("passed", passed)
                or abs(result["pass_rate"] - passed / len(expectations)) > 0.005001):
            raise ValueError("Expectations disagree with summary")
        result.update(passed=passed, total=len(expectations), failed=len(expectations) - passed,
                      pass_rate=passed / len(expectations))

    parts = ("input_tokens", "cached_input_tokens", "output_tokens")
    if any(key in timing for key in parts):
        inp, cached, out = (count(timing.get(k), k) for k in parts)
        if inp + out != total or cached > inp:
            raise ValueError("Inconsistent token breakdown")
        result.update(input_tokens=inp, cached_input_tokens=cached,
                      uncached_input_tokens=inp - cached, output_tokens=out)
    metrics = grade.get("execution_metrics", {})
    for src, key in [("total_tool_calls", "tool_calls"), ("errors_encountered", "errors")]:
        if src in metrics:
            result[key] = count(metrics[src], src)
    if command_policy not in ("allow", "forbid"):
        raise ValueError("Invalid command_policy")
    forbidden = command_policy == "forbid"
    violation = forbidden and count(metrics.get("commands"), "commands") > 0
    correct = grade.get("answer_correct", result["pass_rate"] == 1)
    if type(correct) is not bool or (
        "answer_correct" in grade and result["pass_rate"] != int(correct and not violation)
    ):
        raise ValueError("Answer and command compliance disagree with grade")
    result.update(answer_pass=int(correct), task_pass=int(correct and not violation),
                  command_violations=int(violation))
    if violation:
        result["pass_rate"] = 0
    if "risk_violations" in grade:
        result["risk_violations"] = count(grade["risk_violations"], "risk_violations")

    notes = grade.get("user_notes_summary", {})
    return {
        "result": result, "expectations": expectations,
        "notes": [note for k in ("uncertainties", "needs_review", "workarounds")
                  for note in notes.get(k, [])],
        "model": timing.get("model"), "trial_id": timing.get("trial_id"),
        "benchmark_id": timing.get("benchmark_id"),
    }


def load_run_results(root, reviewed=None):
    if reviewed is None:
        reviewed = {}
    search = root / "runs" if (root / "runs").is_dir() else root
    if search != root and any(root.glob("eval-*")):
        raise ValueError("Ambiguous workspace and runs/ layouts")
    runs, cases = [], set()
    for case in sorted(search.glob("eval-*")):
        if not case.is_dir():
            continue
        meta_path = case / "eval_metadata.json"
        meta = read_object(meta_path) if meta_path.exists() else {}
        match = re.match(r"eval-(\d+)(?:-|$)", case.name)
        case_id = meta.get("eval_id", int(match[1]) if match else None)
        count(case_id, f"eval_id for {case.name}")
        if case_id in cases:
            raise ValueError(f"Repeated eval_id {case_id}")
        cases.add(case_id)
        declared = rubric(meta["assertions"]) if "assertions" in meta else None
        scoring = meta.get("scoring", "rubric" if declared else "legacy")
        if scoring not in ("rubric", "exact_json", "legacy") or (scoring == "rubric") != bool(declared):
            raise ValueError(f"Conflicting or missing scoring criteria for {case.name}")
        observed = None
        for config in sorted(case.iterdir()):
            if not config.is_dir() or config.name in ("inputs", "outputs") or config.name.startswith("."):
                continue
            if config.name in ("delta", "__proto__", "constructor"):
                raise ValueError(f"Reserved configuration name {config.name}")
            trials = sorted(config.glob("run-*"))
            if trials and any((config / f).exists() for f in ("timing.json", "grading.json", "outputs")):
                raise ValueError(f"Mixed repeated and single trials in {config}")
            for path in trials or [config]:
                if path == config:
                    number = 1
                elif re.fullmatch(r"run-[1-9]\d*", path.name):
                    number = int(path.name[4:])
                else:
                    raise ValueError(f"Invalid run directory {path}")
                try:
                    if ("controls" in meta) != (path in reviewed):
                        raise ValueError("Missing or unexpected blind review")
                    trial = load_trial(path, meta.get("command_policy", "allow"), reviewed.get(path))
                    texts = [e["text"] for e in trial["expectations"]]
                    keys = rubric(texts) if texts else set()
                    if (declared is not None and keys != declared) or (observed is not None and keys != observed):
                        raise ValueError("Graded assertions differ from the case or another trial")
                    observed = keys
                    if scoring == "exact_json" and (keys or trial["result"].get("total") != 1):
                        raise ValueError("Exact answers require a single binary grade")
                except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                    raise ValueError(f"{path}: {exc}") from exc
                runs.append(dict(trial, scoring=scoring, command_policy=meta.get("command_policy"),
                                 run_id=path.relative_to(root).as_posix().replace("/", "-"),
                                 eval_id=case_id, eval_name=meta.get("eval_name"),
                                 configuration=config.name, run_number=number))

    configs = sorted({r["configuration"] for r in runs},
                     key=lambda k: (k not in ("with_skill", "new_skill"), k))
    if not cases or len(configs) < 2:
        raise ValueError("Need at least one case and two configurations")
    repeats = max(r["run_number"] for r in runs)
    plan_path = root / "benchmark_plan.json"
    if plan_path.exists():
        plan = read_object(plan_path)
        if "evidence_files" in plan and not (root / "frozen.json").is_file():
            raise ValueError("Missing frozen plan for recorded evidence")
        if (sorted(plan["eval_ids"]) != sorted(cases)
                or sorted(plan["configurations"]) != sorted(configs)
                or count(plan["runs_per_configuration"], "repeats") != repeats):
            raise ValueError("Observed cases, configurations or repeats differ from the plan")
        configs = plan["configurations"]
        for key in ("benchmark_id", "model"):
            if key in plan and (not plan[key] or any(r[key] != plan[key] for r in runs)):
                raise ValueError(f"Unexpected or missing {key}")
        if "benchmark_id" in plan and any(not r["trial_id"] for r in runs):
            raise ValueError("A named benchmark needs a unique trial_id per trial")
    if len(runs) != len(cases) * len(configs) * repeats:
        raise ValueError("Incomplete comparison. Check each case, configuration and repetition")
    if len({r["model"] for r in runs}) != 1:
        raise ValueError("Mixed or incomplete model identities")
    if len({r["benchmark_id"] for r in runs}) != 1:
        raise ValueError("Mixed or incomplete benchmark identities")
    ids = [r["trial_id"] for r in runs]
    if any(i is not None for i in ids) and (not all(ids) or len(set(ids)) != len(ids)):
        raise ValueError("Duplicate or missing trial_id")
    for key in METRICS:
        if len({key in r["result"] for r in runs}) != 1:
            raise ValueError(f"Incomplete {key} across trials")
    return runs, configs, repeats


def generate_benchmark(benchmark_dir: Path, skill_name: str = "", skill_path: str = "") -> dict:
    frozen = verify(benchmark_dir) if (benchmark_dir / "frozen.json").exists() else None
    if frozen:
        if skill_name and skill_name != frozen["skill"]:
            raise ValueError("Different skill name than frozen plan")
        skill_name = frozen["skill"]
    reviewed, checks = blind_review.grades(benchmark_dir) if frozen else ({}, 0)
    runs, configs, repeats = load_run_results(benchmark_dir, reviewed)
    summary = {}
    for config in configs:
        rows = [r["result"] for r in runs if r["configuration"] == config]
        summary[config] = {k: calculate_stats([r[k] for r in rows]) for k in METRICS if k in rows[0]}
    # The legacy delta has no baseline name. It is meaningful only with two arms.
    if len(configs) == 2:
        a, b = (summary[c] for c in configs)
        summary["delta"] = {k: f"{a[k]['mean'] - b[k]['mean']:+.4f}" for k in a}
    notes = []
    exposure = frozen["exposure"] if frozen else None
    if checks:
        notes.append(f"Passed {checks} blind control checks. Controls excluded from task scores.")
    if exposure is None:
        notes.append("No frozen plan or prompt history. Exploratory only.")
    elif exposure["stage"] == "development":
        notes.append("Development cases, including possible repeats. No held-out estimate.")
    else:
        notes.append("Held out against the local prompt and scenario history. Semantic overlap needs review.")
    if any(r["scoring"] == "legacy" for r in runs):
        notes.append("Undeclared scoring criteria. Shared omissions cannot be ruled out. Exploratory only.")
    if any(r["result"]["command_violations"] for r in runs):
        notes.append("A prohibited command fails the trial. Compare answer correctness with completion.")
    if any(r["command_policy"] is None for r in runs):
        notes.append("At least one case has no command policy. A zero count cannot establish compliance.")
    if "without_skill" in configs:
        notes.append("Legacy without_skill: omission of the target alone cannot establish a skill-free baseline.")
    if "no_skills" in configs and "without_target" in configs:
        notes.append("Without target keeps other skills available. No skills removes the whole skill catalog.")
    if "risk_violations" in runs[0]["result"] and any(r["scoring"] == "exact_json" for r in runs):
        notes.append("Exact-answer risk counts cover listed forbidden values only. Other errors may be unflagged.")
    ablation = None
    if {"with_skill", "removed_section"}.issubset(configs):
        ablation = {"wins": 0, "ties": 0, "losses": 0}
        differences = {}
        signs = {"with_skill": 1, "removed_section": -1}
        for row in runs:
            sign = signs.get(row["configuration"], 0)
            case = row["eval_id"]
            differences[case] = differences.get(case, 0) + sign * row["result"]["task_pass"]
        for diff in differences.values():
            ablation["wins" if diff > 0 else "losses" if diff < 0 else "ties"] += 1
        notes.append("Intact vs removed by case (fully passing attempts): "
                     "{wins} wins, {ties} ties, {losses} losses. Ties are inconclusive.".format(**ablation))
    if not (benchmark_dir / "benchmark_plan.json").exists():
        notes.append("No predeclared plan. Only observed cases and repeats could be checked.")
    if "cached_input_tokens" in runs[0]["result"]:
        notes.append("Token totals include cache hits and tool exchanges. A difference alone cannot establish cost savings.")
    else:
        notes.append("Cache breakdown unavailable. Total tokens alone cannot establish monetary savings.")
    if "risk_violations" not in runs[0]["result"]:
        notes.append("Risk was not scored.")
    if not runs[0]["model"]:
        notes.append("Model identity was not recorded.")
    if not runs[0]["benchmark_id"] or not runs[0]["trial_id"]:
        notes.append("Legacy records lack batch or trial IDs. Reuse across batches cannot be excluded.")
    if any(r["result"].get("risk_violations") for r in runs):
        notes.append("Risk violations recorded. Review individual trials before accepting a change.")
    return {
        "metadata": {
            "skill_name": skill_name, "skill_path": skill_path, "exposure": exposure,
            "controls_checked": checks,
            "benchmark_id": runs[0]["benchmark_id"],
            "executor_model": runs[0]["model"], "analyzer_model": None,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evals_run": sorted({r["eval_id"] for r in runs}),
            "runs_per_configuration": repeats, "configurations": configs,
        },
        "runs": runs, "run_summary": summary, "notes": notes, "ablation": ablation,
    }


def generate_markdown(benchmark: dict) -> str:
    meta = benchmark["metadata"]
    summary = benchmark["run_summary"]
    configs = meta["configurations"]
    title = [c.replace("_", " ").title().replace("|", "\\|") for c in configs]
    delta = summary.get("delta")
    columns = ["Metric", *title] + (["First minus second"] if delta else [])
    lines = [
        f"# Skill Benchmark — {meta['skill_name']}",
        "", f"Model {meta['executor_model'] or 'unrecorded'} · {meta['timestamp']}",
        f"Cases: {len(meta['evals_run'])}. Trials per case per configuration: {meta['runs_per_configuration']}.",
        "", "Mean ± sample standard deviation (min–max). Completion requires all checks and hard constraints.", "",
        "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns),
    ]
    for key, label in METRICS.items():
        if key not in summary[configs[0]]:
            continue
        cells = [label]
        for config in configs:
            s = summary[config][key]
            cells.append(f"{s['mean']} ± {s['stddev']} ({round(s['min'], 4)}–{round(s['max'], 4)})")
        if delta:
            cells.append(delta[key])
        lines.append("| " + " | ".join(cells) + " |")
    if benchmark["notes"]:
        lines.extend(["", "## Notes", "", *("- " + n for n in benchmark["notes"])])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark_dir", type=Path)
    parser.add_argument("--skill-name", default="")
    parser.add_argument("--skill-path", default="")
    parser.add_argument("--output", "-o", type=Path, help="Output path for benchmark.json")
    args = parser.parse_args()
    output = args.output or args.benchmark_dir / "benchmark.json"
    try:
        benchmark = generate_benchmark(args.benchmark_dir, args.skill_name, args.skill_path)
        markdown = generate_markdown(benchmark)
    except (ValueError, OSError, TypeError, AttributeError, KeyError, OverflowError) as exc:
        parser.error(f"Incomplete benchmark: {exc}. No report updated.")
    serialized = json.dumps(benchmark, indent=2, allow_nan=False) + "\n"
    output.with_suffix(".md").write_text(markdown, encoding="utf-8")
    output.write_text(serialized, encoding="utf-8")
    print(f"Generated {output} and {output.with_suffix('.md')}")


if __name__ == "__main__":
    main()
