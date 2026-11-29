from src import storage
from src.job_ingestion_services import JobIngestionService

service = JobIngestionService()
validator = service.validator


def _job(**overrides):
    base = {"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}
    return {**base, **overrides}


# --- ingest_matches (Matching Jobs) -----------------------------------------

def test_ingest_matches_adds_a_new_candidate_and_returns_the_built_record():
    counts = service.ingest_matches([_job()], "src")

    assert counts["added"] == 1
    assert len(counts["added_records"]) == 1
    assert counts["added_records"][0]["company"] == "Acme"
    assert storage.load_matched()[0]["company"] == "Acme"


def test_ingest_matches_skips_a_duplicate_without_touching_the_existing_record():
    service.ingest_matches([_job()], "src")
    before = storage.load_matched()

    counts = service.ingest_matches([_job()], "src")

    assert counts["added"] == 0
    assert counts["already_tracked"] == 1
    assert storage.load_matched() == before


def test_ingest_matches_allows_a_distinct_posting_at_the_same_company():
    service.ingest_matches([_job()], "src")
    counts = service.ingest_matches([_job(title="Data Engineer", link="https://acme.example/jobs/2")], "src")

    assert counts["added"] == 1
    assert len(storage.load_matched()) == 2


def test_ingest_matches_dedups_two_identical_candidates_within_the_same_batch():
    # Regression guard: `matched` is mutated in place as the batch is
    # walked (see ingest_matches's own docstring), so a duplicate within
    # one call - not yet saved to disk when the second candidate is
    # checked - must still be caught, not just a duplicate across two
    # separate calls (see the skip test above).
    counts = service.ingest_matches([_job(), _job()], "src")

    assert counts["added"] == 1
    assert counts["already_tracked"] == 1
    assert len(storage.load_matched()) == 1


def test_ingest_matches_reports_invalid_without_writing_anything():
    counts = service.ingest_matches([{"company": "Acme"}], "src")

    assert counts["added"] == 0
    assert counts["invalid"] == 1
    assert storage.load_matched() == []


def test_ingest_matches_reports_malformed_candidates_as_invalid_without_aborting_the_batch():
    # Regression guard: company=123 or title=["Engineer"] used to raise
    # AttributeError deep inside validation, aborting the whole batch -
    # one bad candidate must only be skipped as invalid, never crash the
    # import of the good candidates around it.
    candidates = [
        {"company": 123, "title": "Backend Engineer"},
        {"company": "Acme", "title": ["Engineer"]},
        "not even a dict",
        _job(title="Data Engineer", link="https://acme.example/jobs/2"),
    ]

    counts = service.ingest_matches(candidates, "src")

    assert counts["invalid"] == 3
    assert counts["added"] == 1
    assert storage.load_matched()[0]["title"] == "Data Engineer"


def test_ingest_matches_applies_discovery_filters():
    profile = {"exclude_keywords": ["senior"], "titles": [], "companies": []}
    counts = service.ingest_matches([_job(title="Senior Backend Engineer")], "src", profile)

    assert counts["added"] == 0
    assert counts["filtered"] == 1


# --- ingest_tracked_record (Saved Jobs / Applied Positions) ----------------

def test_ingest_tracked_record_adds_a_new_saved_record():
    result = service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)

    assert result == {"added": True, "reason": None, "already_tracked_in": None}
    assert storage.load_saved()[0]["company"] == "Acme"


def test_ingest_tracked_record_skips_a_duplicate_within_the_same_destination():
    service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)
    before = storage.load_saved()

    result = service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)

    assert result == {"added": False, "reason": "already_tracked", "already_tracked_in": "saved"}
    assert storage.load_saved() == before


def test_ingest_tracked_record_skips_when_already_tracked_in_a_different_destination():
    service.ingest_tracked_record(_job(), "applied", validator.build_applied_record)

    result = service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)

    assert result == {"added": False, "reason": "already_tracked", "already_tracked_in": "applied"}
    assert storage.load_saved() == []


def test_ingest_tracked_record_does_not_skip_for_a_matching_jobs_only_hit():
    # Matching Jobs is a staging list of still-undecided candidates, not a
    # destination - a posting only sitting there is not "already tracked"
    # for Saved/Applied purposes, so this must add rather than refuse (a
    # real bug: a Gmail application-confirmation email for a job also
    # surfaced as a match used to be silently refused here, losing the
    # user's actual application with no way to record it). The stale
    # Matching Jobs copy is left alone - job_matching.py's tracked_
    # elsewhere()/mark_status_from_reality() (called from matches_view.py)
    # can reconcile that once the user revisits the match and resolves the
    # conflict there; nothing here triggers that automatically.
    storage.save_matched([_job()])

    result = service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)

    assert result["added"] is True
    assert result["already_tracked_in"] is None
    assert len(storage.load_saved()) == 1
    assert len(storage.load_matched()) == 1


def test_ingest_tracked_record_allows_a_distinct_posting_at_the_same_company():
    service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)

    result = service.ingest_tracked_record(
        _job(title="Data Engineer", link="https://acme.example/jobs/2"), "saved", validator.build_saved_record
    )

    assert result["added"] is True
    assert len(storage.load_saved()) == 2


def test_ingest_tracked_record_reports_invalid_without_writing_anything():
    result = service.ingest_tracked_record({"title": "No company"}, "saved", validator.build_saved_record)

    assert result == {"added": False, "reason": "invalid", "already_tracked_in": None}
    assert storage.load_saved() == []


def test_ingest_tracked_record_reports_a_malformed_candidate_as_invalid_without_crashing():
    result = service.ingest_tracked_record({"company": 123}, "saved", validator.build_saved_record)

    assert result == {"added": False, "reason": "invalid", "already_tracked_in": None}
    assert storage.load_saved() == []


def test_ingest_tracked_record_force_bypasses_the_duplicate_check():
    service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)

    result = service.ingest_tracked_record(
        _job(), "saved", validator.build_saved_record, force=True
    )

    assert result["added"] is True
    assert len(storage.load_saved()) == 2


def test_ingest_tracked_record_never_applies_discovery_filters():
    # A manual addition must not inherit Matching Jobs' exclude-keywords
    # filter, even though build_matched_record/passes_profile_filters exist
    # and could in principle be reached from here by mistake.
    candidate = _job(title="Senior Backend Engineer")
    result = service.ingest_tracked_record(candidate, "saved", validator.build_saved_record)

    assert result["added"] is True


def test_ingest_tracked_record_rejects_an_unknown_destination():
    import pytest

    with pytest.raises(ValueError):
        service.ingest_tracked_record(_job(), "matched", validator.build_saved_record)


# --- delegation to JobDataSaver --------------------------------------------

def test_ingest_matches_delegates_the_write_to_the_injected_saver():
    calls = []

    class RecordingSaver:
        def append_matches(self, records):
            calls.append(list(records))
            return len(records)

    delegating_service = JobIngestionService(saver=RecordingSaver())
    counts = delegating_service.ingest_matches([_job()], "src")

    assert counts["added"] == 1
    assert len(calls) == 1
    assert calls[0][0]["company"] == "Acme"
    # The recording saver never actually wrote to storage.
    assert storage.load_matched() == []


def test_ingest_tracked_record_delegates_the_write_to_the_injected_saver():
    calls = []

    class RecordingSaver:
        def append_saved(self, record):
            calls.append(record)
            return record

    delegating_service = JobIngestionService(saver=RecordingSaver())
    result = delegating_service.ingest_tracked_record(_job(), "saved", validator.build_saved_record)

    assert result["added"] is True
    assert len(calls) == 1
    assert calls[0]["company"] == "Acme"
    assert storage.load_saved() == []
