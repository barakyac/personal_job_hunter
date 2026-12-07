#!/usr/bin/env python3
"""Append a saved or applied position to the dashboard's JSON files.

Meant to be invoked by Claude on the user's behalf after fetching a job
posting link and extracting the company/title/description from it, e.g.:

    python scripts/add_entry.py saved --company Acme --title "Backend Engineer" \
        --link https://acme.example/jobs/1 --location Remote --salary "140k" \
        --description "Full job description text from the posting..."

    python scripts/add_entry.py applied --company Acme --title "Backend Engineer" \
        --link https://acme.example/jobs/1 --status Applied --description "..."
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import storage
from src.job_ingestion_services import JobIngestionService

_BUCKET_LABELS = {"saved": "Saved Jobs", "applied": "Applied Positions"}
_ingestion_service = JobIngestionService()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["saved", "applied"])
    parser.add_argument("--company", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--link", default="")
    parser.add_argument("--location", default="")
    parser.add_argument("--salary", default="")
    parser.add_argument("--notes", default="")
    parser.add_argument("--description", default="", help="Full job description text from the posting")
    parser.add_argument("--date-saved", default=None, help="YYYY-MM-DD, defaults to today")
    parser.add_argument("--date-applied", default=None, help="YYYY-MM-DD, applied only, defaults to today")
    parser.add_argument("--status", default="Applied", choices=storage.STATUS_OPTIONS)
    parser.add_argument(
        "--force",
        action="store_true",
        help="add even if already tracked (matched by link, or by company+title when either side has no link)",
    )
    args = parser.parse_args()

    candidate = {
        "company": args.company,
        "title": args.title,
        "link": args.link,
        "location": args.location,
        "salary": args.salary,
        "notes": args.notes,
        "description": args.description,
        "date_saved": args.date_saved,
    }
    if args.kind == "applied":
        candidate["date_applied"] = args.date_applied
        candidate["status"] = args.status

    validator = _ingestion_service.validator
    builder = validator.build_saved_record if args.kind == "saved" else validator.build_applied_record
    result = _ingestion_service.ingest_tracked_record(candidate, args.kind, builder, force=args.force)

    if not result["added"]:
        if result["reason"] == "invalid":
            print("Skipped: --company must not be blank.")
        else:
            bucket = _BUCKET_LABELS.get(result["already_tracked_in"], "tracked positions")
            print(
                f"Skipped: a posting matching this one (by link, or by company+title) is already "
                f"in {bucket}. Use --force to add anyway."
            )
        return

    print(f"Added to {args.kind}: {args.company} - {args.title or '(no title)'}")


if __name__ == "__main__":
    main()
