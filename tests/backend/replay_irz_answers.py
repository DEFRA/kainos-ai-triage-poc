"""Replay the IRZ category answers for stored runs with the current prompt.

Only the IRZ answer model call is repeated. The IRZ categories, case intake,
document screening output and geospatial checks are taken from each stored
``run.json``, so no LPA, IRZ endpoint or document model calls are made. The new
answers are scored with the flagged decision. Run from the project root:

    uv run python tests/backend/replay_irz_answers.py <runs dir> <output dir> \\
        [--model-config environment/model_configs/bedrock-aws-gpt-oss-120b.yaml] [--route s3_v3]

``--route s3_v2`` (default) uses answer_irz_category_v2.md and the s3_decision_v2 rules.
``--route s3_v3`` uses answer_irz_category_v3.md, which also judges each strategic
solution, and the s3_decision_v3 rules (strategic solutions counted under 1k).

Each run's prompt is rebuilt the same way as the spatial agents build it. Raw
responses and new answers are written to the output directory.
"""

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

project_root = next(
    path for path in (Path.cwd(), *Path.cwd().parents)
    if (path / "pyproject.toml").is_file()
)
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from backend.orchestrator.tools.utilities import build_decision_input
from backend.src.decision.tools.flagged_decision import run_decision_with_flags
from backend.src.decision.tools.strategic_solution_decision import (
    run_decision_with_strategic_solutions,
)
from backend.src.spatial_screening.tools.strategic_solution_answers import (
    parse_irz_answers_with_strategic_solutions,
)
from backend.src.spatial_screening.tools.utilities import parse_irz_category_answers
from backend.src.utilities.llm_client import LLMClient
from rescore_decisions import ground_truth_from_path


_PROMPTS_DIRECTORY = project_root / "backend" / "src" / "spatial_screening" / "prompts"
_DEFAULT_MODEL_CONFIG = (
    project_root / "environment" / "model_configs" / "bedrock-aws-gpt-oss-120b.yaml"
)


def build_user_prompt(run: dict, include_strategic_solutions: bool) -> str:
    stage_outputs = run["stage_outputs"]
    spatial = stage_outputs["spatial_screening"]
    checks = spatial["geospatial_checks"]
    model_context = {
        "case_data": stage_outputs["case_intake"],
        "document_screening": stage_outputs["document_screening"]["final_output"],
        "spatial_screening": {
            "settlement_type": checks["urban_rural"]["classification"],
            "best_and_most_versatile_land": {
                "intersects": checks["best_and_most_versatile_land"]["intersects"],
                "overlap_area_hectares": checks["best_and_most_versatile_land"]["overlap_area_hectares"],
            },
        },
    }
    strategic_solutions = ""
    if include_strategic_solutions:
        strategic_solutions = "\n\nStrategic solutions:\n" + json.dumps([
            {"gis_ref": str(solution["gis_ref"]), "guidance": solution["guidance"]}
            for solution in spatial["strategic_solutions"]
        ], ensure_ascii=False, indent=2)
    return (
        "IRZ development categories and available options:\n"
        + json.dumps(spatial["categories"], ensure_ascii=False, indent=2)
        + strategic_solutions
        + "\n\nConsultation context:\n"
        + json.dumps(model_context, ensure_ascii=False, indent=2)
    )


def replay(
    case: dict, model_config: Path, system_prompt: str, output_directory: Path,
    judge_strategic_solutions: bool,
) -> dict:
    spatial = case["run"]["stage_outputs"]["spatial_screening"]
    with LLMClient(model_config) as client:
        response = client.generate(
            build_user_prompt(case["run"], include_strategic_solutions=judge_strategic_solutions),
            system_prompt=system_prompt,
        )
    (output_directory / f"{case['name']}-response.txt").write_text(response, encoding="utf-8")
    if judge_strategic_solutions:
        answers, strategic_solution_answers = parse_irz_answers_with_strategic_solutions(
            response, spatial["categories"], spatial["strategic_solutions"]
        )
    else:
        answers = parse_irz_category_answers(response, spatial["categories"])
        strategic_solution_answers = None
    (output_directory / f"{case['name']}-answers.json").write_text(
        json.dumps(
            {"answers": answers, "strategic_solution_answers": strategic_solution_answers}
            if judge_strategic_solutions else answers,
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    return {**case, "answers": answers, "strategic_solution_answers": strategic_solution_answers}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs_directory", type=Path)
    parser.add_argument("output_directory", type=Path)
    parser.add_argument("--model-config", type=Path, default=_DEFAULT_MODEL_CONFIG)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument(
        "--route", choices=("s3_v2", "s3_v3"), default="s3_v2",
        help="Route whose IRZ prompt and decision rules are replayed.",
    )
    arguments = parser.parse_args()
    runs_directory = arguments.runs_directory.resolve()
    output_directory = arguments.output_directory.resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    judge_strategic_solutions = arguments.route == "s3_v3"
    prompt_name = "answer_irz_category_v3.md" if judge_strategic_solutions else "answer_irz_category_v2.md"
    system_prompt = (_PROMPTS_DIRECTORY / prompt_name).read_text(encoding="utf-8")

    cases = []
    for run_path in sorted(runs_directory.rglob("run.json")):
        run = json.loads(run_path.read_text(encoding="utf-8"))
        ground_truth = ground_truth_from_path(run_path.relative_to(runs_directory))
        if ground_truth is None or not run["stage_outputs"].get("spatial_screening"):
            continue
        cases.append({
            "name": run.get("consultation_id") or run_path.parent.name,
            "ground_truth": ground_truth,
            "run": run,
        })
    print(
        f"Replaying IRZ answers for {len(cases)} runs with {arguments.model_config.name} "
        f"and {prompt_name}."
    )

    with ThreadPoolExecutor(max_workers=arguments.workers) as executor:
        futures = [
            executor.submit(
                replay, case, arguments.model_config, system_prompt, output_directory,
                judge_strategic_solutions,
            )
            for case in cases
        ]
        results = []
        for case, future in zip(cases, futures):
            try:
                results.append(future.result())
            except Exception as error:
                print(f"  {case['name']}: replay failed: {type(error).__name__}: {error}")

    matrix = Counter()
    for result in results:
        stage_outputs = result["run"]["stage_outputs"]
        spatial = {**stage_outputs["spatial_screening"], "answers": result["answers"]}
        decision_input = build_decision_input(
            stage_outputs["case_intake"],
            stage_outputs["document_screening"]["final_output"],
            spatial,
        )
        if judge_strategic_solutions:
            decision_input["spatial_screening"]["strategic_solution_answers"] = (
                result["strategic_solution_answers"]
            )
            decision = run_decision_with_strategic_solutions(decision_input)
        else:
            decision = run_decision_with_flags(decision_input)
        predicted = decision["classification"]
        matrix[("T" if predicted == result["ground_truth"] else "F")
               + ("P" if predicted == "necessary" else "N")] += 1
        before = {
            answer["category"]: answer["value"]
            for answer in stage_outputs["spatial_screening"]["answers"]
        }
        changes = [
            f"{answer['category']} {before[answer['category']]}->{answer['value']}"
            for answer in result["answers"] if answer["value"] != before[answer["category"]]
        ]
        selected = [
            f"{answer['category']}={answer['value']}({answer['confidence']})"
            for answer in result["answers"] if answer["value"] > 0
        ]
        strategic = [
            f"{answer['gis_ref']}={answer['applies']}({answer['confidence']})"
            for answer in result["strategic_solution_answers"] or []
        ]
        marker = "ok   " if predicted == result["ground_truth"] else "WRONG"
        print(
            f"  {marker} {result['name']} truth={result['ground_truth']} predicted={predicted} "
            f"selected={selected} changed={changes}"
            + (f" strategic={strategic}" if judge_strategic_solutions else "")
        )

    scored = sum(matrix.values())
    accuracy = (matrix["TP"] + matrix["TN"]) / scored if scored else 0.0
    print(
        f"\nTP {matrix['TP']}  FN {matrix['FN']}  TN {matrix['TN']}  FP {matrix['FP']}"
        f"  accuracy {accuracy:.0%} of {scored}"
    )


if __name__ == "__main__":
    main()
