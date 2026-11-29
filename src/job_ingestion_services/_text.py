"""Internal helper shared by JobValidator and JobIdentityMatcher - not
part of this package's public API (see __init__.py for that).
"""


def to_text(value: object) -> str:
    """A safe string form of a candidate field, for validation and
    normalization that would otherwise call .strip()/.lower() on it: the
    value itself if it's already a string, otherwise "". Deliberately not
    a str() coercion - that would quietly accept a wrong-shaped field
    (company=123, title=["Engineer"], a dict, ...) as if it were
    meaningful text. Treating it as empty instead makes a malformed field
    fail validation as "invalid" (missing), the same as if it were never
    given at all, rather than raising an AttributeError that would abort
    the whole import over one bad candidate."""
    return value if isinstance(value, str) else ""
