"""Apply the flagged checklist with strategic solutions counted under IRZ item 1k.

Item 1k is ``yes`` when any IRZ category answer is above zero (as in
``run_decision_with_flags``) or any strategic solution covering the site applies.
Everything else, including the 1c-1e flags, is unchanged.
"""

from .decision import _checklist_item, _or_confidence
from .flagged_decision import run_decision_with_flags


def _strategic_solution_findings(answers: object) -> list[tuple[str, dict, bool, str]]:
    if not isinstance(answers, list):
        raise ValueError("strategic_solution_answers must be a list.")
    findings = []
    for answer in answers:
        if not isinstance(answer, dict) or not isinstance(answer.get("gis_ref"), str):
            raise ValueError("Each strategic solution answer requires a gis_ref.")
        if type(answer.get("applies")) is not bool:
            raise ValueError(
                f"Strategic solution {answer['gis_ref']!r} requires a boolean applies."
            )
        confidence = answer.get("confidence")
        if confidence is not None and not isinstance(confidence, str):
            raise ValueError(f"Strategic solution {answer['gis_ref']!r} has invalid confidence.")
        confidence = confidence.lower() if confidence is not None else None
        reason = answer.get("reason", "")
        if not isinstance(reason, str):
            raise ValueError(f"Strategic solution {answer['gis_ref']!r} reason must be text.")
        details = f"applies {'yes' if answer['applies'] else 'no'}"
        if confidence is not None:
            details += f", {confidence} confidence"
        finding = {
            "reason": f"{details}. {reason}" if reason else details,
            "confidence": confidence,
            "evidence": answer.get("evidence", []),
        }
        findings.append((
            "spatial_screening", finding, answer["applies"],
            f"Strategic solution {answer['gis_ref']}",
        ))
    return findings


def run_decision_with_strategic_solutions(stage_outputs: dict) -> dict:
    """Evaluate the flagged checklist and add strategic-solution answers to 1k.

    ``stage_outputs["spatial_screening"]["strategic_solution_answers"]`` is required;
    use an empty list when the site has no strategic solutions.
    """
    result = run_decision_with_flags(stage_outputs)
    findings = _strategic_solution_findings(
        stage_outputs["spatial_screening"].get("strategic_solution_answers")
    )
    if not findings:
        return result

    # The existing 1k already combines the IRZ answers with the same confidence
    # rule, so combining it with the strategic-solution findings gives the result
    # that one combined rule would.
    checklist = []
    for item in result["checklist"]:
        if item["guidance_id"] == "1k":
            strategic_item = _checklist_item("1k", findings)
            item = {
                "guidance_id": "1k",
                "answer": item["answer"] or strategic_item["answer"],
                "reason": "\n".join(
                    reason for reason in (item["reason"], strategic_item["reason"]) if reason
                ),
                "evidence": item["evidence"] + strategic_item["evidence"],
                "confidence": _or_confidence([
                    (item["answer"], item["confidence"]),
                    *[(answer, finding["confidence"]) for _, finding, answer, _ in findings],
                ]),
            }
        checklist.append(item)

    return {
        **result,
        "classification": "necessary" if any(item["answer"] for item in checklist) else "unnecessary",
        "confidence": _or_confidence([(item["answer"], item["confidence"]) for item in checklist]),
        "checklist": checklist,
    }
