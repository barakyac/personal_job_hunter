"""Coordinates adding brand-new job records into data/ - the one pipeline
every source (a Gmail job-alert scan, a Google Jobs search, Claude/browser
imports via scripts/add_match.py, and manual additions from the UI or
scripts/add_entry.py) goes through to land a new posting in Matching
Jobs, Saved Jobs, or Applied Positions.

JobIngestionService still reads storage.py directly for duplicate checks
(load_matched/load_saved/load_applied) and profile loading - but every
new-record write goes through JobDataSaver (src/data_saver_dir) instead of
calling storage.py's save_* functions itself. JobValidator and
JobIdentityMatcher are both pure. No Streamlit rendering, no
session-state reads/writes here either - every caller (a view, a script)
passes in plain candidate dicts and gets back plain counts/results.

NO DELETIONS OR MOVES: every method here only ever appends a new record
to the collection it was asked to add to. Nothing here removes an
existing record, deletes a file, or moves a record between Matching Jobs,
Saved Jobs and Applied Positions - see job_matching.py's lifecycle
operations (save_to_saved_jobs, apply_to_applied_jobs, mark_status_from_
reality, ...) for those transitions, which this module never calls and
which never call into this one either.
"""

from collections.abc import Callable
from typing import Any

from src import storage
from src.data_saver_dir import JobDataSaver
from src.job_ingestion_services.job_identity_matcher import JobIdentityMatcher
from src.job_ingestion_services.job_validator import JobValidator


class JobIngestionService:
    """Takes a JobValidator, a JobIdentityMatcher, and a JobDataSaver in
    its constructor (all optional, defaulting to a plain instance of each)
    rather than a dependency-injection framework - these are just
    collaborator objects a caller can swap for a test double if it ever
    needs to, same as passing any other argument. `validator`/
    `identity_matcher` are public attributes so callers that also need to
    build a record directly (see ingest_tracked_record's `build_record`
    parameter) can reuse this same validator instance instead of
    constructing a second one."""

    def __init__(
        self,
        validator: JobValidator | None = None,
        identity_matcher: JobIdentityMatcher | None = None,
        saver: JobDataSaver | None = None,
    ):
        self.validator = validator or JobValidator()
        self.identity_matcher = identity_matcher or JobIdentityMatcher()
        self.saver = saver or JobDataSaver()

    def ingest_matches(self, candidates: list[dict], source: str, profile: dict | None = None) -> dict:
        """Add new candidates to Matching Jobs (matched_jobs.json),
        applying the profile's discovery filters (exclude keywords,
        required-experience range) - Matching Jobs' own business rules,
        never applied to a manual Saved/Applied addition (see
        ingest_tracked_record).

        Returns counts: {"added", "already_tracked", "filtered",
        "invalid", "experience_filtered", "experience_unknown",
        "added_records"} - "added_records" is the freshly built records
        that were actually appended, for a caller (job_matching.add_
        candidates) that still needs to fit-score them; scoring itself
        stays out of this service, since it calls Ollama and is a
        job_matching/fit_analysis concern, not an ingestion one.

        Every existing record in matched_jobs.json is preserved unchanged
        - this only ever appends; a duplicate is reported via
        "already_tracked", never merged into the existing record it
        matches."""
        profile = profile if profile is not None else storage.load_match_profile()
        matched = storage.load_matched()
        # Loaded once for the whole batch, not per-candidate - saved/
        # applied are never written here, so there's nothing that could
        # go stale mid-batch. `matched` itself is mutated in place below,
        # so a duplicate within this same batch (not yet saved to disk)
        # is still caught by the next candidate's identity check.
        saved = storage.load_saved()
        applied = storage.load_applied()
        counts: dict[str, Any] = {
            "added": 0,
            "already_tracked": 0,
            "filtered": 0,
            "invalid": 0,
            "experience_filtered": 0,
            "experience_unknown": 0,
        }
        added_records = []
        for raw in candidates:
            if self.validator.validate_match_candidate(raw):
                counts["invalid"] += 1
                continue
            if self.identity_matcher.find_tracked(raw, matched, saved, applied):
                counts["already_tracked"] += 1
                continue
            if not self.validator.passes_profile_filters(raw, profile):
                counts["filtered"] += 1
                continue
            exp_ok, required_years, exp_reason = self.validator.passes_experience_filter(raw, profile)
            if not exp_ok:
                counts["experience_unknown" if exp_reason == "ambiguous_or_missing" else "experience_filtered"] += 1
                continue
            record = self.validator.build_matched_record(raw, source)
            if required_years is not None:
                record["required_years_min"] = required_years
            matched.append(record)
            added_records.append(record)
            counts["added"] += 1
        self.saver.append_matches(added_records)
        counts["added_records"] = added_records
        return counts

    def ingest_tracked_record(
        self,
        candidate: dict,
        destination: str,
        build_record: Callable[[dict], dict],
        *,
        force: bool = False,
    ) -> dict:
        """Add one already-decided record straight to Saved Jobs or
        Applied Positions - the shared duplicate check and append/save
        step behind every manual or semi-automated entry point for these
        two destinations: the Saved Jobs "Add job" popover, the
        Applications "Add application" dialog, scripts/add_entry.py, and
        the Gmail opportunity/unlisted-application flows in mail_view.py.
        Each caller still builds its own record shape via `build_record`
        (notes text, which initial stage, ...) - typically this service's
        own `self.validator.build_saved_record`/`build_applied_record` -
        since that content is source-specific, not something ingestion
        should decide; this only decides whether it's a duplicate and, if
        not, appends it.

        `force=True` (scripts/add_entry.py's --force) skips the duplicate
        check entirely, for a caller that already knows it wants a second
        record regardless. Discovery filters (exclude keywords, required-
        experience range) never apply here - those are Matching Jobs' own
        business rule (see ingest_matches), and a manual addition must not
        inherit them.

        The duplicate check only ever looks at Saved Jobs and Applied
        Positions, never Matching Jobs - Matching Jobs is a staging list of
        candidates still awaiting a decision, not a destination itself, so
        a posting already sitting there is not "already tracked" for this
        method's purposes: refusing the add here would silently drop a real
        Saved/Applied addition (e.g. a Gmail application-confirmation email
        for a job the app had also surfaced as a match) with no way for the
        caller to recover it. The stale Matching Jobs copy is left as-is -
        see job_matching.py's tracked_elsewhere()/mark_status_from_reality()
        (called from matches_view.py), which can detect and reconcile a
        match that's been tracked elsewhere - but only once the user
        revisits that match and resolves the conflict dialog there; nothing
        here triggers that automatically.

        Returns {"added": bool, "reason": "invalid"|"already_tracked"|None,
        "already_tracked_in": "saved"|"applied"|None}. Every existing
        record in the destination file is preserved unchanged - this only
        ever appends; nothing here moves or removes a record from any
        collection, including the one a duplicate was found in."""
        if destination not in ("saved", "applied"):
            raise ValueError(f"Unknown destination: {destination!r}")
        if self.validator.validate_destination_candidate(candidate):
            return {"added": False, "reason": "invalid", "already_tracked_in": None}

        if not force:
            saved = storage.load_saved()
            applied = storage.load_applied()
            where = self.identity_matcher.find_tracked(candidate, [], saved, applied)
            if where:
                return {"added": False, "reason": "already_tracked", "already_tracked_in": where}

        record = build_record(candidate)
        if destination == "saved":
            self.saver.append_saved(record)
        else:
            self.saver.append_applied(record)
        return {"added": True, "reason": None, "already_tracked_in": None}
