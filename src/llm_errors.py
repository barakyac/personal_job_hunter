import json
import re

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class LLMError(Exception):
    """Base class for every chat-provider error (ollama_client.OllamaError,
    anthropic_client.AnthropicError, openai_client.OpenAIError) - lets code
    that loops over many records, or picks a provider at runtime, catch any
    provider's failure the same way without hardcoding which one is active."""


def parse_json_object(content: str, error_cls: type["LLMError"], provider_label: str) -> dict:
    """Parse a chat reply that's supposed to be a single JSON object,
    tolerating a markdown code fence around it (some models wrap JSON in
    ```json ... ``` even when told not to). Raises error_cls - the calling
    provider's own *Error class - on anything that isn't a JSON object, so
    every provider reports a malformed response the same way its callers
    already expect. `provider_label` (e.g. "Ollama"/"Claude"/"ChatGPT") is
    named in the raised message so a user looking at an error from one of
    several selectable providers can tell which one actually produced the
    bad response, instead of a generic "Model returned..."."""
    stripped = _FENCE_RE.sub("", content.strip()).strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise error_cls(f"{provider_label} returned non-JSON content: {content!r}") from exc
    if not isinstance(parsed, dict):
        raise error_cls(f"{provider_label} returned {type(parsed).__name__}, expected a JSON object: {parsed!r}")
    return parsed
