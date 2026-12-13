from streamlit.testing.v1 import AppTest

from src import job_search_client, storage


def _render():
    from src import matches_view

    matches_view.render()


def _seed():
    storage.save_matched([
        {"company": "Low", "title": "Backend", "link": "https://low.example", "source": storage.MATCH_SOURCE_GMAIL,
         "match_status": storage.MATCH_STATUS_NEW, "fit_score": 3, "fit_notes": "", "date_found": "2026-11-20"},
        {"company": "High", "title": "Backend", "link": "https://high.example",
         "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 9,
         "fit_notes": "great", "date_found": "2026-11-21", "description": "desc"},
        {"company": "Gone", "title": "Backend", "link": "https://gone.example", "source": storage.MATCH_SOURCE_GMAIL,
         "match_status": storage.MATCH_STATUS_DISMISSED, "fit_score": None, "date_found": "2026-11-21"},
    ])


def test_scanning_gmail_shows_the_new_match_in_the_same_run(monkeypatch):
    # Regression guard: render() used to load `matches` before the Scan/
    # Search buttons in _render_header ran, so a successful scan's new
    # record (and the "Added N new match(es)" message above it) wasn't
    # reflected in the toolbar counts or the card list until an unrelated
    # later rerun. render() now re-reads `matches` after the header runs.
    from src import gmail_client, job_matching

    monkeypatch.setattr(gmail_client, "is_connected", lambda: True)
    monkeypatch.setattr(
        job_matching, "gmail_alert_candidates",
        lambda on_progress=None: (
            [{"company": "Fresh", "title": "Backend Engineer", "link": "https://fresh.example"}], [],
        ),
    )

    at = AppTest.from_function(_render).run()
    at = at.button(key="match_scan_gmail_btn").click().run()

    assert not at.exception
    assert any("Added 1 new match" in s.value for s in at.success)
    assert any("Fresh" in md.value for md in at.markdown)


def test_scanning_gmail_reports_candidates_dropped_for_missing_fields(monkeypatch):
    # Regression guard: add_candidates() counts malformed candidates
    # (missing company/title or link) as "invalid", but _report() used to
    # never read that count - a parsing bug upstream would silently drop
    # results with no sign anything went wrong.
    from src import gmail_client, job_matching

    monkeypatch.setattr(gmail_client, "is_connected", lambda: True)
    monkeypatch.setattr(
        job_matching, "gmail_alert_candidates",
        lambda on_progress=None: ([{"company": "", "title": "", "link": ""}], []),
    )

    at = AppTest.from_function(_render).run()
    at = at.button(key="match_scan_gmail_btn").click().run()

    assert not at.exception
    assert any("1 missing a company, or both title and link" in i.value for i in at.info)


def test_empty_state_renders():
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert any("No matches yet" in i.value for i in at.info)


def test_warns_when_match_profile_file_is_corrupted():
    # Regression guard: load_match_profile() silently resets a corrupted
    # match_profile.json to defaults with no indication anything happened -
    # a user whose settings were wiped by corruption would otherwise see an
    # empty Search Settings form with no way to tell it apart from "never
    # configured," and the first save would then destroy the backup too
    # (see storage.save_match_profile's own guard against that half of it).
    storage.data_dir().mkdir(parents=True, exist_ok=True)
    (storage.data_dir() / "match_profile.json").write_bytes(b"\xff\xfe[")

    at = AppTest.from_function(_render).run()

    assert not at.exception
    assert any("corrupted" in w.value for w in at.warning)


def test_does_not_warn_when_match_profile_file_is_valid():
    storage.save_match_profile({"titles": ["Backend Engineer"]})
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert not any("corrupted" in w.value for w in at.warning)


def test_new_matches_sorted_best_fit_first_and_dismissed_hidden():
    _seed()
    at = AppTest.from_function(_render).run()
    assert not at.exception
    markdown = [m.value for m in at.markdown if "font-weight:700" in m.value]
    assert len(markdown) == 2
    assert "High" in markdown[0] and "Low" in markdown[1]


def test_description_button_shown_only_when_present():
    _seed()
    at = AppTest.from_function(_render).run()
    assert not at.exception
    buttons = [b for b in at.button if b.key and b.key.startswith("match_description_")]
    # Only "High" has a description; "Low" and "Gone" (dismissed, hidden) do not.
    assert len(buttons) == 1


def test_description_button_opens_a_dialog_with_the_full_text():
    _seed()
    at = AppTest.from_function(_render).run()
    button = next(b for b in at.button if b.key and b.key.startswith("match_description_"))
    at = button.click().run()

    assert not at.exception
    assert any("desc" in m.value for m in at.markdown)
    assert any("High" in m.value and "Backend" in m.value for m in at.markdown)


def test_why_you_match_dialog_shows_evidence_backed_sections():
    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 9,
        "fit_notes": "great", "fit_matched": "Python: 5 years on resume",
        "fit_required_gaps": "AWS required; resume only shows GCP",
        "fit_preferred_gaps": "Kubernetes preferred; not on resume",
        "fit_unknowns": "On-call experience not mentioned",
        "fit_similar_jobs": "- Foo Co - Engineer: Interview (similarity 0.90)",
    }])
    at = AppTest.from_function(_render).run()
    button = next(b for b in at.button if b.key and b.key.startswith("match_score_open_"))
    at = button.click().run()

    assert not at.exception
    text = "\n".join(m.value for m in at.markdown)
    assert "Python: 5 years" in text
    assert "AWS required" in text
    assert "Kubernetes preferred" in text
    assert "On-call experience not mentioned" in text
    assert "Foo Co - Engineer: Interview" in text


def test_embedding_fit_score_button_shown_only_when_present():
    storage.save_matched([
        {"company": "Scored", "title": "Backend", "link": "https://scored.example",
         "source": storage.MATCH_SOURCE_GMAIL, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 7,
         "embedding_fit_score": 6.5, "embedding_fit_similar_count": 2},
        {"company": "Unscored", "title": "Backend", "link": "https://unscored.example",
         "source": storage.MATCH_SOURCE_GMAIL, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 7},
    ])
    at = AppTest.from_function(_render).run()
    assert not at.exception
    buttons = [b for b in at.button if b.key and b.key.startswith("match_embed_score_open_")]
    assert len(buttons) == 1
    assert buttons[0].label == "6.5/10"


def test_embedding_fit_score_error_shown_as_a_caption_when_no_score():
    storage.save_matched([{
        "company": "Failed", "title": "Backend", "link": "https://failed.example",
        "source": storage.MATCH_SOURCE_GMAIL, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 7,
        "embedding_fit_score_error": "ollama is down",
    }])
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert not any(b.key and b.key.startswith("match_embed_score_open_") for b in at.button)


def test_why_you_match_dialog_shows_the_embedding_fit_score_as_an_independent_signal():
    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 9,
        "embedding_fit_score": 6.5, "embedding_fit_similar_count": 2,
    }])
    at = AppTest.from_function(_render).run()
    button = next(b for b in at.button if b.key and b.key.startswith("match_score_open_"))
    at = button.click().run()

    assert not at.exception
    text = "\n".join(m.value for m in at.markdown)
    assert "Embedding fit score" in text
    assert "6.5" in text
    assert "2 similar past applications" in text
    assert "independent of the score above" in text


def test_card_shows_closed_posting_status():
    storage.save_matched([{
        "company": "Gone Corp", "title": "Backend", "link": "https://gone-corp.example",
        "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW,
        "posting_status": storage.POSTING_STATUS_CLOSED,
    }])
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert any(storage.POSTING_STATUS_CLOSED in m.value for m in at.markdown)


def test_card_hides_posting_status_when_open():
    storage.save_matched([{
        "company": "Fine Corp", "title": "Backend", "link": "https://fine-corp.example",
        "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW,
        "posting_status": storage.POSTING_STATUS_OPEN,
    }])
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert not any(storage.POSTING_STATUS_OPEN in m.value for m in at.markdown)


def test_save_button_moves_match_to_saved_jobs():
    _seed()
    at = AppTest.from_function(_render).run()
    save_btn = next(b for b in at.button if b.key and b.key.startswith("match_save_"))
    save_btn.click().run()
    assert not at.exception
    assert [r["company"] for r in storage.load_saved()] == ["High"]


def test_save_button_shows_an_error_when_saving_fails_instead_of_crashing(monkeypatch):
    # Regression guard: job_matching.save_to_saved_jobs's OSError (disk
    # full, permissions) used to propagate straight out of this button's
    # on-click handling with no try/except anywhere in the file, crashing
    # the whole page instead of reporting the failure like every other
    # save path here does (see _save_profile_safely).
    _seed()

    def fail_to_save(records):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_saved", fail_to_save)

    at = AppTest.from_function(_render).run()
    save_btn = next(b for b in at.button if b.key and b.key.startswith("match_save_"))
    at = save_btn.click().run()

    assert not at.exception
    assert any("disk full" in e.value for e in at.error)
    assert storage.load_matched()[0]["match_status"] == storage.MATCH_STATUS_NEW


def test_apply_button_moves_match_to_applied_positions():
    _seed()
    at = AppTest.from_function(_render).run()
    apply_btn = next(b for b in at.button if b.key and b.key.startswith("match_apply_"))
    apply_btn.click().run()
    assert not at.exception
    assert [r["company"] for r in storage.load_applied()] == ["High"]


def test_save_button_opens_a_conflict_dialog_even_for_the_same_bucket():
    # "High" is already in Saved Jobs outside the Matching Jobs flow (same
    # bucket as the button just clicked). save_to_saved_jobs still must not
    # decide anything on its own - the dialog always gets the call.
    _seed()
    storage.save_saved([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    at = AppTest.from_function(_render).run()
    save_btn = next(b for b in at.button if b.key and b.key.startswith("match_save_"))
    at = save_btn.click().run()

    assert not at.exception
    assert len(storage.load_saved()) == 1
    assert any("already in" in m.value and "Saved Jobs" in m.value for m in at.markdown)
    assert [r["match_status"] for r in storage.load_matched() if r["company"] == "High"] == [
        storage.MATCH_STATUS_NEW
    ]


def test_save_button_opens_a_conflict_dialog_instead_of_mislabeling_an_applied_match():
    # "High" is already in Applied Positions outside the Matching Jobs
    # flow; clicking "Save job" must not silently relabel it as merely
    # Saved (see job_matching.save_to_saved_jobs) - it should ask.
    _seed()
    storage.save_applied([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    at = AppTest.from_function(_render).run()
    save_btn = next(b for b in at.button if b.key and b.key.startswith("match_save_"))
    at = save_btn.click().run()

    assert not at.exception
    assert storage.load_saved() == []
    assert any("already in" in m.value and "Applied Positions" in m.value for m in at.markdown)
    assert [r["match_status"] for r in storage.load_matched() if r["company"] == "High"] == [
        storage.MATCH_STATUS_NEW
    ]


def test_apply_button_opens_a_conflict_dialog_instead_of_mislabeling_a_saved_match():
    _seed()
    storage.save_saved([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    at = AppTest.from_function(_render).run()
    apply_btn = next(b for b in at.button if b.key and b.key.startswith("match_apply_"))
    at = apply_btn.click().run()

    assert not at.exception
    assert storage.load_applied() == []
    assert any("already in" in m.value and "Saved Jobs" in m.value for m in at.markdown)
    assert [r["match_status"] for r in storage.load_matched() if r["company"] == "High"] == [
        storage.MATCH_STATUS_NEW
    ]


def _render_sync_conflict_dialog():
    # @st.dialog-decorated functions don't reliably stay "open" across a
    # second AppTest rerun the way they persist in a real running app (the
    # triggering button's own one-run "clicked" state is gone by then) -
    # rendering the dialog function directly, unconditionally, every run
    # sidesteps that AppTest limitation and still exercises its own
    # button handlers exactly as the real dialog would.
    from src import matches_view
    record = {"company": "High", "title": "Backend", "link": "https://high.example"}
    matches_view._conflict_dialog(record, "applied", "save")


def _render_force_conflict_dialog():
    from src import matches_view
    record = {"company": "High", "title": "Backend", "link": "https://high.example"}
    matches_view._conflict_dialog(record, "saved", "apply")


def test_conflict_dialog_sync_button_shows_an_error_when_saving_fails(monkeypatch):
    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "match_status": storage.MATCH_STATUS_NEW,
    }])
    storage.save_applied([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    def fail_to_save(records):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_matched", fail_to_save)

    at = AppTest.from_function(_render_sync_conflict_dialog).run()
    sync_btn = next(b for b in at.button if b.key and b.key.startswith("conflict_sync_"))
    at = sync_btn.click().run()

    assert not at.exception
    assert any("disk full" in e.value for e in at.error)


def test_conflict_dialog_force_button_shows_an_error_when_saving_fails(monkeypatch):
    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "match_status": storage.MATCH_STATUS_NEW,
    }])
    storage.save_saved([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    def fail_to_save(records):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_applied", fail_to_save)

    at = AppTest.from_function(_render_force_conflict_dialog).run()
    force_btn = next(b for b in at.button if b.key and b.key.startswith("conflict_force_"))
    at = force_btn.click().run()

    assert not at.exception
    assert any("disk full" in e.value for e in at.error)
    assert storage.load_saved() == [{"company": "High", "title": "Backend", "link": "https://high.example"}]


def test_conflict_dialog_saved_to_applied_force_button_is_labeled_as_a_move():
    # Regression guard: this button used to read "Also add it to Applied
    # Positions", which promised a copy while apply_to_applied_jobs(force=
    # True) actually removes the Saved record - misleading the user about
    # data loss. The label and caption must now say "move".
    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "match_status": storage.MATCH_STATUS_NEW,
    }])
    storage.save_saved([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    at = AppTest.from_function(_render_force_conflict_dialog).run()

    assert not at.exception
    assert any("moves the existing Saved Jobs record" in c.value for c in at.caption)
    force_btn = next(b for b in at.button if b.key and b.key.startswith("conflict_force_"))
    assert force_btn.label == "Move it to Applied Positions"

    at = force_btn.click().run()

    assert not at.exception
    assert storage.load_saved() == []
    assert [r["company"] for r in storage.load_applied()] == ["High"]


def test_same_bucket_conflict_dialog_does_not_offer_to_create_a_duplicate():
    # Regression test: "High" is tagged New in Matching Jobs but a separate
    # Applied record for the same company+title already exists (added some
    # other way) - tracked_elsewhere() reports "applied", and clicking "Add
    # to Applications" (also targeting Applied) used to offer "Also add it
    # to Applied Positions", which would create an actual second Applied
    # record for one real job rather than resolve anything.
    _seed()
    storage.save_applied([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    at = AppTest.from_function(_render).run()
    apply_btn = next(b for b in at.button if b.key and b.key.startswith("match_apply_"))
    at = apply_btn.click().run()

    assert not at.exception
    assert any("already in" in m.value and "Applied Positions" in m.value for m in at.markdown)
    assert not any(b.label == "Also add it to Applied Positions" for b in at.button)
    assert any("would just create a duplicate" in c.value for c in at.caption)
    assert any(b.label.startswith("Keep it in Applied Positions") for b in at.button)
    assert len(storage.load_applied()) == 1


def test_conflict_dialog_never_offers_to_force_save_an_applied_match_back_to_saved():
    # Regression test (Critical): "High" is already in Applied Positions.
    # Clicking "Save job" on the Matching Jobs card used to offer "Also add
    # it to Saved Jobs", which would copy an in-flight application back
    # into Saved Jobs - a backward stage move. That force option must
    # never be shown for this direction, only the label-sync option.
    _seed()
    storage.save_applied([{"company": "High", "title": "Backend", "link": "https://high.example"}])

    at = AppTest.from_function(_render).run()
    save_btn = next(b for b in at.button if b.key and b.key.startswith("match_save_"))
    at = save_btn.click().run()

    assert not at.exception
    assert not any(b.label == "Also add it to Saved Jobs" for b in at.button)
    assert any("would move it backward" in c.value for c in at.caption)
    assert storage.load_saved() == []


def test_dismiss_button_hides_match():
    _seed()
    at = AppTest.from_function(_render).run()
    dismiss = [b for b in at.button if b.key and b.key.startswith("match_dismiss_")]
    dismiss[0].click().run()
    assert not at.exception
    statuses = {r["company"]: r["match_status"] for r in storage.load_matched()}
    assert statuses["High"] == storage.MATCH_STATUS_DISMISSED


def test_google_button_disabled_without_key(monkeypatch):
    monkeypatch.delenv(job_search_client.API_KEY_ENV_VAR, raising=False)
    at = AppTest.from_function(_render).run()
    assert at.button(key="match_search_google_btn").disabled


def test_score_button_shows_an_error_when_saving_fails_instead_of_crashing(monkeypatch):
    # _score()'s except block does its own progress/status_box cleanup
    # before showing the error, unlike the other OSError-wrapped call
    # sites in this file - worth its own test rather than relying on the
    # Save button's test as representative.
    from src import fit_analysis

    storage.save_resume("Backend engineer, Python")
    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": None,
    }])
    monkeypatch.setattr(fit_analysis, "analyze", lambda resume, job, model=None: {"fit_score": 9, "fit_notes": "ok"})

    def fail_to_save(records):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "save_matched", fail_to_save)

    at = AppTest.from_function(_render).run()
    at = at.button(key="match_score_btn").click().run()

    assert not at.exception
    assert any("disk full" in e.value for e in at.error)


def test_score_button_keeps_the_failure_warning_visible_when_another_match_succeeds(monkeypatch):
    # Regression guard: _score() used to call st.rerun() right after
    # drawing its warnings/success message whenever at least one match
    # scored successfully - wiping both before the user could read them.
    # Here "Fails" errors out and "High" succeeds, so this only catches
    # the bug if the warning survives alongside the success message.
    from src import fit_analysis, ollama_client

    storage.save_resume("Backend engineer, Python")
    storage.save_matched([
        {"company": "Fails", "title": "Backend", "link": "https://fails.example",
         "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": None},
        {"company": "High", "title": "Backend", "link": "https://high.example",
         "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": None},
    ])

    def fake_analyze(resume, job, model=None):
        if job["company"] == "Fails":
            raise ollama_client.OllamaError("model unreachable")
        return {"fit_score": 9, "fit_notes": "ok"}

    monkeypatch.setattr(fit_analysis, "analyze", fake_analyze)

    at = AppTest.from_function(_render).run()
    at = at.button(key="match_score_btn").click().run()

    assert not at.exception
    assert any("model unreachable" in w.value for w in at.warning)
    assert any("Scored 1 of 2 match(es)" in s.value for s in at.success)
    # Also confirms render() picks up the freshly-written score without a
    # st.rerun(): if the match list were still working off its pre-score
    # snapshot, "High" would still show "Not scored" instead of a score
    # button here ("Fails" stays unscored, so it's the only such button).
    score_button = next(b for b in at.button if b.key and b.key.startswith("match_score_open_"))
    assert score_button.label == "9/10"


def test_saving_profile_persists_lists():
    at = AppTest.from_function(_render).run()
    at.text_input(key="match_titles").set_value("Backend Engineer, AI Infrastructure Engineer")
    at.multiselect(key="match_companies").set_value(["Acme", "Globex"])
    at.text_input(key="match_location").set_value("Tel Aviv, Israel")
    at.text_input(key="match_excludes").set_value("frontend")
    at.button[[b.label for b in at.button].index("Save search settings")].click().run()
    assert not at.exception
    profile = storage.load_match_profile()
    assert profile["titles"] == ["Backend Engineer", "AI Infrastructure Engineer"]
    assert profile["companies"] == ["Acme", "Globex"]
    assert profile["location"] == "Tel Aviv, Israel"
    assert profile["exclude_keywords"] == ["frontend"]


def test_companies_persist_after_reload():
    storage.save_match_profile({**storage.DEFAULT_MATCH_PROFILE, "companies": ["Acme", "Globex"]})
    at = AppTest.from_function(_render).run()
    assert at.multiselect(key="match_companies").value == ["Acme", "Globex"]


def test_removing_a_company_chip_drops_its_stored_careers_url_on_save():
    storage.save_match_profile({
        **storage.DEFAULT_MATCH_PROFILE, "companies": ["Acme", "Globex"],
        "company_careers_urls": {"Acme": "https://acme.example/careers"},
    })
    at = AppTest.from_function(_render).run()
    at.multiselect(key="match_companies").set_value(["Globex"])
    at.button[[b.label for b in at.button].index("Save search settings")].click().run()

    assert not at.exception
    assert storage.load_match_profile()["company_careers_urls"] == {}


def test_keeping_a_company_chip_preserves_its_stored_careers_url_on_save():
    storage.save_match_profile({
        **storage.DEFAULT_MATCH_PROFILE, "companies": ["Acme", "Globex"],
        "company_careers_urls": {"Acme": "https://acme.example/careers"},
    })
    at = AppTest.from_function(_render).run()
    at.multiselect(key="match_companies").set_value(["Acme", "Globex", "Initech"])
    at.button[[b.label for b in at.button].index("Save search settings")].click().run()

    assert not at.exception
    assert storage.load_match_profile()["company_careers_urls"] == {"Acme": "https://acme.example/careers"}


def test_saving_profile_persists_experience_bounds():
    at = AppTest.from_function(_render).run()
    at.number_input(key="match_min_years").set_value(3)
    at.number_input(key="match_max_years").set_value(6)
    at.button[[b.label for b in at.button].index("Save search settings")].click().run()

    assert not at.exception
    profile = storage.load_match_profile()
    assert profile["min_experience_years"] == 3
    assert profile["max_experience_years"] == 6


def test_experience_bounds_persist_after_reload():
    storage.save_match_profile(
        {**storage.DEFAULT_MATCH_PROFILE, "min_experience_years": 3, "max_experience_years": 6}
    )
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert at.number_input(key="match_min_years").value == 3
    assert at.number_input(key="match_max_years").value == 6


def test_saving_profile_rejects_min_greater_than_max():
    at = AppTest.from_function(_render).run()
    at.number_input(key="match_min_years").set_value(6)
    at.number_input(key="match_max_years").set_value(3)
    at = at.button[[b.label for b in at.button].index("Save search settings")].click().run()

    assert not at.exception
    assert any("Min years must be" in e.value for e in at.error)
    # The invalid combination must never be persisted.
    profile = storage.load_match_profile()
    assert profile["min_experience_years"] is None
    assert profile["max_experience_years"] is None


def test_saving_profile_with_untouched_experience_fields_means_no_limit():
    # AppTest's NumberInput.set_value(None) can't simulate clearing an
    # already-populated field back to blank (a harness limitation, not an
    # app one) - this instead confirms the natural blank-by-default path:
    # submitting the form without ever touching the experience fields saves
    # no limit, same as before this feature existed.
    at = AppTest.from_function(_render).run()
    assert at.number_input(key="match_min_years").value is None
    assert at.number_input(key="match_max_years").value is None

    at.text_input(key="match_titles").set_value("Backend Engineer")
    at.button[[b.label for b in at.button].index("Save search settings")].click().run()

    assert not at.exception
    profile = storage.load_match_profile()
    assert profile["min_experience_years"] is None
    assert profile["max_experience_years"] is None


def test_saving_profile_persists_min_fit_score():
    at = AppTest.from_function(_render).run()
    at.number_input(key="match_min_fit_score").set_value(6)
    at.button[[b.label for b in at.button].index("Save filtering settings")].click().run()

    assert not at.exception
    assert storage.load_match_profile()["min_fit_score"] == 6


def test_min_fit_score_persists_after_reload():
    storage.save_match_profile({**storage.DEFAULT_MATCH_PROFILE, "min_fit_score": 6})
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert at.number_input(key="match_min_fit_score").value == 6


def test_profile_min_fit_score_sets_the_toolbar_filter_default_and_hides_low_scores():
    # min_fit_score only ever pre-fills the toolbar's own "Min fit" number
    # input (session-only, like status/source) - it never touches what
    # add_candidates() collects, so this is the one place it should have
    # any visible effect: the match list itself.
    storage.save_match_profile({**storage.DEFAULT_MATCH_PROFILE, "min_fit_score": 6})
    _seed()
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert at.number_input(key="matches_min_fit").value == 6
    markdown = [m.value for m in at.markdown if "font-weight:700" in m.value]
    assert len(markdown) == 1 and "High" in markdown[0]


def test_min_fit_score_unset_does_not_filter_the_toolbar_by_default():
    _seed()
    at = AppTest.from_function(_render).run()
    assert not at.exception
    assert at.number_input(key="matches_min_fit").value == 0
    markdown = [m.value for m in at.markdown if "font-weight:700" in m.value]
    assert len(markdown) == 2


def test_min_fit_filter_does_not_hide_an_unscored_match():
    # Regression test: the filter used to drop any match whose fit_score
    # was None/"" the moment a threshold was active - contradicting its own
    # documented behavior ("hides already-scored matches below this
    # score"). An unscored match (Ollama down, no resume yet) should stay
    # visible, not disappear.
    storage.save_matched([
        {"company": "Scored", "title": "Backend", "link": "https://scored.example",
         "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 2},
        {"company": "Unscored", "title": "Backend", "link": "https://unscored.example",
         "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": None},
    ])
    at = AppTest.from_function(_render).run()
    at.number_input(key="matches_min_fit").set_value(6)
    at = at.run()

    assert not at.exception
    markdown = [m.value for m in at.markdown if "font-weight:700" in m.value]
    assert len(markdown) == 1 and "Unscored" in markdown[0]


def test_min_fit_filter_does_not_crash_on_a_non_numeric_stored_score():
    storage.save_matched([
        {"company": "Weird", "title": "Backend", "link": "https://weird.example",
         "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": "8/10"},
    ])
    at = AppTest.from_function(_render).run()
    at.number_input(key="matches_min_fit").set_value(6)
    at = at.run()

    assert not at.exception
    markdown = [m.value for m in at.markdown if "font-weight:700" in m.value]
    assert len(markdown) == 1 and "Weird" in markdown[0]


def test_card_escapes_html_in_scraped_fields():
    storage.save_matched([
        {"company": "<b>Acme</b> & Co", "title": "<script>alert(1)</script>",
         "link": "https://acme.example", "source": storage.MATCH_SOURCE_LINKEDIN,
         "match_status": storage.MATCH_STATUS_NEW},
    ])
    at = AppTest.from_function(_render).run()
    assert not at.exception
    html_blob = "\n".join(m.value for m in at.markdown)
    assert "<script>alert(1)</script>" not in html_blob
    assert "<b>Acme</b> & Co" not in html_blob
    assert "&lt;script&gt;" in html_blob
    assert "&lt;b&gt;Acme&lt;/b&gt; &amp; Co" in html_blob


def test_compute_embedding_fit_scores_button_disabled_when_nothing_is_missing():
    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 9,
        "embedding_fit_score": 6.5,
    }])
    at = AppTest.from_function(_render).run()
    assert not at.exception
    button = next(b for b in at.button if b.key == "match_score_embedding_btn")
    assert button.disabled
    assert button.label == "Compute embedding fit scores (0)"


def test_compute_embedding_fit_scores_button_backfills_a_match_missing_only_that_score(monkeypatch):
    from src import embedding_fit_score, fit_analysis

    storage.save_matched([{
        "company": "High", "title": "Backend", "link": "https://high.example",
        "source": storage.MATCH_SOURCE_LINKEDIN, "match_status": storage.MATCH_STATUS_NEW, "fit_score": 9,
    }])

    def fail_if_called(resume, job, model=None):
        raise AssertionError("must not re-run the LLM fit analysis")

    monkeypatch.setattr(fit_analysis, "analyze", fail_if_called)
    monkeypatch.setattr(
        embedding_fit_score, "compute", lambda record, **kw: {"score": 6.5, "similar_count": 2, "error": ""}
    )

    at = AppTest.from_function(_render).run()
    button = next(b for b in at.button if b.key == "match_score_embedding_btn")
    assert button.label == "Compute embedding fit scores (1)"
    at = button.click().run()

    assert not at.exception
    assert any("Computed embedding fit score for 1 of 1 match(es)" in s.value for s in at.success)
    record = storage.load_matched()[0]
    assert record["embedding_fit_score"] == 6.5
    assert record["fit_score"] == 9
