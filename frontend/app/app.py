from html import escape

import streamlit as st

from components.auth import USERNAME_KEY, is_admin, require_login
from components.gds_service_toolkit_ui import SERVICE_NAME, apply_gds_styles


st.set_page_config(page_title=SERVICE_NAME, layout="wide")
apply_gds_styles()

# Page registry: st.navigation routes every page in views/
consultations_page = st.Page("views/consultations.py", title="Consultations", url_path="consultations", default=True)
# Hidden from the menu: reached only by choosing a consultation on the list page
consultation_page = st.Page("views/consultation.py", title="Consultation", url_path="consultation", visibility="hidden")
dashboard_page = st.Page("views/dashboard.py", title="Dashboard", url_path="dashboard")
# Only admins get the Dashboard; for anyone else it isn't registered, so its URL can't open it either
show_dashboard = is_admin()
# Called before sign-in so a refreshed detail URL keeps its page and consultation_id through sign-in
current_page = st.navigation(
    [consultations_page, consultation_page, *([dashboard_page] if show_dashboard else [])], position="hidden"
)

# Shows the sign-in page and stops here until the user is authenticated
require_login()

# Service header and tab bar, shown above every signed-in page
st.html(f'<div class="service-header">{SERVICE_NAME}</div>')
tabs_column, account_column = st.columns([3, 1], vertical_alignment="bottom")
# Container keys become st-key-* CSS classes that gds_streamlit.css styles
with tabs_column, st.container(key="service_navigation", horizontal=True):
    # The hidden detail page keeps the Consultations tab highlighted
    tabs = [(consultations_page, (consultations_page, consultation_page))]
    if show_dashboard:
        tabs.append((dashboard_page, (dashboard_page,)))
    for tab, section_pages in tabs:
        state = "active" if current_page.url_path in {page.url_path for page in section_pages} else "link"
        with st.container(key=f"service_nav_{state}_{tab.url_path}", width="content"):
            st.page_link(tab, label=tab.title)
with account_column, st.container(key="service_account", horizontal=True, horizontal_alignment="right"):
    st.html(f'<p class="service-account-name">Signed in as {escape(st.session_state[USERNAME_KEY])}</p>', width="content")
    if st.button("Sign out", key="govuk_link_sign_out", type="tertiary"):
        # Clearing session state signs the user out and resets page and selection state
        st.session_state.clear()
        st.rerun()

# Render the selected page below the header
current_page.run()