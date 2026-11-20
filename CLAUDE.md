# TalentFlow — project notes for Claude

TA (talent acquisition) automation app built on top of the owner's **Zoho Recruit trial (India data centre, zoho.in)**.
Main goal: pull job applicants from Zoho in near real time, **rank every resume against the JD with the Claude API**,
and run the hiring workflow (JRF approvals → LinkedIn posting via Copilot Studio → outreach → screening → 3 interviews →
RFA approvals → offer → onboarding).

## Run
- `powershell -ExecutionPolicy Bypass -File .\run.ps1` → http://localhost:8001. **Port 8001 is required**: the Zoho API
  client's redirect URI is `http://localhost:8001/zoho/callback`.
- The Python venv lives in `%LOCALAPPDATA%\TalentFlow\venv` (created by run.ps1), never inside the project folder.
- Data: `talentflow.db` (SQLite, journal_mode=DELETE so it's one file) + `uploads\` (resume files).
  Settings, including the Zoho refresh token and Claude API key, are stored in the `settings` table, not in code.
- Run only one instance against the same database.

## Code map
- `app/main.py` — FastAPI routes + Jinja pages (server-rendered, no build step)
- `app/db.py` — schema, `insert/update/query`, settings, `exp_range`, local-time `created_at`
- `app/workflow.py` — stages + generic multi-level approval engine (jrf, job_post, candidate_hr, panel, rfa)
- `app/ranking.py` — Claude ranking (structured JSON output, `claude-opus-5-5`, server-side refusal fallback),
  background worker pool, JD / LinkedIn / outreach drafting; `rank_waiting()` runs on startup and when a key is saved
- `app/zoho.py` — OAuth (Connect button + Self Client code), job import, applicant sync (`/associate`, falls back to
  `/Applications`), resume download, 2-minute poller, diagnostics
- `app/engage.py` — candidate tracker, email templates, notes/timeline, interview scheduling with .ics invites,
  dashboard stats; `app/mailer.py` — SMTP / Power Automate flow / log-only
- `app/claude_usage.py` — the ONLY place that calls the Claude API; per-attempt log (`api_calls`), cost estimates, dashboard data
- `app/models_catalog.py` — selectable models, prices, and which options each accepts (effort / refusal fallback / web search).
  Default ranking model = `claude-haiku-5-5` (owner wants the cheapest by default); online search uses
  `claude_search_model` (default `claude-sonnet-5-5`, Haiku can't use the web-search tool)
- Auto-ranking switch (`auto_rank` setting): when OFF nothing is ranked automatically (not on arrival, startup or key save);
  manual Rank buttons always work. `rank_status`: pending (waiting) → queued → running → done/error
- `app/sourcing.py` — "Find candidates online" (Claude web search → structured leads)
- `app/flows.py` — outbound webhooks to Copilot Studio / Power Automate; inbound `/api/flows/*` use `X-API-Key`
- `scripts/import_folder.py` — imported the owner's sample folder (8 JDs + resumes → 9 jobs, 47 applicants)
- Docs: `README.md` (setup guides), `docs/ARCHITECTURE.md` (technical architecture + known loopholes — keep it current
  when behaviour changes), `docs/COPILOT_INTEGRATION.md` (high-level Copilot Studio plan), `docs/DESIGN.md` (superseded),
  `docs/TalentFlow-Guide-and-Status.docx` (plain-language Word guide + feature status table; regenerate with
  `node docs/source/build_guide.js <out.docx>` after `npm install docx@9.5.1`, and update its status rows when features change)

## State as of 2026-11-19
- Zoho connected (zoho.in); the trial had no job openings/candidates yet. Writing to Zoho (create job opening) untested.
- 9 jobs / 47 applicants imported from the sample folder; Claude key saved by the owner and all 47 ranked (19:10–19:13).
- **Claude API usage tracking (owner requirement: never miss a call).** Every request MUST go through
  `claude_usage.create()` — never create an `anthropic.Anthropic` client anywhere else. It logs a row before sending,
  retries itself (SDK `max_retries=0`) and logs every attempt; dashboard + CSV under Settings → Claude AI.
  The 47 rankings made before tracking existed were backfilled as `estimated=1` rows.
- SMTP and Copilot Studio / LinkedIn flows not configured yet (emails are logged only).
- Jira / Atlassian Administrator job has a placeholder JD (no JD was provided).
- The "Acting as" role switcher is not authentication — add real login before hosting it anywhere public.

## Tests and history
- `tests\run_tests.ps1` runs all test files against throwaway databases with Claude and Zoho simulated (no billing).
  Keep them passing; add a test for each new feature.
- `docs\session-history\` holds the original build conversation (export zip) and a readable summary
  (`SESSION_HISTORY.md`). The project was moved from a borrowed laptop to the owner's laptop after 2026-11-19.
- `START_HERE.md` is the owner's quick-start for a new laptop.

## Conventions
- Owner wants a simple, structured UI; connection details live only under Settings.
- Never paste secrets (API keys, Zoho secrets) through code or chat — the owner enters them in Settings.
