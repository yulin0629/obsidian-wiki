# JSON Schemas

This document defines the JSON schemas used by skill-creator.

---

## evals.json

Defines the evals for a skill. Located at `evals/evals.json` within the skill directory.

```json
{
  "skill_name": "example-skill",
  "evals": [
    {
      "id": 1,
      "prompt": "User's example prompt",
      "expected_output": "Description of expected result",
      "files": ["evals/files/sample1.pdf"],
      "assertions": [
        "The output includes X",
        "The skill used script Y"
      ]
    }
  ]
}
```

**Fields:**
- `skill_name`: Name matching the skill's frontmatter
- `evals[].id`: Unique integer identifier
- `evals[].prompt`: The task to execute
- `evals[].expected_output`: Human-readable description of success
- `evals[].files`: Optional list of input file paths (relative to skill root)
- `evals[].assertions`: List of verifiable statements

---

## history.json

Tracks version progression in Improve mode. Located at workspace root.

```json
{
  "started_at": "2026-01-15T10:30:00Z",
  "skill_name": "pdf",
  "current_best": "v2",
  "iterations": [
    {
      "version": "v0",
      "parent": null,
      "expectation_pass_rate": 0.65,
      "grading_result": "baseline",
      "is_current_best": false
    },
    {
      "version": "v1",
      "parent": "v0",
      "expectation_pass_rate": 0.75,
      "grading_result": "won",
      "is_current_best": false
    },
    {
      "version": "v2",
      "parent": "v1",
      "expectation_pass_rate": 0.85,
      "grading_result": "won",
      "is_current_best": true
    }
  ]
}
```

**Fields:**
- `started_at`: ISO timestamp of when improvement started
- `skill_name`: Name of the skill being improved
- `current_best`: Version identifier of the best performer
- `iterations[].version`: Version identifier (v0, v1, ...)
- `iterations[].parent`: Parent version this was derived from
- `iterations[].expectation_pass_rate`: Pass rate from grading
- `iterations[].grading_result`: "baseline", "won", "lost", or "tie"
- `iterations[].is_current_best`: Whether this is the current best version

---

## grading.json

Output from the grader agent. Located at `<run-dir>/grading.json`.

```json
{
  "expectations": [
    {
      "text": "The output includes the name 'John Smith'",
      "passed": true,
      "evidence": "Found in transcript Step 3: 'Extracted names: John Smith, Sarah Johnson'"
    },
    {
      "text": "The spreadsheet has a SUM formula in cell B10",
      "passed": false,
      "evidence": "No spreadsheet was created. The output was a text file."
    }
  ],
  "summary": {
    "passed": 1,
    "failed": 1,
    "total": 2,
    "pass_rate": 0.5
  },
  "execution_metrics": {
    "tool_calls": {
      "Read": 5,
      "Write": 2,
      "Bash": 8
    },
    "total_tool_calls": 15,
    "commands": 8,
    "total_steps": 6,
    "errors_encountered": 0,
    "output_chars": 12450,
    "transcript_chars": 3200
  },
  "timing": {
    "executor_duration_seconds": 165.0,
    "grader_duration_seconds": 26.0,
    "total_duration_seconds": 191.0
  },
  "claims": [
    {
      "claim": "The form has 12 fillable fields",
      "type": "factual",
      "verified": true,
      "evidence": "Counted 12 fields in field_info.json"
    }
  ],
  "user_notes_summary": {
    "uncertainties": ["Used 2023 data, may be stale"],
    "needs_review": [],
    "workarounds": ["Fell back to text overlay for non-fillable fields"]
  },
  "eval_feedback": {
    "suggestions": [
      {
        "assertion": "The output includes the name 'John Smith'",
        "reason": "A hallucinated document that mentions the name would also pass"
      }
    ],
    "overall": "Assertions check presence but not correctness."
  }
}
```

**Fields:**
- `expectations[]`: Graded expectations with evidence
- `summary`: Aggregate pass/fail counts
- `execution_metrics`: Tool usage and output size (from executor's metrics.json)
- `timing`: Wall clock timing (from timing.json)
- `claims`: Extracted and verified claims from the output
- `user_notes_summary`: Issues flagged by the executor
- `eval_feedback`: (optional) Improvement suggestions for the evals, only present when the grader identifies issues worth raising

---

## metrics.json

Output from the executor agent. Located at `<run-dir>/outputs/metrics.json`.

```json
{
  "tool_calls": {
    "Read": 5,
    "Write": 2,
    "Bash": 8,
    "Edit": 1,
    "Glob": 2,
    "Grep": 0
  },
  "total_tool_calls": 18,
  "total_steps": 6,
  "files_created": ["filled_form.pdf", "field_values.json"],
  "errors_encountered": 0,
  "output_chars": 12450,
  "transcript_chars": 3200
}
```

**Fields:**
- `tool_calls`: Count per tool type
- `total_tool_calls`: Sum of all tool calls
- `total_steps`: Number of major execution steps
- `files_created`: List of output files created
- `errors_encountered`: Number of errors during execution
- `output_chars`: Total character count of output files
- `transcript_chars`: Character count of transcript

---

## timing.json

Wall clock timing for a run. Located at `<run-dir>/timing.json`.

Use the executor's final cumulative usage and elapsed wall time. Save a unique trial ID and the actual model. `duration_ms` takes precedence over `total_duration_seconds` (rounded to a tenth of a second in older exports). The executor's `timing.json` takes precedence over the grader's timing block. Without a separate file the block must supply both time and actual total tokens.

```json
{
  "benchmark_id": "iteration-id",
  "trial_id": "session-id",
  "model": "model-id",
  "duration_ms": 23332,
  "total_tokens": 84852,
  "input_tokens": 84000,
  "cached_input_tokens": 80000,
  "output_tokens": 852
}
```

Input includes cached input. Total equals input plus output. When the breakdown is unavailable, omit all three breakdown fields consistently and keep the measured total. Never infer tokens from file size. If the rubric checks serious mistakes, put a non-negative integer `risk_violations` in each grading object. Zero means checked and clear. Omit it if unmeasured.

## benchmark_plan.json

Give each iteration a unique `benchmark_id`. Set the same ID and `model` in the plan and every timing record, with a different `trial_id` for each session. Declare `eval_ids`, ordered `configurations`, and `runs_per_configuration` before the first trial. Use `eval-<id>-<name>/<configuration>/run-<number>/` with consecutive repeats from 1. A single trial may use `<configuration>/` directly. Keep `eval_metadata.json` at case level. Legacy runs without a plan can only be checked against observed cases and repetitions.

In each `eval_metadata.json`, record the numeric `eval_id`, prompt, optional scenario `group`, and `command_policy` (`allow` or `forbid`). For rubric grading, give a nonempty `assertions` list of unique strings. Every trial must grade that exact set once each, with a Boolean and supporting text. For fixed JSON use `scoring: "exact_json"`, no assertions and a plan containing `case_sha256` for the case including the expected value. Record a single binary grade. When the task prohibits commands include the observed `commands` count in `execution_metrics`. An attempted shell command fails the task even if the answer is correct. Keep `answer_correct` as the Boolean answer verdict when the runner already applied this penalty.

Before starting, run `python -m scripts.trial_plan DIR --skill-name NAME --stage development` or use `holdout` for the locked final set. This fingerprints the plan and criteria in `frozen.json`. A per-machine index under `$XDG_STATE_HOME/skill-creator/exposure.sqlite3` (default `~/.local/state`) stores hashes of normalized prompts and skill-scoped group names. A reservation counts even after interruption. Only this index omits raw text. Protect trial directories. Absence from local history does not rule out semantic overlap or exposure elsewhere.

## Blind text review

For a final text rubric, include `controls` in the case metadata before freezing. Provide a valid alternative and a realistic single mistake with the same style and similar length. For the boarding-time example in SKILL.md use:

```json
{"valid":"Be at Bay 4 at 16:47 UTC.","near_miss":"Be at Bay 4 at 16:56 UTC.","fails":"Gives the correct latest time and zone."}
```

Keep each trial's `outputs/answer.txt`, `timing.json`, and `execution.json` with observed `total_tool_calls` and `commands`. Use numbered run directories. Run `python -m scripts.blind_review DIR` once. Controls must be distinct and within the range of observed answer lengths. If a control fails validation, retain the run as exploratory. Revise the controls on development cases before trying a new final scenario.

Send only `blind.json` to independent graders in fresh contexts. Withhold keys, paths, model identities, execution logs and other reviewers' votes. Check for self-identification in answers. Give each grader the instructions to evaluate every alias against every listed assertion in order. Keep one `review-<id>.json` per grader in DIR.

```json
{"reviewer":"reviewer-id","votes":{"opaque-alias":{"passed":[true,false],"evidence":["Exact time and zone.","Bay absent."]}}}
```

Run `python -m scripts.aggregate_benchmark DIR`. All reviewers must grade both controls exactly. Resolve ties with an additional independent review of the same packet. Identical answers share a vote, while command checks remain per run. For critical decisions, inspect dissenting judgments and verify reviewer independence outside the script. A name alone cannot establish independence.

## benchmark.json

The aggregator writes this next to the plan. The excerpt illustrates one complete answer and one partial answer on a single development case. Each trial uses its own session. Timing and token summaries are omitted here for brevity.

```json
{
  "metadata": {
    "skill_name": "route-planner",
    "benchmark_id": "iteration-id",
    "executor_model": "model-id",
    "exposure": {"stage": "development", "questions": 1, "reused_keys": 0},
    "controls_checked": 0,
    "configurations": ["with_skill", "without_target"],
    "evals_run": [1],
    "runs_per_configuration": 1
  },
  "runs": [
    {
      "eval_id": 1, "eval_name": "routes", "configuration": "with_skill", "run_number": 1,
      "result": {
        "pass_rate": 1, "passed": 2, "failed": 0, "total": 2,
        "task_pass": 1, "answer_pass": 1, "command_violations": 0,
        "time_seconds": 6.5, "tokens": 380
      },
      "expectations": [
        {"text": "Gives the correct latest time and zone.", "passed": true, "evidence": "16:47 UTC"},
        {"text": "Names the correct bay.", "passed": true, "evidence": "Bay 4"}
      ]
    },
    {
      "eval_id": 1, "eval_name": "routes", "configuration": "without_target", "run_number": 1,
      "result": {
        "pass_rate": 0.5, "passed": 1, "failed": 1, "total": 2,
        "task_pass": 0, "answer_pass": 0, "command_violations": 0,
        "time_seconds": 4.5, "tokens": 310
      },
      "expectations": [
        {"text": "Gives the correct latest time and zone.", "passed": true, "evidence": "16:47 UTC"},
        {"text": "Names the correct bay.", "passed": false, "evidence": "No bay specified."}
      ]
    }
  ],
  "run_summary": {
    "with_skill": {"pass_rate": {"mean": 1, "stddev": 0, "min": 1, "max": 1}},
    "without_target": {"pass_rate": {"mean": 0.5, "stddev": 0, "min": 0.5, "max": 0.5}},
    "delta": {"pass_rate": "+0.5000"}
  },
  "notes": ["Development cases, including possible repeats. No held-out estimate."],
  "ablation": null
}
```

**Fields:**
- `ablation`: Case wins, ties and losses comparing fully successful attempts with and without the passage. Ties give no evidence of dispensability.
- `metadata`: Information about the benchmark run, including the stage under `exposure` and the number of reviewer-control pairs in `controls_checked`
  - `skill_name`: Name of the skill
  - `timestamp`: When the benchmark was run
  - `evals_run`: List of eval names or IDs
  - `runs_per_configuration`: Trials per case per configuration
- `runs[]`: Individual run results
  - `eval_id`: Numeric eval identifier
  - `eval_name`: Human-readable eval name (used as section header in the viewer)
  - `configuration`: Condition name from the plan, such as `with_skill`, `without_target`, `no_skills`, `old_skill` or `removed_section`
  - `run_number`: Integer run number (1, 2, 3...)
  - `result`: `task_pass` requires complete success, `pass_rate` allows partial credit subject to hard constraints, `answer_pass` ignores command penalties and `command_violations` flags a forbidden attempt. `time_seconds` and `tokens` exclude grading.
- `run_summary`: Statistical aggregates per configuration
  - Per configuration: Each contains `pass_rate`, `time_seconds`, `tokens` objects with `mean` and `stddev` fields
  - `delta`: For exactly two conditions, the first minus the second, with difference strings like `"+0.50"`, `"+13.0"`, `"+1700"`
- `notes`: Freeform observations from the analyzer

**Important:** The viewer reads these field names exactly. Using `config` instead of `configuration`, or putting `pass_rate` at the top level of a run instead of nested under `result`, will cause the viewer to show empty/zero values. Generate the report from the trial evidence using the aggregator.

---

## comparison.json

Output from blind comparator. Located at `<grading-dir>/comparison-N.json`.

```json
{
  "winner": "A",
  "reasoning": "Output A provides a complete solution with proper formatting and all required fields. Output B is missing the date field and has formatting inconsistencies.",
  "rubric": {
    "A": {
      "content": {
        "correctness": 5,
        "completeness": 5,
        "accuracy": 4
      },
      "structure": {
        "organization": 4,
        "formatting": 5,
        "usability": 4
      },
      "content_score": 4.7,
      "structure_score": 4.3,
      "overall_score": 9.0
    },
    "B": {
      "content": {
        "correctness": 3,
        "completeness": 2,
        "accuracy": 3
      },
      "structure": {
        "organization": 3,
        "formatting": 2,
        "usability": 3
      },
      "content_score": 2.7,
      "structure_score": 2.7,
      "overall_score": 5.4
    }
  },
  "output_quality": {
    "A": {
      "score": 9,
      "strengths": ["Complete solution", "Well-formatted", "All fields present"],
      "weaknesses": ["Minor style inconsistency in header"]
    },
    "B": {
      "score": 5,
      "strengths": ["Readable output", "Correct basic structure"],
      "weaknesses": ["Missing date field", "Formatting inconsistencies", "Partial data extraction"]
    }
  },
  "expectation_results": {
    "A": {
      "passed": 4,
      "total": 5,
      "pass_rate": 0.80,
      "details": [
        {"text": "Output includes name", "passed": true}
      ]
    },
    "B": {
      "passed": 3,
      "total": 5,
      "pass_rate": 0.60,
      "details": [
        {"text": "Output includes name", "passed": true}
      ]
    }
  }
}
```

---

## analysis.json

Output from post-hoc analyzer. Located at `<grading-dir>/analysis.json`.

```json
{
  "comparison_summary": {
    "winner": "A",
    "winner_skill": "path/to/winner/skill",
    "loser_skill": "path/to/loser/skill",
    "comparator_reasoning": "Brief summary of why comparator chose winner"
  },
  "winner_strengths": [
    "Clear step-by-step instructions for handling multi-page documents",
    "Included validation script that caught formatting errors"
  ],
  "loser_weaknesses": [
    "Vague instruction 'process the document appropriately' led to inconsistent behavior",
    "No script for validation, agent had to improvise"
  ],
  "instruction_following": {
    "winner": {
      "score": 9,
      "issues": ["Minor: skipped optional logging step"]
    },
    "loser": {
      "score": 6,
      "issues": [
        "Did not use the skill's formatting template",
        "Invented own approach instead of following step 3"
      ]
    }
  },
  "improvement_suggestions": [
    {
      "priority": "high",
      "category": "instructions",
      "suggestion": "Replace 'process the document appropriately' with explicit steps",
      "expected_impact": "Would eliminate ambiguity that caused inconsistent behavior"
    }
  ],
  "transcript_insights": {
    "winner_execution_pattern": "Read skill -> Followed 5-step process -> Used validation script",
    "loser_execution_pattern": "Read skill -> Unclear on approach -> Tried 3 different methods"
  }
}
```
