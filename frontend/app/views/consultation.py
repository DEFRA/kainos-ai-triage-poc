import random
from html import escape
from typing import Any, Optional
from urllib.parse import urlparse

import folium
import pandas as pd
import psycopg
import streamlit as st
from botocore.exceptions import BotoCoreError, ClientError
from folium.plugins import Draw
from shapely.geometry import Point, Polygon
from streamlit_folium import st_folium

from components.auth import USERNAME_KEY
from utilities.consultation_detail_queries import get_consultation_detail
from utilities.consultation_queries import PLACEHOLDER, SELECTED_CONSULTATION_KEY
from utilities.review_queries import save_review
from utilities.s3_utils import create_presigned_view_url, create_s3_client

# Answers to "Do you agree with the AI Assistant's recommendation?" -> reviews.agree_disagree
AGREE_OPTIONS = {
    "No - the evidence does not support this recommendation": "disagree",
    "Yes - the evidence supports this recommendation": "agree",
}
# Set after a save so the confirmation shows once on the rerun
REVIEW_SAVED_KEY = "review_saved_for"
# Changing the form key gives an empty form after a successful save
REVIEW_FORM_VERSION_KEY = "review_form_version"
# Case details split into the two columns of the design
CASE_DETAILS_LEFT = ("Reference", "LPA", "Date received", "Response deadline", "Site address")
CASE_DETAILS_RIGHT = ("Coordinates", "Proposal")
# GOV.UK red, the same as --gds-error; the map is drawn in an iframe, so the CSS variable can't be used
MOCK_SITE_COLOUR = "#d4351c"
SPATIAL_SCREENING_INTRO = (
    "This stage shows where the site data has been used to screen the site using the IRZ tool. This shows "
    "whether the site has potential to have an impact on a site of special scientific interest (SSSI). It also "
    "checks if the site may impact any Protected Landscape IRZs or could cause the loss of over 20ha of "
    "agricultural land."
)
# Explains the Priority column of both documents tables
PRIORITY_KEY = (
    '<div class="govuk-priority-key"><p><strong>What each priority means</strong></p><ul>'
    "<li><strong>Must</strong>: likely relevant to understanding the proposal, site, assessments, impacts</li>"
    "<li><strong>Maybe</strong>: potentially relevant</li>"
    "<li><strong>Skip</strong>: public comments, neighbour letters, photographs, or other consultee responses</li>"
    "</ul></div>"
)


def _info(text: str) -> str:
    """An (i) icon that shows text on hover or keyboard focus, using CSS only."""
    return (
        f'<span class="govuk-info" tabindex="0" aria-label="{escape(text, quote=True)}">'
        '<span class="govuk-info__icon" aria-hidden="true">i</span>'
        f'<span class="govuk-info__text" role="tooltip">{escape(text)}</span></span>'
    )


def _summary_list(rows: list[dict[str, str]]) -> str:
    return '<dl class="govuk-summary-list govuk-summary-list--case">' + "".join(
        f'<div class="govuk-summary-list__row"><dt>{escape(row["label"])} '
        f'{_info("Source: " + row["source"] + "\nConfidence: " + row["confidence"])}</dt>'
        f'<dd>{escape(row["value"])}</dd></div>'
        for row in rows
    ) + "</dl>"


def _source_line(url: Optional[str]) -> str:
    if not url:
        return f'<p class="govuk-source"><strong>Source:</strong> {PLACEHOLDER}</p>'
    parsed = urlparse(url)
    # Long links (e.g. the IRZ tool with its query string) are shown without the query
    label = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    # st.html keeps target="_blank" and adds rel="noopener noreferrer" itself
    return (
        f'<p class="govuk-source"><strong>Source:</strong> '
        f'<a href="{escape(url, quote=True)}" target="_blank">{escape(label)}</a></p>'
    )


@st.cache_resource
def _s3_client() -> Any:
    # Uses the ECS task role on Fargate, or AWS_PROFILE / default credentials locally
    return create_s3_client()


# Re-signs the document links every 4 minutes so 10-minute links never expire while the page is open
@st.fragment(run_every="4m")
def _documents_table(documents: list[dict[str, Any]]) -> None:
    rows, links_unavailable = [], False
    for document in documents:
        url = None
        if document["bucket"] and document["key"]:
            try:
                url = create_presigned_view_url(_s3_client(), document["bucket"], document["key"])
            except (BotoCoreError, ClientError):
                links_unavailable = True
        rows.append({
            "Document": document["name"],
            "Type": document["type"],
            "Description": document["description"],
            "Priority": document["priority"],
            "Status": document["status"],
            # Empty for documents that weren't retrieved, so they have no View document link
            "View": url,
        })
    st.dataframe(
        pd.DataFrame(rows),
        hide_index=True,
        # Missing values, e.g. no View link, show as N/A rather than Streamlit's "None"
        placeholder=PLACEHOLDER,
        # LinkColumn links open in a new tab, and S3 links don't affect the Streamlit session
        column_config={"View": st.column_config.LinkColumn("View", display_text="View document")},
    )
    if links_unavailable:
        st.html('<p class="govuk-hint">Document links are unavailable because the app could not sign them with AWS credentials.</p>')


def _mock_historical_sites(polygon: list[list[float]], consultation_id: str) -> list[list[float]]:
    """Random [latitude, longitude] points near but outside the site, the same for a consultation on every rerun."""
    site = Polygon(polygon)
    min_latitude, min_longitude, max_latitude, max_longitude = site.bounds
    # Points fall within one site-width of the site boundary
    latitude_margin, longitude_margin = max_latitude - min_latitude, max_longitude - min_longitude
    generator = random.Random(consultation_id)
    site_count = generator.randint(3, 6)
    sites: list[list[float]] = []
    while len(sites) < site_count:
        point = [
            generator.uniform(min_latitude - latitude_margin, max_latitude + latitude_margin),
            generator.uniform(min_longitude - longitude_margin, max_longitude + longitude_margin),
        ]
        if not site.contains(Point(point)):
            sites.append(point)
    return sites


def _site_map(polygon: list[list[float]], consultation_id: str) -> None:
    site_map = folium.Map(tiles="OpenStreetMap", control_scale=True)
    # The Draw plugin's edit and delete buttons only work on layers in this group
    editable_layers = folium.FeatureGroup(control=False).add_to(site_map)
    folium.Polygon(
        polygon, color="#f47738", weight=3, fill=True, fill_color="#ffdd00", fill_opacity=0.5, tooltip="Site boundary"
    ).add_to(editable_layers)
    # Edits stay in the browser: with returned_objects=[] below, nothing is sent back to the app
    Draw(
        feature_group=editable_layers,
        draw_options={"polyline": False, "rectangle": False, "circle": False, "marker": False, "circlemarker": False},
        show_geometry_on_click=False,
    ).add_to(site_map)
    mock_sites = _mock_historical_sites(polygon, consultation_id)
    for point in mock_sites:
        folium.CircleMarker(
            point, radius=6, color=MOCK_SITE_COLOUR, fill=True, fill_color=MOCK_SITE_COLOUR, fill_opacity=1,
            tooltip="Mock historical site",
        ).add_to(site_map)
    # Fit the site and the mock sites, so every red dot is in view
    points = [*polygon, *mock_sites]
    latitudes, longitudes = [point[0] for point in points], [point[1] for point in points]
    site_map.fit_bounds([[min(latitudes), min(longitudes)], [max(latitudes), max(longitudes)]])
    # returned_objects=[] stops map panning and zooming from rerunning the page
    with st.container(key="site_map"):
        st_folium(site_map, height=600, use_container_width=True, returned_objects=[], key=f"site_map_{consultation_id}")
    st.html(
        '<p class="govuk-map-key"><span class="govuk-map-key__dot" aria-hidden="true"></span>'
        "Red dots are mock historical sites, shown for illustration only. They are not real data.</p>"
        '<p class="govuk-hint">You can change the site boundary with the edit buttons on the map. '
        "Your changes are not saved and do not change the screening outcome.</p>"
    )


def _irz_table(rows: list[dict[str, str]]) -> str:
    body = "".join(
        f'<tr><td><strong>{escape(row["type"])}</strong> {_info("Reason: " + row["reason"])}</td>'
        f'<td>{escape(row["irz_text"])}</td></tr>'
        for row in rows
    )
    return (
        '<table class="govuk-table"><thead><tr><th>IRZ consultation (development) type</th><th>IRZ text</th></tr></thead>'
        f'<tbody>{body}</tbody></table>'
    )


def _advice_table(rows: list[dict[str, str]]) -> str:
    # Response paragraphs use newlines between paragraphs
    body = "".join(
        f'<tr><td>{escape(row["guidance"])}</td><td>{escape(row["response"]).replace("\n", "<br>")}</td></tr>'
        for row in rows
    ) or '<tr><td colspan="2">No advice paragraph(s) found</td></tr>'
    return (
        '<table class="govuk-table"><thead><tr><th>Guidance</th><th>Response</th></tr></thead>'
        f'<tbody>{body}</tbody></table>'
    )


def _judgement_panel(caption: str, title: str, details: str = "") -> str:
    return (
        f'<div class="govuk-judgement-panel"><p class="govuk-judgement-panel__caption">{escape(caption)}</p>'
        f'<p class="govuk-judgement-panel__title">{escape(title)}</p>{details}</div>'
    )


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
    st.page_link("views/consultations.py", label="Back to all consultations")

try:
    detail = get_consultation_detail(consultation_id)
except psycopg.Error:
    st.error("This consultation could not be loaded. Try again, or contact an administrator if it keeps happening.")
    st.stop()
# Unknown ID, e.g. an edited URL or a consultation removed from the database
if detail is None:
    st.html(
        '<h1 class="govuk-heading-xl">Consultation not found</h1>'
        f'<p class="govuk-body">There is no consultation with ID {escape(consultation_id)}.</p>'
    )
    st.stop()

st.html(
    f'<h1 class="govuk-heading-xl">Consultation ID: {escape(detail["consultation_id"])}</h1>'
    '<p class="govuk-body">The AI Assistant has reviewed this consultation and extracted the relevant '
    "information to judge whether Natural England input may be needed.</p>"
)

# Case details: values from run.json, with each (i) showing the evidence source and confidence
st.html('<h2 class="govuk-heading-l">Case details</h2>')
details_by_label = {row["label"]: row for row in detail["case_details"]}
left_column, right_column = st.columns(2, gap="large")
left_column.html(_summary_list([details_by_label[label] for label in CASE_DETAILS_LEFT]))
right_column.html(_summary_list([details_by_label[label] for label in CASE_DETAILS_RIGHT]))

# Documents retrieved from the LPA's website: Must documents, then Maybe and Skip ones in a dropdown
st.html(
    '<h2 class="govuk-heading-l">Documents retrieved from the LPA\'s website</h2>'
    '<h3 class="govuk-heading-m">Relevant documents</h3>'
)
if detail["relevant_documents"]:
    _documents_table(detail["relevant_documents"])
else:
    st.html('<p class="govuk-body">No relevant documents found</p>')
with st.expander("Other documents"):
    if detail["other_documents"]:
        _documents_table(detail["other_documents"])
    else:
        st.html('<p class="govuk-body">No other documents found</p>')
st.html(PRIORITY_KEY + _source_line(detail["lpa_website"]))

# Spatial screening: site polygon on a map, then the IRZ consultation types that apply to the site
st.html(
    '<h2 class="govuk-heading-l">Spatial screening</h2>'
    f'<p class="govuk-body">{SPATIAL_SCREENING_INTRO}</p>'
    '<h3 class="govuk-heading-m">Site location</h3>'
)
if detail["polygon"]:
    _site_map(detail["polygon"], detail["consultation_id"])
else:
    st.html(f'<p class="govuk-body">Site boundary: {PLACEHOLDER}</p>')
# Each IRZ consultation type in the table is a trigger the site hits
st.html(
    '<h3 class="govuk-heading-m">Screening outcome</h3>'
    + (
        _irz_table(detail["irz_consultation_types"])
        if detail["trigger_detected"] else
        '<p class="govuk-body">No triggers hit</p>'
    )
)
with st.expander("Advice paragraph(s)"):
    st.html(_advice_table(detail["advice_paragraphs"]))
st.html(_source_line(detail["irz_link"]))

# Add your judgement: show the AI Assistant's recommendation, then save the reviewer's answer to the reviews table
st.html(
    '<h2 class="govuk-heading-l">Add your judgement</h2>'
    '<p class="govuk-body">Now you have seen the information, give your judgement on whether the AI Assistant '
    "recommendation is accurate.</p>"
    + _judgement_panel(
        "AI Assistant recommendation",
        detail["system_recommendation"],
        f'<p class="govuk-body"><strong>Confidence:</strong> {escape(detail["confidence"])}</p>'
        f'<p class="govuk-body"><strong>Reason:</strong> {escape(detail["reason"])}</p>',
    )
)

form_version = st.session_state.get(REVIEW_FORM_VERSION_KEY, 0)
with st.form(f"review_form_{form_version}", border=False):
    agreement = st.radio("Do you agree with the AI Assistant's recommendation?", list(AGREE_OPTIONS), index=None)
    reason_column, submit_column = st.columns([5, 1], vertical_alignment="bottom")
    review_text = reason_column.text_area("Reason: what did you base this on?", placeholder="Add details here", height=80)
    submitted = submit_column.form_submit_button("Submit review", type="primary", width="stretch")

if submitted:
    errors = []
    if agreement is None:
        errors.append("Select whether you agree with the AI Assistant's recommendation")
    if not (review_text or "").strip():
        errors.append("Enter what you based your answer on")
    if errors:
        # GOV.UK error summary
        st.html(
            '<div class="govuk-error-summary" role="alert"><h2>There is a problem</h2><ul>'
            + "".join(f"<li>{escape(error)}</li>" for error in errors)
            + "</ul></div>"
        )
    else:
        try:
            save_review(
                # The signed-in user, never a form value
                username=st.session_state[USERNAME_KEY],
                consultation_id=detail["consultation_id"],
                # The run the reviewer was shown, so the review stays tied to it after a re-import
                run_id=detail["run_id"],
                job_id=detail["job_id"],
                # Kept on the review, as a re-import replaces this run's run.json
                system_recommendation=detail["decision"]["classification"],
                system_confidence=detail["decision"]["confidence"],
                agree_disagree=AGREE_OPTIONS[agreement],
                review=review_text.strip(),
            )
        except psycopg.Error:
            st.error("Your review could not be saved. Try again, or contact an administrator if it keeps happening.")
        else:
            st.session_state[REVIEW_SAVED_KEY] = detail["consultation_id"]
            st.session_state[REVIEW_FORM_VERSION_KEY] = form_version + 1
            st.rerun()

# Shown once, below the review form, on the rerun after a successful save
if st.session_state.pop(REVIEW_SAVED_KEY, None) == detail["consultation_id"]:
    st.success("Your review has been saved.")
