"""Matching Jobs: collect candidate postings from several sources into one
list (data/matched_jobs.json), skip anything already tracked, score each
against the resume, and let the user promote a match to Saved Jobs or
dismiss it.

Sources:
- Gmail job-alert emails (LinkedIn Job Alerts / Glassdoor) - the closest the
  app itself can get to LinkedIn's own "jobs that match your profile",
  since LinkedIn's recommendations page needs a signed-in browser.
- Google Jobs via SerpAPI (src/job_search_client.py).
- Claude browsing LinkedIn/Google in the user's own Chrome, adding matches
  with scripts/add_match.py (see .claude/skills/find-matching-jobs).

Everything here works on plain dicts and goes through storage, so the view
and the CLI script share one code path. Adding a brand-new candidate is
src/job_ingestion_services/'s job, not this module's - add_candidates()
below is a thin wrapper over JobIngestionService.ingest_matches() that
also runs the post-add fit-scoring step (which belongs here, not in
ingestion, since it calls an LLM provider). Posting identity/dedup (canonical_link,
find_tracked, ...) and discovery-filter logic (extract_required_years,
passes_experience_filter, passes_profile_filters) live in that package's
JobIdentityMatcher/JobValidator now; the names below are thin
compatibility wrappers so every existing caller of this module keeps
working unchanged.

JobIdentityMatcher itself does no file I/O (see its own docstring) - the
find_tracked()/tracked_identities() wrappers below are this module's own
small storage-loading adapter around it, kept here (rather than in
job_ingestion_services) because they exist purely for this module's own
lifecycle operations below (save_to_saved_jobs, apply_to_applied_jobs,
mark_status_from_reality, tracked_elsewhere), which are unrelated to
ingestion and out of that package's scope. _find_index/_find_corresponding
are a second, separate pair of thin wrappers over JobIdentityMatcher's
same-named methods, kept here for the same reason: _find_index locates a
record within *this module's own* lists (used by every lifecycle
operation above, including find_tracked()'s own callers, to find the
record before checking find_tracked(), and by score_matches below to
re-find a record after a reload); _find_corresponding's only caller is
apply_to_applied_jobs's Saved-record cross-list lookup. saved_view.py's
own bulk fit-analysis calls JobIdentityMatcher.find_index directly
instead - its own self-list re-find, on Saved Jobs rather than Matching
Jobs, so it has no reason to go through this module's wrapper.
"""

import datetime as dt

from src import fit_analysis, gmail_client, job_extract, llm_errors, ollama_client, storage
from src.job_ingestion_services import JobIngestionService

_ingestion_service = JobIngestionService()
_identity_matcher = _ingestion_service.identity_matcher
_validator = _ingestion_service.validator

# Thin compatibility aliases/wrappers - posting identity/dedup now lives in
# JobIdentityMatcher (see its own docstring for why), kept reachable here
# since matches_view.py, scripts/*, and this module's own lifecycle
# functions below all call these by their job_matching.* name.
canonical_link = _identity_matcher.canonicalize_link
_identity = _identity_matcher.identity_key


def find_record(records: list[dict], company: str, title: str = "", link: str = "") -> int | None:
    """Locate a tracked record by link (canonical, exact) first, falling
    back to company(+title) only when no link was given at all. When a
    link *was* given but matches nothing, this deliberately does not fall
    back to company+title: a link means the caller believes it points at
    one specific tracked posting, and falling back on a mismatch risks
    silently stamping a company's other posting instead.

    Shared lookup for scripts/CLI callers that identify a record the way a
    human would (company/title/link strings), as opposed to _find_index
    above, which locates a record by comparing it against another record
    object. scripts/update_posting_status.py and
    scripts/update_application_status.py each used to carry their own
    private copy of this exact logic."""
    if link:
        target = canonical_link(link)
        if target:
            for i, r in enumerate(records):
                if canonical_link(r.get("link", "")) == target:
                    return i
            return None
    return storage.find_record_index(records, company, title, "")


def find_tracked(candidate: dict, matched: list[dict] | None = None) -> str | None:
    """Storage-loading wrapper over JobIdentityMatcher.find_tracked() for
    this module's own lifecycle operations - see this module's own
    docstring for why this adapter lives here rather than in
    job_ingestion_services. `matched` keeps its old meaning: an override
    for the Matching Jobs list (a caller checking a match against the
    *other* matches, e.g.), with Saved/Applied always loaded fresh."""
    return _identity_matcher.find_tracked(
        candidate,
        matched=storage.load_matched() if matched is None else matched,
        saved=storage.load_saved(),
        applied=storage.load_applied(),
    )


def tracked_identities() -> list[dict]:
    return _identity_matcher.tracked_identities(storage.load_matched(), storage.load_saved(), storage.load_applied())


def _find_index(records: list[dict], record: dict) -> int | None:
    return _identity_matcher.find_index(records, record)


def _find_corresponding(records: list[dict], candidate: dict) -> int | None:
    return _identity_matcher.find_corresponding(records, candidate)


# Thin compatibility aliases - discovery-filter logic now lives in
# JobValidator, applied only to candidates destined for Matching Jobs
# (see JobIngestionService.ingest_matches).
extract_required_years = _validator.extract_required_years
passes_experience_filter = _validator.passes_experience_filter
passes_profile_filters = _validator.passes_profile_filters


def add_candidates(
    candidates: list[dict],
    source: str,
    profile: dict | None = None,
    model: str = ollama_client.DEFAULT_MODEL,
    provider=ollama_client,
) -> dict:
    """Append new candidates to matched_jobs.json via JobIngestionService.
    ingest_matches(), then immediately fit-score whichever of them don't
    already carry a score, so a match never sits unscored just because no
    one has clicked "Score fit" yet. Returns counts: {"added": n,
    "already_tracked": n, "filtered": n, "invalid": n,
    "experience_filtered": n, "experience_unknown": n, "score_errors":
    [...]}. `provider` is the chat client module to use for that auto-score
    pass (see src/llm_providers.py) - defaults to ollama_client so every
    existing caller keeps working unchanged."""
    counts = _ingestion_service.ingest_matches(candidates, source, profile)
    added_records = counts.pop("added_records")
    counts["score_errors"] = []
    if counts["added"]:
        unscored = [r for r in added_records if r.get("fit_score") in (None, "")]
        if unscored:
            counts["score_errors"], _ = score_matches(unscored, model=model, provider=provider)
    return counts


def apply_posting_check(record: dict, confirmed: str | None, checked_at: str) -> None:
    """Write the outcome of checking whether a posting is still open, in
    place on `record`. `confirmed` is "open", "closed", or None (the check
    failed - sign-in wall, CAPTCHA, timeout, couldn't tell). A failed check
    only ever sets Unknown when there's no existing Open/Closed confirmation
    to protect - it never downgrades one, and never bumps its timestamp, so
    a real prior confirmation always outranks a later failed attempt."""
    if confirmed == "open":
        record["posting_status"] = storage.POSTING_STATUS_OPEN
        record["posting_checked_at"] = checked_at
    elif confirmed == "closed":
        record["posting_status"] = storage.POSTING_STATUS_CLOSED
        record["posting_checked_at"] = checked_at
    elif record.get("posting_status") not in (storage.POSTING_STATUS_OPEN, storage.POSTING_STATUS_CLOSED):
        record["posting_status"] = storage.POSTING_STATUS_UNKNOWN
        record["posting_checked_at"] = checked_at


def set_status(record: dict, status: str) -> bool:
    if status not in storage.MATCH_STATUS_OPTIONS:
        raise ValueError(f"Unknown match status: {status!r}")
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    records[idx]["match_status"] = status
    storage.save_matched(records)
    return True


def set_connection(record: dict, has_connection: bool) -> bool:
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    records[idx]["connections"] = bool(has_connection)
    storage.save_matched(records)
    return True


def tracked_elsewhere(record: dict) -> str | None:
    """Where this match is already tracked - "saved" or "applied" - or None
    if it isn't tracked anywhere yet. The view checks this before calling
    save_to_saved_jobs/apply_to_applied_jobs, so it can put the choice to
    the user (via a dialog) instead of those functions silently deciding
    anything on their own."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return None
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    return where if where in ("saved", "applied") else None


def mark_status_from_reality(record: dict) -> bool:
    """Correct a match's status tag to reflect where it's actually already
    tracked (Saved or Applied), without copying or duplicating anything.
    This is the "keep it where it is" choice when the user resolves a
    tracked_elsewhere conflict."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    if where not in ("saved", "applied"):
        return False
    records[idx]["match_status"] = storage.MATCH_STATUS_SAVED if where == "saved" else storage.MATCH_STATUS_APPLIED
    storage.save_matched(records)
    return True


def save_to_saved_jobs(record: dict, force: bool = False) -> bool:
    """Copy a match into Saved Jobs (keeping its description and fit
    score, so "Calculate fit" there doesn't redo the work) and mark the
    match Saved. Writes and changes nothing, returning False, when the
    posting is already tracked (Saved or Applied) and `force` isn't set -
    the caller must have checked tracked_elsewhere() first and let the
    user decide, via mark_status_from_reality() or force=True, rather than
    this guessing on its own.

    A posting already tracked as Applied is never copied here, even with
    force=True: Applied -> Saved is a backward stage move (the user is
    further along than "merely saved"), and nothing should be able to
    force that - mark_status_from_reality() is the only way to resolve
    that conflict. Already being in Saved is never force-able either way,
    for the mirror-image reason: there's nothing to move, and forcing it
    would just append a second, stale-from-the-match Saved record that
    shadows (without replacing) the real one's own edits - mark_status_
    from_reality() (sync the label, no copy) is the right tool there too."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    if where in ("saved", "applied"):
        return False

    saved = storage.load_saved()
    source_line = f"Found via {match.get('source', '')}"
    if match.get("source_detail"):
        source_line += f": {match['source_detail']}"
    saved.append(
        {
            "company": match.get("company", ""),
            "title": match.get("title", ""),
            "link": match.get("link", ""),
            "location": match.get("location", ""),
            "salary": match.get("salary", ""),
            # Carries over whatever was actually established for this match -
            # never reset to Open, which would silently erase a real Closed/
            # Unknown confirmation the moment it's saved.
            "posting_status": match.get("posting_status") or storage.POSTING_STATUS_UNKNOWN,
            "posting_checked_at": match.get("posting_checked_at", ""),
            "date_saved": dt.date.today().isoformat(),
            "notes": source_line,
            "description": match.get("description", ""),
            "fit_score": match.get("fit_score"),
            "fit_notes": match.get("fit_notes", ""),
            "fit_matched": match.get("fit_matched", ""),
            "fit_required_gaps": match.get("fit_required_gaps", ""),
            "fit_preferred_gaps": match.get("fit_preferred_gaps", ""),
            "fit_unknowns": match.get("fit_unknowns", ""),
            "required_years_min": match.get("required_years_min"),
        }
    )
    storage.save_saved(saved)
    records[idx]["match_status"] = storage.MATCH_STATUS_SAVED
    storage.save_matched(records)
    return True


def apply_to_applied_jobs(record: dict, force: bool = False) -> bool:
    """Copy a match straight into Applied Positions - skipping Saved Jobs -
    for when the user already applied to this posting outside the app, and
    mark the match Applied. Writes and changes nothing, returning False,
    when the posting is already tracked (Saved or Applied) and `force`
    isn't set - see save_to_saved_jobs for why this doesn't guess on its
    own which bucket is right. Already being in Applied is never force-able
    either way: there's nothing to move, only a duplicate Applied record to
    avoid creating.

    Forcing from "saved" moves the existing Saved Jobs record rather than
    copying the Matching Jobs one - not just because Saved -> Applied is a
    forward move for one real job, not two separate tracked postings, but
    because the Saved record, not the older match, is the one that may
    carry the user's own edits since it was saved (a corrected salary or
    description, recruiter notes, a fit score/notes recalculated there) -
    rebuilding the Applied record from the stale match instead silently
    discarded all of that, a bug this fixed."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    if where == "applied":
        return False
    if where == "saved" and not force:
        return False

    saved, saved_idx, source = None, None, match
    if where == "saved":
        saved = storage.load_saved()
        # _find_corresponding, not _find_index's plainer company+title
        # fallback - see its own docstring for why. If the record
        # find_tracked() just told us is "saved" can't actually be found
        # here, stop rather than create a duplicate Applied record while
        # leaving the real Saved one untouched.
        saved_idx = _find_corresponding(saved, match)
        if saved_idx is None:
            return False
        source = saved[saved_idx]

    applied = storage.load_applied()
    today = dt.date.today().isoformat()
    if source is match:
        notes = f"Found via {match.get('source', '')}"
        if match.get("source_detail"):
            notes += f": {match['source_detail']}"
        date_saved = today
    else:
        # The Saved record's own notes/date_saved, not freshly regenerated
        # from the match - regenerating here would overwrite whatever the
        # user actually wrote in Saved Jobs (recruiter notes, etc.) with a
        # generic "Found via ..." line, and backdate when it was really
        # first saved to today.
        notes = source.get("notes", "")
        date_saved = source.get("date_saved") or today
    applied.append(
        {
            "company": source.get("company", ""),
            "title": source.get("title", ""),
            "link": source.get("link", ""),
            "location": source.get("location", ""),
            "salary": source.get("salary", ""),
            "date_saved": date_saved,
            "date_applied": today,
            "status": "Applied",
            "rejected_from_stage": "",
            "notes": notes,
            "call_notes": "",
            "description": source.get("description", ""),
            "fit_score": source.get("fit_score"),
            "fit_notes": source.get("fit_notes", ""),
            "fit_matched": source.get("fit_matched", ""),
            "fit_required_gaps": source.get("fit_required_gaps", ""),
            "fit_preferred_gaps": source.get("fit_preferred_gaps", ""),
            "fit_unknowns": source.get("fit_unknowns", ""),
            "required_years_min": source.get("required_years_min"),
        }
    )
    storage.save_applied(applied)
    # Only remove the old Saved record once the Applied one is actually
    # written and saved - doing this first (as an earlier version of this
    # fix did) meant a failure writing Applied left the job in neither
    # bucket, with only the rolling backup copy to recover it from.
    if saved is not None:
        assert saved_idx is not None
        saved.pop(saved_idx)
        storage.save_saved(saved)
    records[idx]["match_status"] = storage.MATCH_STATUS_APPLIED
    storage.save_matched(records)
    return True


def set_application_status(
    company: str, new_status: str, title: str = "", link: str = "", *, force: bool = False
) -> bool:
    """Move a tracked posting's Applied-pipeline status to `new_status` -
    the one place that understands the Rejected bookkeeping (sets
    rejected_from_stage to whatever stage it was rejected from; clears it
    again if the status ever moves off Rejected), generalized out of
    mail_view's own suggestion-approval/manual-status controls so a
    script can make the exact same change those make from the UI.

    If the posting isn't tracked as Applied yet - still only a Matched
    candidate or a Saved Job, e.g. a rejection email arrives for something
    the user applied to outside this app and never explicitly marked
    Applied in here - this promotes it into Applied Positions first (via
    apply_to_applied_jobs, forcing Saved -> Applied too) when `force` is
    set. Returns False, writing nothing, when the posting can't be found
    anywhere, or is only Matched/Saved and `force` wasn't set."""
    if new_status not in storage.STATUS_OPTIONS:
        raise ValueError(f"Unknown status: {new_status!r}")

    applied = storage.load_applied()
    idx = find_record(applied, company, title, link)
    if idx is None:
        if not force:
            return False
        if not apply_to_applied_jobs({"company": company, "title": title, "link": link}, force=True):
            return False
        applied = storage.load_applied()
        idx = find_record(applied, company, title, link)
        if idx is None:
            return False

    current_status = applied[idx].get("status") or "Applied"
    # Guarded on an actual transition - re-applying the same status (e.g.
    # the script run twice for the same rejection email) must be a no-op,
    # not re-stamp rejected_from_stage with "Rejected" itself.
    if new_status != current_status:
        if new_status == "Rejected":
            applied[idx]["rejected_from_stage"] = current_status
        elif current_status == "Rejected":
            applied[idx].pop("rejected_from_stage", None)
    applied[idx]["status"] = new_status
    storage.save_applied(applied)
    return True


def score_matches(
    records_to_score: list[dict],
    on_progress=None,
    model: str = ollama_client.DEFAULT_MODEL,
    provider=ollama_client,
) -> tuple[list[str], int]:
    """Fit-score each given match against the resume with the same prompt
    Saved Jobs uses, saving after each one so a failure mid-batch keeps
    earlier results. Returns (error messages, count actually scored) -
    the count is tracked separately from len(records_to_score) - len(errors)
    because the no-resume case returns a single error for the whole batch
    without attempting any record, so that arithmetic would otherwise count
    every unattempted record as scored. `provider` is the chat client module
    to use (see src/llm_providers.py) - defaults to ollama_client so every
    existing caller keeps working unchanged."""
    resume_text = storage.load_resume()
    if not resume_text.strip():
        return ["Add your resume on the Profile page first - fit is scored against it."], 0
    errors = []
    scored = 0
    for n, target in enumerate(records_to_score):
        if on_progress:
            on_progress(n, len(records_to_score), target)
        try:
            result = fit_analysis.analyze(resume_text, target, model=model, provider=provider)
        except llm_errors.LLMError as exc:
            errors.append(f"{target.get('company', '?')}: {exc}")
            continue
        records = storage.load_matched()
        idx = _find_index(records, target)
        if idx is None:
            # Removed (dismissed, saved, applied...) by someone/something
            # else between this batch starting and this record's turn - the
            # score was computed but has nowhere to be written. Report it
            # like any other failure so the scored count doesn't count this
            # record as scored when nothing was actually saved for it.
            errors.append(f"{target.get('company', '?')}: no longer in Matching Jobs - skipped")
            continue
        records[idx].update(result)
        storage.save_matched(records)
        scored += 1
    return errors, scored


def gmail_alert_candidates(
    service=None,
    newer_than_days: int = 14,
    max_results: int = 20,
    on_progress=None,
    model: str = job_extract.DEFAULT_MODEL,
    provider=ollama_client,
) -> tuple[list[dict], list[str]]:
    """Turn recent LinkedIn/Glassdoor job-alert emails into candidates.
    Reuses Mail Inbox's own pieces: the same alert query, the same
    subject-first field extraction, and the same one-message body read to
    pull out the posting link. Returns (candidates, errors).

    Deliberately doesn't pass build_new_opportunities_query any companies
    to exclude by subject - unlike Mail Inbox's own _scan_opportunities,
    which has no further dedup and so excludes by company there to avoid
    clutter, every candidate this returns still goes through JobIngestion
    Service.ingest_matches()'s own find_tracked() posting-level dedup (by link,
    falling back to company+title) before being added. Excluding a whole
    company by subject here, instead, silently hid a second, genuinely new
    and untracked role at a company already tracked for a different one -
    the alert for it was never even fetched to get the chance to be
    compared posting-by-posting. `provider` is the chat client module to use
    for field extraction (see src/llm_providers.py) - defaults to
    ollama_client so every existing caller keeps working unchanged."""
    service = service or gmail_client.get_service()
    query = gmail_client.build_new_opportunities_query(newer_than_days=newer_than_days)
    messages = gmail_client.search_messages(query, service=service, max_results=max_results)
    candidates, errors = [], []
    for n, msg in enumerate(messages):
        if on_progress:
            on_progress(n, len(messages), msg)
        try:
            fields = job_extract.extract_opportunity_fields(
                msg["subject"], msg["snippet"], model=model, provider=provider
            )
        except llm_errors.LLMError as exc:
            errors.append(f"{msg['subject']}: {exc}")
            continue
        try:
            link = gmail_client.get_message_link(
                msg["id"], service=service, company=fields["company"], title=fields["title"]
            )
        except Exception as exc:  # noqa: BLE001 - any failure reading/parsing one message must not stop the whole scan; see below
            # A real failure reading/parsing this one message (expired
            # token, rate limit, a malformed payload) - not the same as
            # get_message_link's own "no link found in this body" (which
            # it returns as "", not an exception). One bad message must
            # not stop the whole scan, but swallowing this into the same
            # "" as a genuine non-match - with no trace anywhere - used to
            # leave a card with a dead "Open posting" button and no
            # indication anything went wrong. Report it instead.
            errors.append(f"{msg['subject']}: {exc}")
            link = ""
        candidates.append({**fields, "link": link, "source_detail": msg["subject"]})
    return candidates, errors


def search_queries(profile: dict) -> list[str]:
    """One Google Jobs query per target title, with the profile's keywords
    appended - e.g. "Backend Engineer Python AI agents" - plus, for each
    configured target company, one query per title scoped to that company
    (or just the company name when no titles are set) - e.g. "Acme Corp
    Backend Engineer Python AI agents". The company queries are additional
    to, not a replacement for, the title-only ones: they narrow the search
    to specific companies the user wants to track, not just broaden it."""
    keywords = " ".join(k.strip() for k in profile.get("keywords", []) if k.strip())
    titles = [t.strip() for t in profile.get("titles", []) if t.strip()]
    companies = [c.strip() for c in profile.get("companies", []) if c.strip()]
    queries = [f"{t} {keywords}".strip() for t in titles]
    for company in companies:
        if titles:
            queries.extend(f"{company} {t} {keywords}".strip() for t in titles)
        else:
            queries.append(f"{company} {keywords}".strip())
    return queries
