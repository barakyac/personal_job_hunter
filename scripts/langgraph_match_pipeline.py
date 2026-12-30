#!/usr/bin/env python3
"""Learning exercise: the extract -> dedup -> fit-score sequence
job_matching.add_candidates() already runs as plain Python, rebuilt as a
small LangGraph graph - to actually exercise LangGraph's distinguishing
features (a shared state schema with a reducer, and Send()-based dynamic
fan-out) rather than just calling three functions in a row, which plain
Python already does perfectly well.

Deliberately offline and read-only, on purpose - this is about learning
LangGraph, not rebuilding the live-browsing "find matching jobs" skill:
no browser, no live network fetch, and nothing is written to your real
data files. Only reads happen: local Qwen via Ollama does the extraction,
job_matching.find_tracked() does a real (read-only) dedup check against
your actual Matching/Saved/Applied Jobs, and fit scoring - via
fit_analysis.analyze_with_posting_text() - only runs for a listing that
already carries a "description" field; this script never fetches one over
the network itself (unlike fit_analysis.analyze(), which would).

    python scripts/langgraph_match_pipeline.py --file /path/to/raw_page.txt

Reads stdin instead when --file is omitted. A listing with no
"description" (the normal case for raw search-results text, which only
has title/company/location/link) is reported as "needs description"
rather than scored. Prints the per-listing results as JSON, then a one-line
summary to stderr.
"""

import argparse
import json
import operator
import sys
from pathlib import Path
from typing import Annotated, TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from src import fit_analysis, job_matching, llm_errors, ollama_client, storage

# Same extraction prompt as scripts/extract_listings_ollama.py - duplicated
# rather than imported since scripts/ isn't a package, and this script is
# meant to stand alone as a self-contained example.
EXTRACT_SYSTEM = """Extract structured job listings from raw text scraped off a job-board results page (LinkedIn, Google Jobs, or a company's own careers board). The text is a flat list of job cards, each a few consecutive lines: a title (sometimes duplicated, sometimes suffixed "(Verified job)" - strip that suffix), a company name, and a location line that may include a work-mode parenthetical (e.g. "Tel Aviv-Yafo (Hybrid)") - keep that parenthetical as part of location verbatim, don't split it out. Ignore noise lines: alumni/connection counts, "Viewed", "Saved", "Posted ... ago", "Actively reviewing applicants", "Easy Apply", "Be an early applicant", standalone ".", and anything that isn't part of a job card (nav chrome, "X results", pagination, footer links).

If the text includes a URL or job-id reference for a card (e.g. a link target, an accessibility-tree href or /jobs/view/<id>/ pattern), attach it as "link" - otherwise use null. Never invent a link that isn't actually present in the text.

Return a JSON object: {"listings": [{"title": ..., "company": ..., "location": ..., "link": ...|null}, ...]}, one entry per distinct job card, in the order they appear. Use null for any field truly absent from the text - never guess or fabricate a value."""


class PipelineState(TypedDict):
    raw_text: str
    resume_text: str
    model: str
    listings: list[dict]
    # Annotated with operator.add so each parallel process_listing() branch
    # (dispatched via Send() below) appends its one-item list instead of
    # overwriting the others' results - this reducer is what makes the
    # fan-out below safe.
    results: Annotated[list[dict], operator.add]


class ListingState(TypedDict):
    """The per-branch state Send() hands to process_listing() - deliberately
    narrower than PipelineState, since each branch only ever needs one
    listing, not the whole list."""

    listing: dict
    resume_text: str
    model: str


def extract_listings(state: PipelineState) -> dict:
    if not state["raw_text"].strip():
        return {"listings": []}
    try:
        result = ollama_client.chat_json(EXTRACT_SYSTEM, state["raw_text"], model=state["model"])
    except llm_errors.LLMError as exc:
        print(f"EXTRACT_FAILED: {exc}", file=sys.stderr)
        return {"listings": []}
    listings = result.get("listings")
    if not isinstance(listings, list):
        print(f"EXTRACT_FAILED: response missing a 'listings' array: {result!r}", file=sys.stderr)
        return {"listings": []}
    return {"listings": listings}


def fan_out_to_listings(state: PipelineState):
    """Conditional edge: dispatch one parallel process_listing() branch per
    extracted listing via Send(), instead of looping in plain Python - the
    actual LangGraph-specific part of this graph (map-reduce fan-out)."""
    if not state["listings"]:
        return "report"
    return [
        Send("process_listing", {"listing": listing, "resume_text": state["resume_text"], "model": state["model"]})
        for listing in state["listings"]
    ]


def process_listing(state: ListingState) -> dict:
    listing = state["listing"]

    tracked_bucket = job_matching.find_tracked(listing)
    if tracked_bucket:
        return {"results": [{**listing, "status": f"duplicate ({tracked_bucket})"}]}

    description = listing.get("description") or ""
    if not description:
        return {"results": [{**listing, "status": "needs description"}]}

    try:
        score = fit_analysis.analyze_with_posting_text(
            state["resume_text"], listing, description, model=state["model"], provider=ollama_client
        )
    except llm_errors.LLMError as exc:
        return {"results": [{**listing, "status": f"scoring failed: {exc}"}]}

    return {"results": [{**listing, "status": "scored", **score}]}


def report(state: PipelineState) -> dict:
    """No-op sink node - just gives extract_listings's "no listings" branch
    and every process_listing branch a common node to converge on before
    END, since add_conditional_edges needs a real node name either way.
    `state` is unused but must keep its name - mypy's inference for
    StateGraph.add_node's generic overloads breaks on `_state` here."""
    return {}


def build_graph():
    builder = StateGraph(PipelineState)
    builder.add_node("extract_listings", extract_listings)
    builder.add_node("process_listing", process_listing)
    builder.add_node("report", report)
    builder.add_edge(START, "extract_listings")
    builder.add_conditional_edges("extract_listings", fan_out_to_listings, ["process_listing", "report"])
    builder.add_edge("process_listing", "report")
    builder.add_edge("report", END)
    return builder.compile()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", help="path to raw listing-page text; reads stdin if omitted")
    parser.add_argument("--model", default=ollama_client.DEFAULT_MODEL)
    args = parser.parse_args()

    raw_text = Path(args.file).read_text() if args.file else sys.stdin.read()
    resume_text = storage.load_resume()

    graph = build_graph()
    final_state = graph.invoke(
        {"raw_text": raw_text, "resume_text": resume_text, "model": args.model, "listings": [], "results": []}
    )

    results = final_state.get("results", [])
    print(json.dumps(results, ensure_ascii=False, indent=2))

    scored = sum(1 for r in results if r.get("status") == "scored")
    duplicates = sum(1 for r in results if str(r.get("status", "")).startswith("duplicate"))
    needs_desc = sum(1 for r in results if r.get("status") == "needs description")
    failed = len(results) - scored - duplicates - needs_desc
    print(
        f"\n{len(results)} listing(s): {scored} scored, {duplicates} already tracked, "
        f"{needs_desc} missing a description, {failed} failed.",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
