"""Re-score stored consultation runs with each decision implementation.

No model, LPA, IRZ or S3 calls are made. Download the run records first, e.g.

    aws s3 cp --recursive s3://ai-triage-test/s3-end-to-end/<stamp>/ runs/<stamp>/ \\
        --exclude '*' --include '*run.json'

then run from the project root:

    uv run python tests/backend/rescore_decisions.py runs/

Ground truth is taken from the first path folder named ``necessary*`` or
``unnecessary*`` (as written by performance_testing.py). Runs without spatial
screening output, or whose decision input cannot be built, are reported as skipped.
"""

import json
import sys
from collections import Counter
from pathlib import Path

project_root = next(
    path for path in (Path.cwd(), *Path.cwd().parents)
    if (path / "pyproject.toml").is_file()
)
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from backend.orchestrator.tools.utilities import build_decision_input
from backend.src.decision.tools.decision import run_decision
from backend.src.decision.tools.flagged_decision import run_decision_with_flags
from backend.src.decision.tools.strategic_solution_decision import (
    run_decision_with_strategic_solutions,
)


IMPLEMENTATIONS = {
    "s3_decision_v1 (1c-1e decide)": run_decision,
    "s3_decision_v2 (1c-1e are flags)": run_decision_with_flags,
}


def ground_truth_from_path(path: Path) -> str | None:
    for part in path.parts:
        if part.startswith("unnecessary"):
            return "unnecessary"
        if part.startswith("necessary"):
            return "necessary"
    return None


def load_decision_inputs(runs_directory: Path) -> tuple[list[dict], list[str]]:
    cases = []
    skipped = []
    for run_path in sorted(runs_directory.rglob("run.json")):
        ground_truth = ground_truth_from_path(run_path.relative_to(runs_directory))
        run = json.loads(run_path.read_text(encoding="utf-8"))
        stage_outputs = run.get("stage_outputs", {})
        if ground_truth is None or not stage_outputs.get("spatial_screening"):
            skipped.append(f"{run_path.parent.name}: no ground truth or no spatial output")
            continue
        try:
            decision_input = build_decision_input(
                stage_outputs["case_intake"],
                stage_outputs["document_screening"]["final_output"],
                stage_outputs["spatial_screening"],
            )
        except (KeyError, TypeError) as error:
            skipped.append(f"{run_path.parent.name}: {type(error).__name__}: {error}")
            continue
        # Present only in runs from s3_spatial_screening_v3.
        if "strategic_solution_answers" in stage_outputs["spatial_screening"]:
            decision_input["spatial_screening"]["strategic_solution_answers"] = (
                stage_outputs["spatial_screening"]["strategic_solution_answers"]
            )
        cases.append({
            "consultation_id": run.get("consultation_id") or run_path.parent.name,
            "ground_truth": ground_truth,
            "decision_input": decision_input,
        })
    return cases, skipped


def score(cases: list[dict], decide) -> None:
    matrix = Counter()
    deciding_items = Counter()
    flag_items = Counter()
    rows = []
    for case in cases:
        try:
            result = decide(case["decision_input"])
        except ValueError as error:
            rows.append((case, "error", [], [], str(error)))
            matrix["error"] += 1
            continue
        predicted = result["classification"]
        yes_items = [item["guidance_id"] for item in result["checklist"] if item["answer"]]
        yes_flags = [item["guidance_id"] for item in result.get("flags", []) if item["answer"]]
        outcome = ("T" if predicted == case["ground_truth"] else "F") + (
            "P" if predicted == "necessary" else "N"
        )
        matrix[outcome] += 1
        deciding_items.update(yes_items)
        flag_items.update(yes_flags)
        rows.append((case, predicted, yes_items, yes_flags, None))

    scored = sum(matrix[key] for key in ("TP", "FN", "TN", "FP"))
    accuracy = (matrix["TP"] + matrix["TN"]) / scored if scored else 0.0
    print(
        f"  TP {matrix['TP']}  FN {matrix['FN']}  TN {matrix['TN']}  FP {matrix['FP']}"
        f"  errors {matrix['error']}  accuracy {accuracy:.0%} of {scored}"
    )
    print(f"  deciding items answered yes: {dict(sorted(deciding_items.items()))}")
    if flag_items:
        print(f"  flags answered yes: {dict(sorted(flag_items.items()))}")
    for case, predicted, yes_items, yes_flags, error in rows:
        if predicted != case["ground_truth"]:
            detail = error or f"items={yes_items} flags={yes_flags}"
            print(
                f"    wrong: {case['consultation_id']} truth={case['ground_truth']} "
                f"predicted={predicted} {detail}"
            )


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: rescore_decisions.py <directory containing run.json files>")
    runs_directory = Path(sys.argv[1]).resolve()
    if not runs_directory.is_dir():
        raise SystemExit(f"Not a directory: {runs_directory}")
    cases, skipped = load_decision_inputs(runs_directory)
    print(f"{len(cases)} runs with decision inputs; {len(skipped)} skipped.")
    implementations = dict(IMPLEMENTATIONS)
    if cases and all(
        "strategic_solution_answers" in case["decision_input"]["spatial_screening"]
        for case in cases
    ):
        implementations["s3_decision_v3 (flags; strategic solutions in 1k)"] = (
            run_decision_with_strategic_solutions
        )
    for name, decide in implementations.items():
        print(f"\n{name}")
        score(cases, decide)


if __name__ == "__main__":
    main()
