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
# Session state key for the consultation chosen on the list page, read by the detail page
SELECTED_CONSULTATION_KEY = "selected_consultation_id"
# Consultations for review table headings every user sees, in display order
CONSULTATION_TABLE_COLUMNS = ["Consultation ID", "LPA", "Received", "Processing", "AI Assistant recommendation"]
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


# Turns a database row into a table row keyed by heading, using N/A where data is missing
def _to_display(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "Consultation ID": row["consultation_id"],
        "LPA": row["lpa_name"] or PLACEHOLDER,
        "Received": format_date(row["consultation_date"]),
        # Not implemented yet; placeholder until processing progress is defined
        "Processing": PLACEHOLDER,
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
