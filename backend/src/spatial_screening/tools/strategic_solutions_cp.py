"""Parse the IRZ answer response that also judges strategic solutions."""

import json

from backend.src.utilities.llm_json_parser import parse_llm_json
from .utilities import parse_irz_category_answers


def parse_irz_answers_with_strategic_solutions(response, categories, strategic_solutions):
    """Return validated category answers and one strategic-solution answer per gis_ref.

    Category answers use the unchanged ``parse_irz_category_answers`` rules.
    Strategic-solution answers are returned in the supplied order.
    """
    if not isinstance(response, str):
        raise TypeError("The IRZ category response must be text.")

    try:
        result = parse_llm_json(response)
    except ValueError as error:
        raise ValueError(f"IRZ category response is not valid JSON: {error}") from error

    if not isinstance(result, dict) or set(result) != {"answers", "strategic_solutions"}:
        raise ValueError(
            "IRZ category response must contain only 'answers' and 'strategic_solutions' arrays."
        )
    answers = parse_irz_category_answers(
        json.dumps({"answers": result["answers"]}, ensure_ascii=False), categories
    )

    if not isinstance(result["strategic_solutions"], list):
        raise ValueError("IRZ category response 'strategic_solutions' must be an array.")
    supplied_references = [str(solution["gis_ref"]) for solution in strategic_solutions]
    if len(set(supplied_references)) != len(supplied_references):
        raise ValueError("Strategic solutions must have unique gis_ref values.")
    if len(result["strategic_solutions"]) != len(supplied_references):
        raise ValueError(
            "The model must return exactly one answer for every strategic solution."
        )

    required_fields = {"gis_ref", "applies", "confidence", "reason", "evidence"}
    confidence_levels = {"high": "High", "medium": "Medium", "low": "Low"}
    answers_by_reference = {}
    for answer in result["strategic_solutions"]:
        if not isinstance(answer, dict) or set(answer) != required_fields:
            raise ValueError(
                "Each strategic solution answer must contain the required answer fields only."
            )
        # Models sometimes return the numeric-looking gis_ref as a number.
        reference = str(answer["gis_ref"])
        if reference not in supplied_references:
            raise ValueError(f"Unknown strategic solution gis_ref: {reference!r}.")
        if reference in answers_by_reference:
            raise ValueError(f"The model returned strategic solution {reference!r} more than once.")
        if type(answer["applies"]) is not bool:
            raise ValueError(f"applies for strategic solution {reference!r} must be true or false.")
        confidence_key = (
            answer["confidence"].strip().casefold()
            if isinstance(answer["confidence"], str) else None
        )
        if confidence_key not in confidence_levels:
            raise ValueError(f"Invalid confidence for strategic solution {reference!r}.")
        if not isinstance(answer["reason"], str) or not answer["reason"].strip():
            raise ValueError(f"Reason is required for strategic solution {reference!r}.")
        evidence_items = answer["evidence"]
        if not isinstance(evidence_items, list) or any(
            not isinstance(item, dict)
            or set(item) != {"source", "quote"}
            or not isinstance(item["source"], str)
            or not isinstance(item["quote"], str)
            for item in evidence_items
        ):
            raise ValueError(
                f"evidence for strategic solution {reference!r} must be an array "
                "of source/quote objects."
            )
        answers_by_reference[reference] = {
            **answer,
            "gis_ref": reference,
            "confidence": confidence_levels[confidence_key],
        }

    return answers, [answers_by_reference[reference] for reference in supplied_references]
