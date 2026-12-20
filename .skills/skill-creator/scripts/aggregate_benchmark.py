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
from datetime import datetime, timezone
from pathlib import Path

METRICS = {
    "pass_rate": "Pass rate", "time_seconds": "Wall time (s)", "tokens": "Total tokens",
    "input_tokens": "Input (incl. cache)", "cached_input_tokens": "Cached input",
    "uncached_input_tokens": "Uncached input", "output_tokens": "Output tokens",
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


def load_trial(directory):
    grade = read_object(directory / "grading.json")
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
        or not e.get("evidence") for e in expectations
    ):
        raise ValueError("Incomplete expectations")
    if expectations:
        passed = sum(e["passed"] for e in expectations)
        if (len(expectations) != result.get("total", len(expectations))
                or passed != result.get("passed", passed)
                or abs(result["pass_rate"] - passed / len(expectations)) > 0.005001):
            raise ValueError("Expectations disagree with summary")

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


def load_run_results(root):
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
                    trial = load_trial(path)
                except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
                    raise ValueError(f"{path}: {exc}") from exc
                runs.append(dict(trial, eval_id=case_id, eval_name=meta.get("eval_name"),
                                 configuration=config.name, run_number=number))

    configs = sorted({r["configuration"] for r in runs},
                     key=lambda k: (k not in ("with_skill", "new_skill"), k))
    if not cases or len(configs) < 2:
        raise ValueError("Need at least one case and two configurations")
    repeats = max(r["run_number"] for r in runs)
    plan_path = root / "benchmark_plan.json"
    if plan_path.exists():
        plan = read_object(plan_path)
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
    runs, configs, repeats = load_run_results(benchmark_dir)
    summary = {}
    for config in configs:
        rows = [r["result"] for r in runs if r["configuration"] == config]
        summary[config] = {k: calculate_stats([r[k] for r in rows]) for k in METRICS if k in rows[0]}
    # The legacy delta has no baseline name. It is meaningful only with two arms.
    if len(configs) == 2:
        a, b = (summary[c] for c in configs)
        summary["delta"] = {k: f"{a[k]['mean'] - b[k]['mean']:+.4f}" for k in a}
    notes = []
    if not (benchmark_dir / "benchmark_plan.json").exists():
        notes.append("No predeclared plan. Only observed cases and repeats could be checked.")
    if "cached_input_tokens" not in runs[0]["result"]:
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
            "skill_name": skill_name, "skill_path": skill_path,
            "benchmark_id": runs[0]["benchmark_id"],
            "executor_model": runs[0]["model"], "analyzer_model": None,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evals_run": sorted({r["eval_id"] for r in runs}),
            "runs_per_configuration": repeats, "configurations": configs,
        },
        "runs": runs, "run_summary": summary, "notes": notes,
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
        "", "Mean ± sample standard deviation (min–max). Pass rates are fractions.", "",
        "| " + " | ".join(columns) + " |", "|" + "---|" * len(columns),
    ]
    for key, label in METRICS.items():
        if key not in summary[configs[0]]:
            continue
        cells = [label]
        for config in configs:
            s = summary[config][key]
            cells.append(f"{s['mean']} ± {s['stddev']} ({s['min']}–{s['max']})")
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
