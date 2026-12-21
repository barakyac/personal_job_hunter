---
name: run-app
description: Launch this job hunter dashboard (Streamlit) in the background and drive it in a browser to confirm a change actually works. Use when the user asks to run, start, or screenshot the app, or to confirm something works "in the real app" rather than just in tests.
---

# Running personal_job_hunter

This is a Streamlit app (`streamlit run app.py`), so "running" it means a
background web server plus a real browser hitting it - not just importing
`app.py`.

## 1. Prerequisites

The repo's `.venv` already has Streamlit installed:

```bash
cd /Users/barakyacouel/Documents/personal_projects/personal_job_hunter
source .venv/bin/activate
```

If `.venv` is missing or stale: `pip install -r requirements.txt`.

## 2. Launch (background, don't block the shell)

Port 8501 is Streamlit's default. Check it's free, then launch headless in
the background:

```bash
lsof -ti:8501 -sTCP:LISTEN && echo "already running" # skip launch if so

nohup streamlit run app.py --server.headless true --server.port 8501 \
  &> /tmp/claude-501/s/*/scratchpad/streamlit.log &
```

Wait for readiness instead of a raw `sleep`:

```bash
for i in $(seq 1 30); do
  curl -sf http://localhost:8501 > /dev/null && break
  sleep 1
done
curl -s -o /dev/null -w "%{http_code}\n" http://localhost:8501   # expect 200
```

## 3. Drive it

Use Claude in Chrome (`mcp__claude-in-chrome__*`), not `curl`, to actually see
the UI - Streamlit renders client-side via websocket, so a `curl` body alone
doesn't prove the page works.

1. `tabs_context_mcp` (createIfEmpty: true) to get a tab.
2. `navigate` to `http://localhost:8501`.
3. `computer` screenshot - confirm the sidebar nav (Applications, Matching
   Jobs, Saved Jobs, Mail Inbox, Profile, Ask Assistant) and real data
   render, not a blank page or a Streamlit exception traceback.
4. For the specific change under test, click into the relevant page/view and
   screenshot that instead of stopping at the landing page.
5. `read_console_messages` with `onlyErrors: true` to catch JS errors
   Streamlit swallows visually.
6. `tabs_close_mcp` the tab when done, unless the user wants it left open.

## 4. Stop

Leave the server running after you've verified the app - don't stop it by
default. Only stop it when the user asks you to, or when you need the port
free to relaunch with a code change:

```bash
lsof -ti:8501 -sTCP:LISTEN | xargs -r kill
```

Prefer this over `pkill -f streamlit` - a broad pattern can match other
Streamlit sessions or the agent's own shell.

## Gotchas

- **Don't leave test data behind.** This app's "database" is plain JSON
  under `data/` (`saved_positions.json`, `applied_positions.json`, etc). If
  verifying a feature means adding/editing a position through the UI, delete
  that record from the JSON file afterward - see memory
  `feedback_cleanup_test_records`.
- **AppTest vs. a real run.** `evals/unit/` tests drive the app headlessly via
  Streamlit's `AppTest`, which is a different code path (and can bypass
  monkeypatch isolation by reloading modules - see
  `feedback_apptest_data_isolation`). A passing test suite doesn't by itself
  confirm the browser-rendered app works; use this skill for that.
- **Config/theme.** `.streamlit/config.toml` sets a dark theme and minimal
  toolbar - don't mistake the hidden toolbar for a rendering bug.
