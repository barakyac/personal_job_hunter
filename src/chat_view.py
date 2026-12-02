from typing import Callable

import streamlit as st

from src import llm_errors, llm_providers, storage

# Re-exported for backward compatibility - evals/unit/conftest.py and
# src/layout.py's Settings dialog both reference these by their chat_view.*
# name; the real implementations now live in llm_providers (see that
# module's docstring for why) so every other page can reuse them too.
env_path = llm_providers.env_path
PROVIDERS = llm_providers.PROVIDERS

SYSTEM_PROMPT_TEMPLATE = """You are a helpful assistant built into this user's personal job-hunting \
dashboard. You can help with job search strategy, resume feedback, interview prep, and questions \
about their saved or applied positions - but don't limit yourself to that. Answer general questions \
on any topic the user asks, including during a live call when they need a quick answer. Be concise \
and direct.

{context}"""

SESSION_KEY = "chat_messages"
PROVIDER_SESSION_KEY = "assistant_provider"


def _build_context() -> str:
    resume = storage.load_resume()
    personal_context = storage.load_personal_context()
    saved = storage.load_saved()
    applied = storage.load_applied()

    parts = []
    if resume.strip():
        parts.append(f"RESUME:\n{resume}")
    if personal_context.strip():
        parts.append(f"ADDITIONAL CONTEXT:\n{personal_context}")
    if saved:
        lines = [f"- {r.get('company') or '?'} - {r.get('title', '')}" for r in saved]
        parts.append("SAVED POSITIONS:\n" + "\n".join(lines))
    if applied:
        lines = [
            f"- {r.get('company') or '?'} - {r.get('title', '')} ({r.get('status') or 'Applied'})"
            for r in applied
        ]
        parts.append("APPLIED POSITIONS:\n" + "\n".join(lines))
    return "\n\n".join(parts)


def render(on_hide: Callable[[], None] | None = None) -> None:
    if on_hide:
        header_col, hide_col = st.columns([4, 1])
        with header_col:
            st.subheader("Assistant")
        with hide_col:
            st.button("Hide", key="hide_assistant_btn", on_click=on_hide)
    else:
        st.subheader("Assistant")

    provider = llm_providers.render_picker(key=PROVIDER_SESSION_KEY)
    st.caption(provider["label"])

    if SESSION_KEY not in st.session_state:
        st.session_state[SESSION_KEY] = []

    history = st.container(height=500)
    if not st.session_state[SESSION_KEY]:
        with history:
            st.caption("No messages yet - ask about your job search, resume, or tracked positions below.")
    for msg in st.session_state[SESSION_KEY]:
        with history.chat_message(msg["role"]):
            st.write(msg["content"])

    prompt = st.chat_input("Ask about your job search...")
    if prompt:
        st.session_state[SESSION_KEY].append({"role": "user", "content": prompt})
        with history.chat_message("user"):
            st.write(prompt)

        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(context=_build_context())
        messages = [{"role": "system", "content": system_prompt}, *st.session_state[SESSION_KEY]]

        with history.chat_message("assistant"):
            with st.spinner(f"Thinking with {provider['label']}..."):
                try:
                    reply = provider["module"].chat(messages, model=provider["model"])
                except llm_errors.LLMError as exc:
                    reply = str(exc)
            st.write(reply)

        st.session_state[SESSION_KEY].append({"role": "assistant", "content": reply})
