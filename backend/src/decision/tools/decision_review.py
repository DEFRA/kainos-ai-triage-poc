"""Build the decision review prompt and validate the model's reason and opinion."""

import json

from backend.src.utilities.llm_json_parser import parse_llm_json


_AGREEMENT_VALUES = ("agree", "disagree", "uncertain")


def build_decision_review_prompt(decision: dict, proposal_summary: object) -> str:
    """Return the user prompt: the proposal summary and the rule decision as JSON."""
    return (
        "Proposal summary:\n"
        + json.dumps(proposal_summary, ensure_ascii=False, indent=2)
        + "\n\nRule decision:\n"
        + json.dumps(decision, ensure_ascii=False, indent=2)
    )


def parse_decision_review(response: str) -> dict:
    """Return {"reason", "opinion": {"agreement", "commentary"}} from the model response."""
    try:
        result = parse_llm_json(response)
    except ValueError as error:
        raise ValueError(f"Decision review response is not valid JSON: {error}") from error
    if not isinstance(result, dict) or set(result) != {"reason", "opinion"}:
        raise ValueError("Decision review response must contain only 'reason' and 'opinion'.")

    reason = result["reason"]
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Decision review 'reason' must be non-empty text.")

    opinion = result["opinion"]
    if not isinstance(opinion, dict) or set(opinion) != {"agreement", "commentary"}:
        raise ValueError("Decision review 'opinion' must contain only 'agreement' and 'commentary'.")
    agreement = opinion["agreement"]
    if not isinstance(agreement, str) or agreement.strip().casefold() not in _AGREEMENT_VALUES:
        raise ValueError(f"Decision review 'agreement' must be one of {', '.join(_AGREEMENT_VALUES)}.")
    commentary = opinion["commentary"]
    if not isinstance(commentary, str) or not commentary.strip():
        raise ValueError("Decision review 'commentary' must be non-empty text.")

    return {
        "reason": reason.strip(),
        "opinion": {
            "agreement": agreement.strip().casefold(),
            "commentary": commentary.strip(),
        },
    }
