from streamlit.testing.v1 import AppTest

from src import storage


def _render_applications():
    from src import applications_view

    applications_view.render()


def test_renders_board_by_default_with_no_applications():
    at = AppTest.from_function(_render_applications).run()

    assert not at.exception
    assert any("Applications" in m.value for m in at.markdown)
    assert any("No applied positions yet" in i.value for i in at.info)


def test_add_application_button_opens_dialog_without_creating_anything():
    at = AppTest.from_function(_render_applications).run()
    at.button(key="add_application_btn").click().run()

    assert not at.exception
    assert storage.load_applied() == []
    assert at.text_input(key="add_app_company") is not None
    assert at.button(key="confirm_add_application_btn") is not None


def test_create_application_writes_the_record():
    # The dialog's own click-to-save round trip can't be driven through
    # AppTest (same documented limitation as board_view's call-notes
    # dialog), so the write path is tested as the plain function it is.
    from datetime import date

    from src import applications_view

    applications_view._create_application("Acme", "Backend", "", "Remote", date(2026, 1, 2), "Applied")

    applied = storage.load_applied()
    assert len(applied) == 1
    assert applied[0]["company"] == "Acme"
    assert applied[0]["status"] == "Applied"
    assert applied[0]["date_applied"] == "2026-01-02"


def test_selecting_headhunter_source_bumps_the_stage_default_to_first_call():
    at = AppTest.from_function(_render_applications).run()
    at.button(key="add_application_btn").click().run()

    assert at.selectbox(key="add_app_status").value == "Applied"

    at.selectbox(key="add_app_source").select(storage.APPLICATION_SOURCE_HEADHUNTER).run()

    assert at.selectbox(key="add_app_status").value == "First Call"


def test_a_manually_chosen_stage_is_not_overridden_by_picking_headhunter():
    at = AppTest.from_function(_render_applications).run()
    at.button(key="add_application_btn").click().run()

    at.selectbox(key="add_app_status").select("Interview").run()
    at.selectbox(key="add_app_source").select(storage.APPLICATION_SOURCE_HEADHUNTER).run()

    assert at.selectbox(key="add_app_status").value == "Interview"


def test_reopening_add_application_dialog_resets_a_stale_touched_flag():
    # Regression: add_app_status_touched only used to clear after a
    # successful add - a dialog opened, Stage touched, then dismissed
    # without adding left it set, so Headhunter's auto-bump silently
    # stopped firing on every later open until an application was finally
    # added.
    at = AppTest.from_function(_render_applications).run()
    at.session_state["add_app_status_touched"] = True

    at.button(key="add_application_btn").click().run()
    at.selectbox(key="add_app_source").select(storage.APPLICATION_SOURCE_HEADHUNTER).run()

    assert not at.exception
    assert at.selectbox(key="add_app_status").value == "First Call"


def test_create_application_accepts_a_headhunter_lead_with_no_company():
    from datetime import date

    from src import applications_view, storage

    result = applications_view._create_application(
        "", "Backend", "", "", date(2026, 1, 2), "Applied", storage.APPLICATION_SOURCE_HEADHUNTER, "Jane Doe"
    )

    assert result["added"] is True
    applied = storage.load_applied()
    assert applied[0]["company"] == ""
    assert applied[0]["recruiter"] == "Jane Doe"


def test_create_application_skips_a_duplicate_already_saved_without_duplicating():
    storage.save_saved([{"company": "Acme", "title": "Backend", "link": "https://acme.example/1"}])

    from datetime import date

    from src import applications_view

    result = applications_view._create_application(
        "Acme", "Backend", "https://acme.example/1", "Remote", date(2026, 1, 2), "Applied"
    )

    assert result == {"added": False, "reason": "already_tracked", "already_tracked_in": "saved"}
    assert storage.load_applied() == []


def test_already_tracked_warning_points_to_mark_applied_for_a_saved_duplicate():
    # Regression guard: logging an application for a job already in Saved
    # Jobs used to just say "already tracked" with no way forward - this
    # case now points at the actual next step instead of a dead end.
    from src import applications_view

    message = applications_view._already_tracked_warning("Acme", {"already_tracked_in": "saved"})

    assert "Saved Jobs" in message
    assert "Mark applied" in message


def test_already_tracked_warning_names_the_bucket_for_an_applied_duplicate():
    from src import applications_view

    message = applications_view._already_tracked_warning("Acme", {"already_tracked_in": "applied"})

    assert "Applied Positions" in message
    assert "Mark applied" not in message


def test_table_view_shows_the_bulk_editor():
    storage.save_applied([{"company": "Acme", "title": "Backend", "status": "Applied"}])

    at = AppTest.from_function(_render_applications).run()
    at = at.segmented_control(key="applications_view_mode").set_value("Table").run()

    assert not at.exception
    assert any(b.key == "save_applied_btn" for b in at.button)


def test_completed_tab_shows_outcome_filters_with_counts():
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Offer"},
            {"company": "Globex", "title": "Frontend", "status": "Rejected", "rejected_from_stage": "Interview"},
            {"company": "Initech", "title": "SRE", "status": "Applied"},
        ]
    )

    at = AppTest.from_function(_render_applications).run()
    at = at.segmented_control(key="applications_status_tab").set_value("Completed").run()

    assert not at.exception
    assert any("All (2)" in c.value and "Offers (1)" in c.value for c in at.caption)
    assert any("Acme" in m.value for m in at.markdown)
    assert any("Globex" in m.value for m in at.markdown)
    assert not any("Initech" in m.value for m in at.markdown)
    assert any("From: Interview" in c.value for c in at.caption)


def test_completed_tab_shows_a_headhunter_lead_with_no_company():
    storage.save_applied(
        [
            {
                "title": "Backend",
                "status": "Rejected",
                "source": storage.APPLICATION_SOURCE_HEADHUNTER,
                "recruiter": "Jane Doe",
            }
        ]
    )

    at = AppTest.from_function(_render_applications).run()
    at = at.segmented_control(key="applications_status_tab").set_value("Completed").run()

    assert not at.exception
    assert any("Headhunter lead via Jane Doe" in m.value for m in at.markdown)


def test_completed_tab_offers_filter_narrows_the_list():
    storage.save_applied(
        [
            {"company": "Acme", "title": "Backend", "status": "Offer"},
            {"company": "Globex", "title": "Frontend", "status": "Rejected"},
        ]
    )

    at = AppTest.from_function(_render_applications).run()
    at = at.segmented_control(key="applications_status_tab").set_value("Completed").run()
    at = at.segmented_control(key="completed_outcome_filter").set_value("Offers").run()

    assert not at.exception
    assert any("Acme" in m.value for m in at.markdown)
    assert not any("Globex" in m.value for m in at.markdown)
