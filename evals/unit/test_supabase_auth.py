import pytest

from src.supabase import auth as supabase_auth


class _FakeResponse:
    def __init__(self, status_code: int, body: dict | None):
        self.status_code = status_code
        self._body = body
        self.content = b"1" if body is not None else b""

    def json(self):
        return self._body


def _configure(monkeypatch):
    monkeypatch.setenv(supabase_auth.SUPABASE_URL_ENV_VAR, "https://example.supabase.co")
    monkeypatch.setenv(supabase_auth.SUPABASE_ANON_KEY_ENV_VAR, "anon-key")


def test_is_configured_false_when_unset():
    assert not supabase_auth.is_configured()


def test_is_configured_true_once_both_vars_are_set(monkeypatch):
    _configure(monkeypatch)
    assert supabase_auth.is_configured()


def test_sign_in_returns_session_on_success(monkeypatch):
    _configure(monkeypatch)
    session = {"access_token": "tok", "user": {"email": "barak@example.com"}}

    def fake_post(url, headers=None, json=None, timeout=None):
        assert url == "https://example.supabase.co/auth/v1/token?grant_type=password"
        assert headers["apikey"] == "anon-key"
        assert json == {"email": "barak@example.com", "password": "hunter2"}
        return _FakeResponse(200, session)

    monkeypatch.setattr(supabase_auth.requests, "post", fake_post)

    assert supabase_auth.sign_in("barak@example.com", "hunter2") == session


def test_sign_in_raises_on_bad_credentials(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        supabase_auth.requests,
        "post",
        lambda *a, **k: _FakeResponse(400, {"error_description": "Invalid login credentials"}),
    )

    with pytest.raises(supabase_auth.SupabaseAuthError, match="Invalid login credentials"):
        supabase_auth.sign_in("barak@example.com", "wrong")


def test_sign_in_wraps_network_errors(monkeypatch):
    _configure(monkeypatch)

    def raise_connection_error(*args, **kwargs):
        raise supabase_auth.requests.RequestException("boom")

    monkeypatch.setattr(supabase_auth.requests, "post", raise_connection_error)

    with pytest.raises(supabase_auth.SupabaseAuthError, match="Could not reach Supabase"):
        supabase_auth.sign_in("barak@example.com", "hunter2")


def test_sign_up_returns_session_when_email_confirmation_is_off(monkeypatch):
    _configure(monkeypatch)
    session = {"access_token": "tok", "user": {"email": "new@example.com", "identities": [{"id": "1"}]}}

    def fake_post(url, headers=None, json=None, timeout=None):
        assert url == "https://example.supabase.co/auth/v1/signup"
        assert json == {"email": "new@example.com", "password": "hunter2"}
        return _FakeResponse(200, session)

    monkeypatch.setattr(supabase_auth.requests, "post", fake_post)

    assert supabase_auth.sign_up("new@example.com", "hunter2") == session


def test_sign_up_returns_no_session_when_email_confirmation_is_required(monkeypatch):
    _configure(monkeypatch)
    body = {"user": {"email": "new@example.com", "identities": [{"id": "1"}]}, "session": None}
    monkeypatch.setattr(supabase_auth.requests, "post", lambda *a, **k: _FakeResponse(200, body))

    result = supabase_auth.sign_up("new@example.com", "hunter2")
    assert "access_token" not in result


def test_sign_up_rejects_an_already_registered_email(monkeypatch):
    _configure(monkeypatch)
    # Supabase returns 200 with a fake user (empty "identities") for an
    # already-registered email, instead of an error, to avoid leaking which
    # emails have accounts.
    body = {"user": {"id": "fake", "identities": []}}
    monkeypatch.setattr(supabase_auth.requests, "post", lambda *a, **k: _FakeResponse(200, body))

    with pytest.raises(supabase_auth.SupabaseAuthError, match="already exists"):
        supabase_auth.sign_up("barak@example.com", "hunter2")


def test_sign_up_raises_on_weak_password(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        supabase_auth.requests,
        "post",
        lambda *a, **k: _FakeResponse(422, {"msg": "Password should be at least 6 characters."}),
    )

    with pytest.raises(supabase_auth.SupabaseAuthError, match="at least 6 characters"):
        supabase_auth.sign_up("new@example.com", "abc")


_PROFILE = {
    "full_name": "Barak Yacouel",
    "titles": ["Software Engineer", "Backend Engineer"],
    "location": None,
    "keywords": None,
    "exclude_keywords": None,
    "companies": None,
    "company_careers_urls": None,
    "min_experience_years": None,
    "max_experience_years": None,
    "min_fit_score": None,
}


def test_insert_profile_uses_the_access_token_when_given(monkeypatch):
    _configure(monkeypatch)

    def fake_post(url, headers=None, json=None, timeout=None):
        assert url == "https://example.supabase.co/rest/v1/profiles"
        assert headers["apikey"] == "anon-key"
        assert headers["Authorization"] == "Bearer user-tok"
        assert json == _PROFILE
        return _FakeResponse(201, None)

    monkeypatch.setattr(supabase_auth.requests, "post", fake_post)

    supabase_auth.insert_profile(_PROFILE, access_token="user-tok")


def test_insert_profile_falls_back_to_the_anon_key_without_a_session(monkeypatch):
    _configure(monkeypatch)

    def fake_post(url, headers=None, json=None, timeout=None):
        assert headers["Authorization"] == "Bearer anon-key"
        return _FakeResponse(201, None)

    monkeypatch.setattr(supabase_auth.requests, "post", fake_post)

    supabase_auth.insert_profile(_PROFILE)


def test_insert_profile_raises_on_permission_denied(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        supabase_auth.requests,
        "post",
        lambda *a, **k: _FakeResponse(403, {"message": "permission denied for table profiles"}),
    )

    with pytest.raises(supabase_auth.SupabaseAuthError, match="permission denied"):
        supabase_auth.insert_profile(_PROFILE, access_token="user-tok")


def test_insert_profile_wraps_network_errors(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(
        supabase_auth.requests,
        "post",
        lambda *a, **k: (_ for _ in ()).throw(supabase_auth.requests.RequestException("boom")),
    )

    with pytest.raises(supabase_auth.SupabaseAuthError, match="Could not reach Supabase"):
        supabase_auth.insert_profile(_PROFILE, access_token="user-tok")


def test_session_state_round_trip():
    session_state: dict = {}
    assert not supabase_auth.is_authenticated(session_state)
    assert supabase_auth.current_user(session_state) is None

    session_state[supabase_auth.SESSION_KEY] = {"user": {"email": "barak@example.com"}}
    assert supabase_auth.is_authenticated(session_state)
    assert supabase_auth.current_user(session_state) == {"email": "barak@example.com"}

    supabase_auth.sign_out(session_state)
    assert not supabase_auth.is_authenticated(session_state)
