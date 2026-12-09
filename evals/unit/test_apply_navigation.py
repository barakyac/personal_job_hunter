from streamlit.testing.v1 import AppTest

from src import storage


def _render():
    from src import matches_view

    matches_view.render()


def _seed_one(description=""):
    storage.save_matched(
        [
            {
                "company": "High",
                "title": "Backend",
                "link": "https://high.example",
                "source": storage.MATCH_SOURCE_LINKEDIN,
                "match_status": storage.MATCH_STATUS_NEW,
                "fit_score": 9,
                "description": description,
            }
        ]
    )


def test_apply_button_switches_to_the_apply_tab_and_loads_the_job_description():
    from src import apply_view, layout

    _seed_one(description="Looking for a senior backend engineer.")
    at = AppTest.from_function(_render).run()

    goto_btn = next(b for b in at.button if b.key and b.key.startswith("goto_apply_"))
    at = goto_btn.click().run()

    assert not at.exception
    assert at.session_state[layout.CURRENT_PAGE_KEY] == "Apply"
    assert at.session_state[apply_view.JOB_DESCRIPTION_KEY] == "Looking for a senior backend engineer."


def test_apply_button_shown_even_without_a_description():
    # "all positions" means every card gets the button, including ones
    # scraped without a description - it should still jump to the Apply
    # tab, just with an empty job description there instead of crashing.
    from src import apply_view, layout

    _seed_one(description="")
    at = AppTest.from_function(_render).run()

    goto_btn = next(b for b in at.button if b.key and b.key.startswith("goto_apply_"))
    at = goto_btn.click().run()

    assert not at.exception
    assert at.session_state[layout.CURRENT_PAGE_KEY] == "Apply"
    assert at.session_state[apply_view.JOB_DESCRIPTION_KEY] == ""


def test_apply_button_shown_regardless_of_match_status():
    storage.save_matched(
        [
            {
                "company": "Done",
                "title": "Backend",
                "link": "https://done.example",
                "source": storage.MATCH_SOURCE_LINKEDIN,
                "match_status": storage.MATCH_STATUS_APPLIED,
            }
        ]
    )
    at = AppTest.from_function(_render).run()
    at.segmented_control(key="matches_status_filter").set_value(storage.MATCH_STATUS_APPLIED).run()
    at = at.run()

    assert not at.exception
    assert any(b.key and b.key.startswith("goto_apply_") for b in at.button)
