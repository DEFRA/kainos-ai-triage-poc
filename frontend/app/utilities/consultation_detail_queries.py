"""Read-only queries and data shaping for the consultation detail page.

All fields come from consultations.run_json (the run.json imported from S3) unless stated otherwise.
"""

from typing import Any, Optional
from urllib.parse import unquote, urlparse

import streamlit as st
from pyproj import Transformer

from utilities.consultation_queries import JUDGEMENT_LABELS, PLACEHOLDER, format_date
from utilities.rds_utils import connect_to_database, fetch_rows

# Hover text for the site address, which comes from the LPA website summary and has no evidence field
LPA_WEBSITE_SOURCE = "LPA website"

# Site polygons are British National Grid (EPSG:27700); folium needs WGS84 latitude/longitude
_BNG_TO_WGS84 = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)

_DETAIL_QUERY = """
SELECT
    -- consultations.consultation_id and run_id, copied from run.json top-level "consultation_id" and "run_id"
    c.consultation_id,
    c.run_id,
    -- consultations.job_id: the S3 job folder the run was imported from
    c.job_id,
    -- consultations.historical_judgement: from the S3 label folder the run.json was imported from,
    -- e.g. unnecessary_clean_v2 -> "unnecessary"
    c.historical_judgement,
    -- run.json: stage_outputs.case_intake.lpa_reference_id (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,lpa_reference_id}' AS reference,
    -- run.json: stage_outputs.case_intake.lpa_name (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,lpa_name}' AS lpa_name,
    -- run.json: stage_outputs.case_intake.consultation_date (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,consultation_date}' AS consultation_date,
    -- run.json: stage_outputs.case_intake.response_deadline (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,response_deadline}' AS response_deadline,
    -- run.json: stage_outputs.document_screening.metadata.summary.Address (from the LPA website; no evidence)
    c.run_json #>> '{stage_outputs,document_screening,metadata,summary,Address}' AS site_address,
    -- run.json: stage_outputs.document_screening.document_findings.location.coordinates
    -- (easting, northing, grid_reference, evidence; there is no "value" key)
    c.run_json #> '{stage_outputs,document_screening,document_findings,location,coordinates}' AS coordinates,
    -- run.json: stage_outputs.case_intake.proposal_description (value, evidence)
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


def _text(value: Any) -> str:
    return str(value).strip() if value not in (None, "") else PLACEHOLDER


def _value(field: Any) -> str:
    return _text(field.get("value") if isinstance(field, dict) else None)


# Evidence is [{source, quote}] in case_intake and [{document_id, page, quote}] in document_findings
def _evidence_sources(field: Any, document_names: dict[str, str]) -> str:
    sources: list[str] = []
    evidence = field.get("evidence") if isinstance(field, dict) else None
    for item in evidence if isinstance(evidence, list) else []:
        if not isinstance(item, dict):
            continue
        document_id = item.get("document_id")
        name = item.get("source") or document_names.get(str(document_id), document_id)
        if not name:
            continue
        label = f"{name} (page {item['page']})" if item.get("page") else str(name)
        if label not in sources:
            sources.append(label)
    return "; ".join(sources) or PLACEHOLDER


def _coordinates(field: Any) -> str:
    if not isinstance(field, dict):
        return PLACEHOLDER
    try:
        return f"Easting {float(field['easting']):.0f}, Northing {float(field['northing']):.0f}"
    except (KeyError, TypeError, ValueError):
        # Some runs only give a grid reference
        return str(field["grid_reference"]) if field.get("grid_reference") else PLACEHOLDER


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
        retrieved = document.get("downloaded") is True
        # Only retrieved documents were saved to S3, so only they get a View document link
        s3_object = objects.get(document.get("saved_as")) if retrieved else None
        s3_object = s3_object if isinstance(s3_object, dict) else {}
        priority = document.get("priority")
        rows.append({
            "name": _document_name(document),
            "type": _text(document.get("type")),
            "description": _text(document.get("description")),
            # "must", "maybe" or "skip"
            "priority": str(priority).capitalize() if priority else PLACEHOLDER,
            "priority_reason": _text(document.get("priority_reason")),
            "status": "Retrieved" if retrieved else "Not retrieved",
            # run.json: stage_outputs.document_screening.storage.objects.{saved_as}.bucket and .key
            "bucket": s3_object.get("bucket"),
            "key": s3_object.get("key"),
        })
    return rows


# A category with value 0 doesn't apply to this site; any listed type means a potential trigger
def _irz_consultation_types(answers: Any) -> list[dict[str, str]]:
    return [
        {
            "type": _text(answer.get("category")),
            "irz_text": _text(answer.get("text")),
            "reason": _text(answer.get("reason")),
        }
        for answer in (answers if isinstance(answers, list) else [])
        if isinstance(answer, dict) and answer.get("value") != 0
    ]


def _advice_paragraphs(strategic_solutions: Any) -> list[dict[str, str]]:
    return [
        {"guidance": _text(solution.get("guidance")), "response": _text(solution.get("response_paragraph"))}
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

    case_details = [
        {"label": label, "value": value, "source": source}
        for label, value, source in (
            ("Reference", _value(row["reference"]), _evidence_sources(row["reference"], document_names)),
            ("LPA", _value(row["lpa_name"]), _evidence_sources(row["lpa_name"], document_names)),
            (
                "Date received",
                format_date(_value(row["consultation_date"])),
                _evidence_sources(row["consultation_date"], document_names),
            ),
            (
                "Response deadline",
                format_date(_value(row["response_deadline"])),
                _evidence_sources(row["response_deadline"], document_names),
            ),
            ("Site address", _text(row["site_address"]), LPA_WEBSITE_SOURCE),
            ("Coordinates", _coordinates(row["coordinates"]), _evidence_sources(row["coordinates"], document_names)),
            ("Proposal", _value(row["proposal"]), _evidence_sources(row["proposal"], document_names)),
        )
    ]
    irz_types = _irz_consultation_types(row["spatial_answers"])
    # The first ring of final_output.polygon.polygon is the site boundary
    boundary = row["polygon"][0] if isinstance(row["polygon"], list) and row["polygon"] else None

    return {
        "consultation_id": row["consultation_id"],
        "run_id": row["run_id"],
        "job_id": row["job_id"],
        "case_details": case_details,
        "lpa_website": _safe_url(row["lpa_website"]),
        "documents": _documents(row["documents"], row["storage_objects"]),
        "polygon": _polygon_lat_lon(boundary) if isinstance(boundary, list) else None,
        "irz_consultation_types": irz_types,
        "trigger_detected": bool(irz_types),
        "advice_paragraphs": _advice_paragraphs(row["strategic_solutions"]),
        "irz_link": _safe_url(row["internal_link"]),
        "historical_judgement": JUDGEMENT_LABELS.get(row["historical_judgement"], PLACEHOLDER),
        "system_recommendation": JUDGEMENT_LABELS.get(row["classification"], PLACEHOLDER),
        "confidence": row["confidence"].capitalize() if row["confidence"] else PLACEHOLDER,
        "reason": _text(row["reason"]),
        # Raw run.json stage_outputs.decision values, saved with a review as what the reviewer was shown
        "decision": {"classification": row["classification"], "confidence": row["confidence"]},
    }
