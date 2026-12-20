"""Matching Jobs page: jobs found for you, from Gmail job alerts, Google Jobs
search and Claude browsing LinkedIn/Google in Chrome, ranked by fit against
your resume. Save the ones you like to Saved Jobs, dismiss the rest."""

import hashlib
import html

import streamlit as st

from src import gmail_client, job_matching, job_search_client, layout, llm_providers, storage

STATUS_FILTER_KEY = "matches_status_filter"


def _preformatted(text: str) -> str:
    """Render text in a modal with its original line breaks/paragraphs
    intact - plain st.write/st.markdown collapses single newlines like any
    other markdown, which mangles job descriptions and fit explanations
    that rely on line breaks for structure. Escaped first since this is
    external text (scraped postings, model output) going into raw HTML."""
    return f'<div style="white-space:pre-wrap;">{html.escape(text)}</div>'


@st.dialog("Job description")
def _description_dialog(record: dict) -> None:
    st.markdown(f"**{record.get('company') or 'Unknown company'} - {record.get('title') or 'Untitled'}**")
    st.markdown(_preformatted(record.get("description") or ""), unsafe_allow_html=True)


@st.dialog("Why you match")
def _fit_explanation_dialog(record: dict) -> None:
    st.markdown(f"**{record.get('company') or 'Unknown company'} - {record.get('title') or 'Untitled'}**")
    score = record.get("fit_score")
    if score not in (None, ""):
        st.markdown(f"Fit score: **{score}**/10")
    st.markdown(_preformatted(record.get("fit_notes") or ""), unsafe_allow_html=True)
    sections = [
        ("Matches", record.get("fit_matched")),
        ("Required gaps", record.get("fit_required_gaps")),
        ("Preferred gaps", record.get("fit_preferred_gaps")),
        ("Not mentioned in the resume", record.get("fit_unknowns")),
    ]
    for label, text in sections:
        if text:
            st.markdown(f"**{label}**")
            st.markdown(_preformatted(text), unsafe_allow_html=True)


@st.dialog("Already tracked")
def _conflict_dialog(record: dict, where: str, intent: str) -> None:
    """Shown whenever "Save job"/"Add to Applications" is clicked on a
    match that's already tracked somewhere (Saved or Applied) - save_to_
    saved_jobs/apply_to_applied_jobs never guess which bucket is right on
    their own; it's always this dialog's call, left to the user.

    `where` (where it's already tracked) and the clicked button's own
    target bucket can be the *same* bucket - e.g. this Matching Jobs record
    is still tagged "New" but a separate Applied record for the same
    company+title already exists (added some other way), and the user
    clicks "Add to Applications" on it. Forcing it in would then create an
    actual second Applied record for one real job, not resolve anything -
    so a force action is only offered for a genuine cross-bucket conflict
    (where != target); the same-bucket case only offers syncing this
    record's own label to match reality.

    Applied -> Saved (where == "applied", intent == "save") is never
    offered as a force option either, even though it's a genuine
    cross-bucket conflict: it would move the posting backward (the user is
    further along than "merely saved"), which save_to_saved_jobs itself
    also refuses to do regardless of force - see its docstring.

    Saved -> Applied (where == "saved", intent == "apply") *is* offered,
    but as a move, not a copy - see apply_to_applied_jobs's own docstring
    for why forcing from "saved" always moves the existing Saved record
    rather than leaving a duplicate behind."""
    bucket = "Saved Jobs" if where == "saved" else "Applied Positions"
    target = "Saved Jobs" if intent == "save" else "Applied Positions"
    key = _row_key(record)
    not_found_msg = "Couldn't find this match anymore - it may have been removed."
    st.write(
        f"**{record.get('company') or 'This job'} - {record.get('title') or 'Untitled'}** is already in **{bucket}**."
    )
    if st.button(
        f"Keep it in {bucket} (just fix the label here)", key=f"conflict_sync_{key}", use_container_width=True
    ):
        try:
            synced = job_matching.mark_status_from_reality(record)
        except OSError as exc:
            st.error(f"Could not save: {exc}")
        else:
            if synced:
                st.rerun()
            else:
                st.error(not_found_msg)
    if bucket == target:
        st.caption(f"It's already in {bucket}, so adding it again would just create a duplicate record there.")
    elif where == "applied" and intent == "save":
        st.caption(
            f"It's already in {bucket} - adding it to {target} would move it backward, so that's not offered here."
        )
    elif where == "saved" and intent == "apply":
        st.caption(f"This moves the existing {bucket} record to {target} - it won't be left behind in {bucket}.")
        if st.button(f"Move it to {target}", key=f"conflict_force_{key}", use_container_width=True):
            try:
                forced = job_matching.apply_to_applied_jobs(record, force=True)
            except OSError as exc:
                st.error(f"Could not save: {exc}")
            else:
                if forced:
                    st.rerun()
                else:
                    st.error(not_found_msg)


def _row_key(record: dict) -> str:
    """A stable widget-key suffix for this record. Falls back past the
    canonical link to company+title+date_found+source_detail, not just
    company+title - two distinct postings can legitimately share a company
    and title (find_tracked() allows that when they have different links),
    and two identical basis strings here would collide into the same
    Streamlit widget key and crash the whole page."""
    identity_bits = [*job_matching._identity(record), record.get("date_found", ""), record.get("source_detail", "")]
    basis = job_matching.canonical_link(record.get("link", "")) or "|".join(identity_bits)
    return hashlib.md5(basis.encode("utf-8")).hexdigest()[:12]


def _fit_sort_key(record: dict) -> float:
    try:
        # dict.get() types this as Any | None, and mypy flags the None half
        # of that against float()'s signature; record.get("fit_score") can
        # also genuinely be a non-numeric sentinel at runtime (not just
        # None) on an unscored record - the except below is the real guard
        # for both, this ignore just silences the static-only None case.
        return -float(record.get("fit_score"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return float("inf")


def _split_list(text: str) -> list[str]:
    return [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]


def _save_profile_safely(profile: dict) -> None:
    """storage.save_match_profile() with no error handling of its own would
    leave a failed write (disk full, permissions) indistinguishable from any
    other crash - Streamlit's default unhandled-exception page, with no
    indication of whether the settings were actually saved. Report it
    explicitly instead."""
    try:
        storage.save_match_profile(profile)
    except OSError as exc:
        st.error(f"Could not save your settings: {exc}")
    else:
        st.success("Saved.")


def _report(counts: dict, label: str) -> None:
    bits = []
    if counts["invalid"]:
        bits.append(f"{counts['invalid']} missing a company, or both title and link")
    if counts["already_tracked"]:
        bits.append(f"{counts['already_tracked']} already tracked")
    if counts["filtered"]:
        bits.append(f"{counts['filtered']} excluded by your keywords")
    if counts["experience_filtered"]:
        bits.append(f"{counts['experience_filtered']} outside your required-experience range")
    if counts["experience_unknown"]:
        bits.append(f"{counts['experience_unknown']} with unclear required experience")
    suffix = f" (skipped {', '.join(bits)})" if bits else ""
    if counts["added"]:
        st.success(f"Added {counts['added']} new match(es) from {label}{suffix}.")
    else:
        st.info(f"No new matches from {label}{suffix}.")
    for error in counts.get("score_errors", []):
        st.warning(error)


def _render_profile_editor(profile: dict) -> None:
    """Collapsible editors for the match profile, split into what decides
    which postings get collected (Search Settings) and what decides how
    already-collected matches are presented (Filtering Settings). Each form
    saves the *whole* profile (storage.save_match_profile resets any key
    it isn't given back to its default) - built from the freshly-loaded
    `profile` plus just that form's own fields, so saving one group never
    wipes out the other's. Reads fresh from disk on every rerun (including
    the one a form submit triggers), so callers that need the profile just
    call storage.load_match_profile() directly rather than depending on
    this function's return value."""
    empty = not profile["titles"]
    with st.expander("Search Settings", expanded=empty):
        st.caption("Used for the Google Jobs search and by Claude when it browses LinkedIn and Google for you.")
        with st.form("match_search_form", border=False):
            titles = st.text_input(
                "Target titles (comma-separated)",
                value=", ".join(profile["titles"]),
                placeholder="Backend Engineer, AI Infrastructure Engineer",
                key="match_titles",
            )
            companies = st.multiselect(
                "Target companies",
                options=profile["companies"],
                default=profile["companies"],
                placeholder="Acme Corp, Globex",
                key="match_companies",
                help="Searched for specifically, in addition to the title/keyword search above - "
                "combined with your target titles when both are set. Type a name and press "
                "Enter to add it; click the x on a chip to remove it.",
                accept_new_options=True,
            )
            location = st.text_input(
                "Location", value=profile["location"], placeholder="Tel Aviv, Israel", key="match_location"
            )
            keywords = st.text_input(
                "Keywords to add to searches",
                value=", ".join(profile["keywords"]),
                placeholder="Python, distributed systems",
                key="match_keywords",
            )
            excludes = st.multiselect(
                "Exclude job titles mentioning",
                options=profile["exclude_keywords"],
                default=profile["exclude_keywords"],
                placeholder="frontend, team lead",
                key="match_excludes",
                help="Checked against the job title only, so an incidental mention in the description "
                '(e.g. "reports to the Team Lead") never excludes an otherwise-good match. Type '
                "a word and press Enter to add it; click the x on a chip to remove it.",
                accept_new_options=True,
            )
            st.markdown("**Required experience**")
            st.caption("Filter by the minimum years of experience required in the job posting.")
            min_col, max_col = st.columns(2)
            with min_col:
                min_years = st.number_input(
                    "Min years",
                    min_value=0,
                    step=1,
                    value=profile["min_experience_years"],
                    key="match_min_years",
                    placeholder="No limit",
                )
            with max_col:
                max_years = st.number_input(
                    "Max years",
                    min_value=0,
                    step=1,
                    value=profile["max_experience_years"],
                    key="match_max_years",
                    placeholder="No limit",
                )
            if st.form_submit_button("Save search settings", type="primary"):
                if min_years is not None and max_years is not None and min_years > max_years:
                    st.error("Min years must be less than or equal to Max years.")
                else:
                    # company_careers_urls is pruned to match `companies`
                    # inside storage.save_match_profile() itself, so a chip
                    # removed here doesn't leave an orphaned careers URL
                    # behind - see scripts/set_company_careers_url.py.
                    _save_profile_safely(
                        {
                            **profile,
                            "titles": _split_list(titles),
                            "companies": [c.strip() for c in companies if c.strip()],
                            "location": location.strip(),
                            "keywords": _split_list(keywords),
                            "exclude_keywords": [k.strip() for k in excludes if k.strip()],
                            "min_experience_years": min_years,
                            "max_experience_years": max_years,
                        }
                    )

    with st.expander("Filtering Settings", expanded=False):
        st.caption("Fit scores always come from your resume on the Profile page.")
        with st.form("match_filter_form", border=False):
            min_fit_score = st.number_input(
                "Minimum fit score",
                min_value=1,
                max_value=10,
                step=1,
                value=profile["min_fit_score"],
                key="match_min_fit_score",
                placeholder="No limit",
                help='Default for the "Min fit" filter above the match list - hides already-scored '
                "matches below this score. Doesn't change what gets collected, or how a fit score "
                "itself is computed or worded; you can still raise or lower it per-visit up there.",
            )
            if st.form_submit_button("Save filtering settings", type="primary"):
                _save_profile_safely({**profile, "min_fit_score": min_fit_score})


def _scan_gmail(profile: dict, provider: dict) -> None:
    if not gmail_client.is_connected():
        st.error("Connect Gmail on the Mail Inbox page first.")
        return
    progress = st.progress(0.0)
    status_box = st.empty()

    def on_progress(n, total, msg):
        status_box.text(f"Reading {msg['subject']}...")
        progress.progress((n + 1) / max(total, 1))

    try:
        candidates, errors = job_matching.gmail_alert_candidates(
            on_progress=on_progress, model=provider["fast_model"], provider=provider["module"]
        )
    except (gmail_client.GmailAuthError, gmail_client.GmailError) as exc:
        progress.empty()
        status_box.empty()
        st.error(str(exc))
        return
    progress.empty()
    status_box.empty()
    for error in errors:
        st.warning(error)
    with st.spinner("Scoring new matches..."):
        try:
            counts = job_matching.add_candidates(
                candidates, storage.MATCH_SOURCE_GMAIL, profile, model=provider["model"], provider=provider["module"]
            )
        except OSError as exc:
            st.error(f"Could not save the new matches: {exc}")
            return
    _report(counts, "job-alert emails")


def _search_google(profile: dict, provider: dict) -> None:
    queries = job_matching.search_queries(profile)
    if not queries:
        st.error('Add at least one target title or target company under "Search Settings" first.')
        return
    candidates = []
    with st.spinner(f"Searching Google Jobs ({len(queries)} search(es))..."):
        for query in queries:
            try:
                candidates.extend(job_search_client.search_jobs(query, profile["location"]))
            except job_search_client.JobSearchError as exc:
                st.warning(f"{query}: {exc}")
    with st.spinner("Scoring new matches..."):
        try:
            counts = job_matching.add_candidates(
                candidates, storage.MATCH_SOURCE_GOOGLE, profile, model=provider["model"], provider=provider["module"]
            )
        except OSError as exc:
            st.error(f"Could not save the new matches: {exc}")
            return
    _report(counts, "Google Jobs")


def _score(targets: list[dict], provider: dict) -> None:
    if not targets:
        st.info("Every new match already has a fit score.")
        return
    progress = st.progress(0.0)
    status_box = st.empty()

    def on_progress(n, total, job):
        status_box.text(f"Scoring {job.get('company', '?')} - {job.get('title', '')}...")
        progress.progress(n / max(total, 1))

    try:
        errors, scored = job_matching.score_matches(
            targets, on_progress=on_progress, model=provider["model"], provider=provider["module"]
        )
    except OSError as exc:
        progress.empty()
        status_box.empty()
        st.error(f"Could not save scores: {exc}")
        return
    progress.empty()
    status_box.empty()
    for error in errors:
        st.warning(error)
    if scored:
        # No st.rerun() here: it would wipe the warnings/success message
        # just drawn above before the user can see them. render() re-reads
        # storage.load_matched() after _render_header() (which is what
        # calls _score()) returns, so the scored records show up in the
        # same run without one.
        st.success(f"Scored {scored} of {len(targets)} match(es).")


def _fit_tier(score) -> str:
    """Presentational only - buckets a score into a color tier for the
    clickable score button. Never used for filtering/sorting/scoring."""
    try:
        value = float(score)
    except (TypeError, ValueError):
        return "low"
    if value >= 8:
        return "good"
    if value >= 5:
        return "ok"
    return "low"


def _save_connection(record: dict, key: str, has_connection: bool) -> None:
    """on_change callback for the "Connection" checkbox - wired instead of
    handling the save inline below the widget, the same way
    board_view._save_call_details is wired to its Save button's on_click:
    Streamlit runs on_change before this run's widgets are
    (re-)instantiated, so writing back to the checkbox's own
    session_state key here, on a failed save, is legal - doing that after
    st.checkbox() has already run this same rerun would raise
    StreamlitWidgetAlreadyInstantiatedError, which is why a failed save
    used to leave a flag for some later, unrelated rerun to act on instead
    of snapping back immediately."""
    conn_key = f"match_conn_{key}"
    checked = st.session_state[conn_key]
    try:
        changed = job_matching.set_connection(record, checked)
    except OSError as exc:
        st.session_state[conn_key] = has_connection
        st.session_state[f"{conn_key}_error"] = f"Could not save: {exc}"
    else:
        if changed:
            st.session_state.pop(f"{conn_key}_error", None)
        else:
            st.session_state[conn_key] = has_connection
            st.session_state[f"{conn_key}_error"] = "Couldn't find this match anymore - it may have been removed."


def _render_card(record: dict) -> None:
    key = _row_key(record)
    status = record.get("match_status") or storage.MATCH_STATUS_NEW
    with st.container(border=True, key=f"jh-match-card-{key}"), st.container(key=f"jh-match-row-{key}"):
        cols = st.columns([0.35, 4.0, 0.8, 1.7, 1.6, 1.3, 1.6, 0.6, 2.0, 0.6], gap="small", vertical_alignment="center")
        icon_col, info_col, score_col, why_col, desc_col, conn_col, open_col, save_col, apply_col, dismiss_col = cols
        with icon_col:
            st.markdown(layout.company_mark(record.get("company", "")), unsafe_allow_html=True)
        with info_col:
            posting_status = record.get("posting_status") or storage.POSTING_STATUS_OPEN
            posting_bit = posting_status if posting_status != storage.POSTING_STATUS_OPEN else None
            # Scraped straight from LinkedIn/Google Jobs postings - escape
            # before it goes into unsafe_allow_html markdown, same reason
            # _preformatted (above) escapes job descriptions and fit
            # notes: a title or company name containing "<"/"&" would
            # otherwise break the layout or inject markup.
            company_html = (
                f'<span class="jh-match-company" style="font-weight:700;">'
                f"{html.escape(record.get('company') or 'Unknown company')}</span>"
            )
            meta = [company_html] + [
                html.escape(str(b))
                for b in [
                    record.get("location"),
                    record.get("salary"),
                    record.get("source"),
                    record.get("date_found"),
                    posting_bit,
                ]
                if b
            ]
            st.markdown(
                f'<div class="jh-match-title">{html.escape(record.get("title") or "Untitled")}</div>'
                f'<div class="jh-match-meta">{" · ".join(meta)}</div>',
                unsafe_allow_html=True,
            )
        with score_col:
            score = record.get("fit_score")
            if score not in (None, ""):
                with st.container(key=f"jh-match-score-{_fit_tier(score)}-{key}"):
                    if st.button(f"{score}/10", key=f"match_score_open_{key}", help="Why you match"):
                        _fit_explanation_dialog(record)
            else:
                st.caption("Not scored")
        with why_col:
            if record.get("fit_notes") and st.button(
                "Why you match",
                key=f"match_why_{key}",
                icon=":material/comment:",
                help="Show the full match explanation",
            ):
                _fit_explanation_dialog(record)
        with desc_col:
            if record.get("description") and st.button(
                "Job description",
                key=f"match_description_{key}",
                icon=":material/description:",
                help="View the full job description",
            ):
                _description_dialog(record)
        with conn_col:
            has_connection = bool(record.get("connections"))
            conn_key = f"match_conn_{key}"
            st.checkbox(
                "Connection",
                value=has_connection,
                key=conn_key,
                help="Mark whether you have a connection at this company",
                on_change=_save_connection,
                args=(record, key, has_connection),
            )
            error = st.session_state.pop(f"{conn_key}_error", None)
            if error:
                st.error(error)
        with open_col:
            if record.get("link"):
                st.link_button(
                    "Open posting",
                    record["link"],
                    icon=":material/open_in_new:",
                    help="Open the original job posting",
                )
        with save_col:
            if status == storage.MATCH_STATUS_SAVED:
                st.caption("Saved")
            elif status == storage.MATCH_STATUS_APPLIED:
                st.caption("Applied")
            else:
                if st.button("", key=f"match_save_{key}", icon=":material/bookmark_border:", help="Save job"):
                    conflict = job_matching.tracked_elsewhere(record)
                    if conflict:
                        _conflict_dialog(record, conflict, "save")
                    else:
                        try:
                            saved_ok = job_matching.save_to_saved_jobs(record)
                        except OSError as exc:
                            st.error(f"Could not save: {exc}")
                        else:
                            if saved_ok:
                                st.toast(f"Saved {record.get('company') or 'job'} to Saved Jobs.")
                                st.rerun()
                            else:
                                st.error("Couldn't find this match anymore - it may have been removed.")
        with apply_col:
            if status == storage.MATCH_STATUS_NEW and st.button(
                "Add to Applications", key=f"match_apply_{key}", type="primary"
            ):
                conflict = job_matching.tracked_elsewhere(record)
                if conflict:
                    _conflict_dialog(record, conflict, "apply")
                else:
                    try:
                        applied_ok = job_matching.apply_to_applied_jobs(record)
                    except OSError as exc:
                        st.error(f"Could not save: {exc}")
                    else:
                        if applied_ok:
                            st.toast(f"Added {record.get('company') or 'job'} to Applied Positions.")
                            st.rerun()
                        else:
                            st.error("Couldn't find this match anymore - it may have been removed.")
        with dismiss_col:
            if status == storage.MATCH_STATUS_DISMISSED:
                if st.button("", key=f"match_restore_{key}", icon=":material/restore:", help="Restore to New"):
                    try:
                        restored = job_matching.set_status(record, storage.MATCH_STATUS_NEW)
                    except OSError as exc:
                        st.error(f"Could not save: {exc}")
                    else:
                        if restored:
                            st.rerun()
                        else:
                            st.error("Couldn't find this match anymore - it may have been removed.")
            elif status == storage.MATCH_STATUS_NEW and st.button(
                "", key=f"match_dismiss_{key}", icon=":material/close:", help="Dismiss"
            ):
                try:
                    dismissed = job_matching.set_status(record, storage.MATCH_STATUS_DISMISSED)
                except OSError as exc:
                    st.error(f"Could not save: {exc}")
                else:
                    if dismissed:
                        st.rerun()
                    else:
                        st.error("Couldn't find this match anymore - it may have been removed.")


def _render_header(profile: dict, unscored: list[dict]) -> None:
    title_col, actions_col = st.columns([2.2, 3], vertical_alignment="center")
    with title_col:
        st.markdown('<div class="jh-page-title">Matching Jobs</div>', unsafe_allow_html=True)
        st.caption("Best-fit roles from job-alert emails, Google Jobs and LinkedIn - ranked for your resume.")
    with actions_col:
        google_ready = job_search_client.is_configured()
        scan_col, search_col, score_col, model_col, info_col = st.columns(
            [1.3, 1.3, 1.6, 1.5, 0.4], vertical_alignment="center"
        )
        with model_col:
            provider = llm_providers.render_picker(key="matches_llm_provider")
        with scan_col:
            if st.button("Scan job-alert emails", key="match_scan_gmail_btn", use_container_width=True):
                _scan_gmail(profile, provider)
        with search_col:
            if st.button(
                "Search Google Jobs",
                key="match_search_google_btn",
                use_container_width=True,
                disabled=not google_ready,
                help=None if google_ready else f"Set {job_search_client.API_KEY_ENV_VAR} to enable (serpapi.com).",
            ):
                _search_google(profile, provider)
        with score_col:
            if st.button(
                f"Score fit ({provider['label']})",
                key="match_score_btn",
                use_container_width=True,
                disabled=not unscored,
            ):
                _score(unscored, provider)
        with info_col, st.popover("ℹ️", help="About LinkedIn matches"):
            st.caption(
                "LinkedIn recommendations: ask Claude to *find matching jobs*. It browses LinkedIn in "
                "your Chrome and adds them here."
            )


def render() -> None:
    with st.container(key="matches_page"):
        if storage.match_profile_is_corrupted():
            st.warning(
                f"Your search settings file (data/match_profile.json) looked corrupted and was reset to "
                f"defaults below - a backup from before the last write may be at "
                f"{storage.backup_dir() / 'match_profile.json'}. Check it before saving here, or it'll be "
                f"overwritten with these defaults."
            )
        profile = storage.load_match_profile()
        matches = storage.load_matched()
        unscored = [
            r
            for r in matches
            if r.get("match_status", storage.MATCH_STATUS_NEW) == storage.MATCH_STATUS_NEW
            and r.get("fit_score") in (None, "")
        ]

        _render_header(profile, unscored)
        _render_profile_editor(profile)

        # Re-read: the Scan/Search buttons in _render_header just ran above,
        # in this same script run, and may have added new records - without
        # this, the toolbar counts and the list below would still show the
        # `matches` snapshot from before those buttons were clicked, and the
        # user's "Added N new match(es)" success message would show a list
        # that doesn't yet contain them until the next unrelated rerun.
        matches = storage.load_matched()
        counts = {
            s: sum(1 for r in matches if (r.get("match_status") or storage.MATCH_STATUS_NEW) == s)
            for s in storage.MATCH_STATUS_OPTIONS
        }
        with st.container(key="matches_toolbar"):
            filter_cols = st.columns([3.6, 1.1, 0.8], gap="small", vertical_alignment="center")
            with filter_cols[0]:
                status_filter = (
                    st.segmented_control(
                        "Show",
                        options=storage.MATCH_STATUS_OPTIONS,
                        default=storage.MATCH_STATUS_NEW,
                        format_func=lambda s: f"{s} ({counts[s]})",
                        key=STATUS_FILTER_KEY,
                        label_visibility="collapsed",
                    )
                    or storage.MATCH_STATUS_NEW
                )
            with filter_cols[1]:
                source_filter = st.multiselect(
                    "Source",
                    options=storage.MATCH_SOURCE_OPTIONS,
                    key="matches_source_filter",
                    placeholder="All sources",
                    label_visibility="collapsed",
                )
            with filter_cols[2]:
                min_fit = st.number_input(
                    "Min fit",
                    min_value=0,
                    max_value=10,
                    value=profile.get("min_fit_score") or 0,
                    step=1,
                    key="matches_min_fit",
                )

        visible = [r for r in matches if (r.get("match_status") or storage.MATCH_STATUS_NEW) == status_filter]
        if source_filter:
            visible = [r for r in visible if r.get("source") in source_filter]
        if min_fit:
            # "Hides already-scored matches below this score" (see the
            # help text on the Filtering Settings field this defaults
            # from) - an unscored match, or one whose stored score can't
            # even be read as a number, is neither "below" nor "at or
            # above" the threshold, so it stays visible rather than being
            # silently dropped (or crashing the whole page on a bad value).
            def _meets_min_fit(r: dict) -> bool:
                score = r.get("fit_score")
                if score in (None, ""):
                    return True
                try:
                    return float(score) >= min_fit
                except (TypeError, ValueError):
                    return True

            visible = [r for r in visible if _meets_min_fit(r)]
        visible.sort(key=_fit_sort_key)

        if not matches:
            st.info(
                "No matches yet. Scan your job-alert emails, search Google Jobs, or ask Claude to find "
                "matching jobs on LinkedIn."
            )
        elif not visible:
            st.caption("No matches fit the current filters.")
        else:
            for record in visible:
                _render_card(record)
