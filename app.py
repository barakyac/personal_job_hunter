import streamlit as st
from dotenv import load_dotenv

from src import applications_view, layout, mail_view, matches_view, resume_view, saved_view
from src.supabase import auth as supabase_auth
from src.supabase import login_view

load_dotenv()  # picks up ANTHROPIC_API_KEY / OPENAI_API_KEY / GOOGLE_OAUTH_CLIENT_* from a local .env, if present

st.set_page_config(page_title="Job Hunter Dashboard", layout="wide")

if supabase_auth.is_configured() and not supabase_auth.is_authenticated(st.session_state):
    # No SUPABASE_URL/SUPABASE_ANON_KEY set -> is_configured() is False and
    # this whole gate is skipped, same "absent = feature off" convention as
    # the Gmail OAuth client.
    login_view.render()
    st.stop()

PAGES = {
    "Applications": applications_view.render,
    "Matching Jobs": matches_view.render,
    "Saved Jobs": saved_view.render,
    "Mail Inbox": mail_view.render,
    "Profile": resume_view.render,
}

if layout.CURRENT_PAGE_KEY not in st.session_state:
    st.session_state[layout.CURRENT_PAGE_KEY] = "Applications"
if layout.SHOW_ASSISTANT_KEY not in st.session_state:
    # Closed by default - the assistant is an on-demand panel, not a
    # permanent column, so it shouldn't compete with the board/table for
    # width on first load.
    st.session_state[layout.SHOW_ASSISTANT_KEY] = False

layout.inject_base_css()
layout.render_top_nav(st.session_state[layout.CURRENT_PAGE_KEY])

PAGES[st.session_state[layout.CURRENT_PAGE_KEY]]()

layout.render_assistant_panel()
