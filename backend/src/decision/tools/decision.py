"""Apply the consultation checklist and categorical confidence rules."""

import math


def _or_confidence(outcomes: list[tuple[bool, str | None]]) -> str | None:
    """Use strongest known positive support or weakest known negative support."""
    confidence_order = {"low": 0, "medium": 1, "high": 2}
    if any(answer for answer, confidence in outcomes):
        positive_confidences = [
            confidence for answer, confidence in outcomes
            if answer and confidence is not None
        ]
        return max(positive_confidences, key=confidence_order.__getitem__, default=None)
    confidences = [
        confidence for answer, confidence in outcomes if confidence is not None
    ]
    if not confidences:
        return None
    return min(confidences, key=confidence_order.__getitem__)


def _checklist_item(guidance_id: str, findings: list[tuple]) -> dict:
    """Combine (stage, finding, answer) findings into one checklist item.

    A finding may add a fourth element naming it (an IRZ category or strategic
    solution); the name prefixes its reason line and tags its evidence entries.
    """
    reasons = []
    evidence = []
    outcomes = []
    for stage, finding, answer, *name in findings:
        name = name[0] if name else None
        reason = finding.get("reason", "")
        confidence = finding.get("confidence")
        if not isinstance(reason, str):
            raise ValueError(f"{guidance_id}: reason must be text.")
        if confidence not in (None, "high", "medium", "low"):
            raise ValueError(f"{guidance_id}: invalid confidence.")
        if reason:
            reasons.append(f"{stage}: {name}: {reason}" if name else f"{stage}: {reason}")
        outcomes.append((answer, confidence))
        items = finding.get("evidence", [])
        if not isinstance(items, list):
            raise ValueError(f"{guidance_id}: evidence must be a list.")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"{guidance_id}: each evidence item must be a mapping.")
            evidence.append(
                {"stage": stage, "finding": name, "evidence": item}
                if name else {"stage": stage, "evidence": item}
            )
    return {
        "guidance_id": guidance_id,
        "answer": any(answer for answer, confidence in outcomes),
        "reason": "\n".join(reasons),
        "evidence": evidence,
        "confidence": _or_confidence(outcomes),
    }


def run_decision(stage_outputs: dict) -> dict:
    """Evaluate 1b-1k; IRZ category coverage must be validated upstream.

    Signals are direct stage children with classification/reason/evidence/confidence.
    Evidence entries are preserved in their stage-native shape and tagged with stage.
    OR rules use the highest known confidence among positive inputs, or the lowest
    among known negative inputs. Unknown confidences are ignored; if no known
    confidence supports the result, confidence remains null. The same rules apply
    to overall confidence. The combined BMV finding is a deterministic spatial
    calculation and defaults to high confidence when no confidence is supplied.
    """
    if not isinstance(stage_outputs, dict):
        raise ValueError("Decision input must be a mapping of stage outputs.")
    for stage in ("case_intake", "document_screening", "spatial_screening"):
        if not isinstance(stage_outputs.get(stage), dict):
            raise ValueError(f"{stage} must be a mapping.")

    checklist = []
    signal_rules = (
        ("1b", ("eia_screening", "eia_scoping"), ("case_intake",)),
        ("1c", ("amendment",), ("document_screening",)),
        ("1d", ("conditions",), ("case_intake",)),
        ("1e", ("pre_application",), ("case_intake",)),
        ("1f", ("prior_approval",), ("case_intake",)),
        ("1g", ("minerals_waste_existing",), ("case_intake", "document_screening")),
        ("1h", ("minerals_waste_new",), ("case_intake", "document_screening")),
    )
    for guidance_id, fields, stages in signal_rules:
        findings = []
        for stage, field in ((stage, field) for stage in stages for field in fields):
            finding = stage_outputs[stage].get(field)
            if not isinstance(finding, dict) or finding.get("classification") not in (
                "yes", "no_signal"
            ):
                raise ValueError(f"{stage}.{field} requires yes or no_signal classification.")
            findings.append((stage, finding, finding["classification"] == "yes"))
        checklist_item = _checklist_item(guidance_id, findings)
        checklist.append(checklist_item)

    spatial = stage_outputs["spatial_screening"]
    land = spatial.get("best_and_most_versatile_land")
    if not isinstance(land, dict) or type(land.get("intersects")) is not bool:
        raise ValueError("best_and_most_versatile_land requires a boolean intersects.")
    area = land.get("overlap_area_hectares")
    if (
        isinstance(area, bool) or not isinstance(area, (int, float))
        or not math.isfinite(area) or area < 0
    ):
        raise ValueError("overlap_area_hectares must be a finite non-negative number.")
    land_finding = {
        **land,
        "confidence": land.get("confidence") or "high",
        "reason": land.get("reason") or (
            f"BMV intersects={land['intersects']}; overlap={area} hectares; "
            "the rule requires intersection and overlap greater than 20 hectares."
        ),
    }
    checklist.append(_checklist_item(
        "1i", [("spatial_screening", land_finding, land["intersects"] and area > 20)]
    ))

    answers = spatial.get("answers")
    if not isinstance(answers, list) or not answers:
        raise ValueError("Spatial answers must be a non-empty, complete list.")
    categories = set()
    irz_findings = []
    all_consultations = None
    for answer in answers:
        if not isinstance(answer, dict):
            raise ValueError("Each IRZ answer must be a mapping.")
        category = answer.get("category")
        value = answer.get("value")
        if not isinstance(category, str) or not category.strip() or category in categories:
            raise ValueError("IRZ answers require unique, non-empty category names.")
        if type(value) is not int or value < 0:
            raise ValueError(f"IRZ answer {category!r} requires a non-negative integer value.")
        categories.add(category)
        confidence = answer.get("confidence")
        if confidence is not None and not isinstance(confidence, str):
            raise ValueError(f"IRZ answer {category!r} has invalid confidence.")
        evidence = answer.get("evidence", [])
        if not isinstance(evidence, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("source"), str)
            or not isinstance(item.get("quote"), str)
            for item in evidence
        ):
            raise ValueError(f"IRZ answer {category!r} has invalid evidence.")
        confidence = confidence.lower() if confidence is not None else None
        reason = answer.get("reason", "")
        if not isinstance(reason, str):
            raise ValueError(f"IRZ answer {category!r} reason must be text.")
        # The selected value, option text and confidence are kept on the reason line so
        # each category's answer stays readable once all categories are combined.
        text = answer.get("text")
        details = f"value {value}" + (f" ({text.strip()})" if isinstance(text, str) and text.strip() else "")
        if confidence is not None:
            details += f", {confidence} confidence"
        finding = {
            "reason": f"{details}. {reason}" if reason else details,
            "confidence": confidence,
            "evidence": evidence,
        }
        irz_findings.append(("spatial_screening", finding, value > 0, category))
        if category == "All Consultations":
            all_consultations = (value, finding)
    if all_consultations is None:
        raise ValueError("IRZ answers must include All Consultations for checklist item 1j.")
    value, finding = all_consultations
    checklist.append(_checklist_item(
        "1j", [("spatial_screening", finding, value == 1, "All Consultations")]
    ))
    checklist.append(_checklist_item("1k", irz_findings))
    return {
        "classification": "necessary" if any(item["answer"] for item in checklist) else "unnecessary",
        "confidence": _or_confidence([(item["answer"], item["confidence"]) for item in checklist]),
        "checklist": checklist,
    }