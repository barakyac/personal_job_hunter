#!/usr/bin/env python3
"""Record the careers-page URL for a target company - see the
find-matching-jobs skill's "Target companies" step. Lets a repeat search
for that company open its own job board directly instead of running a
generic "<company> jobs" search again. Never hand-edit
data/match_profile.json for this.

    python scripts/set_company_careers_url.py --company "Acme Corp" \
        --url https://boards.greenhouse.io/acme
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import storage


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--company", required=True)
    parser.add_argument("--url", required=True)
    args = parser.parse_args(argv)

    profile = storage.load_match_profile()
    if args.company not in profile["companies"]:
        print(f"{args.company!r} isn't in your target companies - add it on the Matching Jobs page first.")
        return

    url = args.url.strip()
    urls = {**profile["company_careers_urls"], args.company: url}
    try:
        storage.save_match_profile({**profile, "company_careers_urls": urls})
    except OSError as exc:
        print(f"Could not save: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"{args.company}: careers URL set to {url}")


if __name__ == "__main__":
    main()
