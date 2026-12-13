import json
import math

import requests

OLLAMA_URL = "http://localhost:11434/api/chat"
EMBED_URL = "http://localhost:11434/api/embed"
DEFAULT_MODEL = "qwen3.5:9b"
# Not pulled by default - run `ollama pull nomic-embed-text` before using
# embed() with this model.
DEFAULT_EMBEDDING_MODEL = "nomic-embed-text"

# Qwen3.5's own recommended sampling settings for non-thinking mode (think=False
# below) - without these, calls fall back to Ollama's generic defaults instead.
NON_THINKING_OPTIONS = {"temperature": 0.7, "top_p": 0.8, "top_k": 20}


class OllamaError(Exception):
    pass


def _post(payload: dict, timeout: int) -> str:
    try:
        resp = requests.post(OLLAMA_URL, json=payload, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise OllamaError(f"Could not reach Ollama at {OLLAMA_URL} (is `ollama serve` running?): {exc}") from exc

    return resp.json().get("message", {}).get("content", "")


def chat_json(system: str, user: str, model: str = DEFAULT_MODEL, timeout: int = 300) -> dict:
    content = _post(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "format": "json",
            "stream": False,
            # Keep the model resident between calls instead of the default
            # 5-minute idle unload, which forces a slow reload (~9GB) on
            # every call after a gap.
            "keep_alive": "30m",
            # Qwen3.5 is a "thinking" model by default - it emits a whole
            # internal reasoning pass (a separate "thinking" field) before
            # the actual answer, which this app never reads anyway (only
            # "content" below) and which was the actual cause of 300s+
            # timeouts on larger prompts like fit scoring. Turning it off
            # dropped a trivial call from ~9s to ~0.2s locally.
            "think": False,
            "options": NON_THINKING_OPTIONS,
        },
        timeout,
    )
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise OllamaError(f"Ollama returned non-JSON content: {content!r}") from exc
    if not isinstance(parsed, dict):
        # json.loads happily parses a list, number, string or null as valid
        # JSON - none of which is the object every caller here expects and
        # immediately calls .get(...) on. Surfacing that as an OllamaError
        # (instead of letting an AttributeError/TypeError leak from deep
        # inside a caller) keeps it inside whichever try/except that caller
        # already has around this call, so one bad response reports as one
        # error instead of crashing an entire batch.
        raise OllamaError(f"Ollama returned {type(parsed).__name__}, expected a JSON object: {parsed!r}")
    return parsed


def chat(messages: list[dict], model: str = DEFAULT_MODEL, timeout: int = 300) -> str:
    """Free-form conversational chat (no forced JSON output). Returns the
    assistant's reply text for a multi-turn `messages` list, e.g.
    [{"role": "system", ...}, {"role": "user", ...}, {"role": "assistant", ...}, ...]."""
    return _post(
        {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",
            "think": False,
            "options": NON_THINKING_OPTIONS,
        },
        timeout,
    )


def embed(texts: list[str], model: str = DEFAULT_EMBEDDING_MODEL, timeout: int = 300) -> list[list[float]]:
    """One embedding vector per entry in `texts`, same order. Ollama's
    `/api/embed` already accepts a batch (`input` as a list), so one call
    here covers a whole batch - no need to loop per text."""
    try:
        resp = requests.post(EMBED_URL, json={"model": model, "input": texts}, timeout=timeout)
    except requests.RequestException as exc:
        raise OllamaError(f"Could not reach Ollama at {EMBED_URL} (is `ollama serve` running?): {exc}") from exc
    try:
        resp.raise_for_status()
    except requests.HTTPError as exc:
        # A non-2xx status here (most often 404) means the server answered
        # but doesn't have `model` pulled - not that `ollama serve` isn't
        # running, so that message would point the user at the wrong fix.
        raise OllamaError(
            f"Ollama rejected the embedding request for model {model!r} (is it pulled? "
            f"`ollama pull {model}`): {exc}"
        ) from exc

    try:
        body = resp.json()
    except ValueError as exc:
        raise OllamaError(f"Ollama returned non-JSON content for embedding model {model!r}: {exc}") from exc
    if not isinstance(body, dict):
        raise OllamaError(
            f"Ollama returned {type(body).__name__}, expected a JSON object, for embedding model {model!r}: {body!r}"
        )
    embeddings = body.get("embeddings")
    if not isinstance(embeddings, list) or len(embeddings) != len(texts):
        raise OllamaError(
            f"Ollama returned an unexpected embeddings response for model {model!r} "
            f"(expected {len(texts)} vectors): {body!r}"
        )
    for vector in embeddings:
        # An empty, non-numeric, or non-finite vector is a malformed response,
        # not a usable embedding - validating it here (the one place every
        # caller's vector comes from) means a corrupted response is reported
        # as this one OllamaError instead of silently cached or crashing a
        # cosine-similarity calculation deep inside some later caller.
        if not isinstance(vector, list) or not vector or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vector
        ):
            raise OllamaError(
                f"Ollama returned an empty or non-numeric embedding vector for model {model!r}: {vector!r}"
            )
    return embeddings
