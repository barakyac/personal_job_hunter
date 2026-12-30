"""Optional, experimental adapter: the same chat()/chat_json() interface as
anthropic_client.py, but routed through LangChain's ChatAnthropic instead
of calling the anthropic SDK directly. Preserves the same model,
max_tokens, refusal handling, and server-side-fallback opt-in - so it's a
drop-in PROVIDERS entry (see llm_providers.py): nothing that calls
provider["module"].chat()/chat_json() needs to change to pick this
provider instead of anthropic_client.

Needs the langchain-anthropic package (not in requirements.txt by default,
since this adapter is experimental - add it yourself to try this out).

Unlike anthropic_client.py, this module doesn't split the system message
out of `messages` itself - ChatAnthropic does that internally from a
standard {"role": "system", ...} dict and sends it as the API's own
top-level `system` param."""

import os

import anthropic
from langchain_anthropic import ChatAnthropic

from src import anthropic_client, llm_errors

DEFAULT_MODEL = anthropic_client.DEFAULT_MODEL


class LangChainClaudeError(llm_errors.LLMError):
    pass


def _invoke(messages: list[dict], model: str, timeout: float) -> str:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise LangChainClaudeError("Set the ANTHROPIC_API_KEY environment variable to use Claude.")

    # model/max_tokens/default_request_timeout are real ChatAnthropic fields
    # (confirmed live - see this module's commit), reachable under these
    # names because ChatAnthropic sets populate_by_name=True; mypy only
    # knows about their aliases (model_name/max_tokens_to_sample/timeout)
    # and flags the field names as unexpected, hence the ignore.
    llm = ChatAnthropic(  # type: ignore[call-arg]
        model=model,
        max_tokens=16000,
        default_request_timeout=timeout,
        # Same server-side refusal fallback anthropic_client.chat opts into
        # by default - see its own comment for why. `betas` is a first-class
        # ChatAnthropic field; `fallbacks` isn't, so it goes through
        # model_kwargs (merged into the request payload either way).
        betas=["server-side-fallback-2026-07-01"],
        model_kwargs={"fallbacks": "default"},
    )
    try:
        response = llm.invoke(messages)
    except anthropic.AuthenticationError as exc:
        raise LangChainClaudeError("Claude rejected the API key - check ANTHROPIC_API_KEY.") from exc
    except anthropic.RateLimitError as exc:
        raise LangChainClaudeError("Claude API rate limit hit - try again shortly.") from exc
    except anthropic.APIStatusError as exc:
        raise LangChainClaudeError(f"Claude API error: {exc}") from exc
    except anthropic.APIConnectionError as exc:
        raise LangChainClaudeError(f"Could not reach the Claude API: {exc}") from exc

    if response.response_metadata.get("stop_reason") == "refusal":
        return "Claude declined to answer this one."

    content = response.content
    # response.content is typed to allow multimodal content blocks, but a
    # plain-text chat model like this one always returns a string.
    return content if isinstance(content, str) else str(content)


def chat(messages: list[dict], model: str = DEFAULT_MODEL, timeout: float = 300) -> str:
    return _invoke(messages, model, timeout)


def chat_json(system: str, user: str, model: str = DEFAULT_MODEL, timeout: float = 300) -> dict:
    content = _invoke(
        [{"role": "system", "content": system}, {"role": "user", "content": user}], model, timeout
    )
    # Same shared validation ollama_client/anthropic_client/openai_client use -
    # see llm_errors.parse_json_object's own docstring for why.
    return llm_errors.parse_json_object(content, LangChainClaudeError, "LangChain/Claude")
