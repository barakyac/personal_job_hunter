import pytest

from src import llm_errors


class _FakeError(Exception):
    pass


def test_parse_json_object_parses_plain_json():
    result = llm_errors.parse_json_object('{"score": 5}', _FakeError)
    assert result == {"score": 5}


def test_parse_json_object_strips_markdown_fence():
    result = llm_errors.parse_json_object('```json\n{"score": 5}\n```', _FakeError)
    assert result == {"score": 5}


def test_parse_json_object_strips_bare_fence_without_language_tag():
    result = llm_errors.parse_json_object('```\n{"score": 5}\n```', _FakeError)
    assert result == {"score": 5}


def test_parse_json_object_raises_given_error_class_on_non_json():
    with pytest.raises(_FakeError, match="non-JSON"):
        llm_errors.parse_json_object("not json at all", _FakeError)


def test_parse_json_object_raises_given_error_class_on_non_dict_json():
    with pytest.raises(_FakeError, match="expected a JSON object"):
        llm_errors.parse_json_object("[1, 2, 3]", _FakeError)
