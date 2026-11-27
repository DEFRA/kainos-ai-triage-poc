from __future__ import annotations

from html import escape
from pathlib import Path
import streamlit as st


def _load_stylesheet(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"GDS stylesheet not found: {path}")
    return path.read_text(encoding="utf-8")


def apply_gds_styles(css_path: Path | None = None) -> None:
    """Inject GOV.UK-inspired style overrides for Streamlit widgets."""
    stylesheet_path = css_path or Path(__file__).parent.parent / "styles" / "gds_streamlit.css"
    css = _load_stylesheet(stylesheet_path)
    st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)
