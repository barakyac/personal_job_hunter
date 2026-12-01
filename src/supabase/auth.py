"""Supabase Auth sign-in/sign-up, used to gate the whole dashboard behind a
login screen (src/supabase/login_view.py) - separate from the Gmail OAuth
client in gmail_client.py, which only guards the Mail Inbox *feature*, not
the app. All Supabase-specific code lives under src/supabase/.

Email/password only, against Supabase's GoTrue REST API directly (no
supabase-py dependency needed for two endpoints).

Set SUPABASE_URL and SUPABASE_ANON_KEY (in .env, .streamlit/secrets.toml, or
the environment). When unset, is_configured() is False and app.py skips the
login gate entirely - same "absent = feature off" convention as
SERPAPI_API_KEY in job_search_client.py.
"""

import os

import requests

SUPABASE_URL_ENV_VAR = "SUPABASE_URL"
SUPABASE_ANON_KEY_ENV_VAR = "SUPABASE_ANON_KEY"

SESSION_KEY = "supabase_session"  # {"access_token": ..., "user": {...}, ...} - see sign_in()


class SupabaseAuthError(Exception):
    """A user-facing sign-in problem (wrong credentials, unreachable
    project) - the message is safe to show in st.error as-is."""

    pass


def _secret(env_var: str) -> str | None:
    try:
        import streamlit as st
        from streamlit.runtime.secrets import StreamlitSecretNotFoundError
    except ImportError:
        return os.environ.get(env_var) or None
    try:
        value = st.secrets.get(env_var)  # type: ignore[union-attr]
    except StreamlitSecretNotFoundError:
        # Raised both when no secrets.toml exists at all (the common case)
        # and when one exists but fails to parse - Streamlit doesn't
        # distinguish those two. Caught by name, not a bare `except
        # Exception`, so an unrelated bug here isn't silently read as "not
        # configured" too.
        value = None
    if value:
        return str(value)
    return os.environ.get(env_var) or None


def supabase_url() -> str | None:
    return _secret(SUPABASE_URL_ENV_VAR)


def supabase_anon_key() -> str | None:
    return _secret(SUPABASE_ANON_KEY_ENV_VAR)


def is_configured() -> bool:
    """Whether the app operator has set up Supabase Auth - the one-time
    setup step that turns the login gate on at all."""
    return bool(supabase_url() and supabase_anon_key())


def _post(path: str, email: str, password: str, timeout: int) -> dict:
    url = f"{(supabase_url() or '').rstrip('/')}{path}"
    try:
        response = requests.post(
            url,
            headers={"apikey": supabase_anon_key() or "", "Content-Type": "application/json"},
            json={"email": email, "password": password},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise SupabaseAuthError(f"Could not reach Supabase: {exc}") from exc

    try:
        body = response.json() if response.content else {}
    except ValueError:
        body = {}

    if response.status_code not in (200, 201):
        message = body.get("error_description") or body.get("msg") or "Something went wrong."
        raise SupabaseAuthError(message)
    return body


def sign_in(email: str, password: str, timeout: int = 15) -> dict:
    """Exchange email/password for a Supabase session. Returns the GoTrue
    response body (access_token, refresh_token, user, ...) on success;
    raises SupabaseAuthError with a message safe to show the user otherwise.
    """
    body = _post("/auth/v1/token?grant_type=password", email, password, timeout)
    if "access_token" not in body:
        raise SupabaseAuthError(body.get("error_description") or body.get("msg") or "Invalid email or password.")
    return body


def sign_up(email: str, password: str, timeout: int = 15) -> dict:
    """Create a new Supabase Auth user. Returns the GoTrue response body -
    either a full session (access_token, user, ...) when the project has
    email confirmation turned off, or {"user": ..., "session": None} when a
    confirmation email was sent instead (the caller tells these apart by
    checking for "access_token"). Raises SupabaseAuthError on failure.

    Supabase deliberately returns 200 with a fake user (empty
    "identities") for an email that's already registered, instead of an
    error, to avoid leaking which emails have accounts - detected here and
    turned into a normal user-facing error instead.
    """
    body = _post("/auth/v1/signup", email, password, timeout)
    if body.get("user", {}).get("identities") == []:
        raise SupabaseAuthError("An account with that email already exists - sign in instead.")
    return body


def insert_profile(profile: dict, access_token: str | None = None, timeout: int = 15) -> None:
    """Insert one row into this Supabase project's existing `profiles`
    table right after a successful sign-up. `profile` is sent as-is as the
    new row - every column the sign-up form collects (see login_view.py):
    full_name and titles are that table's only two NOT NULL columns with
    no default, everything else may be None/empty. That table predates
    this login gate and has no column linking a row back to the account
    that created it - see README.md's "Account (Supabase Auth)" section.

    Uses the new session's access_token when sign-up returned one
    (immediate session); falls back to the anon key otherwise (email
    confirmation pending), which this table's RLS setup may well reject -
    surfaced to the caller as SupabaseAuthError rather than swallowed,
    since silently dropping the row would be worse than saying it failed.
    """
    url = f"{(supabase_url() or '').rstrip('/')}/rest/v1/profiles"
    token = access_token or supabase_anon_key() or ""
    try:
        response = requests.post(
            url,
            headers={
                "apikey": supabase_anon_key() or "",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
            json=profile,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise SupabaseAuthError(f"Could not reach Supabase: {exc}") from exc

    if response.status_code not in (200, 201, 204):
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = {}
        raise SupabaseAuthError(body.get("message") or "Could not save your profile.")


def current_user(session_state: dict) -> dict | None:
    session = session_state.get(SESSION_KEY)
    return session.get("user") if session else None


def is_authenticated(session_state: dict) -> bool:
    return bool(session_state.get(SESSION_KEY))


def sign_out(session_state: dict) -> None:
    session_state.pop(SESSION_KEY, None)
