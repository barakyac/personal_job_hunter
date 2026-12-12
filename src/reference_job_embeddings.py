"""Generates and stores embeddings for reference-worthy Applied Positions
(see src/embedding_eligibility.py for what counts as eligible), without
ever touching the original application records.

Embeddings are entirely new infrastructure in this project - there is no
existing provider, vector store, or similarity helper to reuse. Anthropic's
API has no embeddings endpoint at all, so `embed()` is only added to
src/ollama_client.py and src/openai_client.py; this is a deliberate
exception to this repo's "provider parity" convention
(.claude/skills/code-review/SKILL.md), not an oversight.

Deduplication and caching key off job_key() (since this app has no job ID
field anywhere - see src/job_ingestion_services/job_identity_matcher.py,
whose canonical-link/company+title identity rules are reused here rather
than inventing a new identifier nothing else in the app would populate),
combined with the embedding's own provider+model. A job embedded under both
Ollama and OpenAI keeps one cached vector per provider/model, side by side -
without the provider/model in the key, re-embedding under a second provider
would silently overwrite and lose the first one's cached vector.
"""
import time
from datetime import datetime, timezone

from src import embedding_eligibility, embedding_text, ollama_client, openai_client, storage
from src.job_ingestion_services.job_identity_matcher import JobIdentityMatcher

_identity = JobIdentityMatcher()

# Keyed by the --provider CLI flag / preview()/backfill() argument. Ollama is
# the default: local, free, no API key. OpenAI is opt-in and costs money per
# call - see scripts/embedding/embed_reference_jobs.py and the skill doc.
PROVIDERS = {
    "ollama": {
        "embed": ollama_client.embed,
        "default_model": ollama_client.DEFAULT_EMBEDDING_MODEL,
        "error": ollama_client.OllamaError,
    },
    "openai": {
        "embed": openai_client.embed,
        "default_model": openai_client.DEFAULT_EMBEDDING_MODEL,
        "error": openai_client.OpenAIError,
    },
}

_MAX_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 2


def job_key(record: dict) -> str:
    """A stable key for `record` across runs - the canonical link when one
    exists, else normalized company+title. Not a true unique ID (this app
    has none), but the same identity rule every dedup check elsewhere in
    the app already uses."""
    link = _identity.canonicalize_link(record.get("link", ""))
    if link:
        return link
    return "||".join(_identity.identity_key(record))


def _cache_key(job_key_value: str, provider: str, model: str) -> tuple[str, str, str]:
    """Entries are kept per (job_key, provider, model), not job_key alone -
    otherwise embedding the same job under a second provider/model would
    silently overwrite and lose the first one's cached vector."""
    return (job_key_value, provider, model)


def _cache_entry(entries_by_key: dict, key: tuple[str, str, str]) -> dict | None:
    return entries_by_key.get(key)


def _is_cached(entry: dict | None, text: str, model: str) -> bool:
    if entry is None:
        return False
    return (
        entry.get("content_hash") == embedding_text.content_hash(text)
        and entry.get("model") == model
        and entry.get("text_prep_version") == embedding_text.TEXT_PREP_VERSION
    )


def preview(model: str | None = None, provider: str = "ollama") -> dict:
    """Classifies every Applied Position and reports what a backfill() run
    would do, without calling any embedding API. The `label` field on every
    entry identifies jobs by company/title only; `needs_embedding` entries
    also carry the full prepared `text` and original `record`, for
    backfill() to consume directly - a caller that logs or prints this
    report should use `label`, not dump the dict wholesale."""
    resolved_model = model or PROVIDERS[provider]["default_model"]
    applied = storage.load_applied()
    cached_entries = {
        _cache_key(e.get("job_key"), e.get("provider"), e.get("model")): e
        for e in storage.load_reference_embeddings()
    }

    report = {
        "eligible": [],
        "not_eligible_count": 0,
        "ambiguous": [],
        "missing_description": [],
        "cached": [],
        "needs_embedding": [],
    }

    for record in applied:
        label = f"{record.get('company', '')} - {record.get('title', '') or '(no title)'}"
        classification = embedding_eligibility.classify(record)
        eligibility = classification["eligibility"]

        if eligibility == embedding_eligibility.NOT_ELIGIBLE:
            report["not_eligible_count"] += 1
            continue
        if eligibility == embedding_eligibility.AMBIGUOUS:
            report["ambiguous"].append({"label": label, "reason": classification["reason"]})
            continue

        report["eligible"].append(label)
        text = embedding_text.prepare_text(record)
        if text is None:
            report["missing_description"].append(label)
            continue

        key = job_key(record)
        entry = _cache_entry(cached_entries, _cache_key(key, provider, resolved_model))
        if _is_cached(entry, text, resolved_model):
            report["cached"].append(label)
        else:
            report["needs_embedding"].append({"label": label, "job_key": key, "text": text, "record": record})

    return report


def backfill(provider: str = "ollama", model: str | None = None, batch_size: int = 8) -> dict:
    """Embeds every job preview() reports as needing one, batching calls to
    the provider's embed(). Saves after every successful batch so a crash
    mid-run loses nothing already completed; re-running backfill() later
    naturally resumes, since an already-embedded job is cached and skipped.
    One batch's failure (after retries) never aborts the rest of the run.

    Also prunes any cached entry (any provider/model) whose job_key no
    longer matches a current Applied Position before embedding anything
    new - job_key() prefers a record's link once it has one, so adding a
    link, editing company/title, or deleting the application later all
    leave the old entry behind under a key nothing points to anymore.
    Left in place, find_similar() could return the same past application
    twice (once under its live key, once stale as "unknown outcome"),
    taking a real top-k slot instead of a distinct example."""
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown embedding provider {provider!r}; choose one of {list(PROVIDERS)}")

    config = PROVIDERS[provider]
    resolved_model = model or config["default_model"]
    embed_fn = config["embed"]
    provider_error = config["error"]

    report = preview(model=resolved_model, provider=provider)
    pending = report.pop("needs_embedding")
    report["newly_embedded"] = []
    report["failed"] = []

    valid_keys = {job_key(r) for r in storage.load_applied()}
    embeddings = storage.load_reference_embeddings()
    orphaned = [e for e in embeddings if e.get("job_key") not in valid_keys]
    embeddings = [e for e in embeddings if e.get("job_key") in valid_keys]
    report["pruned"] = [f"{e.get('company', '')} - {e.get('title', '') or '(no title)'}" for e in orphaned]
    if orphaned:
        storage.save_reference_embeddings(embeddings)

    embeddings_by_key = {
        _cache_key(e.get("job_key"), e.get("provider"), e.get("model")): i for i, e in enumerate(embeddings)
    }

    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        texts = [job["text"] for job in batch]

        vectors = None
        last_error: Exception | None = None
        for attempt in range(_MAX_ATTEMPTS):
            try:
                vectors = embed_fn(texts, model=resolved_model)
                break
            except provider_error as exc:
                last_error = exc
                if attempt < _MAX_ATTEMPTS - 1:
                    time.sleep(_RETRY_BACKOFF_SECONDS * (attempt + 1))

        if vectors is None:
            for job in batch:
                report["failed"].append({"label": job["label"], "error": str(last_error)})
            continue

        # Defense in depth: embed_fn() for each known provider already
        # validates this itself, but a future provider added to PROVIDERS
        # without that check could otherwise zip a mismatched batch below
        # and silently persist vectors under the wrong job_key. Treat it
        # like a failed batch instead of aborting the whole run.
        if len(vectors) != len(batch):
            error = f"{provider} returned {len(vectors)} vectors for a batch of {len(batch)} jobs."
            for job in batch:
                report["failed"].append({"label": job["label"], "error": error})
            continue

        generated_at = datetime.now(timezone.utc).isoformat()
        for job, vector in zip(batch, vectors):
            record = job["record"]
            entry = {
                "job_key": job["job_key"],
                "company": record.get("company", ""),
                "title": record.get("title", ""),
                "provider": provider,
                "model": resolved_model,
                "dimensions": len(vector),
                "text_prep_version": embedding_text.TEXT_PREP_VERSION,
                "content_hash": embedding_text.content_hash(job["text"]),
                "vector": vector,
                "generated_at": generated_at,
            }
            cache_key = _cache_key(job["job_key"], provider, resolved_model)
            existing_index = embeddings_by_key.get(cache_key)
            if existing_index is None:
                embeddings_by_key[cache_key] = len(embeddings)
                embeddings.append(entry)
            else:
                embeddings[existing_index] = entry
            report["newly_embedded"].append(job["label"])

        # Persist after every successful batch, not only at the end.
        storage.save_reference_embeddings(embeddings)

    return report
