from html import escape

import streamlit as st
from utilities.consultation_queries import get_consultation

SELECTED_CONSULTATION_KEY = "selected_consultation_id"

# The URL wins so a refresh or a pasted link shows the consultation it names
consultation_id = st.query_params.get("consultation_id") or st.session_state.get(SELECTED_CONSULTATION_KEY)
# No consultation chosen (e.g. a new session opened at /consultation), so return to the list
if not consultation_id:
    st.switch_page("views/consultations.py")

# Keep session state and the URL in sync for refreshes and later visits
st.session_state[SELECTED_CONSULTATION_KEY] = consultation_id
st.query_params["consultation_id"] = consultation_id

# GOV.UK back link; the list page restores its page number from session state
with st.container(key="govuk_back_link"):
    st.page_link("views/consultations.py", label="Back")

consultation = get_consultation(consultation_id)
# Unknown ID, e.g. an edited URL or a consultation removed from the database
if consultation is None:
    st.html(
        '<h1 class="govuk-heading-xl">Consultation not found</h1>'
        f'<p class="govuk-body">There is no consultation with ID {escape(consultation_id)}.</p>'
    )
    st.stop()

# Placeholder summary until the full detail design (ui_2) is built
summary_rows = (
    ("LPA", consultation["lpa"]),
    ("Date received", consultation["received"]),
    ("System recommendation", consultation["recommendation"]),
    ("Review status", consultation["review_status"]),
)
st.html(
    f'<h1 class="govuk-heading-xl">{escape(consultation["consultation_id"])}</h1>'
    '<p class="govuk-body-lead">The system has reviewed this consultation and extracted the relevant '
    "information to judge whether Natural England input may be needed.</p>"
    '<dl class="govuk-summary-list">'
    + "".join(
        f'<div class="govuk-summary-list__row"><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>'
        for label, value in summary_rows
    )
    + "</dl>"
)
