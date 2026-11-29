"""Read-only queries behind the consultation pages

Data sources:
- consultations table: one row per consultation with its latest run.json in run_json (JSONB)
- reviews table: reviewer judgements, each tied to the run_id the reviewer saw
"""

import os
from datetime import datetime
from typing import Any, Optional

import pandas as pd
import streamlit as st

from utilities.rds_utils import create_db_connection, fetch_rows

PLACEHOLDER = "N/A"
# Session state key for the consultation chosen on the list page, read by the detail page
SELECTED_CONSULTATION_KEY = "selected_consultation_id"
# run.json stage_outputs.decision.classification -> label in the list page table
RECOMMENDATION_LABELS = {
    "necessary": "May need NE input",
    "unnecessary": "May NOT need NE input",
}
# The same classification -> wording in the detail page judgement panels
JUDGEMENT_LABELS = {
    "necessary": "This consultation may require input from Natural England",
    "unnecessary": "This consultation may NOT require input from Natural England",
}
# Dates seen in run.json stage_outputs.case_intake consultation_date.value and response_deadline.value
DATE_FORMATS = ("%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y")

# SELECT list for the Consultations for Review table
_CONSULTATION_COLUMNS = """
    -- consultations.consultation_id, copied from run.json top-level "consultation_id" at import
    c.consultation_id,
    -- consultations.run_id, copied from run.json top-level "run_id" at import
    c.run_id,
    -- run.json: stage_outputs.case_intake.lpa_name.value
    c.run_json #>> '{stage_outputs,case_intake,lpa_name,value}' AS lpa_name,
    -- run.json: stage_outputs.case_intake.consultation_date.value
    c.run_json #>> '{stage_outputs,case_intake,consultation_date,value}' AS consultation_date,
    -- run.json: stage_outputs.decision.classification ("necessary" or "unnecessary")
    c.run_json #>> '{stage_outputs,decision,classification}' AS classification,
    -- reviews: rows for this consultation judged against its current run (reviews.run_id = consultations.run_id)
    (
        SELECT count(*) FROM reviews r
        WHERE r.consultation_id = c.consultation_id AND r.run_id = c.run_id
    ) AS review_count
"""


# Settings come from environment variables: the local container or RDS
def connect_to_database() -> Any:
    return create_db_connection(
        host=os.environ["DB_HOST"],
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        port=int(os.environ.get("DB_PORT", "5432")),
    )


def format_date(value: Optional[str]) -> str:
    if not value:
        return PLACEHOLDER
    for date_format in DATE_FORMATS:
        try:
            parsed = datetime.strptime(value.strip(), date_format)
        except ValueError:
            continue
        return f"{parsed.day} {parsed:%B %Y}"
    # Unrecognised formats are shown as stored rather than hidden
    return value


def _format_review_count(count: int) -> str:
    return "1 review" if count == 1 else f"{count} reviews"


# Turns a database row into display values, using N/A where data is missing
def _to_display(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "consultation_id": row["consultation_id"],
        "run_id": row["run_id"],
        "lpa": row["lpa_name"] or PLACEHOLDER,
        "received": format_date(row["consultation_date"]),
        # Not implemented yet; placeholder until processing progress is defined
        "processing": PLACEHOLDER,
        "recommendation": RECOMMENDATION_LABELS.get(row["classification"], PLACEHOLDER),
        "review_status": _format_review_count(row["review_count"]),
    }


# Results are cached for 60 seconds; save_review clears get_consultations_table so new reviews show straight away
@st.cache_data(ttl=60)
def count_consultations() -> int:
    """Number of rows in the consultations table"""
    with connect_to_database() as connection:
        return fetch_rows(connection, "SELECT count(*) AS total FROM consultations")[0]["total"]


@st.cache_data(ttl=60)
def get_consultations_table(page: int, page_size: int) -> pd.DataFrame:
    """One page of the Consultations for Review table, newest consultation ID first"""
    with connect_to_database() as connection:
        # Text ordering works because consultation IDs are numbers of the same length
        rows = fetch_rows(
            connection,
            f"SELECT {_CONSULTATION_COLUMNS} FROM consultations c "
            "ORDER BY c.consultation_id DESC LIMIT %s OFFSET %s",
            (page_size, (page - 1) * page_size),
        )
    table = pd.DataFrame([_to_display(row) for row in rows])
    # These names are the column headings shown on the list page
    return table.rename(columns={
        "consultation_id": "Consultation ID",
        "lpa": "LPA",
        "received": "Received",
        "processing": "Processing",
        "recommendation": "System Recommendation",
        "review_status": "Review Status",
    })
