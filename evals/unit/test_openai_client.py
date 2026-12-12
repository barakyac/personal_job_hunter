import httpx2
import pytest

from src import openai_client


class _Message:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Message(content)


class _Response:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class _Completions:
    def __init__(self, result):
        self._result = result
        self.last_kwargs = None

    def create(self, **kwargs):
        self.last_kwargs = kwargs
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _Chat:
    def __init__(self, completions):
        self.completions = completions


class _FakeClient:
    def __init__(self, result, **kwargs):
        self.chat = _Chat(_Completions(result))


def _fake_openai_factory(result, holder=None):
    def _make(**kwargs):
        client = _FakeClient(result)
        if holder is not None:
            holder["client"] = client
        return client

    return _make


def test_chat_raises_when_api_key_missing(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(openai_client.OpenAIError, match="OPENAI_API_KEY"):
        openai_client.chat([{"role": "user", "content": "hi"}])


def test_chat_returns_text_from_response(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        openai_client.openai, "OpenAI", _fake_openai_factory(_Response("Here's some advice."))
    )

    result = openai_client.chat([{"role": "user", "content": "Any tips?"}])

    assert result == "Here's some advice."


def test_chat_sends_messages_and_model_unchanged(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    holder = {}
    monkeypatch.setattr(
        openai_client.openai, "OpenAI", _fake_openai_factory(_Response("ok"), holder)
    )

    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hi"},
    ]
    openai_client.chat(messages, model="gpt-4o")

    kwargs = holder["client"].chat.completions.last_kwargs
    assert kwargs["messages"] == messages
    assert kwargs["model"] == "gpt-4o"


def test_chat_wraps_authentication_error(monkeypatch):
    import openai as openai_sdk

    monkeypatch.setenv("OPENAI_API_KEY", "bad-key")
    req = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx2.Response(401, request=req)
    err = openai_sdk.AuthenticationError("bad key", response=resp, body=None)
    monkeypatch.setattr(openai_client.openai, "OpenAI", _fake_openai_factory(err))

    with pytest.raises(openai_client.OpenAIError, match="OPENAI_API_KEY"):
        openai_client.chat([{"role": "user", "content": "hi"}])


def test_chat_wraps_connection_error(monkeypatch):
    import openai as openai_sdk

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    req = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    err = openai_sdk.APIConnectionError(message="boom", request=req)
    monkeypatch.setattr(openai_client.openai, "OpenAI", _fake_openai_factory(err))

    with pytest.raises(openai_client.OpenAIError, match="Could not reach"):
        openai_client.chat([{"role": "user", "content": "hi"}])


class _EmbeddingItem:
    def __init__(self, embedding, index):
        self.embedding = embedding
        self.index = index


class _EmbeddingsResponse:
    def __init__(self, vectors, indices=None):
        indices = range(len(vectors)) if indices is None else indices
        self.data = [_EmbeddingItem(v, i) for v, i in zip(vectors, indices)]


class _Embeddings:
    def __init__(self, result):
        self._result = result
        self.last_kwargs = None

    def create(self, **kwargs):
        self.last_kwargs = kwargs
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _FakeEmbeddingClient:
    def __init__(self, result, **kwargs):
        self.embeddings = _Embeddings(result)


def _fake_openai_embedding_factory(result, holder=None):
    def _make(**kwargs):
        client = _FakeEmbeddingClient(result)
        if holder is not None:
            holder["client"] = client
        return client

    return _make


def test_embed_raises_when_api_key_missing(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(openai_client.OpenAIError, match="OPENAI_API_KEY"):
        openai_client.embed(["job one"])


def test_embed_returns_one_vector_per_text(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        openai_client.openai, "OpenAI", _fake_openai_embedding_factory(_EmbeddingsResponse([[0.1, 0.2], [0.3, 0.4]]))
    )

    result = openai_client.embed(["job one", "job two"])

    assert result == [[0.1, 0.2], [0.3, 0.4]]


def test_embed_sends_texts_and_model_unchanged(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    holder = {}
    monkeypatch.setattr(
        openai_client.openai, "OpenAI", _fake_openai_embedding_factory(_EmbeddingsResponse([[0.1]]), holder)
    )

    openai_client.embed(["job one"], model="text-embedding-3-small")

    kwargs = holder["client"].embeddings.last_kwargs
    assert kwargs["input"] == ["job one"]
    assert kwargs["model"] == "text-embedding-3-small"


def test_embed_sorts_by_index_instead_of_trusting_response_order(monkeypatch):
    # Regression guard: the OpenAI SDK puts an `index` on every returned item
    # specifically so callers restore input order rather than assume
    # response.data order matches `input` order - without sorting by it, a
    # reordered response would silently pair the wrong vector with the
    # wrong input text.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        openai_client.openai,
        "OpenAI",
        _fake_openai_embedding_factory(_EmbeddingsResponse([[0.3, 0.4], [0.1, 0.2]], indices=[1, 0])),
    )

    result = openai_client.embed(["job one", "job two"])

    assert result == [[0.1, 0.2], [0.3, 0.4]]


def test_embed_raises_when_response_has_fewer_vectors_than_inputs(monkeypatch):
    # Regression guard: a short response used to be silently zipped against
    # the input batch, dropping the trailing jobs with no error at all.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        openai_client.openai, "OpenAI", _fake_openai_embedding_factory(_EmbeddingsResponse([[0.1, 0.2]]))
    )

    with pytest.raises(openai_client.OpenAIError, match="1 embeddings for 2 inputs"):
        openai_client.embed(["job one", "job two"])


def test_embed_wraps_authentication_error(monkeypatch):
    import openai as openai_sdk

    monkeypatch.setenv("OPENAI_API_KEY", "bad-key")
    req = httpx2.Request("POST", "https://api.openai.com/v1/embeddings")
    resp = httpx2.Response(401, request=req)
    err = openai_sdk.AuthenticationError("bad key", response=resp, body=None)
    monkeypatch.setattr(openai_client.openai, "OpenAI", _fake_openai_embedding_factory(err))

    with pytest.raises(openai_client.OpenAIError, match="OPENAI_API_KEY"):
        openai_client.embed(["job one"])


def test_embed_wraps_rate_limit_error(monkeypatch):
    import openai as openai_sdk

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    req = httpx2.Request("POST", "https://api.openai.com/v1/embeddings")
    resp = httpx2.Response(429, request=req)
    err = openai_sdk.RateLimitError("rate limited", response=resp, body=None)
    monkeypatch.setattr(openai_client.openai, "OpenAI", _fake_openai_embedding_factory(err))

    with pytest.raises(openai_client.OpenAIError, match="rate limit"):
        openai_client.embed(["job one"])


def test_embed_wraps_generic_api_status_error(monkeypatch):
    import openai as openai_sdk

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    req = httpx2.Request("POST", "https://api.openai.com/v1/embeddings")
    resp = httpx2.Response(500, request=req)
    err = openai_sdk.APIStatusError("server error", response=resp, body=None)
    monkeypatch.setattr(openai_client.openai, "OpenAI", _fake_openai_embedding_factory(err))

    with pytest.raises(openai_client.OpenAIError, match="OpenAI API error"):
        openai_client.embed(["job one"])


@pytest.mark.parametrize(
    "vectors",
    [
        [[]],
        [["not", "numeric"]],
        [[0.1, float("nan")]],
        [[0.1, float("inf")]],
    ],
)
def test_embed_raises_on_an_empty_or_malformed_vector(monkeypatch, vectors):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        openai_client.openai, "OpenAI", _fake_openai_embedding_factory(_EmbeddingsResponse(vectors))
    )

    with pytest.raises(openai_client.OpenAIError, match="empty or non-numeric"):
        openai_client.embed(["job one"])


def test_embed_wraps_connection_error(monkeypatch):
    import openai as openai_sdk

    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    req = httpx2.Request("POST", "https://api.openai.com/v1/embeddings")
    err = openai_sdk.APIConnectionError(message="boom", request=req)
    monkeypatch.setattr(openai_client.openai, "OpenAI", _fake_openai_embedding_factory(err))

    with pytest.raises(openai_client.OpenAIError, match="Could not reach"):
        openai_client.embed(["job one"])
