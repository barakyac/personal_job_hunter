from src import ollama_client, storage
from src import reference_job_embeddings as rje
from src import reference_job_similarity as rjs

_LONG_DESCRIPTION = (
    "We are hiring a senior backend engineer to own our core payments platform, "
    "designing APIs and leading reliability work across the team."
)

_OTHER_DESCRIPTION = (
    "We need a frontend designer skilled in Figma and user research to lead our "
    "design system work across every product surface."
)


def _applied(company="Acme", title="Backend Engineer", status="Interview", description=_LONG_DESCRIPTION, **extra):
    record = {"company": company, "title": title, "status": status, "link": "", "description": description}
    record.update(extra)
    return record


def _cached_entry(record, vector, provider="ollama", model=None):
    from src import embedding_text

    text = embedding_text.prepare_text(record)
    return {
        "job_key": rje.job_key(record),
        "company": record["company"],
        "title": record["title"],
        "provider": provider,
        "model": model or ollama_client.DEFAULT_EMBEDDING_MODEL,
        "dimensions": len(vector),
        "text_prep_version": embedding_text.TEXT_PREP_VERSION,
        "content_hash": embedding_text.content_hash(text),
        "vector": vector,
        "generated_at": "2026-01-01T00:00:00+00:00",
    }


def _stub_embed(monkeypatch, fake_embed):
    monkeypatch.setattr(ollama_client, "embed", fake_embed)
    monkeypatch.setitem(rjs.PROVIDERS["ollama"], "embed", fake_embed)


def test_find_similar_returns_nothing_when_the_candidate_text_is_too_short():
    record = _applied(description="")
    result = rjs.find_similar(record)
    assert result == []


def test_find_similar_returns_nothing_when_no_cached_embeddings_exist(monkeypatch):
    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        raise AssertionError("embed() should never be called with no candidates to compare against")

    _stub_embed(monkeypatch, fake_embed)

    result = rjs.find_similar(_applied())
    assert result == []


def test_find_similar_excludes_the_record_being_scored_by_job_key(monkeypatch):
    record = _applied(company="Acme", title="Backend Engineer")
    storage.save_reference_embeddings([_cached_entry(record, [1.0, 0.0])])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    assert rjs.find_similar(record) == []


def test_find_similar_excludes_a_stale_entry_from_before_the_record_had_a_link(monkeypatch):
    # Regression guard: job_key() prefers the canonical link once a record
    # has one, so a record embedded before it had a link leaves a stale
    # cache entry under its old company||title key. That stale entry used
    # to pass the job_key exclusion check (different key now) and come
    # back as a "similar" job to its own newer self.
    before_link = _applied(company="Acme", title="Backend Engineer")
    storage.save_reference_embeddings([_cached_entry(before_link, [1.0, 0.0])])

    after_link = _applied(company="Acme", title="Backend Engineer", link="https://www.linkedin.com/jobs/view/123/")

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    assert rjs.find_similar(after_link, min_similarity=0.75) == []


def test_find_similar_skips_a_candidate_with_a_missing_or_empty_vector(monkeypatch):
    # Regression guard: a missing/empty vector would otherwise crash
    # _cosine_similarity() (a ZeroDivisionError/TypeError), aborting the
    # whole lookup over one corrupted cache entry.
    corrupted = _cached_entry(_applied(company="Initech", title="Payments Engineer"), [1.0, 0.0])
    corrupted["vector"] = []
    storage.save_reference_embeddings([corrupted])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    assert rjs.find_similar(_applied(company="Acme"), min_similarity=0.75) == []


def test_find_similar_skips_a_candidate_with_an_all_zero_vector(monkeypatch):
    # An all-zero vector is non-empty (passes the missing/empty check) but
    # has no meaningful direction - dividing by its zero norm inside
    # _cosine_similarity would otherwise raise ZeroDivisionError, the same
    # crash the missing-vector guard above exists to avoid. Treat it as
    # corrupted too, skipped explicitly.
    corrupted = _cached_entry(_applied(company="Initech", title="Payments Engineer"), [1.0, 0.0])
    corrupted["vector"] = [0.0, 0.0]
    storage.save_reference_embeddings([corrupted])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    assert rjs.find_similar(_applied(company="Acme"), min_similarity=0.75) == []


def test_find_similar_skips_a_candidate_with_a_non_numeric_or_wrong_dimension_vector(monkeypatch):
    bad_type = _cached_entry(_applied(company="Initech", title="Payments Engineer"), [1.0, 0.0])
    bad_type["vector"] = "not-a-vector"
    wrong_dim = _cached_entry(_applied(company="Globex", title="Frontend Designer"), [1.0, 0.0])
    wrong_dim["vector"] = [1.0, 0.0, 0.0]
    storage.save_reference_embeddings([bad_type, wrong_dim])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    assert rjs.find_similar(_applied(company="Acme"), min_similarity=0.75) == []


def test_find_similar_raises_when_the_provider_returns_a_zero_vector_for_the_query_job(monkeypatch):
    # An empty/zero-vector embedding for the job actually being scored is a
    # provider/response problem, not "no similar jobs" - it must be surfaced
    # as an error instead of silently returning [] like a genuine no-match.
    # Specifically EmbeddingLookupError (not a bare RuntimeError) - a
    # distinct, expected-failure type fit_analysis treats as non-fatal,
    # unlike the plain RuntimeError storage._load() raises on a genuinely
    # corrupted cache file.
    storage.save_reference_embeddings([_cached_entry(_applied(company="Initech"), [1.0, 0.0])])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[0.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    try:
        rjs.find_similar(_applied(company="Acme"), min_similarity=0.75)
        raised = None
    except rjs.EmbeddingLookupError:
        raised = rjs.EmbeddingLookupError
    assert raised is rjs.EmbeddingLookupError


def test_find_similar_does_not_exclude_a_different_job_sharing_company_and_title_when_both_have_links(
    monkeypatch,
):
    # JobIdentityMatcher.find_tracked()'s own rule: company+title identity is
    # only a fallback for when at least one side has no link. Two postings
    # that both carry a real, different link are two distinct jobs, however
    # alike their company+title look (one company can open the same title
    # more than once) - the identity exclusion must not drop this match.
    earlier = _applied(
        company="Acme", title="Backend Engineer", status="Interview",
        link="https://www.linkedin.com/jobs/view/111/",
    )
    storage.save_applied([earlier])
    storage.save_reference_embeddings([_cached_entry(earlier, [1.0, 0.0])])

    new_job = _applied(
        company="Acme", title="Backend Engineer", link="https://www.linkedin.com/jobs/view/222/",
    )

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    results = rjs.find_similar(new_job, min_similarity=0.75)

    assert len(results) == 1
    assert results[0]["company"] == "Acme"


def test_find_similar_filters_out_candidates_below_the_similarity_threshold(monkeypatch):
    unrelated = _applied(company="Globex", title="Frontend Designer", description=_OTHER_DESCRIPTION)
    storage.save_reference_embeddings([_cached_entry(unrelated, [0.0, 1.0])])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]  # orthogonal to the cached vector -> similarity 0.0

    _stub_embed(monkeypatch, fake_embed)

    assert rjs.find_similar(_applied(company="Acme"), min_similarity=0.75) == []


def test_find_similar_returns_a_match_above_threshold_with_its_outcome(monkeypatch):
    reference = _applied(company="Initech", title="Payments Engineer", status="Interview")
    storage.save_applied([reference])
    storage.save_reference_embeddings([_cached_entry(reference, [1.0, 0.0])])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[0.9, 0.1]]  # close to the cached vector

    _stub_embed(monkeypatch, fake_embed)

    results = rjs.find_similar(_applied(company="Acme"), min_similarity=0.75)

    assert len(results) == 1
    assert results[0]["company"] == "Initech"
    assert "Interview" in results[0]["outcome"]
    assert 0.0 < results[0]["similarity"] <= 1.0


def test_find_similar_also_returns_raw_status_and_rejected_from_stage(monkeypatch):
    # src/embedding_fit_score.py derives its own numeric outcome quality
    # straight from these raw fields, not by re-parsing the formatted
    # `outcome` label - regression guard for that contract.
    reference = _applied(
        company="Initech", title="Payments Engineer", status="Rejected", rejected_from_stage="Interview",
    )
    storage.save_applied([reference])
    storage.save_reference_embeddings([_cached_entry(reference, [1.0, 0.0])])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[0.9, 0.1]]

    _stub_embed(monkeypatch, fake_embed)

    results = rjs.find_similar(_applied(company="Acme"), min_similarity=0.75)

    assert results[0]["status"] == "Rejected"
    assert results[0]["rejected_from_stage"] == "Interview"


def test_find_similar_reports_unknown_outcome_when_the_applied_record_is_gone(monkeypatch):
    reference = _applied(company="Initech", title="Payments Engineer")
    storage.save_reference_embeddings([_cached_entry(reference, [1.0, 0.0])])
    # No matching record in applied_positions.json - e.g. it was deleted after embedding.

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    results = rjs.find_similar(_applied(company="Acme"), min_similarity=0.75)

    assert results[0]["outcome"] == "unknown outcome"
    assert results[0]["status"] == ""
    assert results[0]["rejected_from_stage"] == ""


def test_find_similar_sorts_by_similarity_and_respects_top_k(monkeypatch):
    close = _applied(company="Close Co", title="Backend Engineer")
    closer = _applied(company="Closer Co", title="Backend Engineer")
    storage.save_reference_embeddings([
        _cached_entry(close, [0.8, 0.6]),
        _cached_entry(closer, [1.0, 0.0]),
    ])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    results = rjs.find_similar(_applied(company="Acme"), top_k=1, min_similarity=0.5)

    assert len(results) == 1
    assert results[0]["company"] == "Closer Co"


def test_find_similar_ignores_cached_embeddings_from_a_different_provider_or_model(monkeypatch):
    reference = _applied(company="Initech", title="Payments Engineer")
    storage.save_reference_embeddings([_cached_entry(reference, [1.0, 0.0], model="some-other-model")])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    assert rjs.find_similar(_applied(company="Acme"), min_similarity=0.75) == []


def test_find_similar_rejects_an_unknown_provider():
    try:
        rjs.find_similar(_applied(), provider="not-a-real-provider")
        raised = False
    except ValueError:
        raised = True
    assert raised


def test_find_similar_propagates_the_providers_own_error_instead_of_swallowing_it(monkeypatch):
    storage.save_reference_embeddings([_cached_entry(_applied(company="Initech"), [1.0, 0.0])])

    def failing_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        raise ollama_client.OllamaError("ollama is down")

    _stub_embed(monkeypatch, failing_embed)

    try:
        rjs.find_similar(_applied(company="Acme"), min_similarity=0.75)
        raised = False
    except ollama_client.OllamaError:
        raised = True
    assert raised


def test_cosine_similarity_is_clamped_to_the_valid_range():
    # A vector compared against itself is mathematically cosine similarity
    # 1.0, but floating-point error in dot/(norm*norm) can push the raw
    # ratio fractionally outside [-1, 1] for some inputs - this exact vector
    # overshoots to 1.0000000000000002 without clamping.
    vector = [966434.1334839817, -446171.33739892684, 128143.88276759]
    assert rjs._cosine_similarity(vector, vector) == 1.0


def test_find_similar_skips_a_non_dict_cache_entry(monkeypatch):
    # Regression guard: a syntactically-valid-JSON but non-dict item (a
    # stray value from a partial/garbled write) used to crash find_similar()
    # with an unhandled AttributeError on entry.get(...) -
    # storage.load_reference_embeddings() now filters these out before any
    # caller ever sees them.
    valid = _cached_entry(_applied(company="Initech", title="Payments Engineer"), [1.0, 0.0])
    storage.save_reference_embeddings([valid, "garbled-entry", 123, None])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 0.0]]

    _stub_embed(monkeypatch, fake_embed)

    results = rjs.find_similar(_applied(company="Acme"), min_similarity=0.75)

    assert len(results) == 1
    assert results[0]["company"] == "Initech"
