"""Read-only queries and data shaping for the consultation detail page.

All fields come from consultations.run_json (the run.json imported from S3) unless stated otherwise.
"""

from typing import Any, Optional
from urllib.parse import urlparse

import streamlit as st
from pyproj import Transformer

from utilities.consultation_queries import JUDGEMENT_LABELS, PLACEHOLDER, format_date
from utilities.rds_utils import connect_to_database, fetch_rows

# run.json stage_outputs.document_screening.document_findings.scale_and_type_of_development keys
# -> IRZ consultation type names ("all_consultations" is deliberately excluded)
IRZ_CONSULTATION_TYPES = {
    "infrastructure": "Infrastructure",
    "wind_solar": "Wind or Solar",
    "minerals_oil_gas": "MinOilGas",
    "rural_non_residential": "Rural Non Residential",
    "residential": "Residential",
    "rural_residential": "Rural Residential",
    "air_pollution": "Air Pollution",
    "combustion": "Combustion",
    "waste": "Waste",
    "compost": "Compost",
    "discharge": "Discharge",
    "water_supply": "Water Supply",
}
# Values the model uses to mean "nothing found", so they don't count as an IRZ consultation type
_EMPTY_VALUES = {"", "none", "null", "n/a", "not_stated", "not stated"}

# Site polygons are British National Grid (EPSG:27700); folium needs WGS84 latitude/longitude
_BNG_TO_WGS84 = Transformer.from_crs("EPSG:27700", "EPSG:4326", always_xy=True)

_DETAIL_QUERY = """
SELECT
    -- consultations.consultation_id and run_id, copied from run.json top-level "consultation_id" and "run_id"
    c.consultation_id,
    c.run_id,
    -- consultations.job_id: the S3 job folder the run was imported from
    c.job_id,
    -- run.json: stage_outputs.case_intake.lpa_reference_id (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,lpa_reference_id}' AS reference,
    -- run.json: stage_outputs.case_intake.lpa_name (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,lpa_name}' AS lpa_name,
    -- run.json: stage_outputs.case_intake.consultation_date (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,consultation_date}' AS consultation_date,
    -- run.json: stage_outputs.case_intake.response_deadline (value, evidence)
    c.run_json #> '{stage_outputs,case_intake,response_deadline}' AS response_deadline,
    -- run.json: stage_outputs.document_screening.document_findings.location.site_address (value, evidence)
    c.run_json #> '{stage_outputs,document_screening,document_findings,location,site_address}' AS site_address,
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
    -- run.json: stage_outputs.document_screening.sources[] (id, saved_as, s3.bucket, s3.key)
    c.run_json #> '{stage_outputs,document_screening,sources}' AS sources,
    -- run.json: stage_outputs.document_screening.document_findings.scale_and_type_of_development
    c.run_json #> '{stage_outputs,document_screening,document_findings,scale_and_type_of_development}'
        AS scale_and_type_of_development,
    -- run.json: stage_outputs.spatial_screening.polygon ([easting, northing] pairs)
    c.run_json #> '{stage_outputs,spatial_screening,polygon}' AS polygon,
    -- run.json: stage_outputs.spatial_screening.internal_link
    c.run_json #>> '{stage_outputs,spatial_screening,internal_link}' AS internal_link,
    -- run.json: stage_outputs.decision.classification ("necessary" or "unnecessary")
    c.run_json #>> '{stage_outputs,decision,classification}' AS classification,
    -- run.json: stage_outputs.decision.confidence
    c.run_json #>> '{stage_outputs,decision,confidence}' AS confidence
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
    value = field.get("value") if isinstance(field, dict) else None
    return str(value).strip() if value not in (None, "") else PLACEHOLDER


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
    if field.get("grid_reference"):
        return str(field["grid_reference"])
    try:
        return f"Easting {float(field['easting']):.0f}, Northing {float(field['northing']):.0f}"
    except (KeyError, TypeError, ValueError):
        return PLACEHOLDER


def _documents(sources: Any) -> list[dict[str, Any]]:
    documents = []
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict) or not source.get("saved_as"):
            continue
        s3_location = source.get("s3") if isinstance(source.get("s3"), dict) else {}
        bucket, key = s3_location.get("bucket"), s3_location.get("key")
        documents.append({
            # run.json: stage_outputs.document_screening.sources[].saved_as
            "name": source["saved_as"],
            # Not in run.json yet
            "description": PLACEHOLDER,
            # Inferred: the document was saved to S3, so it was retrieved from the LPA website
            "status": "Retrieved" if bucket and key else PLACEHOLDER,
            # run.json: stage_outputs.document_screening.sources[].s3.bucket and .key
            "bucket": bucket,
            "key": key,
        })
    return documents


# A consultation type is listed when the model found something for it; any listed type means a potential trigger
def _irz_consultation_types(scale_and_type: Any) -> list[dict[str, str]]:
    rows = []
    for key, label in IRZ_CONSULTATION_TYPES.items():
        field = scale_and_type.get(key) if isinstance(scale_and_type, dict) else None
        if not isinstance(field, dict) or field.get("status") == "not_stated":
            continue
        if str(field.get("value") or "").strip().lower() in _EMPTY_VALUES:
            continue
        rows.append({
            "type": label,
            # Not available yet; placeholders until IRZ text, human review and reasons are wired up
            "irz_text": PLACEHOLDER,
            "human_review_required": PLACEHOLDER,
            "reason": PLACEHOLDER,
        })
    return rows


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
    documents = _documents(row["sources"])
    # Maps document_findings evidence document_id -> the saved document filename
    document_names = {
        str(source.get("id")): source.get("saved_as")
        for source in row["sources"] if isinstance(source, dict) and source.get("saved_as")
    } if isinstance(row["sources"], list) else {}

    case_details = [
        {"label": label, "value": value, "source": _evidence_sources(field, document_names)}
        for label, value, field in (
            ("Reference", _value(row["reference"]), row["reference"]),
            ("LPA", _value(row["lpa_name"]), row["lpa_name"]),
            ("Date received", format_date(_value(row["consultation_date"])), row["consultation_date"]),
            ("Response deadline", format_date(_value(row["response_deadline"])), row["response_deadline"]),
            ("Site address", _value(row["site_address"]), row["site_address"]),
            ("Coordinates", _coordinates(row["coordinates"]), row["coordinates"]),
            ("Proposal", _value(row["proposal"]), row["proposal"]),
        )
    ]
    irz_types = _irz_consultation_types(row["scale_and_type_of_development"])

    return {
        "consultation_id": row["consultation_id"],
        "run_id": row["run_id"],
        "job_id": row["job_id"],
        "case_details": case_details,
        "lpa_website": _safe_url(row["lpa_website"]),
        "documents": documents,
        "polygon": _polygon_lat_lon(row["polygon"]) if isinstance(row["polygon"], list) else None,
        "irz_consultation_types": irz_types,
        "trigger_detected": bool(irz_types),
        "irz_link": _safe_url(row["internal_link"]),
        # Not available yet; there is no stored historical judgement
        "historical_judgement": PLACEHOLDER,
        "system_recommendation": JUDGEMENT_LABELS.get(row["classification"], PLACEHOLDER),
        "confidence": row["confidence"].capitalize() if row["confidence"] else PLACEHOLDER,
        # run.json decision has no single reason field (only a checklist)
        "reason": PLACEHOLDER,
        # Raw run.json stage_outputs.decision values, saved with a review as what the reviewer was shown
        "decision": {"classification": row["classification"], "confidence": row["confidence"]},
    }
