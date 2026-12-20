import json

import pytest
from cryptography.fernet import Fernet

from src import gmail_client


def _set_encryption_key(monkeypatch, key: bytes | None = None) -> bytes:
    key = key or Fernet.generate_key()
    monkeypatch.setenv(gmail_client.TOKEN_ENCRYPTION_KEY_ENV_VAR, key.decode())
    return key


def _write_encrypted_token(path, key: bytes, payload: bytes = b"{}") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(Fernet(key).encrypt(payload))


def test_build_company_query():
    query = gmail_client.build_company_query("Acme Corp")
    # Scoped to the subject, not a full-text body match - a bare body
    # mention (a newsletter plugging an unrelated course "in partnership
    # with Acme Corp", a promo listing it among other brand names, a
    # calendar invite's .ics metadata) isn't actually about an application.
    assert 'subject:"Acme Corp"' in query
    assert '"Acme Corp"' not in query.replace('subject:"Acme Corp"', "")
    # Excludes job-alert digest senders, which can still name a tracked
    # company directly in the subject ("Senior Engineer at Acme Corp and 9
    # more jobs...") - that's a new job ad, not an application update.
    assert '-from:("LinkedIn Job Alerts")' in query
    assert '-from:("Glassdoor Jobs")' in query
    assert gmail_client.build_company_query("  ") == ""


def test_build_company_query_is_unbounded_by_date_unless_asked():
    assert "newer_than" not in gmail_client.build_company_query("Acme Corp")


def test_build_company_query_adds_newer_than_when_given():
    query = gmail_client.build_company_query("Acme Corp", newer_than_days=3)
    assert "newer_than:3d" in query


def test_build_company_query_also_tries_the_part_before_the_dot_for_a_domain_shaped_name():
    """A company saved as its own domain (e.g. "Koda.security") won't
    actually be spelled that way in real mail about it - observed live,
    Koda's own screening-interview invite names it in the subject as plain
    "Koda", never "Koda.security", so the exact phrase alone matched
    nothing."""
    query = gmail_client.build_company_query("Koda.security")
    assert 'subject:"Koda.security"' in query
    assert 'subject:"Koda"' in query
    assert " OR " in query


def test_build_company_query_skips_the_dot_fallback_when_the_name_has_no_dot():
    query = gmail_client.build_company_query("Acme Corp")
    assert query.count("subject:") == 1


def test_build_company_query_excludes_a_digest_that_names_the_company_in_its_own_subject():
    """A LinkedIn/Glassdoor digest's subject sometimes names a tracked
    company directly, not just buried in the body - observed live, a
    Glassdoor digest titled "System Integration Engineer at Applied
    Materials and 9 more jobs in Tel Aviv-Yafo for you. Apply Now."
    (genericized here to Acme). That's a new job ad, not an update on an
    existing application, so the sender exclusion has to hold regardless
    of whether the company name is in the subject or buried in the body -
    it can't be allowed to only cover the body-match case."""
    digest_subject = "System Integration Engineer at Acme and 9 more jobs in Tel Aviv-Yafo for you. Apply Now."
    # The digest subject above does name the company - confirms this test
    # is guarding the right case (a subject match), not a body-only one
    # that subject-scoping would already rule out by itself.
    assert "Acme" in digest_subject

    query = gmail_client.build_company_query("Acme")
    # Only the sender exclusion stops that digest from surfacing as an
    # "update" on the Acme application.
    assert '-from:("Glassdoor Jobs")' in query
    assert '-from:("LinkedIn Job Alerts")' in query


def test_build_new_opportunities_query():
    query = gmail_client.build_new_opportunities_query(newer_than_days=7)
    assert "newer_than:7d" in query
    assert 'from:("LinkedIn Job Alerts")' in query
    assert 'from:("Glassdoor Jobs")' in query


def test_build_new_opportunities_query_excludes_known_companies():
    query = gmail_client.build_new_opportunities_query(["Jeen.ai", "Koda.security"])
    assert '-subject:"Jeen.ai"' in query
    assert '-subject:"Koda.security"' in query


def test_build_unlisted_applications_query_does_not_exclude_known_companies():
    """Unlike build_new_opportunities_query, this one deliberately doesn't
    exclude by company name - a company with some other role already
    tracked can still have a genuinely untracked application against it
    (see mail_view._application_already_tracked, which checks company+title
    once extraction knows both)."""
    query = gmail_client.build_unlisted_applications_query(newer_than_days=30)
    assert "newer_than:30d" in query
    assert '"thank you for applying"' in query
    assert "-subject:" not in query


def test_application_received_phrases_do_not_catch_an_ats_identity_verification_email():
    """Locks in a known gap, not a fix: an ATS identity-verification
    "action needed" email can say "Thank you for your application" without
    matching any phrase in APPLICATION_RECEIVED_PHRASES - observed live
    (Akamai, genericized here): "Thank you for your application. Just one
    more step before you get started. You must confirm your identity using
    the one-time passcode: ######." None of "thank you for applying", "we
    received your application", etc. is an exact substring of that text,
    so the untracked-applications keyword query would never surface it.
    Documented here so a future change to the phrase list is a deliberate
    decision, not an accidental regression discovered the hard way again."""
    email_text = (
        "Hello Jordan Smith, Thank you for your application. Just one more step before you get "
        "started. You must confirm your identity using the one-time passcode: 000000. Note: This "
        "code will expire in 10 minutes."
    ).lower()
    assert not any(phrase in email_text for phrase in gmail_client.APPLICATION_RECEIVED_PHRASES)


def test_looks_like_rejection():
    assert gmail_client.looks_like_rejection("Unfortunately, we will not be moving forward.")
    assert gmail_client.looks_like_rejection("We've decided to move forward with other candidates.")
    assert not gmail_client.looks_like_rejection("Thanks for applying! We'll be in touch.")


def test_looks_like_rejection_catches_ashby_style_rejection_with_no_other_candidates_wording():
    # Regression for a real rejection email that none of the existing
    # keywords caught: "We've decided to move forward with candidates whose
    # experience more closely matches what we need for this role right
    # now." - a rejection, but phrased with no "other"/"other candidates"
    # anywhere, and no other existing keyword either.
    assert gmail_client.looks_like_rejection(
        "We reviewed your application carefully. We've decided to move forward with candidates "
        "whose experience more closely matches what we need for this role right now."
    )


def test_looks_like_rejection_catches_decided_not_to_move_forward_wording():
    # Regression for a real rejection email that none of the existing
    # keywords caught: "Thank you for your interest ... After reviewing
    # your background and experience, we've decided not to move forward
    # at this time." - distinct word order from "not moving forward" /
    # "will not be moving forward" above, so it slipped through with no
    # warning shown in the untracked-applications scan.
    assert gmail_client.looks_like_rejection(
        "Thank you for your interest in the role. After reviewing your background and experience, "
        "we've decided not to move forward at this time."
    )


def test_looks_like_rejection_does_not_flag_a_plain_forward_progress_update():
    # Guard against the new keyword over-matching: genuinely moving a
    # candidate's own application forward must not read as a rejection.
    assert not gmail_client.looks_like_rejection(
        "Great news - we'd like to move you forward to the next round of interviews."
    )


def test_requested_scopes_are_exactly_openid_email_and_gmail_readonly():
    """This app requests exactly these three scopes - no more, no less -
    so the OAuth consent screen only ever lists what's actually needed."""
    assert gmail_client.SCOPES == [
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/gmail.readonly",
    ]


def test_scopes_are_exactly_read_only():
    """Enforces the read-only constraint at the OAuth-scope level: the
    requested scopes must include gmail.readonly and nothing broader."""
    assert "https://www.googleapis.com/auth/gmail.readonly" in gmail_client.SCOPES
    forbidden = ["send", "modify", "compose", "insert", "mail.google.com", "settings"]
    for scope in gmail_client.SCOPES:
        lowered = scope.lower()
        for bad in forbidden:
            assert bad not in lowered, f"scope {scope!r} looks broader than read-only ({bad!r})"


def test_scope_string_joins_scopes_with_spaces():
    assert gmail_client.scope_string() == " ".join(gmail_client.SCOPES)


def test_module_exposes_no_write_capability():
    """Enforces the read-only constraint: this client must never be able to
    send, modify, delete, or trash mail."""
    names = [name.lower() for name in dir(gmail_client)]
    for keyword in ("send", "modify", "delete", "trash"):
        assert not any(keyword in name for name in names), f"found a '{keyword}'-like capability in gmail_client"


def test_is_connected_false_when_no_token():
    assert not gmail_client.is_connected()


def test_is_connected_true_when_token_file_exists():
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.token_file().write_text("{}", encoding="utf-8")

    assert gmail_client.is_connected()


def test_is_app_configured_false_when_nothing_set():
    assert not gmail_client.is_app_configured()


def test_is_app_configured_false_when_encryption_key_missing(monkeypatch):
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(gmail_client.CLIENT_SECRET_ENV_VAR, "client-secret")

    assert not gmail_client.is_app_configured()


def test_is_app_configured_true_when_env_vars_set(monkeypatch):
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(gmail_client.CLIENT_SECRET_ENV_VAR, "client-secret")
    _set_encryption_key(monkeypatch)

    assert gmail_client.is_app_configured()
    assert gmail_client.client_id() == "client-id"
    assert gmail_client.client_secret() == "client-secret"


def test_secrets_take_priority_over_env_vars(monkeypatch):
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "from-env")
    monkeypatch.setattr(gmail_client.st, "secrets", {gmail_client.CLIENT_ID_ENV_VAR: "from-secrets"})

    assert gmail_client.client_id() == "from-secrets"


class _RaisingSecrets:
    """Stands in for st.secrets when reading secrets.toml fails - either
    because it doesn't exist (StreamlitSecretNotFoundError) or because it
    exists but can't be read, e.g. bad permissions (OSError)."""

    def __init__(self, to_raise: Exception):
        self._to_raise = to_raise

    def get(self, _key):
        raise self._to_raise


def test_get_secret_falls_through_env_when_secrets_file_missing(monkeypatch):
    monkeypatch.setattr(
        gmail_client.st,
        "secrets",
        _RaisingSecrets(gmail_client.StreamlitSecretNotFoundError("no secrets.toml")),
    )
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "from-env")

    assert gmail_client.client_id() == "from-env"


def test_get_secret_falls_through_env_when_secrets_file_unreadable(monkeypatch):
    """Streamlit's own Secrets._parse_toml_file raises a bare PermissionError
    (an OSError) when secrets.toml exists but can't be read, distinct from
    StreamlitSecretNotFoundError's "doesn't exist at all" case - _get_secret
    must degrade the same way for both instead of crashing every page that
    calls client_id()/client_secret()/redirect_uri()/token_encryption_key()."""
    monkeypatch.setattr(gmail_client.st, "secrets", _RaisingSecrets(PermissionError("denied")))
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "from-env")

    assert gmail_client.client_id() == "from-env"


def test_get_secret_flags_unreadable_secrets_file_as_broken_not_unconfigured(monkeypatch):
    """A PermissionError must still be distinguished, via
    has_broken_secrets_file(), from the ordinary "no secrets.toml at all"
    case above - otherwise the operator sees the same "not set up yet"
    message a true first-time setup would get, with no sign their existing
    secrets.toml is broken (see mail_view._render_connect_section)."""
    monkeypatch.setattr(gmail_client.st, "secrets", _RaisingSecrets(PermissionError("denied")))

    assert gmail_client.has_broken_secrets_file() is None
    gmail_client.client_id()
    assert gmail_client.has_broken_secrets_file() == "secrets.toml exists but couldn't be read: denied"


def test_get_secret_flags_malformed_toml_as_broken():
    """Streamlit raises StreamlitSecretNotFoundError (not some other type)
    for a TOML parse error too, with error_id "failed-parsing-secrets-file"
    distinguishing it from the "no secrets.toml at all" case, which has
    error_id "no-secrets-found" (or none, for the plain hand-constructed
    instance the sibling test above uses). _get_secret must key off that
    error_id, not just the exception type, or a malformed file is silently
    read as "not configured" instead of being flagged as broken."""
    exc = gmail_client.StreamlitSecretNotFoundError(
        "Error parsing secrets file: bad syntax",
        error_id="failed-parsing-secrets-file",
    )

    class _RaisingSecretsWithErrorId:
        def get(self, _key):
            raise exc

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(gmail_client.st, "secrets", _RaisingSecretsWithErrorId())
        gmail_client.client_id()
        assert gmail_client.has_broken_secrets_file() == str(exc)


def test_get_secret_flags_non_utf8_secrets_file_as_broken_instead_of_crashing(monkeypatch):
    """Streamlit's own secrets parser doesn't catch UnicodeDecodeError (it
    only wraps FileNotFoundError and TOML parse errors) - a non-UTF-8
    secrets.toml raises it straight through st.secrets.get(). Before this
    was handled, every page calling client_id()/client_secret()/etc. would
    crash instead of degrading like the other broken-file cases above."""
    monkeypatch.setattr(
        gmail_client.st,
        "secrets",
        _RaisingSecrets(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")),
    )
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "from-env")

    assert gmail_client.client_id() == "from-env"
    assert gmail_client.has_broken_secrets_file() is not None


def test_get_secret_clears_broken_flag_once_secrets_read_succeeds(monkeypatch):
    """has_broken_secrets_file() reflects the *last* _get_secret() call, not
    a sticky flag from an earlier one - otherwise a transient failure (e.g.
    a file briefly unreadable mid-edit) would keep warning the operator
    after the real problem is gone."""
    monkeypatch.setattr(gmail_client.st, "secrets", _RaisingSecrets(PermissionError("denied")))
    gmail_client.client_id()
    assert gmail_client.has_broken_secrets_file() is not None

    monkeypatch.setattr(gmail_client.st, "secrets", {gmail_client.CLIENT_ID_ENV_VAR: "from-secrets"})
    gmail_client.client_id()
    assert gmail_client.has_broken_secrets_file() is None


def test_redirect_uri_defaults_when_not_configured():
    assert gmail_client.redirect_uri() == gmail_client.DEFAULT_REDIRECT_URI


def test_redirect_uri_overridable_via_env(monkeypatch):
    monkeypatch.setenv(gmail_client.REDIRECT_URI_ENV_VAR, "https://example.com/callback")

    assert gmail_client.redirect_uri() == "https://example.com/callback"


def test_save_token_raises_when_no_refresh_token(monkeypatch):
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(gmail_client.CLIENT_SECRET_ENV_VAR, "client-secret")

    with pytest.raises(gmail_client.GmailAuthError, match="refresh token"):
        gmail_client.save_token({"access_token": "at1"})

    assert not gmail_client.token_file().exists()


def test_save_token_raises_when_encryption_key_not_configured(monkeypatch):
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(gmail_client.CLIENT_SECRET_ENV_VAR, "client-secret")

    with pytest.raises(gmail_client.GmailAuthError, match=gmail_client.TOKEN_ENCRYPTION_KEY_ENV_VAR):
        gmail_client.save_token({"access_token": "at1", "refresh_token": "rt1"})

    assert not gmail_client.token_file().exists()


def test_save_token_writes_encrypted_credentials_file(monkeypatch):
    monkeypatch.setenv(gmail_client.CLIENT_ID_ENV_VAR, "client-id")
    monkeypatch.setenv(gmail_client.CLIENT_SECRET_ENV_VAR, "client-secret")
    key = _set_encryption_key(monkeypatch)

    gmail_client.save_token({"access_token": "at1", "refresh_token": "super-secret-rt"})

    assert gmail_client.token_file().exists()
    raw = gmail_client.token_file().read_bytes()
    # Not plaintext on disk.
    assert b"super-secret-rt" not in raw
    with pytest.raises((json.JSONDecodeError, UnicodeDecodeError)):
        json.loads(raw)

    saved = json.loads(Fernet(key).decrypt(raw))
    assert saved["refresh_token"] == "super-secret-rt"
    assert saved["client_id"] == "client-id"
    assert saved["client_secret"] == "client-secret"
    assert saved["scopes"] == gmail_client.SCOPES


def test_get_service_raises_when_not_authorized():
    with pytest.raises(gmail_client.GmailAuthError):
        gmail_client.get_service()


class _FakeCreds:
    def __init__(self, expired, refresh_token, token="access-token", raise_on_refresh=False):
        self.expired = expired
        self.refresh_token = refresh_token
        self.token = token
        self._raise_on_refresh = raise_on_refresh
        self.refreshed = False

    def refresh(self, request):
        if self._raise_on_refresh:
            raise gmail_client.RefreshError("boom")
        self.refreshed = True

    def to_json(self):
        return json.dumps({"ok": True})


def test_load_credentials_refreshes_expired_token(monkeypatch):
    key = _set_encryption_key(monkeypatch)
    _write_encrypted_token(gmail_client.token_file(), key)
    fake_creds = _FakeCreds(expired=True, refresh_token="r1")
    monkeypatch.setattr(gmail_client.Credentials, "from_authorized_user_info", staticmethod(lambda *a, **k: fake_creds))

    result = gmail_client._load_credentials()

    assert result is fake_creds
    assert fake_creds.refreshed
    decrypted = Fernet(key).decrypt(gmail_client.token_file().read_bytes())
    assert decrypted == json.dumps({"ok": True}).encode("utf-8")


def test_load_credentials_raises_and_clears_token_when_refresh_fails(monkeypatch):
    key = _set_encryption_key(monkeypatch)
    _write_encrypted_token(gmail_client.token_file(), key)
    fake_creds = _FakeCreds(expired=True, refresh_token="r1", raise_on_refresh=True)
    monkeypatch.setattr(gmail_client.Credentials, "from_authorized_user_info", staticmethod(lambda *a, **k: fake_creds))

    with pytest.raises(gmail_client.GmailAuthError, match="connection expired"):
        gmail_client._load_credentials()

    # A revoked/expired refresh token (invalid_grant) is cleared locally
    # rather than left around to fail the same way on every page load.
    assert not gmail_client.token_file().exists()


def test_load_credentials_raises_and_clears_token_when_expired_without_refresh_token(monkeypatch):
    key = _set_encryption_key(monkeypatch)
    _write_encrypted_token(gmail_client.token_file(), key)
    fake_creds = _FakeCreds(expired=True, refresh_token=None)
    monkeypatch.setattr(gmail_client.Credentials, "from_authorized_user_info", staticmethod(lambda *a, **k: fake_creds))

    with pytest.raises(gmail_client.GmailAuthError, match="connection expired"):
        gmail_client._load_credentials()

    assert not gmail_client.token_file().exists()


def test_load_credentials_returns_valid_token_unchanged(monkeypatch):
    key = _set_encryption_key(monkeypatch)
    _write_encrypted_token(gmail_client.token_file(), key)
    fake_creds = _FakeCreds(expired=False, refresh_token="r1")
    monkeypatch.setattr(gmail_client.Credentials, "from_authorized_user_info", staticmethod(lambda *a, **k: fake_creds))

    result = gmail_client._load_credentials()

    assert result is fake_creds
    assert not fake_creds.refreshed


def test_load_credentials_raises_missing_key_config_without_deleting_token(monkeypatch):
    # TOKEN_ENCRYPTION_KEY_ENV_VAR intentionally left unset.
    _write_encrypted_token(gmail_client.token_file(), Fernet.generate_key())

    with pytest.raises(gmail_client.GmailAuthError, match=gmail_client.TOKEN_ENCRYPTION_KEY_ENV_VAR):
        gmail_client._load_credentials()

    # A missing operator config, not a bad/revoked token - don't discard it.
    assert gmail_client.token_file().exists()


def test_load_credentials_raises_and_clears_token_when_undecryptable(monkeypatch):
    _set_encryption_key(monkeypatch)
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.token_file().write_bytes(b"not-a-valid-fernet-token")

    with pytest.raises(gmail_client.GmailAuthError, match="connection expired"):
        gmail_client._load_credentials()

    assert not gmail_client.token_file().exists()


def test_get_service_builds_client(monkeypatch):
    monkeypatch.setattr(gmail_client, "_load_credentials", lambda: "fake-creds")
    sentinel = object()
    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: sentinel)

    assert gmail_client.get_service() is sentinel


def test_get_service_wraps_build_errors(monkeypatch):
    monkeypatch.setattr(gmail_client, "_load_credentials", lambda: "fake-creds")

    def _boom(*a, **k):
        raise RuntimeError("no network")

    monkeypatch.setattr("googleapiclient.discovery.build", _boom)

    with pytest.raises(gmail_client.GmailError):
        gmail_client.get_service()


class _FakeProfileResource:
    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error

    def getProfile(self, userId):
        return self

    def execute(self):
        if self._error:
            raise self._error
        return self._response


class _FakeProfileService:
    def __init__(self, response=None, error=None):
        self._users = _FakeProfileResource(response, error)

    def users(self):
        return self._users


def test_get_connected_email_returns_profile_address():
    service = _FakeProfileService(response={"emailAddress": "me@gmail.com"})

    assert gmail_client.get_connected_email(service=service) == "me@gmail.com"


def test_get_connected_email_wraps_errors():
    service = _FakeProfileService(error=RuntimeError("no network"))

    with pytest.raises(gmail_client.GmailError):
        gmail_client.get_connected_email(service=service)


def test_disconnect_does_nothing_when_not_connected():
    gmail_client.disconnect()  # no token file - should not raise

    assert not gmail_client.token_file().exists()


def test_disconnect_revokes_and_deletes_local_token(monkeypatch):
    key = _set_encryption_key(monkeypatch)
    _write_encrypted_token(gmail_client.token_file(), key)
    fake_creds = _FakeCreds(expired=False, refresh_token="r1", token="access-token")
    monkeypatch.setattr(gmail_client.Credentials, "from_authorized_user_info", staticmethod(lambda *a, **k: fake_creds))

    revoked = {}

    def fake_post(url, params=None, timeout=None):
        revoked["url"] = url
        revoked["token"] = params.get("token")

    monkeypatch.setattr(gmail_client.requests, "post", fake_post)

    gmail_client.disconnect()

    assert not gmail_client.token_file().exists()
    assert revoked == {"url": gmail_client.REVOKE_URL, "token": "r1"}


def test_disconnect_still_deletes_token_when_revoke_fails(monkeypatch):
    key = _set_encryption_key(monkeypatch)
    _write_encrypted_token(gmail_client.token_file(), key)
    fake_creds = _FakeCreds(expired=False, refresh_token="r1")
    monkeypatch.setattr(gmail_client.Credentials, "from_authorized_user_info", staticmethod(lambda *a, **k: fake_creds))

    def fake_post(url, params=None, timeout=None):
        raise RuntimeError("offline")

    monkeypatch.setattr(gmail_client.requests, "post", fake_post)

    gmail_client.disconnect()

    assert not gmail_client.token_file().exists()


def test_disconnect_deletes_token_even_when_undecryptable(monkeypatch):
    """No encryption key configured (or a corrupted file) must never block
    clearing the local token - revocation is best-effort."""
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.token_file().write_bytes(b"opaque-bytes")

    def fake_post(*a, **k):
        raise AssertionError("should not attempt to revoke an undecryptable token")

    monkeypatch.setattr(gmail_client.requests, "post", fake_post)

    gmail_client.disconnect()

    assert not gmail_client.token_file().exists()


class _FakeExecutable:
    def __init__(self, response):
        self._response = response

    def execute(self):
        return self._response


class _FakeMessagesResource:
    def __init__(self, list_response, get_responses):
        self._list_response = list_response
        self._get_responses = get_responses

    def list(self, **kwargs):
        return _FakeExecutable(self._list_response)

    def get(self, **kwargs):
        return _FakeExecutable(self._get_responses[kwargs["id"]])


class _FakeService:
    def __init__(self, list_response, get_responses):
        self._messages_resource = _FakeMessagesResource(list_response, get_responses)

    def users(self):
        return self

    def messages(self):
        return self._messages_resource


def test_search_messages_parses_results_and_flags_rejections():
    list_response = {"messages": [{"id": "1"}, {"id": "2"}]}
    get_responses = {
        "1": {
            "id": "1",
            "threadId": "t1",
            "snippet": "Thanks for applying",
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "Your application"},
                    {"name": "From", "value": "hr@acme.com"},
                    {"name": "Date", "value": "Mon, 1 Jan 2026 10:00:00"},
                ]
            },
        },
        "2": {
            "id": "2",
            "threadId": "t2",
            "snippet": "Unfortunately, we will not be moving forward.",
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "Update on your application"},
                    {"name": "From", "value": "hr@acme.com"},
                    {"name": "Date", "value": "Tue, 2 Jan 2026 10:00:00"},
                ]
            },
        },
    }
    service = _FakeService(list_response, get_responses)

    messages = gmail_client.search_messages('"Acme"', service=service)

    assert len(messages) == 2
    assert messages[0] == {
        "id": "1",
        "thread_id": "t1",
        "subject": "Your application",
        "sender": "hr@acme.com",
        "date": "Mon, 1 Jan 2026 10:00:00",
        "snippet": "Thanks for applying",
        "looks_like_rejection": False,
    }
    assert messages[1]["looks_like_rejection"] is True


class _FakeExecutableByKey:
    def __init__(self, responses, key):
        self._responses = responses
        self._key = key

    def execute(self):
        return self._responses[self._key]


class _FakeMessagesResourceByFormat:
    """Like _FakeMessagesResource, but keyed by (id, format) so a test can
    give the metadata response and the full-body response for the same
    message id different content - needed to exercise
    search_messages's full-body rejection recheck, which fetches the same
    id twice (once format="metadata", once format="full") only when the
    first fetch's snippet doesn't already look like a rejection."""

    def __init__(self, list_response, get_responses):
        self._list_response = list_response
        self._get_responses = get_responses
        self.get_calls: list[tuple[str, str | None]] = []

    def list(self, **kwargs):
        return _FakeExecutable(self._list_response)

    def get(self, **kwargs):
        key = (kwargs["id"], kwargs.get("format"))
        self.get_calls.append(key)
        return _FakeExecutableByKey(self._get_responses, key)


class _FakeServiceByFormat:
    def __init__(self, list_response, get_responses):
        self.messages_resource = _FakeMessagesResourceByFormat(list_response, get_responses)

    def users(self):
        return self

    def messages(self):
        return self.messages_resource


def test_search_messages_rechecks_full_body_when_snippet_misses_a_rejection():
    """Regression for the real Koda.security rejection email: Gmail's
    snippet cut off right before the only phrase ("...with other
    candidates...") that would have matched a keyword, so subject+snippet
    alone read as a plain thank-you note. The full-body recheck must catch
    it."""
    metadata_msg = {
        "id": "1",
        "threadId": "t1",
        "snippet": "Hi Barak, thank you for the time you invested in our selection process. After weighing",
        "payload": {
            "headers": [
                {"name": "Subject", "value": "Founding Engineer Application Update"},
                {"name": "From", "value": "neta@koda.security"},
                {"name": "Date", "value": "Mon, 30 Nov 2026 09:18:17 +0000"},
            ]
        },
    }
    full_msg = {
        "id": "1",
        "payload": {
            "mimeType": "text/plain",
            "body": {"data": _b64("...we have decided to move forward with other candidates...")},
        },
    }
    get_responses = {("1", "metadata"): metadata_msg, ("1", "full"): full_msg}
    service = _FakeServiceByFormat({"messages": [{"id": "1"}]}, get_responses)

    messages = gmail_client.search_messages('"Koda.security"', service=service)

    assert messages[0]["looks_like_rejection"] is True
    assert messages[0]["snippet"] == metadata_msg["snippet"]  # the full body is never surfaced


def test_search_messages_rechecks_full_body_for_an_ashby_style_rejection_with_no_other_candidates_wording():
    """Regression for another real rejection email, from a different ATS
    (Ashby) than the Koda.security one above: its snippet cuts off before
    reaching the rejection sentence, and that sentence itself ("...decided
    to move forward with candidates whose experience more closely matches
    what we need for this role right now...") has no "other"/"other
    candidates" wording either - the keyword gap this regression guards,
    on top of the full-body-cutoff gap the Koda.security test guards."""
    metadata_msg = {
        "id": "1",
        "threadId": "t1",
        "snippet": "Hi Jordan, Thank you for your interest in the Backend Developer role and for taking the",
        "payload": {
            "headers": [
                {"name": "Subject", "value": "Your application to Acme"},
                {"name": "From", "value": "no-reply@ashbyhq.com"},
                {"name": "Date", "value": "Mon, 30 Nov 2026 13:46:00 +0000"},
            ]
        },
    }
    full_msg = {
        "id": "1",
        "payload": {
            "mimeType": "text/plain",
            "body": {
                "data": _b64(
                    "We reviewed your application carefully. We've decided to move forward with "
                    "candidates whose experience more closely matches what we need for this role "
                    "right now."
                )
            },
        },
    }
    get_responses = {("1", "metadata"): metadata_msg, ("1", "full"): full_msg}
    service = _FakeServiceByFormat({"messages": [{"id": "1"}]}, get_responses)

    messages = gmail_client.search_messages('"Acme"', service=service)

    assert messages[0]["looks_like_rejection"] is True
    assert messages[0]["snippet"] == metadata_msg["snippet"]  # the full body is never surfaced


def test_search_messages_skips_full_body_fetch_when_snippet_already_flags_rejection():
    """The full-body recheck only exists to catch what the snippet misses -
    a message the snippet already flags shouldn't pay for a second API
    call."""
    metadata_msg = {
        "id": "2",
        "threadId": "t2",
        "snippet": "Unfortunately, we will not be moving forward.",
        "payload": {
            "headers": [
                {"name": "Subject", "value": "Update"},
                {"name": "From", "value": "hr@acme.com"},
                {"name": "Date", "value": "Tue, 2 Jan 2026 10:00:00"},
            ]
        },
    }
    service = _FakeServiceByFormat({"messages": [{"id": "2"}]}, {("2", "metadata"): metadata_msg})

    messages = gmail_client.search_messages('"Acme"', service=service)

    assert messages[0]["looks_like_rejection"] is True
    assert ("2", "full") not in service.messages_resource.get_calls


def test_search_messages_full_body_recheck_failure_falls_back_to_snippet_result():
    """A best-effort double-check failing (quota, network) shouldn't fail
    the whole scan - it should just leave the snippet-based result as is,
    but must record that the double-check didn't happen (rejection_recheck_
    error) rather than let this look identical to "double-checked, still
    not a rejection" - missing a real rejection is the worst failure mode
    here (see _recheck_rejection_against_full_body)."""
    metadata_msg = {
        "id": "3",
        "threadId": "t3",
        "snippet": "Looking forward to the next steps!",
        "payload": {
            "headers": [
                {"name": "Subject", "value": "Update"},
                {"name": "From", "value": "hr@acme.com"},
                {"name": "Date", "value": "Wed, 3 Jan 2026 10:00:00"},
            ]
        },
    }
    # No ("3", "full") entry, so the recheck fetch raises KeyError on execute().
    service = _FakeServiceByFormat({"messages": [{"id": "3"}]}, {("3", "metadata"): metadata_msg})

    messages = gmail_client.search_messages('"Acme"', service=service)

    assert messages[0]["looks_like_rejection"] is False
    assert messages[0]["rejection_recheck_error"]


def test_search_messages_no_results():
    service = _FakeService({"messages": []}, {})

    assert gmail_client.search_messages('"Acme"', service=service) == []


def test_search_messages_empty_query_returns_empty_without_calling_api():
    assert gmail_client.search_messages("", service=object()) == []


def _b64(text: str) -> str:
    import base64

    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def test_get_message_link_extracts_url_from_plain_text_body():
    payload = {
        "mimeType": "text/plain",
        "body": {"data": _b64("See the posting: https://acme.example/jobs/42 - good luck!")},
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service) == "https://acme.example/jobs/42"


def test_get_message_link_extracts_url_from_html_part_and_skips_footer_links():
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {
                "mimeType": "text/html",
                "body": {
                    "data": _b64(
                        '<a href="https://acme.example/unsubscribe">Unsubscribe</a>'
                        '<a href="https://acme.example/jobs/42">View job</a>'
                    )
                },
            }
        ],
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service) == "https://acme.example/jobs/42"


def test_get_message_link_returns_empty_string_when_no_link_found():
    payload = {"mimeType": "text/plain", "body": {"data": _b64("No links here.")}}
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service) == ""


def test_decode_body_part_returns_empty_string_for_non_ascii_data():
    """base64.urlsafe_b64decode raises a plain ValueError (not
    binascii.Error) for a non-ASCII str - regression test for the
    narrowed except in _decode_body_part, which must still catch this
    rather than let it propagate and crash the caller (get_message_link /
    the rejection full-body recheck both call this outside their own try
    blocks - see _recheck_rejection_against_full_body)."""
    assert gmail_client._decode_body_part({"body": {"data": "café"}}) == ""


def test_decode_body_part_returns_empty_string_for_invalid_base64_padding():
    # A single-character payload: no padding count (-len % 4) can make this
    # a valid base64 length, so urlsafe_b64decode raises binascii.Error.
    assert gmail_client._decode_body_part({"body": {"data": "a"}}) == ""


def test_get_message_link_does_not_crash_on_malformed_body_data():
    payload = {"mimeType": "text/plain", "body": {"data": "café"}}
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service) == ""


def test_get_message_link_disambiguates_digest_email_by_company_proximity():
    # A LinkedIn-style digest bundling two different jobs in one email -
    # only the job-board-shaped link closest to the requested company's
    # mention should be returned, not just the first one in the body.
    body = (
        "Senior Engineer\nAcme\nView job: https://www.linkedin.com/comm/jobs/view/111/?trk=a\n\n"
        "Backend Engineer\nGlobex\nView job: https://www.linkedin.com/comm/jobs/view/222/?trk=b\n"
    )
    payload = {"mimeType": "text/plain", "body": {"data": _b64(body)}}
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service, company="Acme") == (
        "https://www.linkedin.com/comm/jobs/view/111/?trk=a"
    )
    assert gmail_client.get_message_link("1", service=service, company="Globex") == (
        "https://www.linkedin.com/comm/jobs/view/222/?trk=b"
    )


def test_get_message_link_skips_logo_image_and_uses_joblisting_link():
    payload = {
        "mimeType": "text/html",
        "body": {
            "data": _b64(
                '<img src="https://media.glassdoor.com/sql/123/acme-logo.png">'
                '<a href="https://www.glassdoor.com/partner/jobListing.htm?jobListingId=42">Acme</a>'
            )
        },
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service) == (
        "https://www.glassdoor.com/partner/jobListing.htm?jobListingId=42"
    )


def test_get_message_link_prefers_title_over_company_when_company_has_several_cards():
    # The same company has two different postings in one digest - the
    # title (unique to one card) must win over company-only proximity,
    # which can't tell the two company-matching cards apart.
    body = (
        "GTM Engineer - RevAI\nAcme\nTel Aviv\nView job: https://www.linkedin.com/comm/jobs/view/111/?trk=a\n\n"
        "Senior Platform Engineer\nAcme\nTel Aviv\nView job: https://www.linkedin.com/comm/jobs/view/222/?trk=b\n"
    )
    payload = {"mimeType": "text/plain", "body": {"data": _b64(body)}}
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert (
        gmail_client.get_message_link("1", service=service, company="Acme", title="GTM Engineer - RevAI")
        == "https://www.linkedin.com/comm/jobs/view/111/?trk=a"
    )
    assert (
        gmail_client.get_message_link("1", service=service, company="Acme", title="Senior Platform Engineer")
        == "https://www.linkedin.com/comm/jobs/view/222/?trk=b"
    )


def test_get_message_link_ignores_title_shared_by_a_different_companys_card():
    # company/title were extracted from a digest subject naming a
    # DIFFERENT company ("X at OtherCo and N more jobs") - title belongs
    # to OtherCo's own card, not Acme's. Trusting title alone would jump
    # to OtherCo's link just because it's closer to that shared title
    # text; this must stick to Acme's own card instead.
    body = (
        "Senior Engineer\nAcme\nView job: https://www.linkedin.com/comm/jobs/view/111/?trk=a\n\n"
        "Backend Engineer\nOtherCo\nView job: https://www.linkedin.com/comm/jobs/view/222/?trk=b\n"
    )
    payload = {"mimeType": "text/plain", "body": {"data": _b64(body)}}
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service, company="Acme", title="Backend Engineer") == (
        "https://www.linkedin.com/comm/jobs/view/111/?trk=a"
    )


def test_get_message_link_returns_empty_when_ambiguous_and_company_not_found():
    # Two generic (non-job-board-shaped) links and a company name that
    # doesn't appear in the body at all - no safe way to pick, so this
    # must return "" rather than guess.
    body = "https://acme.example/careers https://acme.example/about"
    payload = {"mimeType": "text/plain", "body": {"data": _b64(body)}}
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_link("1", service=service, company="Nonexistent Co") == ""


def test_get_message_link_wraps_api_errors():
    class _RaisingMessages:
        def get(self, **kwargs):
            raise RuntimeError("boom")

    class _RaisingService:
        def users(self):
            return self

        def messages(self):
            return _RaisingMessages()

    with pytest.raises(gmail_client.GmailError):
        gmail_client.get_message_link("1", service=_RaisingService())


def test_get_message_full_text_returns_decoded_body():
    payload = {
        "mimeType": "text/plain",
        "body": {"data": _b64("Thanks for applying! We're excited you want to join Acme Corp.")},
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_full_text("1", service=service) == (
        "Thanks for applying! We're excited you want to join Acme Corp."
    )


def test_get_message_full_text_concatenates_multipart_body():
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": _b64("Plain part.")}},
            {"mimeType": "text/html", "body": {"data": _b64("<p>HTML part.</p>")}},
        ],
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_full_text("1", service=service) == "Plain part. HTML part."


def test_get_message_full_text_strips_html_tags_and_caps_length():
    # This feeds an LLM classification prompt, not get_message_link's
    # href-parsing - unlike _extract_body_text's raw output, markup here is
    # noise that would just confuse the model or blow out its context, and
    # an unbounded ATS template could otherwise push the prompt past a
    # model's context window.
    long_tail = "x" * 5000
    payload = {
        "mimeType": "text/html",
        "body": {"data": _b64(f"<div style='color:red'><p>Acme Corp</p></div>{long_tail}")},
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    result = gmail_client.get_message_full_text("1", service=service)

    assert "<" not in result
    assert result.startswith("Acme Corp")
    assert len(result) == gmail_client._FULL_TEXT_CHAR_LIMIT


def test_get_message_full_text_drops_style_block_before_truncating():
    # A real ATS template's <head><style>...</style></head> can run past
    # _FULL_TEXT_CHAR_LIMIT on its own - if that CSS weren't dropped before
    # the length cap, the paragraph naming the company (after the style
    # block) would be truncated away entirely, reproducing the exact
    # company-vanishes-silently bug this function exists to fix.
    style_block = f"<style>{'.foo{color:red;}' * 400}</style>"
    payload = {
        "mimeType": "text/html",
        "body": {"data": _b64(f"<head>{style_block}</head><body><p>Thanks for applying to Acme Corp!</p></body>")},
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    result = gmail_client.get_message_full_text("1", service=service)

    assert "color:red" not in result
    assert "Acme Corp" in result


def test_get_message_full_text_drops_script_block_before_truncating():
    # Same risk as the <style> case above, same regex alternation
    # (_STYLE_SCRIPT_HEAD_RE) - inline JS in an HTML-only ATS template can
    # just as easily run past _FULL_TEXT_CHAR_LIMIT and push the
    # company-naming paragraph out of the window.
    script_block = f"<script>{'var x=1;' * 400}</script>"
    payload = {
        "mimeType": "text/html",
        "body": {"data": _b64(f"<head>{script_block}</head><body><p>Thanks for applying to Acme Corp!</p></body>")},
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    result = gmail_client.get_message_full_text("1", service=service)

    assert "var x=1" not in result
    assert "Acme Corp" in result


def test_get_message_full_text_unescapes_html_entities():
    payload = {
        "mimeType": "text/html",
        "body": {"data": _b64("<p>Thanks for applying to AT&amp;T!</p>")},
    }
    service = _FakeService({}, {"1": {"id": "1", "payload": payload}})

    assert gmail_client.get_message_full_text("1", service=service) == "Thanks for applying to AT&T!"


def test_get_message_full_text_wraps_api_errors():
    class _RaisingMessages:
        def get(self, **kwargs):
            raise RuntimeError("boom")

    class _RaisingService:
        def users(self):
            return self

        def messages(self):
            return _RaisingMessages()

    with pytest.raises(gmail_client.GmailError):
        gmail_client.get_message_full_text("1", service=_RaisingService())


class _FakeContext:
    def __init__(self, ip_address=None, headers=None):
        self.ip_address = ip_address
        self.headers = headers or {}


def test_is_localhost_request_true_for_loopback_ip(monkeypatch):
    monkeypatch.setattr(gmail_client.st, "context", _FakeContext(ip_address="127.0.0.1"))

    assert gmail_client.is_localhost_request()


def test_is_localhost_request_true_for_localhost_host_header(monkeypatch):
    monkeypatch.setattr(
        gmail_client.st, "context", _FakeContext(ip_address="unknown", headers={"host": "localhost:8501"})
    )

    assert gmail_client.is_localhost_request()


def test_is_localhost_request_false_for_remote_visitor(monkeypatch):
    monkeypatch.setattr(
        gmail_client.st,
        "context",
        _FakeContext(ip_address="203.0.113.5", headers={"host": "my-app.example.com"}),
    )

    assert not gmail_client.is_localhost_request()


def test_is_localhost_request_false_by_default_without_context(monkeypatch):
    monkeypatch.setattr(gmail_client.st, "context", object())  # no .ip_address/.headers

    assert not gmail_client.is_localhost_request()


def test_save_oauth_config_rejects_bad_client_id():
    with pytest.raises(gmail_client.GmailConfigError, match="apps.googleusercontent.com"):
        gmail_client.save_oauth_config("not-a-real-client-id", "some-secret")

    assert not gmail_client.config_file().exists()


def test_save_oauth_config_rejects_empty_secret():
    with pytest.raises(gmail_client.GmailConfigError, match="Secret"):
        gmail_client.save_oauth_config("123.apps.googleusercontent.com", "   ")

    assert not gmail_client.config_file().exists()


def test_save_oauth_config_persists_and_generates_encryption_key():
    gmail_client.save_oauth_config("  123.apps.googleusercontent.com  ", "  shh-secret  ")

    assert gmail_client.has_persisted_config()
    saved = json.loads(gmail_client.config_file().read_text(encoding="utf-8"))
    assert saved[gmail_client.CLIENT_ID_ENV_VAR] == "123.apps.googleusercontent.com"
    assert saved[gmail_client.CLIENT_SECRET_ENV_VAR] == "shh-secret"
    generated_key = saved[gmail_client.TOKEN_ENCRYPTION_KEY_ENV_VAR]
    Fernet(generated_key.encode())  # does not raise - a real usable Fernet key

    # Takes effect immediately, no restart/env var needed.
    assert gmail_client.client_id() == "123.apps.googleusercontent.com"
    assert gmail_client.client_secret() == "shh-secret"
    assert gmail_client.token_encryption_key() == generated_key
    assert gmail_client.is_app_configured()


def test_save_oauth_config_does_not_overwrite_existing_encryption_key(monkeypatch):
    key = _set_encryption_key(monkeypatch)

    gmail_client.save_oauth_config("123.apps.googleusercontent.com", "shh-secret")

    assert gmail_client.token_encryption_key() == key.decode()
    saved = json.loads(gmail_client.config_file().read_text(encoding="utf-8"))
    assert gmail_client.TOKEN_ENCRYPTION_KEY_ENV_VAR not in saved


def test_env_var_and_secrets_take_priority_over_persisted_config(monkeypatch):
    gmail_client.save_oauth_config("123.apps.googleusercontent.com", "file-secret")

    monkeypatch.setenv(gmail_client.CLIENT_SECRET_ENV_VAR, "env-secret")
    assert gmail_client.client_secret() == "env-secret"

    monkeypatch.setattr(gmail_client.st, "secrets", {gmail_client.CLIENT_SECRET_ENV_VAR: "secrets-secret"})
    assert gmail_client.client_secret() == "secrets-secret"


def test_load_persisted_config_ignores_corrupt_config_file():
    """A half-written disk write (crash mid-save, concurrent writers) could
    leave config_file() holding truncated/non-JSON bytes. _load_persisted_
    config's narrowed (json.JSONDecodeError, OSError, UnicodeDecodeError)
    catch must still degrade to {} for this, the same as "file doesn't
    exist" - not propagate and break client_id()/is_app_configured()."""
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.config_file().write_text("{not valid json", encoding="utf-8")

    assert gmail_client._load_persisted_config() == {}
    assert gmail_client.client_id() is None
    assert not gmail_client.is_app_configured()


def test_load_persisted_config_ignores_unreadable_config_file(monkeypatch):
    """Covers the OSError branch of _load_persisted_config's narrowed except
    tuple, previously untested - a typo dropping OSError from that tuple
    would crash client_id()/is_app_configured() instead of degrading to {}."""
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.config_file().write_text("{}", encoding="utf-8")

    def _raise_os_error(*_args, **_kwargs):
        raise OSError("denied")

    monkeypatch.setattr(gmail_client.Path, "read_text", _raise_os_error)

    assert gmail_client._load_persisted_config() == {}
    assert gmail_client.client_id() is None


def test_load_persisted_config_ignores_undecodable_config_file():
    """Covers the UnicodeDecodeError branch of _load_persisted_config's
    narrowed except tuple, previously untested."""
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.config_file().write_bytes(b"\xff\xfe\x00\x01")

    assert gmail_client._load_persisted_config() == {}
    assert gmail_client.client_id() is None


def test_has_persisted_config_false_when_never_saved():
    assert not gmail_client.has_persisted_config()


def test_clear_oauth_config_deletes_config_and_token(monkeypatch):
    gmail_client.save_oauth_config("123.apps.googleusercontent.com", "shh-secret")
    gmail_client.data_dir().mkdir(parents=True, exist_ok=True)
    gmail_client.token_file().write_bytes(b"irrelevant")

    gmail_client.clear_oauth_config()

    assert not gmail_client.has_persisted_config()
    assert not gmail_client.token_file().exists()
    assert not gmail_client.is_app_configured()


def test_clear_oauth_config_does_nothing_when_never_configured():
    gmail_client.clear_oauth_config()  # should not raise

    assert not gmail_client.has_persisted_config()


def test_build_unlisted_applications_query_defaults_to_the_past_month():
    query = gmail_client.build_unlisted_applications_query()
    assert "newer_than:30d" in query
