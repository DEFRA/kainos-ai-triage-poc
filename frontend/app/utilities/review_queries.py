"""Reads and writes for the reviews table."""

from datetime import datetime
from typing import Optional

import pandas as pd

from utilities.consultation_queries import (
    PLACEHOLDER,
    RECOMMENDATION_LABELS,
    format_confidence,
    get_consultations_table,
)
from utilities.rds_utils import connect_to_database, fetch_rows, insert_review

# Phrased as a question so it reads as the reviewer's answer about the AI Assistant recommendation
HUMAN_AGREES_COLUMN = "Human agrees with AI Assistant?"
# Review Comparison table headings, in display order
REVIEW_COMPARISON_COLUMNS = [
    "Consultation ID",
    "Historical judgement",
    "AI Assistant recommendation",
    "AI Assistant confidence",
    HUMAN_AGREES_COLUMN,
    "Job reviewed",
]
# reviews.agree_disagree -> answer in the Human agrees with AI Assistant? column
HUMAN_AGREES_LABELS = {"agree": "Yes", "disagree": "No"}
# Job folders in S3 are named after the time the job ran, e.g. 20261127-121704
JOB_ID_FORMAT = "%Y%m%d-%H%M%S"

_REVIEW_COMPARISON_QUERY = """
SELECT
    -- reviews.consultation_id
    r.consultation_id,
    -- consultations.historical_judgement: from the S3 label folder the run.json was imported from
    c.historical_judgement,
    -- reviews.system_recommendation: the run.json stage_outputs.decision.classification the reviewer was shown
    r.system_recommendation,
    -- reviews.system_confidence: the run.json stage_outputs.decision.confidence the reviewer was shown
    r.system_confidence,
    -- reviews.agree_disagree ('agree' or 'disagree')
    r.agree_disagree,
    -- reviews.job_id: the S3 job folder of the run the reviewer judged
    r.job_id,
    -- TRUE while the judged run is still the consultation's stored run, i.e. its latest
    r.run_id = c.run_id AS latest_run
FROM reviews r
LEFT JOIN consultations c ON c.consultation_id = r.consultation_id
ORDER BY r.consultation_id DESC, r.created_at DESC
"""


def _job_label(job_id: Optional[str], latest_run: Optional[bool]) -> str:
    if not job_id:
        return PLACEHOLDER
    try:
        started = datetime.strptime(job_id, JOB_ID_FORMAT)
        # GOV.UK date and time style, e.g. 27 November 2026 at 12:17pm
        label = f"{started.day} {started:%B %Y} at {started.hour % 12 or 12}:{started:%M}{'am' if started.hour < 12 else 'pm'}"
    except ValueError:
        # Shown as stored if a job folder isn't named as a timestamp
        label = job_id
    return f"{label} (latest)" if latest_run else label


def get_review_comparison() -> pd.DataFrame:
    """One row per review, newest consultation first: the recommendation the reviewer saw and whether they agreed."""
    # Not cached, so every page load and refresh shows the latest reviews
    with connect_to_database() as connection:
        rows = fetch_rows(connection, _REVIEW_COMPARISON_QUERY)
    return pd.DataFrame(
        [
            {
                "Consultation ID": row["consultation_id"],
                "Historical judgement": RECOMMENDATION_LABELS.get(row["historical_judgement"], PLACEHOLDER),
                # Saved with the review, so a re-import can't change them; N/A if the run had no decision
                "AI Assistant recommendation": RECOMMENDATION_LABELS.get(row["system_recommendation"], PLACEHOLDER),
                "AI Assistant confidence": format_confidence(row["system_confidence"]),
                HUMAN_AGREES_COLUMN: HUMAN_AGREES_LABELS.get(row["agree_disagree"], PLACEHOLDER),
                "Job reviewed": _job_label(row["job_id"], row["latest_run"]),
            }
            for row in rows
        ],
        columns=REVIEW_COMPARISON_COLUMNS,
    )


def save_review(
    *,
    username: str,
    consultation_id: str,
    run_id: str,
    job_id: str,
    system_recommendation: Optional[str],
    system_confidence: Optional[str],
    agree_disagree: str,
    review: str,
) -> int:
    """Save one review to the reviews table and return its ID."""
    # Commits when the with block ends, or rolls back if the insert fails
    with connect_to_database() as connection:
        review_id = insert_review(
            connection,
            table_name="reviews",
            username=username,
            consultation_id=consultation_id,
            run_id=run_id,
            job_id=job_id,
            system_recommendation=system_recommendation,
            system_confidence=system_confidence,
            agree_disagree=agree_disagree,
            review=review,
        )
    # Review counts are cached, so clear them for the new review to show straight away
    get_consultations_table.clear()
    return review_id
