import datetime as dt

from cryptography.fernet import Fernet
from streamlit.testing.v1 import AppTest

from src import fit_analysis, gmail_client, job_extract, llm_errors, mail_analysis, ollama_client, storage


def _render_mail():
    from src import mail_view

    mail_view.render()


def _connect() -> None:
    """Mark Gmail as already connected for tests that only care about the
    post-connect scan flow."""
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.token_file().write_text("{}", encoding="utf-8")


def _configure_app(monkeypatch) -> None:
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(gmail_client.CLIENT_SECRET_ENV_VAR, "client-secret")
    monkeypatch.setenv(gmail_client.TOKEN_ENCRYPTION_KEY_ENV_VAR, Fernet.generate_key().decode())


def _fake_authorize_button(results: dict | None = None):
    """Stand in for mail_view._authorize_button, whose real implementation
    drives a browser popup via a custom Streamlit component that AppTest
    can't click. Tests instead control what a completed (or not-yet-
    completed) popup would return, keyed by the component `key` ("
    connect_gmail_oauth" / "reconnect_gmail_oauth") - defaulting to "not
    clicked yet" (None). A configured result is consumed (popped) on first
    return, like the real component's result does after a popup completes -
    otherwise a rerun after a successful connect would "click" the same
    button again on every subsequent run and loop forever."""
    results = dict(results or {})

    def _fake(label, key):
        return results.pop(key, None)

    return _fake


def test_shows_connect_with_google_button_when_not_connected(monkeypatch):
    _configure_app(monkeypatch)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Connect Gmail" in s.value for s in at.subheader)
    assert not at.text_input
    assert not any("Google Cloud Console" in c.value for c in at.caption)


def test_shows_friendly_error_when_app_not_configured():
    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("app owner" in e.value for e in at.error)
    assert not any("Google Cloud Console" in e.value for e in at.error)


def test_connect_popup_result_saves_token_and_reaches_connected_state(monkeypatch):
    _configure_app(monkeypatch)
    from src import mail_view

    monkeypatch.setattr(
        mail_view,
        "_authorize_button",
        _fake_authorize_button({"connect_gmail_oauth": {"token": {"access_token": "at1", "refresh_token": "rt1"}}}),
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert gmail_client.token_file().exists()


def test_connect_popup_shows_friendly_error_when_no_refresh_token(monkeypatch):
    _configure_app(monkeypatch)
    from src import mail_view

    monkeypatch.setattr(
        mail_view,
        "_authorize_button",
        _fake_authorize_button({"connect_gmail_oauth": {"token": {"access_token": "at1"}}}),
    )

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("refresh token" in e.value for e in at.error)
    assert not gmail_client.token_file().exists()


def test_status_bar_shows_connected_email(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("me@gmail.com" in c.value for c in at.caption)
    assert any(b.label == "Disconnect Gmail" for b in at.button)


def test_llm_provider_picker_defaults_to_local_ollama(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert at.selectbox(key="mail_llm_provider").value == "Local (Ollama)"


def test_selecting_claude_routes_untracked_scan_through_anthropic_client_fast_tier(monkeypatch):
    # Same gap as matches_view.py/saved_view.py's analogous tests, plus this
    # page's own model-tier concern: extraction must use the provider's
    # *fast* tier (provider["fast_model"]), not its fit-scoring quality tier
    # - for Claude/ChatGPT those happen to be equal, so this only proves the
    # routing; see test_job_extract.py/test_mail_analysis.py for the
    # Ollama-tier distinction itself.
    from src import anthropic_client

    _connect_for_unlisted_scan(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    def fake_search(query, service=None, max_results=5):
        if "thank you for applying" in query:
            return [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    calls = []
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: (
            calls.append((model, provider))
            or {
                "company": "",
                "title": "",
                "location": "",
                "salary": "",
            }
        ),
    )

    # The page auto-scans once per session as soon as Gmail connects (with
    # whatever provider is selected at that point - still Ollama, the
    # picker's default, since this is the render's first pass); only the
    # explicit rescan click below happens after Claude is selected, so
    # that's the call this test is actually about.
    at = AppTest.from_function(_render_mail).run()
    at.selectbox(key="mail_llm_provider").select("Claude").run()
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert calls[-1] == (anthropic_client.DEFAULT_MODEL, anthropic_client)


def test_analyze_uses_the_quality_tier_not_the_fast_tier(monkeypatch):
    # Mail-thread classification (the "Analyze"/"Analyze all" buttons) must
    # route through provider["model"] (Ollama: qwen3.5:9b), not
    # provider["fast_model"] (qwen3.5:4b) - see mail_analysis.DEFAULT_MODEL's
    # own comment for why the 4b tier was dropped for this judgment-call
    # task. For Claude/ChatGPT "model"/"fast_model" are the same value, so
    # this only proves the routing for the provider where the two tiers
    # actually differ.
    _connect_with_acme_email(monkeypatch)

    calls = []

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        calls.append((model, provider))
        return {"action": "none", "new_status": "", "reason": ""}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()

    assert not at.exception
    assert calls[-1] == (ollama_client.DEFAULT_MODEL, ollama_client)


def test_status_bar_degrades_gracefully_when_profile_lookup_fails(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")

    def fake_get_connected_email(service=None):
        raise gmail_client.GmailError("quota exceeded")

    monkeypatch.setattr(gmail_client, "get_connected_email", fake_get_connected_email)
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any(c.value == "Connected" for c in at.caption)


def test_reconnect_popup_result_reruns_and_stays_connected(monkeypatch):
    _connect()
    _configure_app(monkeypatch)
    from src import mail_view

    monkeypatch.setattr(
        mail_view,
        "_authorize_button",
        _fake_authorize_button({"reconnect_gmail_oauth": {"token": {"access_token": "at2", "refresh_token": "rt2"}}}),
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    decrypted = gmail_client._fernet().decrypt(gmail_client.token_file().read_bytes())
    assert "rt2" in decrypted.decode("utf-8")


def test_disconnect_button_opens_confirmation_dialog_without_disconnecting(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()
    at.button(key="disconnect_gmail_btn").click().run()

    assert not at.exception
    # Still connected - a single click only opens the confirmation dialog,
    # it doesn't disconnect yet (see mail_view._confirm_disconnect_dialog).
    assert gmail_client.token_file().exists()
    assert at.button(key="confirm_disconnect_gmail_btn") is not None


def test_disconnect_gmail_calls_gmail_client_disconnect(monkeypatch):
    from src import mail_view

    calls = []
    monkeypatch.setattr(gmail_client, "disconnect", lambda: calls.append(True))

    mail_view._disconnect_gmail()

    assert calls == [True]


def test_shows_placeholder_when_no_applied_positions(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("No applied positions yet" in i.value for i in at.info)
    assert not any(b.key == "scan_gmail_btn" for b in at.button)


def test_auto_scans_on_first_render_without_a_button_click(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Applied"},
            {"company": "Globex", "title": "Frontend", "status": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_search(query, service=None, max_results=5):
        if query.startswith('subject:"Acme"'):
            return [
                {
                    "id": "1",
                    "thread_id": "t1",
                    "subject": "Update on your application",
                    "sender": "hr@acme.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Unfortunately, we will not be moving forward.",
                    "looks_like_rejection": True,
                }
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    # Results are already visible without clicking "Rescan applications".
    assert any("look like a rejection" in w.value for w in at.warning)
    assert any("Update on your application" in m.value for m in at.markdown)
    assert any("No matching emails found." in c.value for c in at.caption)
    # A sync timestamp was recorded after the auto-scan.
    assert any("Last synced" in c.value for c in at.caption)


def test_rejection_recheck_failure_is_surfaced_not_silent(monkeypatch):
    """When gmail_client.search_messages couldn't double-check a message's
    full body for a rejection (see rejection_recheck_error), _render_message
    must say so - not let it look identical to "double-checked, not a
    rejection", the exact silent-failure shape _recheck_rejection_against_
    full_body exists to avoid."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_search(query, service=None, max_results=5):
        if query.startswith('subject:"Acme"'):
            return [
                {
                    "id": "1",
                    "thread_id": "t1",
                    "subject": "Update on your application",
                    "sender": "hr@acme.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Thanks for your patience.",
                    "looks_like_rejection": False,
                    "rejection_recheck_error": "Could not read message 1: quota exceeded",
                }
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Couldn't double-check" in c.value and "quota exceeded" in c.value for c in at.caption)


def test_applied_company_with_a_domain_shaped_name_matches_mail_naming_it_plainly(monkeypatch):
    """Regression guard, end to end through render(): a company saved as
    its own domain (e.g. "Koda.security") isn't necessarily spelled that
    way in real mail about it - observed live, Koda's own calendar-invite
    pair (an "update" and the original "invite", Google Calendar's usual
    shape for a rescheduled event) names it in the subject as plain "Koda",
    never "Koda.security". build_company_query's dot-fallback (see
    test_gmail_client.py) has to actually reach this far: the per-company
    scan must surface both emails, not just the query string containing the
    right pieces. Contact details are genericized; the Hebrew subject shape
    (Google Calendar's own invite/update wording) is kept as observed,
    since that irregular shape - not just the sender's name - is what
    originally made this matter."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Koda.security", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_search(query, service=None, max_results=5):
        # The real emails' subjects only ever say "Koda", never
        # "Koda.security" - this only matches because of the dot-fallback
        # term, the same way Gmail would match subject:"Koda" against them.
        if 'subject:"Koda"' in query:
            return [
                {
                    "id": "1",
                    "thread_id": "t1",
                    "subject": (
                        "עדכון הזמנה משולח לא מוכר: Koda- Screening Interview, "
                        "יום א׳ 22 בנוב׳ 2026, 9:30 AM - 10 AM (GMT+2) (someone@example.com)"
                    ),
                    "sender": "HR <hr@koda.security>",
                    "date": "Wed, 18 Nov 2026 08:49:57 +0000",
                    "snippet": "האירוע עודכן.",
                    "looks_like_rejection": False,
                },
                {
                    "id": "2",
                    "thread_id": "t1",
                    "subject": (
                        "הזמנה משולח לא מוכר: Koda- Screening Interview, "
                        "יום א׳ 22 בנוב׳ 2026, 9:30 AM - 10 AM (GMT+2) (someone@example.com)"
                    ),
                    "sender": "HR <hr@koda.security>",
                    "date": "Wed, 18 Nov 2026 08:49:04 +0000",
                    "snippet": "האירוע הזה עדיין לא נמצא ביומן שלך.",
                    "looks_like_rejection": False,
                },
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("עדכון הזמנה משולח לא מוכר: Koda- Screening Interview" in m.value for m in at.markdown)
    assert any(m.value.startswith("**הזמנה משולח לא מוכר: Koda- Screening Interview") for m in at.markdown)
    assert not any("No matching emails found." in c.value for c in at.caption)


def test_scan_shows_auth_warning_when_token_invalid(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_get_service():
        raise gmail_client.GmailAuthError('Click "Reconnect" on the Mail Tracking page.')

    monkeypatch.setattr(gmail_client, "get_service", fake_get_service)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Reconnect" in w.value for w in at.warning)


def test_rescan_applications_button_triggers_another_scan(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    call_count = {"acme": 0}

    def fake_search(query, service=None, max_results=5):
        if query.startswith('subject:"Acme"'):
            call_count["acme"] += 1
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()
    assert call_count["acme"] == 1  # auto-scanned once on first render

    at.button(key="scan_gmail_btn").click().run()

    assert not at.exception
    assert call_count["acme"] == 2


def test_per_company_scan_requests_more_than_the_search_default(monkeypatch):
    """gmail_client.search_messages defaults max_results to 5 - fine for the
    opportunities/unlisted scans, which pass their own higher limit
    explicitly, but the per-company scan used to call it with no override at
    all and silently inherit that default. A company with a long interview
    thread (calendar invites, recap emails, a status update) can easily have
    more than 5 matching messages; losing the oldest ones meant
    analyze_company_mail never saw them. Regression for that silent cap."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    seen_max_results = {}

    def fake_search(query, service=None, max_results=5):
        if query.startswith('subject:"Acme"'):
            seen_max_results["acme"] = max_results
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert seen_max_results["acme"] > 5


def test_new_opportunities_section_auto_scans_and_shows_alert_banner(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_search(query, service=None, max_results=5):
        return [
            {
                "id": "1",
                "thread_id": "t1",
                "subject": "Backend Engineer at Acme",
                "sender": "LinkedIn Job Alerts",
                "date": "Mon, 1 Jan 2026",
                "snippet": "New job alert",
                "looks_like_rejection": False,
            }
        ]

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)
    # The same fake_search also feeds the untracked-applications auto-scan
    # (it ignores the query), so extract_fields must be mocked here too -
    # otherwise that scan hits the real Ollama client and hangs.
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "",
            "title": "",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("new job-alert email" in i.value for i in at.info)
    assert any("Backend Engineer at Acme" in m.value for m in at.markdown)


def test_new_opportunities_shows_placeholder_when_none_found(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("No new job-alert emails found." in c.value for c in at.caption)


def test_scan_surfaces_a_per_company_gmail_error(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_search(query, service=None, max_results=5):
        raise gmail_client.GmailError("Gmail search failed: quota exceeded")

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("quota exceeded" in e.value for e in at.error)


def test_authorize_button_requests_offline_consent_with_exact_scopes(monkeypatch):
    _configure_app(monkeypatch)
    from src import mail_view

    captured = {}

    class _FakeOAuth2Component:
        def __init__(self, *args, **kwargs):
            captured["init_args"] = args

        def authorize_button(self, **kwargs):
            captured["authorize_kwargs"] = kwargs

    monkeypatch.setattr("streamlit_oauth.OAuth2Component", _FakeOAuth2Component)

    mail_view._authorize_button("Connect with Google", "connect_gmail_oauth")

    kwargs = captured["authorize_kwargs"]
    assert kwargs["scope"] == gmail_client.scope_string()
    assert (
        kwargs["scope"]
        == "openid https://www.googleapis.com/auth/userinfo.email https://www.googleapis.com/auth/gmail.readonly"
    )
    assert kwargs["extras_params"] == {"access_type": "offline", "prompt": "consent"}


def test_scan_clears_connection_and_shows_expired_message_on_revoked_token(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_get_service():
        raise gmail_client.GmailAuthError(gmail_client.EXPIRED_CONNECTION_MESSAGE)

    monkeypatch.setattr(gmail_client, "get_service", fake_get_service)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Your Gmail connection expired" in w.value for w in at.warning)
    assert not any(e.value for e in at.error)  # a friendly message, not a stack trace


def test_shows_setup_form_when_not_configured_and_on_localhost(monkeypatch):
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: True)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Set up Gmail connection" in s.value for s in at.subheader)
    assert any("gmail_setup_client_id_input" in w.key for w in at.text_input)
    assert not any("app owner" in e.value for e in at.error)


def test_broken_secrets_file_warns_localhost_operator_instead_of_setup_form(monkeypatch):
    """A secrets.toml that exists but couldn't be read must not look like
    "never configured" to the operator - see
    gmail_client.has_broken_secrets_file()/_render_connect_section."""
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: True)
    monkeypatch.setattr(
        gmail_client, "has_broken_secrets_file", lambda: "secrets.toml exists but couldn't be read: denied"
    )
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not at.text_input  # setup form is not shown
    assert any("secrets.toml couldn't be read" in e.value for e in at.error)
    assert any("denied" in e.value for e in at.error)


def test_broken_secrets_file_detail_hidden_from_non_localhost_visitor(monkeypatch):
    """The broken-secrets detail (which can include a filesystem path) must
    stay behind the same is_localhost_request() gate as the setup form -
    a remote visitor gets only the generic "not available" message."""
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: False)
    monkeypatch.setattr(
        gmail_client, "has_broken_secrets_file", lambda: "secrets.toml exists but couldn't be read: denied"
    )
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("app owner" in e.value for e in at.error)
    assert not any("secrets.toml" in e.value for e in at.error)
    assert not any("denied" in e.value for e in at.error)


def test_setup_form_hidden_from_non_localhost_visitor(monkeypatch):
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: False)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not at.text_input
    assert any("app owner" in e.value for e in at.error)
    assert any("locally" in e.value for e in at.error)


def test_setup_form_shows_validation_error_for_bad_client_id(monkeypatch):
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: True)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()
    at.text_input(key="gmail_setup_client_id_input").set_value("not-a-real-client-id")
    at.text_input(key="gmail_setup_client_secret_input").set_value("some-secret")
    at.button(key="gmail_setup_submit_btn").click().run()

    assert not at.exception
    assert any("apps.googleusercontent.com" in e.value for e in at.error)
    assert not gmail_client.has_persisted_config()


def test_setup_form_save_configures_app_and_shows_connect_button_without_restart(monkeypatch):
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: True)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()
    at.text_input(key="gmail_setup_client_id_input").set_value("123.apps.googleusercontent.com")
    at.text_input(key="gmail_setup_client_secret_input").set_value("shh-secret")
    at = at.button(key="gmail_setup_submit_btn").click().run()

    assert not at.exception
    assert gmail_client.is_app_configured()
    # Takes effect immediately in this same run - no restart needed - and the
    # normal "Connect with Google" flow is now available.
    assert any("Connect Gmail" in s.value for s in at.subheader)
    assert not at.text_input


def test_reset_control_hidden_when_nothing_persisted(monkeypatch):
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: True)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not any(b.label == "Reset Gmail setup" for b in at.button)


def test_reset_control_hidden_from_non_localhost_visitor(monkeypatch):
    gmail_client.save_oauth_config("123.apps.googleusercontent.com", "shh-secret")
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: False)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not any(b.label == "Reset Gmail setup" for b in at.button)


def test_reset_control_opens_confirmation_dialog_without_resetting(monkeypatch):
    gmail_client.save_oauth_config("123.apps.googleusercontent.com", "shh-secret")
    monkeypatch.setattr(gmail_client, "is_localhost_request", lambda: True)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button())

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="reset_gmail_setup_btn").click().run()

    assert not at.exception
    # Still configured - a single click only opens the confirmation dialog,
    # it doesn't reset yet (see mail_view._confirm_reset_dialog).
    assert gmail_client.has_persisted_config()
    assert at.button(key="confirm_reset_gmail_btn") is not None


def test_reset_gmail_setup_calls_clear_oauth_config(monkeypatch):
    from src import mail_view

    calls = []
    monkeypatch.setattr(gmail_client, "clear_oauth_config", lambda: calls.append(True))

    mail_view._reset_gmail_setup()

    assert calls == [True]


def _connect_with_acme_email(monkeypatch) -> None:
    """Connect Gmail, save one applied position at Acme in "Applied" status,
    and make the auto-scan return a single email for it - the common setup
    for the "Analyze with AI" tests below."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_search(query, service=None, max_results=5):
        if query.startswith('subject:"Acme"'):
            return [
                {
                    "subject": "Update on your application",
                    "sender": "hr@acme.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Unfortunately, we will not be moving forward.",
                    "looks_like_rejection": True,
                }
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)


def test_analyze_button_shows_approve_and_dismiss_for_a_suggested_status_change(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        assert company == "Acme"
        assert current_status == "Applied"
        return {"action": "update_status", "new_status": "Rejected", "reason": "Clear rejection."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()

    assert not at.exception
    assert any("Applied" in i.value and "Rejected" in i.value for i in at.info)
    assert any(b.key == "approve_status_Acme_panel" for b in at.button)
    assert any(b.key == "dismiss_status_Acme_panel" for b in at.button)
    # Nothing is written until the user approves.
    assert storage.load_applied()[0]["status"] == "Applied"


def test_approving_a_suggestion_updates_the_applied_record(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {"action": "update_status", "new_status": "Rejected", "reason": "Clear rejection."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()
    at = at.button(key="approve_status_Acme_panel").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert applied[0]["status"] == "Rejected"
    assert applied[0]["rejected_from_stage"] == "Applied"
    assert not any(b.key == "approve_status_Acme_panel" for b in at.button)


def test_dismissing_a_suggestion_leaves_status_unchanged(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {"action": "update_status", "new_status": "Rejected", "reason": "Clear rejection."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()
    at = at.button(key="dismiss_status_Acme_panel").click().run()

    assert not at.exception
    assert storage.load_applied()[0]["status"] == "Applied"
    assert not any(b.key == "approve_status_Acme_panel" for b in at.button)


def test_analyze_shows_a_button_per_candidate_when_ai_finds_multiple_stages(monkeypatch):
    """mail_analysis can return more than one candidate stage when
    different emails show different stages - the panel must offer one
    button per candidate instead of forcing a single pick."""
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {
            "action": "update_status",
            "new_status": "Interview",
            "reason": "Newer email schedules an interview.",
            "candidates": [
                {"new_status": "Interview", "reason": "Newer email schedules an interview."},
                {"new_status": "First Call", "reason": "Older email scheduled a screening call."},
            ],
        }

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()

    assert not at.exception
    assert any("2 possible stages" in i.value for i in at.info)
    assert any(b.key == "approve_status_Acme_panel_Interview" for b in at.button)
    assert any(b.key == "approve_status_Acme_panel_First Call" for b in at.button)
    assert any(b.key == "dismiss_status_Acme_panel" for b in at.button)
    # No single generic "Approve" button when there's more than one candidate.
    assert not any(b.key == "approve_status_Acme_panel" for b in at.button)


def test_approving_one_of_several_candidates_updates_the_applied_record(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {
            "action": "update_status",
            "new_status": "Interview",
            "reason": "Newer email schedules an interview.",
            "candidates": [
                {"new_status": "Interview", "reason": "Newer email schedules an interview."},
                {"new_status": "First Call", "reason": "Older email scheduled a screening call."},
            ],
        }

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()
    # Picking the *other* candidate (not new_status/candidates[0]) confirms
    # each button applies its own stage, not just the top suggestion.
    at = at.button(key="approve_status_Acme_panel_First Call").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert applied[0]["status"] == "First Call"
    assert not any(b.key == "approve_status_Acme_panel_Interview" for b in at.button)


def test_analyze_shows_caption_when_ai_finds_no_change(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {"action": "none", "new_status": "", "reason": "Just an automated notice."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()

    assert not at.exception
    assert any("no status change" in i.value for i in at.info)
    assert not any(b.key == "approve_status_Acme_panel" for b in at.button)


def test_analyze_shows_warning_when_ollama_unreachable(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def raising_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        raise ollama_client.OllamaError("Could not reach Ollama")

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", raising_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()

    assert not at.exception
    assert any("Could not reach Ollama" in w.value for w in at.warning)


def test_analyze_warns_when_company_has_no_single_matching_record(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Applied"},
            {"company": "Acme", "title": "Frontend", "status": "First Call"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "subject": "Update on your application",
                    "sender": "hr@acme.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Thanks for applying.",
                    "looks_like_rejection": False,
                }
            ]
            if query.startswith('subject:"Acme"')
            else []
        ),
    )

    def fail_if_called(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        raise AssertionError("analyze_company_mail should not be called when the record is ambiguous")

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fail_if_called)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()

    assert not at.exception
    assert any("more than one" in e.value for e in at.error)


def test_approving_a_non_rejected_status_does_not_touch_rejected_from_stage(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {"action": "update_status", "new_status": "First Call", "reason": "They scheduled a call."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()
    at = at.button(key="approve_status_Acme_panel").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert applied[0]["status"] == "First Call"
    assert "rejected_from_stage" not in applied[0]


def test_apply_suggestion_off_rejected_clears_rejected_from_stage():
    # A company's "Application updates" row (and with it, the per-company
    # "Analyze" button and _render_manual_status_control) is hidden entirely
    # once it's fully at a final outcome (see "completed companies hidden"
    # above) - so a Rejected-company reconsideration can no longer reach
    # _apply_suggestion through Mail Inbox's own UI the way this test used
    # to drive it. The underlying behavior (clearing a stale
    # rejected_from_stage once something moves the status off Rejected) is
    # still real - e.g. via the Applications page's Table view - so it's
    # still worth guarding directly at the function level.
    from src import mail_view

    storage.save_applied(
        [{"company": "Acme", "title": "Backend", "status": "Rejected", "rejected_from_stage": "Applied"}]
    )

    assert mail_view._apply_suggestion("Acme", "Interview", "Rejected") is True

    applied = storage.load_applied()
    assert applied[0]["status"] == "Interview"
    assert "rejected_from_stage" not in applied[0]


def test_rescanning_clears_a_pending_suggestion(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {"action": "update_status", "new_status": "Rejected", "reason": "Clear rejection."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()
    assert any(b.key == "approve_status_Acme_panel" for b in at.button)

    at.expander[0].expanded = True
    at = at.button(key="scan_gmail_btn").click().run()

    assert not at.exception
    assert not any(b.key == "approve_status_Acme_panel" for b in at.button)


def test_approving_when_record_vanished_since_analyze_shows_warning_and_writes_nothing(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {"action": "update_status", "new_status": "Rejected", "reason": "Clear rejection."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()

    # The applied record is removed out from under the pending suggestion
    # (e.g. edited on another tab) before the user clicks Approve.
    storage.save_applied([])

    at = at.button(key="approve_status_Acme_panel").click().run()

    assert not at.exception
    assert storage.load_applied() == []


def test_apply_suggestion_refuses_when_status_changed_since_analysis():
    # _apply_suggestion already refuses when the record is gone entirely
    # (test_approving_when_record_vanished_... above); it must refuse the
    # same way when the record is still there but its status no longer
    # matches current_status - most dangerously when something else (e.g.
    # the Applications page, in another tab) already moved it to a final
    # outcome (Offer/Rejected/Withdrawn) after this suggestion was
    # generated. Applying the suggestion's new_status in that case would
    # silently reverse the final outcome - the one status move this app
    # must never make.
    from src import mail_view

    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Rejected"}])

    assert mail_view._apply_suggestion("Acme", "First Call", "Applied") is False

    applied = storage.load_applied()
    assert applied[0]["status"] == "Rejected"


def test_pending_suggestion_hidden_once_company_becomes_final(monkeypatch):
    # A "Needs Update" suggestion is generated while a company is still
    # active, then the company is moved to a final outcome elsewhere
    # (e.g. the Applications page, in another tab) before the user
    # approves it. _render_pending_suggestions must stop showing - and
    # offering to approve - that suggestion once the company is final, the
    # same way the company's expander row already disappears: otherwise
    # this would be the only remaining place a stale, backward-moving
    # suggestion is still actionable.
    _connect_with_acme_email(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        return {"action": "update_status", "new_status": "First Call", "reason": "Interview scheduled."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.button(key="analyze_mail_Acme").click().run()
    # _render_pending_suggestions runs before the expander loop that sets
    # the suggestion, so the summary only picks it up on the next rerun -
    # same as every other test of the summary that drives it through a
    # button inside that loop (e.g. test_rescanning_clears_a_pending_suggestion).
    at = at.run()
    assert any("Needs Update (1)" in s.value for s in at.subheader)
    assert any(b.key == "approve_status_Acme_summary" for b in at.button)

    # Acme is reconsidered to Rejected elsewhere, without a rescan.
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Rejected"}])
    at = at.run()

    assert not at.exception
    assert not any("Needs Update" in s.value for s in at.subheader)
    assert not any(b.key == "approve_status_Acme_summary" for b in at.button)
    assert storage.load_applied()[0]["status"] == "Rejected"


def _connect_with_one_opportunity(monkeypatch) -> None:
    """Connect Gmail with no applied positions, and make the opportunities
    auto-scan return a single job-alert email - the common setup for the
    opportunity "Add to Saved Positions" / "Dismiss" tests below."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: [
            {
                "id": "opp-1",
                "thread_id": "t1",
                "subject": "Backend Engineer at Acme",
                "sender": "LinkedIn Job Alerts",
                "date": "Mon, 1 Jan 2026",
                "snippet": "New job alert for you",
                "looks_like_rejection": False,
            }
        ],
    )


def test_opportunity_shows_add_and_dismiss_buttons(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any(b.key == "add_opportunity_opp-1" for b in at.button)
    assert any(b.key == "dismiss_opportunity_opp-1" for b in at.button)
    assert any("Not yet tracked" in c.value for c in at.caption)


def test_adding_opportunity_creates_saved_position_and_marks_added(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert len(saved) == 1
    assert saved[0]["company"] == "Acme"
    assert saved[0]["title"] == "Backend Engineer"
    assert saved[0]["link"] == ""
    # A job-alert email is not itself confirmation the posting is open.
    assert saved[0]["posting_status"] == storage.POSTING_STATUS_UNKNOWN
    assert "Backend Engineer at Acme" in saved[0]["notes"]
    assert not any(b.key == "add_opportunity_opp-1" for b in at.button)
    assert any("Added to Saved Positions" in c.value for c in at.caption)


def test_adding_opportunity_shows_caption_when_a_field_is_unverified(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
            "unverified": ["location"],
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    assert any("couldn't verify" in c.value.lower() and "location" in c.value for c in at.caption)


def test_adding_opportunity_fetches_link_from_message_body(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert saved[0]["link"] == "https://acme.example/jobs/42"


def test_adding_opportunity_fetches_description_from_posting_link(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "Full posting text from the link.")
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "150k",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert saved[0]["description"] == "Full posting text from the link."
    assert saved[0]["salary"] == "150k"


def test_adding_opportunity_prefers_posting_company_over_misleading_snippet_guess(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    # The subject+snippet guess got the wrong company - the classic digest
    # cross-contamination bug extract_opportunity_fields's docstring warns
    # about. The single job's own posting page doesn't have that problem,
    # so its extraction should win.
    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "WrongCo",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "Full posting text from the link.")
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert saved[0]["company"] == "Acme"


def test_adding_opportunity_leaves_description_blank_when_fetch_fails(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )

    def raising_fetch(link, timeout=10):
        raise ValueError("boom")

    monkeypatch.setattr(fit_analysis, "fetch_posting_text", raising_fetch)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert saved[0]["description"] == ""


def test_adding_opportunity_falls_back_to_blank_link_when_lookup_fails(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )

    def raising_get_link(msg_id, service=None, company="", title=""):
        raise gmail_client.GmailError("boom")

    monkeypatch.setattr(gmail_client, "get_message_link", raising_get_link)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert saved[0]["link"] == ""
    # The empty link must not look identical to "no link found in this
    # email" - a real lookup failure (boom) has to be told apart from that,
    # or a dead "Open posting" button gives no hint why (see
    # OPPORTUNITY_LINK_ERROR_KEY).
    assert any("couldn't fetch the posting link" in c.value and "boom" in c.value for c in at.caption)


def test_adding_opportunity_falls_back_to_email_fields_when_refinement_fails(monkeypatch):
    # _refine_fields_from_description's narrowed catch (LLMError only,
    # previously a bare `except Exception`) must still fall back to the
    # subject/snippet fields rather than blocking the add - but the
    # failure itself has to be visible somewhere, not just collapsed into
    # the same "nothing new found" outcome a successful-but-empty
    # refinement would also produce.
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "Full posting text from the link.")

    def raising_extract_fields(description, model=job_extract.DEFAULT_MODEL, provider=None):
        raise ollama_client.OllamaError("Could not reach Ollama")

    monkeypatch.setattr(job_extract, "extract_fields", raising_extract_fields)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert len(saved) == 1
    assert saved[0]["company"] == "Acme"
    assert any("couldn't refine" in c.value.lower() for c in at.caption)


def test_adding_opportunity_shows_both_captions_when_unverified_and_refine_failed(monkeypatch):
    # unverified and refine_error are independent outcomes - a refine
    # failure must still be visible even when the email's own fields also
    # have something unverified, rather than one caption hiding the other
    # (the fields+refine_error overlap the "couldn't verify" test above
    # doesn't cover).
    _connect_with_one_opportunity(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
            "unverified": ["location"],
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "Full posting text from the link.")

    def raising_extract_fields(description, model=job_extract.DEFAULT_MODEL, provider=None):
        raise ollama_client.OllamaError("Could not reach Ollama")

    monkeypatch.setattr(job_extract, "extract_fields", raising_extract_fields)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    captions = [c.value.lower() for c in at.caption]
    assert any("couldn't refine" in c for c in captions)
    assert any("couldn't verify" in c and "location" in c for c in captions)


def test_dismissing_opportunity_hides_action_buttons_without_saving(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="dismiss_opportunity_opp-1").click().run()

    assert not at.exception
    assert storage.load_saved() == []
    assert not any(b.key == "add_opportunity_opp-1" for b in at.button)
    assert any("Dismissed" in c.value for c in at.caption)


def test_adding_opportunity_shows_error_when_ollama_unreachable(monkeypatch):
    _connect_with_one_opportunity(monkeypatch)

    def raising_extract(subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None):
        raise ollama_client.OllamaError("Could not reach Ollama")

    monkeypatch.setattr(job_extract, "extract_opportunity_fields", raising_extract)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    assert any("Could not reach Ollama" in e.value for e in at.error)
    assert storage.load_saved() == []


def _connect_with_two_companies(monkeypatch) -> None:
    """Connect Gmail with two applied positions (Acme, Globex), each with
    one matched email - the common setup for the "Analyze all" tests."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Applied"},
            {"company": "Globex", "title": "Frontend", "status": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    def fake_search(query, service=None, max_results=5):
        if query.startswith(('subject:"Acme"', 'subject:"Globex"')):
            return [
                {
                    "subject": "Update on your application",
                    "sender": "hr@example.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Some update.",
                    "looks_like_rejection": False,
                }
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)


def test_analyze_all_button_hidden_when_no_matching_emails(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not any(b.key == "analyze_all_mail_btn" for b in at.button)


def test_analyze_all_analyzes_every_company_and_shows_pending_summary(monkeypatch):
    _connect_with_two_companies(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        if company == "Acme":
            return {"action": "update_status", "new_status": "Rejected", "reason": "Clear rejection."}
        return {"action": "none", "new_status": "", "reason": "Nothing new."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="analyze_all_mail_btn").click().run()

    assert not at.exception
    assert any("Needs Update (1)" in s.value for s in at.subheader)
    assert any(b.key == "approve_status_Acme_summary" for b in at.button)
    # Globex found no change, so it shouldn't clutter the summary.
    assert not any(b.key == "approve_status_Globex_summary" for b in at.button)


def test_approving_from_the_summary_updates_storage_and_clears_the_summary(monkeypatch):
    _connect_with_two_companies(monkeypatch)

    def fake_analyze(
        company, current_status, messages, model=ollama_client.DEFAULT_MODEL, applied_on="", provider=None
    ):
        if company == "Acme":
            return {"action": "update_status", "new_status": "Rejected", "reason": "Clear rejection."}
        return {"action": "none", "new_status": "", "reason": "Nothing new."}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="analyze_all_mail_btn").click().run()
    at = at.button(key="approve_status_Acme_summary").click().run()

    assert not at.exception
    applied = storage.load_applied()
    acme = next(r for r in applied if r["company"] == "Acme")
    assert acme["status"] == "Rejected"
    assert not any("Needs Update" in s.value for s in at.subheader)


def test_analyze_all_skips_companies_already_at_a_final_outcome(monkeypatch):
    """ "Analyze all" skips a company already at Offer/Rejected/Withdrawn -
    there's no stage left for mail to move it to, so re-running the model
    on it would just burn an Ollama call for nothing."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Applied"},
            {"company": "Globex", "title": "Frontend", "status": "Rejected", "rejected_from_stage": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "subject": "Update",
                    "sender": "hr@example.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Some update.",
                    "looks_like_rejection": False,
                }
            ]
            if query.startswith(('subject:"Acme"', 'subject:"Globex"'))
            else []
        ),
    )

    analyzed = []

    def fake_analyze(
        company, current_status, messages, model=mail_analysis.DEFAULT_MODEL, applied_on="", provider=None
    ):
        analyzed.append(company)
        return {"action": "none", "new_status": "", "reason": ""}

    monkeypatch.setattr(mail_analysis, "analyze_company_mail", fake_analyze)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="analyze_all_mail_btn").click().run()

    assert not at.exception
    assert analyzed == ["Acme"]


def test_analyze_all_skips_a_company_only_once_every_one_of_its_applications_is_final(monkeypatch):
    # Regression for the multi-application gap: the old check only ever
    # recognized a company as "done" when it had exactly one record, so a
    # company with two applications (different roles) that were BOTH
    # rejected was never skipped by "Analyze all" - it kept attempting mail
    # that genuinely has nowhere left to move either role to. _analyze_
    # company can't actually resolve a multi-record company either way (see
    # its "ambiguous" docstring) - the gap's real cost is the wasted,
    # doomed-to-fail attempt (and its "can't match" error) on a company
    # that's fully done, so that's what this checks: Acme (both roles
    # rejected) must be excluded from the attempt entirely, while Globex
    # (one role rejected, one still Applied - not settled) must still be
    # attempted, ambiguous match and all.
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Rejected", "rejected_from_stage": "Applied"},
            {"company": "Acme", "title": "Frontend", "status": "Rejected", "rejected_from_stage": "Applied"},
            {"company": "Globex", "title": "Backend", "status": "Rejected", "rejected_from_stage": "Applied"},
            {"company": "Globex", "title": "Frontend", "status": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "subject": "Update",
                    "sender": "hr@example.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Some update.",
                    "looks_like_rejection": False,
                }
            ]
            if query.startswith(('subject:"Acme"', 'subject:"Globex"'))
            else []
        ),
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="analyze_all_mail_btn").click().run()

    assert not at.exception
    assert not any("found for 'Acme'" in c.value for c in at.caption) and not any(
        "found for 'Acme'" in e.value for e in at.error
    )
    assert any("found for 'Globex'" in e.value for e in at.error)


def test_completed_company_row_is_hidden_from_application_updates(monkeypatch):
    # A company every one of whose applications is at a final outcome
    # (Offer/Rejected/Withdrawn) has nothing left to report - its row
    # (messages, "Analyze" button, and the manual status control) is hidden
    # from "Application updates" entirely, not just skipped by "Analyze
    # all", so a long-settled application doesn't clutter the list forever.
    # A still-active company must stay visible alongside it.
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Globex", "title": "Frontend", "status": "Rejected"},
            {"company": "Acme", "title": "Backend", "status": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "subject": "Update",
                    "sender": "hr@example.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Some update.",
                    "looks_like_rejection": False,
                }
            ]
            if query.startswith(('subject:"Globex"', 'subject:"Acme"'))
            else []
        ),
    )

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Application updates (1)" in s.value for s in at.subheader)
    assert any("1 completed company hidden" in c.value for c in at.caption)
    assert not any(e.label == "Globex" for e in at.expander)
    assert any(e.label == "Acme" for e in at.expander)
    assert not any(b.key == "analyze_mail_Globex" for b in at.button)
    assert any(b.key == "analyze_mail_Acme" for b in at.button)
    assert not any(s.key == "manual_status_Globex" for s in at.selectbox)


def test_final_companies_are_excluded_from_gmail_scanning(monkeypatch):
    # A company every one of whose applications is final has nothing left
    # for mail to update, so it's excluded from the Gmail scan itself (the
    # expensive, quota-limited part), not just hidden from the rendered
    # row afterward - Globex (fully Rejected) must never be queried, while
    # Acme (still Applied) must be.
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Globex", "title": "Frontend", "status": "Rejected"},
            {"company": "Acme", "title": "Backend", "status": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    queried_companies = []

    def fake_search(query, service=None, max_results=5):
        queried_companies.append(query)
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not any(q.startswith('subject:"Globex"') for q in queried_companies)
    assert any(q.startswith('subject:"Acme"') for q in queried_companies)


def test_final_companies_excluded_from_rescan_applications_button_too(monkeypatch):
    # The auto-scan on first render and the "Rescan applications" button
    # both pass scan_companies, not companies, to _scan_applications - this
    # drives the button specifically (the auto-scan path is covered by
    # test_final_companies_are_excluded_from_gmail_scanning above), so a
    # regression that reverted just the button's call site would still be
    # caught: Globex (fully Rejected) must never be queried by a manual
    # rescan either, while Acme (still Applied) must be.
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Globex", "title": "Frontend", "status": "Rejected"},
            {"company": "Acme", "title": "Backend", "status": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    queried_companies = []

    def fake_search(query, service=None, max_results=5):
        queried_companies.append(query)
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()
    queried_companies.clear()
    at = at.button(key="scan_gmail_btn").click().run()

    assert not at.exception
    assert not any(q.startswith('subject:"Globex"') for q in queried_companies)
    assert any(q.startswith('subject:"Acme"') for q in queried_companies)


def test_multi_record_company_with_one_active_role_stays_visible_in_render(monkeypatch):
    # final_companies/scan_companies is computed once in render() and feeds
    # the Gmail-scan exclusion, the hidden-count caption, and the expander
    # loop alike. The other coverage of "not every record is final" only
    # exercises the "Analyze all" skip list - this drives the same
    # two-records-for-one-company case through render() itself, so a
    # regression specific to the render path (as opposed to "Analyze all")
    # would be caught: Acme has one Rejected and one still-Applied record,
    # so it must stay fully scanned, visible, and uncounted as "hidden".
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Rejected"},
            {"company": "Acme", "title": "Frontend", "status": "Applied"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")

    queried_companies = []

    def fake_search(query, service=None, max_results=5):
        queried_companies.append(query)
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any(q.startswith('subject:"Acme"') for q in queried_companies)
    assert not any("hidden" in c.value for c in at.caption)
    assert any(e.label == "Acme" for e in at.expander)


def test_completed_applications_hidden_caption_pluralizes_for_multiple_companies(monkeypatch):
    # The "N completed compan(y/ies) hidden" caption is a plain ternary -
    # every other test of it only drives hidden_count == 1. Two fully-final
    # companies must produce the plural "2 completed companies hidden",
    # not "2 completed company hidden".
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Globex", "title": "Frontend", "status": "Rejected"},
            {"company": "Initech", "title": "Backend", "status": "Withdrawn"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda query, service=None, max_results=5: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("2 completed companies hidden" in c.value for c in at.caption)


def test_rejection_banner_excludes_a_stale_result_for_a_now_completed_company(monkeypatch):
    # The rejection banner reads cached scan results, which can go stale:
    # a company scanned while still active (its rejection email cached)
    # can become fully final afterward (e.g. the user edits its status on
    # the Applications page) without a rescan clearing that cached result.
    # Once Globex is final, its cached rejection must not keep the banner
    # showing - that row no longer renders, so the banner would be
    # pointing at nothing, forever, for an application that's done.
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Globex", "title": "Frontend", "status": "Applied"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "1",
                    "thread_id": "t1",
                    "subject": "Update",
                    "sender": "hr@globex.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Unfortunately, we will not be moving forward.",
                    "looks_like_rejection": True,
                }
            ]
            if query.startswith('subject:"Globex"')
            else []
        ),
    )

    at = AppTest.from_function(_render_mail).run()
    assert any("look like a rejection" in w.value for w in at.warning)

    # Globex becomes fully final after the scan already cached its
    # rejection email - no rescan happens on rerun (SCAN_RESULTS_KEY is
    # already set), so the stale cached result is what the banner must
    # now exclude.
    storage.save_applied([{"company": "Globex", "title": "Frontend", "status": "Rejected"}])
    at = at.run()

    assert not at.exception
    assert not any("look like a rejection" in w.value for w in at.warning)


def test_analyze_all_button_hidden_when_every_company_is_at_a_final_outcome(monkeypatch):
    # Also a regression guard for scan_companies ending up empty (every
    # tracked company is final, so none get scanned): the "Application
    # updates" subheader and the hidden-count caption must still render -
    # the section is gated on "a scan ran" (results is not None), not on
    # "the scan found anything to show".
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Globex", "title": "Frontend", "status": "Rejected"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    queried_companies = []
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (queried_companies.append(query), [])[1],
    )

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not any(b.key == "analyze_all_mail_btn" for b in at.button)
    assert not any(q.startswith('subject:"Globex"') for q in queried_companies)
    assert any("Application updates (0)" in s.value for s in at.subheader)
    assert any("1 completed company hidden" in c.value for c in at.caption)


def test_reconsidered_company_shows_not_scanned_instead_of_no_matching_emails(monkeypatch):
    # Globex starts fully Rejected, so the auto-scan excludes it from
    # scan_companies entirely and `results` never gets an entry for it.
    # Once the user reconsiders it back to Applied (e.g. on the
    # Applications page), it re-enters scan_companies on the next rerun,
    # but no rescan has happened yet - `results.get("Globex")` is still
    # None. That must render as "not scanned yet", not the same
    # "No matching emails found." caption a real empty scan gets, which
    # would misreport a company Gmail was never actually queried for.
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied([{"company": "Globex", "title": "Frontend", "status": "Rejected"}])
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda query, service=None, max_results=5: [])

    at = AppTest.from_function(_render_mail).run()
    assert not at.exception

    storage.save_applied([{"company": "Globex", "title": "Frontend", "status": "Applied"}])
    at = at.run()

    assert not at.exception
    assert any("Not scanned yet" in c.value for c in at.caption)
    assert not any(c.value == "No matching emails found." for c in at.caption)


def test_find_untracked_applications_full_body_retry_classification_failure_is_reported(monkeypatch):
    # The full-body fetch can succeed while the retry's own extract_fields
    # call raises LLMError (model down, bad response, etc). Without its own
    # except clause this would propagate out of the scan loop uncaught -
    # exactly the silent-failure shape the other branches in this function
    # already guard against, so this one needs the same regression test.
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "We Got It: Thanks for applying for Senior Software Engineer",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Thanks so much for your interest - we'll follow up soon with next steps.",
                    "looks_like_rejection": False,
                }
            ]
            if "thanks for applying" in query
            else []
        ),
    )

    def extract_snippet_then_fail(description, model=job_extract.DEFAULT_MODEL, provider=None):
        if "a paragraph further down" in description:
            raise llm_errors.LLMError("model unavailable")
        return {"company": "", "title": "", "location": "", "salary": ""}

    monkeypatch.setattr(job_extract, "extract_fields", extract_snippet_then_fail)
    monkeypatch.setattr(
        gmail_client,
        "get_message_full_text",
        lambda msg_id, service=None: "...a paragraph further down naming Acme Corp as the hiring company.",
    )

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Untracked applications (0)" in s.value for s in at.subheader)
    assert not any(b.key == "add_unlisted_app-1" for b in at.button)
    assert any("full-body reclassification failed" in w.value and "model unavailable" in w.value for w in at.warning)


def _connect_with_two_opportunities(monkeypatch) -> None:
    """Connect Gmail with no applied positions, and make the opportunities
    auto-scan return two job-alert emails - the common setup for the "Save
    all as Saved Positions" tests below."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: [
            {
                "id": "opp-1",
                "thread_id": "t1",
                "subject": "Backend Engineer at Acme",
                "sender": "LinkedIn Job Alerts",
                "date": "Mon, 1 Jan 2026",
                "snippet": "New job alert for you",
                "looks_like_rejection": False,
            },
            {
                "id": "opp-2",
                "thread_id": "t2",
                "subject": "Frontend Engineer at Globex",
                "sender": "LinkedIn Job Alerts",
                "date": "Tue, 2 Jan 2026",
                "snippet": "Another job alert",
                "looks_like_rejection": False,
            },
        ],
    )
    # The same fake search_messages also feeds the untracked-applications
    # auto-scan (it ignores the query), so extract_fields must be mocked
    # here too - otherwise that scan hits the real Ollama client and hangs.
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "",
            "title": "",
            "location": "",
            "salary": "",
        },
    )


def test_save_all_button_hidden_when_no_opportunities(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert not any(b.key == "add_all_opportunities_btn" for b in at.button)


def test_save_all_adds_every_pending_opportunity(monkeypatch):
    _connect_with_two_opportunities(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme" if "Acme" in subject else "Globex",
            "title": "Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_all_opportunities_btn").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert {r["company"] for r in saved} == {"Acme", "Globex"}
    assert not any(b.key == "add_opportunity_opp-1" for b in at.button)
    assert not any(b.key == "add_opportunity_opp-2" for b in at.button)
    assert not any(b.key == "add_all_opportunities_btn" for b in at.button)


def test_save_all_flags_unverified_fields_per_opportunity(monkeypatch):
    _connect_with_two_opportunities(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme" if "Acme" in subject else "Globex",
            "title": "Engineer",
            "location": "Nowhere",
            "salary": "",
            "unverified": ["location"],
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_all_opportunities_btn").click().run()

    assert not at.exception
    flagged = [c.value for c in at.caption if "couldn't verify" in c.value.lower()]
    assert len(flagged) == 2
    assert all("location" in c for c in flagged)


def test_save_all_reports_a_refine_failure_without_blocking_the_rest(monkeypatch):
    # Bulk-path counterpart of
    # test_adding_opportunity_falls_back_to_email_fields_when_refinement_fails:
    # a refinement failure on one opportunity must not stop the batch, and
    # must still surface as a per-position caption once the list redraws -
    # not folded into the same "Added" caption a clean refinement (or one
    # with nothing new to find) would also produce.
    _connect_with_two_opportunities(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme" if "Acme" in subject else "Globex",
            "title": "Engineer",
            "location": "",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client, "get_message_link", lambda msg_id, service=None, company="", title="": f"https://example/{msg_id}"
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "Full posting text.")

    def fake_extract_fields(description, model=job_extract.DEFAULT_MODEL, provider=None):
        if description == "Full posting text.":
            raise ollama_client.OllamaError("Could not reach Ollama")
        # The untracked-applications auto-scan also calls extract_fields
        # (on subject+snippet, not the posting text) - must keep working.
        return {"company": "", "title": "", "location": "", "salary": ""}

    monkeypatch.setattr(job_extract, "extract_fields", fake_extract_fields)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_all_opportunities_btn").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert {r["company"] for r in saved} == {"Acme", "Globex"}
    assert any("couldn't refine" in c.value.lower() for c in at.caption)


def test_save_all_skips_already_handled_opportunities(monkeypatch):
    _connect_with_two_opportunities(monkeypatch)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="dismiss_opportunity_opp-2").click().run()

    requested = []

    def fake_extract(subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None):
        requested.append(subject)
        return {"company": "Acme", "title": "Engineer", "location": "", "salary": ""}

    monkeypatch.setattr(job_extract, "extract_opportunity_fields", fake_extract)

    at = at.button(key="add_all_opportunities_btn").click().run()

    assert not at.exception
    assert len(requested) == 1
    assert "Acme" in requested[0]
    saved = storage.load_saved()
    assert len(saved) == 1
    assert saved[0]["company"] == "Acme"


def test_save_all_continues_past_a_failure_and_reports_it(monkeypatch):
    _connect_with_two_opportunities(monkeypatch)

    def flaky_extract(subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None):
        if "Acme" in subject:
            raise ollama_client.OllamaError("Could not reach Ollama")
        return {"company": "Globex", "title": "Engineer", "location": "", "salary": ""}

    monkeypatch.setattr(job_extract, "extract_opportunity_fields", flaky_extract)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_all_opportunities_btn").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert len(saved) == 1
    assert saved[0]["company"] == "Globex"
    # The failed one is still actionable individually.
    assert any(b.key == "add_opportunity_opp-1" for b in at.button)


def test_save_all_reports_an_invalid_entry_separately_from_a_normal_add(monkeypatch):
    # Regression guard for the batch ("Save All") path: an invalid (no
    # usable company) opportunity mixed into the same batch as a normal
    # one must not block or corrupt the valid one's processing, and must
    # end up persisted (via its session-state action/caption, which is
    # all that survives _add_all_opportunities's trailing st.rerun() - see
    # below) as "invalid", never silently relabeled "skipped". This does
    # NOT exercise _add_all_opportunities's own invalid_count/skipped_count
    # summary-message branching (src/mail_view.py) - that transient
    # st.info text is wiped by the same rerun before this snapshot, same
    # as every other test of this flow, so a regression confined to just
    # that summary wording wouldn't be caught here.
    _connect_with_two_opportunities(monkeypatch)

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: (
            {"company": "", "title": "Backend Engineer", "location": "", "salary": ""}
            if "Acme" in subject
            else {"company": "Globex", "title": "Engineer", "location": "", "salary": ""}
        ),
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_all_opportunities_btn").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert [r["company"] for r in saved] == ["Globex"]
    captions = [c.value for c in at.caption]
    assert any("Couldn't identify a company for this posting - not added" in c for c in captions)
    assert any("Added to Saved Positions" in c for c in captions)
    assert not any("already tracked" in c.lower() for c in captions)


def test_manual_status_control_shows_current_status_and_disables_update_until_changed(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.run()

    selectbox = at.selectbox(key="manual_status_Acme")
    assert selectbox.value == "Applied"
    assert at.button(key="manual_status_btn_Acme").disabled


def test_manual_status_control_updates_status_when_changed(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.selectbox(key="manual_status_Acme").set_value("Interview").run()
    at = at.button(key="manual_status_btn_Acme").click().run()

    assert not at.exception
    assert storage.load_applied()[0]["status"] == "Interview"


def test_manual_status_control_sets_rejected_from_stage(monkeypatch):
    _connect_with_acme_email(monkeypatch)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.selectbox(key="manual_status_Acme").set_value("Rejected").run()
    at = at.button(key="manual_status_btn_Acme").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert applied[0]["status"] == "Rejected"
    assert applied[0]["rejected_from_stage"] == "Applied"


def test_manual_status_control_does_not_claim_success_when_apply_suggestion_refuses(monkeypatch):
    # _apply_suggestion can return False if the record's status no longer
    # matches what was read when the page loaded (see
    # test_apply_suggestion_refuses_when_status_changed_since_analysis) -
    # this call site must not show a false "moved to X" success in that
    # case, the same way _approve_candidate already doesn't for the
    # analogous AI-suggestion path (see
    # test_approving_when_record_vanished_since_analyze_shows_warning_and_writes_nothing
    # - its st.rerun() means the warning itself isn't observable in the
    # final AppTest snapshot either, so this asserts on the same signals
    # that test does: no exception, no write).
    _connect_with_acme_email(monkeypatch)
    from src import mail_view

    monkeypatch.setattr(mail_view, "_apply_suggestion", lambda company, new_status, current_status: False)

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.selectbox(key="manual_status_Acme").set_value("Interview").run()
    at = at.button(key="manual_status_btn_Acme").click().run()

    assert not at.exception
    assert not any("moved to" in s.value for s in at.success)
    assert storage.load_applied()[0]["status"] == "Applied"


def test_manual_status_control_hidden_when_company_is_ambiguous(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Applied"},
            {"company": "Acme", "title": "Frontend", "status": "First Call"},
        ]
    )
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    monkeypatch.setattr(gmail_client, "search_messages", lambda *a, **k: [])

    at = AppTest.from_function(_render_mail).run()
    at.expander[0].expanded = True
    at = at.run()

    assert not at.exception
    assert not any(b.key == "manual_status_btn_Acme" for b in at.button)
    assert any("Applications page" in c.value for c in at.caption)


def _connect_for_unlisted_scan(monkeypatch) -> None:
    """Connect Gmail with no applied/saved positions - the common setup for
    the "Find untracked applications" tests below."""
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")


def test_find_untracked_applications_classifies_and_shows_add_dismiss(monkeypatch):
    _connect_for_unlisted_scan(monkeypatch)

    def fake_search(query, service=None, max_results=5):
        if "thank you for applying" in query:
            return [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert any("Untracked applications (1)" in s.value for s in at.subheader)
    assert any(b.key == "add_unlisted_app-1" for b in at.button)
    assert any(b.key == "dismiss_unlisted_app-1" for b in at.button)
    assert any("Acme" in c.value for c in at.caption)
    # Nothing written until the user approves.
    assert storage.load_applied() == []


def test_find_untracked_applications_reports_a_classification_failure_distinctly(monkeypatch):
    # Regression guard: an Ollama failure classifying one message used to
    # produce the exact same empty "company" a genuine non-match does, so
    # the message silently vanished from the results with no trace - a
    # scan where Ollama was entirely unreachable looked identical to "no
    # untracked applications found". The failure must be surfaced, and a
    # second, successfully classified message in the same scan must still
    # come through.
    _connect_for_unlisted_scan(monkeypatch)

    def fake_search(query, service=None, max_results=5):
        if "thank you for applying" in query:
            return [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                },
                {
                    "id": "app-2",
                    "thread_id": "t2",
                    "subject": "Thank you for applying to Globex",
                    "sender": "careers@globex.example",
                    "date": "Tue, 2 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                },
            ]
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    def flaky_extract(description, model=job_extract.DEFAULT_MODEL, provider=None):
        if "Acme" in description:
            raise ollama_client.OllamaError("Could not reach Ollama")
        return {"company": "Globex", "title": "Backend Engineer", "location": "", "salary": ""}

    monkeypatch.setattr(job_extract, "extract_fields", flaky_extract)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Could not reach Ollama" in w.value for w in at.warning)
    assert any("Untracked applications (1)" in s.value for s in at.subheader)
    assert any(b.key == "add_unlisted_app-2" for b in at.button)
    assert not any(b.key == "add_unlisted_app-1" for b in at.button)


def test_find_untracked_applications_retries_full_body_when_snippet_has_no_company(monkeypatch):
    # Regression for a real missed email: "We Got It: Thanks for applying
    # for Senior Software Engineer" names the company only in a body
    # paragraph past Gmail's ~200-char snippet preview, so subject+snippet
    # extraction correctly comes back with no company and the message used
    # to vanish from the results with no trace - the same silent-miscount
    # shape already fixed above for outright classification failures. A
    # full-body retry (gmail_client.get_message_full_text) must catch it.
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "We Got It: Thanks for applying for Senior Software Engineer",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Thanks so much for your interest - we'll follow up soon with next steps.",
                    "looks_like_rejection": False,
                }
            ]
            if "thanks for applying" in query
            else []
        ),
    )

    def extract_from_snippet_or_body(description, model=job_extract.DEFAULT_MODEL, provider=None):
        if "Acme Corp" in description:
            return {"company": "Acme Corp", "title": "Senior Software Engineer", "location": "", "salary": ""}
        return {"company": "", "title": "", "location": "", "salary": ""}

    monkeypatch.setattr(job_extract, "extract_fields", extract_from_snippet_or_body)
    monkeypatch.setattr(
        gmail_client,
        "get_message_full_text",
        lambda msg_id, service=None: "...a paragraph further down naming Acme Corp as the hiring company.",
    )

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Untracked applications (1)" in s.value for s in at.subheader)
    assert any(b.key == "add_unlisted_app-1" for b in at.button)
    assert any("Acme Corp" in c.value for c in at.caption)


def test_find_untracked_applications_full_body_retry_failure_leaves_message_unfound(monkeypatch):
    # A full-body fetch failure (quota, network, expired auth) must not
    # crash the scan or raise a spurious classification error - the message
    # stays company-less, same as before the retry existed - but it must
    # not go silent either: it's recorded via UNLISTED_ERRORS_KEY, the same
    # way the LLMError branch handles a classification failure, so a real
    # fetch failure never looks identical to "no company in this email".
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "We Got It: Thanks for applying for Senior Software Engineer",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Thanks so much for your interest - we'll follow up soon with next steps.",
                    "looks_like_rejection": False,
                }
            ]
            if "thanks for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "",
            "title": "",
            "location": "",
            "salary": "",
        },
    )

    def raising_full_text(msg_id, service=None):
        raise gmail_client.GmailError("boom")

    monkeypatch.setattr(gmail_client, "get_message_full_text", raising_full_text)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Untracked applications (0)" in s.value for s in at.subheader)
    assert not any(b.key == "add_unlisted_app-1" for b in at.button)
    assert any("full-body fetch failed" in w.value and "boom" in w.value for w in at.warning)


def test_find_untracked_applications_full_body_retry_finds_no_company_is_not_an_error(monkeypatch):
    # The retry's fetch and reclassification can both succeed and still
    # come back with no company - a genuine "this email doesn't name one",
    # not a failure. That must fall through the same as a snippet-only
    # non-match: no warning recorded, and the message just doesn't show up.
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "We Got It: Thanks for applying for Senior Software Engineer",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "Thanks so much for your interest - we'll follow up soon with next steps.",
                    "looks_like_rejection": False,
                }
            ]
            if "thanks for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "",
            "title": "",
            "location": "",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_full_text",
        lambda msg_id, service=None: "A generic confirmation that never actually names the employer.",
    )

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert any("Untracked applications (0)" in s.value for s in at.subheader)
    assert not any(b.key == "add_unlisted_app-1" for b in at.button)
    assert at.warning == []


def test_skipped_unlisted_application_no_longer_counts_as_pending(monkeypatch):
    # Regression guard: the "Untracked applications (N)" header and "All
    # clear" caption used to only treat "added"/"dismissed" as finished -
    # a "skipped" (dedup safety net fired on click) or "invalid" (no usable
    # company) outcome still has no further action available (see
    # _render_unlisted_application), but kept inflating N and suppressing
    # "All clear" forever.
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    assert any("Untracked applications (1)" in s.value for s in at.subheader)

    # Something else tracks this exact posting between the scan and the
    # click - the write-time dedup safety net fires, reporting "skipped".
    storage.save_applied([{"company": "Acme", "title": "Backend Engineer", "link": ""}])
    at = at.button(key="add_unlisted_app-1").click().run()

    assert not at.exception
    assert any("Untracked applications (0)" in s.value for s in at.subheader)
    assert any("All clear" in c.value for c in at.caption)


def test_unlisted_scan_errors_are_cleared_by_a_later_failed_rescan(monkeypatch):
    # Regression guard: a Gmail auth/search failure on rescan used to leave
    # a previous successful scan's Ollama-classification-failure warnings
    # on screen, misattributed to the new (unrelated) failure.
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )

    def flaky_extract(description, model=job_extract.DEFAULT_MODEL, provider=None):
        raise ollama_client.OllamaError("Could not reach Ollama")

    monkeypatch.setattr(job_extract, "extract_fields", flaky_extract)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    assert any("Could not reach Ollama" in w.value for w in at.warning)

    def failing_get_service():
        raise gmail_client.GmailAuthError("Sign-in expired")

    monkeypatch.setattr(gmail_client, "get_service", failing_get_service)
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert not any("Could not reach Ollama" in w.value for w in at.warning)


def test_unlisted_scan_errors_are_cleared_by_a_later_gmail_error_on_get_service(monkeypatch):
    # Same regression as test_unlisted_scan_errors_are_cleared_by_a_later_
    # failed_rescan, but for the plain GmailError branch of get_service()
    # (as opposed to GmailAuthError) - a distinct early return in
    # _scan_unlisted_applications that must also clear UNLISTED_ERRORS_KEY.
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )

    def flaky_extract(description, model=job_extract.DEFAULT_MODEL, provider=None):
        raise ollama_client.OllamaError("Could not reach Ollama")

    monkeypatch.setattr(job_extract, "extract_fields", flaky_extract)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    assert any("Could not reach Ollama" in w.value for w in at.warning)

    def failing_get_service():
        raise gmail_client.GmailError("Gmail is unavailable")

    monkeypatch.setattr(gmail_client, "get_service", failing_get_service)
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert not any("Could not reach Ollama" in w.value for w in at.warning)


def test_unlisted_scan_errors_are_cleared_by_a_later_gmail_error_on_search(monkeypatch):
    # Same regression again, for the GmailError branch raised by
    # search_messages() rather than get_service().
    _connect_for_unlisted_scan(monkeypatch)

    # Keyed on the unlisted-applications query specifically, not a raw call
    # count - the page also calls search_messages() for other scans with a
    # different query, and those must not affect which branch this takes.
    calls = {"unlisted": 0}

    def flaky_search(query, service=None, max_results=5):
        if "thank you for applying" not in query:
            return []
        calls["unlisted"] += 1
        if calls["unlisted"] == 1:
            return [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
        raise gmail_client.GmailError("Gmail search failed")

    monkeypatch.setattr(gmail_client, "search_messages", flaky_search)

    def flaky_extract(description, model=job_extract.DEFAULT_MODEL, provider=None):
        raise ollama_client.OllamaError("Could not reach Ollama")

    monkeypatch.setattr(job_extract, "extract_fields", flaky_extract)

    # The first unlisted scan runs automatically on initial render (see
    # render()'s "UNLISTED_KEY not in st.session_state" auto-scan), so this
    # first .run() is already the successful scan; the button click below
    # is the second call, which raises GmailError.
    at = AppTest.from_function(_render_mail).run()
    assert any("Could not reach Ollama" in w.value for w in at.warning)

    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert not any("Could not reach Ollama" in w.value for w in at.warning)


def test_adding_untracked_application_creates_applied_record(monkeypatch):
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    at = at.button(key="add_unlisted_app-1").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert len(applied) == 1
    assert applied[0]["company"] == "Acme"
    assert applied[0]["title"] == "Backend Engineer"
    assert applied[0]["status"] == "Applied"
    assert applied[0]["date_applied"]
    assert not any(b.key == "add_unlisted_app-1" for b in at.button)


def test_adding_untracked_application_fetches_link_from_message_body(monkeypatch):
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    at = at.button(key="add_unlisted_app-1").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert applied[0]["link"] == "https://acme.example/jobs/42"


def test_adding_untracked_application_surfaces_a_link_lookup_failure(monkeypatch):
    """A real get_message_link failure (auth, API, shape) must not look
    identical to "no link found in this email" - see UNLISTED_LINK_ERROR_KEY,
    the same fix already made for _add_opportunity_as_saved. A second,
    still-pending item (Globex) is included so the per-item detail cards
    actually render instead of collapsing to the "All clear" summary (see
    test_skipped_unlisted_application_no_longer_counts_as_pending) - that
    collapse is intentional, established behavior once nothing is left
    pending, not something this test should fight."""
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                },
                {
                    "id": "app-2",
                    "thread_id": "t2",
                    "subject": "Thank you for applying to Globex",
                    "sender": "careers@globex.example",
                    "date": "Tue, 2 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                },
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme" if "Acme" in description else "Globex",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )

    def raising_get_link(msg_id, service=None, company="", title=""):
        raise gmail_client.GmailError("boom")

    monkeypatch.setattr(gmail_client, "get_message_link", raising_get_link)

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    at = at.button(key="add_unlisted_app-1").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert applied[0]["link"] == ""
    assert any("couldn't fetch the posting link" in c.value and "boom" in c.value for c in at.caption)


def test_adding_untracked_application_fetches_description_from_posting_link(monkeypatch):
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "Remote",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/42",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "Full posting text from the link.")

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    at = at.button(key="add_unlisted_app-1").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert applied[0]["description"] == "Full posting text from the link."


def test_dismissing_untracked_application_hides_buttons_without_saving(monkeypatch):
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-1",
                    "thread_id": "t1",
                    "subject": "Thank you for applying to Acme",
                    "sender": "careers@acme.example",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "We received your application.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    at = at.button(key="dismiss_unlisted_app-1").click().run()

    assert not at.exception
    assert storage.load_applied() == []
    assert not any(b.key == "add_unlisted_app-1" for b in at.button)


def test_find_untracked_applications_skips_messages_without_a_clear_company(monkeypatch):
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-2",
                    "thread_id": "t2",
                    "subject": "Some newsletter",
                    "sender": "newsletter@example.com",
                    "date": "Mon, 1 Jan 2026",
                    "snippet": "thank you for applying to our giveaway",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "",
            "title": "",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert any("No untracked application emails found." in c.value for c in at.caption)
    assert not any(b.key == "add_unlisted_app-2" for b in at.button)


def test_find_untracked_applications_query_does_not_exclude_tracked_companies(monkeypatch):
    """The Gmail query itself no longer excludes by company name - a
    company with some other role already tracked can still have a
    genuinely untracked application against it. See
    test_find_untracked_applications_filters_out_already_tracked_company_named_only_in_body
    for the company+title check that happens after extraction instead."""
    _connect_for_unlisted_scan(monkeypatch)
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    storage.save_saved([{"company": "Initech", "title": "DevOps", "link": "", "date_saved": "2026-01-01"}])

    captured_queries = []

    def fake_search(query, service=None, max_results=5):
        captured_queries.append(query)
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()
    at.button(key="scan_unlisted_btn").click().run()

    unlisted_query = next(q for q in captured_queries if "thank you for applying" in q)
    assert "-subject:" not in unlisted_query


def test_find_untracked_applications_surfaces_a_different_role_at_a_saved_company(monkeypatch):
    """Regression guard, genericized from a real ATS (Lever) confirmation
    email observed live: a company already Saved for one role must not
    suppress a genuine application-confirmation email for a different role
    at that same company."""
    _connect_for_unlisted_scan(monkeypatch)
    storage.save_saved([{"company": "Acme", "title": "C++ Software Developer", "link": "", "date_saved": "2026-01-01"}])

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-4",
                    "thread_id": "t4",
                    "subject": "Thank you for your application to Acme",
                    "sender": "Acme <no-reply@hire.eu.lever.co>",
                    "date": "Mon, 23 Nov 2026",
                    "snippet": (
                        "Dear there, Thank you for your interest in Acme! We wanted to let you know "
                        "we received your application for Senior Backend Python Developer, If your "
                        "experience and skills match our needs for the role we'll contact you to "
                        "explain further details."
                    ),
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Senior Backend Python Developer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert any("Untracked applications (1)" in s.value for s in at.subheader)
    assert any(b.key == "add_unlisted_app-4" for b in at.button)


def test_find_untracked_applications_falls_back_to_company_only_when_title_is_blank(monkeypatch):
    """Regression guard, genericized from a real referral email observed
    live: a referral's subject+snippet doesn't always name a specific
    role, so extraction comes back with an empty title. With no title to
    compare, the already-tracked check must fall back to company-only
    matching rather than treat the blank title as proof this is a
    different, untracked role."""
    _connect_for_unlisted_scan(monkeypatch)
    storage.save_applied([{"company": "Acme", "title": "Senior Software Engineer", "status": "Applied"}])

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-5",
                    "thread_id": "t5",
                    "subject": "You've Been Referred to Acme by a Colleague",
                    "sender": "Acme Human Resources <hr@acme.example>",
                    "date": "Mon, 26 Oct 2026",
                    "snippet": (
                        "Hello there, We're pleased to share that a colleague referred you for an "
                        "opportunity with Acme. At Acme, we're driven by innovation and inspired by"
                    ),
                    "looks_like_rejection": False,
                }
            ]
            if "you have been referred" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert any("No untracked application emails found." in c.value for c in at.caption)
    assert not any(b.key == "add_unlisted_app-5" for b in at.button)


def test_referral_email_requires_popup_confirmation_before_adding(monkeypatch):
    """A referral notice ("you've been referred...") means a colleague
    submitted you, not that you applied - it must not get the same
    one-click "Add to Applied Positions" / "Dismiss" pair as a real
    application-received email. Instead it should only offer a "Review
    referral" button that opens a confirmation popup (see
    gmail_client.REFERRAL_PHRASES / mail_view._confirm_referral_dialog)."""
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-6",
                    "thread_id": "t6",
                    "subject": "You have been referred to Microsoft",
                    "sender": "donotreply@email.careers.microsoft.com",
                    "date": "Tue, 3 Nov 2026",
                    "snippet": "A colleague referred you for an opportunity at Microsoft.",
                    "looks_like_rejection": False,
                }
            ]
            if "you have been referred" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Microsoft",
            "title": "Backend Software Engineer II",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert any("Untracked applications (1)" in s.value for s in at.subheader)
    assert not any(b.key == "add_unlisted_app-6" for b in at.button)
    assert not any(b.key == "dismiss_unlisted_app-6" for b in at.button)
    assert any(b.key == "review_referral_app-6" for b in at.button)
    # Nothing added just from the scan surfacing it.
    assert storage.load_applied() == []

    at = at.button(key="review_referral_app-6").click().run()

    assert not at.exception
    # The dialog opened with its own confirm/dismiss pair - still nothing
    # added until the user explicitly confirms inside the popup (see
    # mail_view._confirm_referral_dialog).
    assert any(b.key == "confirm_referral_add_app-6" for b in at.button)
    assert any(b.key == "confirm_referral_dismiss_app-6" for b in at.button)
    assert storage.load_applied() == []


def test_confirming_referral_dialog_adds_to_applied_positions(monkeypatch):
    """Genericized from a real referral email ("You've been referred to
    Riskified!") that named a role in the body but not the subject, and
    said "no need to re-submit your CV" - the colleague's referral already
    constitutes the application, so there's nothing left for the user to
    do. That's the bar for "Applied" here, same as any other tracked
    position: not that the user personally clicked submit, but that no
    action remains on their end. Once the user explicitly confirms inside
    the popup (see test_referral_email_requires_popup_confirmation_before_
    adding for the "nothing added yet" half of this flow), it must go
    through the same path as a one-click unlisted add: status "Applied",
    dated today, and counted out of "Untracked applications"."""
    _connect_for_unlisted_scan(monkeypatch)

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-7",
                    "thread_id": "t7",
                    "subject": "You've been referred to Globex!",
                    "sender": "no-reply@globex.example",
                    "date": "Sun, 13 Dec 2026",
                    "snippet": (
                        "Hi there, We're reaching out to you because someone on our Globex team "
                        "thinks you'd be a great fit for Data Engineer role at Globex. There's no "
                        "need to re-submit your CV - we already have your application on file."
                    ),
                    "looks_like_rejection": False,
                }
            ]
            if "you have been referred" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Globex",
            "title": "Data Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()
    at = at.button(key="review_referral_app-7").click().run()
    at = at.button(key="confirm_referral_add_app-7").click().run()

    assert not at.exception
    applied = storage.load_applied()
    assert len(applied) == 1
    assert applied[0]["company"] == "Globex"
    assert applied[0]["title"] == "Data Engineer"
    assert applied[0]["status"] == "Applied"
    assert applied[0]["date_applied"] == dt.date.today().isoformat()
    assert any("Untracked applications (0)" in s.value for s in at.subheader)


def test_add_opportunity_as_saved_skips_the_same_posting_already_saved(monkeypatch):
    """JobIdentityMatcher (via JobIngestionService) is the sole duplicate
    guard for opportunities - no company-level pre-check runs before it
    (see test_adding_opportunity_for_a_distinct_role_at_an_already_tracked_
    company_is_added for why one was removed)."""
    from src import mail_view

    storage.save_saved([{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}])
    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/1",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    from src import llm_providers

    msg = {"id": "opp-1", "subject": "Backend Engineer at Acme", "snippet": "New job alert"}
    company, added = mail_view._add_opportunity_as_saved(msg, llm_providers.PROVIDERS["Local (Ollama)"])

    assert added is False
    assert company == "Acme"
    assert storage.load_saved() == [
        {"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}
    ]


def test_add_opportunity_as_saved_is_not_blocked_by_a_matching_jobs_only_hit(monkeypatch):
    # Regression guard for a real bug: a job-alert email whose posting is
    # already sitting in Matching Jobs (very likely, since that's often
    # how the posting was first surfaced) must still be addable to Saved
    # Positions - Matching Jobs is a staging list of undecided candidates,
    # not a destination, so it must never be treated as "already tracked"
    # here (see JobIngestionService.ingest_tracked_record's own docstring).
    from src import mail_view

    storage.save_matched([{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}])
    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/1",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    from src import llm_providers

    msg = {"id": "opp-1", "subject": "Backend Engineer at Acme", "snippet": "New job alert"}
    company, added = mail_view._add_opportunity_as_saved(msg, llm_providers.PROVIDERS["Local (Ollama)"])

    assert added is True
    assert company == "Acme"
    saved = storage.load_saved()
    assert len(saved) == 1
    assert saved[0]["company"] == "Acme"
    # The Matching Jobs copy is left as-is - job_matching.py's tracked_
    # elsewhere()/mark_status_from_reality() (via matches_view.py) can
    # reconcile it once the user revisits that match, but not on its own.
    assert len(storage.load_matched()) == 1


def test_add_unlisted_as_applied_is_not_blocked_by_a_matching_jobs_only_hit(monkeypatch):
    # Same bug, Applied Positions side: a real application-confirmation
    # email for a job already sitting in Matching Jobs must still be
    # recorded as Applied, not silently refused with no way to recover it.
    from src import mail_view

    storage.save_matched([{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}])
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/1",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    item = {
        "msg": {"id": "app-1", "subject": "Thank you for applying to Acme"},
        "fields": {"company": "Acme", "title": "Backend Engineer", "location": "", "salary": ""},
    }
    added = mail_view._add_unlisted_as_applied(item)

    assert added is True
    applied = storage.load_applied()
    assert len(applied) == 1
    assert applied[0]["company"] == "Acme"
    assert applied[0]["status"] == "Applied"
    assert len(storage.load_matched()) == 1


def test_add_unlisted_as_applied_has_a_dedup_safety_net_below_the_pre_check(monkeypatch):
    from src import mail_view

    storage.save_applied([{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}])
    monkeypatch.setattr(
        gmail_client,
        "get_message_link",
        lambda msg_id, service=None, company="", title="": "https://acme.example/jobs/1",
    )
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    item = {
        "msg": {"id": "app-1", "subject": "Thank you for applying to Acme"},
        "fields": {"company": "Acme", "title": "Backend Engineer", "location": "", "salary": ""},
    }
    added = mail_view._add_unlisted_as_applied(item)

    assert added is False
    assert storage.load_applied() == [
        {"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}
    ]


def test_add_unlisted_as_applied_reports_a_missing_company_distinctly_from_already_tracked(monkeypatch):
    # Regression guard: an "invalid" (no usable company) result used to be
    # stored under the same "skipped" session-state action as a real
    # duplicate, which _render_unlisted_application showed as "already
    # tracked" - wrong, since nothing was written anywhere.
    from src import mail_view

    item = {
        "msg": {"id": "app-9", "subject": "Thank you for applying"},
        "fields": {"company": "", "title": "Backend Engineer", "location": "", "salary": ""},
    }
    added = mail_view._add_unlisted_as_applied(item)

    assert added is False
    assert storage.load_applied() == []
    assert mail_view.st.session_state[mail_view.UNLISTED_ACTIONS_KEY]["app-9"] == "invalid"


def test_adding_opportunity_already_saved_skips_without_duplicating(monkeypatch):
    # Same company AND same title, with no link on either side - a genuine
    # duplicate under JobIdentityMatcher's company+title fallback.
    _connect_with_one_opportunity(monkeypatch)
    storage.save_saved([{"company": "Acme", "title": "Backend Engineer", "link": "", "date_saved": "2026-01-01"}])

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    assert storage.load_saved() == [
        {"company": "Acme", "title": "Backend Engineer", "link": "", "date_saved": "2026-01-01"}
    ]
    assert any("already tracked in Saved Jobs" in c.value for c in at.caption)
    assert not any(b.key == "add_opportunity_opp-1" for b in at.button)


def test_adding_opportunity_already_applied_skips_without_duplicating(monkeypatch):
    # Same company AND same title - see the test above for why both must
    # match for this to be a real duplicate rather than a distinct role.
    _connect_with_one_opportunity(monkeypatch)
    storage.save_applied([{"company": "Acme", "title": "Backend Engineer", "status": "Applied"}])

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    assert storage.load_saved() == []
    assert any("already tracked in Applied Positions" in c.value for c in at.caption)


def test_adding_opportunity_for_a_distinct_role_at_an_already_tracked_company_is_added(monkeypatch):
    """Regression guard for the bug report: mail_view used to reject an
    opportunity purely because its *company* was already tracked, even
    when the role (title) was different and neither side had a link to
    compare - silently dropping a real, distinct second opening. There is
    no company-level pre-check any more; JobIdentityMatcher alone decides,
    and it never matches on company alone."""
    _connect_with_one_opportunity(monkeypatch)
    storage.save_saved([{"company": "Acme", "title": "Backend Engineer", "link": "", "date_saved": "2026-01-01"}])

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Acme",
            "title": "Data Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert len(saved) == 2
    assert any(r["title"] == "Data Engineer" for r in saved)
    assert any("Added to Saved Positions" in c.value for c in at.caption)


def test_opportunity_with_no_extractable_company_is_reported_distinctly_from_already_tracked(monkeypatch):
    # Regression guard: ingest_tracked_record's "invalid" (no usable
    # company) result used to be rendered identically to a real duplicate
    # ("already tracked") - misleading, since nothing was actually saved
    # anywhere and the real reason was a failed extraction.
    _connect_with_one_opportunity(monkeypatch)
    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    assert storage.load_saved() == []
    assert any("Couldn't identify a company" in c.value for c in at.caption)
    assert not any("already tracked" in c.value.lower() for c in at.caption)


def test_invalid_opportunity_no_longer_counts_as_pending_for_save_all(monkeypatch):
    # Regression guard: the "Save all as Saved Positions" button's pending
    # list excluded "added"/"dismissed"/"skipped" but not "invalid" - the
    # same bug already fixed for "Untracked applications" (see
    # test_skipped_unlisted_application_no_longer_counts_as_pending), left
    # unfixed one section over for job-alert opportunities.
    _connect_with_one_opportunity(monkeypatch)
    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "",
            "title": "Backend Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    assert any(b.key == "add_all_opportunities_btn" for b in at.button)

    at = at.button(key="add_opportunity_opp-1").click().run()

    assert not at.exception
    assert storage.load_saved() == []
    assert not any(b.key == "add_all_opportunities_btn" for b in at.button)


def test_save_all_skips_true_duplicates_but_adds_a_distinct_role_at_the_same_company(monkeypatch):
    _connect_with_two_opportunities(monkeypatch)
    storage.save_saved([{"company": "Acme", "title": "Engineer", "link": "", "date_saved": "2026-01-01"}])

    monkeypatch.setattr(
        job_extract,
        "extract_opportunity_fields",
        lambda subject, snippet, model=job_extract.DEFAULT_MODEL, provider=None: {
            # The Acme opportunity is a true duplicate (same title, no
            # link either side); the Globex one is a distinct company+role.
            "company": "Acme" if "Acme" in subject else "Globex",
            "title": "Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="add_all_opportunities_btn").click().run()

    assert not at.exception
    saved = storage.load_saved()
    assert sorted(r["company"] for r in saved) == ["Acme", "Globex"]
    assert not any(b.key == "add_opportunity_opp-1" for b in at.button)
    assert not any(b.key == "add_opportunity_opp-2" for b in at.button)


def test_opportunities_scan_excludes_already_tracked_companies(monkeypatch):
    _connect()
    from src import mail_view

    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])
    storage.save_saved([{"company": "Initech", "title": "DevOps", "link": "", "date_saved": "2026-01-01"}])

    captured_queries = []

    def fake_search(query, service=None, max_results=5):
        captured_queries.append(query)
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    AppTest.from_function(_render_mail).run()

    # build_company_query now also excludes the same digest senders, and
    # all three Mail Inbox scans share the same newer_than window, so
    # neither alone distinguishes the opportunities query anymore - only
    # it carries the known-company "-subject:" exclusions.
    opportunities_query = next(q for q in captured_queries if '-subject:"Acme"' in q)
    assert '-subject:"Initech"' in opportunities_query


def test_all_three_auto_scans_use_the_narrowed_gmail_window(monkeypatch):
    # Regression guard for a real quota-exhaustion incident: unbounded (or
    # the 14/30-day defaults) per-company and digest searches, fired once
    # per tracked company plus two more on every session's first Mail
    # Inbox load, blew through Gmail's per-minute query-cost quota. Every
    # query Mail Inbox issues must carry the scan-window value (defaulting
    # to mail_view.DEFAULT_SCAN_WINDOW_DAYS), not whichever default
    # gmail_client's own query builders fall back to.
    from src import mail_view

    _connect()
    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])

    captured_queries = []

    def fake_search(query, service=None, max_results=5):
        captured_queries.append(query)
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()

    assert not at.exception
    assert at.number_input(key=mail_view.SCAN_WINDOW_DAYS_KEY).value == mail_view.DEFAULT_SCAN_WINDOW_DAYS
    assert len(captured_queries) == 3
    window_clause = f"newer_than:{mail_view.DEFAULT_SCAN_WINDOW_DAYS}d"
    assert all(window_clause in q for q in captured_queries), captured_queries


def test_changing_scan_window_and_rescanning_uses_the_new_value(monkeypatch):
    from src import mail_view

    _connect()
    monkeypatch.setattr(mail_view, "_authorize_button", _fake_authorize_button(None))
    monkeypatch.setattr(gmail_client, "get_service", lambda: "fake-service")
    monkeypatch.setattr(gmail_client, "get_connected_email", lambda service=None: "me@gmail.com")
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])

    captured_queries = []

    def fake_search(query, service=None, max_results=5):
        captured_queries.append(query)
        return []

    monkeypatch.setattr(gmail_client, "search_messages", fake_search)

    at = AppTest.from_function(_render_mail).run()
    captured_queries.clear()
    at = at.number_input(key=mail_view.SCAN_WINDOW_DAYS_KEY).set_value(10).run()
    at = at.button(key="scan_gmail_btn").click().run()

    assert not at.exception
    assert captured_queries
    assert all("newer_than:10d" in q for q in captured_queries)


def test_find_untracked_applications_filters_out_already_tracked_company_named_only_in_body(monkeypatch):
    """Regression guard: an ATS confirmation with a generic subject (no
    company name in it) isn't caught by the Gmail query's subject-scoped
    exclusion - it must still be filtered once extraction reveals the real
    company+title match one already tracked."""
    _connect_for_unlisted_scan(monkeypatch)
    storage.save_applied([{"company": "Plaee", "title": "Back End Engineer", "status": "Applied"}])

    monkeypatch.setattr(
        gmail_client,
        "search_messages",
        lambda query, service=None, max_results=5: (
            [
                {
                    "id": "app-3",
                    "thread_id": "t3",
                    "subject": "We Got It: Thanks for applying for Back End Engineer",
                    "sender": "no-reply@plaee.comeet-notifications.com",
                    "date": "Thu, 29 Oct 2026 15:12:54 +0000",
                    "snippet": "Hi, Thank you for applying for a position at Plaee. We received your information.",
                    "looks_like_rejection": False,
                }
            ]
            if "thank you for applying" in query
            else []
        ),
    )
    monkeypatch.setattr(
        job_extract,
        "extract_fields",
        lambda description, model=job_extract.DEFAULT_MODEL, provider=None: {
            "company": "Plaee",
            "title": "Back End Engineer",
            "location": "",
            "salary": "",
        },
    )

    at = AppTest.from_function(_render_mail).run()
    at = at.button(key="scan_unlisted_btn").click().run()

    assert not at.exception
    assert any("No untracked application emails found." in c.value for c in at.caption)
    assert not any(b.key == "add_unlisted_app-3" for b in at.button)
