import os

import openai

from src import llm_errors

DEFAULT_MODEL = "gpt-4o"


class OpenAIError(llm_errors.LLMError):
    pass


def chat(messages: list[dict], model: str = DEFAULT_MODEL, timeout: float = 300) -> str:
    if not os.environ.get("OPENAI_API_KEY"):
        raise OpenAIError("Set the OPENAI_API_KEY environment variable to use ChatGPT.")

    client = openai.OpenAI(timeout=timeout)

    try:
        response = client.chat.completions.create(model=model, messages=messages)
    except openai.AuthenticationError as exc:
        raise OpenAIError("ChatGPT rejected the API key - check OPENAI_API_KEY.") from exc
    except openai.RateLimitError as exc:
        raise OpenAIError("ChatGPT API rate limit hit - try again shortly.") from exc
    except openai.APIStatusError as exc:
        raise OpenAIError(f"ChatGPT API error: {exc}") from exc
    except openai.APIConnectionError as exc:
        raise OpenAIError(f"Could not reach the ChatGPT API: {exc}") from exc

    return response.choices[0].message.content or ""


def chat_json(system: str, user: str, model: str = DEFAULT_MODEL, timeout: float = 300) -> dict:
    if not os.environ.get("OPENAI_API_KEY"):
        raise OpenAIError("Set the OPENAI_API_KEY environment variable to use ChatGPT.")

    client = openai.OpenAI(timeout=timeout)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    try:
        response = client.chat.completions.create(
            model=model, messages=messages, response_format={"type": "json_object"}
        )
    except openai.AuthenticationError as exc:
        raise OpenAIError("ChatGPT rejected the API key - check OPENAI_API_KEY.") from exc
    except openai.RateLimitError as exc:
        raise OpenAIError("ChatGPT API rate limit hit - try again shortly.") from exc
    except openai.APIStatusError as exc:
        raise OpenAIError(f"ChatGPT API error: {exc}") from exc
    except openai.APIConnectionError as exc:
        raise OpenAIError(f"Could not reach the ChatGPT API: {exc}") from exc

    content = response.choices[0].message.content or ""
    return llm_errors.parse_json_object(content, OpenAIError)
