from streamlit.testing.v1 import AppTest

from src.supabase import auth as supabase_auth


def _render_login():
    from src.supabase import login_view

    login_view.render()


def _fill_signup_form(
    at, email="new@example.com", password="hunter2", full_name="Barak Yacouel", titles=("Engineer",)
):
    # Queue every pending change, then a single run (triggered by the
    # submit click) - calling .run() after each individual input, as the
    # sign-in form's two fields get away with, drops the earlier fields'
    # values by the time the form actually submits.
    at.text_input(key="signup_email").input(email)
    at.text_input(key="signup_password").input(password)
    at.text_input(key="signup_full_name").input(full_name)
    at.multiselect(key="signup_titles").set_value(list(titles))
    return at.button(key="signup_submit_btn").click().run()


def test_renders_email_and_password_fields():
    at = AppTest.from_function(_render_login).run()
    assert not at.exception
    assert len(at.text_input) == 2


def test_failed_sign_in_shows_error(monkeypatch):
    monkeypatch.setattr(
        supabase_auth,
        "sign_in",
        lambda email, password: (_ for _ in ()).throw(supabase_auth.SupabaseAuthError("Invalid email or password.")),
    )

    at = AppTest.from_function(_render_login).run()
    at.text_input(key="login_email").input("barak@example.com").run()
    at.text_input(key="login_password").input("wrong").run()
    at.button(key="login_submit_btn").click().run()

    assert not at.exception
    assert any("Invalid email or password." in e.value for e in at.error)


def test_successful_sign_in_stores_session(monkeypatch):
    session = {"access_token": "tok", "user": {"email": "barak@example.com"}}
    monkeypatch.setattr(supabase_auth, "sign_in", lambda email, password: session)

    at = AppTest.from_function(_render_login).run()
    at.text_input(key="login_email").input("barak@example.com").run()
    at.text_input(key="login_password").input("hunter2").run()
    at.button(key="login_submit_btn").click().run()

    assert not at.exception
    assert at.session_state[supabase_auth.SESSION_KEY] == session


def test_create_account_button_switches_to_the_sign_up_form():
    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()

    assert not at.exception
    assert any(t.value == "Create account" for t in at.title)
    assert any(b.key == "signup_submit_btn" for b in at.button)


def test_sign_up_form_has_a_field_for_every_profiles_column():
    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()

    assert not at.exception
    assert at.text_input(key="signup_full_name")
    assert at.text_input(key="signup_location")
    assert at.multiselect(key="signup_titles")
    assert at.multiselect(key="signup_companies")
    assert at.multiselect(key="signup_keywords")
    assert at.multiselect(key="signup_exclude_keywords")
    assert at.multiselect(key="signup_company_careers_urls")
    assert at.number_input(key="signup_min_years")
    assert at.number_input(key="signup_max_years")
    assert at.number_input(key="signup_min_fit_score")


def test_sign_up_title_and_company_fields_accept_new_options_one_at_a_time():
    # The point of accept_new_options=True with no fixed options list: the
    # person adds one title/company at a time (press Enter to add a chip)
    # instead of typing a single comma-separated string.
    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()

    assert not at.exception
    assert at.multiselect(key="signup_titles").proto.accept_new_options
    assert at.multiselect(key="signup_companies").proto.accept_new_options


def test_sign_up_requires_full_name_and_a_title():
    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()
    at = _fill_signup_form(at, full_name="", titles=())

    assert not at.exception
    assert any("required" in e.value for e in at.error)


def test_sign_up_with_immediate_session_signs_the_user_in_and_saves_the_profile(monkeypatch):
    session = {"access_token": "tok", "user": {"email": "new@example.com"}}
    monkeypatch.setattr(supabase_auth, "sign_up", lambda email, password: session)
    calls = []
    monkeypatch.setattr(supabase_auth, "insert_profile", lambda profile, access_token=None: calls.append((profile, access_token)))

    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()
    at = _fill_signup_form(at, full_name="Barak Yacouel", titles=("Engineer", "Backend Engineer"))

    assert not at.exception
    assert at.session_state[supabase_auth.SESSION_KEY] == session
    assert len(calls) == 1
    profile, access_token = calls[0]
    assert access_token == "tok"
    assert profile["full_name"] == "Barak Yacouel"
    assert profile["titles"] == ["Engineer", "Backend Engineer"]
    # Every other column is optional and left untouched in this test -
    # None, not an empty list/string, since the table allows NULL for all
    # of them and that's the cleaner way to say "not provided."
    assert profile["companies"] is None
    assert profile["location"] is None
    assert profile["min_experience_years"] is None


def test_sign_up_needing_email_confirmation_shows_a_message_instead_of_signing_in(monkeypatch):
    monkeypatch.setattr(
        supabase_auth, "sign_up", lambda email, password: {"user": {"email": "new@example.com"}, "session": None}
    )
    monkeypatch.setattr(supabase_auth, "insert_profile", lambda profile, access_token=None: None)

    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()
    at = _fill_signup_form(at)

    assert not at.exception
    assert supabase_auth.SESSION_KEY not in at.session_state
    assert any("check your email" in s.value for s in at.success)


def test_sign_up_with_existing_email_shows_error(monkeypatch):
    monkeypatch.setattr(
        supabase_auth,
        "sign_up",
        lambda email, password: (_ for _ in ()).throw(
            supabase_auth.SupabaseAuthError("An account with that email already exists - sign in instead.")
        ),
    )

    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()
    at = _fill_signup_form(at, email="barak@example.com")

    assert not at.exception
    assert any("already exists" in e.value for e in at.error)


def test_sign_up_toasts_but_still_signs_in_when_the_profile_insert_fails(monkeypatch):
    session = {"access_token": "tok", "user": {"email": "new@example.com"}}
    monkeypatch.setattr(supabase_auth, "sign_up", lambda email, password: session)

    def raise_insert_error(profile, access_token=None):
        raise supabase_auth.SupabaseAuthError("permission denied for table profiles")

    monkeypatch.setattr(supabase_auth, "insert_profile", raise_insert_error)

    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()
    at = _fill_signup_form(at)

    assert not at.exception
    # st.warning() here would be discarded by the st.rerun() that follows
    # in this branch - the code uses st.toast() instead, which is built to
    # survive it; see login_view.py's comment.
    assert any("permission denied" in t.value for t in at.toast)
    assert at.session_state[supabase_auth.SESSION_KEY] == session


def test_sign_up_warns_when_the_profile_insert_fails_without_a_session(monkeypatch):
    monkeypatch.setattr(
        supabase_auth, "sign_up", lambda email, password: {"user": {"email": "new@example.com"}, "session": None}
    )

    def raise_insert_error(profile, access_token=None):
        raise supabase_auth.SupabaseAuthError("permission denied for table profiles")

    monkeypatch.setattr(supabase_auth, "insert_profile", raise_insert_error)

    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()
    at = _fill_signup_form(at)

    assert not at.exception
    assert any("permission denied" in w.value for w in at.warning)
    assert any("check your email" in s.value for s in at.success)


def test_sign_in_button_switches_back_from_sign_up():
    at = AppTest.from_function(_render_login).run()
    at.button(key="show_sign_up_btn").click().run()
    at.button(key="show_sign_in_btn").click().run()

    assert not at.exception
    assert any(t.value == "Sign in" for t in at.title)
