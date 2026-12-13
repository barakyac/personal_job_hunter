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


class EmbeddingLookupError(RuntimeError):
    """An expected, non-fatal similarity-lookup failure - e.g. the provider
    returned an empty/zero-vector embedding for the job being scored.
    Deliberately distinct from the plain RuntimeError storage._load() raises
    on a corrupted embeddings/applied cache file: fit_analysis catches this
    type specifically so cache corruption (a real data problem) still
    propagates instead of being silently treated as a mere lookup miss."""


DEFAULT_TOP_K = 3

# Below this cosine similarity, a cached job is treated as unrelated rather
# than a useful calibration example - a low score is noise, not signal.
DEFAULT_MIN_SIMILARITY = 0.75


def _is_valid_vector(vector) -> bool:
    """True for a non-empty list of finite numbers - the shape every real
    embedding vector has. find_similar() uses this to skip a missing,
    malformed or wrong-dimension cache entry explicitly rather than let it
    crash _cosine_similarity() (a ZeroDivisionError or TypeError), which
    would abort the whole lookup over one corrupted entry."""
    return isinstance(vector, list) and bool(vector) and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vector
    )


def _vector_norm(vector: list[float]) -> float:
    return math.sqrt(sum(v * v for v in vector))


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Assumes `a` and `b` are both valid, same-length, non-zero vectors -
    find_similar() is this function's only caller and already guarantees
    that (via _is_valid_vector and _vector_norm) before calling it. Clamped
    to [-1, 1] - floating-point error can otherwise push the raw ratio
    fractionally outside that range (e.g. 1.0000000000000002 for two
    identical vectors), which would be a misleading "over 100%" similarity."""
    dot = sum(x * y for x, y in zip(a, b))
    similarity = dot / (_vector_norm(a) * _vector_norm(b))
    return max(-1.0, min(1.0, similarity))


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
    never compares against an embedding stored under a different
    provider/model than the one requested - cosine similarity across
    different embedding spaces isn't meaningful. Raises the provider's own
    error type (e.g. OllamaError) if the embedding call itself fails, or
    EmbeddingLookupError if the provider returned an empty/zero-vector
    embedding for `record` itself - callers decide whether that should block
    scoring or just mean no examples this time. A corrupted embeddings/
    applied cache file raises plain RuntimeError instead (from
    storage._load()) - a real data problem, not a lookup miss, so it is
    deliberately not caught here and propagates to the caller.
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
    # entry comes from. But only as a fallback when at least one side has
    # no link to go by, same rule JobIdentityMatcher.find_tracked() already
    # applies - two postings that both carry a real, different link are two
    # distinct jobs however alike their company+title look (one company can
    # have several open roles with the same title), and should still be
    # allowed to match.
    exclude_identity = _identity.identity_key(record)
    record_link = _identity.canonicalize_link(record.get("link", ""))
    embed_fn = PROVIDERS[provider]["embed"]
    query_vector = embed_fn([text], model=resolved_model)[0]
    if not _is_valid_vector(query_vector) or _vector_norm(query_vector) == 0:
        # The provider returning this for the job actually being scored is a
        # response problem, not "no similar jobs" - raising instead of
        # quietly returning [] keeps the two cases distinguishable (callers
        # already treat a raised error here as a lookup failure, not as
        # "nothing similar").
        raise EmbeddingLookupError(
            f"{provider} returned an empty or zero-vector embedding for the job being scored."
        )

    applied_by_key = {job_key(r): r for r in storage.load_applied()}

    scored = []
    for entry in candidates:
        key = entry.get("job_key") or ""
        if key == exclude_key:
            continue
        entry_is_link_based = key.startswith(("http://", "https://"))
        if (not record_link or not entry_is_link_based) and _identity.identity_key(
            {"company": entry.get("company", ""), "title": entry.get("title", "")}
        ) == exclude_identity:
            continue
        vector = entry.get("vector")
        if not _is_valid_vector(vector) or len(vector) != len(query_vector) or _vector_norm(vector) == 0:
            # A missing, malformed, wrong-dimension, or all-zero vector is a
            # corrupted cache entry, not a legitimately unrelated job - left
            # unchecked, this would crash _cosine_similarity() instead (a
            # ZeroDivisionError for a zero-norm vector, a TypeError for a
            # malformed one), aborting the whole lookup over one bad entry.
            # Skip it explicitly instead so corruption surfaces as a skipped
            # entry, not a crash.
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
                # Raw status/rejected_from_stage, not the human-readable
                # `outcome` text above - src/embedding_fit_score.py derives
                # its own numeric outcome quality straight from these
                # instead of re-parsing the formatted label.
                "status": applied_record.get("status", "") if applied_record else "",
                "rejected_from_stage": applied_record.get("rejected_from_stage", "") if applied_record else "",
            }
        )

    scored.sort(key=lambda s: s["similarity"], reverse=True)
    return scored[:top_k]
