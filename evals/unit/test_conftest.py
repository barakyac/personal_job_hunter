from streamlit.testing.v1 import AppTest


def test_app_test_constructors_default_timeout_raised_from_3s():
    """Regression guard for conftest.py's patch of AppTest's default_timeout:
    if a future Streamlit release renames __kwdefaults__'s key or changes
    from_function/from_file/from_string to stop using keyword-only defaults,
    this patch silently stops applying and the suite reverts to flaky 3s
    timeouts with nothing to flag it - see conftest.py's comment above the
    patch."""
    for constructor in (AppTest.from_function, AppTest.from_file, AppTest.from_string):
        assert constructor.__kwdefaults__["default_timeout"] == 15
