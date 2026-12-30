"""Optional, experimental adapter: the same chat()/chat_json() interface as
ollama_client.py (and anthropic_client.py/openai_client.py), but routed
through LangChain's ChatOllama instead of a direct requests.post call.
Talks to the same local Ollama server/model, forces the same "thinking off"
+ sampling settings, and reuses the same JSON-parsing/error conventions -
so it's a drop-in PROVIDERS entry (see llm_providers.py): nothing that
calls provider["module"].chat()/chat_json() needs to change to pick this
provider instead of ollama_client.

Needs the langchain-ollama package (not in requirements.txt by default,
since this adapter is experimental - add it yourself to try this out)."""

import httpx
import ollama
from langchain_ollama import ChatOllama

from src import llm_errors, ollama_client

DEFAULT_MODEL = ollama_client.DEFAULT_MODEL

# ChatOllama's base_url is the server root, not the /api/chat path
# ollama_client.OLLAMA_URL points at directly - derived so the two clients
# can never silently point at different servers.
_BASE_URL = ollama_client.OLLAMA_URL.removesuffix("/api/chat")


class LangChainError(llm_errors.LLMError):
    pass


def _make_llm(model: str, timeout: float, json_mode: bool) -> ChatOllama:
    return ChatOllama(
        model=model,
        base_url=_BASE_URL,
        # Same "thinking off" workaround as ollama_client.chat/chat_json
        # (its own think=False) - LangChain's ChatOllama calls this field
        # "reasoning" but sends it to Ollama as the same "think" request key.
        reasoning=False,
        temperature=ollama_client.NON_THINKING_OPTIONS["temperature"],
        top_p=ollama_client.NON_THINKING_OPTIONS["top_p"],
        top_k=int(ollama_client.NON_THINKING_OPTIONS["top_k"]),
        keep_alive="30m",
        format="json" if json_mode else None,
        # Forwarded to the underlying ollama.Client's httpx client.
        client_kwargs={"timeout": timeout},
    )


def _invoke(messages: list[dict], model: str, timeout: float, json_mode: bool) -> str:
    try:
        response = _make_llm(model, timeout, json_mode).invoke(messages)
    except ollama.ResponseError as exc:
        raise LangChainError(f"Ollama rejected the request (via LangChain): {exc}") from exc
    except httpx.HTTPError as exc:
        raise LangChainError(
            f"Could not reach Ollama at {_BASE_URL} (is `ollama serve` running?): {exc}"
        ) from exc
    content = response.content
    # response.content is typed to allow multimodal content blocks, but a
    # plain-text chat model like this one always returns a string.
    return content if isinstance(content, str) else str(content)


def chat_json(system: str, user: str, model: str = DEFAULT_MODEL, timeout: float = 300) -> dict:
    content = _invoke(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        model,
        timeout,
        json_mode=True,
    )
    # Same shared validation ollama_client/anthropic_client/openai_client use -
    # see llm_errors.parse_json_object's own docstring for why.
    return llm_errors.parse_json_object(content, LangChainError, "LangChain/Ollama")


def chat(messages: list[dict], model: str = DEFAULT_MODEL, timeout: float = 300) -> str:
    """Free-form conversational chat (no forced JSON output). Returns the
    assistant's reply text for a multi-turn `messages` list, e.g.
    [{"role": "system", ...}, {"role": "user", ...}, {"role": "assistant", ...}, ...]."""
    return _invoke(messages, model, timeout, json_mode=False)
