import copy

from src import ollama_client, reference_job_embeddings as rje, storage

_LONG_DESCRIPTION = (
    "We are hiring a senior backend engineer to own our core payments platform, "
    "designing APIs and leading reliability work across the team."
)


def _applied(company="Acme", title="Backend Engineer", status="Interview", link="", **extra):
    record = {"company": company, "title": title, "status": status, "link": link, "description": _LONG_DESCRIPTION}
    record.update(extra)
    return record


def _stub_embed(monkeypatch, fake_embed):
    """Swap src.ollama_client.embed for `fake_embed` for the duration of a
    test. reference_job_embeddings.PROVIDERS["ollama"]["embed"] was bound to
    the real function at import time, so it must be patched too."""
    monkeypatch.setattr(ollama_client, "embed", fake_embed)
    monkeypatch.setitem(rje.PROVIDERS["ollama"], "embed", fake_embed)


# --- job_key -----------------------------------------------------------

def test_job_key_uses_canonical_link_so_two_link_variants_for_the_same_posting_match():
    a = _applied(link="https://www.linkedin.com/jobs/view/1234567/")
    b = _applied(link="https://www.linkedin.com/comm/jobs/view/backend-engineer-1234567?trackingId=abc")
    assert rje.job_key(a) == rje.job_key(b)


def test_job_key_falls_back_to_normalized_company_and_title_without_a_link():
    a = _applied(company="Acme", title="Backend Engineer", link="")
    b = _applied(company="  acme ", title="backend engineer", link="")
    assert rje.job_key(a) == rje.job_key(b)


def test_job_key_distinguishes_different_links_even_with_same_company_and_title():
    a = _applied(link="https://acme.example/jobs/1")
    b = _applied(link="https://acme.example/jobs/2")
    assert rje.job_key(a) != rje.job_key(b)


# --- provider validation --------------------------------------------------

def test_backfill_rejects_an_unknown_provider():
    try:
        rje.backfill(provider="not-a-real-provider")
        raised = False
    except ValueError:
        raised = True
    assert raised


# --- preview -------------------------------------------------------------

def test_preview_buckets_applications_by_eligibility():
    storage.save_applied([
        _applied(company="Eligible Co", status="Interview"),
        _applied(company="Stuck Co", status="Applied"),
        _applied(company="Withdrawn Co", status="Withdrawn"),
    ])

    report = rje.preview()

    assert any("Eligible Co" in label for label in report["eligible"])
    assert report["not_eligible_count"] == 1
    assert any("Withdrawn Co" in item["label"] for item in report["ambiguous"])


def test_preview_reports_missing_description_separately_from_eligible():
    storage.save_applied([_applied(company="Thin Co", status="Interview", description="")])

    report = rje.preview()

    assert any("Thin Co" in label for label in report["missing_description"])
    assert report["needs_embedding"] == []


def test_preview_puts_a_fresh_eligible_job_in_needs_embedding():
    storage.save_applied([_applied(company="Fresh Co", status="Interview")])

    report = rje.preview()

    assert any(job["label"].startswith("Fresh Co") for job in report["needs_embedding"])
    assert report["cached"] == []


def test_preview_treats_a_matching_cached_embedding_as_cached_not_needing_embedding():
    from src import embedding_text

    record = _applied(company="Cached Co", status="Interview")
    storage.save_applied([record])
    text = embedding_text.prepare_text(record)
    storage.save_reference_embeddings([{
        "job_key": rje.job_key(record),
        "company": "Cached Co",
        "title": "Backend Engineer",
        "provider": "ollama",
        "model": ollama_client.DEFAULT_EMBEDDING_MODEL,
        "dimensions": 3,
        "text_prep_version": embedding_text.TEXT_PREP_VERSION,
        "content_hash": embedding_text.content_hash(text),
        "vector": [0.1, 0.2, 0.3],
        "generated_at": "2026-01-01T00:00:00+00:00",
    }])

    report = rje.preview()

    assert any("Cached Co" in label for label in report["cached"])
    assert report["needs_embedding"] == []


def test_preview_treats_a_stale_text_prep_version_as_needing_reembedding():
    from src import embedding_text

    record = _applied(company="Stale Co", status="Interview")
    storage.save_applied([record])
    text = embedding_text.prepare_text(record)
    storage.save_reference_embeddings([{
        "job_key": rje.job_key(record),
        "company": "Stale Co",
        "title": "Backend Engineer",
        "provider": "ollama",
        "model": ollama_client.DEFAULT_EMBEDDING_MODEL,
        "dimensions": 3,
        "text_prep_version": embedding_text.TEXT_PREP_VERSION - 1,  # outdated
        "content_hash": embedding_text.content_hash(text),
        "vector": [0.1, 0.2, 0.3],
        "generated_at": "2026-01-01T00:00:00+00:00",
    }])

    report = rje.preview()

    assert any(job["label"].startswith("Stale Co") for job in report["needs_embedding"])
    assert report["cached"] == []


def test_preview_treats_an_edited_description_as_needing_reembedding():
    # Regression guard: _is_cached() also checks content_hash, not just
    # text_prep_version - a job's description can be edited after it was
    # embedded, and the cached vector is for the old text. Without this
    # check, an edited job would be reported as "cached" and find_similar()
    # would keep serving a stale vector forever.
    from src import embedding_text

    record = _applied(company="Edited Co", status="Interview")
    storage.save_applied([record])
    stale_text = embedding_text.prepare_text(record)
    storage.save_reference_embeddings([{
        "job_key": rje.job_key(record),
        "company": "Edited Co",
        "title": "Backend Engineer",
        "provider": "ollama",
        "model": ollama_client.DEFAULT_EMBEDDING_MODEL,
        "dimensions": 3,
        "text_prep_version": embedding_text.TEXT_PREP_VERSION,
        "content_hash": embedding_text.content_hash(stale_text),
        "vector": [0.1, 0.2, 0.3],
        "generated_at": "2026-01-01T00:00:00+00:00",
    }])

    # The description changes after the embedding was cached.
    storage.save_applied([{**record, "description": _LONG_DESCRIPTION + " Now also owns on-call rotation."}])

    report = rje.preview()

    assert any(job["label"].startswith("Edited Co") for job in report["needs_embedding"])
    assert report["cached"] == []


# --- backfill: caching / resuming ---------------------------------------

def test_backfill_embeds_eligible_jobs_and_persists_them(monkeypatch):
    storage.save_applied([_applied(company="New Co", status="Interview")])
    calls = []

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        calls.append(list(texts))
        return [[1.0, 2.0, 3.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)

    report = rje.backfill(provider="ollama")

    assert len(calls) == 1
    assert any("New Co" in label for label in report["newly_embedded"])
    stored = storage.load_reference_embeddings()
    assert len(stored) == 1
    assert stored[0]["company"] == "New Co"
    assert stored[0]["vector"] == [1.0, 2.0, 3.0]
    assert stored[0]["dimensions"] == 3


def test_backfill_skips_already_cached_jobs_on_a_second_run(monkeypatch):
    storage.save_applied([_applied(company="Repeat Co", status="Interview")])
    calls = []

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        calls.append(list(texts))
        return [[1.0, 2.0, 3.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)

    rje.backfill(provider="ollama")
    report_second_run = rje.backfill(provider="ollama")

    assert len(calls) == 1  # the embedding API was never called a second time
    assert report_second_run["newly_embedded"] == []
    assert any("Repeat Co" in label for label in report_second_run["cached"])


def test_backfill_re_embeds_a_stale_entry_in_place_without_duplicating_it(monkeypatch):
    from src import embedding_text

    record = _applied(company="Stale Co", status="Interview")
    storage.save_applied([record])
    text = embedding_text.prepare_text(record)
    storage.save_reference_embeddings([{
        "job_key": rje.job_key(record),
        "company": "Stale Co",
        "title": "Backend Engineer",
        "provider": "ollama",
        "model": ollama_client.DEFAULT_EMBEDDING_MODEL,
        "dimensions": 3,
        "text_prep_version": embedding_text.TEXT_PREP_VERSION - 1,  # outdated
        "content_hash": embedding_text.content_hash(text),
        "vector": [0.1, 0.2, 0.3],
        "generated_at": "2026-01-01T00:00:00+00:00",
    }])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[9.0, 9.0, 9.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)

    report = rje.backfill(provider="ollama")

    assert any("Stale Co" in label for label in report["newly_embedded"])
    stored = storage.load_reference_embeddings()
    assert len(stored) == 1  # updated in place, not duplicated
    assert stored[0]["vector"] == [9.0, 9.0, 9.0]
    assert stored[0]["text_prep_version"] == embedding_text.TEXT_PREP_VERSION


def test_backfill_under_a_second_provider_does_not_overwrite_the_first_providers_cached_embedding(monkeypatch):
    # Regression guard: entries used to be keyed by job_key alone, so
    # embedding the same job under a second provider silently replaced
    # (and lost) the first provider's cached vector.
    from src import openai_client

    storage.save_applied([_applied(company="Dual Co", status="Interview")])

    def fake_ollama_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0, 3.0] for _ in texts]

    def fake_openai_embed(texts, model=openai_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[9.0, 8.0, 7.0] for _ in texts]

    _stub_embed(monkeypatch, fake_ollama_embed)
    monkeypatch.setattr(openai_client, "embed", fake_openai_embed)
    monkeypatch.setitem(rje.PROVIDERS["openai"], "embed", fake_openai_embed)

    rje.backfill(provider="ollama")
    rje.backfill(provider="openai")

    stored = storage.load_reference_embeddings()
    assert len(stored) == 2
    ollama_entry = next(e for e in stored if e["provider"] == "ollama")
    openai_entry = next(e for e in stored if e["provider"] == "openai")
    assert ollama_entry["vector"] == [1.0, 2.0, 3.0]
    assert openai_entry["vector"] == [9.0, 8.0, 7.0]


def test_backfill_saves_after_every_batch_not_only_at_the_end(monkeypatch):
    storage.save_applied([
        _applied(company="Co A", status="Interview"),
        _applied(company="Co B", status="Interview"),
    ])
    save_call_count = {"n": 0}
    original_save = storage.save_reference_embeddings

    def counting_save(records):
        save_call_count["n"] += 1
        original_save(records)

    monkeypatch.setattr(storage, "save_reference_embeddings", counting_save)

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)

    rje.backfill(provider="ollama", batch_size=1)

    assert save_call_count["n"] == 2  # one save per batch, not one at the very end


# --- backfill: pruning stale entries ------------------------------------

def test_backfill_prunes_an_entry_whose_job_key_no_longer_matches_any_applied_record(monkeypatch):
    # Regression guard: job_key() prefers a record's link once it has one,
    # so adding a link to an applied record (or deleting it outright) left
    # the old entry behind under a key nothing points to anymore - and
    # find_similar() would return it as a stale "unknown outcome" duplicate.
    stale = _applied(company="Gone Co", status="Interview", link="")
    storage.save_applied([stale])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0, 3.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)
    rje.backfill(provider="ollama")
    assert len(storage.load_reference_embeddings()) == 1

    # The applied record is gone (e.g. deleted) by the next run.
    storage.save_applied([])

    report = rje.backfill(provider="ollama")

    assert any("Gone Co" in label for label in report["pruned"])
    assert storage.load_reference_embeddings() == []


def test_backfill_prunes_a_stale_entry_left_behind_when_a_link_is_added(monkeypatch):
    before_link = _applied(company="Linked Co", status="Interview", link="")
    storage.save_applied([before_link])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0, 3.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)
    rje.backfill(provider="ollama")

    after_link = _applied(
        company="Linked Co", status="Interview", link="https://www.linkedin.com/jobs/view/999/"
    )
    storage.save_applied([after_link])

    report = rje.backfill(provider="ollama")

    stored = storage.load_reference_embeddings()
    assert len(stored) == 1  # the stale company||title entry was dropped, not kept alongside the new one
    assert stored[0]["job_key"] == rje.job_key(after_link)
    assert any("Linked Co" in label for label in report["pruned"])


def test_backfill_prunes_orphaned_entries_across_every_provider_not_just_the_one_running(monkeypatch):
    from src import openai_client

    stale = _applied(company="Multi Co", status="Interview", link="")
    storage.save_applied([stale])

    def fake_ollama_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0, 3.0] for _ in texts]

    def fake_openai_embed(texts, model=openai_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[9.0, 8.0, 7.0] for _ in texts]

    _stub_embed(monkeypatch, fake_ollama_embed)
    monkeypatch.setattr(openai_client, "embed", fake_openai_embed)
    monkeypatch.setitem(rje.PROVIDERS["openai"], "embed", fake_openai_embed)

    rje.backfill(provider="ollama")
    rje.backfill(provider="openai")
    assert len(storage.load_reference_embeddings()) == 2

    storage.save_applied([])  # both entries are now orphaned

    rje.backfill(provider="ollama")

    assert storage.load_reference_embeddings() == []


def test_backfill_and_preview_skip_a_non_dict_cache_entry(monkeypatch):
    # Regression guard: a syntactically-valid-JSON but non-dict item (a
    # stray value from a partial/garbled write) used to crash preview()/
    # backfill() with an unhandled AttributeError on e.get(...) -
    # storage.load_reference_embeddings() now filters these out before any
    # caller ever sees them.
    record = _applied(company="Fresh Co", status="Interview")
    storage.save_applied([record])
    storage.save_reference_embeddings(["garbled-entry", 123, None])

    report = rje.preview()
    assert any(job["label"].startswith("Fresh Co") for job in report["needs_embedding"])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0, 3.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)
    report = rje.backfill(provider="ollama")

    assert any("Fresh Co" in label for label in report["newly_embedded"])


# --- backfill: partial failure / retries --------------------------------

def test_backfill_retries_a_failing_batch_then_marks_it_failed_without_aborting_others(monkeypatch):
    storage.save_applied([
        _applied(company="Bad Co", status="Interview", title="Bad Title"),
        _applied(company="Good Co", status="Interview", title="Good Title"),
    ])
    monkeypatch.setattr(rje.time, "sleep", lambda seconds: None)  # don't actually wait in tests
    attempts = {"n": 0}

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        if any("Bad Title" in t for t in texts):
            attempts["n"] += 1
            raise ollama_client.OllamaError("simulated failure")
        return [[1.0, 2.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)

    report = rje.backfill(provider="ollama", batch_size=1)

    assert attempts["n"] == rje._MAX_ATTEMPTS  # retried the full budget before giving up
    assert any("Bad Co" in item["label"] for item in report["failed"])
    assert any("Good Co" in label for label in report["newly_embedded"])
    stored_companies = {e["company"] for e in storage.load_reference_embeddings()}
    assert "Good Co" in stored_companies
    assert "Bad Co" not in stored_companies


def test_backfill_marks_a_batch_failed_instead_of_misaligning_it_when_the_provider_returns_too_few_vectors(
    monkeypatch,
):
    # Defense in depth: embed_fn() for each known provider already
    # validates its own response length, but backfill() double-checks
    # before zip(batch, vectors) too, so a future provider without that
    # check can't silently persist a vector under the wrong job_key.
    storage.save_applied([
        _applied(company="First Co", status="Interview", title="First Title"),
        _applied(company="Second Co", status="Interview", title="Second Title"),
    ])

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0]]  # one vector for a batch of two jobs

    _stub_embed(monkeypatch, fake_embed)

    report = rje.backfill(provider="ollama", batch_size=2)

    assert len(report["failed"]) == 2
    assert report["newly_embedded"] == []
    assert storage.load_reference_embeddings() == []


# --- data preservation ---------------------------------------------------

def test_backfill_never_mutates_the_original_applied_records(monkeypatch):
    record = _applied(company="Untouched Co", status="Interview")
    storage.save_applied([record])
    before = copy.deepcopy(storage.load_applied())

    def fake_embed(texts, model=ollama_client.DEFAULT_EMBEDDING_MODEL, timeout=300):
        return [[1.0, 2.0] for _ in texts]

    _stub_embed(monkeypatch, fake_embed)

    rje.backfill(provider="ollama")

    assert storage.load_applied() == before
