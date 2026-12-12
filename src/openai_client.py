import math
import os

import openai

DEFAULT_MODEL = "gpt-4o"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"


class OpenAIError(Exception):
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


def embed(texts: list[str], model: str = DEFAULT_EMBEDDING_MODEL, timeout: float = 300) -> list[list[float]]:
    """One embedding vector per entry in `texts`, same order. `input` already
    accepts a batch, so one call here covers a whole batch - no need to loop
    per text. Costs money per call - callers should only reach this path
    when the user has explicitly chosen the OpenAI provider."""
    if not os.environ.get("OPENAI_API_KEY"):
        raise OpenAIError("Set the OPENAI_API_KEY environment variable to use OpenAI embeddings.")

    client = openai.OpenAI(timeout=timeout)

    try:
        response = client.embeddings.create(model=model, input=texts)
    except openai.AuthenticationError as exc:
        raise OpenAIError("OpenAI rejected the API key - check OPENAI_API_KEY.") from exc
    except openai.RateLimitError as exc:
        raise OpenAIError("OpenAI API rate limit hit - try again shortly.") from exc
    except openai.APIStatusError as exc:
        raise OpenAIError(f"OpenAI API error: {exc}") from exc
    except openai.APIConnectionError as exc:
        raise OpenAIError(f"Could not reach the OpenAI API: {exc}") from exc

    items = sorted(response.data, key=lambda item: item.index)
    if len(items) != len(texts):
        raise OpenAIError(
            f"OpenAI returned {len(items)} embeddings for {len(texts)} inputs using model {model!r}."
        )
    vectors = [item.embedding for item in items]
    for vector in vectors:
        # An empty, non-numeric, or non-finite vector is a malformed response,
        # not a usable embedding - validating it here (the one place every
        # caller's vector comes from) means a corrupted response is reported
        # as this one OpenAIError instead of silently cached or crashing a
        # cosine-similarity calculation deep inside some later caller.
        if not isinstance(vector, list) or not vector or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vector
        ):
            raise OpenAIError(
                f"OpenAI returned an empty or non-numeric embedding vector for model {model!r}: {vector!r}"
            )
    return vectors
