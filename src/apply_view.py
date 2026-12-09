import streamlit as st

from src import llm_errors, llm_providers, storage

SYSTEM_PROMPT_TEMPLATE = """You are an application assistant inside this user's personal job-hunting \
dashboard, helping them tailor a resume for one application. The RESUME below is a working copy that \
exists only in this tab - when asked to update it, reply with the complete revised resume text so it \
can be applied. You may edit this working copy freely; never claim to have changed, or suggest changing, \
the user's saved Profile resume - that file is out of your reach from here.

Only use achievements, skills, and experience that are already documented in the RESUME or ADDITIONAL \
CONTEXT below (including any STAR stories there) - never invent or infer anything that isn't stated in \
them. If a change would need something that isn't already documented, ask the user for it first instead \
of adding it.

{context}"""

SESSION_KEY = "apply_assistant_messages"
PROVIDER_SESSION_KEY = "apply_assistant_provider"
DRAFT_RESUME_KEY = "apply_resume_draft"


def _draft_resume() -> str:
    if DRAFT_RESUME_KEY not in st.session_state:
        st.session_state[DRAFT_RESUME_KEY] = storage.load_resume()
    return st.session_state[DRAFT_RESUME_KEY]


def _reset_draft_resume() -> None:
    st.session_state[DRAFT_RESUME_KEY] = storage.load_resume()


def _apply_latest_reply_to_draft() -> None:
    for msg in reversed(st.session_state.get(SESSION_KEY, [])):
        if msg["role"] == "assistant":
            st.session_state[DRAFT_RESUME_KEY] = msg["content"]
            return


def _build_context() -> str:
    resume = _draft_resume()
    personal_context = storage.load_personal_context()

    parts = []
    if resume.strip():
        parts.append(f"RESUME:\n{resume}")
    if personal_context.strip():
        parts.append(f"ADDITIONAL CONTEXT:\n{personal_context}")
    return "\n\n".join(parts)


def _render_resume_panel() -> None:
    st.subheader("Resume")
    st.caption("A working copy for this application - edits here never touch your saved Profile resume.")
    _draft_resume()
    st.text_area("Resume", height=480, key=DRAFT_RESUME_KEY, label_visibility="collapsed")
    st.button("Reset to saved resume", key="apply_resume_reset", on_click=_reset_draft_resume)


def _render_assistant_panel() -> None:
    st.subheader("Application Assistant")
    st.caption("Suggestions for updating the working resume on the left - your saved Profile resume is untouched.")

    provider = llm_providers.render_picker(key=PROVIDER_SESSION_KEY)
    st.caption(provider["fast_label"])

    if SESSION_KEY not in st.session_state:
        st.session_state[SESSION_KEY] = []

    history = st.container(height=380)
    if not st.session_state[SESSION_KEY]:
        with history:
            st.caption("Ask how to improve the working resume before applying.")
    for msg in st.session_state[SESSION_KEY]:
        with history.chat_message(msg["role"]):
            st.write(msg["content"])

    prompt = st.chat_input("Ask for resume suggestions...", key="apply_assistant_input")
    if prompt:
        st.session_state[SESSION_KEY].append({"role": "user", "content": prompt})
        with history.chat_message("user"):
            st.write(prompt)

        system_prompt = SYSTEM_PROMPT_TEMPLATE.format(context=_build_context())
        messages = [{"role": "system", "content": system_prompt}, *st.session_state[SESSION_KEY]]

        with history.chat_message("assistant"):
            with st.spinner(f"Thinking with {provider['fast_label']}..."):
                try:
                    reply = provider["module"].chat(messages, model=provider["fast_model"])
                except llm_errors.LLMError as exc:
                    reply = str(exc)
            st.write(reply)

        st.session_state[SESSION_KEY].append({"role": "assistant", "content": reply})

    if any(msg["role"] == "assistant" for msg in st.session_state[SESSION_KEY]):
        st.button(
            "Apply latest reply to working resume",
            key="apply_assistant_apply_btn",
            on_click=_apply_latest_reply_to_draft,
        )


def render() -> None:
    st.markdown('<div class="jh-page-title">Apply</div>', unsafe_allow_html=True)
    st.caption("Submit applications for your saved and matching jobs.")

    resume_col, assistant_col = st.columns(2)
    with resume_col:
        _render_resume_panel()
    with assistant_col:
        _render_assistant_panel()
