from src import embedding_eligibility


def test_active_application_at_an_eligible_stage_is_eligible():
    record = {"status": "Interview"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.ELIGIBLE


def test_active_application_still_at_applied_is_not_eligible():
    record = {"status": "Applied"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.NOT_ELIGIBLE


def test_rejected_from_an_eligible_stage_is_eligible():
    record = {"status": "Rejected", "rejected_from_stage": "First Call"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.ELIGIBLE


def test_rejected_directly_from_applied_is_not_eligible():
    record = {"status": "Rejected", "rejected_from_stage": "Applied"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.NOT_ELIGIBLE


def test_rejected_with_no_recorded_prior_stage_is_ambiguous():
    record = {"status": "Rejected"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.AMBIGUOUS


def test_withdrawn_is_always_ambiguous_since_no_stage_is_ever_recorded_for_it():
    # This app never sets rejected_from_stage (or any equivalent) on a
    # Withdrawn transition - see src/board_view.py/src/mail_view.py - so
    # there is never evidence of a prior stage to check, even if the
    # candidate withdrew after an Interview.
    record = {"status": "Withdrawn"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.AMBIGUOUS


def test_offer_with_no_recorded_prior_stage_is_ambiguous_not_assumed_eligible():
    # Reaching an Offer almost always implies an Interview happened, but
    # nothing in this app's data actually proves it - classify() must not
    # guess.
    record = {"status": "Offer"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.AMBIGUOUS


def test_a_missing_status_is_ambiguous_not_guessed():
    result = embedding_eligibility.classify({})
    assert result["eligibility"] == embedding_eligibility.AMBIGUOUS
    assert "unrecognized status" in result["reason"]


def test_an_unrecognized_status_string_is_ambiguous_not_guessed():
    record = {"status": "Ghosted"}
    result = embedding_eligibility.classify(record)
    assert result["eligibility"] == embedding_eligibility.AMBIGUOUS
    assert "Ghosted" in result["reason"]


def test_eligible_stages_are_exactly_the_pipeline_statuses_after_applied():
    from src import storage

    assert embedding_eligibility.ELIGIBLE_STAGES == [
        "First Call", "Assignment / Home Test", "Interview", "Reference Check",
    ]
    assert embedding_eligibility.ELIGIBLE_STAGES == storage.PIPELINE_STATUSES[1:]
