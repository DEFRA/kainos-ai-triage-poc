"""Writes to the reviews table"""

from utilities.consultation_queries import connect_to_database, get_consultations_table
from utilities.rds_utils import insert_review


def save_review(*, username: str, consultation_id: str, run_id: str, agree_disagree: str, review: str) -> int:
    """Save one review to the reviews table and return its ID"""
    # Commits when the with block ends, or rolls back if the insert fails
    with connect_to_database() as connection:
        review_id = insert_review(
            connection,
            table_name="reviews",
            username=username,
            consultation_id=consultation_id,
            run_id=run_id,
            agree_disagree=agree_disagree,
            review=review,
        )
    # Review counts are cached, so clear them for the new review to show straight away
    get_consultations_table.clear()
    return review_id
