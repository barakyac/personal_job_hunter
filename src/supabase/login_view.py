"""Login/sign-up gate rendered in place of every page when
supabase_auth.is_configured() is True and no one has signed in yet this
session (see app.py). Sign-in state lives only in st.session_state, so it
doesn't survive a hard refresh/new tab - acceptable for a personal
single-operator app; re-entering the password is the whole cost of that
choice.

Sign-up is self-serve: anyone who reaches this screen can create an
account, same as any other Supabase Auth app - there's no invite-only
restriction here. That's a deliberate tradeoff for a personal app behind an
obscure URL, not a public product; tighten it (e.g. disable email sign-ups
in the Supabase dashboard, or an allow-list) if that stops being true.

Sign-up also inserts a row into this Supabase project's existing
`profiles` table - unrelated to Supabase Auth itself, and with no column
linking it back to the account that created it (that table predates this
login gate; see README.md's "Account (Supabase Auth)" section). The
sign-up form collects every column that table has, the same fields and
"type a value, press Enter to add it" multiselect-as-tag-input convention
already used for the match profile's own Search Settings form
(matches_view.py) - only full_name and titles are NOT NULL with no
default and so required here; the rest are optional.
"""

import streamlit as st

from src.supabase import auth as supabase_auth

MODE_KEY = "login_view_mode"


def _toggle_mode() -> None:
    current = st.session_state.get(MODE_KEY, "sign_in")
    st.session_state[MODE_KEY] = "sign_up" if current == "sign_in" else "sign_in"


def _tag_input(label: str, key: str, placeholder: str) -> list[str]:
    """A multiselect with no fixed options list, used as a tag input for
    one of the profile's array columns: type a value and press Enter to
    add it as a chip, click the x on a chip to remove it - one item at a
    time, never a single comma-separated string to parse. Matches the
    "Target companies" field in matches_view.py's Search Settings form."""
    return st.multiselect(
        label, options=[], default=[], accept_new_options=True, placeholder=placeholder, key=key,
        help="Type a value and press Enter to add it; click the x on a chip to remove it.",
    )


def render() -> None:
    st.markdown('<div class="jh-logo">🧭 Job Hunter</div>', unsafe_allow_html=True)
    if st.session_state.get(MODE_KEY, "sign_in") == "sign_in":
        _render_sign_in()
    else:
        _render_sign_up()


def _render_sign_in() -> None:
    st.title("Sign in")
    with st.form("login_form", border=False):
        email = st.text_input("Email", key="login_email")
        password = st.text_input("Password", type="password", key="login_password")
        submitted = st.form_submit_button("Sign in", type="primary", key="login_submit_btn")

    if submitted:
        try:
            session = supabase_auth.sign_in(email, password)
        except supabase_auth.SupabaseAuthError as exc:
            st.error(str(exc))
        else:
            st.session_state[supabase_auth.SESSION_KEY] = session
            st.rerun()

    st.button("New here? Create an account", key="show_sign_up_btn", on_click=_toggle_mode)


def _render_sign_up() -> None:
    st.title("Create account")
    with st.form("signup_form", border=False):
        email = st.text_input("Email", key="signup_email")
        password = st.text_input("Password", type="password", key="signup_password")
        full_name = st.text_input("Full name", key="signup_full_name")
        titles = _tag_input(
            "Target job titles", "signup_titles", "Backend Engineer, AI Infrastructure Engineer"
        )
        companies = _tag_input("Target companies", "signup_companies", "Acme Corp, Globex")
        location = st.text_input("Location", key="signup_location", placeholder="Tel Aviv, Israel")
        keywords = _tag_input("Keywords to add to searches", "signup_keywords", "Python, distributed systems")
        exclude_keywords = _tag_input(
            "Exclude job titles mentioning", "signup_exclude_keywords", "frontend, team lead"
        )
        # Unlike local match_profile.json's company_careers_urls (a
        # {company: url} dict, kept in sync with "companies" by
        # storage.save_match_profile), this table's column is a plain
        # ARRAY - just a flat list of URLs, with no pairing to companies
        # above modeled here.
        company_careers_urls = _tag_input(
            "Company careers page URLs", "signup_company_careers_urls", "https://acme.com/careers"
        )
        st.markdown("**Required experience**")
        min_col, max_col = st.columns(2)
        with min_col:
            min_experience_years = st.number_input(
                "Min years", min_value=0, step=1, value=None, key="signup_min_years", placeholder="No limit"
            )
        with max_col:
            max_experience_years = st.number_input(
                "Max years", min_value=0, step=1, value=None, key="signup_max_years", placeholder="No limit"
            )
        min_fit_score = st.number_input(
            "Minimum fit score", min_value=1, max_value=10, step=1, value=None,
            key="signup_min_fit_score", placeholder="No limit",
        )
        submitted = st.form_submit_button("Create account", type="primary", key="signup_submit_btn")

    if submitted:
        if not full_name.strip() or not titles:
            # profiles.full_name/titles are NOT NULL with no default -
            # collected here rather than defaulted to "" / [] so every row
            # starts with real data, not a blank one the person has to
            # remember to go fill in later. Every other column is nullable,
            # so nothing else is required.
            st.error("Full name and at least one target job title are required.")
        else:
            try:
                body = supabase_auth.sign_up(email, password)
            except supabase_auth.SupabaseAuthError as exc:
                st.error(str(exc))
            else:
                has_session = "access_token" in body
                profile = {
                    "full_name": full_name.strip(),
                    "titles": titles,
                    "location": location.strip() or None,
                    "keywords": keywords or None,
                    "exclude_keywords": exclude_keywords or None,
                    "companies": companies or None,
                    "company_careers_urls": company_careers_urls or None,
                    "min_experience_years": min_experience_years,
                    "max_experience_years": max_experience_years,
                    "min_fit_score": min_fit_score,
                }
                try:
                    supabase_auth.insert_profile(profile, access_token=body.get("access_token"))
                except supabase_auth.SupabaseAuthError as exc:
                    message = f"Account created, but couldn't save your profile: {exc}"
                    # st.warning() here would never be seen in the
                    # has_session branch - the st.rerun() below discards
                    # whatever this run already displayed. st.toast()
                    # is built to survive exactly that, showing up after
                    # the rerun lands on the dashboard instead.
                    st.toast(message, icon="⚠️") if has_session else st.warning(message)

                if has_session:
                    st.session_state[supabase_auth.SESSION_KEY] = body
                    st.rerun()
                else:
                    st.success("Account created - check your email to confirm it, then sign in.")

    st.button("Already have an account? Sign in", key="show_sign_in_btn", on_click=_toggle_mode)
