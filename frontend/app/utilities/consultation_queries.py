"""Read-only queries behind the consultation pages.

Data sources:
- consultations table: one row per consultation with its latest run.json in run_json (JSONB).
- reviews table: reviewer judgements, each tied to the run the reviewer saw.
"""

from datetime import datetime
from typing import Any, Optional

import pandas as pd
import streamlit as st

from utilities.rds_utils import connect_to_database, fetch_rows

PLACEHOLDER = "N/A"
# Model output sometimes gives a missing value as text instead of JSON null
MISSING_TEXT = {"", "null", "none"}
# Session state key for the consultation chosen on the list page, read by the detail page
SELECTED_CONSULTATION_KEY = "selected_consultation_id"
# Proposals can be a paragraph, so the list page renders this column differently
PROPOSAL_COLUMN = "Proposal"
# Drawn on the list page as a flow of the processing stages
PROCESSING_COLUMN = "Processing"
# Consultations for review table headings every user sees, in display order
CONSULTATION_TABLE_COLUMNS = [
    "Consultation ID",
    "LPA",
    "Date received",
    PROPOSAL_COLUMN,
    PROCESSING_COLUMN,
    "AI Assistant recommendation",
]
# run.json errors[].stage -> label, in the order the pipeline runs the stages
PROCESSING_STAGES = {
    "case_intake": "Case intake",
    "document_screening": "Document screening",
    "spatial_screening": "Spatial screening",
    "decision": "Decision",
}
# Last column: admins see how many reviews each consultation has, other users whether they have reviewed it
NUMBER_OF_REVIEWS_COLUMN = "Number of reviews"
REVIEW_STATUS_COLUMN = "Review status"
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

# SELECT list for the consultations for review table
_CONSULTATION_COLUMNS = """
    -- consultations.consultation_id, copied from run.json top-level "consultation_id" at import
    c.consultation_id,
    -- run.json: stage_outputs.case_intake.lpa_name.value
    c.run_json #>> '{stage_outputs,case_intake,lpa_name,value}' AS lpa_name,
    -- run.json: stage_outputs.case_intake.consultation_date.value
    c.run_json #>> '{stage_outputs,case_intake,consultation_date,value}' AS consultation_date,
    -- run.json: stage_outputs.case_intake.proposal_description.value, or proposal_summary.value in older runs
    -- (the same field as Proposal in the detail page's Case details)
    coalesce(
        c.run_json #> '{stage_outputs,case_intake,proposal_description}',
        c.run_json #> '{stage_outputs,case_intake,proposal_summary}'
    ) #>> '{value}' AS proposal,
    -- run.json: errors[0].stage and errors[0].message; the pipeline stops at its first error
    c.run_json #>> '{errors,0,stage}' AS error_stage,
    c.run_json #>> '{errors,0,message}' AS error_message,
    -- run.json: stage_outputs.decision.classification ("necessary" or "unnecessary")
    c.run_json #>> '{stage_outputs,decision,classification}' AS classification,
    -- reviews: rows for this consultation judged against its current run (reviews.run_id = consultations.run_id)
    (
        SELECT count(*) FROM reviews r
        WHERE r.consultation_id = c.consultation_id AND r.run_id = c.run_id
    ) AS review_count,
    -- reviews: whether the signed-in user (the username parameter) has reviewed this consultation's current run
    EXISTS (
        SELECT 1 FROM reviews r
        WHERE r.consultation_id = c.consultation_id AND r.run_id = c.run_id AND r.username = %s
    ) AS reviewed_by_user
"""


def display_text(value: Any) -> str:
    """The value as text, or N/A if it is missing, empty or written as "null" or "None"."""
    text = "" if value is None else str(value).strip()
    return PLACEHOLDER if text.lower() in MISSING_TEXT else text


def format_confidence(value: Any) -> str:
    text = display_text(value)
    return text if text == PLACEHOLDER else text.capitalize()


def format_date(value: Optional[str]) -> str:
    text = display_text(value)
    for date_format in DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, date_format)
        except ValueError:
            continue
        return f"{parsed.day} {parsed:%B %Y}"
    # Unrecognised formats are shown as stored rather than hidden
    return text


def _format_review_count(count: int) -> str:
    return "1 review" if count == 1 else f"{count} reviews"


def _processing(error_stage: Optional[str], error_message: Optional[str]) -> dict[str, Any]:
    """Each stage's state ("completed", "failed" or "not reached"), a short status and the error message."""
    stages = list(PROCESSING_STAGES)
    if error_stage is None and error_message is None:
        states, status = ["completed"] * len(stages), "Complete"
    elif error_stage in PROCESSING_STAGES:
        failed = stages.index(error_stage)
        states = ["completed"] * failed + ["failed"] + ["not reached"] * (len(stages) - failed - 1)
        status = f"Failed at {PROCESSING_STAGES[error_stage].lower()}"
    else:
        # e.g. "configuration", which fails before case intake starts
        states, status = ["not reached"] * len(stages), "Failed before case intake"
    return {"states": states, "status": status, "message": (error_message or "").strip()}


# Turns a database row into a table row keyed by heading, using N/A where data is missing
def _to_display(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "Consultation ID": row["consultation_id"],
        "LPA": display_text(row["lpa_name"]),
        "Date received": format_date(row["consultation_date"]),
        PROPOSAL_COLUMN: display_text(row["proposal"]),
        PROCESSING_COLUMN: _processing(row["error_stage"], row["error_message"]),
        "AI Assistant recommendation": RECOMMENDATION_LABELS.get(row["classification"], PLACEHOLDER),
        NUMBER_OF_REVIEWS_COLUMN: _format_review_count(row["review_count"]),
        REVIEW_STATUS_COLUMN: "Complete" if row["reviewed_by_user"] else "Not reviewed",
    }


# Results are cached for 60 seconds; save_review clears get_consultations_table so new reviews show straight away
@st.cache_data(ttl=60)
def get_consultation_ids() -> list[str]:
    """Every consultation ID, newest first, for the consultation ID filter and the table's row count."""
    with connect_to_database() as connection:
        # Text ordering works because consultation IDs are numbers of the same length
        rows = fetch_rows(connection, "SELECT consultation_id FROM consultations ORDER BY consultation_id DESC")
    return [row["consultation_id"] for row in rows]


@st.cache_data(ttl=60)
def get_consultations_table(
    page: int, page_size: int, username: str, consultation_id: Optional[str] = None
) -> pd.DataFrame:
    """One page of the consultations for review table, newest consultation ID first, or just consultation_id's row."""
    with connect_to_database() as connection:
        rows = fetch_rows(
            connection,
            f"SELECT {_CONSULTATION_COLUMNS} FROM consultations c "
            # No consultation_id keeps every consultation
            "WHERE %s::text IS NULL OR c.consultation_id = %s "
            "ORDER BY c.consultation_id DESC LIMIT %s OFFSET %s",
            (username, consultation_id, consultation_id, page_size, (page - 1) * page_size),
        )
    return pd.DataFrame(
        [_to_display(row) for row in rows],
        columns=[*CONSULTATION_TABLE_COLUMNS, NUMBER_OF_REVIEWS_COLUMN, REVIEW_STATUS_COLUMN],
    )
