import psycopg
import streamlit as st

from utilities.review_queries import (
    HUMAN_AGREES_COLUMN,
    HUMAN_AGREES_LABELS,
    REVIEW_COMPARISON_COLUMNS,
    get_review_comparison,
)

ALL_CONSULTATIONS = "All consultations"
# GOV.UK green and red tag colours, the same values as the --gds-*-tint and --gds-*-dark CSS variables
HUMAN_AGREES_STYLES = {
    HUMAN_AGREES_LABELS["agree"]: "color: #005a30; background-color: #cce2d8",
    HUMAN_AGREES_LABELS["disagree"]: "color: #942514; background-color: #f4cdc6",
}

st.html(
    '<h1 class="govuk-heading-xl">Review comparison</h1>'
    "<p class=\"govuk-body\">This page shows how much the AI Assistant's recommendation has differed from the "
    "human judgement.</p>"
)

# Read on every page load, filter change and Refresh, so reviews saved since show straight away
try:
    reviews = get_review_comparison()
except psycopg.Error:
    st.error("Reviews could not be loaded. Try again, or contact an administrator if it keeps happening.")
    st.stop()

with st.container(key="review_toolbar", horizontal=True, vertical_alignment="bottom"):
    selected = ALL_CONSULTATIONS
    if not reviews.empty:
        consultation_ids = reviews["Consultation ID"].drop_duplicates().tolist()
        selected = st.selectbox("Filter by consultation ID", [ALL_CONSULTATIONS, *consultation_ids], width=300)
    # A browser reload would sign the user out, so this reruns the page to read the reviews table again
    st.button("Refresh", key="refresh_reviews")

if reviews.empty:
    st.html('<p class="govuk-body">There are no reviews yet.</p>')
    st.stop()

table = reviews if selected == ALL_CONSULTATIONS else reviews[reviews["Consultation ID"] == selected]
st.dataframe(
    # st.dataframe draws on a canvas, so cell colours come from a pandas Styler rather than CSS
    table.style.map(lambda value: HUMAN_AGREES_STYLES.get(value, ""), subset=[HUMAN_AGREES_COLUMN]),
    hide_index=True,
    # Every column except Consultation ID is centred, as in the design
    column_config={
        column: st.column_config.TextColumn(column, alignment="center") for column in REVIEW_COMPARISON_COLUMNS[1:]
    },
)
