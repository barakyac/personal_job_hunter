"""Applications: combines what used to be three separate pages (Applied
Positions board, Edit Applications table, Final Outcome board) into one
section with local Active/Completed and Board/Table controls, per the
top-nav redesign. board_view.render() and applied_view.render() are reused
unmodified/near-unmodified so their existing tests keep targeting them
directly - this module only adds the toolbar, the quick "Add application"
dialog, and the compact Completed list."""

import html
from datetime import date

import streamlit as st

from src import applied_view, board_view, layout, storage
from src.job_ingestion_services import JobIngestionService

_ALREADY_TRACKED_BUCKETS = {"saved": "Saved Jobs", "applied": "Applied Positions"}
_ingestion_service = JobIngestionService()


def _create_application(
    company: str,
    title: str,
    link: str,
    location: str,
    date_applied,
    status: str,
    source: str = "",
    recruiter: str = "",
) -> dict:
    candidate = {
        "company": company.strip(),
        "title": title.strip(),
        "link": link.strip(),
        "location": location.strip(),
        "date_saved": date_applied.isoformat(),
        "date_applied": date_applied.isoformat(),
        "status": status,
        "source": source,
        "recruiter": recruiter.strip(),
        "notes": "",
    }
    return _ingestion_service.ingest_tracked_record(
        candidate, "applied", _ingestion_service.validator.build_applied_record
    )


def _already_tracked_warning(company: str, result: dict) -> str:
    if result["already_tracked_in"] == "saved":
        return (
            f"{company} is already tracked in Saved Jobs - not added again. "
            'Use "Mark applied" on its Saved Jobs row instead of adding a new entry here.'
        )
    bucket = _ALREADY_TRACKED_BUCKETS.get(result["already_tracked_in"], "already tracked")
    return f"{company} is already tracked in {bucket} - not added again."


def _mark_add_app_stage_touched() -> None:
    """on_change for the Stage selectbox itself - once the user has
    deliberately picked a stage (even "Applied", picked back on purpose),
    _sync_add_app_stage_for_source below must never overwrite it again."""
    st.session_state["add_app_status_touched"] = True


def _sync_add_app_stage_for_source() -> None:
    """on_change for "How this came about" - bumps the Add application
    dialog's Stage default from "Applied" to "First Call" the moment
    Headhunter / Recruiter is picked. A position that reached you through a
    recruiter already implies they've talked to you about it - starting
    that at the bare "Applied" stage (meant for "just sent it in, haven't
    heard anything yet") undersells where it actually stands.

    Runs as this widget's own on_change - fires before the rest of the
    dialog's widgets are (re-)instantiated for the run the click triggers,
    same callback-ordering board_view's _save_call_details relies on - so
    the Stage selectbox below picks up the new session_state value on this
    same rerun. Only ever nudges Stage forward, and only while it's still
    untouched (see _mark_add_app_stage_touched): switching source away from
    Headhunter again never reverts it, and a stage the user picked
    themselves is never overwritten."""
    if st.session_state.get("add_app_source") == storage.APPLICATION_SOURCE_HEADHUNTER and not st.session_state.get(
        "add_app_status_touched"
    ):
        st.session_state["add_app_status"] = "First Call"


@st.dialog("Add application")
def _add_application_dialog() -> None:
    company = st.text_input("Company (leave blank only if a recruiter hasn't named it yet)", key="add_app_company")
    title = st.text_input("Title", key="add_app_title")
    link = st.text_input(
        "Posting link (optional - leave blank if there isn't one, e.g. a headhunter lead)", key="add_app_link"
    )
    location = st.text_input("Location", key="add_app_location")
    date_applied = st.date_input("Date applied", value=date.today(), key="add_app_date")
    status = st.selectbox(
        "Stage",
        options=storage.STATUS_OPTIONS,
        index=0,
        key="add_app_status",
        on_change=_mark_add_app_stage_touched,
    )
    source = st.selectbox(
        "How this came about",
        options=["", *storage.APPLICATION_SOURCE_OPTIONS],
        format_func=lambda s: s or "Not specified",
        key="add_app_source",
        on_change=_sync_add_app_stage_for_source,
    )
    recruiter = ""
    if source == storage.APPLICATION_SOURCE_HEADHUNTER:
        recruiter = st.text_input(
            "Recruiter / agency",
            key="add_app_recruiter",
            help="If the recruiter hasn't named the company yet (a confidential search), you can "
            "leave Company blank and fill this in instead - come back and add the company once "
            "you learn it.",
        )

    if st.button("Add application", key="confirm_add_application_btn", type="primary"):
        if not company.strip() and not recruiter.strip():
            st.error("Add a company, or - if a recruiter hasn't named it yet - at least who the recruiter is.")
            return
        result = _create_application(company, title, link, location, date_applied, status, source, recruiter)
        display_name = company.strip() or recruiter.strip()
        if result["added"]:
            st.session_state.pop("add_app_status_touched", None)
            st.success(f"Added {display_name}.")
            st.rerun()
        elif result["reason"] == "invalid":
            st.error("Add a company, or - if a recruiter hasn't named it yet - at least who the recruiter is.")
        else:
            st.warning(_already_tracked_warning(display_name, result))


_OUTCOME_FILTERS = {
    "All": storage.OUTCOME_STATUSES,
    "Offers": ["Offer"],
    "Rejected": ["Rejected"],
    "Withdrawn": ["Withdrawn"],
}


def _render_completed() -> None:
    applied = storage.load_applied()
    outcomes = [r for r in applied if (r.get("status") or "") in storage.OUTCOME_STATUSES]

    counts = {
        label: sum(1 for r in outcomes if (r.get("status") or "") in stages)
        for label, stages in _OUTCOME_FILTERS.items()
    }
    choice = st.segmented_control(
        "Outcome filter", list(_OUTCOME_FILTERS), default="All", key="completed_outcome_filter"
    )
    chosen_label = choice or "All"
    st.caption(" · ".join(f"{label} ({counts[label]})" for label in _OUTCOME_FILTERS))
    stages = _OUTCOME_FILTERS[chosen_label]

    rows = [r for r in outcomes if (r.get("status") or "") in stages]
    if not rows:
        st.info("No applications in this filter yet.")
        return

    for r in rows:
        with st.container(border=True):
            cols = st.columns([3, 1.4, 1.6, 1.6, 1])
            with cols[0]:
                st.markdown(
                    layout.company_mark(r.get("company") or r.get("recruiter") or "")
                    + f'<span style="font-weight:700;">{html.escape(board_view.display_company(r))}</span>'
                    + f" - {html.escape(r.get('title') or 'Untitled')}",
                    unsafe_allow_html=True,
                )
            with cols[1]:
                color = storage.STATUS_COLORS.get(str(r.get("status") or ""), "#898781")
                st.markdown(
                    f'<span class="jh-badge" style="background:{color}22;color:{color};">{r.get("status")}</span>',
                    unsafe_allow_html=True,
                )
            with cols[2]:
                st.caption(r.get("date_applied") or "")
            with cols[3]:
                st.caption(f"From: {r.get('rejected_from_stage')}" if r.get("rejected_from_stage") else "")
            with cols[4]:
                if r.get("link"):
                    st.markdown(f"[Open ↗]({r['link']})")


def render() -> None:
    if layout.page_header(
        "Applications",
        "Track active applications and review final outcomes.",
        primary_label="Add application",
        primary_key="add_application_btn",
    ):
        # A stage the user touched in a dialog they then dismissed (no add)
        # must not suppress the Headhunter auto-bump the next time they open
        # this dialog fresh - only a touch *within* the dialog that leads to
        # an actual add should stick (see _mark_add_app_stage_touched).
        st.session_state.pop("add_app_status_touched", None)
        _add_application_dialog()

    active_applied = storage.load_applied()
    stage_counts = {
        s: sum(1 for r in active_applied if (r.get("status") or "Applied") == s) for s in storage.PIPELINE_STATUSES
    }
    any_stage_empty = any(c == 0 for c in stage_counts.values())

    # Active/Completed, Board/Table, and Hide empty stages all live in one
    # compact toolbar row - View and Hide-empty only matter in Active mode
    # (and Hide-empty only once Board is the chosen view), so their columns
    # just render nothing when not relevant rather than reflowing the row.
    toolbar = st.columns([1.1, 1.0, 1.7, 3.2], gap="small", vertical_alignment="center")
    with toolbar[0]:
        tab = st.segmented_control(
            "Status",
            ["Active", "Completed"],
            default="Active",
            key="applications_status_tab",
            label_visibility="collapsed",
        )
        tab = tab or "Active"

    view = "Board"
    hide_empty = False
    if tab == "Active":
        with toolbar[1]:
            raw_view = st.segmented_control(
                "View",
                ["Board", "Table"],
                default="Board",
                key="applications_view_mode",
                label_visibility="collapsed",
            )
            view = raw_view or "Board"
        if view == "Board" and any_stage_empty:
            with toolbar[2]:
                hide_empty = st.toggle("Hide empty stages", value=False, key="applications_hide_empty_stages")

    if tab == "Completed":
        _render_completed()
        return

    if view == "Table":
        applied_view.render(show_header=False)
    else:
        board_view.render(
            stages=storage.PIPELINE_STATUSES,
            title="Applied Positions",
            caption="Active applications grouped by stage. Change a card's stage to move it.",
            show_header=False,
            hide_empty=hide_empty,
        )
