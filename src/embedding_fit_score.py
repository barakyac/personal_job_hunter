"""A second, independent fit signal for Matching Jobs: a numeric score
derived only from how similar past reference applications (src/
reference_job_similarity.py) actually did, weighted by cosine similarity.
Deliberately kept separate from src/fit_analysis.py's LLM-based fit_score -
this number never goes into that prompt, and that score is never read
here - so a down embedding provider degrades only this score, and a down
LLM degrades only that one. Used by Matching Jobs (src/job_matching.py's
score_matches()) to show both side by side.
"""
from src import ollama_client, openai_client, reference_job_similarity

# Outcome quality (1-10) for a past application that reached this pipeline
# stage, still active there. Offer/Rejected/Withdrawn adjust this baseline
# below - see _quality().
_STAGE_QUALITY = {
    "First Call": 5.0,
    "Assignment / Home Test": 6.5,
    "Interview": 8.0,
    "Reference Check": 9.0,
}

_OFFER_QUALITY = 10.0
# A rejection still reached a real stage - that stays worth something - but
# must score lower than an active application still sitting at that same
# stage, or this number would stop distinguishing "still going" from
# "turned down" at all.
_REJECTED_PENALTY = 2.0


def _quality(status: str, rejected_from_stage: str) -> float | None:
    """1-10 outcome quality for one past reference job, or None when the
    furthest stage it actually reached can't be determined (an "Applied"-
    only record, or a completed one with no rejected_from_stage - see
    src/embedding_eligibility.py's own ambiguous case). None must never be
    averaged in as if it were some known, middling score - compute() below
    drops it from the weighted average entirely instead."""
    if status in _STAGE_QUALITY:
        return _STAGE_QUALITY[status]
    if status == "Offer":
        return _OFFER_QUALITY
    if status in ("Rejected", "Withdrawn") and rejected_from_stage in _STAGE_QUALITY:
        base = _STAGE_QUALITY[rejected_from_stage]
        return max(1.0, base - _REJECTED_PENALTY) if status == "Rejected" else base
    return None


def compute(record: dict, provider: str = "ollama", model: str | None = None) -> dict:
    """Returns {"score": float|None, "similar_count": int, "error": str}.

    `score` is the weighted average (by cosine similarity) of outcome
    quality across similar past reference jobs with a determinable
    outcome - None, never 0, when none were found: "no signal yet" and
    "worst possible fit" must stay visibly different to callers.

    A failed embedding call, or the provider returning an empty/zero-vector
    embedding for `record` itself, is reported via `error` instead of
    raising - same policy as fit_analysis._similar_jobs_section, so one
    down provider degrades this one score rather than the whole Matching
    Jobs scoring pass. A corrupted embeddings/applied cache file is a
    different, more serious problem (plain RuntimeError from storage.
    _load()) and is deliberately left to propagate instead."""
    try:
        similar = reference_job_similarity.find_similar(record, provider=provider, model=model)
    except (
        ollama_client.OllamaError,
        openai_client.OpenAIError,
        reference_job_similarity.EmbeddingLookupError,
    ) as exc:
        return {"score": None, "similar_count": 0, "error": str(exc)}

    weight_sum = 0.0
    quality_sum = 0.0
    counted = 0
    for s in similar:
        quality = _quality(s.get("status", ""), s.get("rejected_from_stage", ""))
        if quality is None:
            continue
        weight_sum += s["similarity"]
        quality_sum += quality * s["similarity"]
        counted += 1

    if counted == 0:
        return {"score": None, "similar_count": 0, "error": ""}

    score = max(1.0, min(10.0, round(quality_sum / weight_sum, 1)))
    return {"score": score, "similar_count": counted, "error": ""}
