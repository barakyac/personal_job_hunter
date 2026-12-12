---
name: embed-reference-jobs
description: Generate and store embeddings for reference-worthy Applied Positions in this job hunter dashboard (ones that reached First Call, Assignment / Home Test, Interview, or Reference Check - active or completed). Use when the user asks to refresh reference-job embeddings, embed past applications, or prepare embeddings for future similarity work.
---

# Embedding reference jobs

This project (`personal_job_hunter`) tracks applications as JSON
(`data/applied_positions.json`). This skill prepares and stores embeddings
for the subset that got far enough to be useful reference material later -
it does **not** do similarity search, RAG, or touch fit scores. The
embeddings live separately, in `data/embeddings/reference_job_embeddings.json`,
keyed by a stable job key, and never modify the original application
records.

## Eligibility

An application is eligible if it reached (as its current status, or as
`rejected_from_stage` for a completed one) any of: First Call, Assignment /
Home Test, Interview, Reference Check. Applications that only reached
"Applied" are excluded. This app keeps no stage-history list - only
`rejected_from_stage`, and only for records moved to "Rejected" - so a
completed application with no recorded prior stage (this covers essentially
every Withdrawn or Offer record, since neither transition ever sets that
field) is reported as **ambiguous**, never guessed at.

## Steps

1. **Preview first.** Run:
   ```bash
   python scripts/embedding/embed_reference_jobs.py preview
   ```
   This calls no embedding API. Report the counts to the user: eligible,
   not eligible, ambiguous (with the reason for each), missing/insufficient
   description, already cached, and needing embedding.
2. **Flag anything worth a decision before proceeding** - ambiguous
   applications (no recorded prior stage) and ones with a missing/too-short
   description. Don't silently skip reporting these.
3. **Run the backfill.** Default to local Ollama (free, no API key, but
   needs `ollama pull nomic-embed-text` or an equivalent embedding model
   pulled first):
   ```bash
   python scripts/embedding/embed_reference_jobs.py backfill
   ```
   Only pass `--provider openai` if the user explicitly asks for it - it
   costs money per call and needs `OPENAI_API_KEY` set. The script exits
   with a clear message (not a stack trace) if that key is missing.
   A job already embedded under the current model/text-preparation version
   is skipped automatically (its `content_hash` still matches) - re-running
   this is always safe and cheap.
4. **Report results**: eligible, not eligible, newly embedded, already
   cached, ambiguous, missing description, and failed counts (with the
   error for each failure, never the job text itself). A failed job is
   safe to retry later - just run `backfill` again.

## Notes

- `src/anthropic_client.py` deliberately has no `embed()` - Anthropic has
  no embeddings API. This is an intentional exception to this repo's
  "provider parity" convention (`.claude/skills/code-review/SKILL.md`), not
  a gap to fix.
- Keep this skill limited to preparing and storing embeddings. Do not add
  similarity search, RAG, or change fit scores as part of running it.
