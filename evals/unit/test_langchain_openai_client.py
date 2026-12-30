from typing import ClassVar

import httpx2
import openai
import pytest

from src import langchain_openai_client


class _FakeAIMessage:
    def __init__(self, content: str):
        self.content = content


class _FakeChatOpenAI:
    """Stand-in for langchain_openai.ChatOpenAI that records the kwargs it
    was constructed with, and the messages/extra kwargs passed to invoke(),
    instead of making a real network call."""

    captured_init_kwargs: ClassVar[dict] = {}
    captured_messages: ClassVar[list] = []
    captured_invoke_kwargs: ClassVar[dict] = {}
    response: _FakeAIMessage = _FakeAIMessage("{}")
    raise_exc: Exception | None = None

    def __init__(self, **kwargs):
        _FakeChatOpenAI.captured_init_kwargs = kwargs

    def invoke(self, messages, **kwargs):
        _FakeChatOpenAI.captured_messages = messages
        _FakeChatOpenAI.captured_invoke_kwargs = kwargs
        if _FakeChatOpenAI.raise_exc is not None:
            raise _FakeChatOpenAI.raise_exc
        return _FakeChatOpenAI.response


@pytest.fixture(autouse=True)
def fake_chat_openai(monkeypatch):
    _FakeChatOpenAI.captured_init_kwargs = {}
    _FakeChatOpenAI.captured_messages = []
    _FakeChatOpenAI.captured_invoke_kwargs = {}
    _FakeChatOpenAI.response = _FakeAIMessage("{}")
    _FakeChatOpenAI.raise_exc = None
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(langchain_openai_client, "ChatOpenAI", _FakeChatOpenAI)
    yield


def test_chat_raises_when_api_key_missing(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(langchain_openai_client.LangChainOpenAIError, match="OPENAI_API_KEY"):
        langchain_openai_client.chat([{"role": "user", "content": "hi"}])


def test_chat_returns_text_from_response():
    _FakeChatOpenAI.response = _FakeAIMessage("Here's some advice.")

    result = langchain_openai_client.chat([{"role": "user", "content": "Any tips?"}])

    assert result == "Here's some advice."


def test_chat_sends_messages_and_model_unchanged():
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hi"},
    ]

    langchain_openai_client.chat(messages, model="gpt-4o")

    assert _FakeChatOpenAI.captured_messages == messages
    assert _FakeChatOpenAI.captured_init_kwargs["model"] == "gpt-4o"
    assert _FakeChatOpenAI.captured_invoke_kwargs == {}


def test_chat_wraps_authentication_error():
    req = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx2.Response(401, request=req)
    _FakeChatOpenAI.raise_exc = openai.AuthenticationError("bad key", response=resp, body=None)

    with pytest.raises(langchain_openai_client.LangChainOpenAIError, match="OPENAI_API_KEY"):
        langchain_openai_client.chat([{"role": "user", "content": "hi"}])


def test_chat_wraps_connection_error():
    req = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    _FakeChatOpenAI.raise_exc = openai.APIConnectionError(message="boom", request=req)

    with pytest.raises(langchain_openai_client.LangChainOpenAIError, match="Could not reach"):
        langchain_openai_client.chat([{"role": "user", "content": "hi"}])


def test_chat_wraps_rate_limit_error():
    req = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx2.Response(429, request=req)
    _FakeChatOpenAI.raise_exc = openai.RateLimitError("rate limited", response=resp, body=None)

    with pytest.raises(langchain_openai_client.LangChainOpenAIError, match="rate limit"):
        langchain_openai_client.chat([{"role": "user", "content": "hi"}])


def test_chat_json_returns_parsed_dict_and_requests_json_mode():
    _FakeChatOpenAI.response = _FakeAIMessage('{"score": 7, "notes": "solid"}')

    result = langchain_openai_client.chat_json("system prompt", "user prompt", model="gpt-4o")

    assert result == {"score": 7, "notes": "solid"}
    assert _FakeChatOpenAI.captured_messages == [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "user prompt"},
    ]
    assert _FakeChatOpenAI.captured_invoke_kwargs == {"response_format": {"type": "json_object"}}


def test_chat_json_raises_on_non_json_content():
    _FakeChatOpenAI.response = _FakeAIMessage("not json at all")

    with pytest.raises(langchain_openai_client.LangChainOpenAIError, match="non-JSON"):
        langchain_openai_client.chat_json("system", "user")


def test_chat_json_raises_on_non_dict_json():
    _FakeChatOpenAI.response = _FakeAIMessage("[1, 2, 3]")

    with pytest.raises(langchain_openai_client.LangChainOpenAIError, match="expected a JSON object"):
        langchain_openai_client.chat_json("system", "user")


def test_chat_json_raises_when_api_key_missing(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(langchain_openai_client.LangChainOpenAIError, match="OPENAI_API_KEY"):
        langchain_openai_client.chat_json("system", "user")
