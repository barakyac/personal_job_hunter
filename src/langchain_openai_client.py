"""Optional, experimental adapter: the same chat()/chat_json() interface as
openai_client.py, but routed through LangChain's ChatOpenAI instead of
calling the openai SDK directly. Preserves the same model and JSON-mode
request shape - so it's a drop-in PROVIDERS entry (see llm_providers.py):
nothing that calls provider["module"].chat()/chat_json() needs to change
to pick this provider instead of openai_client.

Needs the langchain-openai package (not in requirements.txt by default,
since this adapter is experimental - add it yourself to try this out)."""

import os

import openai
from langchain_openai import ChatOpenAI

from src import llm_errors, openai_client

DEFAULT_MODEL = openai_client.DEFAULT_MODEL


class LangChainOpenAIError(llm_errors.LLMError):
    pass


def _invoke(messages: list[dict], model: str, timeout: float, **extra) -> str:
    """`extra` carries chat_json()'s response_format=... kwarg - see
    openai_client._create's own docstring for why this is a single shared
    core instead of two near-identical try/except blocks."""
    if not os.environ.get("OPENAI_API_KEY"):
        raise LangChainOpenAIError("Set the OPENAI_API_KEY environment variable to use ChatGPT.")

    # request_timeout is a real ChatOpenAI field (confirmed live - see this
    # module's commit), reachable under this name because ChatOpenAI sets
    # populate_by_name=True; mypy only knows its alias ("timeout") and
    # flags the field name as unexpected, hence the ignore.
    llm = ChatOpenAI(model=model, request_timeout=timeout)  # type: ignore[call-arg]
    try:
        response = llm.invoke(messages, **extra)
    except openai.AuthenticationError as exc:
        raise LangChainOpenAIError("ChatGPT rejected the API key - check OPENAI_API_KEY.") from exc
    except openai.RateLimitError as exc:
        raise LangChainOpenAIError("ChatGPT API rate limit hit - try again shortly.") from exc
    except openai.APIStatusError as exc:
        raise LangChainOpenAIError(f"ChatGPT API error: {exc}") from exc
    except openai.APIConnectionError as exc:
        raise LangChainOpenAIError(f"Could not reach the ChatGPT API: {exc}") from exc

    content = response.content
    # response.content is typed to allow multimodal content blocks, but a
    # plain-text chat model like this one always returns a string.
    return content if isinstance(content, str) else str(content)


def chat(messages: list[dict], model: str = DEFAULT_MODEL, timeout: float = 300) -> str:
    return _invoke(messages, model, timeout)


def chat_json(system: str, user: str, model: str = DEFAULT_MODEL, timeout: float = 300) -> dict:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    content = _invoke(messages, model, timeout, response_format={"type": "json_object"})
    return llm_errors.parse_json_object(content, LangChainOpenAIError, "LangChain/ChatGPT")
