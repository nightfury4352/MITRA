# TalentFlow — original design (superseded)

> Historical first design. The current, detailed architecture is in [ARCHITECTURE.md](ARCHITECTURE.md); the Copilot plan is in [COPILOT_INTEGRATION.md](COPILOT_INTEGRATION.md).

## 1. Goal

Automate the Talent Acquisition (TA) process end to end, with the biggest win being
**AI ranking of the ~100 resumes that arrive per job posting** against the job
description, the moment they land in Zoho Recruit.

Zoho Recruit (trial) stays the **system of record for candidates and resumes**.
TalentFlow is the **workflow + intelligence layer**: requisitions, approvals,
ranking, outreach, interviews, RFA, offer and onboarding — stored in a local
SQLite database.

Microsoft **Copilot Studio agent flows** (first priority) or **Power Automate
cloud flows** (fallback) handle the Microsoft-side actions: Teams approvals and
posting to LinkedIn.

## 2. Architecture

```mermaid
flowchart LR
    subgraph Zoho["Zoho Recruit (trial)"]
        ZJ[Job Openings]
        ZC[Candidates + Resumes]
        ZW[Workflow rule webhook]
    end

    subgraph TF["TalentFlow (FastAPI + SQLite)"]
        UI[Web UI - role based]
        WF[Workflow + approval engine]
        RK[Ranking engine - Claude API]
        SY[Zoho sync - webhook + poller]
        OUT[Flow dispatcher - outbound webhooks]
        API[Inbound flow API - X-API-Key]
        DB[(SQLite talentflow.db)]
    end

    subgraph MS["Microsoft"]
        CS[Copilot Studio agent flow]
        PA[Power Automate flow - fallback]
        T[Teams approvals]
        LI[LinkedIn]
        OL[Outlook]
    end

    ZW -- new candidate --> SY
    SY -- pull candidates/resumes --> ZC
    SY --> DB
    SY --> RK --> DB
    UI <--> WF <--> DB
    WF -- job approved / email / events --> OUT
    OUT --> CS
    OUT -.fallback.-> PA
    CS --> T
    CS --> LI
    CS --> OL
    CS -- callback: posted url / decision / reply --> API --> WF
    WF -- push job opening / status --> ZJ
```

| Layer | Choice | Why |
|---|---|---|
| Backend | Python 3.13 + FastAPI | Simple, fast, great for webhooks + APIs |
| UI | Server-rendered Jinja2 + plain CSS | No build step, easy to navigate |
| DB | SQLite (`talentflow.db`) | Zero setup, single file, easy backup |
| AI | Anthropic Claude API (`claude-opus-5-5`) with structured JSON output | Consistent, explainable scores |
| Resume parsing | `pypdf`, `python-docx` | PDF / DOCX / TXT |
| Zoho | REST v2 + OAuth2 refresh token | Works with trial |
| Microsoft | Outbound HTTP webhooks + inbound REST callbacks | Works with both Copilot Studio agent flows and Power Automate |

## 3. End-to-end process (as implemented)

```mermaid
flowchart TD
    A[HOD creates Job Requisition<br/>role, experience, skills, headcount] --> B[HR converts to JRF<br/>Onsite / MIT / Contract, budget, JD]
    B --> C{JRF approvals<br/>1 HR -> 2 Finance -> 3 CEO}
    C -- rejected --> X1[Closed]
    C -- approved --> D[Job Opening created<br/>pushed to Zoho]
    D --> E{Human review of job post}
    E -- approved --> F[Copilot Studio agent flow<br/>posts to LinkedIn, calls back with URL]
    F --> G[Resumes arrive in Zoho<br/>webhook / poll]
    G --> H[AI ranks each resume vs JD<br/>score 0-100 + reasons]
    H --> I[Recruiter shortlists good matches]
    I --> J[Outreach email<br/>AI-drafted, sent via SMTP or flow]
    J --> K[Candidate responds<br/>notice period, CTC, location captured]
    K --> L{Criteria met?}
    L -- no --> X2[Rejected / on hold]
    L -- yes --> M{HR approval to proceed}
    M -- approved --> N[Manual screening<br/>notes + status pushed to Zoho]
    N --> O{Panel review of profile}
    O -- approved --> P[Interview Round 1 -> 2 -> 3<br/>schedule + feedback]
    P --> Q{RFA - Request for Approval<br/>with interview feedback<br/>1 HR -> 2 Finance -> 3 CEO}
    Q -- approved --> R[Offer released]
    R --> S[Offer accepted -> Onboarded]
```

### Candidate pipeline stages

`new → ranked → shortlisted → contacted → responded → hr_approval → screening →
panel_review → interview_1 → interview_2 → interview_3 → rfa → offer → onboarded`
plus terminal states `rejected`, `withdrawn`, `on_hold`.

Every transition is written to `activity_log` and (optionally) emitted as a flow event.

## 4. Data model (SQLite)

| Table | Purpose | Key columns |
|---|---|---|
| `users` | People + role (HOD, HR, FINANCE, CEO, RECRUITER, PANEL, ADMIN) | name, email, role |
| `requisitions` | HOD requisition + HR JRF fields | title, department, min/max_exp, skills, headcount, role_type, budget, jd_text, status |
| `jobs` | Job openings created from approved JRFs | requisition_id, title, jd_text, zoho_job_id, posting_status, linkedin_url |
| `candidates` | Person (mirrors Zoho candidate) | zoho_candidate_id, name, email, phone, resume_text, resume_file |
| `applications` | Candidate × Job — the pipeline row | stage, ai_score, ai_recommendation, ai_result_json, notice_period_days, current/expected_ctc |
| `approvals` | Generic multi-level approval engine | entity_type (jrf / job_post / candidate_hr / panel / rfa), entity_id, level, approver_role, status, comments |
| `interviews` | 3 interview rounds | application_id, round, panel_names, scheduled_at, mode, rating, feedback, result |
| `offers` | Offer + onboarding | application_id, ctc, joining_date, status |
| `emails` | Outreach log | application_id, subject, body, status, channel |
| `activity_log` | Audit trail | entity_type, entity_id, action, details, actor |
| `flow_events` | Outbound/inbound webhook log | direction, event, payload, status, response |
| `settings` | Key/value config (API keys, URLs, thresholds) | key, value |

### Approval engine

One table serves all five approval types. Creating an approval chain inserts one
row per level; only the lowest pending level is "active". Approving the last
level fires the completion hook (e.g. JRF approved → create job; RFA approved →
offer can be released). Rejecting any level rejects the chain.

| Chain | Levels |
|---|---|
| JRF | HR → FINANCE → CEO |
| Job post review | HR (or RECRUITER) — then LinkedIn flow |
| Candidate proceed | HR |
| Panel review | PANEL |
| RFA | HR → FINANCE → CEO |

## 5. AI ranking design

* Trigger: new application (Zoho webhook, poller, or manual upload) or "Re-rank all".
* Input: JD + requisition (experience range, must-have skills, location, role type) + resume text.
* Model: `claude-opus-5-5`, structured JSON output (schema enforced), runs in a
  background worker pool (4 parallel) so 100 resumes rank in minutes.
* Output per candidate:
  * `overall_score` 0-100 and sub-scores: skills, experience, education/certs, domain
  * `recommendation`: strong_match / good_match / possible / not_a_fit
  * `matched_skills`, `missing_skills`, `strengths`, `concerns`
  * Extracted facts: total years exp, current title/company, notice period, location
  * `summary` (2-3 lines a recruiter can read in 5 seconds)
  * `screening_questions` tailored to the gaps
* Weighted score formula is computed in code from sub-scores (configurable weights) so
  rankings are stable; Claude's own overall score is stored for reference.
* Guardrails: prompt instructs the model to ignore name, gender, age, religion,
  photo, marital status and other protected attributes; humans make every
  decision — AI only orders the list.

## 6. Integrations

### 6.1 Zoho Recruit

* Auth: Zoho **Self Client** → client id, secret, refresh token (scope
  `ZohoRecruit.modules.ALL,ZohoRecruit.settings.ALL`). Data centre configurable
  (`.com`, `.in`, `.eu`, `.com.au`).
* Inbound: Zoho Workflow Rule (module Candidates/Applications, on create) →
  Webhook → `POST /webhooks/zoho?token=...` with candidate id + job opening id.
* Fallback: poller every N minutes pulls candidates associated with each open job.
* Pull: candidate record + resume attachment → text extraction → rank.
* Push: create Job Opening when JRF is approved; update candidate status on stage change.

> Local machine note: Zoho can only reach a webhook on a public URL. Use the poller,
> or expose the app with a tunnel (e.g. `ngrok http 8000`, Cloudflare Tunnel).

### 6.2 Copilot Studio agent flow (priority) / Power Automate

TalentFlow emits events by `POST`ing JSON to a configured flow URL with header
`X-TalentFlow-Event`. Configure one URL per event, or one URL that switches on
`event`.

| Event | When | Flow should |
|---|---|---|
| `job_post.review_requested` | Job post submitted for review | (Option B) Teams approval → call back decision |
| `job_post.approved` | Human approved job post | Post to LinkedIn → call back with post URL |
| `candidate.outreach` | Recruiter sends outreach (channel = flow) | Send Outlook email |
| `approval.requested` | Any approval level becomes active | Notify approver in Teams |
| `stage.changed` | Any pipeline move | Optional logging / notifications |

Inbound callbacks (header `X-API-Key`):

| Endpoint | Use |
|---|---|
| `POST /api/flows/job-post/{job_id}/posted` | `{ "linkedin_url": "..." }` |
| `POST /api/flows/job-post/{job_id}/decision` | `{ "decision": "approve"/"reject", "comments": "", "by": "" }` |
| `POST /api/flows/candidate-reply` | `{ "email": "...", "job_id": 1, "notice_period_days": 30, "expected_ctc": "...", "message": "..." }` |
| `GET /api/jobs/{id}/ranked` | Ranked list for an agent to read/answer questions |

LinkedIn note: the standard Power Automate LinkedIn connector posts to a
**member profile / company page as a share** — it does not create a LinkedIn
"Job" listing (that needs LinkedIn's Job Posting partner API). The flow posts the
job announcement with the apply link.

### 6.3 Email

Outreach email is drafted by Claude from the JD + candidate summary, edited by the
recruiter, then sent via **SMTP** (Outlook/Gmail app password) or via the
`candidate.outreach` flow. Replies are captured manually in the UI or by the
`candidate-reply` callback.

## 7. UI navigation

Left sidebar, always visible, "Acting as" role switcher at the top:

1. **Dashboard** — counts per stage, pending approvals for my role, recent activity
2. **Requisitions** — HOD creates; HR converts to JRF; approval timeline
3. **Jobs** — openings, posting status, LinkedIn link, *Ranked candidates* board
4. **Candidates** — searchable list across jobs, stage filter
5. **Approvals** — my inbox (JRF / job post / HR proceed / panel / RFA)
6. **Interviews** — upcoming rounds, feedback capture
7. **Offers & Onboarding**
8. **Settings & Integrations** — Claude key, Zoho creds, flow URLs, SMTP, weights,
   integration log

## 8. Security & limits

* Local single-site app; the role switcher is **not authentication**. Before
  putting it on a network, add SSO (Entra ID) or at least password login.
* Secrets stored in `settings` table / `.env` on the local machine only.
* Inbound endpoints require `X-API-Key` (flows) or `token` query (Zoho webhook).
* Candidate data is sent to the Claude API for ranking — confirm this is OK with
  your data-protection policy.
* Zoho trial API limits apply (calls/day); the poller uses incremental `modified since`.
