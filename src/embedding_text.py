"""Builds the text handed to an embedding model from an Applied Position
record, without mutating the record's own `description` field.

Job records in this app store one unstructured `description` blob (plus a
real `title` field) - there's no existing separation of responsibilities /
required skills / preferred skills to reuse (see src/fit_analysis.py, which
also just hands the whole blob to the LLM). So "embedding preparation" here
means: keep `title` + `description`, strip a short list of known boilerplate
sections (benefits, EEO/visa statements, generic "about us" filler) by
heading, and nothing more structured than that.
"""
import hashlib
import re

# Bumped whenever the text-preparation logic below changes, so a cached
# embedding generated under an older version is treated as stale and
# regenerated - see src/reference_job_embeddings.py's caching check.
TEXT_PREP_VERSION = 1

# A prepared text shorter than this isn't worth embedding - almost always
# means the job had no real description, not that the content was unusually
# terse. Short titles alone (e.g. "Backend Engineer") are well under this.
_MIN_LENGTH = 40

# Matched case-insensitively against the first line of a section (its
# "heading"). Deliberately narrow and literal rather than a general
# classifier - a missed boilerplate section just means a little extra noise
# in the embedding input, not a wrong one.
_BOILERPLATE_HEADING_RE = re.compile(
    r"^(benefits?|perks?|what we offer|compensation( and benefits)?"
    r"|equal opportunit(y|ies)( employer| statement)?|eeo( statement)?"
    r"|diversity( and inclusion)?|visa sponsorship|about (the company|us)|why join us)\s*:?\s*$",
    re.IGNORECASE,
)

# Standalone sentences/phrases that show up inline rather than under their
# own heading - dropped line by line instead of section by section.
_BOILERPLATE_LINE_RE = re.compile(
    r"(equal opportunity employer|does not discriminate|we are committed to diversity"
    r"|sponsor(ship)? (is|for) (not )?available|visa sponsorship)",
    re.IGNORECASE,
)


def _strip_boilerplate(description: str) -> str:
    sections = re.split(r"\n\s*\n", description.strip())
    kept = []
    for section in sections:
        lines = section.strip().splitlines()
        if not lines:
            continue
        if _BOILERPLATE_HEADING_RE.match(lines[0].strip()):
            continue
        kept_lines = [line for line in lines if not _BOILERPLATE_LINE_RE.search(line)]
        if kept_lines:
            kept.append("\n".join(kept_lines))
    return "\n\n".join(kept).strip()


def prepare_text(record: dict) -> str | None:
    """The text to embed for `record`, or None when there's nothing usable
    (no title and no non-boilerplate description, or what's left is too
    short to be a real description) - callers should report that job as
    missing a description rather than embedding near-empty text."""
    title = (record.get("title") or "").strip()
    description = _strip_boilerplate(record.get("description") or "")

    parts = [p for p in (title, description) if p]
    text = "\n\n".join(parts).strip()
    if len(text) < _MIN_LENGTH:
        return None
    return text


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
