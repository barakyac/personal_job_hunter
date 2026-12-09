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


def test_system_prompt_requires_editing_in_place_not_rewriting():
    # Regression guard: the assistant used to be told only to "reply with
    # the complete revised resume text," with nothing stopping it from
    # rephrasing/rewriting the whole document from scratch instead of
    # editing the existing copy - which buries the real changes in noise
    # once "Differences from original" diffs it against the saved resume.
    from src import apply_view

    prompt = apply_view.SYSTEM_PROMPT_TEMPLATE.format(context="")

    assert "edit that exact copy in place" in prompt
    assert "not a new one" in prompt


def test_system_prompt_asks_about_job_requirement_gaps_one_at_a_time():
    # Regression guard: the assistant used to be free to dump every
    # unconfirmed job requirement into one message (or skip asking and just
    # propose a rewrite). It must instead surface gaps one short, closed-ended
    # question at a time, since the user is the one who has to defend these
    # claims in an interview.
    from src import apply_view

    prompt = apply_view.SYSTEM_PROMPT_TEMPLATE.format(context="")

    assert "ask about them one at a time" in prompt
    assert "```resume" in prompt
    assert "**What changed**" in prompt
    assert "**Not on the CV**" in prompt


def test_apply_latest_reply_extracts_only_the_fenced_resume_block():
    # The assistant's reply can carry a "What changed"/"Not on the CV"
    # write-up around the ```resume fence - only the fenced resume itself
    # must land in the working draft, not the surrounding commentary.
    from src import apply_view

    reply = (
        "Here you go.\n\n"
        "```resume\n"
        "Tailored resume text.\n"
        "```\n\n"
        "**What changed**\n- Added X.\n\n**Not on the CV**\n- Y, not confirmed."
    )
    assert apply_view._extract_resume(reply) == "Tailored resume text."


def test_apply_latest_reply_falls_back_to_the_whole_reply_without_a_fence():
    from src import apply_view

    assert apply_view._extract_resume("Just the resume text, no fence.") == "Just the resume text, no fence."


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


def test_applying_latest_reply_updates_the_differences_tab_immediately(monkeypatch):
    # Regression guard: the diff must reflect the new draft right away when
    # "Apply latest reply to working resume" is clicked while already on the
    # "Differences from original" tab - not just on the "Resume" tab, and not
    # only after switching away and back.
    storage.save_resume("Experienced backend engineer.")
    monkeypatch.setattr(
        ollama_client, "chat", lambda messages, model=ollama_client.DEFAULT_MODEL, timeout=300: "Revised resume text."
    )

    at = AppTest.from_function(_render_apply).run()
    at.segmented_control(key="apply_left_view").set_value("Differences from original").run()
    at = at.chat_input[0].set_value("Rewrite it for me").run()
    assert any("No changes from your saved resume yet." in c.value for c in at.caption)

    at = at.button(key="apply_assistant_apply_btn").click().run()

    assert not at.exception
    diff_text = "\n".join(c.value for c in at.code)
    assert "-Experienced backend engineer." in diff_text
    assert "+Revised resume text." in diff_text
    assert not any("No changes from your saved resume yet." in c.value for c in at.caption)


def test_applying_a_reply_with_changelog_only_puts_the_fenced_resume_in_the_draft(monkeypatch):
    # End-to-end version of test_apply_latest_reply_extracts_only_the_fenced_resume_block:
    # a real reply in the new ```resume + "What changed"/"Not on the CV" format must still
    # leave only the resume text in the working draft, with the commentary visible in the
    # chat history but never applied to it.
    storage.save_resume("Experienced backend engineer.")
    reply = (
        "```resume\nExperienced backend engineer. Built things with Kubernetes.\n```\n\n"
        "**What changed**\n- Added Kubernetes, from your STAR story.\n\n"
        "**Not on the CV**\n- RAG, not confirmed hands-on."
    )
    monkeypatch.setattr(ollama_client, "chat", lambda messages, model=ollama_client.DEFAULT_MODEL, timeout=300: reply)

    at = AppTest.from_function(_render_apply).run()
    at = at.chat_input[0].set_value("Tailor it for this job").run()
    assert any("Not on the CV" in m.value for m in at.markdown)

    at = at.button(key="apply_assistant_apply_btn").click().run()

    assert not at.exception
    assert at.text_area(key="apply_resume_draft").value == "Experienced backend engineer. Built things with Kubernetes."


def test_no_apply_button_before_any_assistant_reply():
    at = AppTest.from_function(_render_apply).run()

    assert not any(b.key == "apply_assistant_apply_btn" for b in at.button)


def test_restart_button_disabled_with_no_conversation():
    at = AppTest.from_function(_render_apply).run()

    assert at.button(key="apply_assistant_restart_btn").disabled


def test_restart_button_clears_the_conversation_without_touching_the_draft(monkeypatch):
    storage.save_resume("Experienced backend engineer.")
    monkeypatch.setattr(
        ollama_client, "chat", lambda messages, model=ollama_client.DEFAULT_MODEL, timeout=300: "Revised resume text."
    )

    at = AppTest.from_function(_render_apply).run()
    at.chat_input[0].set_value("Rewrite it for me").run()
    at = at.button(key="apply_assistant_apply_btn").click().run()
    draft_after_apply = at.text_area(key="apply_resume_draft").value

    assert not at.button(key="apply_assistant_restart_btn").disabled

    at = at.button(key="apply_assistant_restart_btn").click().run()

    assert not at.exception
    assert at.session_state["apply_assistant_messages"] == []
    assert any("Ask how to improve the working resume before applying." in c.value for c in at.caption)
    # Restarting the chat must not revert edits already applied to the draft.
    assert at.text_area(key="apply_resume_draft").value == draft_after_apply
    assert at.button(key="apply_assistant_restart_btn").disabled


def test_ollama_error_is_shown_instead_of_crashing(monkeypatch):
    def raising_chat(messages, model=ollama_client.DEFAULT_MODEL, timeout=300):
        raise ollama_client.OllamaError("Could not reach Ollama at http://localhost:11434/api/chat")

    monkeypatch.setattr(ollama_client, "chat", raising_chat)

    at = AppTest.from_function(_render_apply).run()
    at.chat_input[0].set_value("Hello").run()

    assert not at.exception
    assert any("Could not reach Ollama" in m.value for m in at.markdown)
