#!/usr/bin/env python3
"""Run trigger evaluation for a skill description.

Tests whether a skill's description causes Claude to trigger (read the skill)
for a set of queries. Outputs results as JSON. Backend errors, incomplete
output and timeouts abort evaluation without producing scores.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path

from scripts.trial_plan import register
from scripts.utils import normalize, parse_skill_md


def run_single_query(
    query: str,
    skill_name: str,
    skill_description: str,
    timeout: int,
    project_root: str,
    model: str | None = None,
) -> bool:
    """Keep the single-query API, but never stage files in the caller's project."""
    register([{"query": query}], "development", skill_name)
    with candidate(skill_name, skill_description) as (path, marker):
        return evaluate_query(query, path, marker, timeout, model)["loaded"]


@contextmanager
def candidate(name, description):
    if not re.fullmatch(r"[\w-][\w.-]*", name) or not description.strip():
        raise ValueError("Expected a skill name and description")
    # An opaque body distinguishes a successful load of this candidate from a
    # same-name installation. Do not execute the skill's actual instructions.
    marker = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="skill-trigger-") as tmp:
        path = Path(tmp).resolve() / ".claude" / "skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {json.dumps(name)}\ndescription: {json.dumps(description, ensure_ascii=False)}\n"
                        f"---\n\n{marker}\n", encoding="utf-8")
        yield path, marker


def observe(stream, path, marker):
    """Correlate each target request with its result and the delivered body."""
    name, root = path.parent.name, path.parents[3]
    initialized = complete = loaded = answered = False
    awaiting_body = 0
    pending, seen = {}, set()
    failures = set()
    for line in stream.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError) as exc:
            raise RuntimeError("Malformed Claude event") from exc
        if not isinstance(event, dict) or complete:
            raise RuntimeError("Unexpected Claude event")
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            skills = event.get("skills")
            if initialized or not isinstance(skills, list) or skills.count(name) != 1:
                raise RuntimeError("Candidate missing or ambiguous at startup")
            initialized = True
        elif kind == "result":
            if event.get("is_error") or event.get("subtype") != "success":
                raise RuntimeError("Claude returned an error result")
            # A failed tool may be a missing file or a CLI error. Correlate
            # permission decisions by tool and ID, never by message wording.
            denials = {(d["tool_use_id"], d["tool_name"]) for d in event.get("permission_denials", [])
                       if d["tool_use_id"] in seen}
            if failures != denials:
                raise RuntimeError("Tool error or inconsistent permission evidence")
            complete = True
        elif kind in ("assistant", "user"):
            if not initialized:
                raise RuntimeError("Missing startup skill inventory")
            for block in event["message"]["content"]:
                if kind == "assistant" and block["type"] == "text" and block["text"].strip():
                    answered = True
                if kind == "assistant" and block["type"] == "tool_use":
                    answered = False
                    tool, args = block["name"], block["input"]
                    if (tool == "Skill" and args.get("skill") == name) or (
                        tool == "Read" and (root / args.get("file_path", "")).resolve() == path
                    ):
                        key = block.get("id")
                        if not key or key in seen:
                            raise RuntimeError("Missing or duplicate tool ID")
                        pending[key] = tool
                        seen.add(key)
                elif kind == "user" and block["type"] == "tool_result":
                    key = block.get("tool_use_id")
                    if key not in seen:
                        continue
                    if key not in pending:
                        raise RuntimeError("Duplicate tool result")
                    tool = pending.pop(key)
                    details = event.get("tool_use_result")
                    if block.get("is_error") or (isinstance(details, dict) and details.get("success") is False):
                        failures.add((key, tool))
                    elif tool == "Read":
                        if marker not in str(block.get("content", "")):
                            raise RuntimeError("Candidate body missing from read result")
                        loaded = True
                    else:
                        awaiting_body += 1
                elif kind == "user" and block["type"] == "text" and awaiting_body and marker in block["text"]:
                    loaded = True
                    awaiting_body -= 1
    if not initialized or not complete or not answered or pending or awaiting_body:
        raise RuntimeError("Incomplete trigger evidence")
    return {"attempted": bool(seen), "denied": bool(failures), "loaded": loaded}


def evaluate_query(query, path, marker, timeout, model):
    cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose",
           "--setting-sources", "project", "--no-session-persistence", "--strict-mcp-config",
           "--tools", "Skill,Read", "--allowedTools", f"Skill({path.parent.name})",
           "--permission-mode", "dontAsk"]
    if model:
        cmd.extend(["--model", model])
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
    try:
        proc = subprocess.run(cmd, check=False, cwd=path.parents[3], env=env, timeout=timeout,
                              input=query.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("Claude trigger evaluation timed out") from exc
    if proc.returncode:
        raise RuntimeError(f"Claude failed with exit code {proc.returncode}")
    return observe(proc.stdout, path, marker)


def validate_queries(eval_set):
    if (not isinstance(eval_set, list) or not eval_set
            or any(not isinstance(r, dict) or not isinstance(r.get("query"), str) or not r["query"].strip()
                   or "prompt" in r or type(r.get("should_trigger")) is not bool for r in eval_set)
            or len({normalize(r["query"]) for r in eval_set}) != len(eval_set)):
        raise ValueError("Require unique labeled queries")


def run_eval(
    eval_set: list[dict],
    skill_name: str,
    description: str,
    num_workers: int,
    timeout: int,
    project_root: Path,
    runs_per_query: int = 1,
    trigger_threshold: float = 0.5,
    model: str | None = None,
) -> dict:
    """Run the full eval set and return results."""
    results = []

    validate_queries(eval_set)
    if runs_per_query < 1 or not 0 < trigger_threshold <= 1 or num_workers < 1 or timeout <= 0:
        raise ValueError("Require positive runs, workers and timeout, and a threshold in (0, 1]")
    # Idempotent for the optimizer's pre-reserved splits. Standalone Python
    # callers must also leave a record before any requests can be sent.
    register(eval_set, "development", skill_name)
    with candidate(skill_name, description) as (path, marker), ProcessPoolExecutor(max_workers=num_workers) as executor:
        query_triggers = {item["query"]: [] for item in eval_set}
        futures = {
            executor.submit(evaluate_query, query, path, marker, timeout, model): query
            for query in query_triggers for _ in range(runs_per_query)
        }
        for future in as_completed(futures):
            try:
                query_triggers[futures[future]].append(future.result())
            except Exception as e:
                # An infrastructure failure must not become a passing negative.
                for pending in futures:
                    pending.cancel()
                raise RuntimeError("Trigger evaluation failed; no scores were produced") from e

    for item in eval_set:
        query = item["query"]
        triggers = query_triggers[query]
        loaded = sum(r["loaded"] for r in triggers)
        attempts = sum(r["attempted"] for r in triggers)
        trigger_rate = loaded / len(triggers)
        should_trigger = item["should_trigger"]
        if should_trigger:
            did_pass = trigger_rate >= trigger_threshold
        else:
            did_pass = attempts / len(triggers) < trigger_threshold
        results.append({
            "query": query,
            "should_trigger": should_trigger,
            "trigger_rate": trigger_rate,
            "triggers": loaded,
            "attempts": attempts,
            "denied": sum(r["denied"] for r in triggers),
            "runs": len(triggers),
            "pass": did_pass,
        })

    passed = sum(1 for r in results if r["pass"])
    total = len(results)

    return {
        "skill_name": skill_name,
        "description": description,
        "results": results,
        "summary": {
            "total": total,
            "passed": passed,
            "failed": total - passed,
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Run trigger evaluation for a skill description")
    parser.add_argument("--eval-set", required=True, help="Path to eval set JSON file")
    parser.add_argument("--skill-path", required=True, help="Path to skill directory")
    parser.add_argument("--description", default=None, help="Override description to test")
    parser.add_argument("--num-workers", type=int, default=10, help="Number of parallel workers")
    parser.add_argument("--timeout", type=int, default=30, help="Timeout per query in seconds")
    parser.add_argument("--runs-per-query", type=int, default=3, help="Number of runs per query")
    parser.add_argument("--trigger-threshold", type=float, default=0.5, help="Trigger rate threshold")
    parser.add_argument("--model", default=None, help="Model to use for claude -p (default: user's configured model)")
    parser.add_argument("--verbose", action="store_true", help="Print progress to stderr")
    args = parser.parse_args()

    eval_set = json.loads(Path(args.eval_set).read_text())
    skill_path = Path(args.skill_path)

    if not (skill_path / "SKILL.md").exists():
        print(f"Error: No SKILL.md found at {skill_path}", file=sys.stderr)
        sys.exit(1)

    name, original_description, _ = parse_skill_md(skill_path)
    description = args.description or original_description
    project_root = Path.cwd()

    if args.verbose:
        print(f"Evaluating: {description}", file=sys.stderr)

    output = run_eval(
        eval_set=eval_set,
        skill_name=name,
        description=description,
        num_workers=args.num_workers,
        timeout=args.timeout,
        project_root=project_root,
        runs_per_query=args.runs_per_query,
        trigger_threshold=args.trigger_threshold,
        model=args.model,
    )

    if args.verbose:
        summary = output["summary"]
        print(f"Results: {summary['passed']}/{summary['total']} passed", file=sys.stderr)
        for r in output["results"]:
            status = "PASS" if r["pass"] else "FAIL"
            rate_str = f"{r['triggers']}/{r['runs']} attempted={r['attempts']} denied={r['denied']}"
            print(f"  [{status}] rate={rate_str} expected={r['should_trigger']}: {r['query'][:70]}", file=sys.stderr)

    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
