#!/usr/bin/env python3
"""Move a tracked posting's Applied-pipeline status - e.g. record a
rejection email for an application - without hand-editing
applied_positions.json: that would skip the Rejected bookkeeping
(rejected_from_stage) the Mail view's own suggestion-approval sets, and -
for a posting that was never explicitly marked Applied in this app - would
leave a stale Matched/Saved record of the same job lying around instead of
promoting it.

    python scripts/update_application_status.py --company Acme --title "Backend Engineer" \
        --link https://acme.example/jobs/1 --status Rejected

If the posting is only a Matched candidate or a Saved Job so far (the user
applied outside this app and it was never moved to Applied Positions in
here), pass --force to promote it into Applied Positions first, then apply
the status:

    python scripts/update_application_status.py --company Acme --status Rejected --force
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import job_matching, storage


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--company", required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--link", default="")
    parser.add_argument("--status", required=True, choices=storage.STATUS_OPTIONS)
    parser.add_argument(
        "--force",
        action="store_true",
        help="promote a Matched or Saved posting into Applied Positions first, if it isn't tracked there yet",
    )
    args = parser.parse_args(argv)

    ok = job_matching.set_application_status(
        args.company,
        args.status,
        title=args.title,
        link=args.link,
        force=args.force,
    )
    if not ok:
        hint = "" if args.force else " (pass --force to promote it from Matched/Saved first)"
        print(f"Could not update {args.company!r}: not found in Applied Positions{hint}.")
        return

    print(f"{args.company}: status={args.status}")


if __name__ == "__main__":
    main()
