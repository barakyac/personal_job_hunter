from src import embedding_fit_score, ollama_client, reference_job_similarity


def _similar(status="Interview", rejected_from_stage="", similarity=0.9, **extra):
    row = {
        "company": "Acme", "title": "Backend Engineer", "status": status,
        "rejected_from_stage": rejected_from_stage, "similarity": similarity,
        "outcome": "n/a",
    }
    row.update(extra)
    return row


def test_compute_returns_none_score_when_no_similar_jobs_found(monkeypatch):
    monkeypatch.setattr(reference_job_similarity, "find_similar", lambda record, **kw: [])

    result = embedding_fit_score.compute({"company": "Acme"})

    assert result == {"score": None, "similar_count": 0, "error": ""}


def test_compute_averages_quality_weighted_by_similarity(monkeypatch):
    # Interview (quality 8.0) at similarity 0.9, Offer (quality 10.0) at
    # similarity 0.6 -> weighted average = (8*0.9 + 10*0.6) / (0.9+0.6).
    monkeypatch.setattr(
        reference_job_similarity, "find_similar",
        lambda record, **kw: [
            _similar(status="Interview", similarity=0.9),
            _similar(status="Offer", similarity=0.6),
        ],
    )

    result = embedding_fit_score.compute({"company": "Acme"})

    expected = round((8.0 * 0.9 + 10.0 * 0.6) / 1.5, 1)
    assert result == {"score": expected, "similar_count": 2, "error": ""}


def test_compute_skips_entries_with_an_undeterminable_outcome(monkeypatch):
    # An "unknown outcome" entry (applied record gone) or an ambiguous
    # status must never be averaged in as a middling score.
    monkeypatch.setattr(
        reference_job_similarity, "find_similar",
        lambda record, **kw: [_similar(status="", similarity=0.9), _similar(status="Interview", similarity=0.5)],
    )

    result = embedding_fit_score.compute({"company": "Acme"})

    assert result["score"] == 8.0
    assert result["similar_count"] == 1


def test_compute_reports_a_lookup_failure_instead_of_raising(monkeypatch):
    def fake_find_similar(record, **kw):
        raise ollama_client.OllamaError("ollama is down")

    monkeypatch.setattr(reference_job_similarity, "find_similar", fake_find_similar)

    result = embedding_fit_score.compute({"company": "Acme"})

    assert result == {"score": None, "similar_count": 0, "error": "ollama is down"}


def test_compute_reports_an_embedding_lookup_error_instead_of_raising(monkeypatch):
    def fake_find_similar(record, **kw):
        raise reference_job_similarity.EmbeddingLookupError("zero-vector embedding")

    monkeypatch.setattr(reference_job_similarity, "find_similar", fake_find_similar)

    result = embedding_fit_score.compute({"company": "Acme"})

    assert result == {"score": None, "similar_count": 0, "error": "zero-vector embedding"}


def test_quality_scores_active_stages_in_increasing_order():
    scores = [embedding_fit_score._quality(stage, "") for stage in
               ["First Call", "Assignment / Home Test", "Interview", "Reference Check"]]
    assert scores == sorted(scores)


def test_quality_scores_offer_at_the_top():
    assert embedding_fit_score._quality("Offer", "") == 10.0


def test_quality_penalizes_rejected_below_the_same_active_stage():
    active = embedding_fit_score._quality("Interview", "")
    rejected = embedding_fit_score._quality("Rejected", "Interview")
    assert rejected < active


def test_quality_treats_withdrawn_as_neutral_at_the_reached_stage():
    active = embedding_fit_score._quality("Interview", "")
    withdrawn = embedding_fit_score._quality("Withdrawn", "Interview")
    assert withdrawn == active


def test_quality_is_none_for_an_undeterminable_outcome():
    assert embedding_fit_score._quality("", "") is None
    assert embedding_fit_score._quality("Rejected", "") is None
    assert embedding_fit_score._quality("Applied", "") is None


def test_compute_clamps_score_into_the_1_to_10_range(monkeypatch):
    # Floating-point weighted averages of in-range qualities can't actually
    # leave [1, 10], but the clamp is cheap insurance against a future
    # _STAGE_QUALITY/_OFFER_QUALITY edit pushing it out of range silently.
    monkeypatch.setattr(
        reference_job_similarity, "find_similar",
        lambda record, **kw: [_similar(status="Offer", similarity=1.0)],
    )

    result = embedding_fit_score.compute({"company": "Acme"})

    assert 1.0 <= result["score"] <= 10.0
