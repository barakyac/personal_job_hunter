"""Internal helper shared by JobValidator and JobIdentityMatcher - not
part of this package's public API (see __init__.py for that).
"""
import re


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


def to_number(value: object) -> int | float | None:
    """to_text's counterpart for a numeric candidate field (fit_score,
    required_years_min): the value itself if it's a real int/float, else
    None. bool is deliberately excluded even though it's an int subclass -
    True/False are never a meaningful fit score or years figure. A
    candidate carrying a malformed value here (a list, dict, or string -
    reachable from an external source such as scripts/add_match.py --json)
    becomes None the same way a malformed text field becomes "", rather
    than being stored verbatim for some later consumer to choke on."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def norm_text(value: object) -> str:
    """A comparison-ready form of a text field - lowercased, surrounding
    whitespace stripped, and internal runs of whitespace (including
    newlines) collapsed to a single space, so two values that only differ
    in incidental formatting still compare equal. Shared by JobValidator's
    exclude-keyword matching and JobIdentityMatcher's identity_key - both
    need the same normalization for a candidate to compare consistently
    against profile/record text written by hand. Built on to_text(), so a
    malformed value (not a string) normalizes to "" the same way it does
    everywhere else in this package."""
    return re.sub(r"\s+", " ", to_text(value).strip().lower())
