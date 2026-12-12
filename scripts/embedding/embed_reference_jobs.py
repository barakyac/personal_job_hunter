#!/usr/bin/env python3
"""Generate and store embeddings for reference-worthy Applied Positions
(those that reached First Call, Assignment / Home Test, Interview, or
Reference Check - active or completed) so they can be used as similarity
reference material later. Only prepares and stores embeddings - no
similarity search, RAG, or fit-score changes happen here.

Preview what a backfill would do, without calling any embedding API:

    python scripts/embedding/embed_reference_jobs.py preview

Run the backfill (default provider is local Ollama - free, no API key;
requires `ollama pull nomic-embed-text` or an equivalent embedding model to
already be pulled):

    python scripts/embedding/embed_reference_jobs.py backfill

Only pass --provider openai when the user has explicitly asked for it - it
costs money per call and needs OPENAI_API_KEY set:

    python scripts/embedding/embed_reference_jobs.py backfill --provider openai
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src import reference_job_embeddings as rje  # noqa: E402


def _print_preview(report: dict) -> None:
    print(f"Eligible: {len(report['eligible'])}")
    print(f"Not eligible (never progressed past 'Applied'): {report['not_eligible_count']}")
    print(f"Ambiguous (can't determine furthest stage reached): {len(report['ambiguous'])}")
    for item in report["ambiguous"]:
        print(f"  - {item['label']}: {item['reason']}")
    print(f"Missing/insufficient description: {len(report['missing_description'])}")
    for label in report["missing_description"]:
        print(f"  - {label}")
    print(f"Already cached (up to date): {len(report['cached'])}")
    print(f"Needs embedding: {len(report['needs_embedding'])}")
    for job in report["needs_embedding"]:
        print(f"  - {job['label']}")


def _print_backfill(report: dict) -> None:
    print(f"Eligible: {len(report['eligible'])}")
    print(f"Not eligible: {report['not_eligible_count']}")
    print(f"Ambiguous: {len(report['ambiguous'])}")
    print(f"Missing/insufficient description: {len(report['missing_description'])}")
    print(f"Already cached: {len(report['cached'])}")
    print(f"Pruned (no longer match a current applied position): {len(report['pruned'])}")
    for label in report["pruned"]:
        print(f"  - {label}")
    print(f"Newly embedded: {len(report['newly_embedded'])}")
    for label in report["newly_embedded"]:
        print(f"  - {label}")
    print(f"Failed: {len(report['failed'])}")
    for item in report["failed"]:
        print(f"  - {item['label']}: {item['error']}")


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("preview", help="Report what a backfill would do, without calling any API.")

    backfill_parser = subparsers.add_parser("backfill", help="Generate and store missing/outdated embeddings.")
    backfill_parser.add_argument("--provider", choices=list(rje.PROVIDERS), default="ollama")
    backfill_parser.add_argument("--model", default=None, help="Defaults to the provider's own default model.")
    backfill_parser.add_argument("--batch-size", type=int, default=8)

    args = parser.parse_args(argv)

    if args.command == "preview":
        report = rje.preview()
        _print_preview(report)
        return report

    # Fail fast on a missing API key rather than burning retries per batch
    # on an error that will never clear on its own.
    if args.provider == "openai" and not os.environ.get("OPENAI_API_KEY"):
        print("Setup problem: OPENAI_API_KEY is not set. Set it, or use --provider ollama.", file=sys.stderr)
        sys.exit(1)

    # backfill() catches its own provider errors per-batch (reported via
    # report["failed"]) and never lets one propagate here.
    report = rje.backfill(provider=args.provider, model=args.model, batch_size=args.batch_size)

    _print_backfill(report)
    return report


if __name__ == "__main__":
    main()
