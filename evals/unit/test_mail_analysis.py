from src import mail_analysis, ollama_client, storage

MESSAGES = [
    {
        "subject": "Update on your application",
        "sender": "Acme HR <hr@acme.example>",
        "date": "Mon, 1 Jan 2026 10:00:00 +0000",
        "snippet": "Unfortunately we will not be moving forward with your application.",
    }
]


def test_build_prompt_includes_company_and_messages():
    prompt = mail_analysis.build_prompt("Acme", MESSAGES)
    assert "Acme" in prompt
    assert "Update on your application" in prompt
    assert "hr@acme.example" in prompt
    assert all(status in prompt for status in storage.STATUS_OPTIONS)


def test_build_prompt_does_not_leak_current_status():
    """The model is deliberately kept out of the current-vs-implied status
    comparison (see analyze_company_mail) - the prompt must not even
    mention a current status, only ask what the emails show."""
    prompt = mail_analysis.build_prompt("Acme", MESSAGES)
    assert "current status" not in prompt.lower()
    assert '"stages"' in prompt


def test_analyze_company_mail_returns_none_when_no_messages():
    result = mail_analysis.analyze_company_mail("Acme", "Applied", [])
    assert result == {"action": "none", "new_status": "", "reason": ""}


def test_analyze_company_mail_flags_a_stage_different_from_current(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": [{"status": "Rejected", "reason": "Clear rejection email."}]}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["action"] == "update_status"
    assert result["new_status"] == "Rejected"
    assert result["reason"] == "Clear rejection email."
    assert result["candidates"] == [{"new_status": "Rejected", "reason": "Clear rejection email."}]


def test_analyze_company_mail_rejects_unknown_status(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": [{"status": "Ghosted", "reason": "made up status"}]}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["action"] == "none"
    assert result["new_status"] == ""


def test_analyze_company_mail_treats_same_status_as_no_change(monkeypatch):
    """Regression guard for the original bug: the model used to be asked
    to compare against current_status itself and often got this exact case
    wrong (e.g. explaining a rejection in "reason" but still returning
    action: "none" for an *actual* change). Now the model only reports what
    it sees, and the current-vs-implied comparison is plain Python, so this
    "already there" case is trivially correct and the "different" case
    (tested above) can no longer silently fail the same way."""

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": [{"status": "Applied", "reason": "nothing new"}]}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["action"] == "none"
    assert result["new_status"] == ""


def test_analyze_company_mail_passes_through_no_signal(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": []}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result == {"action": "none", "new_status": "", "reason": ""}


def test_analyze_company_mail_accepts_case_insensitive_status(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": [{"status": "rejected", "reason": "lowercase from the model"}]}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["action"] == "update_status"
    assert result["new_status"] == "Rejected"


def test_analyze_company_mail_handles_non_dict_response(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return ["unexpected", "list"]

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result == {"action": "none", "new_status": "", "reason": ""}


def test_analyze_company_mail_handles_stages_not_a_list(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": "First Call"}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result == {"action": "none", "new_status": "", "reason": ""}


def test_analyze_company_mail_defaults_missing_reason_to_empty_string(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": [{"status": "First Call"}]}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["reason"] == ""


def test_analyze_company_mail_forwards_model_argument(monkeypatch):
    captured = {}

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        captured["model"] = model
        return {"stages": []}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES, model="custom-model")

    assert captured["model"] == "custom-model"


def test_build_prompt_defines_first_call_as_covering_screening_interviews():
    """Regression guard: the model previously read a 'screening interview'
    email as First Call -> Interview, when a screening call/interview *is*
    this app's First Call stage. The prompt must say so explicitly."""
    prompt = mail_analysis.build_prompt("Acme", MESSAGES)
    first_call_line = next(line for line in prompt.splitlines() if line.startswith("- First Call:"))
    assert "screening" in first_call_line.lower()


def test_build_prompt_includes_a_definition_for_every_status():
    prompt = mail_analysis.build_prompt("Acme", MESSAGES)
    for status in storage.STATUS_OPTIONS:
        assert f"- {status}:" in prompt


REJECTION_MESSAGE = {
    "subject": "Thank you for applying for the Backend Engineer position at PAPAYA",
    "sender": "PAPAYA <no-reply@careers.papayagaming.com>",
    "date": "Tue, 20 Oct 2026 10:02:03 +0000",
    "snippet": "After reviewing your experience and qualifications, we decided to move forward with other candidates.",
    "looks_like_rejection": True,
}


def test_analyze_company_mail_catches_rejection_via_keyword_heuristic_without_calling_ollama(monkeypatch):
    """The model was demonstrably unreliable at catching rejections once
    "think" was disabled for speed (see analyze_company_mail's docstring) -
    this case must be decided by the keyword heuristic alone, never Ollama."""

    def fail_if_called(system, user, model=ollama_client.DEFAULT_MODEL):
        raise AssertionError("Ollama should not be called when a rejection is keyword-flagged")

    monkeypatch.setattr(ollama_client, "chat_json", fail_if_called)

    result = mail_analysis.analyze_company_mail("PAPAYA", "Applied", [REJECTION_MESSAGE])

    assert result["action"] == "update_status"
    assert result["new_status"] == "Rejected"
    assert "PAPAYA" in result["reason"]
    assert result["candidates"] == [{"new_status": "Rejected", "reason": result["reason"]}]


def test_analyze_company_mail_ignores_a_rejection_from_before_this_application(monkeypatch):
    """Regression for a live case: a company name matches by subject alone
    (see gmail_client.build_company_query), with no per-round scoping, so a
    rejection email from an earlier, unrelated application to the same
    company can still turn up in `messages`. Passing this application's own
    applied_on date must drop that old message before the rejection
    shortcut ever sees it."""

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": []}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    old_rejection = {**REJECTION_MESSAGE, "date": "Wed, 29 Jan 2025 10:21:06 +0000"}
    result = mail_analysis.analyze_company_mail("PAPAYA", "Applied", [old_rejection], applied_on="2026-11-30")

    assert result["action"] == "none"


def test_analyze_company_mail_still_catches_a_rejection_dated_on_the_applied_on_date(monkeypatch):
    def fail_if_called(system, user, model=ollama_client.DEFAULT_MODEL):
        raise AssertionError("Ollama should not be called when a rejection is keyword-flagged")

    monkeypatch.setattr(ollama_client, "chat_json", fail_if_called)

    same_day_rejection = {**REJECTION_MESSAGE, "date": "Tue, 20 Oct 2026 10:02:03 +0000"}
    result = mail_analysis.analyze_company_mail("PAPAYA", "Applied", [same_day_rejection], applied_on="2026-10-20")

    assert result["action"] == "update_status"
    assert result["new_status"] == "Rejected"


def test_message_date_returns_none_for_an_unparseable_date():
    """Regression test for the narrowed (TypeError, ValueError) catch in
    _message_date - a malformed "date" header (garbage, or a type
    email.utils.parsedate_to_datetime doesn't expect) must still degrade to
    None rather than raise and break the applied_on cutoff filter below."""
    assert mail_analysis._message_date({"date": "not a real date"}) is None
    assert mail_analysis._message_date({}) is None


def test_analyze_company_mail_keeps_a_message_with_an_unparseable_date(monkeypatch):
    """A message whose date can't be parsed can't be judged "before" the
    applied_on cutoff, so it must be kept (not silently dropped) rather
    than crash analyze_company_mail - see _message_date/_predates."""

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": []}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    undated_rejection = {**REJECTION_MESSAGE, "date": "not a real date"}
    result = mail_analysis.analyze_company_mail("PAPAYA", "Applied", [undated_rejection], applied_on="2026-10-20")

    assert result["action"] == "update_status"
    assert result["new_status"] == "Rejected"


def test_analyze_company_mail_skips_rejection_shortcut_when_already_in_a_terminal_status(monkeypatch):
    """No point re-flagging a rejection once the application is already
    Rejected/Offer/Withdrawn - falls through to the normal model path."""

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": []}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("PAPAYA", "Rejected", [REJECTION_MESSAGE])

    assert result["action"] == "none"


def test_analyze_company_mail_falls_through_to_ollama_when_no_message_looks_like_a_rejection(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": [{"status": "First Call", "reason": "screening call scheduled"}]}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["action"] == "update_status"
    assert result["new_status"] == "First Call"


def test_analyze_company_mail_treats_applied_as_no_signal_rather_than_a_regression(monkeypatch):
    """Regression guard: observed live, the model sometimes defaults to
    "Applied" (first in the possible-stages list) even when its own
    "reason" says there's no real stage signal - which would otherwise
    regress an already-further-along application (e.g. Rejected) back to
    the baseline stage. No real email content legitimately does that."""

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {"stages": [{"status": "Applied", "reason": "no specific stage signals present"}]}

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Rejected", MESSAGES)

    assert result["action"] == "none"
    assert result["new_status"] == ""


def test_analyze_company_mail_returns_multiple_candidates_when_different_emails_show_different_stages(
    monkeypatch,
):
    """The core of this feature: when the model genuinely sees more than
    one stage across the emails (e.g. an older screening-call email and a
    separate, newer interview email), it must not be forced to pick just
    one - the caller gets every valid candidate to show the user."""

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {
            "stages": [
                {"status": "Interview", "reason": "Newer email schedules a technical interview."},
                {"status": "First Call", "reason": "Older email scheduled a screening call."},
            ]
        }

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["action"] == "update_status"
    # new_status/reason stay the single best guess for callers that only want one.
    assert result["new_status"] == "Interview"
    assert result["candidates"] == [
        {"new_status": "Interview", "reason": "Newer email schedules a technical interview."},
        {"new_status": "First Call", "reason": "Older email scheduled a screening call."},
    ]


def test_analyze_company_mail_drops_a_candidate_matching_the_current_status(monkeypatch):
    """No point suggesting a stage the application is already at - only
    the genuinely new candidate should survive."""

    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {
            "stages": [
                {"status": "First Call", "reason": "Already had the screening call."},
                {"status": "Interview", "reason": "Now scheduled for a technical interview."},
            ]
        }

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "First Call", MESSAGES)

    assert result["candidates"] == [{"new_status": "Interview", "reason": "Now scheduled for a technical interview."}]


def test_analyze_company_mail_deduplicates_a_repeated_stage(monkeypatch):
    def fake_chat_json(system, user, model=ollama_client.DEFAULT_MODEL):
        return {
            "stages": [
                {"status": "Interview", "reason": "First mention."},
                {"status": "Interview", "reason": "Repeated mention."},
            ]
        }

    monkeypatch.setattr(ollama_client, "chat_json", fake_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES)

    assert result["candidates"] == [{"new_status": "Interview", "reason": "First mention."}]


def test_analyze_company_mail_routes_to_the_given_provider_instead_of_ollama(monkeypatch):
    from src import anthropic_client

    def fail_if_called(*a, **k):
        raise AssertionError("ollama_client.chat_json should not be called when provider=anthropic_client")

    def fake_anthropic_chat_json(system, user, model=anthropic_client.DEFAULT_MODEL, timeout=300):
        return {"stages": [{"status": "Interview", "reason": "Via Claude."}]}

    monkeypatch.setattr(ollama_client, "chat_json", fail_if_called)
    monkeypatch.setattr(anthropic_client, "chat_json", fake_anthropic_chat_json)

    result = mail_analysis.analyze_company_mail("Acme", "Applied", MESSAGES, provider=anthropic_client)

    assert result["candidates"] == [{"new_status": "Interview", "reason": "Via Claude."}]
