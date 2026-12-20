from src import storage
from src.job_ingestion_services import JobValidator

validator = JobValidator()


# --- validate_match_candidate -----------------------------------------------


def test_validate_match_candidate_requires_company_and_title_or_link():
    assert validator.validate_match_candidate({"company": "Acme", "title": "Engineer"}) is None
    assert validator.validate_match_candidate({"company": "Acme", "link": "https://x"}) is None
    assert validator.validate_match_candidate({"title": "Engineer"}) == "invalid"
    assert validator.validate_match_candidate({"company": "Acme"}) == "invalid"
    assert validator.validate_match_candidate({}) == "invalid"


# --- build_matched_record ---------------------------------------------------


def test_build_matched_record_stamps_unknown_for_an_unverified_source():
    record = validator.build_matched_record({"company": "Acme", "title": "Engineer"}, "Google Jobs")
    assert record["posting_status"] == storage.POSTING_STATUS_UNKNOWN
    assert record["match_status"] == storage.MATCH_STATUS_NEW
    assert record["source"] == "Google Jobs"
    assert record["date_found"]


def test_build_matched_record_never_infers_open_from_source_alone():
    # Regression guard: MATCH_SOURCE_LINKEDIN/GOOGLE_CLAUDE used to get an
    # automatic Open default on the theory that the find-matching-jobs
    # skill always checks first - but the candidate itself carried no
    # proof that happened, so a source label alone must never imply Open.
    record = validator.build_matched_record({"company": "Acme", "title": "Engineer"}, storage.MATCH_SOURCE_LINKEDIN)
    assert record["posting_status"] == storage.POSTING_STATUS_UNKNOWN
    assert not record["posting_checked_at"]


def test_build_matched_record_respects_an_explicit_open_confirmation():
    # The skill, having actually checked the posting, sets posting_status/
    # posting_checked_at directly on the candidate - that's what's kept.
    record = validator.build_matched_record(
        {
            "company": "Acme",
            "title": "Engineer",
            "posting_status": storage.POSTING_STATUS_OPEN,
            "posting_checked_at": "2026-11-26",
        },
        storage.MATCH_SOURCE_LINKEDIN,
    )
    assert record["posting_status"] == storage.POSTING_STATUS_OPEN
    assert record["posting_checked_at"] == "2026-11-26"


def test_build_matched_record_never_overrides_an_explicit_posting_status():
    record = validator.build_matched_record(
        {"company": "Acme", "title": "Engineer", "posting_status": storage.POSTING_STATUS_CLOSED},
        storage.MATCH_SOURCE_LINKEDIN,
    )
    assert record["posting_status"] == storage.POSTING_STATUS_CLOSED


# --- passes_profile_filters / passes_experience_filter ----------------------


def test_passes_profile_filters_excludes_by_title_only():
    profile = {"exclude_keywords": ["senior"]}
    assert validator.passes_profile_filters({"title": "Senior Backend Engineer"}, profile) is False
    assert validator.passes_profile_filters({"title": "Backend Engineer"}, profile) is True


def test_passes_profile_filters_matches_whole_word_not_any_substring():
    # A bare "c" must exclude a C-focused title but not "Backend" or
    # "Agentic", which merely contain the letter c.
    profile = {"exclude_keywords": ["c"]}
    assert validator.passes_profile_filters({"title": "Senior Backend Engineer"}, profile) is True
    assert validator.passes_profile_filters({"title": "Agentic Software Engineer"}, profile) is True
    assert validator.passes_profile_filters({"title": "C Developer"}, profile) is False


def test_passes_profile_filters_matches_keyword_with_punctuation():
    # "c++" ends in a non-word character, so a naive \b-based match would
    # never find a trailing boundary right after the second "+".
    profile = {"exclude_keywords": ["c++"]}
    assert validator.passes_profile_filters({"title": "Senior C++ Engineer"}, profile) is False
    assert validator.passes_profile_filters({"title": "Senior Backend Engineer"}, profile) is True


# --- validate_destination_candidate (Saved Jobs / Applied Positions) -------


def test_validate_destination_candidate_requires_only_a_company():
    assert validator.validate_destination_candidate({"company": "Acme"}) is None
    assert validator.validate_destination_candidate({"title": "Engineer", "link": "https://x"}) == "invalid"
    assert validator.validate_destination_candidate({}) == "invalid"


# --- build_saved_record ------------------------------------------------------


def test_build_saved_record_defaults_posting_status_unknown_and_todays_date():
    record = validator.build_saved_record({"company": "Acme"})
    assert record["posting_status"] == storage.POSTING_STATUS_UNKNOWN
    assert record["date_saved"]
    assert record["notes"] == ""
    assert record["description"] == ""


def test_build_saved_record_an_email_source_never_implies_posting_status_beyond_the_default():
    # "An email or source label alone must not establish that a posting is
    # open" - build_saved_record doesn't even look at where the candidate
    # came from; a manual add always gets the same Unknown default
    # regardless, unless the candidate carries an explicit posting_status.
    from_email = validator.build_saved_record({"company": "Acme", "notes": "From job-alert email: X"})
    pasted = validator.build_saved_record({"company": "Acme"})
    assert from_email["posting_status"] == pasted["posting_status"] == storage.POSTING_STATUS_UNKNOWN


def test_build_saved_record_respects_an_explicit_open_confirmation():
    record = validator.build_saved_record({"company": "Acme", "posting_status": storage.POSTING_STATUS_OPEN})
    assert record["posting_status"] == storage.POSTING_STATUS_OPEN


def test_build_saved_record_keeps_caller_supplied_fields():
    record = validator.build_saved_record(
        {
            "company": "Acme",
            "title": "Engineer",
            "link": "https://acme.example/1",
            "location": "Remote",
            "salary": "100k",
            "notes": "Referral",
            "description": "Full text",
            "date_saved": "2026-01-02",
            "posting_checked_at": "2026-01-01",
        }
    )
    assert record == {
        "company": "Acme",
        "title": "Engineer",
        "link": "https://acme.example/1",
        "location": "Remote",
        "salary": "100k",
        "posting_status": storage.POSTING_STATUS_UNKNOWN,
        "posting_checked_at": "2026-01-01",
        "date_saved": "2026-01-02",
        "notes": "Referral",
        "description": "Full text",
    }


def test_build_saved_record_defaults_posting_checked_at_to_empty():
    record = validator.build_saved_record({"company": "Acme"})
    assert record["posting_checked_at"] == ""


# --- malformed input is "invalid", never a crash ---------------------------


def test_validate_match_candidate_treats_a_non_string_company_as_missing():
    assert validator.validate_match_candidate({"company": 123, "title": "Engineer"}) == "invalid"


def test_validate_match_candidate_treats_a_list_title_as_missing_falls_back_to_link():
    assert validator.validate_match_candidate({"company": "Acme", "title": ["Engineer"], "link": "https://x"}) is None
    assert validator.validate_match_candidate({"company": "Acme", "title": ["Engineer"]}) == "invalid"


def test_validate_match_candidate_rejects_a_non_dict_candidate():
    assert validator.validate_match_candidate(["Acme", "Engineer"]) == "invalid"
    assert validator.validate_match_candidate(None) == "invalid"


def test_validate_destination_candidate_treats_a_non_string_company_as_missing():
    assert validator.validate_destination_candidate({"company": 123}) == "invalid"
    assert validator.validate_destination_candidate("Acme") == "invalid"


def test_build_matched_record_does_not_crash_on_a_malformed_title():
    # build_matched_record is only ever called after validate_match_
    # candidate has passed, but that only requires title OR link to be a
    # real string - the other one can still be malformed on the same
    # candidate (e.g. a link-only candidate with a list for title).
    record = validator.build_matched_record(
        {"company": "Acme", "title": ["Engineer"], "link": "https://acme.example/1"}, "src"
    )
    assert record["title"] == ""  # coerced to empty, not stored verbatim


def test_build_matched_record_falls_back_to_unknown_on_a_non_string_posting_status():
    # Same regression guard as build_saved_record: a truthy non-string
    # posting_status must not bypass the Unknown default.
    record = validator.build_matched_record(
        {"company": "Acme", "title": "Engineer", "posting_status": {"not": "a string"}}, "src"
    )
    assert record["posting_status"] == storage.POSTING_STATUS_UNKNOWN


def test_build_matched_record_keeps_a_numeric_fit_score():
    # Also guards the loop's own fit_score/required_years_min exclusion:
    # if a future change let to_text() run over every column instead,
    # to_text(8) would silently zero out a real numeric fit score.
    record = validator.build_matched_record({"company": "Acme", "title": "Engineer", "fit_score": 8}, "src")
    assert record["fit_score"] == 8


def test_build_matched_record_discards_a_malformed_fit_score():
    # fit_score/required_years_min aren't necessarily internal-only data -
    # scripts/add_match.py --json loads a candidate dict straight from a
    # file - so a malformed value here must become None/"" the same way a
    # malformed text field becomes "", not get stored verbatim.
    record = validator.build_matched_record(
        {"company": "Acme", "title": "Engineer", "fit_score": ["not", "a", "number"]}, "src"
    )
    assert record["fit_score"] is None


def test_build_matched_record_discards_a_malformed_required_years_min():
    record = validator.build_matched_record(
        {"company": "Acme", "title": "Engineer", "required_years_min": {"not": "a number"}}, "src"
    )
    assert record["required_years_min"] == ""


def test_build_matched_record_keeps_a_numeric_required_years_min():
    record = validator.build_matched_record({"company": "Acme", "title": "Engineer", "required_years_min": 5}, "src")
    assert record["required_years_min"] == 5


def test_build_matched_record_carries_an_explicit_connection_through():
    record = validator.build_matched_record({"company": "Acme", "title": "Engineer", "connections": True}, "src")
    assert record["connections"] is True


def test_build_matched_record_defaults_connections_to_false():
    record = validator.build_matched_record({"company": "Acme", "title": "Engineer"}, "src")
    assert record["connections"] is False


def test_build_matched_record_discards_a_malformed_connections_value():
    # Regression guard: connections goes through to_bool(), not a bare
    # bool() call - bool("false") is True in Python, which would silently
    # flip a hand-written "connections": "false" string (e.g. from a
    # skill-authored JSON file via scripts/add_match.py --json) to a true
    # connection. A malformed value here must become False, the same way
    # a malformed fit_score becomes None rather than being stored verbatim.
    record = validator.build_matched_record({"company": "Acme", "title": "Engineer", "connections": "false"}, "src")
    assert record["connections"] is False


def test_build_saved_record_does_not_crash_on_a_malformed_title():
    record = validator.build_saved_record({"company": "Acme", "title": ["Engineer"]})
    assert record["title"] == ""


def test_build_saved_record_falls_back_to_unknown_on_a_non_string_posting_status():
    # Regression guard: "candidate.get('posting_status') or UNKNOWN" let a
    # truthy non-string value (e.g. a stray object from an upstream bug)
    # through verbatim instead of falling back to Unknown, since a
    # non-string is still truthy for `or`. Every other field here already
    # went through to_text() - posting_status now does too.
    record = validator.build_saved_record({"company": "Acme", "posting_status": {"not": "a string"}})
    assert record["posting_status"] == storage.POSTING_STATUS_UNKNOWN


def test_build_saved_record_does_not_crash_on_malformed_notes_or_description():
    record = validator.build_saved_record({"company": "Acme", "notes": ["x"], "description": 123})
    assert record["notes"] == ""
    assert record["description"] == ""


def test_build_applied_record_does_not_crash_on_a_malformed_title():
    record = validator.build_applied_record({"company": "Acme", "title": ["Engineer"]})
    assert record["title"] == ""


def test_build_applied_record_does_not_crash_on_malformed_status_or_notes():
    record = validator.build_applied_record(
        {"company": "Acme", "status": ["First Call"], "notes": 123, "call_notes": [], "rejected_from_stage": {}}
    )
    assert record["status"] == "Applied"
    assert record["notes"] == ""
    assert record["call_notes"] == ""
    assert record["rejected_from_stage"] == ""


def test_passes_profile_filters_does_not_crash_on_a_malformed_title():
    profile = {"exclude_keywords": ["senior"]}
    assert validator.passes_profile_filters({"title": ["Senior", "Engineer"]}, profile) is True


def test_passes_experience_filter_does_not_crash_on_a_malformed_description():
    profile = {"min_experience_years": 3, "max_experience_years": 6}
    passes, years, reason = validator.passes_experience_filter({"description": {"not": "a string"}}, profile)
    assert (passes, years, reason) == (True, None, "")


# --- build_applied_record ----------------------------------------------------


def test_build_applied_record_defaults_status_applied_and_todays_date():
    record = validator.build_applied_record({"company": "Acme"})
    assert record["status"] == "Applied"
    assert record["date_applied"]
    assert record["date_saved"] == ""
    assert record["rejected_from_stage"] == ""
    assert record["call_notes"] == ""


def test_build_applied_record_keeps_caller_supplied_status_and_dates():
    record = validator.build_applied_record(
        {
            "company": "Acme",
            "status": "First Call",
            "date_saved": "2026-01-01",
            "date_applied": "2026-01-02",
        }
    )
    assert record["status"] == "First Call"
    assert record["date_saved"] == "2026-01-01"
    assert record["date_applied"] == "2026-01-02"
