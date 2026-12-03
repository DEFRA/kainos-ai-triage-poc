"""Read-only queries and data shaping for the consultation detail page.

All fields come from consultations.run_json (the run.json imported from S3) unless stated otherwise.
"""

from typing import Any, Optional
from urllib.parse import unquote, urlparse

import streamlit as st
from pyproj import Transformer

from utilities.consultation_queries import (
    JUDGEMENT_LABELS,
    PLACEHOLDER,
    display_text,
    format_confidence,
    format_date,
)
from utilities.rds_utils import connect_to_database, fetch_rows

# Hover text for the site address, which comes from the LPA website summary and has no evidence field
LPA_WEBSITE_SOURCE = "LPA website"
# run.json metadata.documents[].priority -> label in the documents tables
PRIORITY_LABELS = {"must": "Must", "maybe": "Maybe", "skip": "Skip"}

# Site polygons are British National Grid (EPSG:27700); folium needs WGS84 latitude/longitude
_BNG_TO_WGS84 = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)

_DETAIL_QUERY = """
SELECT
    -- consultations.consultation_id and run_id, copied from run.json top-level "consultation_id" and "run_id"
    c.consultation_id,
    c.run_id,
    -- consultations.job_id: the S3 job folder the run was imported from
    c.job_id,
    -- run.json: stage_outputs.case_intake.lpa_reference_id (value, evidence, confidence)
    c.run_json #> '{stage_outputs,case_intake,lpa_reference_id}' AS reference,
    -- run.json: stage_outputs.case_intake.lpa_name (value, evidence, confidence)
    c.run_json #> '{stage_outputs,case_intake,lpa_name}' AS lpa_name,
    -- run.json: stage_outputs.case_intake.consultation_date (value, evidence, confidence)
    c.run_json #> '{stage_outputs,case_intake,consultation_date}' AS consultation_date,
    -- run.json: stage_outputs.case_intake.response_deadline (value, evidence, confidence)
    c.run_json #> '{stage_outputs,case_intake,response_deadline}' AS response_deadline,
    -- run.json: stage_outputs.document_screening.metadata.summary.Address (from the LPA website; no evidence)
    c.run_json #>> '{stage_outputs,document_screening,metadata,summary,Address}' AS site_address,
    -- run.json: stage_outputs.document_screening.document_findings.location.coordinates
    -- (easting, northing, grid_reference, evidence, confidence; there is no "value" key)
    c.run_json #> '{stage_outputs,document_screening,document_findings,location,coordinates}' AS coordinates,
    -- run.json: stage_outputs.case_intake.proposal_description (value, evidence, confidence)
    -- Older runs name it stage_outputs.case_intake.proposal_summary, so fall back to that
    coalesce(
        c.run_json #> '{stage_outputs,case_intake,proposal_description}',
        c.run_json #> '{stage_outputs,case_intake,proposal_summary}'
    ) AS proposal,
    -- run.json: stage_outputs.case_intake.lpa_website.value
    c.run_json #>> '{stage_outputs,case_intake,lpa_website,value}' AS lpa_website,
    -- run.json: stage_outputs.document_screening.metadata.documents[]
    -- (id, type, description, url, priority, priority_reason, downloaded, saved_as)
    c.run_json #> '{stage_outputs,document_screening,metadata,documents}' AS documents,
    -- run.json: stage_outputs.document_screening.storage.objects ({saved_as filename: {bucket, key}})
    c.run_json #> '{stage_outputs,document_screening,storage,objects}' AS storage_objects,
    -- run.json: stage_outputs.document_screening.final_output.polygon.polygon (rings of [easting, northing] pairs)
    c.run_json #> '{stage_outputs,document_screening,final_output,polygon,polygon}' AS polygon,
    -- run.json: stage_outputs.document_screening.final_output.polygon.polygon_source and polygon_confidence
    c.run_json #>> '{stage_outputs,document_screening,final_output,polygon,polygon_source}' AS polygon_source,
    c.run_json #>> '{stage_outputs,document_screening,final_output,polygon,polygon_confidence}' AS polygon_confidence,
    -- run.json: stage_outputs.spatial_screening.answers[] (category, value, text, reason)
    c.run_json #> '{stage_outputs,spatial_screening,answers}' AS spatial_answers,
    -- run.json: stage_outputs.spatial_screening.strategic_solutions[] (guidance, response_paragraph)
    c.run_json #> '{stage_outputs,spatial_screening,strategic_solutions}' AS strategic_solutions,
    -- run.json: stage_outputs.spatial_screening.internal_link
    c.run_json #>> '{stage_outputs,spatial_screening,internal_link}' AS internal_link,
    -- run.json: stage_outputs.decision.classification ("necessary" or "unnecessary")
    c.run_json #>> '{stage_outputs,decision,classification}' AS classification,
    -- run.json: stage_outputs.decision.confidence
    c.run_json #>> '{stage_outputs,decision,confidence}' AS confidence,
    -- run.json: stage_outputs.decision.reason
    c.run_json #>> '{stage_outputs,decision,reason}' AS reason
FROM consultations c
WHERE c.consultation_id = %s
"""


def _safe_url(value: Any) -> Optional[str]:
    """Return the URL only if it is http(s), since it comes from model output."""
    if not isinstance(value, str):
        return None
    url = value.strip()
    parsed = urlparse(url)
    return url if parsed.scheme in {"http", "https"} and parsed.netloc else None


def _value(field: Any) -> str:
    return display_text(field.get("value") if isinstance(field, dict) else None)


# Evidence is [{source, quote}] in case_intake and [{document_id, page, quote}] in document_findings
def _evidence_sources(field: Any, document_names: dict[str, str]) -> str:
    sources: list[str] = []
    evidence = field.get("evidence") if isinstance(field, dict) else None
    for item in evidence if isinstance(evidence, list) else []:
        if not isinstance(item, dict):
            continue
        document_id = item.get("document_id")
        name = display_text(item.get("source") or document_names.get(str(document_id), document_id))
        if name == PLACEHOLDER:
            continue
        label = f"{name} (page {item['page']})" if item.get("page") else name
        if label not in sources:
            sources.append(label)
    return "; ".join(sources) or PLACEHOLDER


def _coordinates(field: Any) -> str:
    if not isinstance(field, dict):
        return PLACEHOLDER
    try:
        return f"Easting: {float(field['easting']):.0f}, Northing: {float(field['northing']):.0f}"
    except (KeyError, TypeError, ValueError):
        # Some runs only give a grid reference
        return display_text(field.get("grid_reference"))


# Polygon points carry float noise (e.g. 575804.8650000002), so they are shown to the millimetre
def _first_point(boundary: Any) -> Optional[str]:
    try:
        easting, northing = (float(value) for value in boundary[0])
    except (IndexError, TypeError, ValueError):
        return None
    return f"Easting: {easting:.3f}, Northing: {northing:.3f}"


def _case_detail(label: str, field: Any, document_names: dict[str, str], value: Optional[str] = None) -> dict[str, str]:
    """A Case details row from a run.json field holding value, evidence and confidence."""
    return {
        "label": label,
        "value": _value(field) if value is None else value,
        "source": _evidence_sources(field, document_names),
        "confidence": format_confidence(field.get("confidence") if isinstance(field, dict) else None),
    }


def _document_name(document: dict[str, Any]) -> str:
    if document.get("saved_as"):
        return str(document["saved_as"])
    # Documents that weren't downloaded have no saved_as, so use the filename at the end of the LPA URL
    url = document.get("url")
    name = unquote(urlparse(url).path.rsplit("/", 1)[-1]) if isinstance(url, str) else ""
    return name or PLACEHOLDER


def _documents(documents: Any, storage_objects: Any) -> list[dict[str, Any]]:
    objects = storage_objects if isinstance(storage_objects, dict) else {}
    rows = []
    for document in documents if isinstance(documents, list) else []:
        if not isinstance(document, dict):
            continue
        s3_object = objects.get(document.get("saved_as"))
        s3_object = s3_object if isinstance(s3_object, dict) else {}
        rows.append({
            "name": _document_name(document),
            "type": display_text(document.get("type")),
            "description": display_text(document.get("description")),
            "priority": PRIORITY_LABELS.get(document.get("priority"), PLACEHOLDER),
            # Only documents saved to S3 have an object key, so only they get a View document link
            "status": "Retrieved" if s3_object.get("bucket") and s3_object.get("key") else "Not retrieved",
            # run.json: stage_outputs.document_screening.storage.objects.{saved_as}.bucket and .key
            "bucket": s3_object.get("bucket"),
            "key": s3_object.get("key"),
        })
    return rows


# A category with value 0 doesn't apply to this site; any listed type means a potential trigger
def _irz_consultation_types(answers: Any) -> list[dict[str, str]]:
    return [
        {
            "type": display_text(answer.get("category")),
            "irz_text": display_text(answer.get("text")),
            "reason": display_text(answer.get("reason")),
        }
        for answer in (answers if isinstance(answers, list) else [])
        if isinstance(answer, dict) and answer.get("value") != 0
    ]


def _advice_paragraphs(strategic_solutions: Any) -> list[dict[str, str]]:
    return [
        {"guidance": display_text(solution.get("guidance")), "response": display_text(solution.get("response_paragraph"))}
        for solution in (strategic_solutions if isinstance(strategic_solutions, list) else [])
        if isinstance(solution, dict)
    ]


def _polygon_lat_lon(polygon: Any) -> Optional[list[list[float]]]:
    try:
        points = [_BNG_TO_WGS84.transform(float(x), float(y)) for x, y in polygon]
    except (TypeError, ValueError):
        return None
    return [[latitude, longitude] for longitude, latitude in points] if len(points) >= 3 else None


@st.cache_data(ttl=60)
def get_consultation_detail(consultation_id: str) -> Optional[dict[str, Any]]:
    """Everything shown on the consultation detail page, or None if the consultation doesn't exist."""
    with connect_to_database() as connection:
        rows = fetch_rows(connection, _DETAIL_QUERY, (consultation_id,))
    if not rows:
        return None
    row = rows[0]
    # Maps document_findings evidence document_id -> the document name shown in the documents table
    document_names = {
        str(document.get("id")): _document_name(document)
        for document in row["documents"] if isinstance(document, dict)
    } if isinstance(row["documents"], list) else {}
    # The first ring of final_output.polygon.polygon is the site boundary
    boundary = row["polygon"][0] if isinstance(row["polygon"], list) and row["polygon"] else None

    coordinates = _case_detail("Coordinates", row["coordinates"], document_names, _coordinates(row["coordinates"]))
    first_point = _first_point(boundary)
    # Many runs have no usable coordinates, so the first point of the site boundary is shown instead
    if coordinates["value"] == PLACEHOLDER and first_point:
        coordinates.update(
            value=first_point,
            source=f"Site boundary polygon ({display_text(row['polygon_source'])})",
            confidence=format_confidence(row["polygon_confidence"]),
        )
    case_details = [
        _case_detail("Reference", row["reference"], document_names),
        _case_detail("LPA", row["lpa_name"], document_names),
        _case_detail(
            "Date received", row["consultation_date"], document_names, format_date(_value(row["consultation_date"]))
        ),
        _case_detail(
            "Response deadline", row["response_deadline"], document_names, format_date(_value(row["response_deadline"]))
        ),
        # The LPA website summary has no evidence or confidence
        {
            "label": "Site address",
            "value": display_text(row["site_address"]),
            "source": LPA_WEBSITE_SOURCE,
            "confidence": PLACEHOLDER,
        },
        coordinates,
        _case_detail("Proposal", row["proposal"], document_names),
    ]
    irz_types = _irz_consultation_types(row["spatial_answers"])
    documents = _documents(row["documents"], row["storage_objects"])

    return {
        "consultation_id": row["consultation_id"],
        "run_id": row["run_id"],
        "job_id": row["job_id"],
        "case_details": case_details,
        "lpa_website": _safe_url(row["lpa_website"]),
        "relevant_documents": [document for document in documents if document["priority"] == "Must"],
        # Maybe before Skip; sorted keeps the run.json order within each
        "other_documents": sorted(
            (document for document in documents if document["priority"] != "Must"),
            key=lambda document: document["priority"] != "Maybe",
        ),
        "polygon": _polygon_lat_lon(boundary) if isinstance(boundary, list) else None,
        "irz_consultation_types": irz_types,
        "trigger_detected": bool(irz_types),
        "advice_paragraphs": _advice_paragraphs(row["strategic_solutions"]),
        "irz_link": _safe_url(row["internal_link"]),
        "system_recommendation": JUDGEMENT_LABELS.get(row["classification"], PLACEHOLDER),
        "confidence": format_confidence(row["confidence"]),
        "reason": display_text(row["reason"]),
        # Raw run.json stage_outputs.decision values, saved with a review as what the reviewer was shown
        "decision": {"classification": row["classification"], "confidence": row["confidence"]},
    }
