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


def to_bool(value: object) -> bool:
    """to_text's counterpart for a boolean candidate field (connections):
    the value itself if it's a real bool, else False. Deliberately not a
    bool() coercion - that would quietly accept a wrong-shaped field (the
    string "false", "0", any non-empty string) as True, the opposite of
    what a malformed field should mean. A candidate carrying a malformed
    value here (reachable from an external source such as
    scripts/add_match.py --json, or a hand-written skill output) becomes
    False the same way a malformed text/numeric field becomes ""/None."""
    return value if isinstance(value, bool) else False
