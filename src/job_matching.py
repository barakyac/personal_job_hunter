"""Matching Jobs: collect candidate postings from several sources into one
list (data/matched_jobs.json), skip anything already tracked, score each
against the resume, and let the user promote a match to Saved Jobs or
dismiss it.

Sources:
- Gmail job-alert emails (LinkedIn Job Alerts / Glassdoor) - the closest the
  app itself can get to LinkedIn's own "jobs that match your profile",
  since LinkedIn's recommendations page needs a signed-in browser.
- Google Jobs via SerpAPI (src/job_search_client.py).
- Claude browsing LinkedIn/Google in the user's own Chrome, adding matches
  with scripts/add_match.py (see .claude/skills/find-matching-jobs).

Everything here works on plain dicts and goes through storage, so the view
and the CLI script share one code path.
"""

import datetime as dt
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src import fit_analysis, gmail_client, job_extract, ollama_client, storage

# LinkedIn job links come in several shapes for the same posting
# (/jobs/view/<id>/, /comm/jobs/view/<id>?trackingId=..., ?currentJobId=<id>
# on the recommendations page). The numeric id is the only stable part.
_LINKEDIN_JOB_ID_RE = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d+)", re.IGNORECASE)
_LINKEDIN_CURRENT_JOB_RE = re.compile(r"[?&]currentJobId=(\d+)", re.IGNORECASE)

# Query params that only track where a click came from - never part of
# which posting a link points at.
_TRACKING_PARAMS = {"trackingid", "refid", "trk", "utm_source", "utm_medium", "utm_campaign", "utm_term",
                    "utm_content", "lipi", "midtoken", "midsig", "eid", "otptoken", "ref", "src", "source"}

# A years-of-experience mention anywhere in the same clause as one of these
# words is a preference, not a requirement - "3+ years preferred" must never
# count as what the posting requires. Scoped to the comma-separated clause
# containing the match (see extract_required_years), not the whole sentence -
# a sentence can state the overall requirement in one clause and a separate
# preferred add-on in another ("6+ years required, with 2+ years of
# Kubernetes preferred"), and the first clause's figure must still count.
_EXPERIENCE_PREFERENCE_MARKERS_RE = re.compile(
    r"\b(preferred|nice[\s-]to[\s-]have|a\s+plus|is\s+a\s+plus|bonus|desirable|ideally|advantage)\b",
    re.IGNORECASE,
)
_CLAUSE_SPLIT_RE = re.compile(r"[,\n]\s*")
# A years-of-experience mention near any of these is scoped to one named
# technology, not the posting's overall requirement - "5+ years focused on
# .NET Core/C#" is about .NET, not the role as a whole. Deliberately just
# these two explicit phrases, not a general "experience with/in/using
# <Capitalized word>" pattern: that used to also match ordinary, non-tech
# capitalized phrases ("...experience in Backend development"), and its
# window-boundary reach from the match varied depending on which of
# _EXPERIENCE_YEARS_PATTERNS matched (whether the match ended at "years" or
# at "experience"), so the same posting text could be scoped or not
# depending on which pattern happened to fire - "5+ years of experience
# with Python" and "5 years of experience with Python" used to disagree on
# exactly this.
_EXPERIENCE_TECH_SCOPE_MARKERS_RE = re.compile(
    r"\bfocused on\b|\bspecifically (?:in|with)\b",
    re.IGNORECASE,
)
# A requirements/qualifications heading marks where a posting's actual ask
# starts - everything before it is typically "About us" company-blurb
# preamble, which can state its own years-in-business figure ("With over 20
# years of experience in fintech...", "Founded 15+ years ago...") that must
# never be mistaken for the role's own required-years figure. When one of
# these headings is found, only the text from it onward is searched; a
# posting with no such heading (most of the short, single-paragraph ones)
# is searched in full, as before.
_REQUIREMENTS_HEADING_RE = re.compile(
    r"\b(?:requirements?|qualifications?|what\s+you(?:'ll|\s+will)\s+(?:bring|need)|"
    r"must[\s-]haves?|minimum\s+qualifications?|who\s+you\s+are)\s*:",
    re.IGNORECASE,
)
# A heading qualified by one of these on the same line, however many other
# words sit in between ("Preferred qualifications:", "Preferred Skills and
# Qualifications:", "Nice-to-have qualifications:") introduces an optional/
# extra section, not the posting's actual ask - the opposite of what
# _REQUIREMENTS_HEADING_RE is looking for. Checked against the heading's
# own line only, up to the heading match (see extract_required_years), not
# baked into _REQUIREMENTS_HEADING_RE itself as a lookbehind (a lookbehind's
# alternatives must all be the same fixed width in Python's re) and not a
# plain fixed-size lookback window either - a window wide enough to reach
# across several words ("Preferred Skills and Qualifications:") is also
# wide enough to wrongly reach up into an unrelated *previous* line (e.g. a
# benefits bullet ending in "...performance bonus" right above a real
# "Requirements:" heading), since whitespace (\s) matches a newline too.
_HEADING_QUALIFIER_RE = re.compile(
    r"\b(?:preferred|nice[\s-]to[\s-]have|bonus|desired|additional|optional)\b[^\n.:;]*$",
    re.IGNORECASE,
)
# Matches the shapes postings actually use for a required-years figure:
# "5+ years", "3-5 years"/"3 to 5 years" (only the lower bound matters -
# see extract_required_years), "minimum of 5 years"/"at least 5 years", and
# a plain "5 years" as a fallback for postings that drop the "+". The last
# pattern allows a few words between "of" and "experience" ("5 years of
# backend development experience", "4 years of professional experience") -
# requiring them to sit directly adjacent, as the literal "years of
# experience" wording did, missed both of those common, real phrasings
# entirely.
_EXPERIENCE_YEARS_PATTERNS = [
    re.compile(r"(\d{1,2})\s*\+\s*years?", re.IGNORECASE),           # "5+ years"
    re.compile(r"\+\s*(\d{1,2})\s*years?", re.IGNORECASE),           # "+5 years" (leading plus)
    re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*years?", re.IGNORECASE),
    re.compile(r"(?:minimum(?:\s+of)?|at least|min\.?)\s*(\d{1,2})\s*years?", re.IGNORECASE),
    re.compile(r"(\d{1,2})\s*years?\s+of\s+(?:\w+\s+){0,3}experience\b", re.IGNORECASE),
]
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.;\n])\s+")


def canonical_link(link: str) -> str:
    """A comparable form of a job link, so the same posting found by two
    sources (a Gmail alert's /comm/ tracking link and Claude's /jobs/view/
    link, say) is recognized as one."""
    link = (link or "").strip()
    if not link:
        return ""
    match = _LINKEDIN_JOB_ID_RE.search(link) or _LINKEDIN_CURRENT_JOB_RE.search(link)
    if match and "linkedin.com" in link.lower():
        return f"https://www.linkedin.com/jobs/view/{match.group(1)}/"
    parts = urlsplit(link)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k.lower() not in _TRACKING_PARAMS])
    host = parts.netloc.lower().removeprefix("www.")
    return urlunsplit((parts.scheme.lower() or "https", host, parts.path.rstrip("/"), query, ""))


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _identity(record: dict) -> tuple[str, str]:
    return _norm(record.get("company", "")), _norm(record.get("title", ""))


def find_tracked(candidate: dict, matched: list[dict] | None = None) -> str | None:
    """Where this candidate already lives: "saved", "applied", "matched", or
    None. Matches by canonical link first, then by company + title - but
    only when at least one side has no link to go by. Two records that each
    carry a real, different link are two distinct postings (one company can
    have several open roles with the same title), not a duplicate of each
    other, however alike their company+title look.

    Checks "applied" before "saved" - a posting tracked in both (e.g.
    applied to outside the app while an older Saved copy still exists) must
    report the furthest-along bucket, never the earlier one: callers
    (mark_status_from_reality, the conflict dialog) use this to decide what
    a match's status tag should say, and reporting "saved" here would let
    an already-applied posting get relabeled backward - see this project's
    rule that a status move never regresses to an earlier pipeline stage."""
    link = canonical_link(candidate.get("link", ""))
    identity = _identity(candidate)
    has_identity = all(identity)
    groups = [
        ("applied", storage.load_applied()),
        ("saved", storage.load_saved()),
        ("matched", storage.load_matched() if matched is None else matched),
    ]
    for where, records in groups:
        for r in records:
            r_link = canonical_link(r.get("link", ""))
            if link and r_link == link:
                return where
            if has_identity and _identity(r) == identity:
                if link and r_link and r_link != link:
                    continue
                return where
    return None


def tracked_identities() -> list[dict]:
    """Every already-tracked posting (Matching Jobs, Saved Jobs, Applied
    Positions) as a light {where, company, title, link, canonical_link} row
    - for the find-matching-jobs skill to check a search-results listing
    against *before* spending time opening each card. A canonical_link match
    is a certain duplicate (the same posting, however it was found); a
    company+title match alone is only a possible one, since one company can
    open more than one role with the same title. This never decides
    anything on its own - add_candidates()/find_tracked() still run their
    own check at write time and are the real authority."""
    rows = []
    for where, records in (
        ("matched", storage.load_matched()),
        ("saved", storage.load_saved()),
        ("applied", storage.load_applied()),
    ):
        for r in records:
            rows.append({
                "where": where,
                "company": r.get("company", ""),
                "title": r.get("title", ""),
                "link": r.get("link", ""),
                "canonical_link": canonical_link(r.get("link", "")),
            })
    return rows


# The only sources where a human or Claude actually opened the posting and
# confirmed it was still accepting applications before adding it - see
# .claude/skills/find-matching-jobs's step 7. Gmail job-alert emails and
# Google Jobs/SerpAPI results are never opened first; stamping those Open
# by default would be a guess, not a confirmation, and apply_posting_check's
# no-downgrade rule would then protect that guess forever.
_VERIFIED_OPEN_SOURCES = {storage.MATCH_SOURCE_LINKEDIN, storage.MATCH_SOURCE_GOOGLE_CLAUDE}


def _clean_candidate(candidate: dict, source: str) -> dict:
    record = {col: "" for col in storage.MATCHED_COLUMNS}
    for col in storage.MATCHED_COLUMNS:
        value = candidate.get(col)
        if value is not None:
            record[col] = value.strip() if isinstance(value, str) else value
    record["source"] = record["source"] or source
    record["date_found"] = record["date_found"] or dt.date.today().isoformat()
    record["match_status"] = storage.MATCH_STATUS_NEW
    record["fit_score"] = candidate.get("fit_score")
    if not record["posting_status"]:
        if record["source"] in _VERIFIED_OPEN_SOURCES:
            # The find-matching-jobs skill only ever adds a candidate from
            # these sources after opening it and confirming it's still
            # accepting applications - so this is a real confirmation.
            record["posting_status"] = storage.POSTING_STATUS_OPEN
            record["posting_checked_at"] = record["posting_checked_at"] or dt.date.today().isoformat()
        else:
            record["posting_status"] = storage.POSTING_STATUS_UNKNOWN
    return record


def _clause_spans(sentence: str) -> list[tuple[int, int]]:
    """The comma- or newline-separated clauses of one sentence, as (start,
    end) offsets into it. Newlines count as clause breaks too, not just
    commas - a bulleted requirements list ("4+ years of X\nY - Advantage")
    has no commas at all, so without this an unrelated "Advantage" bullet
    further down would poison every other bullet in the same block into
    looking preference-scoped."""
    spans, pos = [], 0
    for m in _CLAUSE_SPLIT_RE.finditer(sentence):
        spans.append((pos, m.start()))
        pos = m.end()
    spans.append((pos, len(sentence)))
    return spans


def extract_required_years(description: str) -> int | None:
    """The posting's stated *overall* required minimum years of experience,
    or None when it isn't stated or isn't clear enough to say. Deliberately
    narrow, not a general NLP reading of the posting:

    - Only counts a mention clause-scoped away from preference markers
      ("preferred", "nice to have", "a plus", ...) - those describe what's
      wanted, not what's required. Scoped to the comma-separated clause
      containing the match, not the whole sentence, so a sentence that
      states the overall requirement in one clause and a separate preferred
      add-on in another ("6+ years of backend experience required, with 2+
      years of Kubernetes preferred") still counts the first clause's
      figure - a bug this fixed: the preference check used to run over the
      whole sentence and threw away the earlier, clearly-required figure.
    - Only counts a mention not locally scoped to one named technology
      ("5+ years focused on .NET Core/C#" is about .NET, not the role as a
      whole) - checked in a window around the match, not the whole
      sentence, so an earlier *overall* figure in the same sentence (as in
      "6+ years of software development experience, with at least 5+ years
      focused on .NET Core/C#") is still counted even though a later
      clause in that same sentence is tech-scoped.
    - For a range ("3-5 years"), only the lower bound is used - see
      job_matching's callers for why (the configured bounds compare against
      the posting's minimum, not its maximum).
    - Picks whichever qualifying mention appears first in reading order,
      on the assumption postings state the headline requirement before any
      narrower caveat.
    - Drops the entire section under a heading qualified by "preferred"/
      "bonus"/"nice-to-have"/etc ("Preferred qualifications:") wherever it
      falls - not just when a later, unqualified heading exists to fall
      back on: a qualified heading's own section is never the posting's
      actual ask, so a figure under it (even as the *only* heading in the
      text) must never be read as required just because nothing else was
      left to exclude it. Then ignores everything before the first
      surviving (unqualified) heading, if any, dropping any "About us"
      preamble the same way. See _REQUIREMENTS_HEADING_RE and
      _HEADING_QUALIFIER_RE.
    """
    if not description:
        return None
    headings = list(_REQUIREMENTS_HEADING_RE.finditer(description))
    if headings:
        kept, cursor = [], 0
        for i, heading in enumerate(headings):
            line_start = description.rfind("\n", 0, heading.start()) + 1
            if _HEADING_QUALIFIER_RE.search(description[line_start:heading.start()]):
                section_end = headings[i + 1].start() if i + 1 < len(headings) else len(description)
                kept.append(description[cursor:heading.start()])
                cursor = section_end
        kept.append(description[cursor:])
        description = "".join(kept)
        remaining_heading = _REQUIREMENTS_HEADING_RE.search(description)
        if remaining_heading:
            description = description[remaining_heading.start():]
    best_years, best_pos, offset = None, None, 0
    for sentence in _SENTENCE_SPLIT_RE.split(description):
        sentence_start = offset
        offset += len(sentence) + 1
        clause_spans = _clause_spans(sentence)
        for pattern in _EXPERIENCE_YEARS_PATTERNS:
            for m in pattern.finditer(sentence):
                clause_start, clause_end = next(
                    (s, e) for s, e in clause_spans if s <= m.start() < e
                )
                if _EXPERIENCE_PREFERENCE_MARKERS_RE.search(sentence[clause_start:clause_end]):
                    continue
                window = sentence[max(0, m.start() - 60):m.end() + 20]
                if _EXPERIENCE_TECH_SCOPE_MARKERS_RE.search(window):
                    continue
                absolute_pos = sentence_start + m.start()
                if best_pos is None or absolute_pos < best_pos:
                    best_years, best_pos = int(m.group(1)), absolute_pos
    return best_years


def passes_experience_filter(candidate: dict, profile: dict) -> tuple[bool, int | None, str]:
    """Whether a candidate's stated required experience fits the profile's
    configured (min, max) years bounds, inclusively. Returns (passes,
    required_years, reason) - reason is only meaningful when passes is
    False, for the caller to report *why*:

    - "" when there's no active filter (both bounds unset) - always passes.
    - "out_of_range" when a required-years figure was found but falls
      outside the configured bounds.
    - "ambiguous_or_missing" when the filter is active, the posting *has* a
      description, but its required years couldn't be determined from it -
      never silently included or silently dropped without a reason, since
      neither "assume it fits" nor "assume it doesn't" is actually true
      here.

    A candidate with no description at all (Gmail job-alert emails never
    carry one - see gmail_alert_candidates) always passes regardless of the
    filter: unlike a real posting whose text simply doesn't mention years,
    there's no text here to have been ambiguous about, so there's nothing to
    judge the candidate against. Treating that the same as "ambiguous"
    would silently drop every Gmail-sourced candidate the moment an
    experience filter is configured.
    """
    min_years = profile.get("min_experience_years")
    max_years = profile.get("max_experience_years")
    if min_years is None and max_years is None:
        return True, None, ""
    description = (candidate.get("description") or "").strip()
    if not description:
        return True, None, ""
    required = extract_required_years(description)
    if required is None:
        return False, None, "ambiguous_or_missing"
    lo = min_years if min_years is not None else 0
    hi = max_years if max_years is not None else float("inf")
    if lo <= required <= hi:
        return True, required, ""
    return False, required, "out_of_range"


def passes_profile_filters(candidate: dict, profile: dict) -> bool:
    """Drop a candidate whose title hits one of the profile's exclude
    keywords (e.g. "senior", "frontend", "team lead"). Title-only,
    deliberately: a description is full of incidental mentions that don't
    describe the role itself (a Backend Engineer posting that happens to
    say "reports to the Team Lead", or "mentor Jr engineers as a Senior
    member of the team") - matching against the whole text excluded
    otherwise-good, in-range candidates on exactly this kind of false
    positive."""
    excludes = [_norm(k) for k in profile.get("exclude_keywords", []) if _norm(k)]
    if not excludes:
        return True
    haystack = _norm(candidate.get("title", ""))
    return not any(k in haystack for k in excludes)


def add_candidates(candidates: list[dict], source: str, profile: dict | None = None) -> dict:
    """Append new candidates to matched_jobs.json, then immediately fit-score
    whichever of them don't already carry a score, so a match never sits
    unscored just because no one has clicked "Score fit" yet. Returns
    counts: {"added": n, "already_tracked": n, "filtered": n, "invalid": n,
    "experience_filtered": n, "experience_unknown": n, "score_errors": [...]}.
    A candidate needs a company plus either a title or a link to be kept -
    a company with neither has nothing find_tracked()/_row_key can key off
    of, so two such candidates would be indistinguishable from each other
    (a duplicate Streamlit widget key, crashing the whole page) rather than
    merely unscoreable."""
    profile = profile if profile is not None else storage.load_match_profile()
    matched = storage.load_matched()
    counts = {
        "added": 0, "already_tracked": 0, "filtered": 0, "invalid": 0,
        "experience_filtered": 0, "experience_unknown": 0, "score_errors": [],
    }
    added_records = []
    for raw in candidates:
        has_company = bool((raw.get("company") or "").strip())
        has_identity_field = bool((raw.get("title") or "").strip()) or bool((raw.get("link") or "").strip())
        if not has_company or not has_identity_field:
            counts["invalid"] += 1
            continue
        if find_tracked(raw, matched):
            counts["already_tracked"] += 1
            continue
        if not passes_profile_filters(raw, profile):
            counts["filtered"] += 1
            continue
        exp_ok, required_years, exp_reason = passes_experience_filter(raw, profile)
        if not exp_ok:
            counts["experience_unknown" if exp_reason == "ambiguous_or_missing" else "experience_filtered"] += 1
            continue
        record = _clean_candidate(raw, source)
        if required_years is not None:
            record["required_years_min"] = required_years
        matched.append(record)
        added_records.append(record)
        counts["added"] += 1
    if counts["added"]:
        storage.save_matched(matched)
        unscored = [r for r in added_records if r.get("fit_score") in (None, "")]
        if unscored:
            counts["score_errors"], _ = score_matches(unscored)
    return counts


def _find_index(records: list[dict], record: dict) -> int | None:
    link = canonical_link(record.get("link", ""))
    for i, r in enumerate(records):
        if link and canonical_link(r.get("link", "")) == link:
            return i
    identity = _identity(record)
    for i, r in enumerate(records):
        if _identity(r) == identity:
            return i
    return None


def _find_corresponding(records: list[dict], candidate: dict) -> int | None:
    """Find the one record in `records` (a *different* list, e.g. Saved Jobs)
    that corresponds to `candidate` - the same matching rule find_tracked()
    uses, not _find_index()'s plainer company+title fallback. _find_index's
    fallback would happily match any record sharing a company+title even
    when it (or candidate) also carries a real link that points elsewhere -
    fine for _find_index's own use (locating a record within its own list,
    normally unique), but wrong across two lists where a second, unrelated
    record can share that company+title. Also requires a non-empty
    company+title, unlike _find_index, so two records with neither set don't
    spuriously "match"."""
    link = canonical_link(candidate.get("link", ""))
    identity = _identity(candidate)
    has_identity = all(identity)
    for i, r in enumerate(records):
        r_link = canonical_link(r.get("link", ""))
        if link and r_link == link:
            return i
        if has_identity and _identity(r) == identity:
            if link and r_link and r_link != link:
                continue
            return i
    return None


def apply_posting_check(record: dict, confirmed: str | None, checked_at: str) -> None:
    """Write the outcome of checking whether a posting is still open, in
    place on `record`. `confirmed` is "open", "closed", or None (the check
    failed - sign-in wall, CAPTCHA, timeout, couldn't tell). A failed check
    only ever sets Unknown when there's no existing Open/Closed confirmation
    to protect - it never downgrades one, and never bumps its timestamp, so
    a real prior confirmation always outranks a later failed attempt."""
    if confirmed == "open":
        record["posting_status"] = storage.POSTING_STATUS_OPEN
        record["posting_checked_at"] = checked_at
    elif confirmed == "closed":
        record["posting_status"] = storage.POSTING_STATUS_CLOSED
        record["posting_checked_at"] = checked_at
    elif record.get("posting_status") not in (storage.POSTING_STATUS_OPEN, storage.POSTING_STATUS_CLOSED):
        record["posting_status"] = storage.POSTING_STATUS_UNKNOWN
        record["posting_checked_at"] = checked_at


def set_status(record: dict, status: str) -> bool:
    if status not in storage.MATCH_STATUS_OPTIONS:
        raise ValueError(f"Unknown match status: {status!r}")
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    records[idx]["match_status"] = status
    storage.save_matched(records)
    return True


def tracked_elsewhere(record: dict) -> str | None:
    """Where this match is already tracked - "saved" or "applied" - or None
    if it isn't tracked anywhere yet. The view checks this before calling
    save_to_saved_jobs/apply_to_applied_jobs, so it can put the choice to
    the user (via a dialog) instead of those functions silently deciding
    anything on their own."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return None
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    return where if where in ("saved", "applied") else None


def mark_status_from_reality(record: dict) -> bool:
    """Correct a match's status tag to reflect where it's actually already
    tracked (Saved or Applied), without copying or duplicating anything.
    This is the "keep it where it is" choice when the user resolves a
    tracked_elsewhere conflict."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    if where not in ("saved", "applied"):
        return False
    records[idx]["match_status"] = storage.MATCH_STATUS_SAVED if where == "saved" else storage.MATCH_STATUS_APPLIED
    storage.save_matched(records)
    return True


def save_to_saved_jobs(record: dict, force: bool = False) -> bool:
    """Copy a match into Saved Jobs (keeping its description and fit
    score, so "Calculate fit" there doesn't redo the work) and mark the
    match Saved. Writes and changes nothing, returning False, when the
    posting is already tracked (Saved or Applied) and `force` isn't set -
    the caller must have checked tracked_elsewhere() first and let the
    user decide, via mark_status_from_reality() or force=True, rather than
    this guessing on its own.

    A posting already tracked as Applied is never copied here, even with
    force=True: Applied -> Saved is a backward stage move (the user is
    further along than "merely saved"), and nothing should be able to
    force that - mark_status_from_reality() is the only way to resolve
    that conflict. Already being in Saved is never force-able either way,
    for the mirror-image reason: there's nothing to move, and forcing it
    would just append a second, stale-from-the-match Saved record that
    shadows (without replacing) the real one's own edits - mark_status_
    from_reality() (sync the label, no copy) is the right tool there too."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    if where in ("saved", "applied"):
        return False

    saved = storage.load_saved()
    source_line = f"Found via {match.get('source', '')}"
    if match.get("source_detail"):
        source_line += f": {match['source_detail']}"
    saved.append({
        "company": match.get("company", ""),
        "title": match.get("title", ""),
        "link": match.get("link", ""),
        "location": match.get("location", ""),
        "salary": match.get("salary", ""),
        # Carries over whatever was actually established for this match -
        # never reset to Open, which would silently erase a real Closed/
        # Unknown confirmation the moment it's saved.
        "posting_status": match.get("posting_status") or storage.POSTING_STATUS_OPEN,
        "posting_checked_at": match.get("posting_checked_at", ""),
        "date_saved": dt.date.today().isoformat(),
        "notes": source_line,
        "description": match.get("description", ""),
        "fit_score": match.get("fit_score"),
        "fit_notes": match.get("fit_notes", ""),
        "fit_matched": match.get("fit_matched", ""),
        "fit_required_gaps": match.get("fit_required_gaps", ""),
        "fit_preferred_gaps": match.get("fit_preferred_gaps", ""),
        "fit_unknowns": match.get("fit_unknowns", ""),
        "required_years_min": match.get("required_years_min"),
    })
    storage.save_saved(saved)
    records[idx]["match_status"] = storage.MATCH_STATUS_SAVED
    storage.save_matched(records)
    return True


def apply_to_applied_jobs(record: dict, force: bool = False) -> bool:
    """Copy a match straight into Applied Positions - skipping Saved Jobs -
    for when the user already applied to this posting outside the app, and
    mark the match Applied. Writes and changes nothing, returning False,
    when the posting is already tracked (Saved or Applied) and `force`
    isn't set - see save_to_saved_jobs for why this doesn't guess on its
    own which bucket is right. Already being in Applied is never force-able
    either way: there's nothing to move, only a duplicate Applied record to
    avoid creating.

    Forcing from "saved" moves the existing Saved Jobs record rather than
    copying the Matching Jobs one - not just because Saved -> Applied is a
    forward move for one real job, not two separate tracked postings, but
    because the Saved record, not the older match, is the one that may
    carry the user's own edits since it was saved (a corrected salary or
    description, recruiter notes, a fit score/notes recalculated there) -
    rebuilding the Applied record from the stale match instead silently
    discarded all of that, a bug this fixed."""
    records = storage.load_matched()
    idx = _find_index(records, record)
    if idx is None:
        return False
    match = records[idx]
    others = [r for i, r in enumerate(records) if i != idx]
    where = find_tracked(match, matched=others)
    if where == "applied":
        return False
    if where == "saved" and not force:
        return False

    saved, saved_idx, source = None, None, match
    if where == "saved":
        saved = storage.load_saved()
        # _find_corresponding, not _find_index's plainer company+title
        # fallback - see its own docstring for why. If the record
        # find_tracked() just told us is "saved" can't actually be found
        # here, stop rather than create a duplicate Applied record while
        # leaving the real Saved one untouched.
        saved_idx = _find_corresponding(saved, match)
        if saved_idx is None:
            return False
        source = saved[saved_idx]

    applied = storage.load_applied()
    today = dt.date.today().isoformat()
    if source is match:
        notes = f"Found via {match.get('source', '')}"
        if match.get("source_detail"):
            notes += f": {match['source_detail']}"
        date_saved = today
    else:
        # The Saved record's own notes/date_saved, not freshly regenerated
        # from the match - regenerating here would overwrite whatever the
        # user actually wrote in Saved Jobs (recruiter notes, etc.) with a
        # generic "Found via ..." line, and backdate when it was really
        # first saved to today.
        notes = source.get("notes", "")
        date_saved = source.get("date_saved") or today
    applied.append({
        "company": source.get("company", ""),
        "title": source.get("title", ""),
        "link": source.get("link", ""),
        "location": source.get("location", ""),
        "salary": source.get("salary", ""),
        "date_saved": date_saved,
        "date_applied": today,
        "status": "Applied",
        "rejected_from_stage": "",
        "notes": notes,
        "call_notes": "",
        "description": source.get("description", ""),
        "fit_score": source.get("fit_score"),
        "fit_notes": source.get("fit_notes", ""),
        "fit_matched": source.get("fit_matched", ""),
        "fit_required_gaps": source.get("fit_required_gaps", ""),
        "fit_preferred_gaps": source.get("fit_preferred_gaps", ""),
        "fit_unknowns": source.get("fit_unknowns", ""),
        "required_years_min": source.get("required_years_min"),
    })
    storage.save_applied(applied)
    # Only remove the old Saved record once the Applied one is actually
    # written and saved - doing this first (as an earlier version of this
    # fix did) meant a failure writing Applied left the job in neither
    # bucket, with only the rolling backup copy to recover it from.
    if saved is not None:
        saved.pop(saved_idx)
        storage.save_saved(saved)
    records[idx]["match_status"] = storage.MATCH_STATUS_APPLIED
    storage.save_matched(records)
    return True


def score_matches(
    records_to_score: list[dict], on_progress=None, model: str = ollama_client.DEFAULT_MODEL
) -> tuple[list[str], int]:
    """Fit-score each given match against the resume with the same prompt
    Saved Jobs uses, saving after each one so a failure mid-batch keeps
    earlier results. Returns (error messages, count actually scored) -
    the count is tracked separately from len(records_to_score) - len(errors)
    because the no-resume case returns a single error for the whole batch
    without attempting any record, so that arithmetic would otherwise count
    every unattempted record as scored."""
    resume_text = storage.load_resume()
    if not resume_text.strip():
        return ["Add your resume on the Profile page first - fit is scored against it."], 0
    errors = []
    scored = 0
    for n, target in enumerate(records_to_score):
        if on_progress:
            on_progress(n, len(records_to_score), target)
        try:
            result = fit_analysis.analyze(resume_text, target, model=model)
        except ollama_client.OllamaError as exc:
            errors.append(f"{target.get('company', '?')}: {exc}")
            continue
        records = storage.load_matched()
        idx = _find_index(records, target)
        if idx is None:
            # Removed (dismissed, saved, applied...) by someone/something
            # else between this batch starting and this record's turn - the
            # score was computed but has nowhere to be written. Report it
            # like any other failure so the scored count doesn't count this
            # record as scored when nothing was actually saved for it.
            errors.append(f"{target.get('company', '?')}: no longer in Matching Jobs - skipped")
            continue
        records[idx].update(result)
        storage.save_matched(records)
        scored += 1
    return errors, scored


def gmail_alert_candidates(
    service=None, newer_than_days: int = 14, max_results: int = 20, on_progress=None
) -> tuple[list[dict], list[str]]:
    """Turn recent LinkedIn/Glassdoor job-alert emails into candidates.
    Reuses Mail Inbox's own pieces: the same alert query, the same
    subject-first field extraction, and the same one-message body read to
    pull out the posting link. Returns (candidates, errors).

    Deliberately doesn't pass build_new_opportunities_query any companies
    to exclude by subject - unlike Mail Inbox's own _scan_opportunities,
    which has no further dedup and so excludes by company there to avoid
    clutter, every candidate this returns still goes through
    add_candidates()'s own find_tracked() posting-level dedup (by link,
    falling back to company+title) before being added. Excluding a whole
    company by subject here, instead, silently hid a second, genuinely new
    and untracked role at a company already tracked for a different one -
    the alert for it was never even fetched to get the chance to be
    compared posting-by-posting."""
    service = service or gmail_client.get_service()
    query = gmail_client.build_new_opportunities_query(newer_than_days=newer_than_days)
    messages = gmail_client.search_messages(query, service=service, max_results=max_results)
    candidates, errors = [], []
    for n, msg in enumerate(messages):
        if on_progress:
            on_progress(n, len(messages), msg)
        try:
            fields = job_extract.extract_opportunity_fields(msg["subject"], msg["snippet"])
        except ollama_client.OllamaError as exc:
            errors.append(f"{msg['subject']}: {exc}")
            continue
        try:
            link = gmail_client.get_message_link(
                msg["id"], service=service, company=fields["company"], title=fields["title"]
            )
        except Exception as exc:
            # A real failure reading/parsing this one message (expired
            # token, rate limit, a malformed payload) - not the same as
            # get_message_link's own "no link found in this body" (which
            # it returns as "", not an exception). One bad message must
            # not stop the whole scan, but swallowing this into the same
            # "" as a genuine non-match - with no trace anywhere - used to
            # leave a card with a dead "Open posting" button and no
            # indication anything went wrong. Report it instead.
            errors.append(f"{msg['subject']}: {exc}")
            link = ""
        candidates.append({**fields, "link": link, "source_detail": msg["subject"]})
    return candidates, errors


def search_queries(profile: dict) -> list[str]:
    """One Google Jobs query per target title, with the profile's keywords
    appended - e.g. "Backend Engineer Python AI agents" - plus, for each
    configured target company, one query per title scoped to that company
    (or just the company name when no titles are set) - e.g. "Acme Corp
    Backend Engineer Python AI agents". The company queries are additional
    to, not a replacement for, the title-only ones: they narrow the search
    to specific companies the user wants to track, not just broaden it."""
    keywords = " ".join(k.strip() for k in profile.get("keywords", []) if k.strip())
    titles = [t.strip() for t in profile.get("titles", []) if t.strip()]
    companies = [c.strip() for c in profile.get("companies", []) if c.strip()]
    queries = [f"{t} {keywords}".strip() for t in titles]
    for company in companies:
        if titles:
            queries.extend(f"{company} {t} {keywords}".strip() for t in titles)
        else:
            queries.append(f"{company} {keywords}".strip())
    return queries
