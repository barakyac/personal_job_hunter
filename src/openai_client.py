import os
from typing import Any, cast

import openai

from src import llm_errors

DEFAULT_MODEL = "gpt-4o"


class OpenAIError(llm_errors.LLMError):
    pass


def _create(messages: list[dict], model: str, timeout: float, **extra) -> str:
    """Shared request/error-handling core for chat()/chat_json() - a new
    OpenAI SDK exception type only ever needs handling here once, instead of
    in each of two near-identical try/except blocks that could silently
    drift apart (`extra` carries chat_json()'s response_format=... kwarg)."""
    if not os.environ.get("OPENAI_API_KEY"):
        raise OpenAIError("Set the OPENAI_API_KEY environment variable to use ChatGPT.")

    client = openai.OpenAI(timeout=timeout)

    try:
        response = client.chat.completions.create(model=model, messages=cast(Any, messages), **extra)
    except openai.AuthenticationError as exc:
        raise OpenAIError("ChatGPT rejected the API key - check OPENAI_API_KEY.") from exc
    except openai.RateLimitError as exc:
        raise OpenAIError("ChatGPT API rate limit hit - try again shortly.") from exc
    except openai.APIStatusError as exc:
        raise OpenAIError(f"ChatGPT API error: {exc}") from exc
    except openai.APIConnectionError as exc:
        raise OpenAIError(f"Could not reach the ChatGPT API: {exc}") from exc

    return response.choices[0].message.content or ""


def chat(messages: list[dict], model: str = DEFAULT_MODEL, timeout: float = 300) -> str:
    return _create(messages, model, timeout)


def chat_json(system: str, user: str, model: str = DEFAULT_MODEL, timeout: float = 300) -> dict:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    content = _create(messages, model, timeout, response_format={"type": "json_object"})
    return llm_errors.parse_json_object(content, OpenAIError, "ChatGPT")
