from typing import ClassVar

import anthropic
import httpx2
import pytest

from src import langchain_claude_client


class _FakeAIMessage:
    def __init__(self, content: str, stop_reason: str = "end_turn"):
        self.content = content
        self.response_metadata = {"stop_reason": stop_reason}


class _FakeChatAnthropic:
    """Stand-in for langchain_anthropic.ChatAnthropic that records the
    kwargs it was constructed with and the messages passed to invoke(),
    instead of making a real network call."""

    captured_init_kwargs: ClassVar[dict] = {}
    captured_messages: ClassVar[list] = []
    response: _FakeAIMessage = _FakeAIMessage("{}")
    raise_exc: Exception | None = None

    def __init__(self, **kwargs):
        _FakeChatAnthropic.captured_init_kwargs = kwargs

    def invoke(self, messages):
        _FakeChatAnthropic.captured_messages = messages
        if _FakeChatAnthropic.raise_exc is not None:
            raise _FakeChatAnthropic.raise_exc
        return _FakeChatAnthropic.response


@pytest.fixture(autouse=True)
def fake_chat_anthropic(monkeypatch):
    _FakeChatAnthropic.captured_init_kwargs = {}
    _FakeChatAnthropic.captured_messages = []
    _FakeChatAnthropic.response = _FakeAIMessage("{}")
    _FakeChatAnthropic.raise_exc = None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(langchain_claude_client, "ChatAnthropic", _FakeChatAnthropic)
    yield


def test_chat_raises_when_api_key_missing(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(langchain_claude_client.LangChainClaudeError, match="ANTHROPIC_API_KEY"):
        langchain_claude_client.chat([{"role": "user", "content": "hi"}])


def test_chat_returns_text_from_response():
    _FakeChatAnthropic.response = _FakeAIMessage("Here's some advice.")

    result = langchain_claude_client.chat([{"role": "user", "content": "Any tips?"}])

    assert result == "Here's some advice."


def test_chat_sends_messages_unsplit_and_sets_fallback_params():
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello!"},
        {"role": "user", "content": "Any tips?"},
    ]

    langchain_claude_client.chat(messages, model="claude-opus-5-5")

    # Unlike anthropic_client.py, this adapter hands the system message
    # straight to ChatAnthropic - no manual splitting.
    assert _FakeChatAnthropic.captured_messages == messages
    kwargs = _FakeChatAnthropic.captured_init_kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["max_tokens"] == 16000
    assert kwargs["betas"] == ["server-side-fallback-2026-07-01"]
    assert kwargs["model_kwargs"] == {"fallbacks": "default"}


def test_chat_returns_decline_message_on_refusal():
    _FakeChatAnthropic.response = _FakeAIMessage("", stop_reason="refusal")

    result = langchain_claude_client.chat([{"role": "user", "content": "..."}])

    assert "declined" in result.lower()


def test_chat_wraps_authentication_error():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx2.Response(401, request=req)
    _FakeChatAnthropic.raise_exc = anthropic.AuthenticationError("bad key", response=resp, body=None)

    with pytest.raises(langchain_claude_client.LangChainClaudeError, match="ANTHROPIC_API_KEY"):
        langchain_claude_client.chat([{"role": "user", "content": "hi"}])


def test_chat_wraps_connection_error():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    _FakeChatAnthropic.raise_exc = anthropic.APIConnectionError(message="boom", request=req)

    with pytest.raises(langchain_claude_client.LangChainClaudeError, match="Could not reach"):
        langchain_claude_client.chat([{"role": "user", "content": "hi"}])


def test_chat_wraps_rate_limit_error():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    resp = httpx2.Response(429, request=req)
    _FakeChatAnthropic.raise_exc = anthropic.RateLimitError("rate limited", response=resp, body=None)

    with pytest.raises(langchain_claude_client.LangChainClaudeError, match="rate limit"):
        langchain_claude_client.chat([{"role": "user", "content": "hi"}])


def test_chat_json_returns_parsed_dict():
    _FakeChatAnthropic.response = _FakeAIMessage('{"score": 7, "notes": "solid"}')

    result = langchain_claude_client.chat_json("system prompt", "user prompt", model="claude-opus-5-5")

    assert result == {"score": 7, "notes": "solid"}
    assert _FakeChatAnthropic.captured_messages == [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "user prompt"},
    ]


def test_chat_json_strips_markdown_fence():
    _FakeChatAnthropic.response = _FakeAIMessage('```json\n{"score": 9}\n```')

    result = langchain_claude_client.chat_json("system", "user")

    assert result == {"score": 9}


def test_chat_json_raises_on_non_json_content():
    _FakeChatAnthropic.response = _FakeAIMessage("not json at all")

    with pytest.raises(langchain_claude_client.LangChainClaudeError, match="non-JSON"):
        langchain_claude_client.chat_json("system", "user")


def test_chat_json_raises_on_non_dict_json():
    _FakeChatAnthropic.response = _FakeAIMessage("[1, 2, 3]")

    with pytest.raises(langchain_claude_client.LangChainClaudeError, match="expected a JSON object"):
        langchain_claude_client.chat_json("system", "user")
