import pytest
import requests

from src import ollama_client


class FakeResponse:
    def __init__(self, content: str, status_code: int = 200):
        self._content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")

    def json(self):
        return {"message": {"content": self._content}}


def test_chat_json_returns_parsed_content(monkeypatch):
    def fake_post(url, json, timeout):
        return FakeResponse('{"score": 8, "notes": "Good fit"}')

    monkeypatch.setattr(requests, "post", fake_post)

    result = ollama_client.chat_json("system prompt", "user prompt")

    assert result == {"score": 8, "notes": "Good fit"}


def test_chat_json_sends_expected_payload(monkeypatch):
    captured = {}

    def fake_post(url, json, timeout):
        captured["url"] = url
        captured["json"] = json
        captured["timeout"] = timeout
        return FakeResponse('{"ok": true}')

    monkeypatch.setattr(requests, "post", fake_post)

    ollama_client.chat_json("system prompt", "user prompt", model="qwen3.5:4b", timeout=42)

    assert captured["url"] == ollama_client.OLLAMA_URL
    assert captured["timeout"] == 42
    assert captured["json"]["model"] == "qwen3.5:4b"
    assert captured["json"]["messages"] == [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "user prompt"},
    ]
    assert captured["json"]["format"] == "json"
    assert captured["json"]["stream"] is False
    assert captured["json"]["keep_alive"] == "30m"
    assert captured["json"]["think"] is False
    assert captured["json"]["options"] == ollama_client.NON_THINKING_OPTIONS


def test_chat_json_defaults_to_default_model(monkeypatch):
    captured = {}

    def fake_post(url, json, timeout):
        captured["model"] = json["model"]
        return FakeResponse("{}")

    monkeypatch.setattr(requests, "post", fake_post)

    ollama_client.chat_json("system prompt", "user prompt")

    assert captured["model"] == ollama_client.DEFAULT_MODEL


def test_chat_json_raises_ollama_error_when_unreachable(monkeypatch):
    def fake_post(url, json, timeout):
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="Could not reach Ollama"):
        ollama_client.chat_json("system prompt", "user prompt")


def test_chat_json_raises_ollama_error_on_http_error_status(monkeypatch):
    def fake_post(url, json, timeout):
        return FakeResponse("{}", status_code=500)

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="Could not reach Ollama"):
        ollama_client.chat_json("system prompt", "user prompt")


def test_chat_json_raises_ollama_error_on_non_json_content(monkeypatch):
    def fake_post(url, json, timeout):
        return FakeResponse("not valid json")

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="non-JSON content"):
        ollama_client.chat_json("system prompt", "user prompt")


@pytest.mark.parametrize("content", ["[1, 2, 3]", "null", "true", '"just a string"', "42"])
def test_chat_json_raises_ollama_error_on_valid_json_that_is_not_an_object(monkeypatch, content):
    # Regression test: json.loads happily parses a list/null/bool/string/
    # number as valid JSON - none of which is the object every caller here
    # expects and immediately calls .get(...) on. Letting that AttributeError
    # leak instead of raising OllamaError used to crash the whole batch a
    # caller like job_matching.score_matches was looping over.
    def fake_post(url, json, timeout):
        return FakeResponse(content)

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="expected a JSON object"):
        ollama_client.chat_json("system prompt", "user prompt")


def test_chat_returns_reply_text(monkeypatch):
    def fake_post(url, json, timeout):
        return FakeResponse("Here's some free-form advice.")

    monkeypatch.setattr(requests, "post", fake_post)

    result = ollama_client.chat([{"role": "user", "content": "Any tips?"}])

    assert result == "Here's some free-form advice."


def test_chat_sends_messages_as_is_without_forcing_json_format(monkeypatch):
    captured = {}

    def fake_post(url, json, timeout):
        captured["json"] = json
        return FakeResponse("ok")

    monkeypatch.setattr(requests, "post", fake_post)

    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello!"},
        {"role": "user", "content": "Any tips?"},
    ]
    ollama_client.chat(messages, model="qwen3.5:9b")

    assert captured["json"]["messages"] == messages
    assert captured["json"]["model"] == "qwen3.5:9b"
    assert "format" not in captured["json"]
    assert captured["json"]["stream"] is False
    assert captured["json"]["keep_alive"] == "30m"
    assert captured["json"]["think"] is False
    assert captured["json"]["options"] == ollama_client.NON_THINKING_OPTIONS


def test_chat_raises_ollama_error_when_unreachable(monkeypatch):
    def fake_post(url, json, timeout):
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="Could not reach Ollama"):
        ollama_client.chat([{"role": "user", "content": "Hi"}])


class FakeEmbedResponse:
    def __init__(self, body: dict, status_code: int = 200):
        self._body = body
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")

    def json(self):
        return self._body


def test_embed_returns_one_vector_per_text(monkeypatch):
    def fake_post(url, json, timeout):
        return FakeEmbedResponse({"embeddings": [[0.1, 0.2], [0.3, 0.4]]})

    monkeypatch.setattr(requests, "post", fake_post)

    result = ollama_client.embed(["job one", "job two"])

    assert result == [[0.1, 0.2], [0.3, 0.4]]


def test_embed_sends_expected_payload(monkeypatch):
    captured = {}

    def fake_post(url, json, timeout):
        captured["url"] = url
        captured["json"] = json
        return FakeEmbedResponse({"embeddings": [[0.1]]})

    monkeypatch.setattr(requests, "post", fake_post)

    ollama_client.embed(["job one"], model="nomic-embed-text")

    assert captured["url"] == ollama_client.EMBED_URL
    assert captured["json"] == {"model": "nomic-embed-text", "input": ["job one"]}


def test_embed_raises_ollama_error_when_unreachable(monkeypatch):
    def fake_post(url, json, timeout):
        raise requests.ConnectionError("connection refused")

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="Could not reach Ollama"):
        ollama_client.embed(["job one"])


def test_embed_raises_ollama_error_when_vector_count_does_not_match_input(monkeypatch):
    def fake_post(url, json, timeout):
        return FakeEmbedResponse({"embeddings": [[0.1, 0.2]]})  # only one vector for two texts

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="unexpected embeddings response"):
        ollama_client.embed(["job one", "job two"])


def test_embed_raises_ollama_error_when_embeddings_key_is_missing(monkeypatch):
    def fake_post(url, json, timeout):
        return FakeEmbedResponse({"error": "model not found"})

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="unexpected embeddings response"):
        ollama_client.embed(["job one"])


class FakeNonJsonEmbedResponse:
    """A 200 response whose body isn't valid JSON at all - distinct from
    FakeEmbedResponse, which always returns a parseable dict."""

    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        raise requests.JSONDecodeError("Expecting value", "", 0)


def test_embed_raises_ollama_error_on_a_non_json_response(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda url, json, timeout: FakeNonJsonEmbedResponse())

    with pytest.raises(ollama_client.OllamaError, match="non-JSON"):
        ollama_client.embed(["job one"])


def test_embed_raises_ollama_error_when_the_response_body_is_not_a_json_object(monkeypatch):
    # json.loads happily parses a list/number/string/null as valid JSON -
    # none of which is the object embed() immediately calls .get(...) on.
    def fake_post(url, json, timeout):
        return FakeEmbedResponse([0.1, 0.2])  # a bare list, not {"embeddings": [...]}

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="expected a JSON object"):
        ollama_client.embed(["job one"])


def test_embed_raises_ollama_error_on_a_model_not_pulled_http_status(monkeypatch):
    # A non-2xx status means the server answered but doesn't have the model
    # pulled - the message must point at that, not at "is ollama serve running?"
    # which would send the user chasing the wrong problem.
    def fake_post(url, json, timeout):
        return FakeEmbedResponse({}, status_code=404)

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="is it pulled"):
        ollama_client.embed(["job one"])


@pytest.mark.parametrize(
    "embeddings",
    [
        [[]],
        [["not", "numeric"]],
        [[0.1, float("nan")]],
        [[0.1, float("inf")]],
        ["not-a-vector"],
    ],
)
def test_embed_raises_ollama_error_on_an_empty_or_malformed_vector(monkeypatch, embeddings):
    def fake_post(url, json, timeout):
        return FakeEmbedResponse({"embeddings": embeddings})

    monkeypatch.setattr(requests, "post", fake_post)

    with pytest.raises(ollama_client.OllamaError, match="empty or non-numeric"):
        ollama_client.embed(["job one"])
