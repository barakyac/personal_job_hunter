import datetime as dt

import streamlit as st

from src import fit_analysis, gmail_client, job_extract, llm_errors, llm_providers, mail_analysis, storage
from src.applications_view import _already_tracked_warning
from src.job_ingestion_services import JobIngestionService

_ingestion_service = JobIngestionService()

SCAN_RESULTS_KEY = "gmail_scan_results"
OPPORTUNITIES_KEY = "gmail_new_opportunities"
CONNECTED_EMAIL_KEY = "gmail_connected_email"
LAST_SYNC_KEY = "gmail_last_sync"
ANALYSIS_KEY = "gmail_mail_analysis"
OPPORTUNITY_ACTIONS_KEY = "gmail_opportunity_actions"
OPPORTUNITY_UNVERIFIED_KEY = "gmail_opportunity_unverified"
OPPORTUNITY_TRACKED_IN_KEY = "gmail_opportunity_tracked_in"
OPPORTUNITY_REFINE_ERROR_KEY = "gmail_opportunity_refine_error"
OPPORTUNITY_LINK_ERROR_KEY = "gmail_opportunity_link_error"
UNLISTED_KEY = "gmail_unlisted_applications"
UNLISTED_ACTIONS_KEY = "gmail_unlisted_actions"
UNLISTED_ERRORS_KEY = "gmail_unlisted_errors"
UNLISTED_TRACKED_IN_KEY = "gmail_unlisted_tracked_in"
UNLISTED_LINK_ERROR_KEY = "gmail_unlisted_link_error"
SCAN_WINDOW_DAYS_KEY = "gmail_scan_window_days"

# All three auto-scans below run once per session on every Mail Inbox page
# load - _scan_applications alone makes one Gmail search per tracked
# company, so an unbounded (or even the 14/30-day defaults the underlying
# gmail_client query builders use elsewhere) window across dozens of
# companies is what exhausted Gmail's per-minute query-cost quota in
# practice. Narrowed by default here, trading "an update from further back
# might not resurface" for not hitting that quota wall - user-adjustable
# (see render()'s number_input) for whoever wants a wider or narrower one.
DEFAULT_SCAN_WINDOW_DAYS = 3


def _friendly_auth_error(message: str) -> str:
    """Translate common failures into a message a non-technical user can
    act on, instead of a raw library/HTTP error."""
    lowered = message.lower()
    if "timeout" in lowered or "timed out" in lowered or "connection" in lowered:
        return "Couldn't reach Google - check your network connection and try again."
    return message


def _now_label() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def _authorize_button(label: str, key: str):
    """Render Google's OAuth sign-in popup (via streamlit-oauth) and return
    its result - None until the user finishes in the popup. Kept in its own
    function so tests can fake the outcome instead of driving a real browser
    popup."""
    from streamlit_oauth import OAuth2Component

    oauth2 = OAuth2Component(
        gmail_client.client_id(),
        gmail_client.client_secret(),
        gmail_client.AUTH_URI,
        gmail_client.TOKEN_URI,
        gmail_client.TOKEN_URI,
        gmail_client.REVOKE_URL,
    )
    return oauth2.authorize_button(
        name=label,
        icon="https://www.google.com/favicon.ico",
        redirect_uri=gmail_client.redirect_uri(),
        scope=gmail_client.scope_string(),
        extras_params={"access_type": "offline", "prompt": "consent"},
        pkce="S256",
        key=key,
    )


def _handle_authorize_result(result) -> bool:
    """Save the token from a completed OAuth popup. Returns True when a new
    connection was made, so the caller knows to rerun."""
    if not result:
        return False
    try:
        gmail_client.save_token(result["token"])
    except gmail_client.GmailAuthError as exc:
        st.error(_friendly_auth_error(str(exc)))
        return False
    st.session_state.pop(CONNECTED_EMAIL_KEY, None)
    st.success("Gmail connected.")
    return True


def _render_setup_form() -> None:
    """One-time, operator-only form to configure this app's own Google
    OAuth client without hand-editing secrets.toml/.env. Only ever shown
    to someone browsing from the same machine the app runs on (see
    gmail_client.is_localhost_request) - a visitor to a deployed copy
    always sees the plain "not configured" message in render() instead."""
    st.subheader("Set up Gmail connection")
    st.caption(
        "One-time setup for whoever runs this app - create this app's own Google OAuth "
        "client, then paste its ID and secret below. They're saved locally "
        f"({gmail_client.config_file().name}, gitignored) and never shown again."
    )
    with st.expander("Google Cloud Console steps", expanded=True):
        st.markdown(
            "1. Enable the **Gmail API** for a Google Cloud project.\n"
            "2. **Google Auth Platform → Audience**: set user type to **External**.\n"
            "3. **Google Auth Platform → Data Access**: add these two scopes "
            "(`.../auth/userinfo.email` is the first row on that page; for "
            "`.../auth/gmail.readonly`, type `gmail.readonly` in the Filter box at the "
            'top to find it - its description reads "View your email messages and '
            'settings").\n'
            "4. **Google Auth Platform → Clients**: create a **Web application** OAuth "
            'client, and add this exact URI to **both** "Authorised JavaScript '
            'origins" and "Authorised redirect URIs":'
        )
        st.code(gmail_client.redirect_uri(), language=None)
        st.markdown(
            "Then copy the resulting **Client ID** and **Client Secret** into the form "
            "below.\n\n"
            "5. **Google Auth Platform → Audience**: click **Publish app**. Do **not** "
            "submit for verification - you (and anyone else, up to 100 users total) will "
            "see Google's \"Google hasn't verified this app\" warning the first time you "
            "connect; click **Advanced → Go to Mail Tracking (unsafe)** to proceed. That's "
            "expected for a personal, unverified app. If you'd rather stay in **Testing** "
            "instead of publishing, add each Gmail address that should be able to connect "
            'under **Test users** on that same Audience page - otherwise "Connect with '
            'Google" will fail for everyone.'
        )

    with st.form("gmail_oauth_setup_form", border=False):
        client_id_input = st.text_input(
            "Google OAuth Client ID :red[*]",
            placeholder="xxxxxxxxxxxx.apps.googleusercontent.com",
            key="gmail_setup_client_id_input",
        )
        client_secret_input = st.text_input(
            "Google OAuth Client Secret :red[*]", type="password", key="gmail_setup_client_secret_input"
        )
        submitted = st.form_submit_button("Save", key="gmail_setup_submit_btn")

    if submitted:
        try:
            gmail_client.save_oauth_config(client_id_input, client_secret_input)
        except gmail_client.GmailConfigError as exc:
            st.error(str(exc))
        else:
            st.success("Gmail app configured.")
            st.rerun()


def _render_reset_setup_control() -> None:
    if not (gmail_client.is_localhost_request() and gmail_client.has_persisted_config()):
        return
    with st.expander("Gmail setup (advanced)"):
        st.caption(
            "Clears the locally-saved OAuth client ID/secret and encryption key, and "
            "disconnects any connected Gmail account, so you can redo the one-time setup."
        )
        if st.button("Reset Gmail setup", key="reset_gmail_setup_btn"):
            _confirm_reset_dialog()


def _render_connect_section() -> None:
    st.subheader("Connect Gmail")
    if not gmail_client.is_app_configured():
        if gmail_client.is_localhost_request():
            secrets_error = gmail_client.has_broken_secrets_file()
            if secrets_error:
                # Distinct from the setup form below: a secrets.toml exists
                # but couldn't be read (bad permissions, malformed TOML, bad
                # encoding) - telling the operator this is broken, instead of
                # showing the same first-time-setup form they'd see with no
                # secrets.toml at all, is the whole point of
                # gmail_client.has_broken_secrets_file(). Detail (which can
                # include a filesystem path) is only ever shown here, behind
                # the same is_localhost_request() gate as the setup form
                # itself - never to the generic remote-visitor message below.
                st.error(f"Gmail setup's secrets.toml couldn't be read: {secrets_error}")
            else:
                _render_setup_form()
        else:
            st.error(
                "Gmail sign-in isn't available yet - the app owner needs to set it up "
                "(only possible when running this app locally)."
            )
        return
    st.caption(
        'Grants read-only access only (gmail.readonly) - click "Connect with Google" to open '
        "Google's own sign-in page, pick your account, and grant access. This app can never "
        "send, modify, or delete your email."
    )
    result = _authorize_button("Connect with Google", "connect_gmail_oauth")
    if _handle_authorize_result(result):
        st.rerun()


def _disconnect_gmail() -> None:
    gmail_client.disconnect()


@st.dialog("Disconnect Gmail?")
def _confirm_disconnect_dialog() -> None:
    st.write("This disconnects your Gmail account and clears this session's scan results. You can reconnect anytime.")
    confirm_col, cancel_col = st.columns(2)
    with confirm_col:
        if st.button("Disconnect", key="confirm_disconnect_gmail_btn", type="primary"):
            _disconnect_gmail()
            for key in (
                SCAN_RESULTS_KEY,
                OPPORTUNITIES_KEY,
                CONNECTED_EMAIL_KEY,
                LAST_SYNC_KEY,
                ANALYSIS_KEY,
                OPPORTUNITY_ACTIONS_KEY,
                UNLISTED_KEY,
                UNLISTED_ACTIONS_KEY,
                UNLISTED_ERRORS_KEY,
            ):
                st.session_state.pop(key, None)
            st.rerun()
    with cancel_col:
        if st.button("Cancel", key="cancel_disconnect_gmail_btn"):
            st.rerun()


def _reset_gmail_setup() -> None:
    gmail_client.clear_oauth_config()


@st.dialog("Reset Gmail setup?")
def _confirm_reset_dialog() -> None:
    st.write(
        "This clears the locally-saved OAuth client ID/secret and encryption key, and "
        "disconnects any connected Gmail account, so you can redo the one-time setup."
    )
    confirm_col, cancel_col = st.columns(2)
    with confirm_col:
        if st.button("Reset", key="confirm_reset_gmail_btn", type="primary"):
            _reset_gmail_setup()
            for key in (
                SCAN_RESULTS_KEY,
                OPPORTUNITIES_KEY,
                CONNECTED_EMAIL_KEY,
                LAST_SYNC_KEY,
                ANALYSIS_KEY,
                OPPORTUNITY_ACTIONS_KEY,
                UNLISTED_KEY,
                UNLISTED_ACTIONS_KEY,
                UNLISTED_ERRORS_KEY,
            ):
                st.session_state.pop(key, None)
            st.rerun()
    with cancel_col:
        if st.button("Cancel", key="cancel_reset_gmail_btn"):
            st.rerun()


def _render_status_bar() -> None:
    if CONNECTED_EMAIL_KEY not in st.session_state:
        try:
            st.session_state[CONNECTED_EMAIL_KEY] = gmail_client.get_connected_email()
        except gmail_client.GmailError:
            st.session_state[CONNECTED_EMAIL_KEY] = None

    email = st.session_state.get(CONNECTED_EMAIL_KEY)
    status = f"Connected as **{email}**" if email else "Connected"
    st.caption(status)

    reconnect_col, disconnect_col = st.columns(2)
    with reconnect_col:
        result = _authorize_button("Reconnect", "reconnect_gmail_oauth")
        if _handle_authorize_result(result):
            st.rerun()
    with disconnect_col:
        if st.button("Disconnect Gmail", key="disconnect_gmail_btn"):
            _confirm_disconnect_dialog()


def _scan_applications(companies: list[str], window_days: int) -> None:
    with st.spinner("Scanning Gmail for updates on your applications..."):
        try:
            service = gmail_client.get_service()
        except gmail_client.GmailAuthError as exc:
            st.warning(str(exc))
            st.session_state[SCAN_RESULTS_KEY] = None
            return
        except gmail_client.GmailError as exc:
            st.error(str(exc))
            st.session_state[SCAN_RESULTS_KEY] = None
            return

        results: dict[str, list[dict] | Exception] = {}
        for company in companies:
            query = gmail_client.build_company_query(company, newer_than_days=window_days)
            try:
                results[company] = gmail_client.search_messages(query, service=service, max_results=15)
            except gmail_client.GmailError as exc:
                results[company] = exc
        st.session_state[SCAN_RESULTS_KEY] = results
        st.session_state[LAST_SYNC_KEY] = _now_label()
        # A fresh scan may contain different emails than whatever an earlier
        # "Analyze" suggestion was based on - drop stale suggestions
        # rather than leave an approvable button whose reasoning no longer
        # matches what's on screen.
        st.session_state.pop(ANALYSIS_KEY, None)


def _scan_opportunities(window_days: int) -> None:
    with st.spinner("Checking for new job opportunity emails..."):
        try:
            service = gmail_client.get_service()
        except gmail_client.GmailAuthError as exc:
            st.warning(str(exc))
            st.session_state[OPPORTUNITIES_KEY] = None
            return
        try:
            known_companies = [r.get("company", "") for r in storage.load_applied()] + [
                r.get("company", "") for r in storage.load_saved()
            ]
            st.session_state[OPPORTUNITIES_KEY] = gmail_client.search_messages(
                gmail_client.build_new_opportunities_query(known_companies, newer_than_days=window_days),
                service=service,
                max_results=10,
            )
            st.session_state[LAST_SYNC_KEY] = _now_label()
        except gmail_client.GmailError as exc:
            st.error(str(exc))
            st.session_state[OPPORTUNITIES_KEY] = None


def _scan_unlisted_applications(provider: dict, window_days: int) -> None:
    """Find application-confirmation (and referral) mail for a job this app
    doesn't already track as applied, then classify each match one at a
    time with the chosen provider - the keyword-based Gmail query is just a
    first pass, so a message only counts if the model can actually pull a
    company name out of it. Unlike _scan_applications/_scan_opportunities
    (cheap metadata-only reads), this one calls the model per match - still
    auto-run once per session (see render()), since the match count per
    scan is small (max 15, gated by the keyword query).

    The Gmail query itself doesn't exclude already-tracked companies (see
    gmail_client.build_unlisted_applications_query) - company+title
    matching against what's already tracked only happens below, once
    extraction knows the title too.

    A classification failure for one message (the provider down, timed
    out) is reported via UNLISTED_ERRORS_KEY, not folded into the same empty
    "company" a genuine non-match produces - the two used to be
    indistinguishable, which made a failed scan look identical to
    "nothing found here" with no indication anything went wrong. Every
    early return below (auth failure, Gmail error) clears
    UNLISTED_ERRORS_KEY too, so a later, unrelated scan failure never
    shows a previous scan's now-stale classification warnings next to it,
    misattributed to the current failure."""
    with st.spinner("Scanning Gmail for applications not tracked here..."):
        try:
            service = gmail_client.get_service()
        except gmail_client.GmailAuthError as exc:
            st.warning(str(exc))
            st.session_state[UNLISTED_KEY] = None
            st.session_state.pop(UNLISTED_ERRORS_KEY, None)
            return
        except gmail_client.GmailError as exc:
            st.error(str(exc))
            st.session_state[UNLISTED_KEY] = None
            st.session_state.pop(UNLISTED_ERRORS_KEY, None)
            return

        query = gmail_client.build_unlisted_applications_query(newer_than_days=window_days)
        try:
            messages = gmail_client.search_messages(query, service=service, max_results=15)
        except gmail_client.GmailError as exc:
            st.session_state[UNLISTED_KEY] = exc
            st.session_state.pop(UNLISTED_ERRORS_KEY, None)
            st.session_state[LAST_SYNC_KEY] = _now_label()
            return

    classified = []
    errors = []
    if messages:
        progress = st.progress(0.0)
        status_box = st.empty()
        for n, msg in enumerate(messages):
            status_box.text(f"Classifying: {msg['subject']}...")
            try:
                fields = job_extract.extract_fields(
                    f"{msg['subject']}\n{msg['snippet']}", model=provider["fast_model"], provider=provider["module"]
                )
            except llm_errors.LLMError as exc:
                # A real classification failure (the provider down, timed
                # out) is not the same as the model correctly finding no
                # company in this message - both used to collapse into the same empty
                # "company" and vanish from the results with no trace, which
                # made a failed scan look identical to "nothing found" (the
                # same silent-miscount shape this project has already fixed
                # elsewhere - see job_matching.gmail_alert_candidates).
                errors.append(f"{msg['subject']}: {exc}")
                progress.progress((n + 1) / len(messages))
                continue
            if not fields.get("company"):
                # Gmail's snippet is only a ~200-char preview - a verbose ATS
                # confirmation template (observed live: "We Got It: Thanks
                # for applying for Senior Software Engineer", which names the
                # company only in a body paragraph past that cutoff) reads as
                # company-less from the snippet alone and would otherwise
                # vanish here with no trace, the same silent-miscount shape
                # the LLMError branch above was already fixed for. Retry once
                # against the message's actual full body before giving up -
                # same fallback _recheck_rejection_against_full_body already
                # uses for the mirror-image rejection-keyword case. A fetch
                # failure here (expired auth, Gmail quota, a network error)
                # must not look identical to "no company past the snippet
                # either" - the same silent-miscount shape the LLMError
                # branch above exists to avoid - so it's recorded into
                # errors/UNLISTED_ERRORS_KEY the same way, rather than
                # swallowed into an empty body_text with no trace.
                try:
                    body_text = gmail_client.get_message_full_text(msg["id"], service=service)
                except gmail_client.GmailError as exc:
                    body_text = ""
                    errors.append(f"{msg['subject']} (full-body fetch failed): {exc}")
                if body_text:
                    try:
                        fields = job_extract.extract_fields(
                            f"{msg['subject']}\n{body_text}", model=provider["fast_model"], provider=provider["module"]
                        )
                    except llm_errors.LLMError as exc:
                        errors.append(f"{msg['subject']} (full-body reclassification failed): {exc}")
                        progress.progress((n + 1) / len(messages))
                        continue
            if fields.get("company") and not _application_already_tracked(fields["company"], fields.get("title", "")):
                is_referral = gmail_client.looks_like_referral(f"{msg['subject']}\n{msg['snippet']}")
                classified.append({"msg": msg, "fields": fields, "is_referral": is_referral})
            progress.progress((n + 1) / len(messages))
        progress.empty()
        status_box.empty()

    st.session_state[UNLISTED_KEY] = classified
    st.session_state[UNLISTED_ERRORS_KEY] = errors
    st.session_state[LAST_SYNC_KEY] = _now_label()


def _analyze_company(company: str, messages: list[dict], provider: dict) -> None:
    """Ask the chosen provider whether this company's emails show a status
    change, and stash the suggestion in session state - nothing is written
    to storage until the user approves it in _render_analysis."""
    applied = storage.load_applied()
    index = storage.find_record_index(applied, company)
    if index is None:
        st.session_state.setdefault(ANALYSIS_KEY, {})[company] = {
            "action": "none",
            "error": "Can't match this to a single application record (none, or more than one, "
            f"found for '{company}') - update its status manually instead.",
            "blocking": True,
        }
        return

    current_status = applied[index].get("status") or "Applied"
    applied_on = applied[index].get("date_applied") or ""
    with st.spinner(f"Asking {provider['label']} about {company}..."):
        try:
            suggestion = mail_analysis.analyze_company_mail(
                company,
                current_status,
                messages,
                applied_on=applied_on,
                model=provider["model"],
                provider=provider["module"],
            )
        except llm_errors.LLMError as exc:
            suggestion = {"action": "none", "error": str(exc), "blocking": False}
    suggestion["current_status"] = current_status
    st.session_state.setdefault(ANALYSIS_KEY, {})[company] = suggestion


def _apply_suggestion(company: str, new_status: str, current_status: str) -> bool:
    """Write the approved status change. Returns False (and leaves storage
    untouched) if the underlying record can no longer be matched, or if its
    status no longer matches current_status - either way it was edited or
    removed elsewhere between analyzing and approving, most dangerously a
    move to a final outcome (Offer/Rejected/Withdrawn) that a stale
    suggestion generated before that move would otherwise silently reverse."""
    applied = storage.load_applied()
    index = storage.find_record_index(applied, company)
    st.session_state.get(ANALYSIS_KEY, {}).pop(company, None)
    if index is None:
        return False
    if (applied[index].get("status") or "Applied") != current_status:
        return False
    if new_status == "Rejected":
        applied[index]["rejected_from_stage"] = current_status
    elif current_status == "Rejected":
        applied[index].pop("rejected_from_stage", None)
    applied[index]["status"] = new_status
    storage.save_applied(applied)
    return True


def _render_manual_status_control(company: str) -> None:
    """A direct status update for this company's application, independent
    of AI analysis - for when the user has already read the emails
    themselves and just wants to move the pipeline stage, or when the AI
    can't match the record (see the "update its status manually instead"
    message in _analyze_company)."""
    applied = storage.load_applied()
    index = storage.find_record_index(applied, company)
    if index is None:
        st.caption(
            "Can't match this to a single application record - update its status on the Applications page instead."
        )
        return

    current_status = applied[index].get("status") or "Applied"
    status_col, button_col = st.columns([3, 1])
    with status_col:
        new_status = st.selectbox(
            "Update status",
            options=storage.STATUS_OPTIONS,
            index=storage.STATUS_OPTIONS.index(current_status),
            key=f"manual_status_{company}",
            label_visibility="collapsed",
        )
    with button_col:
        if st.button("Update", key=f"manual_status_btn_{company}", disabled=new_status == current_status):
            if _apply_suggestion(company, new_status, current_status):
                st.success(f"{company} moved to {new_status}.")
            else:
                st.warning(
                    f"Couldn't update {company} - its application record changed since this page "
                    "loaded. Reload and try again."
                )
            st.rerun()


def _analyze_all_companies(companies: list[str], results: dict, provider: dict) -> None:
    """Run _analyze_company for each given company (already filtered to
    ones worth asking the chosen provider about), so the user can review
    every suggestion in one place instead of opening each company's
    expander and clicking "Analyze" one at a time."""
    analyzable = [(c, results[c]) for c in companies if isinstance(results.get(c), list) and results.get(c)]
    if not analyzable:
        return
    progress = st.progress(0.0)
    status_box = st.empty()
    for n, (company, messages) in enumerate(analyzable):
        status_box.text(f"Analyzing {company}...")
        _analyze_company(company, messages, provider)
        progress.progress((n + 1) / len(analyzable))
    progress.empty()
    status_box.empty()


def _render_pending_suggestions(final_companies: set[str]) -> None:
    """Compact, top-of-page review list of every pending "update status"
    suggestion - a short approve-or-dismiss pass over every company at
    once, instead of opening each one's expander individually. Uses its
    own widget-key suffix so it can coexist with the same suggestion also
    being shown (and actionable) inside that company's expander below.

    Excludes final_companies: a suggestion can go stale the same way the
    expander/rejection-banner results do (generated while a company was
    still active, then the company was moved to a final outcome elsewhere
    before the suggestion was approved) - without this filter it would be
    the only remaining place that stale suggestion is still shown and
    actionable, and _apply_suggestion's own current_status check would
    just make "Approve" silently fail instead of the suggestion visibly
    disappearing."""
    suggestions = st.session_state.get(ANALYSIS_KEY, {})
    pending = [c for c, s in suggestions.items() if s.get("action") == "update_status" and c not in final_companies]
    if not pending:
        return

    st.subheader(f"Needs Update ({len(pending)})")
    st.caption("Nothing is written until you approve a suggestion.")
    for company in pending:
        with st.container(border=True):
            st.markdown(f"**{company}**")
            _render_analysis(company, key_suffix="summary")
    st.divider()


def _approve_candidate(company: str, new_status: str, current_status: str) -> None:
    if _apply_suggestion(company, new_status, current_status):
        st.success(f"{company} moved to {new_status}.")
    else:
        st.warning(
            f"Couldn't update {company} - its application record changed since this "
            "suggestion was generated. Update its status manually instead."
        )
    st.rerun()


def _render_analysis(company: str, key_suffix: str = "panel") -> None:
    suggestion = st.session_state.get(ANALYSIS_KEY, {}).get(company)
    if not suggestion:
        return

    if suggestion.get("error"):
        if suggestion.get("blocking"):
            st.error(suggestion["error"])
        else:
            st.warning(suggestion["error"])
        return

    if suggestion.get("action") != "update_status":
        st.info("AI review: no status change found in these emails.")
        return

    current_status = suggestion["current_status"]
    # mail_analysis.analyze_company_mail can surface more than one candidate
    # stage when different emails for this company show different stages
    # (e.g. an older screening-call email and a separate, newer interview
    # email) - falls back to the single new_status/reason pair for any
    # older suggestion dict that predates "candidates".
    candidates = suggestion.get("candidates") or [
        {"new_status": suggestion["new_status"], "reason": suggestion.get("reason", "")}
    ]

    if len(candidates) == 1:
        new_status = candidates[0]["new_status"]
        st.info(
            f"AI suggests moving this application from **{current_status}** to "
            f"**{new_status}**: {candidates[0].get('reason', '')}"
        )
        approve_col, dismiss_col = st.columns(2)
        with approve_col:
            if st.button(f"Approve - set to {new_status}", key=f"approve_status_{company}_{key_suffix}"):
                _approve_candidate(company, new_status, current_status)
        with dismiss_col:
            if st.button("Dismiss", key=f"dismiss_status_{company}_{key_suffix}"):
                st.session_state.get(ANALYSIS_KEY, {}).pop(company, None)
                st.rerun()
        return

    st.info(
        f"AI found {len(candidates)} possible stages in these emails for this application "
        f"(currently **{current_status}**) - different emails point to different stages, pick the "
        "right one:"
    )
    for candidate in candidates:
        new_status = candidate["new_status"]
        st.caption(f"**{new_status}**: {candidate.get('reason', '')}")
        if st.button(f"Set to {new_status}", key=f"approve_status_{company}_{key_suffix}_{new_status}"):
            _approve_candidate(company, new_status, current_status)
    if st.button("Dismiss", key=f"dismiss_status_{company}_{key_suffix}"):
        st.session_state.get(ANALYSIS_KEY, {}).pop(company, None)
        st.rerun()


def _render_message(msg: dict) -> None:
    prefix = "⚠️ " if msg["looks_like_rejection"] else ""
    st.markdown(f"**{prefix}{msg['subject']}**  \n{msg['sender']} - {msg['date']}")
    st.caption(msg["snippet"])
    if msg.get("rejection_recheck_error"):
        # gmail_client.search_messages couldn't double-check this message's
        # full body for a rejection the snippet preview might be missing -
        # surface that instead of letting it look identical to "double-
        # checked, not a rejection" (see _recheck_rejection_against_full_body).
        st.caption(f"⚠️ Couldn't double-check the full message for a rejection ({msg['rejection_recheck_error']}).")
    st.divider()


def _application_already_tracked(company: str, title: str) -> bool:
    """True if this company+title is already in Saved or Applied Positions
    (case-insensitive). Deliberately keyed on company+title, not company
    alone - a company-only check is wrong here: an application-confirmation
    email is itself proof a specific job was applied to, and a company
    having some other role Saved or Applied doesn't mean *this* role is
    tracked (observed live: a company had one role Saved, and a separate
    application-confirmation email for an unrelated role was silently
    dropped as "already tracked").

    Falls back to the company-only check when `title` is blank - a
    referral or confirmation email's subject+snippet doesn't always name a
    specific role (observed live: a referral naming only the company, cut
    off before any job title), and with no title to compare, assuming
    "different role, so untracked" is the wrong direction to guess: it
    would resurface an already-tracked application as new on every scan
    rather than, at worst, miss a second real application to that company
    that happens to also arrive title-less.

    Normalizes company/title the same way JobIdentityMatcher.identity_key
    does (whitespace-collapsed, not just strip+lower), so this scan-time
    pre-filter and ingest_tracked_record's own write-time check agree on
    what counts as "the same" company/title - deliberately scoped to
    Saved/Applied only, same as that write-time check, since a posting
    only sitting in Matching Jobs isn't a reason to hide this email; see
    JobIngestionService.ingest_tracked_record's own docstring for why."""
    identity_key = _ingestion_service.identity_matcher.identity_key
    company_norm, title_norm = identity_key({"company": company, "title": title})
    if not company_norm:
        return False
    tracked = (storage.load_saved(), storage.load_applied())
    company_records = [r for records in tracked for r in records if identity_key(r)[0] == company_norm]
    if not company_records:
        return False
    if not title_norm:
        return True
    return any(identity_key(r)[1] == title_norm for r in company_records)


def _fetch_description(link: str) -> str:
    """Best-effort pull of the posting's own text for the description field,
    so fit_analysis.analyze() doesn't have to fetch it again later. Sites
    that block a plain scripted request (LinkedIn included) just come back
    empty here - see tools/description_extractor.py for backfilling those
    from a logged-in browser."""
    try:
        return fit_analysis.fetch_posting_text(link)
    except Exception:  # noqa: BLE001 - arbitrary site fetch/parse failures; best-effort per the docstring above
        return ""


def _refine_fields_from_description(fields: dict, description: str, provider: dict) -> tuple[dict, str | None]:
    """Best-effort re-extraction of company/title/location/salary from the
    one job's own posting text (fetched via its already-disambiguated
    link), which is more trustworthy than the subject+snippet guess
    extract_opportunity_fields() has to make: a digest email's body mixes
    several job cards, but the posting page it links to is about just this
    one. Falls back to the original fields whenever the posting page
    doesn't state a value, or the extraction itself fails - but a failure
    is still reported back to the caller (as the second tuple element,
    None on success) rather than silently discarded, so a real provider
    failure here doesn't look identical to "the posting just didn't state
    a value", the same collapsed-outcome problem _scan_unlisted_applications
    had to fix for its own classification failures."""
    try:
        refined = job_extract.extract_fields(description, model=provider["fast_model"], provider=provider["module"])
    except llm_errors.LLMError as exc:
        return fields, str(exc)
    merged = {
        "company": refined["company"] or fields["company"],
        "title": refined["title"] or fields["title"],
        "location": refined["location"] or fields["location"],
        "salary": refined["salary"] or fields["salary"],
    }
    # Re-check against the full posting text rather than keeping either
    # source's own "unverified" list - a value kept from the subject/snippet
    # guess still needs checking against this better, fuller source.
    merged["unverified"] = job_extract.unverified_fields(merged, description)
    return merged, None


def _add_opportunity_as_saved(msg: dict, provider: dict) -> tuple[str, bool]:
    """Pull company/title/location/salary out of a job-alert email and add
    it as a new Saved Position, via job_extract.extract_opportunity_fields()
    (not extract_fields() - a job-alert's subject+snippet isn't a pasted job
    posting, and feeding it through that generic path was the source of a
    real bug: Gmail's snippet for a Glassdoor digest alert is the hidden
    preheader text, which names a *different* job card's company than the
    one the subject/this email is actually about - see
    extract_opportunity_fields's docstring). The job-posting link isn't in
    that metadata+snippet (search_messages never reads the body), so it's
    fetched separately via gmail_client.get_message_link() - a one-off
    full-body read of just this message, done only because the user chose
    to add it. If that lookup finds nothing, the record is still added with
    an empty link for the user to fill in; if the lookup itself fails (auth,
    API, an unexpected body shape), the record is still added the same way,
    but the failure is recorded under OPPORTUNITY_LINK_ERROR_KEY instead of
    looking identical to "no link in this email" - the same fix applied to
    job_matching.gmail_alert_candidates's equivalent lookup. Once the link is
    known, its posting text is fetched for the description field and,
    unlike the digest email body, is about this one job only - so it's
    used to refine the subject/snippet-based fields too (see
    _refine_fields_from_description) - a failure there does not raise (the
    record is still added with the subject/snippet-based fields); it's
    recorded under OPPORTUNITY_REFINE_ERROR_KEY instead, so the caller can
    tell "refinement found nothing new" apart from "refinement failed"
    rather than the two looking identical. Raises llm_errors.LLMError on
    failure to extract fields from the subject/snippet itself; writes
    nothing to storage or session state in that case. Does not rerun -
    callers (single or bulk) decide when to do that.

    Returns (company, was_added) - was_added is False, and nothing is
    written, in two distinct cases: this exact posting is already tracked
    (by link, or by company+title when either side has no link - via
    JobIdentityMatcher.find_tracked, which this duplicate check goes
    through; never merely because the *company* is already tracked
    elsewhere, so a distinct second role at an already-tracked company must
    still be added), or extraction found no usable company at all. Note
    this module's other, status-lookup call sites (_analyze_company,
    _apply_suggestion, _render_manual_status_control) still go through
    storage.find_record_index instead, called there with company only (no
    title argument) - a plainer, company-only rule, ambiguous (returns
    None) whenever more than one Applied record shares that company.
    JobIdentityMatcher is not yet the sole identity check in this file.
    Callers tell the two apart via the session-state action this
    method records ("skipped" vs "invalid"), not via `company`, which is
    returned either way."""
    fields = job_extract.extract_opportunity_fields(
        msg["subject"], msg["snippet"], model=provider["fast_model"], provider=provider["module"]
    )
    company = fields["company"]

    link_error = None
    try:
        # Best-effort - a failure here (auth, API, or an unexpected shape
        # in a real-world email body) must never block adding the position
        # itself, so it falls back to an empty link rather than raising. But
        # unlike get_message_link's own "no link found in this body" (which
        # it returns as "", not an exception), a real failure here is
        # recorded under OPPORTUNITY_LINK_ERROR_KEY instead of being
        # silently folded into that same "" - see job_matching.
        # gmail_alert_candidates for the same fix applied there first.
        link = gmail_client.get_message_link(msg["id"], company=company, title=fields["title"])
    except Exception as exc:  # noqa: BLE001 - auth/API/shape errors; best-effort per the comment above
        link = ""
        link_error = str(exc)

    description = _fetch_description(link)
    refine_error = None
    if description:
        fields, refine_error = _refine_fields_from_description(fields, description, provider)

    candidate = {
        "company": fields["company"],
        "title": fields["title"],
        "link": link,
        "location": fields["location"],
        "salary": fields["salary"],
        "notes": f"From job-alert email: {msg['subject']}",
        "description": description,
    }
    result = _ingestion_service.ingest_tracked_record(
        candidate, "saved", _ingestion_service.validator.build_saved_record
    )
    if not result["added"]:
        # "invalid" (no usable company - extraction missed it) and
        # "already_tracked" are different outcomes and must not share a
        # caption: the first means nothing anywhere is tracking this
        # posting, the second means it already is.
        action = "invalid" if result["reason"] == "invalid" else "skipped"
        st.session_state.setdefault(OPPORTUNITY_ACTIONS_KEY, {})[msg["id"]] = action
        if result["already_tracked_in"]:
            st.session_state.setdefault(OPPORTUNITY_TRACKED_IN_KEY, {})[msg["id"]] = result["already_tracked_in"]
        return fields["company"], False
    st.session_state.setdefault(OPPORTUNITY_ACTIONS_KEY, {})[msg["id"]] = "added"
    if fields.get("unverified"):
        st.session_state.setdefault(OPPORTUNITY_UNVERIFIED_KEY, {})[msg["id"]] = fields["unverified"]
    if refine_error:
        st.session_state.setdefault(OPPORTUNITY_REFINE_ERROR_KEY, {})[msg["id"]] = refine_error
    if link_error:
        st.session_state.setdefault(OPPORTUNITY_LINK_ERROR_KEY, {})[msg["id"]] = link_error
    return fields["company"], True


def _add_all_opportunities(opportunities: list[dict], provider: dict) -> None:
    """Add every not-yet-handled job-alert email as a Saved Position in one
    pass, so the user doesn't have to click "Add to Saved Positions" on
    each one individually."""
    pending = [
        msg
        for msg in opportunities
        if st.session_state.get(OPPORTUNITY_ACTIONS_KEY, {}).get(msg["id"])
        not in ("added", "dismissed", "skipped", "invalid")
    ]
    if not pending:
        return

    progress = st.progress(0.0)
    status_box = st.empty()
    errors = []
    added_count = 0
    skipped_count = 0
    invalid_count = 0
    for n, msg in enumerate(pending):
        status_box.text(f"Adding {msg['subject']}...")
        try:
            _, added = _add_opportunity_as_saved(msg, provider)
        except llm_errors.LLMError as exc:
            errors.append(f"{msg['subject']}: {exc}")
        else:
            if added:
                # A refine-step failure (if any) was already recorded under
                # OPPORTUNITY_REFINE_ERROR_KEY by _add_opportunity_as_saved -
                # _render_opportunity reads it back from session state (which
                # survives the st.rerun() below, unlike a message drawn here)
                # to caption this specific position once the list redraws.
                added_count += 1
            elif st.session_state.get(OPPORTUNITY_ACTIONS_KEY, {}).get(msg["id"]) == "invalid":
                invalid_count += 1
            else:
                skipped_count += 1
        progress.progress((n + 1) / len(pending))
    progress.empty()
    status_box.empty()

    for error in errors:
        st.warning(error)
    if added_count:
        st.success(f"Added {added_count} of {len(pending)} job alert(s) to Saved Positions.")
    if skipped_count:
        plural = "" if skipped_count == 1 else "s"
        st.info(f"Skipped {skipped_count} already-tracked job alert{plural}.")
    if invalid_count:
        plural = "" if invalid_count == 1 else "s"
        st.info(f"Couldn't identify a company for {invalid_count} job alert{plural} - not added.")
    st.rerun()


def _render_opportunity(msg: dict, provider: dict) -> None:
    _render_message(msg)
    action = st.session_state.get(OPPORTUNITY_ACTIONS_KEY, {}).get(msg["id"])
    if action == "added":
        unverified = st.session_state.get(OPPORTUNITY_UNVERIFIED_KEY, {}).get(msg["id"])
        refine_error = st.session_state.get(OPPORTUNITY_REFINE_ERROR_KEY, {}).get(msg["id"])
        link_error = st.session_state.get(OPPORTUNITY_LINK_ERROR_KEY, {}).get(msg["id"])
        # unverified, refine_error and link_error are independent outcomes
        # (unverified fields can come from the posting page too, after a
        # successful refine) and must all surface when set - an elif here
        # would silently drop one behind another, the exact collapsed-
        # outcome bug this was meant to fix.
        parts = []
        if link_error:
            parts.append(f"couldn't fetch the posting link from this email ({link_error})")
        if refine_error:
            parts.append(f"with the email's own fields only - couldn't refine from the posting page ({refine_error})")
        if unverified:
            parts.append(f"couldn't verify {', '.join(unverified)} against the source text; worth a second look")
        if parts:
            st.caption("Added to Saved Positions " + "; ".join(parts) + ".")
        else:
            st.caption("Added to Saved Positions.")
        return
    if action == "skipped":
        tracked_in = st.session_state.get(OPPORTUNITY_TRACKED_IN_KEY, {}).get(msg["id"])
        st.caption(_already_tracked_warning("This company", {"already_tracked_in": tracked_in}))
        return
    if action == "invalid":
        st.caption("Couldn't identify a company for this posting - not added.")
        return
    if action == "dismissed":
        st.caption("Dismissed.")
        return

    st.caption("Not yet tracked - add it as a new saved position, or dismiss it.")
    add_col, dismiss_col = st.columns(2)
    with add_col:
        if st.button(f"Add to Saved Positions ({provider['fast_label']})", key=f"add_opportunity_{msg['id']}"):
            try:
                with st.spinner(f"Extracting fields with {provider['fast_label']}..."):
                    company, added = _add_opportunity_as_saved(msg, provider)
            except llm_errors.LLMError as exc:
                st.error(str(exc))
            else:
                # The session-state action set inside _add_opportunity_as_
                # saved (above) is the real record of what happened -
                # read it back instead of guessing from `added` alone, so
                # this transient message agrees with the persisted caption
                # above rather than collapsing "invalid" into "already
                # tracked" the same way the bug this fixed did.
                if added:
                    st.success(f"Added {company or 'position'} to Saved Positions.")
                elif st.session_state.get(OPPORTUNITY_ACTIONS_KEY, {}).get(msg["id"]) == "invalid":
                    st.info("Couldn't identify a company for this posting - not added.")
                else:
                    tracked_in = st.session_state.get(OPPORTUNITY_TRACKED_IN_KEY, {}).get(msg["id"])
                    st.info(_already_tracked_warning(company or "This company", {"already_tracked_in": tracked_in}))
                st.rerun()
    with dismiss_col:
        if st.button("Dismiss", key=f"dismiss_opportunity_{msg['id']}"):
            st.session_state.setdefault(OPPORTUNITY_ACTIONS_KEY, {})[msg["id"]] = "dismissed"
            st.rerun()


def _add_unlisted_as_applied(item: dict) -> bool:
    """Add an untracked application straight into Applied Positions - unlike
    a job-alert opportunity (not yet applied to), this email is itself
    confirmation the application was already sent. Best-effort fetches the
    job posting link out of the message body (see
    gmail_client.get_message_link); falls back to an empty link if that
    finds nothing, or if the lookup itself fails - in the failure case the
    record is still added, but the failure is recorded under
    UNLISTED_LINK_ERROR_KEY instead of looking identical to "no link in
    this email" (same fix as _add_opportunity_as_saved above). Returns
    whether it was actually added - False when _application_already_
    tracked's screen at scan time has gone stale (another path tracked the
    same company+title since)."""
    msg, fields = item["msg"], item["fields"]
    link_error = None
    try:
        # Best-effort, same as _add_opportunity_as_saved - never block
        # adding the position over a link-lookup failure, but don't let a
        # real failure look identical to "no link in this email" either -
        # see UNLISTED_LINK_ERROR_KEY below.
        link = gmail_client.get_message_link(msg["id"], company=fields["company"], title=fields["title"])
    except Exception as exc:  # noqa: BLE001 - same as _add_opportunity_as_saved above
        link = ""
        link_error = str(exc)
    today = dt.date.today().isoformat()
    candidate = {
        "company": fields["company"],
        "title": fields["title"],
        "link": link,
        "location": fields["location"],
        "salary": fields["salary"],
        "date_saved": today,
        "date_applied": today,
        "status": "Applied",
        "notes": f"From job-application email: {msg['subject']}",
        "description": _fetch_description(link),
    }
    result = _ingestion_service.ingest_tracked_record(
        candidate, "applied", _ingestion_service.validator.build_applied_record
    )
    if result["added"]:
        action = "added"
        if link_error:
            st.session_state.setdefault(UNLISTED_LINK_ERROR_KEY, {})[msg["id"]] = link_error
    elif result["reason"] == "invalid":
        action = "invalid"
    else:
        action = "skipped"
        st.session_state.setdefault(UNLISTED_TRACKED_IN_KEY, {})[msg["id"]] = result["already_tracked_in"]
    st.session_state.setdefault(UNLISTED_ACTIONS_KEY, {})[msg["id"]] = action
    return result["added"]


@st.dialog("Referral email")
def _confirm_referral_dialog(item: dict) -> None:
    """A referral means a colleague submitted you, not that you applied -
    gated behind a confirmation popup instead of the usual one-click "Add
    to Applied Positions" so it isn't mistaken for a real application by
    default (see REFERRAL_PHRASES in gmail_client)."""
    msg, fields = item["msg"], item["fields"]
    st.write(
        f"This looks like a referral to **{fields['company']}** - a colleague submitted you for an "
        "opportunity, which isn't the same as you having applied yet."
    )
    add_col, dismiss_col = st.columns(2)
    with add_col:
        if st.button("Add to Applied Positions anyway", key=f"confirm_referral_add_{msg['id']}", type="primary"):
            added = _add_unlisted_as_applied(item)
            if added:
                st.success(f"Added {fields['company']} to Applied Positions.")
            elif st.session_state.get(UNLISTED_ACTIONS_KEY, {}).get(msg["id"]) == "invalid":
                st.info("Couldn't identify a company for this application - not added.")
            else:
                tracked_in = st.session_state.get(UNLISTED_TRACKED_IN_KEY, {}).get(msg["id"])
                st.info(_already_tracked_warning(fields["company"], {"already_tracked_in": tracked_in}))
            st.rerun()
    with dismiss_col:
        if st.button("Dismiss (do nothing)", key=f"confirm_referral_dismiss_{msg['id']}"):
            st.session_state.setdefault(UNLISTED_ACTIONS_KEY, {})[msg["id"]] = "dismissed"
            st.rerun()


def _render_unlisted_application(item: dict) -> None:
    msg, fields = item["msg"], item["fields"]
    _render_message(msg)
    action = st.session_state.get(UNLISTED_ACTIONS_KEY, {}).get(msg["id"])
    if action == "added":
        link_error = st.session_state.get(UNLISTED_LINK_ERROR_KEY, {}).get(msg["id"])
        parts = []
        if link_error:
            parts.append(f"couldn't fetch the posting link from this email ({link_error})")
        if fields.get("unverified"):
            parts.append(
                f"couldn't verify {', '.join(fields['unverified'])} against the source text; worth a second look"
            )
        if parts:
            st.caption(f"Added to Applied Positions as {fields['company']} - " + "; ".join(parts) + ".")
        else:
            st.caption(f"Added to Applied Positions as {fields['company']}.")
        return
    if action == "dismissed":
        st.caption("Dismissed.")
        return
    if action == "skipped":
        tracked_in = st.session_state.get(UNLISTED_TRACKED_IN_KEY, {}).get(msg["id"])
        st.caption(_already_tracked_warning(fields["company"], {"already_tracked_in": tracked_in}))
        return
    if action == "invalid":
        st.caption("Couldn't identify a company for this application - not added.")
        return

    if item.get("is_referral"):
        st.caption(f"Referral to **{fields['company']}** - a colleague submitted you; not a confirmed application.")
        if st.button("Review referral", key=f"review_referral_{msg['id']}"):
            _confirm_referral_dialog(item)
        return

    st.caption(f"Looks like an application to **{fields['company']}** that isn't tracked here yet.")
    add_col, dismiss_col = st.columns(2)
    with add_col:
        if st.button("Add to Applied Positions", key=f"add_unlisted_{msg['id']}"):
            added = _add_unlisted_as_applied(item)
            if added:
                st.success(f"Added {fields['company']} to Applied Positions.")
            elif st.session_state.get(UNLISTED_ACTIONS_KEY, {}).get(msg["id"]) == "invalid":
                st.info("Couldn't identify a company for this application - not added.")
            else:
                tracked_in = st.session_state.get(UNLISTED_TRACKED_IN_KEY, {}).get(msg["id"])
                st.info(_already_tracked_warning(fields["company"], {"already_tracked_in": tracked_in}))
            st.rerun()
    with dismiss_col:
        if st.button("Dismiss", key=f"dismiss_unlisted_{msg['id']}"):
            st.session_state.setdefault(UNLISTED_ACTIONS_KEY, {})[msg["id"]] = "dismissed"
            st.rerun()


def render() -> None:
    st.markdown('<div class="jh-page-title">Mail Inbox</div>', unsafe_allow_html=True)
    st.caption(
        "Read-only: scans Gmail for messages about your applied companies, for new "
        "job-alert emails, and for applications you haven't added here yet. This view "
        "never sends, modifies, or deletes email."
    )
    _render_reset_setup_control()

    if not gmail_client.is_connected():
        _render_connect_section()
        return

    _render_status_bar()
    provider = llm_providers.render_picker(key="mail_llm_provider")
    window_days = st.number_input(
        "Scan window (days)",
        min_value=1,
        max_value=90,
        value=DEFAULT_SCAN_WINDOW_DAYS,
        key=SCAN_WINDOW_DAYS_KEY,
        help=(
            "How far back each Gmail scan below looks. A wider window can hit Gmail's "
            "per-minute search quota faster, since this app scans separately per tracked "
            "company."
        ),
    )

    applied = storage.load_applied()
    companies = sorted({(r.get("company") or "").strip() for r in applied if (r.get("company") or "").strip()})

    # A company every one of whose applications is already at a final
    # outcome (Offer/Rejected/Withdrawn) has nowhere left for mail to move
    # anything to, so it's excluded from Gmail scanning entirely (not just
    # hidden after the fact) - that's the expensive part, and the app's own
    # scan-window help text already warns about Gmail's per-minute search
    # quota. Checked across *every* record for the company, not just
    # "exactly one" - a company can have two applications (different
    # roles), and it's only truly done once all of them are - a single
    # still-active role must keep the whole company scanned and analyzable
    # even if another role there was already rejected.
    company_statuses: dict[str, list[str]] = {}
    for r in applied:
        c = (r.get("company") or "").strip()
        if c:
            company_statuses.setdefault(c, []).append(r.get("status") or "Applied")
    final_companies = {
        c for c, statuses in company_statuses.items() if all(s in storage.OUTCOME_STATUSES for s in statuses)
    }
    scan_companies = [c for c in companies if c not in final_companies]

    # Auto-scan once per session as soon as Gmail is connected, so results
    # (and any rejection/opportunity/untracked-application alerts) show up
    # without a manual click.
    if companies and SCAN_RESULTS_KEY not in st.session_state:
        _scan_applications(scan_companies, window_days)
    if OPPORTUNITIES_KEY not in st.session_state:
        _scan_opportunities(window_days)
    if UNLISTED_KEY not in st.session_state:
        _scan_unlisted_applications(provider, window_days)

    col1, col2, col3 = st.columns(3)
    with col1:
        if companies and st.button("Rescan applications", key="scan_gmail_btn"):
            _scan_applications(scan_companies, window_days)
    with col2:
        if st.button("Rescan job alerts", key="scan_opportunities_btn"):
            _scan_opportunities(window_days)
    with col3:
        if st.button(f"Rescan untracked applications ({provider['fast_label']})", key="scan_unlisted_btn"):
            _scan_unlisted_applications(provider, window_days)

    # Rendered after any scan above has had a chance to run this pass, so a
    # fresh sync shows up immediately instead of a run behind.
    last_sync = st.session_state.get(LAST_SYNC_KEY)
    if last_sync:
        st.caption(f"Last synced {last_sync}")

    results = st.session_state.get(SCAN_RESULTS_KEY)
    opportunities = st.session_state.get(OPPORTUNITIES_KEY)

    # Excludes final_companies: a company already fully at a final outcome
    # (most commonly Rejected, which is exactly what Gmail's rejection
    # keywords match) is hidden from "Application updates" below, so a
    # rejection email still sitting in its stale scan result would
    # otherwise point this banner at a row that no longer renders, and keep
    # it showing forever for an application that's already settled.
    rejection_count = sum(
        1
        for company, company_result in (results or {}).items()
        if company not in final_companies and isinstance(company_result, list)
        for msg in company_result
        if msg["looks_like_rejection"]
    )
    if rejection_count:
        st.warning(f"{rejection_count} email(s) below look like a rejection - take a look.")
    if isinstance(opportunities, list) and opportunities:
        st.info(f"{len(opportunities)} new job-alert email(s) found below.")

    unlisted = st.session_state.get(UNLISTED_KEY)
    for error in st.session_state.get(UNLISTED_ERRORS_KEY, []):
        st.warning(error)
    if isinstance(unlisted, Exception):
        st.error(str(unlisted))
    elif isinstance(unlisted, list):
        pending_unlisted = [
            item
            for item in unlisted
            if st.session_state.get(UNLISTED_ACTIONS_KEY, {}).get(item["msg"]["id"])
            not in ("added", "dismissed", "skipped", "invalid")
        ]
        st.subheader(f"Untracked applications ({len(pending_unlisted)})")
        if not unlisted:
            st.caption("No untracked application emails found.")
        elif not pending_unlisted:
            st.caption("All clear - every match here has been added, dismissed, or already tracked.")
        else:
            st.caption("Application emails for companies not yet in Saved or Applied Positions.")
            for item in unlisted:
                with st.container(border=True):
                    _render_unlisted_application(item)
        st.divider()

    if not companies:
        st.info("No applied positions yet - add some on the Applied Positions page.")
    elif results is not None:
        # results is a dict (possibly empty, if every company was excluded
        # from scanning above as a final_companies member) once a scan has
        # actually run; checking "is not None" rather than truthiness keeps
        # this branch - and the "N completed compan(y/ies) hidden" caption
        # below - showing even when every tracked company is done.

        # A completed company (every application at a final outcome) has
        # nothing left to report here - hidden from this section entirely,
        # not just skipped by "Analyze all" above, so a long-settled
        # application doesn't clutter the list with a "No matching emails
        # found" (or a stale old thread Gmail still matches) row forever.
        # This also hides _render_manual_status_control for it - the
        # Applications page's Table view (applied_view.render) still has an
        # editable Status column covering every status, including a
        # reconsideration moving a company back off Rejected/Offer/
        # Withdrawn, so that control isn't lost, just relocated.
        hidden_count = len(companies) - len(scan_companies)

        analyzable_companies = [c for c in scan_companies if isinstance(results.get(c), list) and results.get(c)]
        companies_with_mail = sum(1 for c in scan_companies if isinstance(results.get(c), list) and results.get(c))
        st.subheader(f"Application updates ({companies_with_mail})")
        if hidden_count:
            plural = "y" if hidden_count == 1 else "ies"
            st.caption(f"{hidden_count} completed compan{plural} hidden - nothing left for mail to update.")

        if analyzable_companies and st.button(
            f"Analyze all applications ({provider['label']})", key="analyze_all_mail_btn"
        ):
            _analyze_all_companies(analyzable_companies, results, provider)

        _render_pending_suggestions(final_companies)

        for company in scan_companies:
            company_result = results.get(company)
            with st.expander(company):
                if company not in results:
                    # Not a real scan result - Gmail has never actually been
                    # queried for this company, either because it was
                    # excluded as a final_companies member the last time a
                    # scan ran and has since been reconsidered back to an
                    # active status, or because it's newly tracked since
                    # that scan. Must not show the same "No matching emails
                    # found." caption a real empty scan gets, which would
                    # read as a false negative.
                    st.caption("Not scanned yet - click Rescan applications above.")
                elif isinstance(company_result, Exception):
                    st.error(str(company_result))
                elif not company_result:
                    st.caption("No matching emails found.")
                else:
                    for msg in company_result:
                        _render_message(msg)
                    if st.button(
                        f"Analyze ({provider['label']})",
                        key=f"analyze_mail_{company}",
                    ):
                        _analyze_company(company, company_result, provider)
                    _render_analysis(company)
                st.divider()
                _render_manual_status_control(company)

    if isinstance(opportunities, Exception):
        st.error(str(opportunities))
    elif isinstance(opportunities, list):
        st.subheader(f"New opportunities ({len(opportunities)})")
        if not opportunities:
            st.caption("No new job-alert emails found.")
        else:
            pending_opportunities = [
                msg
                for msg in opportunities
                if st.session_state.get(OPPORTUNITY_ACTIONS_KEY, {}).get(msg["id"])
                not in ("added", "dismissed", "skipped", "invalid")
            ]
            if pending_opportunities and st.button(
                f"Save all as Saved Positions ({provider['fast_label']})", key="add_all_opportunities_btn"
            ):
                _add_all_opportunities(pending_opportunities, provider)
            for msg in opportunities:
                _render_opportunity(msg, provider)
