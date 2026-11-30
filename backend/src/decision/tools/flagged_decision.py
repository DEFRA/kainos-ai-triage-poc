"""Apply the consultation checklist, recording consultation-type items as flags.

Amendment (1c), conditions (1d) and pre-application (1e) describe the kind of
consultation but do not on their own make a response necessary; the other
checklist items decide that. They are returned under ``flags`` and do not
change the classification or overall confidence.
"""

from .decision import _checklist_item, _or_confidence, run_decision


_FLAG_RULES = (
    ("1c", ("amendment",), ("document_screening",)),
    ("1d", ("conditions",), ("case_intake",)),
    ("1e", ("pre_application",), ("case_intake",)),
)


def _flag_item(guidance_id: str, fields: tuple, stages: tuple, stage_outputs: dict) -> dict:
    findings = []
    unclear = False
    for stage, field in ((stage, field) for stage in stages for field in fields):
        finding = stage_outputs[stage].get(field)
        # Case intake may return unclear; it is kept for review because flags do not decide.
        if not isinstance(finding, dict) or finding.get("classification") not in (
            "yes", "unclear", "no_signal"
        ):
            raise ValueError(
                f"{stage}.{field} requires yes, unclear or no_signal classification."
            )
        unclear = unclear or finding["classification"] == "unclear"
        findings.append((stage, finding, finding["classification"] == "yes"))
    return {**_checklist_item(guidance_id, findings), "unclear": unclear}


def run_decision_with_flags(stage_outputs: dict) -> dict:
    """Evaluate 1b and 1f-1k for the classification and 1c-1e as flags.

    The deciding items use the same rules, validation and confidence aggregation
    as ``run_decision``. Flag inputs may also be ``unclear``.
    """
    if not isinstance(stage_outputs, dict):
        raise ValueError("Decision input must be a mapping of stage outputs.")
    for stage in ("case_intake", "document_screening", "spatial_screening"):
        if not isinstance(stage_outputs.get(stage), dict):
            raise ValueError(f"{stage} must be a mapping.")

    flags = [
        _flag_item(guidance_id, fields, stages, stage_outputs)
        for guidance_id, fields, stages in _FLAG_RULES
    ]

    # Flag signals are replaced with neutral placeholders so run_decision applies
    # its unchanged rules to the deciding items only.
    neutral_signal = {"classification": "no_signal", "confidence": None, "evidence": []}
    deciding_inputs = {stage: dict(outputs) for stage, outputs in stage_outputs.items()}
    for _, fields, stages in _FLAG_RULES:
        for stage in stages:
            for field in fields:
                deciding_inputs[stage][field] = neutral_signal
    flag_ids = {guidance_id for guidance_id, _, _ in _FLAG_RULES}
    checklist = [
        item for item in run_decision(deciding_inputs)["checklist"]
        if item["guidance_id"] not in flag_ids
    ]

    return {
        "classification": "necessary" if any(item["answer"] for item in checklist) else "unnecessary",
        "confidence": _or_confidence([(item["answer"], item["confidence"]) for item in checklist]),
        "checklist": checklist,
        "flags": flags,
    }
