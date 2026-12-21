"""Freeze scoring rules and reserve held-out scenarios before any execution."""

import argparse
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from scripts.utils import normalize


def rubric(texts):
    if not isinstance(texts, list) or not texts or any(not isinstance(t, str) or not t.strip() for t in texts):
        raise ValueError("Expected a nonempty list of assertion texts")
    keys = {t.strip() for t in texts}
    if len(keys) != len(texts):
        raise ValueError("Duplicate assertion")
    return keys


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def register(items, stage, skill):
    """One local record per normalized question or named family, without answer text."""
    if stage not in ("development", "holdout") or not isinstance(skill, str) or not skill.strip() or not items:
        raise ValueError("Require a skill, stage and nonempty cases")
    keys = set()
    for row in items:
        prompt = row.get("prompt", row.get("query"))
        group = row.get("group")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Expected a nonempty prompt")
        key = digest(["prompt", normalize(prompt)])
        if key in keys:
            raise ValueError("Duplicate normalized prompt")
        keys.add(key)
        if group is not None:
            if not isinstance(group, str) or not group.strip():
                raise ValueError("Expected a nonempty scenario group")
            keys.add(digest(["group", normalize(skill), normalize(group)]))
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "skill-creator"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(state / "exposure.sqlite3")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS seen (digest TEXT PRIMARY KEY)")
        db.execute("BEGIN IMMEDIATE")
        reused = sum(db.execute("SELECT 1 FROM seen WHERE digest=?", (k,)).fetchone() is not None for k in keys)
        if reused and stage == "holdout":
            raise ValueError("Held-out prompt or scenario reused. Use development mode or a fresh set.")
        db.executemany("INSERT OR IGNORE INTO seen VALUES (?)", [(k,) for k in keys])
    return {"stage": stage, "questions": len(items), "reused_keys": reused}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def cases(root, plan, before=False):
    base = root / "runs" if (root / "runs").is_dir() else root
    result = {}
    for case in sorted(base.glob("eval-*")):
        if not case.is_dir():
            continue
        if before and any(d.is_dir() and d.name != "inputs" for d in case.iterdir()):
            raise ValueError("Freeze the plan before starting trials")
        meta = read(case / "eval_metadata.json")
        if ("prompt" not in meta or type(meta["eval_id"]) is not int
                or meta["eval_id"] < 0 or meta["eval_id"] in result
                or meta.get("command_policy") not in ("allow", "forbid")):
            raise ValueError("Expected unique cases and an explicit command_policy")
        if meta.get("scoring", "rubric") == "rubric":
            rubric(meta.get("assertions"))
            controls = meta.get("controls")
            if controls is not None and (
                not isinstance(controls, dict) or controls.get("fails") not in meta["assertions"]
                or any(not isinstance(controls.get(k), str) or not controls[k].strip() for k in ("valid", "near_miss"))
                or normalize(controls["valid"]) == normalize(controls["near_miss"])
            ):
                raise ValueError("Provide a valid control and a near miss failing one declared assertion")
        elif meta["scoring"] != "exact_json" or "assertions" in meta or not plan.get("case_sha256"):
            raise ValueError("Expected a rubric or a fingerprinted exact answer case")
        result[meta["eval_id"]] = meta
    if sorted(result) != sorted(plan["eval_ids"]) or not result:
        raise ValueError("Missing or unexpected case")
    return result


def freeze(root, stage, skill):
    plan = read(root / "benchmark_plan.json")
    if (root / "frozen.json").exists() or not plan.get("benchmark_id") or not plan.get("model"):
        raise ValueError("Use a fresh, identified benchmark plan")
    configs = plan["configurations"]
    if (not isinstance(configs, list) or len(set(configs)) < 2 or len(set(configs)) != len(configs)
            or any(not isinstance(k, str) or not k.strip() or k.startswith(".") or "/" in k or "\\" in k
                   or k in {"inputs", "outputs", "delta", "__proto__", "constructor"} for k in configs)
            or type(plan["runs_per_configuration"]) is not int or plan["runs_per_configuration"] < 1):
        raise ValueError("Invalid configurations or repetition count")
    queries = cases(root, plan, before=True)
    if stage == "holdout" and any("assertions" in q and "controls" not in q for q in queries.values()):
        raise ValueError("Held-out rubric cases need blind controls")
    exposure = register(list(queries.values()), stage, skill)
    with (root / "frozen.json").open("x", encoding="utf-8") as stream:
        json.dump({"skill": skill, "exposure": exposure, "digest": digest([plan, queries, skill, exposure])}, stream)


def verify(root):
    record = read(root / "frozen.json")
    plan = read(root / "benchmark_plan.json")
    exposure = record["exposure"]
    queries = cases(root, plan)
    if (digest([plan, queries, record["skill"], exposure]) != record["digest"]
            or exposure["stage"] not in ("development", "holdout") or exposure["questions"] != len(queries)
            or (exposure["stage"] == "holdout" and exposure["reused_keys"] != 0)):
        raise ValueError("Plan or criteria changed after freeze")
    if "evidence_files" in plan:
        checksums = read(root / "evidence.json")
        base = root / "runs" if (root / "runs").is_dir() else root
        expected = set()
        for case in base.glob("eval-*"):
            if not case.is_dir():
                continue
            for config in plan["configurations"]:
                for n in range(1, plan["runs_per_configuration"] + 1):
                    for file in plan["evidence_files"]:
                        path = case / config / f"run-{n}" / file
                        path.resolve().relative_to(root.resolve())
                        key = path.relative_to(root).as_posix()
                        expected.add(key)
                        if hashlib.sha256(path.read_bytes()).hexdigest() != checksums.get(key):
                            raise ValueError(f"Changed or missing trial evidence in {key}")
        if not expected or expected != checksums.keys():
            raise ValueError("Unexpected evidence files")
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--skill-name", required=True)
    parser.add_argument("--stage", choices=("development", "holdout"), required=True)
    args = parser.parse_args()
    try:
        freeze(args.directory, args.stage, args.skill_name)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.error(str(exc))
