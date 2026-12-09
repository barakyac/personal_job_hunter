import difflib
import re

import streamlit as st

from src import llm_errors, llm_providers, storage

SYSTEM_PROMPT_TEMPLATE = """You are an application assistant inside this user's personal job-hunting \
dashboard, helping them tailor a resume for one application. The RESUME below is a working copy that \
exists only in this tab - when asked to update it, edit that exact copy in place: keep every line's \
existing wording, structure and formatting untouched except where a change was actually requested, rather \
than rewriting or rephrasing the resume from scratch. You may edit this working copy freely; never claim \
to have changed, or suggest changing, the user's saved Profile resume - that file is out of your reach \
from here.

Only use achievements, skills, and experience that are already documented in the RESUME or ADDITIONAL \
CONTEXT below (including any STAR stories there) - never invent or infer anything that isn't stated in \
them. If a change would need something that isn't already documented, ask the user for it first instead \
of adding it. When tailoring the resume to a JOB DESCRIPTION, find every requirement in it that isn't \
already documented and ask about them one at a time, in a short, closed-ended question (e.g. "Have you \
worked with X hands-on?") rather than listing every gap at once - the user has to defend these claims in \
an interview, so only add what they confirm.

Once the user asks for the revised resume, reply with the complete resume text wrapped in a fenced block \
tagged ```resume, so the whole thing can be applied at once - it must still read as the same resume with \
targeted changes, not a new one, since the user reviews your edits as a diff against the original and an \
unnecessary rewrite would bury the real changes in noise. After that block, add two short sections: **What \
changed** (each change and the requirement or story behind it) and **Not on the CV** (any requirement you \
deliberately left off because the user didn't confirm it, and how they could honestly address it if it \
comes up in an interview).

{context}"""

_RESUME_BLOCK_RE = re.compile(r"```resume\s*\n(.*?)```", re.DOTALL)

SESSION_KEY = "apply_assistant_messages"
PROVIDER_SESSION_KEY = "apply_assistant_provider"
DRAFT_RESUME_KEY = "apply_resume_draft"
JOB_DESCRIPTION_KEY = "apply_job_description"
LEFT_VIEW_KEY = "apply_left_view"
LEFT_VIEWS = ["Resume", "Job description", "Differences from original"]


def _draft_resume() -> str:
    if DRAFT_RESUME_KEY not in st.session_state:
        st.session_state[DRAFT_RESUME_KEY] = storage.load_resume()
    return st.session_state[DRAFT_RESUME_KEY]


def _reset_draft_resume() -> None:
    st.session_state[DRAFT_RESUME_KEY] = storage.load_resume()


def _job_description() -> str:
    if JOB_DESCRIPTION_KEY not in st.session_state:
        st.session_state[JOB_DESCRIPTION_KEY] = ""
    return st.session_state[JOB_DESCRIPTION_KEY]


def _extract_resume(reply: str) -> str:
    """Pull the resume text out of a ```resume fenced block, if the reply has
    one (it also carries a "What changed"/"Not on the CV" write-up outside
    that block, which must not land in the draft). Falls back to the whole
    reply for a plain reply with no fence, so a direct one-line edit still
    applies as before."""
    match = _RESUME_BLOCK_RE.search(reply)
    return match.group(1).strip("\n") if match else reply


def _apply_latest_reply_to_draft() -> None:
    for msg in reversed(st.session_state.get(SESSION_KEY, [])):
        if msg["role"] == "assistant":
            st.session_state[DRAFT_RESUME_KEY] = _extract_resume(msg["content"])
            return


def _build_context() -> str:
    resume = _draft_resume()
    job_description = _job_description()
    personal_context = storage.load_personal_context()

    parts = []
    if resume.strip():
        parts.append(f"RESUME:\n{resume}")
    if job_description.strip():
        parts.append(f"JOB DESCRIPTION:\n{job_description}")
    if personal_context.strip():
        parts.append(f"ADDITIONAL CONTEXT:\n{personal_context}")
    return "\n\n".join(parts)


def _resume_diff() -> str:
    original = storage.load_resume()
    draft = _draft_resume()
    if original == draft:
        return ""
    return "\n".join(
        difflib.unified_diff(
            original.splitlines(), draft.splitlines(), fromfile="Saved resume", tofile="Working draft", lineterm=""
        )
    )


def _render_left_panel() -> None:
    view = st.segmented_control(
        "View",
        LEFT_VIEWS,
        default="Resume",
        key=LEFT_VIEW_KEY,
        label_visibility="collapsed",
    )
    view = view or "Resume"
    st.subheader(view)

    if view == "Resume":
        st.caption("A working copy for this application - edits here never touch your saved Profile resume.")
        _draft_resume()
        st.text_area("Resume", height=440, key=DRAFT_RESUME_KEY, label_visibility="collapsed")
        st.button("Reset to saved resume", key="apply_resume_reset", on_click=_reset_draft_resume)
    elif view == "Job description":
        st.caption("Paste the job description you're applying to - the assistant uses it to tailor suggestions.")
        _job_description()
        st.text_area("Job description", height=440, key=JOB_DESCRIPTION_KEY, label_visibility="collapsed")
    else:
        st.caption("Lines changed between your saved resume and this working draft.")
        diff = _resume_diff()
        if diff:
            st.code(diff, language="diff")
        else:
            st.caption("No changes from your saved resume yet.")


def _restart_conversation() -> None:
    st.session_state[SESSION_KEY] = []


def _render_assistant_panel() -> None:
    if SESSION_KEY not in st.session_state:
        st.session_state[SESSION_KEY] = []

    header_col, restart_col = st.columns([4, 1], vertical_alignment="center")
    with header_col:
        st.subheader("Application Assistant")
    with restart_col:
        st.button(
            "Restart",
            key="apply_assistant_restart_btn",
            icon=":material/refresh:",
            help="Clear this conversation and start over - the working resume on the left is untouched.",
            on_click=_restart_conversation,
            disabled=not st.session_state[SESSION_KEY],
        )
    st.caption("Suggestions for updating the working resume on the left - your saved Profile resume is untouched.")

    provider = llm_providers.render_picker(key=PROVIDER_SESSION_KEY)
    st.caption(provider["fast_label"])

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
        _render_left_panel()
    with assistant_col:
        _render_assistant_panel()
