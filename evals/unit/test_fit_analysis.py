import pytest

from src import fit_analysis, ollama_client, openai_client, reference_job_similarity, storage


def test_build_prompt_includes_resume_and_job_fields():
    prompt = fit_analysis.build_prompt(
        "My resume", {"company": "Acme", "title": "Backend Engineer"}, ""
    )
    assert "My resume" in prompt
    assert "Acme" in prompt
    assert "Backend Engineer" in prompt
    assert "ADDITIONAL CONTEXT" not in prompt


def test_build_prompt_includes_personal_context_when_present():
    storage.save_personal_context("Certified Kubernetes Admin")
    prompt = fit_analysis.build_prompt("My resume", {"company": "Acme"}, "")
    assert "ADDITIONAL CONTEXT" in prompt
    assert "Certified Kubernetes Admin" in prompt


def test_build_prompt_includes_posting_text_when_present():
    prompt = fit_analysis.build_prompt("resume", {"company": "Acme"}, "Posting body text")
    assert "Posting body text" in prompt


def test_build_prompt_includes_the_stated_required_years_when_present():
    prompt = fit_analysis.build_prompt("resume", {"company": "Acme", "required_years_min": 5}, "")
    assert "Stated required experience: 5+ years" in prompt


def test_build_prompt_omits_the_required_years_line_when_absent():
    prompt = fit_analysis.build_prompt("resume", {"company": "Acme"}, "")
    assert "Stated required experience" not in prompt


def test_build_prompt_distinguishes_unmentioned_from_confirmed_gaps():
    prompt = fit_analysis.build_prompt("resume", {"company": "Acme"}, "")
    assert "required_gaps" in prompt and "preferred_gaps" in prompt and "unknowns" in prompt
    assert "not mentioned" in prompt.lower()


def test_analyze_many_updates_records_in_place(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    records = [{"company": "Acme", "link": ""}, {"company": "Globex", "link": ""}]
    errors = fit_analysis.analyze_many("resume", records, [0, 1])

    assert errors == []
    assert records[0]["fit_score"] == 8
    assert records[0]["fit_notes"] == "Strong match."
    assert records[1]["fit_score"] == 8


def test_build_prompt_includes_similar_jobs_text_when_given():
    prompt = fit_analysis.build_prompt(
        "resume", {"company": "Acme"}, "", similar_jobs_text="\nSIMILAR PAST APPLICATIONS:\n- Foo Co: Interview"
    )
    assert "SIMILAR PAST APPLICATIONS" in prompt
    assert "Foo Co: Interview" in prompt


def test_analyze_with_posting_text_includes_similar_jobs_found_via_reference_job_similarity(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        assert "SIMILAR PAST APPLICATIONS" in user
        assert "Foo Co" in user
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(
        reference_job_similarity,
        "find_similar",
        lambda job, **kwargs: [{"company": "Foo Co", "title": "Engineer", "outcome": "Interview", "similarity": 0.9}],
    )

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")

    assert "Foo Co" in result["fit_similar_jobs"]
    assert result["fit_similar_jobs_error"] == ""


def test_analyze_with_posting_text_keeps_the_model_facing_preamble_out_of_the_stored_display_text(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        # The LLM-facing prompt keeps the calibration-only preamble...
        assert "for calibration of scoring tone only" in user
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(
        reference_job_similarity,
        "find_similar",
        lambda job, **kwargs: [{"company": "Foo Co", "title": "Engineer", "outcome": "Interview", "similarity": 0.9}],
    )

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")

    # ...but the value stored for display (columns/tooltips/dialogs) is just
    # the bullet lines, with no duplicate heading or model-directed text.
    assert "for calibration of scoring tone only" not in result["fit_similar_jobs"]
    assert "SIMILAR PAST APPLICATIONS" not in result["fit_similar_jobs"]
    assert result["fit_similar_jobs"] == "- Foo Co - Engineer: Interview (similarity 0.90)"


def test_analyze_with_posting_text_uses_fetched_posting_text_for_similarity_lookup_when_no_description(
    monkeypatch,
):
    # Regression guard: embedding_text.prepare_text() only ever reads a
    # record's own "description" field. A link-only job (no description
    # stored) used to pass the bare job dict straight through, so
    # find_similar() always saw no usable text and never surfaced any
    # similar past applications - even though the posting text fetched for
    # scoring is sitting right there in `posting_text`.
    captured = {}

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"score": 8, "notes": "Strong match."}

    def fake_find_similar(job, **kwargs):
        captured["description"] = job.get("description")
        return []

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(reference_job_similarity, "find_similar", fake_find_similar)

    fit_analysis.analyze_with_posting_text(
        "resume", {"company": "Acme", "link": "https://example.com/job/1"}, "Freshly fetched posting text"
    )

    assert captured["description"] == "Freshly fetched posting text"


def test_analyze_with_posting_text_prefers_a_stored_description_over_fetched_posting_text(monkeypatch):
    captured = {}

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"score": 8, "notes": "Strong match."}

    def fake_find_similar(job, **kwargs):
        captured["description"] = job.get("description")
        return []

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(reference_job_similarity, "find_similar", fake_find_similar)

    fit_analysis.analyze_with_posting_text(
        "resume", {"company": "Acme", "description": "Stored description"}, "Freshly fetched posting text"
    )

    assert captured["description"] == "Stored description"


def test_analyze_with_posting_text_leaves_similar_jobs_empty_when_none_are_found(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        assert "SIMILAR PAST APPLICATIONS" not in user
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(reference_job_similarity, "find_similar", lambda job, **kwargs: [])

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")

    assert result["fit_similar_jobs"] == ""
    assert result["fit_similar_jobs_error"] == ""


def test_analyze_with_posting_text_surfaces_a_similarity_lookup_failure_without_blocking_scoring(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        assert "SIMILAR PAST APPLICATIONS" not in user
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    def failing_find_similar(job, **kwargs):
        raise ollama_client.OllamaError("ollama is down")

    monkeypatch.setattr(reference_job_similarity, "find_similar", failing_find_similar)

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")

    # The fit score itself still succeeds - a down embedding provider degrades
    # one extra signal, not the whole analysis.
    assert result["fit_score"] == 8
    # fit_similar_jobs is omitted entirely (not forced to "") so a caller
    # doing records[i].update(result) leaves any previously-stored
    # similar-jobs text on the record untouched by this transient failure.
    assert "fit_similar_jobs" not in result
    assert "ollama is down" in result["fit_similar_jobs_error"]


def test_analyze_with_posting_text_surfaces_an_openai_similarity_lookup_failure_too(monkeypatch):
    """_similar_jobs_section catches both provider error types - this covers
    the OpenAIError half (the OllamaError half is covered above)."""
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    def failing_find_similar(job, **kwargs):
        raise openai_client.OpenAIError("OpenAI rejected the API key - check OPENAI_API_KEY.")

    monkeypatch.setattr(reference_job_similarity, "find_similar", failing_find_similar)

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")

    assert result["fit_score"] == 8
    assert "fit_similar_jobs" not in result
    assert "OPENAI_API_KEY" in result["fit_similar_jobs_error"]


def test_analyze_with_posting_text_surfaces_an_embedding_lookup_failure_without_blocking_scoring(monkeypatch):
    # The provider returning an empty/zero-vector embedding for the job
    # being scored is a non-fatal, expected failure (EmbeddingLookupError) -
    # degrades this one extra signal rather than the whole fit score.
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    def failing_find_similar(job, **kwargs):
        raise reference_job_similarity.EmbeddingLookupError("ollama returned an empty embedding")

    monkeypatch.setattr(reference_job_similarity, "find_similar", failing_find_similar)

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")

    assert result["fit_score"] == 8
    assert "fit_similar_jobs" not in result
    assert "empty embedding" in result["fit_similar_jobs_error"]


def test_analyze_with_posting_text_lets_a_corrupted_cache_file_propagate_instead_of_blocking_silently(monkeypatch):
    # Regression guard: storage.load_reference_embeddings()/load_applied()
    # raise plain RuntimeError (by design) on a corrupted/truncated JSON
    # file - a real data-loss problem, not an ordinary lookup miss. Catching
    # it here and reporting it via fit_similar_jobs_error would mask that
    # corruption from every real UI call site, none of which surface that
    # field - so it must propagate instead of being silently absorbed.
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    def failing_find_similar(job, **kwargs):
        raise RuntimeError("reference_job_embeddings.json is corrupted")

    monkeypatch.setattr(reference_job_similarity, "find_similar", failing_find_similar)

    with pytest.raises(RuntimeError, match="corrupted"):
        fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")


def test_analyze_with_posting_text_preserves_a_previously_stored_similar_jobs_value_on_lookup_failure(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"score": 8, "notes": "Strong match."}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(
        reference_job_similarity,
        "find_similar",
        lambda job, **kwargs: (_ for _ in ()).throw(ollama_client.OllamaError("ollama is down")),
    )

    record = {"company": "Acme", "fit_similar_jobs": "- Foo Co - Engineer: Interview (similarity 0.90)"}
    result = fit_analysis.analyze_with_posting_text("resume", record, "posting text")
    record.update(result)

    assert record["fit_similar_jobs"] == "- Foo Co - Engineer: Interview (similarity 0.90)"


def test_analyze_with_posting_text_joins_evidence_lists_into_text_fields(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {
            "score": 7, "notes": "Decent overall.",
            "matched": ["Python: 5 years on resume vs posting's 3+ requirement"],
            "required_gaps": ["Posting requires AWS; resume only shows GCP"],
            "preferred_gaps": ["Kubernetes preferred; resume doesn't show it"],
            "unknowns": ["Posting asks about on-call experience; resume doesn't say"],
        }

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "posting text")

    assert result["fit_score"] == 7
    assert "Python: 5 years" in result["fit_matched"]
    assert "AWS" in result["fit_required_gaps"]
    assert "Kubernetes" in result["fit_preferred_gaps"]
    assert "on-call" in result["fit_unknowns"]


def test_analyze_with_posting_text_handles_missing_evidence_lists_gracefully(monkeypatch):
    # The model's instructed to always return these keys, but a bare score/
    # notes response (like the rest of this test file's older-style mocks)
    # must not blow up - every field just comes back empty.
    monkeypatch.setattr(ollama_client, "chat_json", lambda *a, **k: {"score": 5, "notes": "ok"})

    result = fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "")

    assert result["fit_matched"] == ""
    assert result["fit_required_gaps"] == ""
    assert result["fit_preferred_gaps"] == ""
    assert result["fit_unknowns"] == ""


def test_analyze_with_posting_text_raises_ollama_error_on_a_malformed_evidence_field(monkeypatch):
    # Regression test: a scalar instead of a list for one of the evidence
    # fields (a real risk from a local model under format:"json") used to
    # raise a bare TypeError from inside _join_items's iteration - caught
    # nowhere, indistinguishable from an unrelated bug, and (via
    # job_matching.score_matches's loop) crashing and aborting every other
    # record still waiting to be scored in the same batch.
    monkeypatch.setattr(
        ollama_client, "chat_json", lambda *a, **k: {"score": 5, "notes": "ok", "matched": True}
    )

    with pytest.raises(ollama_client.OllamaError, match="Expected a list"):
        fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "")


def test_analyze_with_posting_text_raises_ollama_error_when_score_is_missing(monkeypatch):
    # Regression test: a syntactically valid JSON object missing "score"
    # (a real failure mode for a local model under format:"json", e.g. mid-
    # response truncation) used to pass through silently as
    # fit_score=None, indistinguishable from a real but low score.
    monkeypatch.setattr(ollama_client, "chat_json", lambda *a, **k: {"notes": "ok"})

    with pytest.raises(ollama_client.OllamaError, match="score"):
        fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "")


@pytest.mark.parametrize("bad_score", ["not a number", 0, 11, None])
def test_analyze_with_posting_text_raises_ollama_error_on_an_out_of_range_score(monkeypatch, bad_score):
    monkeypatch.setattr(ollama_client, "chat_json", lambda *a, **k: {"score": bad_score, "notes": "ok"})

    with pytest.raises(ollama_client.OllamaError, match="score"):
        fit_analysis.analyze_with_posting_text("resume", {"company": "Acme"}, "")


def test_analyze_many_collects_a_missing_score_as_an_error_without_aborting_the_batch(monkeypatch):
    responses = iter([{"notes": "no score here"}, {"score": 6, "notes": "fine"}])
    monkeypatch.setattr(ollama_client, "chat_json", lambda *a, **k: next(responses))
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    records = [{"company": "Acme", "link": ""}, {"company": "Globex", "link": ""}]
    errors = fit_analysis.analyze_many("resume", records, [0, 1])

    assert len(errors) == 1 and "Acme" in errors[0]
    assert records[0].get("fit_score") is None
    assert records[1]["fit_score"] == 6


def test_analyze_uses_stored_description_without_fetching(monkeypatch):
    def fail_if_called(link, timeout=10):
        raise AssertionError("fetch_posting_text should not be called when description is stored")

    captured_prompts = []

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        captured_prompts.append(user)
        return {"score": 7, "notes": "ok"}

    monkeypatch.setattr(fit_analysis, "fetch_posting_text", fail_if_called)
    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    job = {"company": "Acme", "link": "https://acme.example/job", "description": "Stored posting text"}
    fit_analysis.analyze("resume", job)

    assert "Stored posting text" in captured_prompts[0]


def test_analyze_fetches_when_no_description_stored(monkeypatch):
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "Freshly fetched text")

    captured_prompts = []

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        captured_prompts.append(user)
        return {"score": 7, "notes": "ok"}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    job = {"company": "Acme", "link": "https://acme.example/job"}
    fit_analysis.analyze("resume", job)

    assert "Freshly fetched text" in captured_prompts[0]


def test_analyze_many_collects_errors_without_raising(monkeypatch):
    def raising_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        raise ollama_client.OllamaError("unreachable")

    monkeypatch.setattr(ollama_client, "chat_json", raising_chat_json)
    monkeypatch.setattr(fit_analysis, "fetch_posting_text", lambda link, timeout=10: "")

    records = [{"company": "Acme", "link": ""}]
    errors = fit_analysis.analyze_many("resume", records, [0])

    assert len(errors) == 1
    assert "Acme" in errors[0]
    assert "fit_score" not in records[0]
