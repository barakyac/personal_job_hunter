"""Shared registry of chat providers (Ollama/Claude/ChatGPT) and the
selectbox + API-key-prompt widget used to pick one. Originally lived inline
in chat_view.py (the only page that let the user choose a provider); moved
here so fit scoring, job-field extraction, and mail classification can offer
the same choice instead of being hardcoded to Ollama."""

import os
from pathlib import Path
from types import ModuleType
from typing import Any

import streamlit as st
from dotenv import set_key

from src import anthropic_client, job_extract, ollama_client, openai_client

langchain_client: ModuleType | None
try:
    from src import langchain_client  # type: ignore[no-redef]
except ImportError:
    langchain_client = None

langchain_claude_client: ModuleType | None
try:
    from src import langchain_claude_client  # type: ignore[no-redef]
except ImportError:
    langchain_claude_client = None

langchain_openai_client: ModuleType | None
try:
    from src import langchain_openai_client  # type: ignore[no-redef]
except ImportError:
    langchain_openai_client = None


def env_path() -> Path:
    """Resolved fresh on every call, like src/storage.py's data_dir() - see
    that function's docstring for why a module-level constant is a trap.
    Tests point this at a throwaway file so a key saved via the UI form
    never lands in the real project .env."""
    return Path(os.environ.get("JOB_HUNTER_ENV_FILE") or Path(__file__).resolve().parent.parent / ".env")


# Each provider's "module" entry is the module itself (not a bound function
# reference), so a monkeypatched module.chat/chat_json attribute is picked up
# on every call instead of being captured once at import time.
#
# "model"/"label" is this provider's quality tier, used for fit scoring
# (src/fit_analysis.py) and mail-thread classification (src/mail_analysis.py)
# - both are judgment calls that benefit from the stronger model. mail_analysis
# explains why in its own DEFAULT_MODEL comment; fit scoring has used the
# stronger tier from the start, with no comparable fast-tier history to
# explain away. "fast_model"/"fast_label" is the fast
# tier, used only for job-field extraction (src/job_extract.py) - genuinely "simple
# structured copying" (see that module's own DEFAULT_MODEL comment) that's
# looped over many items at once ("Save all", "Rescan untracked
# applications", ...), where a 3x-faster model matters and the quality
# difference doesn't. For Ollama these are genuinely two different models
# (qwen3.5:9b/4b); Claude/ChatGPT have no such split yet, so their fast tier
# is just their only model.
PROVIDERS: dict[str, dict[str, Any]] = {
    "Local (Ollama)": {
        "module": ollama_client,
        "model": ollama_client.DEFAULT_MODEL,
        "fast_model": job_extract.DEFAULT_MODEL,
        "label": f"Ollama {ollama_client.DEFAULT_MODEL}",
        "fast_label": f"Ollama {job_extract.DEFAULT_MODEL}",
        "needs_key": None,
    },
    "Claude": {
        "module": anthropic_client,
        "model": anthropic_client.DEFAULT_MODEL,
        "fast_model": anthropic_client.DEFAULT_MODEL,
        "label": f"Claude ({anthropic_client.DEFAULT_MODEL})",
        "fast_label": f"Claude ({anthropic_client.DEFAULT_MODEL})",
        "needs_key": "ANTHROPIC_API_KEY",
    },
    "ChatGPT": {
        "module": openai_client,
        "model": openai_client.DEFAULT_MODEL,
        "fast_model": openai_client.DEFAULT_MODEL,
        "label": f"ChatGPT ({openai_client.DEFAULT_MODEL})",
        "fast_label": f"ChatGPT ({openai_client.DEFAULT_MODEL})",
        "needs_key": "OPENAI_API_KEY",
    },
}

# Experimental, optional: only offered when langchain-ollama is installed
# (see langchain_client.py's own docstring for why it isn't a hard
# dependency yet). Mirrors the "Local (Ollama)" entry's model/fast_model
# split since it's the same underlying models, just reached through
# LangChain's ChatOllama instead of ollama_client's direct HTTP call.
if langchain_client is not None:
    PROVIDERS["Local (LangChain) [experimental]"] = {
        "module": langchain_client,
        "model": langchain_client.DEFAULT_MODEL,
        "fast_model": job_extract.DEFAULT_MODEL,
        "label": f"LangChain/Ollama {langchain_client.DEFAULT_MODEL}",
        "fast_label": f"LangChain/Ollama {job_extract.DEFAULT_MODEL}",
        "needs_key": None,
    }

# Same deal for Claude/ChatGPT: each only offered once its langchain-*
# package is installed, keeping the no-split fast_model/model convention
# the original "Claude"/"ChatGPT" entries use.
if langchain_claude_client is not None:
    PROVIDERS["Claude [LangChain, experimental]"] = {
        "module": langchain_claude_client,
        "model": langchain_claude_client.DEFAULT_MODEL,
        "fast_model": langchain_claude_client.DEFAULT_MODEL,
        "label": f"LangChain/Claude ({langchain_claude_client.DEFAULT_MODEL})",
        "fast_label": f"LangChain/Claude ({langchain_claude_client.DEFAULT_MODEL})",
        "needs_key": "ANTHROPIC_API_KEY",
    }

if langchain_openai_client is not None:
    PROVIDERS["ChatGPT [LangChain, experimental]"] = {
        "module": langchain_openai_client,
        "model": langchain_openai_client.DEFAULT_MODEL,
        "fast_model": langchain_openai_client.DEFAULT_MODEL,
        "label": f"LangChain/ChatGPT ({langchain_openai_client.DEFAULT_MODEL})",
        "fast_label": f"LangChain/ChatGPT ({langchain_openai_client.DEFAULT_MODEL})",
        "needs_key": "OPENAI_API_KEY",
    }

DEFAULT_PROVIDER_NAME = "Local (Ollama)"


def _save_api_key(env_var: str, value: str) -> None:
    """Write env_var to the local .env (gitignored) and apply it to this
    running process immediately, so the provider works without a restart."""
    set_key(str(env_path()), env_var, value)
    os.environ[env_var] = value


def render_picker(key: str) -> dict:
    """Render a provider selectbox (session-state key = `key`), plus an
    inline "paste your API key" form when the selected provider needs one
    and it isn't configured yet, and return the chosen PROVIDERS entry.

    Every widget key below is prefixed with `key` so two pickers rendered in
    the same script run (e.g. a page's own picker alongside the Ask
    Assistant overlay, which can be open on top of any page) never collide -
    Streamlit raises on a duplicate widget key, and plain env-var-only keys
    would do exactly that if two pickers both needed the same provider's key
    form in the same run."""
    provider_name = st.selectbox("Model", options=list(PROVIDERS.keys()), key=key)
    provider = PROVIDERS[provider_name]
    env_var = provider["needs_key"]
    if env_var and not os.environ.get(env_var):
        with st.form(key=f"{key}_api_key_form_{env_var}", border=False):
            key_value = st.text_input(
                env_var,
                type="password",
                placeholder=f"Paste your {provider_name} API key",
                key=f"{key}_api_key_input_{env_var}",
            )
            submitted = st.form_submit_button(f"Save {provider_name} key", key=f"{key}_api_key_submit_{env_var}")
            if submitted and key_value.strip():
                _save_api_key(env_var, key_value.strip())
                st.rerun()
    # A copy, not the PROVIDERS entry itself - callers receive this as a
    # plain dict and must not be able to mutate the shared global registry
    # through it.
    return dict(provider)
