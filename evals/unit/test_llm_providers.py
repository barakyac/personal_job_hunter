import os

import pytest
from streamlit.testing.v1 import AppTest

from src import anthropic_client, llm_errors, llm_providers, ollama_client, openai_client


def test_providers_dict_shape():
    for name, provider in llm_providers.PROVIDERS.items():
        assert set(provider.keys()) == {"module", "model", "error", "label", "needs_key"}
        assert issubclass(provider["error"], llm_errors.LLMError)
        assert hasattr(provider["module"], "chat")
        assert hasattr(provider["module"], "chat_json")


def test_local_ollama_needs_no_key():
    assert llm_providers.PROVIDERS["Local (Ollama)"]["needs_key"] is None


def test_claude_and_chatgpt_need_their_own_env_var():
    assert llm_providers.PROVIDERS["Claude"]["needs_key"] == "ANTHROPIC_API_KEY"
    assert llm_providers.PROVIDERS["ChatGPT"]["needs_key"] == "OPENAI_API_KEY"


def _render_picker():
    import streamlit as st

    from src import llm_providers

    provider = llm_providers.render_picker(key="test_llm_provider")
    st.session_state["picked_provider_name"] = provider["module"].__name__


def test_render_picker_defaults_to_local_ollama():
    at = AppTest.from_function(_render_picker).run()
    assert not at.exception
    assert at.selectbox(key="test_llm_provider").value == "Local (Ollama)"
    assert at.session_state["picked_provider_name"] == ollama_client.__name__


def test_render_picker_shows_api_key_form_when_needed(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    at = AppTest.from_function(_render_picker).run()
    at.selectbox(key="test_llm_provider").select("Claude").run()

    assert not at.exception
    assert at.text_input(key="test_llm_provider_api_key_input_ANTHROPIC_API_KEY") is not None
    assert at.button(key="test_llm_provider_api_key_submit_ANTHROPIC_API_KEY") is not None


def test_render_picker_hides_api_key_form_once_key_is_set(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    at = AppTest.from_function(_render_picker).run()
    at.selectbox(key="test_llm_provider").select("ChatGPT").run()

    assert not at.exception
    with pytest.raises(KeyError):
        at.text_input(key="test_llm_provider_api_key_input_OPENAI_API_KEY")


def test_render_picker_saves_submitted_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    at = AppTest.from_function(_render_picker).run()
    at.selectbox(key="test_llm_provider").select("ChatGPT").run()
    at.text_input(key="test_llm_provider_api_key_input_OPENAI_API_KEY").set_value("sk-test-456")
    at.button(key="test_llm_provider_api_key_submit_OPENAI_API_KEY").click().run()

    assert not at.exception
    assert os.environ["OPENAI_API_KEY"] == "sk-test-456"
    assert "sk-test-456" in llm_providers.env_path().read_text()


def test_two_picker_instances_use_independent_widget_keys():
    """Two pickers both needing the same provider's key form in the same
    script run (e.g. a page's own picker alongside the Ask Assistant
    overlay) must not collide on widget keys - see render_picker's
    docstring."""

    def _render_two():
        from src import llm_providers

        llm_providers.render_picker(key="picker_one")
        llm_providers.render_picker(key="picker_two")

    at = AppTest.from_function(_render_two).run()
    assert not at.exception
