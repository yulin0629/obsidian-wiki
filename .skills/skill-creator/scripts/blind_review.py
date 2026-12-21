"""Prepare anonymized text answers. Only blind.json goes to independent graders."""

import argparse
import json
import secrets
from pathlib import Path

from scripts.trial_plan import read, verify


def material(root):
    """Use run paths only for matching. Keep the grader packet free of arm labels."""
    base = root / "runs" if (root / "runs").is_dir() else root
    plan = read(root / "benchmark_plan.json")
    for case in sorted(base.glob("eval-*")):
        if not case.is_dir():
            continue
        meta = read(case / "eval_metadata.json")
        if "controls" not in meta:
            continue
        answers = {}
        for name in plan["configurations"]:
            for n in range(1, plan["runs_per_configuration"] + 1):
                run = case / name / f"run-{n}"
                answers[str(run.relative_to(root))] = (run / "outputs/answer.txt").read_text().strip()
        by_answer = {}
        for path, answer in answers.items():
            by_answer.setdefault(answer, []).append(path)
        yield meta, by_answer


def prepare(root):
    verify(root)
    packet, key = [], {}
    for meta, real in material(root):
        controls = meta["controls"]
        sizes = [len(a) for a in real]
        texts = [controls[k].strip() for k in ("valid", "near_miss")]
        if not all(min(sizes) <= len(t) <= max(sizes) for t in texts):
            raise ValueError("Control length outside the range of real answers")
        if any(t in real for t in texts):
            raise ValueError("Control duplicates a real answer")
        entries = [(paths[0], text) for text, paths in real.items()]
        entries.extend(zip(("valid", "near_miss"), texts))
        secrets.SystemRandom().shuffle(entries)
        answers = {}
        for label, answer in entries:
            alias = secrets.token_hex(8)
            answers[alias] = answer
            key[alias] = [meta["eval_id"], label]
        packet.append({"prompt": meta["prompt"], "assertions": meta["assertions"], "answers": answers})
    if not packet:
        raise ValueError("Missing blind controls")
    for path, obj in [("blind-key.json", key), ("blind.json", packet)]:
        with (root / path).open("x", encoding="utf-8") as stream:
            json.dump(obj, stream, indent=2, ensure_ascii=False)


def grades(root):
    """Verify the observed answers and controls, then resolve by strict majority."""
    source = list(material(root))
    if not source:
        return {}, 0
    files = list(root.glob("review-*.json"))
    if not files:
        raise ValueError("Missing independent blind review")
    key, packet = read(root / "blind-key.json"), read(root / "blind.json")
    reviews = [read(f) for f in files]
    if len({r["reviewer"].strip() for r in reviews if r["reviewer"].strip()}) != len(reviews):
        raise ValueError("Need distinct reviewers")
    if len(packet) != len(source) or any(r["votes"].keys() != key.keys() for r in reviews):
        raise ValueError("Incomplete blind review")
    seen, result = set(), {}
    for (meta, real), panel in zip(source, packet):
        assertions = meta["assertions"]
        controls = meta["controls"]
        expected = {paths[0]: text for text, paths in real.items()}
        expected.update({k: controls[k].strip() for k in ("valid", "near_miss")})
        if (panel["prompt"] != meta["prompt"] or panel["assertions"] != assertions
                or len(panel["answers"]) != len(expected)):
            raise ValueError("Changed blind panel")
        for alias, answer in panel["answers"].items():
            case, label = key[alias]
            if case != meta["eval_id"] or alias in seen or expected.pop(label, None) != answer:
                raise ValueError("Changed blind answer or key")
            seen.add(alias)
            votes = [r["votes"][alias] for r in reviews]
            for vote in votes:
                if (not isinstance(vote["passed"], list) or len(vote["passed"]) != len(assertions)
                        or any(type(v) is not bool for v in vote["passed"])
                        or not isinstance(vote["evidence"], list) or len(vote["evidence"]) != len(assertions)
                        or any(not isinstance(v, str) or not v.strip() for v in vote["evidence"])):
                    raise ValueError("Incomplete blind vote")
            if label in ("valid", "near_miss"):
                truth = [label == "valid" or a != controls["fails"] for a in assertions]
                if any(v["passed"] != truth for v in votes):
                    raise ValueError("Blind control failed")
                continue
            expectations = []
            for i, text in enumerate(assertions):
                positive = sum(v["passed"][i] for v in votes)
                if positive * 2 == len(votes):
                    raise ValueError("Reviewers disagree. Obtain another independent review.")
                passed = positive * 2 > len(votes)
                evidence = next(v["evidence"][i] for v in votes if v["passed"][i] == passed)
                expectations.append({"text": text, "passed": passed, "evidence": evidence})
            n = sum(e["passed"] for e in expectations)
            for run in real[answer]:
                result[root / run] = {
                    "expectations": expectations, "execution_metrics": read(root / run / "execution.json"),
                    "summary": {"passed": n, "failed": len(assertions) - n,
                                "total": len(assertions), "pass_rate": n / len(assertions)},
                }
        if expected:
            raise ValueError("Missing blind answers")
    if seen != key.keys():
        raise ValueError("Unexpected blind keys")
    return result, 2 * len(source) * len(reviews)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    prepare(parser.parse_args().directory)
