#!/usr/bin/env python3
"""Extract structured job-listing cards from raw text Claude already scraped
off a listing page (LinkedIn search/notifications/recommendations, Google
Jobs, or a company's own careers board), using a local Ollama model instead
of spending Claude's own tokens on the parsing. Mechanical extraction only -
title/company/location/link - no judgment calls (dedup, closed-posting
detection, experience filtering) happen here; the find-matching-jobs-qwen
skill still does those itself, the same way find-matching-jobs does.

Requires `ollama serve` running locally with the target model pulled
(default: qwen3.5:9b, see src/ollama_client.py).

    python scripts/extract_listings_ollama.py --file /path/to/raw_page.txt

Reads from stdin instead when --file is omitted. Prints a JSON array to
stdout: [{"title": ..., "company": ..., "location": ..., "link": ...|null}, ...]
one entry per distinct job card, in the order they appeared on the page.
Exits non-zero with a message on stderr if Ollama is unreachable or returns
something that isn't the expected shape - the skill is expected to fall back
to parsing the page itself when that happens, never to guess or drop
coverage silently.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import llm_errors, ollama_client

SYSTEM = """Extract structured job listings from raw text scraped off a job-board results page (LinkedIn, Google Jobs, or a company's own careers board). The text is a flat list of job cards, each a few consecutive lines: a title (sometimes duplicated, sometimes suffixed "(Verified job)" - strip that suffix), a company name, and a location line that may include a work-mode parenthetical (e.g. "Tel Aviv-Yafo (Hybrid)") - keep that parenthetical as part of location verbatim, don't split it out. Ignore noise lines: alumni/connection counts, "Viewed", "Saved", "Posted ... ago", "Actively reviewing applicants", "Easy Apply", "Be an early applicant", standalone ".", and anything that isn't part of a job card (nav chrome, "X results", pagination, footer links).

If the text includes a URL or job-id reference for a card (e.g. a link target, an accessibility-tree href or /jobs/view/<id>/ pattern), attach it as "link" - otherwise use null. Never invent a link that isn't actually present in the text.

Return a JSON object: {"listings": [{"title": ..., "company": ..., "location": ..., "link": ...|null}, ...]}, one entry per distinct job card, in the order they appear. Use null for any field truly absent from the text - never guess or fabricate a value."""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", help="path to the raw page text; reads stdin if omitted")
    parser.add_argument("--model", default=ollama_client.DEFAULT_MODEL)
    args = parser.parse_args()

    raw = Path(args.file).read_text() if args.file else sys.stdin.read()
    if not raw.strip():
        print(json.dumps([]))
        return

    try:
        result = ollama_client.chat_json(SYSTEM, raw, model=args.model)
    except llm_errors.LLMError as exc:
        print(f"EXTRACT_FAILED: {exc}", file=sys.stderr)
        sys.exit(1)

    listings = result.get("listings")
    if not isinstance(listings, list):
        print(f"EXTRACT_FAILED: Ollama response missing a 'listings' array: {result!r}", file=sys.stderr)
        sys.exit(1)

    print(json.dumps(listings, ensure_ascii=False))


if __name__ == "__main__":
    main()
