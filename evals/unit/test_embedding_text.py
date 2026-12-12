from src import embedding_text


def test_prepares_text_from_title_and_description():
    record = {
        "title": "Backend Engineer",
        "description": "We build the core payments platform and need someone who owns reliability end to end.",
    }
    text = embedding_text.prepare_text(record)
    assert text is not None
    assert "Backend Engineer" in text
    assert "payments platform" in text


def test_strips_a_benefits_section_by_heading():
    record = {
        "title": "Backend Engineer",
        "description": (
            "We build the core payments platform and need someone who owns reliability end to end.\n\n"
            "Benefits:\n401k match, unlimited PTO, free lunch, gym stipend."
        ),
    }
    text = embedding_text.prepare_text(record)
    assert "401k" not in text
    assert "payments platform" in text


def test_strips_an_equal_opportunity_section_by_heading():
    record = {
        "title": "Backend Engineer",
        "description": (
            "We build the core payments platform.\n\n"
            "Equal Opportunity Employer:\nAcme does not discriminate on the basis of race, color, or religion."
        ),
    }
    text = embedding_text.prepare_text(record)
    assert "discriminate" not in text
    assert "payments platform" in text


def test_strips_an_inline_eeo_sentence_without_its_own_heading():
    record = {
        "title": "Backend Engineer",
        "description": (
            "We build the core payments platform and need someone who owns reliability end to end.\n"
            "Acme is an equal opportunity employer."
        ),
    }
    text = embedding_text.prepare_text(record)
    assert "equal opportunity" not in text.lower()
    assert "payments platform" in text


def test_returns_none_when_there_is_no_usable_text():
    assert embedding_text.prepare_text({"title": "", "description": ""}) is None
    assert embedding_text.prepare_text({"title": "Backend Engineer", "description": ""}) is None


def test_returns_none_when_description_is_entirely_boilerplate():
    record = {
        "title": "Eng",
        "description": "Benefits:\n401k match, unlimited PTO, free lunch, gym stipend, dental, vision.",
    }
    # Short title + fully-stripped description falls below the minimum
    # usable length - must be reported as missing, not embedded near-empty.
    assert embedding_text.prepare_text(record) is None


def test_never_mutates_the_original_description_field():
    record = {
        "title": "Backend Engineer",
        "description": "Benefits:\n401k match.\n\nWe build the core payments platform end to end for scale.",
    }
    original_description = record["description"]
    embedding_text.prepare_text(record)
    assert record["description"] == original_description


def test_content_hash_is_stable_and_sensitive_to_text_changes():
    h1 = embedding_text.content_hash("hello world")
    h2 = embedding_text.content_hash("hello world")
    h3 = embedding_text.content_hash("hello world!")
    assert h1 == h2
    assert h1 != h3
