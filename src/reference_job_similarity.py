"""Finds cached reference-job embeddings similar to a candidate job, so
src/fit_analysis.py can show the model a few real past outcomes for
calibration. This module only adds retrieval on top of what
src/reference_job_embeddings.py already embeds and caches - it builds no
new vector store and never writes to the embeddings file.

Outcome labels are derived live from today's src/storage.load_applied() by
job_key, not stored on the embedding entry itself - an application's status
can change after it was embedded (e.g. Interview -> Rejected), and
re-deriving it on every lookup keeps the label accurate without
re-embedding.
"""
import math

from src import embedding_eligibility, embedding_text, storage
from src.job_ingestion_services.job_identity_matcher import JobIdentityMatcher
from src.reference_job_embeddings import PROVIDERS, job_key

_identity = JobIdentityMatcher()

DEFAULT_TOP_K = 3

# Below this cosine similarity, a cached job is treated as unrelated rather
# than a useful calibration example - a low score is noise, not signal.
DEFAULT_MIN_SIMILARITY = 0.75


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _outcome_label(applied_record: dict) -> str:
    """Reuses embedding_eligibility's own stage logic for the human-readable
    label - it already computes exactly this ("active, currently at ...",
    "Rejected, reached ... before that") from status/rejected_from_stage."""
    return embedding_eligibility.classify(applied_record)["reason"]


def find_similar(
    record: dict,
    top_k: int = DEFAULT_TOP_K,
    min_similarity: float = DEFAULT_MIN_SIMILARITY,
    provider: str = "ollama",
    model: str | None = None,
) -> list[dict]:
    """Up to `top_k` cached reference jobs whose embedding is similar to
    `record`'s own prepared text, sorted by similarity descending. Returns
    `{"company", "title", "outcome", "similarity"}` dicts.

    Never returns `record` itself - matched by job_key, and also by
    company+title identity so a stale cache entry from before `record` had
    a link doesn't match as a "similar" job to its own newer self - and
    never compares
    against an embedding stored under a different provider/model than the
    one requested - cosine similarity across different embedding spaces
    isn't meaningful. Raises the provider's own error type (e.g.
    OllamaError) if the embedding call itself fails, or RuntimeError if the
    embeddings/applied cache files are corrupted - callers decide whether
    that should block scoring or just mean no examples this time.
    """
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown embedding provider {provider!r}; choose one of {list(PROVIDERS)}")

    resolved_model = model or PROVIDERS[provider]["default_model"]
    text = embedding_text.prepare_text(record)
    if text is None:
        return []

    candidates = [
        e
        for e in storage.load_reference_embeddings()
        if e.get("provider") == provider and e.get("model") == resolved_model
    ]
    if not candidates:
        return []

    exclude_key = job_key(record)
    # Also exclude by company+title identity, not just job_key: a record's
    # job_key changes when a link is added to it later (job_key() prefers
    # the link once there is one), which otherwise leaves a stale entry
    # under its old key free to match as a "similar" job to its own newer
    # self - see embed_reference_jobs backfill() for where that stale
    # entry comes from.
    exclude_identity = _identity.identity_key(record)
    embed_fn = PROVIDERS[provider]["embed"]
    query_vector = embed_fn([text], model=resolved_model)[0]

    applied_by_key = {job_key(r): r for r in storage.load_applied()}

    scored = []
    for entry in candidates:
        key = entry.get("job_key")
        if key == exclude_key:
            continue
        if _identity.identity_key({"company": entry.get("company", ""), "title": entry.get("title", "")}) == (
            exclude_identity
        ):
            continue
        vector = entry.get("vector") or []
        if not vector:
            # A missing/empty vector is a corrupted cache entry, not a
            # legitimately unrelated job - _cosine_similarity would score
            # it 0.0 and it would then be filtered out below exactly like
            # an unrelated job, silently hiding the corruption. Skip it
            # explicitly instead so the two cases stay distinguishable.
            continue
        similarity = _cosine_similarity(query_vector, vector)
        if similarity < min_similarity:
            continue
        applied_record = applied_by_key.get(key)
        scored.append(
            {
                "company": entry.get("company", ""),
                "title": entry.get("title", ""),
                "outcome": _outcome_label(applied_record) if applied_record else "unknown outcome",
                "similarity": similarity,
            }
        )

    scored.sort(key=lambda s: s["similarity"], reverse=True)
    return scored[:top_k]
