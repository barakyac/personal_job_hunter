from src.job_ingestion_services import JobIdentityMatcher

matcher = JobIdentityMatcher()


def _job(**overrides):
    base = {"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1"}
    return {**base, **overrides}


def test_is_stateless_a_fresh_instance_behaves_the_same():
    assert JobIdentityMatcher().canonicalize_link("https://acme.example/1/") == matcher.canonicalize_link(
        "https://acme.example/1/"
    )


def test_identity_key_is_normalized_company_and_title():
    assert matcher.identity_key({"company": "  Acme  ", "title": "Backend\nEngineer"}) == (
        "acme", "backend engineer",
    )


# --- malformed input never raises -------------------------------------------

def test_canonicalize_link_treats_a_non_string_as_empty():
    assert matcher.canonicalize_link(123) == ""
    assert matcher.canonicalize_link(["https://acme.example/1"]) == ""
    assert matcher.canonicalize_link(None) == ""


def test_identity_key_treats_non_string_fields_as_empty():
    assert matcher.identity_key({"company": 123, "title": ["Engineer"]}) == ("", "")


def test_find_tracked_does_not_crash_on_a_malformed_candidate():
    candidate = {"company": "Acme", "title": ["Engineer"], "link": 42}
    assert matcher.find_tracked(candidate, matched=[], saved=[], applied=[]) is None


# --- find_tracked: pure, takes the three record lists explicitly --------

def test_find_tracked_is_none_when_nothing_is_tracked():
    assert matcher.find_tracked(_job(), matched=[], saved=[], applied=[]) is None


def test_find_tracked_matches_by_canonical_link_across_saved():
    saved = [{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/1/?utm_source=x"}]
    assert matcher.find_tracked(_job(), matched=[], saved=saved, applied=[]) == "saved"


def test_find_tracked_does_not_merge_two_different_real_links():
    saved = [{"company": "Acme", "title": "Backend Engineer", "link": "https://acme.example/jobs/2"}]
    candidate = _job(link="https://acme.example/jobs/1")
    assert matcher.find_tracked(candidate, matched=[], saved=saved, applied=[]) is None


def test_find_tracked_never_matches_on_company_alone():
    saved = [{"company": "Acme", "title": "Frontend Engineer", "link": ""}]
    candidate = {"company": "Acme", "title": "Backend Engineer", "link": ""}
    assert matcher.find_tracked(candidate, matched=[], saved=saved, applied=[]) is None


def test_find_tracked_falls_back_to_company_and_title_when_neither_side_has_a_link():
    applied = [{"company": "Acme", "title": "Backend Engineer", "link": ""}]
    candidate = {"company": "Acme", "title": "Backend Engineer", "link": ""}
    assert matcher.find_tracked(candidate, matched=[], saved=[], applied=applied) == "applied"


def test_find_tracked_prefers_applied_over_saved_when_tracked_in_both():
    record = {"company": "Acme", "title": "Backend Engineer", "link": ""}
    assert matcher.find_tracked(record, matched=[], saved=[record], applied=[record]) == "applied"


def test_find_tracked_prefers_the_furthest_along_bucket_when_tracked_in_all_three():
    record = {"company": "Acme", "title": "Backend Engineer", "link": ""}
    assert matcher.find_tracked(record, matched=[record], saved=[record], applied=[record]) == "applied"


# --- tracked_identities ---------------------------------------------------

def test_tracked_identities_covers_all_three_lists_with_canonical_links():
    matched = [{"company": "A", "title": "T1", "link": "https://a.example/1"}]
    saved = [{"company": "B", "title": "T2", "link": ""}]
    applied = [{"company": "C", "title": "T3", "link": "https://c.example/3?utm_source=x"}]

    rows = matcher.tracked_identities(matched, saved, applied)

    assert {r["where"] for r in rows} == {"matched", "saved", "applied"}
    c_row = next(r for r in rows if r["where"] == "applied")
    assert c_row["canonical_link"] == matcher.canonicalize_link("https://c.example/3?utm_source=x")
    assert c_row["canonical_link"] == "https://c.example/3"


# --- find_index / find_corresponding --------------------------------------

def test_find_index_falls_back_to_identity_when_no_link():
    records = [{"company": "Acme", "title": "Backend Engineer", "link": ""}]
    assert matcher.find_index(records, {"company": "Acme", "title": "Backend Engineer", "link": ""}) == 0


def test_find_corresponding_requires_both_company_and_title_when_no_link():
    records = [{"company": "Acme", "title": "", "link": ""}]
    assert matcher.find_corresponding(records, {"company": "Acme", "title": "", "link": ""}) is None
