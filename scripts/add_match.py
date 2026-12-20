#!/usr/bin/env python3
"""Add jobs Claude found (browsing LinkedIn or Google in your Chrome) to the
Matching Jobs page. Skips anything already in Matching Jobs, Saved Jobs or
Applied, and anything hitting the profile's exclude keywords.

One job:

    python scripts/add_match.py --source linkedin --company Acme --title "Backend Engineer" \
        --link https://www.linkedin.com/jobs/view/123/ --location "Tel Aviv" \
        --description "Full job description..." --detail "LinkedIn: Top job picks for you" \
        --confirmed-open --connections

Many at once, from a JSON file holding a list of objects with the same keys
(company, title, link, location, salary, description, source_detail), plus
an optional posting_status/posting_checked_at on any object you've already
opened and confirmed yourself - nothing here infers "open" from --source
alone, so a posting with neither key defaults to Unknown - and an optional
connections key (true/false) for whether you have a LinkedIn connection at
that company; omitted or false either way means no known connection:

    python scripts/add_match.py --source google --json data/agent/matches.json
"""

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import job_matching, storage

SOURCES = {
    "linkedin": storage.MATCH_SOURCE_LINKEDIN,
    "google": storage.MATCH_SOURCE_GOOGLE_CLAUDE,
}


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", choices=sorted(SOURCES), required=True)
    parser.add_argument("--json", help="path to a JSON list of jobs")
    parser.add_argument("--company", default="")
    parser.add_argument("--title", default="")
    parser.add_argument("--link", default="")
    parser.add_argument("--location", default="")
    parser.add_argument("--salary", default="")
    parser.add_argument("--description", default="")
    parser.add_argument("--detail", default="", help="where it was found, e.g. a search query")
    parser.add_argument(
        "--connections",
        action="store_true",
        help="you have a LinkedIn connection at this company (e.g. the job page or company page showed "
        "one). Only applies to a single job given via --company/--link, not --json - set connections "
        "directly on whichever JSON objects it's true for instead.",
    )
    parser.add_argument(
        "--confirmed-open",
        action="store_true",
        help="you personally opened this single --company/--link job and confirmed it's still accepting "
        "applications - stamps it Open with today's date. Without this, it's Unknown (never inferred "
        "from --source). Only applies to a single job given via --company/--link, not --json - set "
        "posting_status/posting_checked_at directly on whichever JSON objects you've confirmed instead.",
    )
    args = parser.parse_args(argv)

    if args.confirmed_open and args.json:
        parser.error(
            "--confirmed-open only applies to a single job via --company/--link, not --json - set "
            "posting_status/posting_checked_at directly on the JSON objects you've confirmed instead"
        )
    if args.connections and args.json:
        parser.error(
            "--connections only applies to a single job via --company/--link, not --json - set "
            "connections directly on whichever JSON objects it's true for instead"
        )

    if args.json:
        try:
            jobs = json.loads(Path(args.json).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            parser.error(f"could not read --json {args.json!r}: {exc}")
        if not isinstance(jobs, list):
            parser.error("--json must contain a list of job objects")
    elif args.company or args.link:
        jobs = [
            {
                "company": args.company,
                "title": args.title,
                "link": args.link,
                "location": args.location,
                "salary": args.salary,
                "description": args.description,
                "source_detail": args.detail,
            }
        ]
        if args.confirmed_open:
            jobs[0]["posting_status"] = storage.POSTING_STATUS_OPEN
            jobs[0]["posting_checked_at"] = dt.date.today().isoformat()
        if args.connections:
            jobs[0]["connections"] = True
    else:
        parser.error("give --json, or at least --company or --link")

    counts = job_matching.add_candidates(jobs, SOURCES[args.source])
    print(
        f"Added {counts['added']} to Matching Jobs; skipped {counts['already_tracked']} already tracked, "
        f"{counts['filtered']} excluded by profile keywords, {counts['experience_filtered']} outside the "
        f"required-experience range, {counts['experience_unknown']} with unclear required experience, "
        f"{counts['invalid']} missing company/link."
    )
    for error in counts.get("score_errors", []):
        print(f"Scoring failed: {error}")
    return counts


if __name__ == "__main__":
    main()
