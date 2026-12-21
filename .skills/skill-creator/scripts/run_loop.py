#!/usr/bin/env python3
"""Run the eval + improve loop until all pass or max iterations reached.

Combines run_eval.py and improve_description.py in a loop, tracking history
and returning the best description found. Supports train/test split to prevent
overfitting.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

from scripts.generate_report import generate_html
from scripts.improve_description import improve_description
from scripts.run_eval import run_eval, validate_queries
from scripts.trial_plan import register
from scripts.utils import normalize, parse_skill_md


def split_eval_set(eval_set: list[dict], holdout: float, seed: int = 42) -> tuple[list[dict], list[dict]]:
    """Keep paraphrases in one partition and both labels in each partition."""
    validate_queries(eval_set)
    if not 0 <= holdout < 1:
        raise ValueError("holdout must be in [0, 1)")
    if not holdout:
        return eval_set, []
    groups = {}
    for item in eval_set:
        group = item.get("group", item["query"])
        if not isinstance(group, str) or not group.strip():
            raise ValueError("Use a nonempty scenario group")
        groups.setdefault(normalize(group), []).append(item)
    rng = random.Random(seed)
    # Mixed groups contain both trigger and near-miss phrasings.
    partitions = {}
    for items in groups.values():
        labels = frozenset(item["should_trigger"] for item in items)
        partitions.setdefault(labels, []).append(items)
    train, test = [], []
    for bucket in partitions.values():
        rng.shuffle(bucket)
        n = max(1, int(len(bucket) * holdout)) if len(bucket) > 1 else 0
        for i, items in enumerate(bucket):
            (test if i < n else train).extend(items)
    if len(partitions.get(frozenset({True, False}), [])) == 1:
        mixed = partitions[frozenset({True, False})][0]
        if {q["should_trigger"] for q in test} != {True, False}:
            test.extend(mixed)
            train = [q for q in train if q not in mixed]
    if any({q["should_trigger"] for q in rows} != {True, False} for rows in (train, test)):
        raise ValueError("Need independent trigger and non-trigger groups in training and held-out sets")
    return train, test


def run_loop(
    eval_set: list[dict],
    skill_path: Path,
    description_override: str | None,
    num_workers: int,
    timeout: int,
    max_iterations: int,
    runs_per_query: int,
    trigger_threshold: float,
    holdout: float,
    model: str,
    verbose: bool,
    live_report_path: Path | None = None,
    log_dir: Path | None = None,
) -> dict:
    """Select on training data, then measure the frozen winner once."""
    if (max_iterations < 1 or num_workers < 1 or timeout <= 0 or runs_per_query < 1
            or not 0 < trigger_threshold <= 1):
        raise ValueError("Check iteration, worker, timeout, run and threshold bounds before reserving queries")
    train, test = split_eval_set(eval_set, holdout)
    name, original, content = parse_skill_md(skill_path)
    description = description_override or original
    history = []
    register(train, "development", name)
    exposure = register(test, "holdout", name) if test else None

    def evaluate(items, candidate):
        output = run_eval(eval_set=items, skill_name=name, description=candidate,
                          num_workers=num_workers, timeout=timeout, project_root=Path.cwd(),
                          runs_per_query=runs_per_query, trigger_threshold=trigger_threshold, model=model)
        if (not items or output["summary"]["total"] != len(items)
                or sorted(r["query"] for r in output["results"]) != sorted(q["query"] for q in items)):
            raise RuntimeError("Incomplete evaluation split")
        return output

    report = {"original_description": original, "holdout": holdout, "train_size": len(train),
              "test_size": len(test), "history": history, "selection": "train"}
    for iteration in range(1, max_iterations + 1):
        results = evaluate(train, description)
        scores = results["summary"]
        if verbose:
            print(f"Iteration {iteration} training {scores['passed']}/{scores['total']}", file=sys.stderr)
        history.append({
            "iteration": iteration, "description": description, "train_results": results["results"],
            "train_passed": scores["passed"], "train_failed": scores["failed"], "train_total": scores["total"],
            "results": results["results"], **scores,
        })
        if live_report_path:
            partial = dict(report, best_description=description, best_score="in progress", iterations_run=iteration)
            live_report_path.write_text(generate_html(partial, auto_refresh=True, skill_name=name))
        if not scores["failed"] or iteration == max_iterations:
            break
        description = improve_description(skill_name=name, skill_content=content, current_description=description,
                                          eval_results=results, history=history, model=model,
                                          log_dir=log_dir, iteration=iteration)

    best = max(history, key=lambda row: row["train_passed"])
    train_score = f"{best['train_passed']}/{best['train_total']}"
    test_score = None
    if test:
        final = evaluate(test, best["description"])
        scores = final["summary"]
        best.update(test_results=final["results"], test_passed=scores["passed"],
                    test_failed=scores["failed"], test_total=scores["total"])
        test_score = f"{scores['passed']}/{scores['total']}"
        if verbose:
            print(f"Frozen iteration {best['iteration']} held-out {test_score}", file=sys.stderr)
    return {
        **report, "exposure": exposure, "exit_reason": "train_passed" if not best["train_failed"] else "max_iterations",
        "best_iteration": best["iteration"], "best_description": best["description"],
        "best_score": train_score, "best_train_score": train_score, "best_test_score": test_score,
        "final_description": description, "iterations_run": len(history),
    }


def main():
    parser = argparse.ArgumentParser(description="Run eval + improve loop")
    parser.add_argument("--eval-set", required=True, help="Path to eval set JSON file")
    parser.add_argument("--skill-path", required=True, help="Path to skill directory")
    parser.add_argument("--description", default=None, help="Override starting description")
    parser.add_argument("--num-workers", type=int, default=10, help="Number of parallel workers")
    parser.add_argument("--timeout", type=int, default=30, help="Timeout per query in seconds")
    parser.add_argument("--max-iterations", type=int, default=5, help="Max improvement iterations")
    parser.add_argument("--runs-per-query", type=int, default=3, help="Number of runs per query")
    parser.add_argument("--trigger-threshold", type=float, default=0.5, help="Trigger rate threshold")
    parser.add_argument("--holdout", type=float, default=0.4, help="Fraction of eval set to hold out for testing (0 to disable)")
    parser.add_argument("--model", required=True, help="Model for improvement")
    parser.add_argument("--verbose", action="store_true", help="Print progress to stderr")
    parser.add_argument("--report", default="auto", help="Generate HTML report at this path (default: 'auto' for temp file, 'none' to disable)")
    parser.add_argument("--results-dir", default=None, help="Save all outputs (results.json, report.html, log.txt) to a timestamped subdirectory here")
    args = parser.parse_args()

    eval_set = json.loads(Path(args.eval_set).read_text())
    skill_path = Path(args.skill_path)

    if not (skill_path / "SKILL.md").exists():
        print(f"Error: No SKILL.md found at {skill_path}", file=sys.stderr)
        sys.exit(1)

    name, _, _ = parse_skill_md(skill_path)

    # Set up live report path
    if args.report != "none":
        if args.report == "auto":
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            live_report_path = Path(tempfile.gettempdir()) / f"skill_description_report_{skill_path.name}_{timestamp}.html"
        else:
            live_report_path = Path(args.report)
        # Open the report immediately so the user can watch
        live_report_path.write_text("<html><body><h1>Starting optimization loop...</h1><meta http-equiv='refresh' content='5'></body></html>")
        webbrowser.open(str(live_report_path))
    else:
        live_report_path = None

    # Determine output directory (create before run_loop so logs can be written)
    if args.results_dir:
        timestamp = time.strftime("%Y-%m-%d_%H%M%S")
        results_dir = Path(args.results_dir) / timestamp
        results_dir.mkdir(parents=True, exist_ok=True)
    else:
        results_dir = None

    log_dir = results_dir / "logs" if results_dir else None

    output = run_loop(
        eval_set=eval_set,
        skill_path=skill_path,
        description_override=args.description,
        num_workers=args.num_workers,
        timeout=args.timeout,
        max_iterations=args.max_iterations,
        runs_per_query=args.runs_per_query,
        trigger_threshold=args.trigger_threshold,
        holdout=args.holdout,
        model=args.model,
        verbose=args.verbose,
        live_report_path=live_report_path,
        log_dir=log_dir,
    )

    # Save JSON output
    json_output = json.dumps(output, indent=2)
    print(json_output)
    if results_dir:
        (results_dir / "results.json").write_text(json_output)

    # Write final HTML report (without auto-refresh)
    if live_report_path:
        live_report_path.write_text(generate_html(output, auto_refresh=False, skill_name=name))
        print(f"\nReport: {live_report_path}", file=sys.stderr)

    if results_dir and live_report_path:
        (results_dir / "report.html").write_text(generate_html(output, auto_refresh=False, skill_name=name))

    if results_dir:
        print(f"Results saved to: {results_dir}", file=sys.stderr)


if __name__ == "__main__":
    main()
