from streamlit.testing.v1 import AppTest

from src import job_extract, ollama_client, storage


def _render_apply():
    from src import apply_view

    apply_view.render()


def test_renders_without_error():
    at = AppTest.from_function(_render_apply).run()

    assert not at.exception
    assert any("Apply" in m.value for m in at.markdown)
    assert at.chat_input


def test_build_context_includes_draft_resume():
    from src import apply_view

    storage.save_resume("Experienced backend engineer.")

    assert "Experienced backend engineer." in apply_view._build_context()


def test_system_prompt_forbids_inventing_unsupported_content():
    from src import apply_view

    prompt = apply_view.SYSTEM_PROMPT_TEMPLATE.format(context="")

    assert "never invent or infer anything" in prompt
    assert "ask the user for it first" in prompt


def test_sending_a_message_includes_job_description_in_context(monkeypatch):
    storage.save_resume("Experienced backend engineer.")
    captured = {}

    def fake_chat(messages, model=ollama_client.DEFAULT_MODEL, timeout=300):
        captured["messages"] = messages
        return "Suggestion."

    monkeypatch.setattr(ollama_client, "chat", fake_chat)

    at = AppTest.from_function(_render_apply).run()
    at.segmented_control(key="apply_left_view").set_value("Job description").run()
    at.text_area(key="apply_job_description").set_value("Looking for a senior backend engineer.").run()
    at.chat_input[0].set_value("Tailor my resume to this job.").run()

    assert not at.exception
    assert "Looking for a senior backend engineer." in captured["messages"][0]["content"]


def test_default_view_shows_resume_editor():
    at = AppTest.from_function(_render_apply).run()

    assert not at.exception
    assert any(t.key == "apply_resume_draft" for t in at.text_area)
    assert not any(t.key == "apply_job_description" for t in at.text_area)


def test_switching_to_job_description_view_shows_its_editor():
    at = AppTest.from_function(_render_apply).run()
    at.segmented_control(key="apply_left_view").set_value("Job description").run()

    assert not at.exception
    assert any(t.key == "apply_job_description" for t in at.text_area)
    assert not any(t.key == "apply_resume_draft" for t in at.text_area)


def test_diff_view_shows_no_changes_when_draft_matches_saved_resume():
    storage.save_resume("Experienced backend engineer.")

    at = AppTest.from_function(_render_apply).run()
    at.segmented_control(key="apply_left_view").set_value("Differences from original").run()

    assert not at.exception
    assert any("No changes from your saved resume yet." in c.value for c in at.caption)


def test_diff_view_shows_unified_diff_after_editing_draft():
    storage.save_resume("Experienced backend engineer.")

    at = AppTest.from_function(_render_apply).run()
    at.text_area(key="apply_resume_draft").set_value("Tailored draft for this job.").run()
    at = at.segmented_control(key="apply_left_view").set_value("Differences from original").run()

    assert not at.exception
    diff_text = "\n".join(c.value for c in at.code)
    assert "-Experienced backend engineer." in diff_text
    assert "+Tailored draft for this job." in diff_text


def test_resume_panel_starts_from_saved_resume_but_is_editable():
    storage.save_resume("Experienced backend engineer.")

    at = AppTest.from_function(_render_apply).run()

    assert not at.exception
    assert at.text_area(key="apply_resume_draft").value == "Experienced backend engineer."


def test_editing_the_draft_does_not_touch_the_saved_resume():
    storage.save_resume("Experienced backend engineer.")

    at = AppTest.from_function(_render_apply).run()
    at.text_area(key="apply_resume_draft").set_value("Tailored draft for this job.").run()

    assert not at.exception
    assert at.session_state["apply_resume_draft"] == "Tailored draft for this job."
    assert storage.load_resume() == "Experienced backend engineer."


def test_reset_button_reloads_saved_resume_into_draft():
    storage.save_resume("Experienced backend engineer.")

    at = AppTest.from_function(_render_apply).run()
    at.text_area(key="apply_resume_draft").set_value("Tailored draft for this job.").run()
    at.button(key="apply_resume_reset").click().run()

    assert not at.exception
    assert at.text_area(key="apply_resume_draft").value == "Experienced backend engineer."


def test_sending_a_message_calls_ollama_and_sends_draft_resume_as_context(monkeypatch):
    storage.save_resume("Experienced backend engineer.")
    captured = {}

    def fake_chat(messages, model=ollama_client.DEFAULT_MODEL, timeout=300):
        captured["messages"] = messages
        captured["model"] = model
        return "Add a projects section highlighting your recent work."

    monkeypatch.setattr(ollama_client, "chat", fake_chat)

    at = AppTest.from_function(_render_apply).run()
    at.text_area(key="apply_resume_draft").set_value("Tailored draft for this job.").run()
    at.chat_input[0].set_value("How should I update my resume?").run()

    assert not at.exception
    assert any("How should I update my resume?" in m.value for m in at.markdown)
    assert any("Add a projects section highlighting your recent work." in m.value for m in at.markdown)
    assert captured["messages"][0]["role"] == "system"
    assert "Tailored draft for this job." in captured["messages"][0]["content"]
    # The assistant only ever sees the tab-local draft, not the saved resume.
    assert storage.load_resume() == "Experienced backend engineer."
    # Runs on the fast/4b tier, not the default 9b model.
    assert captured["model"] == job_extract.DEFAULT_MODEL
    assert captured["model"] != ollama_client.DEFAULT_MODEL


def test_apply_latest_reply_button_updates_draft_without_touching_saved_resume(monkeypatch):
    storage.save_resume("Experienced backend engineer.")
    monkeypatch.setattr(
        ollama_client, "chat", lambda messages, model=ollama_client.DEFAULT_MODEL, timeout=300: "Revised resume text."
    )

    at = AppTest.from_function(_render_apply).run()
    at.chat_input[0].set_value("Rewrite it for me").run()
    at.button(key="apply_assistant_apply_btn").click().run()

    assert not at.exception
    assert at.text_area(key="apply_resume_draft").value == "Revised resume text."
    assert storage.load_resume() == "Experienced backend engineer."


def test_no_apply_button_before_any_assistant_reply():
    at = AppTest.from_function(_render_apply).run()

    assert not any(b.key == "apply_assistant_apply_btn" for b in at.button)


def test_ollama_error_is_shown_instead_of_crashing(monkeypatch):
    def raising_chat(messages, model=ollama_client.DEFAULT_MODEL, timeout=300):
        raise ollama_client.OllamaError("Could not reach Ollama at http://localhost:11434/api/chat")

    monkeypatch.setattr(ollama_client, "chat", raising_chat)

    at = AppTest.from_function(_render_apply).run()
    at.chat_input[0].set_value("Hello").run()

    assert not at.exception
    assert any("Could not reach Ollama" in m.value for m in at.markdown)
