from pathlib import Path
from typing import Optional

import streamlit as st

# Shown in the service header, the sign-in header and the browser tab
SERVICE_NAME = "AI Assistant for Planning Consultation Triage (PoC)"


def _load_stylesheet(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"GDS stylesheet not found: {path}")
    return path.read_text(encoding="utf-8")


def apply_gds_styles(css_path: Optional[Path] = None) -> None:
    """Inject GOV.UK-inspired style overrides for Streamlit widgets."""
    stylesheet_path = css_path or Path(__file__).parent.parent / "styles" / "gds_streamlit.css"
    css = _load_stylesheet(stylesheet_path)
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)
