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
  Default ranking model = `claude-haiku-5-5` (owner wants the cheapest by default).
- Auto-ranking switch (`auto_rank` setting): when OFF nothing is ranked automatically (not on arrival, startup or key save);
  manual Rank buttons always work. `rank_status`: pending (waiting) → queued → running → done/error
- `app/local_llm.py` — local LLM engine via Ollama (`qwen3:4b`, structured JSON output, logged in `local_llm_calls`).
  `ranking_engine` setting = `claude` | `local`; `ranking._call()` routes every drafting/ranking call to the chosen engine
  (Claude calls still only via `claude_usage.create()`).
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
- "Find candidates online" (`app/sourcing.py`, `/find`, job tab `?tab=online`, `/jobs/{id}/source`, `/leads/...`,
  Copilot `source_candidates`/`get_search_results`, search settings) was REMOVED on 2026-11-25 at the owner's request.
  The old `source_searches` / `sourced_leads` tables may still exist in old databases; nothing uses them. Don't re-add.
- `app/access.py` — Users & access: permission keys + role defaults (`PERMISSIONS`), per-person exceptions on `users`
  (entra_id, departments, approval_limit_lpa, can_see_ctc, extra/removed_permissions, backup_email, active), CSV/Excel
  access-sheet import (preview → apply, Settings → Users), `find_identity` (email + Entra ID, linked on first use),
  `dept_sql` scoping, `ctc_lpa`. `workflow.decide(..., approver=user)`: Finance within its limit makes an RFA final
  (CEO level 'skipped'); `approval.requested` flow payload lists `approvers` (+ backups), `chain` and `details` (`workflow.approval_packet()`: JRF data, or candidate + score + interviews + documents + terms; `packet_text()` for emails). Optional approver email `approval_email_notify` (default 0).
- `app/copilot_api.py` — MITRA Copilot API `/api/copilot/v1`, 19 operations (source_candidates and get_search_results removed with "Find online" on 2026-11-25) (incl. `list_pending_approvals` GET /approvals?scope=mine|all&type=, `get_approval` GET /approvals/{id}); `OPERATIONS` drives both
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

## Release tracking
- `CHANGELOG.md` lists every release branch (`vMAJOR.MINOR-topic`) with date and contents. Add a row + section with
  each new push. Latest: v1.3 (`v1.3-zoho-two-way-sync`, 2026-12-03).

## 2026-12-03 — live hiring flow ROLLED BACK (owner asked)
- The live flow / "MITRA at a glance" map (`flowmap.py`, `/flow`, `/process`) was built and then removed at the owner's
  request; the owner will make changes in MITRO instead. Removed files are kept in
  `backups\2026-12-03-before-live-flow\removed-flow-files\`. Don't re-add unless asked.

## State as of 2026-11-30 — Zoho Recruit both ways
- `zoho.redirect_uri()` = setting `zoho_redirect_uri` (default http://localhost:8001/zoho/callback), no longer the
  public (ngrok) address. MITRA → Zoho: `push_job` (careers.publish + JRF approval, `zoho_push_jobs` 1),
  `push_candidate` (from `ensure_application` for candidates without a Zoho id when `zoho_push_candidates`=1;
  search by email → create → resume attachment → associate to the job; background thread, errors logged),
  `push_status` maps stages with `STATUS_MAP` (Zoho picklist names; override JSON `zoho_status_map`), stored in
  `applications.zoho_status`. Zoho → MITRA: existing job / applicant import (+ full record fetch when email is missing),
  `apply_zoho_status` (FROM_ZOHO: Rejected / On-Hold / Hired / Joined; ignores the status MITRA last sent; moves with
  actor "Zoho Recruit" which is not pushed back), closed / filled job openings close the MITRA job (`zoho_pull_status`).
  Demo data never goes to Zoho. Settings → Zoho → "MITRA → Zoho" / "Zoho → MITRA" switches. Tests:
  test_zoho_two_way.py; live: `scripts/zoho_live_check.py` (TEST records, `--clean` removes them both sides).

## Release v1.2 (branch v1.2-sit-ready-full-hiring) — docs and SIT
- Word docs built by `docs/source/build_word_docs.py` (python-docx, no Node): `docs/MITRA-How-It-Works-and-User-Guide.docx`
  (journey, roles, architecture, step-by-step use, daily checklist, FAQ) and `docs/MITRA-SIT-Deployment-Guide.docx`
  (VM prerequisites for the service desk, git clone of the release branch, venv, MITRA_DB, NSSM/IIS or systemd/nginx,
  Settings + Power Automate / careers / WhatsApp re-pointing, smoke tests, backups, updates, security). Keep them
  free of real names / emails / addresses (public repo) and rebuild after behaviour changes.
- Private data stays local: `scripts/users.local.json` (real users for reset_and_seed_users.py; example in
  users.example.json) and `ngrok-url.local.txt` (read by `Start MITRA ngrok.bat`) are git-ignored.

## State as of 2026-11-29 (latest) — JRF delete, portal sign-in at shortlist
- HR deletes a draft / submitted / in-approval / rejected JRF (POST /requisitions/{id}/delete, 🗑 on the list and
  "Delete JRF" on the page; approvals removed, job post kept unlinked). Approved JRFs: Admin, Settings → jobs tab.
- Candidate portal sign-in now goes out at SHORTLIST (`shortlist.contact`: `portal.issue(send=False)`, URL / user
  name / password added to the shortlist_details email above the signature — one email). WhatsApp copy once
  (`candidate_portal.wa_sent_at`, `portal.send_whatsapp`): at shortlist if already opted in, else right after the
  candidate replies YES (hook in `whatsapp.handle_message`). Proceed no longer re-sends when already sent.
  Test: test_jrf_delete_portal_shortlist.py.
- Desktop\Sample TestData (local only): all 7 resumes carry the owner's own contact details (names unchanged; PDFs
  edited glyph-by-glyph in their fonts); originals in a dated backup folder next to it.

## State as of 2026-11-29 (late night) — panel view, team job-post review, vendors page, ngrok
- Interview-panel accounts (`main.panel_only`: roles == {PANEL}) see only `/` and `/interviews` = panel_home.html
  (`main.my_interviews`: their email in panel_emails / attendee_emails, or name in panel_names; time + Teams link);
  render() raises 403 elsewhere and the middleware blocks every other signed-in address. Menu: "My interviews" only.
- Job post (LinkedIn) review = team review (`workflow.TEAM_REVIEWS`, `may_review`): any HR / recruiter (incl. the HR
  head) sees and decides it, no named head; approving → careers.publish (careers site, or vendor portal for Vendor).
- Approved job posts DID publish (log published_on_careers_site 14:18); the careers site was empty because ngrok was not
  running → all public links (careers site, WhatsApp, Power Automate feeds) were down. Restarted ngrok
  (`Start MITRA ngrok.bat`, Desktop shortcut "Start MITRA ngrok"); keep it running with MITRA.
- Vendors page `/vendors` (HR / RECRUITER / ADMIN, menu "🤝 Vendors"): create (agency, contact, email, user name,
  password) with "Email the vendor their sign-in" → `vendor_portal.access_mail` through the Power Automate panel_mail
  queue; resend ✉️, enable / disable. Test: test_panel_jobpost_vendor_mail.py.

## State as of 2026-11-29 (night) — JRFs are raised by HR only
- Owner: the HR team raises JRFs; HOD / Finance / CEO only view them and edit while approving
  (`workflow.may_edit_in_approval`). `raise_requisition` = HR + ADMIN; POST /requisitions, /requisitions/from-email,
  /requisitions/{id}/submit and GET /requisitions/new require HR (or an HR extra role); /jd/ai = HR + RECRUITER;
  Copilot API create_requisition follows the permission. Real users: Finance head / HR head no extra role, one recruiter +HR.

## State as of 2026-11-29 (evening) — full reset, owner's users, extra roles, AI JRF fields
- Real mitra.db cleared by `scripts/reset_and_seed_users.py --yes` (backup %LOCALAPPDATA%\MITRA\backups\
  2026-11-29-1433-before-full-reset; keeps settings, email templates, AI usage logs). Users (password = user name) come from scripts/users.local.json (git-ignored; real names / work emails stay on the
  laptop; scripts/users.example.json shows the shape): admin, HR head, Finance head, CEO (temporarily the owner's mail,
  so Finance and CEO approvals reach the same person), a recruiter with an HR extra role, a HOD, a recruiter, an HR
  executive and a panelist. Heads set;
  `session_secret` rotated (user ids restarted). Vendor demo account vendor/vendor re-added.
- `users.extra_roles` (access.roles_of / role_defaults): main.can()/require() and the `has_role(user, …)` Jinja helper
  (templates no longer test `user.role in (...)`) accept any extra role. Admin page /settings/users/{id}/edit: name,
  email, active, role, extra roles, rights as checkboxes (saved as extra/removed_permissions vs role defaults), sign-in
  + optional sign-in email. Approvals still follow the main role + Settings → Approvers heads.
- Create with AI (`ranking.JD_AI_SCHEMA` + `JD_AI_FIELDS`): also returns title, department, location (Bangalore when
  none), min/max experience, employment type, role, team, niche, headcount, justification; `_jd_helper.html` fills
  only empty / starting-value fields. New JRF form starts with location Bangalore. Approvals page = compact rows.
  Test: test_reset_roles_jdai.py.

## State as of 2026-11-29 (later) — demo data, sign-in emails, tunnel shortcut
- Demo data: `scripts/make_demo_data.py` wrote Desktop\MITRA Demo Data (8 job folders: JD + resumes, demo.json; 104
  fictional candidates, @example.com, +91 00000 numbers). Loaded by Admin via Settings → Job posts, JRFs & candidates
  → `#demo` (POST /settings/demo load|remove, `app/demo_load.py`) or `scripts/load_demo_cli.py` (MITRA_DB aware).
  Rows get `is_demo=1` (candidates, jobs, requisitions; `app/demo.py`). Guards: mailer.send / whatsapp._deliver log
  only; pa_outbox.queue_mail|meeting|linkedin, panel_review.queue_ask skip; flows.emit skips demo payloads;
  approval feed excludes demo (`demo.FEED_EXCLUDE`); workflow._notify_pending skips; careers/vendor job lists exclude
  demo jobs; agent + WhatsApp direct-contact queries skip demo candidates. Candidate page shows a 🧪 Demo badge.
  NOT loaded into the real mitra.db — 8001 still ran old code without the guards; owner loads it after restarting.
- Sign-in email (`auth.access_mail`): Settings → Users & access → Add person has sign-in user name / password /
  "Email them their sign-in" (default ticked); Sign-in card has "email it" + ✉️ resend. Goes through Power Automate
  panel_mail queue (Infotech flow) when the outbox is on; link = `remote_access_url`/login when Remote access is ON.
- Desktop shortcut "Start MITRA tunnel.lnk" (scripts/make_tunnel_shortcut.ps1). Login page restyled (animated
  background, floating labels, vendor / candidate sign-in buttons). Test: test_demo_data_access_mail.py.

## State as of 2026-11-29 — vendor portal in MITRA, role desks, grouped approvals
- Vendor portal INSIDE MITRA (`app/vendor_portal.py`, table `vendor_accounts`, `candidates.vendor_account_id`):
  /vendor/login, /vendor (tiles, open requirements = jobs with `vendor_published`, own submissions with status),
  /vendor/jobs/{id} (JD + submit form → `careers.apply(vendor_name=agency)`). Vendors see only their agency's
  candidates. Demo account vendor/vendor (`vendor_seed_v1`); Admin manages accounts in Settings → Users & roles →
  `#vendors` (POST /settings/vendors). Emerald/gold look (`_vendor_style.html`). Tunnel: /vendor passes like /portal
  (own cookie `mitra_vendor`). The separate Vercel vendor site (repo nightfury4352/Vendor) is no longer needed.
- JRF sourcing: options start with "Mobily Infotech careers website" (default); empty values filled once + trigger
  `trg_req_default_sourcing` (`careers._default_sourcing`). Only "Vendor" routes to the vendor portal.
- Dashboard: `app/mydesk.py` + `_mydesk.html` on top of "/" for every role (greeting, things-need-you count, approvals
  by type, role to-do, role numbers, own recent activity); CEO / Finance / HOD / Panel see only the desk, HR /
  Recruiter / Admin also the old analytics ("Hiring at a glance"). Approvals page grouped by type with filter pills
  (`/approvals?type=jrf|rfa|…`), details collapsible. Login page simplified + links to vendor / candidate sign-in.
- Test: test_vendor_portal_desk.py.

## State as of 2026-11-28 (later) — login, shortlist ask, vendor portal, candidate portal
- Sign-in (`app/auth.py`): login page `/login` (templates/login.html), signed cookie `mitra_session` (HMAC with
  `session_secret`), PBKDF2 `users.password_hash`. Demo users created once (`login_seed_v1`): admin, ceo, hrhead, hr,
  finance, recruiter, hod, panel — password = user name (owner's choice); Settings → Users & roles → Sign-in changes
  them. Only Admin may "View as" (uid cookie). Middleware redirects pages to /login; open: /webhooks, /api, /portal,
  /static. TestClient (host "testclient") and `MITRA_LOGIN=0` keep the old uid behaviour, so old tests run unchanged.
- First WhatsApp message: `whatsapp.FIRST_MESSAGES` presets + custom (`wa_first_message`, `wa_first_message_custom`;
  text mode only; template mode still sends Meta's approved opt-in). Settings → WhatsApp → card `#wa-first`.
- Shortlist button (`app/shortlist.py`, `shortlist_auto_contact` default 1 — owner asked; only HR's click, max 25 at
  once): `whatsapp.ask_details` (details question if opted in, else the first message) + email template
  `shortlist_details` through the Power Automate `panel_mail` queue (Infotech "MITRA panel mail (2 min)" flow reused,
  `shortlist_mail_route`=infotech) → stage contacted.
- Vendor sourcing: JRF `sourcing_details` is now a select (`jrf_fields.SOURCING`); "vendor" in it → `careers.publish`
  puts the job ONLY on the vendor portal (`jobs.vendor_published`, no LinkedIn), else ONLY on the careers site.
  Webhooks `/webhooks/vendors/jobs|apply` (header X-Vendor-Token = `vendor_token`, blank → careers secret), candidate
  source "vendor" + `candidates.vendor_name`. Vendor site = repo github.com/nightfury4352/Vendor (branch
  v1.0-vendor-portal, local folder ..\MobilyInfotechVendorPortal; vendor/vendor sign-in via VENDOR_USERNAME/PASSWORD).
- Candidate portal (`app/portal.py`, table `candidate_portal`): issued when HR proceeds (`candidate_portal_on` 1) or by
  the "Send portal access" button; user name = name lower-case no spaces (+ id when taken), password = same; sent on
  WhatsApp (if opted in) + email (shortlist mail route). `/portal/login`, `/portal` (status steps, interviews, document
  upload → candidate_documents 'received'). Revoked in `workflow.move_stage` on onboarded / rejected / withdrawn.
- Test: test_login_portal_vendor.py.
- Remote access (29 Nov 2026): `remote_access_on` (default 0, ADMIN only) lets signed-in people use MITRA pages through
  the tunnel; through a tunnel the login refuses weak passwords (= user name or < 8 chars, `auth.weak_password`),
  cookie Secure, IP from CF-Connecting-IP (`auth.client_ip`). Cloudflare quick tunnel: `Start MITRA tunnel.bat`
  (cloudflared.exe in %LOCALAPPDATA%\MITRA\cloudflared, `--url http://localhost:8001`, address *.trycloudflare.com
  changes on every start; a named tunnel needs a domain on Cloudflare).

## State as of 2026-11-28 — interview mails, 1–10 feedback, documents, scroll
- Interview: the Teams invite is the only mail (Infotech flow "MITRA interviews (2 min)" no longer has Send an email
  (V2); `engage._invites_via_pa` no longer queues the interviewer brief with the feedback link). Feedback question =
  email buttons 1–10 (`panel_review.FEEDBACK_OPTIONS`, `score_to_recommendation`, rating = score/2), HR decides.
- Proceed → WhatsApp document request AND the document_request email with HR in CC (`documents.hr_cc`: HR head from
  Settings + the HR person acting; `mailer.send(..., cc=)`, SMTP Cc / PA outbox cc).
- WhatsApp files during hr_discussion are filed automatically (`whatsapp.auto_file_document`: match by file name /
  caption via `DOC_HINTS`, else `wa_conversations.doc_expected`, else first missing), then the next missing one is
  asked for; all received → note + log `documents_all_received` (HR still verifies).
- RFA uses the same Teams flow as the JRF: `approval_feed_types` default `jrf,rfa` (one-time migration
  `feed_types_rfa_v3`). Approve/Reject buttons only for the level's head / backup / Admin (`render` adds
  `user.acting_roles`); decide errors return to the page clicked.
- Scroll kept after any POST that returns to the same page (base.html script, sessionStorage `mitra-page-scroll`,
  instant scroll; the flash shows as a fixed pop-up `.kept-scroll`).
- Desktop\MITRA Test Documents: 8 SPECIMEN files (fictional "Arjun Test Kumar") matching the document checklist.

## State as of 2026-11-27 (night) — owner's full hiring flow
- Delete candidates: Settings → 🗑️ Job posts, JRFs & candidates → Candidates (ADMIN, type the number):
  `cleanup.delete_candidate` removes the candidate, all applications + everything under them (incl. RFA approvals —
  `_delete_applications`, which also fixed delete_job's RFA-approval ids) and their resume / document / WhatsApp /
  offer files.
- JRF / RFA editable by every approver of the chain while in approval (`workflow.acting_roles`,
  `may_edit_in_approval`): /requisitions/{id} (save only, logged `jrf_edited_in_approval`) and
  /applications/{id}/rfa/form → POST /rfa/save (logged `rfa_edited_in_approval`). Heads from Settings → Approvers
  decide the routing (tested: changing a head moves the pending level to the new person, portal + Teams feed).
- Candidate mails by normal mail: `candidate_mail_channel`=smtp (default) → any mail whose recipient is the
  application's candidate goes by SMTP once SMTP is filled in (Settings → Email); until then the old route.
- Panel review + interview feedback with email buttons (no link): outbox kind `panel_ask` (feed
  /webhooks/outbox/panel_ask, claim never re-handed — the run waits for the click) → Infotech flow "MITRA panel
  questions (2 min)" (Send email with options + resume attachment, concurrency 20) → GET
  /webhooks/outbox/{id}/answer?token&value&by → `panel_review.answer`. Options: Proceed to interview / Hold / Not
  suitable; Strong hire / Hire / No hire / No show (`interview_answers`). Feedback ask: button on each interview, or
  automatic after the end time with `interview_feedback_ask`=1 (default 0; insights loop). HR decides each round:
  POST /interviews/{id}/decide next|proceed|reject. Proceed allowed after round 1, 2 or 3 → HR discussion +
  `whatsapp.request_documents` (checklist from the portal).
- WhatsApp slots: `whatsapp.ask_slots` (button on the panel card; automatic when the panel says proceed with
  `wa_slots_after_panel`=1, default 0); `wa_slot_mode`=prefer (default) → the pick is stored in
  `applications.preferred_interview_slot` and pre-fills the schedule form; HR schedules → Teams meeting via the
  Infotech "MITRA interviews (2 min)" flow (attendees = candidate + panel + extra people from the form).
- RFA in the company format ("RFA - format.xlsx", Desktop): `app/rfa_fields.py` (6 sections, prefill from candidate /
  JRF / interviews, budget-utilised % and hike % always recomputed), `rfas.form_json`; the approval packet carries the
  whole form (portal, email, Teams). Teams feed still JRF only (`approval_feed_types`=jrf) — owner decides later
  whether the JRF flow also carries RFAs ("jrf,rfa").
- Offer: after the RFA is approved and the offer released, HR uploads the letter (PDF/Word ≤ 8 MB, uploads/offers)
  → email with the letter attached (normal mail) + WhatsApp link; candidate page /webhooks/offer/{token} has
  "I accept the offer" → `offers.accept` → banner "X has accepted the offer letter" on every page until HR clicks
  Noted (`accept_seen`); "Joined → Onboarded" moves the stage. Test: test_hiring_flow_27nov.py.

## State as of 2026-11-27 (evening) — two Power Automate tenants
- mobily.com.sa (the owner's service account): "MITRA approvals (2 min)" (JRF + RFA) and
  "MITRA emails (2 min)" (feed /webhooks/outbox/mail). Its "MITRA interviews (2 min)" fails there ("mailbox inactive,
  soft-deleted or on-premise" on Create a Teams meeting) → owner to switch it OFF.
- mobilyinfotech.in (the owner's mobilyinfotech.in account): new "MITRA interviews (2 min)" (Recurrence 2 min → Get meetings = /webhooks/outbox/meetings?claim=1 → Apply to each → Create a Teams
  meeting (Calendar) → Send an email (V2) with join link → done callback with &link=) and "MITRA panel mail (2 min)"
  (/webhooks/outbox/panel_mail?claim=1 → Send an email (V2) → done). Token = PASTE-SECRET-HERE
  placeholders (2 per flow) for the owner to replace with the approval feed token. Old RSS-trigger flows there stay off.
- MITRA: `pa_outbox.queue_mail(kind=…)`, `mailer.panel_channel()` / channel `pa_panel` → outbox kind `panel_mail`
  for panel review emails and interviewer briefs (`panel_mail_queue` = panel, default); feed `/webhooks/outbox/panel_mail`.

## State as of 2026-11-27 (afternoon) — approvals trimmed, panel review by email (`app/panel_review.py`)
- Owner: only JRFs and RFAs (each HR → Finance → CEO) go to the Power Automate / Teams approval.
  `approval_feed_types` (default `jrf,rfa`; one-time migration `feed_types_rfa_v2` turns a stored `jrf` into
  `jrf,rfa`) filters `approval_bridge.feed_xml` (plain + claim mode); other approvals stay on /approvals. Flow
  "MITRA approvals (2 min)" Assigned to = `join(variables('item')?['categories'], ';')` (the Settings → Approvers head
  + backup per level, set 27 Nov 2026 — it had been hard-coded to the owner's address, so approver changes didn't
  reach Teams). RFA cards ALWAYS carry every candidate detail (owner): contact, applied on, reply, screening notes,
  panel review answers, all interview feedback, documents one by one, HR discussion, terms + budget check
  (`workflow.approval_packet`/`packet_text` for rfa); other candidate approvals only with `approval_feed_candidate_details`=1.
- WhatsApp bot interview slots: ONLY the Agent page slots (`free_slots`). Prompt forbids other times; intent
  `other_time` → `whatsapp._only_these_slots` sends the same configured slots ("the only interview times available"),
  never the AI's text. Tested in test_whatsapp.py. `candidate_hr_approval` (0) and
  `panel_approval` (0) switch those chains off via `workflow.chain_enabled()`: "Matches" moves a replied candidate
  straight to screening; "Passed → panel review" moves to panel_review without a chain; tracker moves and
  `careers.details_done` start no chain either. Settings → (Copilot / approvals card) → "Which approvals".
- Panel review: candidate page card "5 · Panel profile review (email)" → panel email ids + note → `panel_review.send`
  queues one email per panelist through `mailer.default_channel()` (PA outbox → "MITRA emails" flow / Copilot mail
  flow) with the candidate summary (no phone/email; CTC only with `panel_review_show_ctc`) and a private link
  `/webhooks/panel/{token}` (tunnel-reachable, `templates/panel_public.html`, resume at `/webhooks/panel/{token}/resume`).
  Answers (proceed / hold / reject, rating, comments, preferred slots, name) land in `panel_reviews`, the timeline and
  notes; a panelist may change the answer; re-sending replaces that person's link. `summary().ok` = ≥1 proceed and no
  reject → "Schedule interview & send invite" button; schedule form pre-fills the panel as interviewers, shows their
  slots and defaults to channel `pa` (Teams meeting via the "MITRA interviews" flow). Needs `public_base_url` (ngrok).
  Test: test_panel_review.py.

## State as of 2026-11-27 — Insights for leadership (`app/insights.py`)
- Owner picked 8 of MITRO's 10 leadership ideas for MITRA (not #2 approver digest, not #6 offer benchmarking). Nav
  section "Insights": `/pipeline` (each requisition: phase from `insights.PHASES`, blocker incl. who at which level,
  since, ETA from `ETA_DAYS`, filled/headcount, days open + ⏰ SLA badge, budget vs actual column only with `see_ctc`),
  `/reports` (weekly leadership report + Send now + settings card, ADMIN saves), `/reports/time-to-hire` (avg days per
  candidate stage from `stage_changed` history, per approval level, per hire), `/reports/quality` (90-day / 6-month
  scores in `quality_reviews`, HOD/HR enter them; quality vs AI-score / interview bands), `/jobs/{id}/silver`
  (silver medalists: rejected/withdrawn/on-hold elsewhere after an interview or AI ≥ 75, matched on must-have skills;
  "Add" makes them applicants — never messages them).
- All automatic parts default 0: `report_weekly_on` (+ `_to` blank = 3 approver heads, `_day`, `_hour`, `_last` ISO
  week), `sla_alerts_on` (`sla_days` 30,45,60; 1st → HR head, 2nd + Finance, 3rd + CEO; once per threshold in
  `sla_alerts`), `qoh_reminders_on` (one reminder per due review to the JRF's HOD/HR), `silver_auto_add` (on
  `careers.publish`; `silver_min_match`). Background thread `insights.start_loop()` every 15 min.
- Emails use `mailer.default_channel()` (the existing "MITRA emails" Power Automate flow when the outbox is on) — no new
  flow needed. Report/SLA emails carry counts and role titles only, never candidate data or salaries. Optional HTTP
  flow events `report.weekly` / `sla.breached` (`flow_url_report_weekly`, `flow_url_sla_breached`, blank by default).
- Teams approval card: `approval_bridge._item` puts `insights.summary()` (SUMMARY block: role facts, budget, who already
  approved; RFA budget verdict without amounts unless `approval_feed_candidate_details`=1) above the details.
  RFA packet gets "Budget check" (`insights.rfa_budget_line`). Test: test_insights.py. Demo: launch config
  `mitra-insights-demo` (port 8005, temp DB).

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

## State as of 2026-11-25
- JRF tracker fields (owner's sheet, 35 columns): `app/jrf_fields.py` drives the 24 new `requisitions` columns (added in `documents.NEW_COLUMNS`), the HR JRF form sections, the JRF page, the approval packet (`packet['jrf']`, pay fields only with CTC) and `/requisitions/tracker.csv` (sheet column order; pay columns blank without `see_ctc`). JRF No auto `JRF-<id>` when raised. Test: test_jrf_fields.py. Both forms (/requisitions/new and the HR JRF card) render `templates/_jrf_form.html` (`jrf_fields.form_fields()`, sheet order). New requisitions save as **draft** by default; HR JRF form: Save draft is primary, Raise asks to confirm. Status labels `jrf_fields.STATUS_LABELS` (submitted = "Draft – with HR"). 2026-11-25 evening: all pending requisitions (#1 SCM, #2 test), their approvals and the job #1 post review deleted, requisition numbering reset (backup `%LOCALAPPDATA%/MITRA/backups/mitra-before-jrf-reset-*.db`).
- Approvals via Power Automate Standard connectors: `app/approval_bridge.py`, RSS feed `/webhooks/approvals/feed` + `/webhooks/approvals/{id}/decide` (`approval_feed_on` default 0, `approval_feed_token`; RFA items carry no candidate data unless `approval_feed_candidate_details`=1). Flow "MITRA approvals (Teams)" in the Mobily Infotech environment. Real DB: HR/Finance/CEO emails temporarily set to the owner's address for the test (originals in `%LOCALAPPDATA%\MITRA\backups\mitra-before-approval-test-*.db`); test JRF #2 "TEST – Approval flow check".
- AI job-description helper: `templates/_jd_helper.html` (`jd_field` / `jd_script`) on /requisitions/new, the HR JRF card and the job form: first asks "Write it myself" or "Create with AI"; AI = short brief -> POST `/jd/ai` -> `ranking.jd_from_brief()` (always Claude, `claude_model`, even when the local engine is selected; needs the Claude key). Test: test_ai_jd_and_outbox.py.
- Power Automate outbox (`app/pa_outbox.py`, `pa_outbox_on` default 0, same secret as the approvals feed): channel `pa` queues emails and Teams interview meetings in `pa_outbox`; feeds `/webhooks/outbox/mail|meetings`, callback `/webhooks/outbox/{id}/done?ok=&error=&link=`. Schedule form: date/time, duration, time zone (`pa_timezone`), panel + extra attendees (`attendee_users`, `attendee_emails`, stored in `interviews.attendee_emails`); one Teams meeting for candidate + panel + attendees, panel gets a brief mail. Flows "MITRA emails" (RSS -> Outlook Send an email V2 -> RSS done) and "MITRA interviews" (RSS -> Teams Create a Teams meeting -> RSS done with join link) built 2026-11-25 in the Mobily Infotech environment with token placeholder `PASTE-SECRET-HERE` (owner pastes the secret).
- Later 2026-11-25: AI JD helper also returns and fills `must_have_skills` / `nice_to_have_skills` (`ranking.JD_AI_SCHEMA`). Every new requisition is created as status `submitted` (= JRF draft with HR, JRF No at once; one button); HR's JRF card edits every field incl. headcount, justification, department, then raises it (HR → Finance → CEO). Flow "MITRA interviews" now: Teams meeting → Outlook "Send an email (V2)" to all attendees with the join link → done callback. WhatsApp: `whatsapp.template_status()` (Check connection reads template status from Meta); mitra_optin / mitra_followup APPROVED, real `whatsapp_message_mode` switched to `template` at the owner's request (bot + auto-contact were already on).
- Settings → 🗑️ Job positions (ADMIN only, `app/cleanup.py` `delete_job`, route `/settings/jobs/{id}/delete`, type the job number to confirm): deletes the job + applications + interviews/RFAs/offers/emails/notes/documents/WhatsApp chats/outbox/approvals; candidates who applied only there unless unticked; keeps JRFs, history, usage logs. Test: test_job_delete.py. Real DB: job #1 deleted at the owner's request (backup `%LOCALAPPDATA%/MITRA/backups/mitra-before-job-delete-*.db`); `pa_outbox_on` switched to 1 for the owner's flow test.
- 2026-11-26: a job post created by hand gets its JRF draft at once (`workflow.jrf_draft_for_job`); agent `_step_start_work` only for jobs whose JRF is approved; approval syncs the linked job. JRF approvals (all 3 levels: /approvals page, Teams feed, emails) carry EVERY JRF field (`jrf_fields.approval_fields`, '-' when empty) + the JD. Settings → 🗑️ Job positions & JRFs also deletes JRFs (`cleanup.delete_requisition`: approvals removed, job post kept and unlinked unless ticked). Owner keeps `agent_auto_jrf` ON (agent raises JRFs once MPP code + role type are set). All AI = Claude Haiku 5.5 (`claude_model`, `whatsapp_bot_model`).
- JRF auto-fill (`app/jrf_fill.py`): new JRF drafts (from a job post or the requisition form) are filled in the background from the job + creator (Requestor, Role, Team, New) and Claude Haiku (`purpose=jrf_autofill`: skills, experience, role, team, employment type, niche; never PO/codes/names/pay); a JD pasted into a skills box (>300 chars) moves to the JD; job edits sync into a draft JRF (`sync_from_job`); HR button `/requisitions/{id}/autofill`; Raise with no JD fills/writes it instead of refusing. WhatsApp: Meta's approved template text cached in `whatsapp_template_body_*` and used for chat history; `shared_number()` → bot hands over instead of saving when a number belongs to 2+ candidates. Test: test_jrf_autofill.py.
- 2026-11-26 afternoon, Power Automate timing: the RSS connector fetches a feed only ~every 30 min (whatever the trigger's
  1-minute setting says). Feed items are now dated by the FIRST fetch (`feed_seen_at` on approvals and pa_outbox,
  `approval_bridge.first_seen`) instead of creation time. Loop mode: decide URL with `loop=1` returns the next level of
  the same request as a 2nd RSS item and marks it `teams_loop_at` (kept out of the feed → no duplicate card); flow
  "MITRA approvals (Teams)" rebuilt as Initialize variable `item` + Do until (count 10, timeout P30D) around approval →
  decide → Flow-bot message → Set variable. Only level 1 waits for the poll. A looped level whose run dies is only in
  the portal (no 2nd card). Tests in test_approval_bridge.py / test_ai_jd_and_outbox.py.
- 2026-11-26 evening, end-to-end chain (owner's list): JRF fully approved → `agent.start_work_now` drafts the LinkedIn post and
  starts the job_post review at once (agent_enabled + agent_auto_post). HR approves → `careers.publish`: job on the careers
  website (`jobs.careers_published`) + LinkedIn item in the outbox (`pa_outbox.kind='linkedin'`, feed
  `/webhooks/outbox/linkedin`, done callback stores `linkedin_url`). Careers website = separate repo
  github.com/nightfury4352/MobilyInfotechCarrerWebsite (branch v1.0-careers-site, Vercel project mobilyinfotech-careers,
  https://mobilyinfotech-careers.vercel.app; Edge functions api/jobs.js + api/apply.js relay to MITRA with env
  MITRA_URL + MITRA_CAREERS_TOKEN). MITRA side `app/careers.py`: `/webhooks/careers/jobs`, `/webhooks/careers/apply`
  (header X-Careers-Token, multipart resume ≤5 MB, dedupe by email+job, source 'careers'); switches careers_on,
  careers_ack_email, careers_whatsapp (opt-in + stage contacted → bot details), careers_hr_review (details done →
  candidate_hr approval) — all default 0; Settings card `#careers`. Interview feedback: recommendation
  (`engage.RECOMMENDATIONS`), technical/communication/culture 1-5, strengths, concerns, feedback_by; "Feedback across
  rounds" table. RFA form `/applications/{id}/rfa/form` with every detail; raise from interview_3 needs 'documents to
  follow' (`raise_rfa(docs_later=True)`); packet_text carries all of it. Offer letter `app/offers.py` (imported in
  main.py as `offer_letters` — `offers` is a page function there): HTML + self-written PDF, private link
  `/webhooks/offer/{token}`, send via WhatsApp (text / `whatsapp_template_offer`) + email; `offer_auto_send` default 0.
  Test: test_careers_offer_flow.py. Not built yet: the "MITRA LinkedIn" Power Automate flow (needs the owner's LinkedIn
  connection).
- UI restyled to the Mobily Infotech website look (style.css v4/v5 layers: navy sidebar, cyan/blue accents, Inter,
  rounded buttons) — styles only. "Jobs & ranking" renamed "Job posts" (nav, jobs page, dashboard button).
  Left panel keeps its scroll position across pages (sessionStorage `mitra-side-scroll`, script in base.html).
- RFA draft after interview round 2 (`rfa_draft_after_round2`, default 0, Agent page): `documents.draft_rfa()` /
  `after_interview_result()` hooked into web + Copilot feedback, agent catch-up `_step_rfa_draft`; `rfas.status='draft'`
  starts no chain; `live.py` doesn't count drafts as raised. Test: test_rfa_draft.py. Launch config `mitra-rfa-demo`
  (port 8004, temp DB) for looking at it.
- Real DB: requisition #1 (SCM Functional Consultant) created as a saved JRF draft (status submitted, MPP code/budget/
  justification blank), linked to job #1. Owner's test candidate "John KH" removed (backup
  `backups\2026-11-25-1110-before-johnkh-reset`). Desktop\Sample TestData: 7 Naukri resumes rewritten with the owner's
  and friends' names/contacts (they agreed); originals in Desktop\Sample TestData - originals.

## State as of 2026-11-24
- WhatsApp: the owner's own business number (IDs in Settings, not here). Templates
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
