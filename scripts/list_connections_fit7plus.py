#!/usr/bin/env python3
"""List companies with a known LinkedIn connection, restricted to positions
that are fit score 7+ and still open for applications.

    python scripts/list_connections_fit7plus.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import storage

MIN_FIT_SCORE = 7
OPEN_STATUS = "Open for applications"


def main() -> None:
    rows = [
        r
        for r in storage.load_matched()
        if r.get("connections")
        and (r.get("fit_score") or 0) >= MIN_FIT_SCORE
        and r.get("posting_status") == OPEN_STATUS
    ]
    if not rows:
        print("No open, fit-7+ positions with a known connection.")
        return

    rows.sort(key=lambda r: (-(r.get("fit_score") or 0), r.get("company", "")))
    for r in rows:
        print(f"{r.get('fit_score')} | {r.get('company')} | {r.get('title')} | {r.get('link')}")

    companies = sorted({r.get("company", "") for r in rows})
    print(f"\n{len(rows)} position(s) across {len(companies)} companies:")
    for c in companies:
        print(f"  {c}")


if __name__ == "__main__":
    main()
