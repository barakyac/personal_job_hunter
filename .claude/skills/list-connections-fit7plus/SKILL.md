---
name: list-connections-fit7plus
description: List companies with a known LinkedIn connection, restricted to open positions with fit score 7+, from this job hunter dashboard's matched jobs. Use when the user asks which companies with a connection have good/open matches, or to re-run that connections+fit-score shortlist.
---

# Listing connection companies with fit 7+ open positions

Run the script:

```
python scripts/list_connections_fit7plus.py
```

It reads `data/matched_jobs.json` via `src/storage.load_matched()` and
filters to records where `connections` is true, `fit_score >= 7`, and
`posting_status == "Open for applications"`, then prints each matching
position (fit score, company, title, link) followed by the deduplicated
list of companies.

If the user has just changed a job's `connections` flag or fit score (e.g.
via `scripts/update_fit.py` or a direct edit to `data/matched_jobs.json`),
re-run the script rather than reusing a prior answer - the list reflects
whatever is currently in `data/matched_jobs.json`.
