import streamlit as st
from pathlib import Path
from components.auth import require_login
from components.gds_service_toolkit_ui import apply_gds_styles, render_phase_banner, render_caption


st.set_page_config(page_title="Home", layout="wide")
apply_gds_styles()
require_login()
render_phase_banner("Prototype", "This is an AI Triage PoC")
render_caption("Defra, Natural England internal tooling")