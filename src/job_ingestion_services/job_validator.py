"""Validates and normalizes incoming job candidates - no file writes, no
external API/network calls. JobIngestionService calls this to decide
whether a candidate is keepable and, if so, what the stored record should
look like; it never builds a record or applies a filter itself.

Each destination (Matching Jobs, Saved Jobs, Applied Positions) gets its
own required-field rule and its own record-shape defaults, since what
"valid" and "complete" mean differs by destination - see
validate_match_candidate/validate_destination_candidate and
build_matched_record/build_saved_record/build_applied_record. Experience/
exclusion filters (passes_profile_filters, passes_experience_filter) are
discovery-only - JobIngestionService never applies them to a manual Saved/
Applied addition.
"""

import datetime as dt
import re
from typing import Any

from src import storage
from src.job_ingestion_services._text import to_number, to_text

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
    re.compile(r"(\d{1,2})\s*\+\s*years?", re.IGNORECASE),  # "5+ years"
    re.compile(r"\+\s*(\d{1,2})\s*years?", re.IGNORECASE),  # "+5 years" (leading plus)
    re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*\+?\s*years?", re.IGNORECASE),
    re.compile(r"(?:minimum(?:\s+of)?|at least|min\.?)\s*(\d{1,2})\s*years?", re.IGNORECASE),
    re.compile(r"(\d{1,2})\s*years?\s+of\s+(?:\w+\s+){0,3}experience\b", re.IGNORECASE),
]
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.;\n])\s+")


class JobValidator:
    """Stateless - a plain instance is all callers need; JobIngestionService
    holds one as `self.validator`, and the Saved/Applied entry points reuse
    that same instance's build_saved_record/build_applied_record as the
    record-builder they pass into ingest_tracked_record."""

    # -- Matching Jobs: candidate validity and record shape ------------

    def validate_match_candidate(self, candidate: dict) -> str | None:
        """None when keepable, else a reason - currently only "invalid": a
        candidate needs a company plus either a title or a link to be
        kept. A company with neither has nothing JobIdentityMatcher.find_
        tracked()/a UI row key can key off of, so two such candidates
        would be indistinguishable from each other rather than merely
        unscoreable.

        Checks `candidate` is even a dict, and reads each field through
        to_text(), first - a malformed candidate (not a dict at all, or
        one with company=123 or title=["Engineer"] instead of a string)
        is "invalid" just like a missing field, never an AttributeError
        that would abort the whole import over one bad candidate."""
        if not isinstance(candidate, dict):
            return "invalid"
        has_company = bool(to_text(candidate.get("company")).strip())
        has_identity_field = bool(to_text(candidate.get("title")).strip()) or bool(
            to_text(candidate.get("link")).strip()
        )
        if not has_company or not has_identity_field:
            return "invalid"
        return None

    def build_matched_record(self, candidate: dict, source: str) -> dict:
        """Matching Jobs' own field defaults for a brand-new record. A
        source label alone (which script/flow added this) never
        establishes that a posting is open - that used to be inferred for
        MATCH_SOURCE_LINKEDIN/MATCH_SOURCE_GOOGLE_CLAUDE on the theory
        that the find-matching-jobs skill always checks the posting
        first, but the data itself carried no proof that happened for
        *this* candidate. posting_status now only ever comes from an
        explicit confirmation the candidate itself carries - the skill
        (or any other caller that actually checked) sets posting_status/
        posting_checked_at directly on the candidate dict it hands in,
        and that explicit value is copied straight through by the
        MATCHED_COLUMNS loop below. Anything else defaults to Unknown,
        regardless of source.

        Every text column is read through to_text() the same way build_
        saved_record/build_applied_record do, so a malformed field (a list,
        a dict, ...) becomes "" rather than being stored verbatim - in
        particular, a non-string posting_status can never bypass the
        Unknown default below. fit_score/required_years_min are the two
        numeric columns and go through to_number() instead, for the same
        reason: a candidate reaching this method isn't necessarily
        internal-only data (scripts/add_match.py --json loads one straight
        from a file, unfiltered), so a malformed value here (a list,
        dict, or string) must become None rather than being stored
        verbatim too. required_years_min is left at its "" default when
        absent/malformed; fit_score is set separately below, deliberately
        to None (not "") in both of those cases - unscored-vs-scored
        callers (_fit_score_sort_key, the Saved/Matching Jobs UIs) already
        treat None and "" the same way, but score_matches's own tests pin
        None specifically for a not-yet-scored match."""
        record: dict[str, Any] = {col: "" for col in storage.MATCHED_COLUMNS}
        for col in storage.MATCHED_COLUMNS:
            if col == "fit_score":
                continue
            if col in storage.NUMERIC_COLUMNS:
                value = to_number(candidate.get(col))
                if value is not None:
                    record[col] = value
            else:
                record[col] = to_text(candidate.get(col)).strip()
        record["fit_score"] = to_number(candidate.get("fit_score"))
        record["source"] = record["source"] or source
        record["date_found"] = record["date_found"] or dt.date.today().isoformat()
        record["match_status"] = storage.MATCH_STATUS_NEW
        if not record["posting_status"]:
            record["posting_status"] = storage.POSTING_STATUS_UNKNOWN
        return record

    # -- Discovery filters - Matching Jobs only. JobIngestionService
    # never calls these for a manual Saved/Applied addition. -----------

    def passes_profile_filters(self, candidate: dict, profile: dict) -> bool:
        """Drop a candidate whose title hits one of the profile's exclude
        keywords (e.g. "senior", "frontend", "team lead"). Title-only,
        deliberately: a description is full of incidental mentions that
        don't describe the role itself (a Backend Engineer posting that
        happens to say "reports to the Team Lead", or "mentor Jr
        engineers as a Senior member of the team") - matching against the
        whole text excluded otherwise-good, in-range candidates on
        exactly this kind of false positive."""
        excludes = [self._norm(k) for k in profile.get("exclude_keywords", []) if self._norm(k)]
        if not excludes:
            return True
        haystack = self._norm(candidate.get("title", ""))
        return not any(self._keyword_in_title(k, haystack) for k in excludes)

    def _keyword_in_title(self, keyword: str, haystack: str) -> bool:
        """Whole-word/phrase match, not a plain substring: a bare "c" must
        not hit "Backend" or "Agentic". \\b doesn't work here since it's
        defined around \\w, which excludes "+" - "c++" would never see a
        boundary right after its trailing "+". Match on alphanumeric
        adjacency instead, so "c++" and "c" both match only when not
        glued to a letter or digit on either side."""
        pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])"
        return re.search(pattern, haystack) is not None

    def _norm(self, text) -> str:
        return re.sub(r"\s+", " ", to_text(text).strip().lower())

    def _clause_spans(self, sentence: str) -> list[tuple[int, int]]:
        """The comma- or newline-separated clauses of one sentence, as
        (start, end) offsets into it. Newlines count as clause breaks too,
        not just commas - a bulleted requirements list ("4+ years of X\nY
        - Advantage") has no commas at all, so without this an unrelated
        "Advantage" bullet further down would poison every other bullet
        in the same block into looking preference-scoped."""
        spans, pos = [], 0
        for m in _CLAUSE_SPLIT_RE.finditer(sentence):
            spans.append((pos, m.start()))
            pos = m.end()
        spans.append((pos, len(sentence)))
        return spans

    def extract_required_years(self, description: str) -> int | None:
        """The posting's stated *overall* required minimum years of
        experience, or None when it isn't stated or isn't clear enough to
        say. Deliberately narrow, not a general NLP reading of the
        posting:

        - Only counts a mention clause-scoped away from preference
          markers ("preferred", "nice to have", "a plus", ...) - those
          describe what's wanted, not what's required. Scoped to the
          comma-separated clause containing the match, not the whole
          sentence, so a sentence that states the overall requirement in
          one clause and a separate preferred add-on in another ("6+
          years of backend experience required, with 2+ years of
          Kubernetes preferred") still counts the first clause's figure -
          a bug this fixed: the preference check used to run over the
          whole sentence and threw away the earlier, clearly-required
          figure.
        - Only counts a mention not locally scoped to one named
          technology ("5+ years focused on .NET Core/C#" is about .NET,
          not the role as a whole) - checked in a window around the
          match, not the whole sentence, so an earlier *overall* figure
          in the same sentence (as in "6+ years of software development
          experience, with at least 5+ years focused on .NET Core/C#") is
          still counted even though a later clause in that same sentence
          is tech-scoped.
        - For a range ("3-5 years"), only the lower bound is used - the
          configured bounds compare against the posting's minimum, not
          its maximum.
        - Picks whichever qualifying mention appears first in reading
          order, on the assumption postings state the headline
          requirement before any narrower caveat.
        - Drops the entire section under a heading qualified by
          "preferred"/"bonus"/"nice-to-have"/etc ("Preferred
          qualifications:") wherever it falls - not just when a later,
          unqualified heading exists to fall back on: a qualified
          heading's own section is never the posting's actual ask, so a
          figure under it (even as the *only* heading in the text) must
          never be read as required just because nothing else was left
          to exclude it. Then ignores everything before the first
          surviving (unqualified) heading, if any, dropping any "About
          us" preamble the same way. See _REQUIREMENTS_HEADING_RE and
          _HEADING_QUALIFIER_RE.
        """
        if not description:
            return None
        headings = list(_REQUIREMENTS_HEADING_RE.finditer(description))
        if headings:
            kept, cursor = [], 0
            for i, heading in enumerate(headings):
                line_start = description.rfind("\n", 0, heading.start()) + 1
                if _HEADING_QUALIFIER_RE.search(description[line_start : heading.start()]):
                    section_end = headings[i + 1].start() if i + 1 < len(headings) else len(description)
                    kept.append(description[cursor : heading.start()])
                    cursor = section_end
            kept.append(description[cursor:])
            description = "".join(kept)
            remaining_heading = _REQUIREMENTS_HEADING_RE.search(description)
            if remaining_heading:
                description = description[remaining_heading.start() :]
        best_years, best_pos, offset = None, None, 0
        for sentence in _SENTENCE_SPLIT_RE.split(description):
            sentence_start = offset
            offset += len(sentence) + 1
            clause_spans = self._clause_spans(sentence)
            for pattern in _EXPERIENCE_YEARS_PATTERNS:
                for m in pattern.finditer(sentence):
                    clause_start, clause_end = next((s, e) for s, e in clause_spans if s <= m.start() < e)
                    if _EXPERIENCE_PREFERENCE_MARKERS_RE.search(sentence[clause_start:clause_end]):
                        continue
                    window = sentence[max(0, m.start() - 60) : m.end() + 20]
                    if _EXPERIENCE_TECH_SCOPE_MARKERS_RE.search(window):
                        continue
                    absolute_pos = sentence_start + m.start()
                    if best_pos is None or absolute_pos < best_pos:
                        best_years, best_pos = int(m.group(1)), absolute_pos
        return best_years

    def passes_experience_filter(self, candidate: dict, profile: dict) -> tuple[bool, int | None, str]:
        """Whether a candidate's stated required experience fits the
        profile's configured (min, max) years bounds, inclusively.
        Returns (passes, required_years, reason) - reason is only
        meaningful when passes is False, for the caller to report *why*:

        - "" when there's no active filter (both bounds unset) - always
          passes.
        - "out_of_range" when a required-years figure was found but falls
          outside the configured bounds.
        - "ambiguous_or_missing" when the filter is active, the posting
          *has* a description, but its required years couldn't be
          determined from it - never silently included or silently
          dropped without a reason, since neither "assume it fits" nor
          "assume it doesn't" is actually true here.

        A candidate with no description at all (Gmail job-alert emails
        never carry one) always passes regardless of the filter: unlike a
        real posting whose text simply doesn't mention years, there's no
        text here to have been ambiguous about, so there's nothing to
        judge the candidate against. Treating that the same as
        "ambiguous" would silently drop every Gmail-sourced candidate the
        moment an experience filter is configured.
        """
        min_years = profile.get("min_experience_years")
        max_years = profile.get("max_experience_years")
        if min_years is None and max_years is None:
            return True, None, ""
        description = to_text(candidate.get("description")).strip()
        if not description:
            return True, None, ""
        required = self.extract_required_years(description)
        if required is None:
            return False, None, "ambiguous_or_missing"
        lo = min_years if min_years is not None else 0
        hi = max_years if max_years is not None else float("inf")
        if lo <= required <= hi:
            return True, required, ""
        return False, required, "out_of_range"

    # -- Saved Jobs / Applied Positions: candidate validity and record
    # shape. Deliberately much looser than Matching Jobs - these are
    # additions someone (the user, or Claude on their behalf) has already
    # decided to track, not discovery candidates to be screened, so only
    # a company is required and no discovery filter ever applies to them.
    # -------------------------------------------------------------------

    def validate_destination_candidate(self, candidate: dict) -> str | None:
        """None when keepable, else "invalid" - Saved Jobs and Applied
        Positions require a company, with one exception: a candidate
        carrying a non-empty "recruiter" is kept even with no company, since
        a headhunter can reach out about a confidential/unnamed search
        before ever naming the company, and recruiter is itself enough to
        identify the lead and follow up on later - there's nothing else
        here (no link, no description) that this record could otherwise be
        found or recognized by. Saved Jobs candidates never carry a
        "recruiter" field (nothing in that flow sets one), so this
        exception only ever applies in practice to an Applied Positions
        addition - still checked generically here rather than gated on
        `destination`, consistent with everything else in this method.

        Same malformed-input guard as validate_match_candidate: not a dict,
        or company/recruiter isn't a string, is "invalid" rather than a
        crash."""
        if not isinstance(candidate, dict):
            return "invalid"
        if to_text(candidate.get("company")).strip():
            return None
        if to_text(candidate.get("recruiter")).strip():
            return None
        return "invalid"

    def build_saved_record(self, candidate: dict) -> dict:
        """Saved Jobs' own field defaults for a brand-new record - every
        ingestion path for this destination (the "Add job" popover, the
        Gmail opportunity flow, scripts/add_entry.py) builds its
        candidate dict with whatever it already knows (company, title,
        link, notes, description, ...) and gets the rest defaulted the
        same way here. A posting defaults to Unknown, never Open, unless
        the candidate carries an explicit posting_status - nothing about
        adding a position (an email, a pasted link, a manual form) is
        itself proof the posting is still accepting applications.
        posting_checked_at defaults to "" the same way, carried through
        only when the candidate explicitly set it - kept consistent with
        build_matched_record's generic MATCHED_COLUMNS copy-through.

        Only ever called after validate_destination_candidate has passed,
        which only covers company - every field here, not just company, is
        read through to_text(), so a malformed one (a list, a number, ...)
        becomes "" rather than an AttributeError, or - for posting_status -
        rather than silently bypassing the Unknown default a non-string
        truthy value would otherwise slip past."""
        today = dt.date.today().isoformat()
        return {
            "company": to_text(candidate.get("company")).strip(),
            "title": to_text(candidate.get("title")).strip(),
            "link": to_text(candidate.get("link")).strip(),
            "location": to_text(candidate.get("location")).strip(),
            "salary": to_text(candidate.get("salary")).strip(),
            "posting_status": to_text(candidate.get("posting_status")) or storage.POSTING_STATUS_UNKNOWN,
            "posting_checked_at": to_text(candidate.get("posting_checked_at")),
            "date_saved": to_text(candidate.get("date_saved")) or today,
            "notes": to_text(candidate.get("notes")),
            "description": to_text(candidate.get("description")),
        }

    def build_applied_record(self, candidate: dict) -> dict:
        """Applied Positions' own field defaults for a brand-new record -
        see build_saved_record: every field here is read through to_text()
        the same way. Defaults to today's date and the pipeline's baseline
        "Applied" stage, both overridable by the candidate (e.g. a user-
        chosen initial stage, or an email's own received date).

        "source" (how this application came about - Direct, Headhunter /
        Recruiter, Referral, Other) defaults to "" rather than "Direct":
        nothing about a candidate reaching this method (an email, a pasted
        link, a bare manual add) is itself proof of which channel it came
        through, so an unspecified source stays unspecified instead of
        being guessed. "recruiter" (who reached out, free text) only ever
        means something once a source is set, but is still read through the
        same way regardless, so a malformed value can't slip past as
        anything but ""."""
        today = dt.date.today().isoformat()
        return {
            "company": to_text(candidate.get("company")).strip(),
            "title": to_text(candidate.get("title")).strip(),
            "link": to_text(candidate.get("link")).strip(),
            "location": to_text(candidate.get("location")).strip(),
            "salary": to_text(candidate.get("salary")).strip(),
            "date_saved": to_text(candidate.get("date_saved")),
            "date_applied": to_text(candidate.get("date_applied")) or today,
            "status": to_text(candidate.get("status")) or "Applied",
            "rejected_from_stage": to_text(candidate.get("rejected_from_stage")),
            "source": to_text(candidate.get("source")),
            "recruiter": to_text(candidate.get("recruiter")).strip(),
            "notes": to_text(candidate.get("notes")),
            "call_notes": to_text(candidate.get("call_notes")),
            "description": to_text(candidate.get("description")),
        }
