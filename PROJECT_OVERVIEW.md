# Job Hunter Dashboard

A personal dashboard for tracking a job search: roles you're considering,
roles you've applied to, and everything that happens in between.

## What it does

- **Applications** — tracks every role you've applied to through its
  pipeline (Applied → First Call → Assignment / Home Test → Interview →
  Reference Check) on a Kanban board or in a table, and keeps a separate
  list of final outcomes (Offer / Rejected / Withdrawn).
- **Matching Jobs** — pulls in new roles that match your profile from
  LinkedIn and Glassdoor job-alert emails, a Google Jobs search, and
  LinkedIn/Google browsing done on your behalf, then scores and filters
  them by fit before you decide whether to save one.
- **Saved Jobs** — roles you're considering but haven't applied to yet, one
  click away from becoming a tracked application.
- **Mail Inbox** — a read-only scan of Gmail that flags likely rejections
  on companies you've applied to and surfaces new job-alert emails, so you
  don't have to watch your inbox separately.
- **Profile** — your resume and any supporting documents, plus batch
  "fit" scoring of your saved jobs and active applications against them.
- **Assistant** — a chat panel, available on every page, that can answer
  job-search, resume, and interview-prep questions using your resume,
  personal context, and tracked positions as background.

You can also hand Claude a job posting link in chat ("save this" or "I
applied to this") and it will pull out the company, title, and job
description and add the entry for you.

## How it's built

A Streamlit app (`app.py`) backed by JSON files on disk — no database. It
can use Ollama locally, or Claude/ChatGPT via API key, for fit-scoring and
the assistant. Gmail access goes through a read-only Google OAuth
connection. CI runs lint, type-checks, a dependency/security audit, and a
test suite with a coverage gate on every push; a separate, manually-approved
workflow builds and publishes a Docker image after CI passes on `main`.

See `README.md` for setup, configuration, and developer details.
