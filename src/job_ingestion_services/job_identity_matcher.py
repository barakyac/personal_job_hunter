"""Posting-identity rules: canonicalizing job links and deciding whether
two candidate postings are the same real job, across whichever record
lists the caller hands in.

No file or network I/O of any kind - every method here is a pure function
of its arguments. The caller (JobIngestionService, or job_matching.py's
own lifecycle operations, which load via storage.py) is always the one
that reads the record lists; this class only ever compares what it's
given.
"""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.job_ingestion_services._text import norm_text, to_text

# LinkedIn job links come in several shapes for the same posting
# (/jobs/view/<id>/, /comm/jobs/view/<id>?trackingId=..., ?currentJobId=<id>
# on the recommendations page). The numeric id is the only stable part.
_LINKEDIN_JOB_ID_RE = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d+)", re.IGNORECASE)
_LINKEDIN_CURRENT_JOB_RE = re.compile(r"[?&]currentJobId=(\d+)", re.IGNORECASE)

# Query params that only track where a click came from - never part of
# which posting a link points at.
_TRACKING_PARAMS = {"trackingid", "refid", "trk", "utm_source", "utm_medium", "utm_campaign", "utm_term",
                    "utm_content", "lipi", "midtoken", "midsig", "eid", "otptoken", "ref", "src", "source"}


class JobIdentityMatcher:
    """Stateless - a plain instance is all callers need (no constructor
    arguments, no dependency-injection container); JobIngestionService
    holds one as `self.identity_matcher`."""

    def canonicalize_link(self, link) -> str:
        """A comparable form of a job link, so the same posting found by
        two sources (a Gmail alert's /comm/ tracking link and Claude's
        /jobs/view/ link, say) is recognized as one. A malformed `link`
        (not a string) is treated as empty rather than raising, so one
        bad candidate can't crash a whole dedup pass."""
        link = to_text(link).strip()
        if not link:
            return ""
        match = _LINKEDIN_JOB_ID_RE.search(link) or _LINKEDIN_CURRENT_JOB_RE.search(link)
        if match and "linkedin.com" in link.lower():
            return f"https://www.linkedin.com/jobs/view/{match.group(1)}/"
        parts = urlsplit(link)
        query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k.lower() not in _TRACKING_PARAMS])
        host = parts.netloc.lower().removeprefix("www.")
        return urlunsplit((parts.scheme.lower() or "https", host, parts.path.rstrip("/"), query, ""))

    def identity_key(self, record: dict) -> tuple[str, str]:
        """A record's (company, title) identity, normalized for
        comparison. Deliberately never used alone by a caller to call two
        postings the same - company alone is nowhere near specific enough
        (one company can have many open roles), and even company+title is
        only ever a fallback for when neither record has a real link to
        compare instead - see find_tracked, or company_or_title_tracked
        for the one deliberately looser policy this class does expose."""
        return norm_text(record.get("company", "")), norm_text(record.get("title", ""))

    def company_or_title_tracked(
        self, company: str, title: str, saved: list[dict], applied: list[dict]
    ) -> bool:
        """True if this company+title is already in Saved or Applied
        Positions (case-insensitive). Deliberately keyed on company+title,
        not company alone - a company-only check is wrong here: an
        application-confirmation email is itself proof a specific job was
        applied to, and a company having some other role Saved or Applied
        doesn't mean *this* role is tracked (observed live: a company had
        one role Saved, and a separate application-confirmation email for
        an unrelated role was silently dropped as "already tracked").

        Falls back to the company-only check when `title` is blank - a
        referral or confirmation email's subject+snippet doesn't always
        name a specific role (observed live: a referral naming only the
        company, cut off before any job title), and with no title to
        compare, assuming "different role, so untracked" is the wrong
        direction to guess: it would resurface an already-tracked
        application as new on every scan rather than, at worst, miss a
        second real application to that company that happens to also
        arrive title-less.

        Unlike find_tracked, this never looks at a candidate's link (mail-
        scan callers screen a message before any link lookup has even run
        yet) and doesn't skip a company+title match just because the two
        sides' links conflict - a deliberately looser, scan-time pre-
        filter, not the write-time authority (see JobIngestionService.
        ingest_tracked_record, which goes through find_tracked instead and
        has the final say). Scoped to Saved/Applied only, same as that
        write-time check, since a posting only sitting in Matching Jobs
        isn't a reason to treat this email as already tracked."""
        company_norm, title_norm = self.identity_key({"company": company, "title": title})
        if not company_norm:
            return False
        company_records = [
            r for records in (saved, applied) for r in records if self.identity_key(r)[0] == company_norm
        ]
        if not company_records:
            return False
        if not title_norm:
            return True
        return any(self.identity_key(r)[1] == title_norm for r in company_records)

    def find_tracked(
        self, candidate: dict, matched: list[dict], saved: list[dict], applied: list[dict]
    ) -> str | None:
        """Where this candidate already lives: "saved", "applied",
        "matched", or None. Matches by canonical link first, then by
        company + title - but only when at least one side has no link to
        go by. Two records that each carry a real, different link are two
        distinct postings (one company can have several open roles with
        the same title), not a duplicate of each other, however alike
        their company+title look. Never matches on company alone.

        Checks "applied" before "saved" - a posting tracked in both (e.g.
        applied to outside the app while an older Saved copy still
        exists) must report the furthest-along bucket, never the earlier
        one: callers use this to decide what a match's status tag should
        say, and reporting "saved" here would let an already-applied
        posting get relabeled backward - see this project's rule that a
        status move never regresses to an earlier pipeline stage."""
        link = self.canonicalize_link(candidate.get("link", ""))
        identity = self.identity_key(candidate)
        has_identity = all(identity)
        groups = [("applied", applied), ("saved", saved), ("matched", matched)]
        for where, records in groups:
            for r in records:
                r_link = self.canonicalize_link(r.get("link", ""))
                if link and r_link == link:
                    return where
                if has_identity and self.identity_key(r) == identity:
                    if link and r_link and r_link != link:
                        continue
                    return where
        return None

    def tracked_identities(self, matched: list[dict], saved: list[dict], applied: list[dict]) -> list[dict]:
        """Every already-tracked posting across the three given lists, as
        a light {where, company, title, link, canonical_link} row - for
        the find-matching-jobs skill to check a search-results listing
        against *before* spending time opening each card. A canonical_link
        match is a certain duplicate (the same posting, however it was
        found); a company+title match alone is only a possible one, since
        one company can open more than one role with the same title. This
        never decides anything on its own - find_tracked() is the real
        authority at write time."""
        rows = []
        for where, records in (("matched", matched), ("saved", saved), ("applied", applied)):
            for r in records:
                rows.append({
                    "where": where,
                    "company": r.get("company", ""),
                    "title": r.get("title", ""),
                    "link": r.get("link", ""),
                    "canonical_link": self.canonicalize_link(r.get("link", "")),
                })
        return rows

    def _find(self, records: list[dict], candidate: dict, *, require_identity: bool) -> int | None:
        """Shared two-pass lookup behind find_index/find_corresponding: a
        full canonical-link pass over every record always runs first,
        before any company+title fallback is even considered - never
        interleaved record-by-record with the fallback check, so a
        record earlier in the list that merely shares a company+title can
        never shadow a later record that actually carries `candidate`'s
        real link. The fallback pass itself still skips a company+title
        match whose own link conflicts with `candidate`'s: two distinct
        records can legitimately share a company+title (a second open
        role, or the same job saved twice, once with a link and once
        without), and blindly returning the first one found could
        silently relocate a reloaded lookup onto the wrong record.

        `require_identity` is the one behavioral difference between the
        two public callers: find_corresponding sets it True so two
        records with neither company nor title set don't spuriously
        "match" across two different lists; find_index sets it False so a
        bare company+"" record (an Untitled, link-less record looking
        itself up after a reload) can still find itself."""
        link = self.canonicalize_link(candidate.get("link", ""))
        if link:
            for i, r in enumerate(records):
                if self.canonicalize_link(r.get("link", "")) == link:
                    return i
        identity = self.identity_key(candidate)
        if require_identity and not all(identity):
            return None
        for i, r in enumerate(records):
            r_link = self.canonicalize_link(r.get("link", ""))
            if link and r_link and r_link != link:
                continue
            if self.identity_key(r) == identity:
                return i
        return None

    def find_index(self, records: list[dict], record: dict) -> int | None:
        """Locate `record` within its own list (normally unique) - a
        plainer company+title fallback than find_corresponding's: still
        allows a bare company+"" match (an Untitled, link-less record
        looking itself up after a reload, this method's own common case),
        which find_corresponding deliberately refuses. See _find for the
        shared two-pass lookup both methods use."""
        return self._find(records, record, require_identity=False)

    def find_corresponding(self, records: list[dict], candidate: dict) -> int | None:
        """Find the one record in `records` (a *different* list, e.g.
        Saved Jobs) that corresponds to `candidate` - the same two-pass
        lookup find_index uses (see _find), but requires a non-empty
        company+title for the fallback, unlike find_index, so two
        records with neither set don't spuriously "match" across two
        different lists."""
        return self._find(records, candidate, require_identity=True)
