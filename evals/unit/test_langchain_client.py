from typing import ClassVar

import httpx
import ollama
import pytest

from src import langchain_client, ollama_client


class FakeAIMessage:
    def __init__(self, content: str):
        self.content = content


class FakeChatOllama:
    """Stand-in for langchain_ollama.ChatOllama that records the kwargs it
    was constructed with and the messages passed to invoke(), instead of
    making a real network call."""

    captured_init_kwargs: ClassVar[dict] = {}
    captured_messages: ClassVar[list] = []
    response_content = "{}"
    raise_exc: Exception | None = None

    def __init__(self, **kwargs):
        FakeChatOllama.captured_init_kwargs = kwargs

    def invoke(self, messages):
        FakeChatOllama.captured_messages = messages
        if FakeChatOllama.raise_exc is not None:
            raise FakeChatOllama.raise_exc
        return FakeAIMessage(FakeChatOllama.response_content)


@pytest.fixture(autouse=True)
def fake_chat_ollama(monkeypatch):
    FakeChatOllama.captured_init_kwargs = {}
    FakeChatOllama.captured_messages = []
    FakeChatOllama.response_content = "{}"
    FakeChatOllama.raise_exc = None
    monkeypatch.setattr(langchain_client, "ChatOllama", FakeChatOllama)
    yield


def test_chat_json_returns_parsed_content():
    FakeChatOllama.response_content = '{"score": 8, "notes": "Good fit"}'

    result = langchain_client.chat_json("system prompt", "user prompt")

    assert result == {"score": 8, "notes": "Good fit"}


def test_chat_json_sends_expected_messages_and_settings():
    langchain_client.chat_json("system prompt", "user prompt", model="qwen3.5:4b", timeout=42)

    assert FakeChatOllama.captured_messages == [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "user prompt"},
    ]
    kwargs = FakeChatOllama.captured_init_kwargs
    assert kwargs["model"] == "qwen3.5:4b"
    assert kwargs["base_url"] == ollama_client.OLLAMA_URL.removesuffix("/api/chat")
    assert kwargs["format"] == "json"
    assert kwargs["reasoning"] is False
    assert kwargs["keep_alive"] == "30m"
    assert kwargs["temperature"] == ollama_client.NON_THINKING_OPTIONS["temperature"]
    assert kwargs["top_p"] == ollama_client.NON_THINKING_OPTIONS["top_p"]
    assert kwargs["top_k"] == ollama_client.NON_THINKING_OPTIONS["top_k"]
    assert kwargs["client_kwargs"] == {"timeout": 42}


def test_chat_json_defaults_to_default_model():
    langchain_client.chat_json("system prompt", "user prompt")

    assert FakeChatOllama.captured_init_kwargs["model"] == langchain_client.DEFAULT_MODEL
    assert langchain_client.DEFAULT_MODEL == ollama_client.DEFAULT_MODEL


def test_chat_json_raises_langchain_error_on_non_json_content():
    FakeChatOllama.response_content = "not valid json"

    with pytest.raises(langchain_client.LangChainError, match="non-JSON content"):
        langchain_client.chat_json("system prompt", "user prompt")


@pytest.mark.parametrize("content", ["[1, 2, 3]", "null", "true", '"just a string"', "42"])
def test_chat_json_raises_langchain_error_on_valid_json_that_is_not_an_object(content):
    FakeChatOllama.response_content = content

    with pytest.raises(langchain_client.LangChainError, match="expected a JSON object"):
        langchain_client.chat_json("system prompt", "user prompt")


def test_chat_json_raises_langchain_error_when_ollama_rejects_the_request():
    FakeChatOllama.raise_exc = ollama.ResponseError("model not found", status_code=404)

    with pytest.raises(langchain_client.LangChainError, match="rejected the request"):
        langchain_client.chat_json("system prompt", "user prompt")


def test_chat_json_raises_langchain_error_when_unreachable():
    FakeChatOllama.raise_exc = httpx.ConnectError("connection refused")

    with pytest.raises(langchain_client.LangChainError, match="Could not reach Ollama"):
        langchain_client.chat_json("system prompt", "user prompt")


def test_chat_returns_reply_text():
    FakeChatOllama.response_content = "Here's some free-form advice."

    result = langchain_client.chat([{"role": "user", "content": "Any tips?"}])

    assert result == "Here's some free-form advice."


def test_chat_does_not_force_json_format():
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello!"},
        {"role": "user", "content": "Any tips?"},
    ]

    langchain_client.chat(messages, model="qwen3.5:9b")

    assert FakeChatOllama.captured_messages == messages
    kwargs = FakeChatOllama.captured_init_kwargs
    assert kwargs["model"] == "qwen3.5:9b"
    assert kwargs["format"] is None
    assert kwargs["reasoning"] is False


def test_chat_raises_langchain_error_when_unreachable():
    FakeChatOllama.raise_exc = httpx.ConnectError("connection refused")

    with pytest.raises(langchain_client.LangChainError, match="Could not reach Ollama"):
        langchain_client.chat([{"role": "user", "content": "Hi"}])
