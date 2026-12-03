import math
from html import escape
from typing import Any

import psycopg
import streamlit as st

from components.auth import USERNAME_KEY, is_admin
from utilities.consultation_queries import (
    CONSULTATION_TABLE_COLUMNS,
    NUMBER_OF_REVIEWS_COLUMN,
    PROCESSING_COLUMN,
    PROCESSING_STAGES,
    PROPOSAL_COLUMN,
    REVIEW_STATUS_COLUMN,
    SELECTED_CONSULTATION_KEY,
    get_consultation_ids,
    get_consultations_table,
)

# Rows per page, matching the design
PAGE_SIZE = 6
# Survives visits to the detail page, so "Back" returns to the same page of the table
PAGE_NUMBER_KEY = "consultations_page_number"
# Relative widths for the seven data columns plus the Action column
COLUMN_WIDTHS = [1.3, 1.4, 1, 3.1, 1.1, 1.5, 0.9, 0.7]
# Longer proposals start clamped to three lines with Show more, so rows stay a similar height
PROPOSAL_CLAMP_LENGTH = 150
# Longer error messages are cut in the hover text so it stays a readable size
PROCESSING_MESSAGE_LENGTH = 300
PROCESSING_KEY = (
    '<div class="govuk-flow-key"><p class="govuk-hint">Processing shows how far each consultation got through '
    "the 4 stages: case intake, document screening, spatial screening and decision. Hover over a stage to see "
    "its name, or over a failed stage to see the error.</p><ul>"
    '<li><span class="govuk-flow__step govuk-flow__step--completed" aria-hidden="true"></span>Completed</li>'
    '<li><span class="govuk-flow__step govuk-flow__step--failed" aria-hidden="true"></span>Failed</li>'
    '<li><span class="govuk-flow__step govuk-flow__step--not-reached" aria-hidden="true"></span>Not reached</li>'
    "</ul></div>"
)
ALL_CONSULTATIONS = "All consultations"


# Button callback: runs before the rerun, so the new page renders straight away
def _go_to_page(page_number: int) -> None:
    st.session_state[PAGE_NUMBER_KEY] = page_number


def _proposal_cell(proposal: str) -> str:
    cell = f'<p class="govuk-table-cell">{escape(proposal)}</p>'
    if len(proposal) <= PROPOSAL_CLAMP_LENGTH:
        return cell
    # CSS lifts the three-line clamp while the details element is open, so expanding needs no rerun
    return (
        f'<div class="govuk-proposal">{cell}<details><summary>'
        '<span class="govuk-proposal__more">Show more</span><span class="govuk-proposal__less">Show less</span>'
        "</summary></details></div>"
    )


def _processing_cell(processing: dict[str, Any]) -> str:
    message = processing["message"]
    if len(message) > PROCESSING_MESSAGE_LENGTH:
        message = message[:PROCESSING_MESSAGE_LENGTH].rstrip() + "…"
    steps, summary = [], []
    for label, state in zip(PROCESSING_STAGES.values(), processing["states"]):
        hover_text = f"{label}: {state}"
        summary.append(hover_text)
        if state == "failed" and message:
            hover_text += f"\n{message}"
        steps.append(
            f'<li class="govuk-flow__step govuk-flow__step--{state.replace(" ", "-")}">'
            f'<span class="govuk-info__text">{escape(hover_text)}</span></li>'
        )
    if message:
        summary.append(f"Error: {message}")
    # Focusable only when there is an error, so keyboard users can open the failed stage's hover text
    focusable = ' tabindex="0"' if message else ""
    return (
        f'<ol class="govuk-flow" role="img" aria-label="{escape(". ".join(summary), quote=True)}"{focusable}>'
        f'{"".join(steps)}</ol><p class="govuk-flow__status">{escape(processing["status"])}</p>'
    )


st.html(
    '<h1 class="govuk-heading-xl">Consultations for review</h1>'
    "<p class=\"govuk-body-lead\">Select a consultation to review the AI Assistant's recommendation "
    "and how it arrived there.</p>"
)

try:
    consultation_ids = get_consultation_ids()
except psycopg.Error:
    st.error("Consultations could not be loaded. Try again, or contact an administrator if it keeps happening.")
    st.stop()
# Empty state when nothing has been imported from S3 yet
if not consultation_ids:
    st.html('<p class="govuk-body">There are no consultations to review yet.</p>')
    st.stop()

# Typing in the dropdown searches the consultation IDs
with st.container(key="consultation_filter"):
    selected = st.selectbox("Filter by consultation ID", [ALL_CONSULTATIONS, *consultation_ids], width=300)
filtered = selected != ALL_CONSULTATIONS

total = 1 if filtered else len(consultation_ids)
page_count = math.ceil(total / PAGE_SIZE)
if filtered:
    # The stored page is left alone, so clearing the filter returns to it
    page_number = 1
else:
    # Clamp the stored page in case consultations were removed since it was saved
    page_number = min(max(st.session_state.get(PAGE_NUMBER_KEY, 1), 1), page_count)
    st.session_state[PAGE_NUMBER_KEY] = page_number
try:
    table = get_consultations_table(
        page_number, PAGE_SIZE, st.session_state[USERNAME_KEY], selected if filtered else None
    )
except psycopg.Error:
    st.error("Consultations could not be loaded. Try again, or contact an administrator if it keeps happening.")
    st.stop()

# Admins see every reviewer's count; other users see whether they have reviewed each consultation
table_columns = [*CONSULTATION_TABLE_COLUMNS, NUMBER_OF_REVIEWS_COLUMN if is_admin() else REVIEW_STATUS_COLUMN]

# GOV.UK-style table built from rows of columns, so each row can hold a Review button
with st.container(key="consultations_table"):
    with st.container(key="consultations_table_header"):
        for column, heading in zip(st.columns(COLUMN_WIDTHS, vertical_alignment="center"), [*table_columns, "Action"]):
            column.html(f'<p class="govuk-table-header">{escape(heading)}</p>')
    for row in table.to_dict("records"):
        columns = st.columns(COLUMN_WIDTHS, vertical_alignment="center")
        for column, heading in zip(columns, table_columns):
            # Values are escaped because they come from model output in run.json
            if heading == PROPOSAL_COLUMN:
                column.html(_proposal_cell(row[heading]))
            elif heading == PROCESSING_COLUMN:
                column.html(_processing_cell(row[heading]))
            else:
                column.html(f'<p class="govuk-table-cell">{escape(str(row[heading]))}</p>')
        consultation_id = row["Consultation ID"]
        # A real hyperlink would reload the app and sign the user out, so navigate within the session
        if columns[-1].button("Review", key=f"govuk_link_review_{consultation_id}", type="tertiary"):
            st.session_state[SELECTED_CONSULTATION_KEY] = consultation_id
            st.switch_page("views/consultation.py", query_params={"consultation_id": consultation_id})

st.html(PROCESSING_KEY)
# Reviews of earlier jobs are kept but not counted here, so a re-import resets a consultation's count and status
if is_admin():
    st.html(
        '<p class="govuk-hint">Number of reviews only counts reviews of each consultation\'s latest job. '
        "The Dashboard shows all reviews.</p>"
    )
else:
    st.html(
        '<p class="govuk-hint">Review status shows Complete once you have reviewed each consultation\'s latest job.</p>'
    )

# "Showing X to Y of N consultations" under the table
first_shown = (page_number - 1) * PAGE_SIZE + 1
last_shown = first_shown + len(table) - 1
summary_column, pagination_column = st.columns([3, 2], vertical_alignment="center")
summary_column.html(
    f'<p class="govuk-body">Showing {first_shown} to {last_shown} of {total} consultations</p>'
)
# Pagination: Previous, up to two page numbers either side of the current page, then Next
if page_count > 1:
    with pagination_column.container(
        key="govuk_pagination", horizontal=True, horizontal_alignment="right", vertical_alignment="center"
    ):
        if page_number > 1:
            st.button("Previous", key="govuk_link_page_previous", type="tertiary",
                      on_click=_go_to_page, args=(page_number - 1,))
        for number in range(max(1, page_number - 2), min(page_count, page_number + 2) + 1):
            if number == page_number:
                st.html(f'<span class="govuk-pagination__current">{number}</span>', width="content")
            else:
                st.button(str(number), key=f"govuk_link_page_{number}", type="tertiary",
                          on_click=_go_to_page, args=(number,))
        if page_number < page_count:
            st.button("Next", key="govuk_link_page_next", type="tertiary",
                      on_click=_go_to_page, args=(page_number + 1,))
