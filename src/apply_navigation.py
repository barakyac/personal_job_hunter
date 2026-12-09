"""Jumps from a job card (e.g. on Matching Jobs) into the Apply tab with that
job's description pre-loaded, so the Application Assistant there already has
the posting to tailor the working resume against. Kept separate from the
views that render those cards so their own save/apply/dismiss status-
transition logic doesn't have to know anything about the Apply tab."""

import streamlit as st

from src import apply_view, layout


def render_apply_button(record: dict, key: str) -> None:
    """Button that switches to the Apply tab and loads `record`'s job
    description there. `key` must be unique to the card it's rendered on
    (see matches_view._row_key)."""
    if st.button(
        "Apply",
        key=f"goto_apply_{key}",
        icon=":material/send:",
        help="Draft this application in the Apply tab",
        use_container_width=True,
    ):
        st.session_state[apply_view.JOB_DESCRIPTION_KEY] = record.get("description") or ""
        st.session_state[layout.CURRENT_PAGE_KEY] = "Apply"
        st.rerun()
