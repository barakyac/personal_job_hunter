from streamlit.testing.v1 import AppTest


def _render_apply():
    from src import apply_view

    apply_view.render()


def test_renders_without_error():
    at = AppTest.from_function(_render_apply).run()

    assert not at.exception
    assert any("Apply" in m.value for m in at.markdown)
