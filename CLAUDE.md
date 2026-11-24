# MITRA (Mobily Infotech Recruitment AI) — project notes for Claude

Renamed from **TalentFlow** to **MITRA** on 2026-11-21 (code, docs, `mitra.db`, `%LOCALAPPDATA%\MITRA\venv`,
`Start MITRA.bat`, flow header `X-MITRA-Event`). `app/db.py` renames an old `talentflow.db` to `mitra.db` on startup.
`docs/session-history/` is kept as the original record and still says TalentFlow.

TA (talent acquisition) automation app built on top of the owner's **Zoho Recruit trial (India data centre, zoho.in)**.
Main goal: pull job applicants from Zoho in near real time, **rank every resume against the JD with the Claude API**,
and run the hiring workflow (JRF approvals → LinkedIn posting via Copilot Studio → outreach → screening → 3 interviews →
RFA approvals → offer → onboarding).

## Run
- `powershell -ExecutionPolicy Bypass -File .\run.ps1` → http://localhost:8001. **Port 8001 is required**: the Zoho API
  client's redirect URI is `http://localhost:8001/zoho/callback`.
- The Python venv lives in `%LOCALAPPDATA%\MITRA\venv` (created by run.ps1), never inside the project folder.
- Data: `mitra.db` (SQLite, journal_mode=DELETE so it's one file) + `uploads\` (resume files).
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
- `app/local_llm.py` — local LLM engine via Ollama (`qwen3:4b`, structured JSON output, logged in `local_llm_calls`).
  `ranking_engine` setting = `claude` | `local`; `ranking._call()` routes every drafting/ranking call to the chosen engine
  (Claude calls still only via `claude_usage.create()`); online sourcing has its own `search_engine` setting.
- `app/documents.py` — HR discussion stage (`hr_discussion`, after interview_3): document checklist
  (`document_checklist` setting), request/reminder emails, uploads in `uploads/documents`, automatic pre-check,
  HR-only verification; `raise_rfa()` requires stage hr_discussion + every document verified/waived. Also adds
  `requisitions.mpp_code` / `source_email`.
- `app/agent.py` — MITRA Agent (HR's written flow): HOD email → requisition (MPP code guard), auto JRF, start work
  (LinkedIn post → review), approval reminders, documents, RFA, offer. **`agent_enabled` defaults to 0**; never decides
  approvals or verifies documents. Page `/agent` (Preview = dry run).
- `app/whatsapp.py` — WhatsApp chat bot (Meta WhatsApp Cloud API behind a `Provider` interface; tests use a fake via
  `set_provider`). Signed webhook `/webhooks/whatsapp` (HMAC with the app secret; GET = verify-token handshake),
  `wa_conversations` (consent → opt-in template → YES; STOP; mode bot|human) + `wa_messages`. Bot replies via
  `ranking._call(purpose="whatsapp_chat")`; Python decides handovers (salary, complaint, offer, reschedule, unanswerable,
  2× unclear, asks for a person). Books interviews from offered slots with `engage.schedule()`; chases documents.
  Replies only when `agent_enabled` AND `agent_whatsapp` are 1 (**both default 0**); steps `agent_wa_*` on `/agent`.
  Message type `whatsapp_message_mode` = `text` (owner's choice 24 Nov 2026, default: never a template; Meta refuses
  text outside 24 h → stored failed; opt-in retried max 3×) or `template` (free-form only within 24 h, else the
  `followup` template). Tests: test_whatsapp.py runs in template mode, test_whatsapp_textmode.py in text mode.
  Tunnel guard in `main.py` (`_via_tunnel`): requests with forwarding headers reach only `/webhooks/`, `/api/flows/`,
  `/api/copilot/`. Settings → WhatsApp → *Check connection* (read-only Graph call). Graph API default `v25.0`.
- Safe mode: `MITRA_SAFE_MODE=1` (set by `tests\run_tests.ps1`) makes `mailer` log-only, `flows.emit` a no-op and
  blocks real WhatsApp providers (messages stored as "logged");
  with `MITRA_DB` set, `db.UPLOAD_DIR` is next to that DB, never the real `uploads\`.
- `app/sourcing.py` — "Find candidates online". `search_engine` = `claude` (Claude web search → structured leads) |
  `ollama` (Ollama web search API at ollama.com with `ollama_api_key`; queries built only from job title/skills/location;
  the selected AI engine picks leads by result NUMBER so URLs can't be invented; logged in `local_llm_calls` as
  model `ollama-web-search`; blocked in safe mode, tests use `sourcing.set_search_fn`)
- `app/access.py` — Users & access: permission keys + role defaults (`PERMISSIONS`), per-person exceptions on `users`
  (entra_id, departments, approval_limit_lpa, can_see_ctc, extra/removed_permissions, backup_email, active), CSV/Excel
  access-sheet import (preview → apply, Settings → Users), `find_identity` (email + Entra ID, linked on first use),
  `dept_sql` scoping, `ctc_lpa`. `workflow.decide(..., approver=user)`: Finance within its limit makes an RFA final
  (CEO level 'skipped'); `approval.requested` flow payload lists `approvers` (+ backups), `chain` and `details` (`workflow.approval_packet()`: JRF data, or candidate + score + interviews + documents + terms; `packet_text()` for emails). Optional approver email `approval_email_notify` (default 0).
- `app/copilot_api.py` — MITRA Copilot API `/api/copilot/v1`, 21 operations (incl. `list_pending_approvals` GET /approvals?scope=mine|all&type=, `get_approval` GET /approvals/{id}); `OPERATIONS` drives both
  `/openapi.json` (Swagger 2.0, copy in `docs/copilot-openapi.json`) and the portal page `/api-docs`
  (`templates/api_docs.html`). OFF by default (`copilot_api_enabled`), own key `copilot_api_key`, headers
  `X-MITRA-User` (+ `X-MITRA-User-Id`); every op checks `access.can()` + department/panel scope, CTC hidden without
  `see_ctc`. Write ops: preview → `confirmation_token` (table `copilot_confirmations`, single use, 15 min); approvals from
  chat need `copilot_allow_approvals`=1. Bulk ops: reach_out_top, chase_no_reply, schedule_round. Diagrams artifact:
  https://claude.ai/artifact/BBqGLW36jTLrdnciW3fHE8
- `app/live.py` + `templates/agent_live.html` — live agent dashboard `/agent/live` (polls read-only `/agent/live.json`
  every 3 s: status + next-run countdown, animated tiles with +N deltas, funnel, 12 h activity sparkline, live feed,
  "hours saved" estimate from `live.MINUTES`). Switching the agent ON redirects there.
- `app/inbox.py` — resume inbox folder: one subfolder per open job, files imported → `_imported`/`_failed`,
  background watcher (`inbox_enabled` default 0); page card on `/agent`, routes `/inbox/settings`, `/inbox/scan`
- `scripts/make_test_data.py` — 10 JDs + 100 fictional resumes (`--email --phone --pdf --load-jobs`) into `test-data\`
- `app/flows.py` — outbound webhooks to Copilot Studio / Power Automate; inbound `/api/flows/*` use `X-API-Key`
- `scripts/import_folder.py` — imported the owner's sample folder (8 JDs + resumes → 9 jobs, 47 applicants)
- Docs: `README.md` (setup guides), `docs/ARCHITECTURE.md` (technical architecture + known loopholes — keep it current
  when behaviour changes), `docs/COPILOT_INTEGRATION.md` (high-level Copilot Studio plan), `docs/DESIGN.md` (superseded),
  `docs/MITRA-Data-Storage-and-Connections.docx` (technical reference: technologies, storage, every connection, data
  flows, all conditions, hosting options — as of 2026-11-22; update it when behaviour changes),
  `docs/MITRA-Guide-and-Status.docx` (plain-language Word guide + feature status table; regenerate with
  `node docs/source/build_guide.js <out.docx>` after `npm install docx@9.5.1`, and update its status rows when features change)

## State as of 2026-11-23
- Owner set the real approvers in `mitra.db` (replacing demo users 2-4): the company's HR head, Finance head and CEO
  (names / work emails only in the DB, never in the repo — the repo is public). No Finance approval limit, so JRF and RFA
  both run all three levels. Backup: `backups\2026-11-23-1313-before-approvers\`. Portal /approvals shows 'All pending — who needs
  to approve'; /api-docs has an 'Approval chain' card.
- WhatsApp inbox `/whatsapp` (HR/Recruiter): all chats, unmatched numbers grouped with resume-number suggestions →
  `whatsapp.assign_number` (moves messages, optionally links the number), `move_message` (misrouted reply on a shared
  number), `dismiss_number` (spam), chat export `/applications/{id}/whatsapp/export.txt`. A number linked to a candidate
  WITHOUT consent now stores inbound messages in that chat but processes nothing (no opt-in/STOP/bot). Never sends.
- Dashboard: "New applicants" (last 14 days) replaced by "Applicant ageing" — active applications by days since
  applying, buckets `engage.AGEING_BUCKETS` (0–15, 16–30, 31–60, 61–90, 91–150, 150+; owner asked for 0–15, 30–60,
  60–90, 150+ and the gaps were filled so nobody is hidden).
- Candidate page "📄 Resume" card shows the submitted document: `/resume/{cid}/view` (`app/resume_view.py`) — PDF /
  images / text inline, DOCX rendered to escaped HTML with python-docx under a no-script CSP; other types download only.

## State as of 2026-11-24
- WhatsApp own number +91 73566 85281 (Phone number ID 1434677823066662, WABA 1553290393305723). Templates
  `mitra_optin` / `mitra_followup` (Utility, `en`) submitted, **In review**; their bodies end with "We will only use this
  chat for messages about your job application." (Meta's length rule; `_template_params` matches). No Meta payment
  method (owner's choice) → mode stays `text`; business-initiated messages only reach people who wrote in 24 h.
- New bot options (all OFF by default, Agent page → WhatsApp): `whatsapp_auto_contact` (direct, no consent tick),
  `whatsapp_open_chat` (reply to anyone: resume-number match → linked; else guest chat in `wa_guests`),
  `whatsapp_bot_instructions`, `whatsapp_bot_model` (Haiku only, pinned via `ranking._call(model=)`).
  Tests: test_whatsapp_open.py.
- Vercel: on `db.HOSTED` env vars (KEY.upper()) win over the /tmp DB in `db.get_setting`; `whatsapp.INLINE` is True so
  the bot replies inside the webhook request; bot errors are logged, webhook still 200. Tests: test_hosted_whatsapp.py.
- Git: repo github.com/nightfury4352/MITRA. **Branch naming (owner): version-wise `vMAJOR.MINOR-short-topic`**, each new
  push on a new higher version branch (first: `v1.1-whatsapp-bot-vercel`, from `mitra-three-level-approvals`).
- WhatsApp: no company domain → **ngrok** free static domain instead of Cloudflare. Meta app "MITRA" created in
  portfolio "John KH"; test number claimed (Step 1 done). Business not verified (not needed to start). Next: ngrok,
  Settings → WhatsApp, webhook, templates, own number.

## State as of 2026-11-22 (later)
- Owner reset the portal for a fresh test: full backup in `backups\2026-11-22-before-reset\` (mitra.db + uploads),
  then all jobs/candidates/applications/leads/logs cleared (settings, keys, users, templates, usage logs kept).
- `mitra.db` now holds ONLY made-up test data: 10 jobs from `scripts/make_test_data.py`; the 100 fictional resumes in
  `test-data\Resumes` carry the owner's own email/phone (the owner asked for this, so emails/WhatsApp to them are fine).
  Real candidates may come back later via Zoho — the HARD RULE below still applies to any real person.
- New: `app/inbox.py` (resume inbox folder watcher, OFF), agent step `agent_auto_outreach` (OFF), Ollama web search
  for sourcing. All 100 test resumes share one phone, so inbound WhatsApp replies go to the most recently messaged
  conversation (`whatsapp._find_conv`) — except the 3 resumes in `test-data\Start with 3\Java Backend Developer`,
  which carry the owner's 3 WhatsApp test numbers (`--wa-numbers`), one each.

## State as of 2026-11-22
- WhatsApp added (owner's choices: Meta Cloud API directly; Cloudflare **named** tunnel on the owner's domain;
  bot may collect details, answer from the JD, book interviews and chase documents, handing over otherwise;
  opt-in = recruiter tick + candidate replies YES). Not configured yet: owner still needs the Meta business
  verification, number, System-user token, app secret, tunnel and the two approved templates (README §6d).
- Demo copies: use launch config `mitra-wa-demo` (temp DB `%TEMP%\mitra-wa-demo\demo.db`, safe mode, port 8003).
  NEVER `preview_start` the plain "mitra" config: it runs `run.ps1` on the real `mitra.db`.

## State as of 2026-11-21
- Installed: Git 2.56.1 (no repo remote yet: owner to give URL + commit identity), Ollama 0.40.16 with `qwen3:4b`.
- Laptop: 16 GB RAM (often only ~1.5 GB free), i7-1255U, no GPU → local ranking ≈ 1.5–2 min per resume; with a big
  context window it swaps and takes 10+ min (hence `NUM_CTX` 6144 and the 9k-char resume cap in `local_llm.py`).
- New: AI engine switch, MPP code, HR discussion & documents stage, MITRA Agent (OFF). The owner's running copy must be
  restarted to load them; its first start adds the new tables/columns to `mitra.db`.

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

## HARD RULE: real candidate data (owner, 2026-11-21: "I REPEAT NEVER")
- NEVER send any email, message, flow/webhook or notification with data of candidates in `mitra.db` (what the
  dashboard shows), and NEVER use those candidates to test anything (ranking, agent runs, drafts, local LLM trials).
- Test only with throwaway databases (`MITRA_DB` → temp file, as `tests\run_tests.ps1` does) and made-up candidates.
- When the real app is running, only look at pages: no send / rank / agent / stage-move actions, and don't change
  real settings. Any new automatic feature must default OFF.

## Conventions
- Owner wants a simple, structured UI; connection details live only under Settings.
- Never paste secrets (API keys, Zoho secrets) through code or chat — the owner enters them in Settings.
