# How TalentFlow was built — session history (19 Nov 2026)

> **Note:** TalentFlow was renamed **MITRA (Mobily Infotech Recruitment AI)** on 21 Nov 2026.
> This page and the export zip are the original record, so they keep the old name.
> `docs/TalentFlow-Guide-and-Status.docx` mentioned below is now `docs/MITRA-Guide-and-Status.docx`.

The full conversation with Claude is in `claude-session-2026-11-19.zip` (raw export: transcript + metadata).
This page is the readable summary, in the order things were asked for and built.

| # | Owner asked for | What was built / decided |
|---|---|---|
| 1 | App integrated with the Zoho Recruit trial, SQLite storage, easy navigation; rank ~100 resumes per job against the JD; JRF with 3 approvals; LinkedIn posting after human review (Copilot Studio first); outreach, HR approval, screening, panel, 3 interviews, RFA with 3 approvals, offer, onboarding | FastAPI + SQLite app "TalentFlow" with the full workflow, approval engine, Claude ranking, Zoho sync, Copilot/Power Automate webhooks. Design doc written; 68 end-to-end checks passed |
| 2 | Start the Zoho trial integration; easier UI; online candidate search | Guided Zoho OAuth wizard, 2-minute poller with fallbacks and diagnostics; "Find candidates online" (Claude web search); simpler UI with icons, job cards, one-click shortlist |
| 3 | Connect Zoho for real | Zoho API client created in the API console (zoho.in); connected via OAuth on `localhost:8001`; the trial had no jobs/candidates yet |
| 4 | Connection details only in Settings; structured UI; candidate tracking; easy interview scheduling and mail; impressive dashboard | Settings hub; grouped navigation; candidate tracker board; scheduler with .ics invites; 7 email templates + Communications page; notes/timeline; analytics dashboard; auto-rank when a key is saved |
| 5 | Add the sample data from Desktop\items\Akannksha | 8 JDs + resumes imported → 9 jobs, 47 candidates (Jira admin job has a placeholder JD); later ranked with the owner's Claude key |
| 6 | Move to the cloud / another laptop | OneDrive-friendly setup: venv outside the project, single-file database, port 8001 in run.ps1, transfer-zip script, restore tested |
| 7 | Never miss any Claude API call; usage dashboard | `claude_usage.py` as the only door to Claude; per-attempt logging (before sending), retries, interruption handling, cost estimates, dashboard + CSV; 47 earlier calls backfilled as estimates |
| 8 | Copilot agent architecture (ideas only) | Proposal: TalentFlow = brain/record, Copilot = voice in Teams + hands in M365; 3 tool tiers; Entra ID; event-driven automation; phased rollout |
| 9 | Switchable ranking model, cheapest by default; auto-rank toggle; technical + Copilot docs | Model picker (default Claude Haiku 5.5), search model (Sonnet 5.5), auto-rank switch respected everywhere; `docs/ARCHITECTURE.md` (incl. 25 known loopholes), `docs/COPILOT_INTEGRATION.md` |
| 10 | Word/PPT documentation with current working status | `docs/TalentFlow-Guide-and-Status.docx` (12 pages, colour-coded status of 23 features) |
| 11 | Save everything to move to a new laptop | This history, the session export, test suites in `tests/`, project notes updated |

## Where to pick up next
See `docs/TalentFlow-Guide-and-Status.docx` §10 and `CLAUDE.md` → "State". In short: prove the Zoho import with one
real test candidate, set up email sending, paste the real Jira JD and re-rank, then add logins before sharing.
