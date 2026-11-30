import math
from html import escape

import psycopg
import streamlit as st

from utilities.consultation_queries import (
    CONSULTATION_TABLE_COLUMNS,
    SELECTED_CONSULTATION_KEY,
    count_consultations,
    get_consultations_table,
)

# Rows per page, matching the design
PAGE_SIZE = 6
# Survives visits to the detail page, so "Back" returns to the same page of the table
PAGE_NUMBER_KEY = "consultations_page_number"
# Relative widths for the six data columns plus the Action column
COLUMN_WIDTHS = [1.3, 2.4, 1.6, 1, 2, 1.3, 0.8]


# Button callback: runs before the rerun, so the new page renders straight away
def _go_to_page(page_number: int) -> None:
    st.session_state[PAGE_NUMBER_KEY] = page_number


st.html(
    '<h1 class="govuk-heading-xl">Consultations for review</h1>'
    "<p class=\"govuk-body-lead\">Select a consultation to review the system's recommendation "
    "and how it arrived there.</p>"
)

try:
    total = count_consultations()
except psycopg.Error:
    st.error("Consultations could not be loaded. Try again, or contact an administrator if it keeps happening.")
    st.stop()
# Empty state when nothing has been imported from S3 yet
if total == 0:
    st.html('<p class="govuk-body">There are no consultations to review yet.</p>')
    st.stop()

page_count = math.ceil(total / PAGE_SIZE)
# Clamp the stored page in case consultations were removed since it was saved
page_number = min(max(st.session_state.get(PAGE_NUMBER_KEY, 1), 1), page_count)
st.session_state[PAGE_NUMBER_KEY] = page_number
try:
    table = get_consultations_table(page_number, PAGE_SIZE)
except psycopg.Error:
    st.error("Consultations could not be loaded. Try again, or contact an administrator if it keeps happening.")
    st.stop()

# GOV.UK-style table built from rows of columns, so each row can hold a Review button
with st.container(key="consultations_table"):
    with st.container(key="consultations_table_header"):
        for column, heading in zip(st.columns(COLUMN_WIDTHS, vertical_alignment="center"), [*CONSULTATION_TABLE_COLUMNS, "Action"]):
            column.html(f'<p class="govuk-table-header">{escape(heading)}</p>')
    for row in table.to_dict("records"):
        columns = st.columns(COLUMN_WIDTHS, vertical_alignment="center")
        for column, heading in zip(columns, CONSULTATION_TABLE_COLUMNS):
            # Values are escaped because they come from model output in run.json
            column.html(f'<p class="govuk-table-cell">{escape(str(row[heading]))}</p>')
        consultation_id = row["Consultation ID"]
        # A real hyperlink would reload the app and sign the user out, so navigate within the session
        if columns[-1].button("Review", key=f"govuk_link_review_{consultation_id}", type="tertiary"):
            st.session_state[SELECTED_CONSULTATION_KEY] = consultation_id
            st.switch_page("views/consultation.py", query_params={"consultation_id": consultation_id})

# Reviews of earlier jobs are kept but not counted here, so a re-import resets a consultation's count
st.html(
    '<p class="govuk-hint">Review status only counts reviews of each consultation\'s latest job. '
    "The Dashboard shows all reviews.</p>"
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
