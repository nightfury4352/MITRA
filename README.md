# MITRA (Mobily Infotech Recruitment AI) — AI resume ranking + TA workflow for Zoho Recruit

*Formerly called TalentFlow (renamed on 21 Nov 2026).*

Ranks every resume that arrives in Zoho Recruit against the job description
(using Claude), and runs the whole TA process: HOD requisition → JRF with 3
approvals → job post review → LinkedIn (via Copilot Studio / Power Automate) →
ranking → outreach → HR approval → screening → panel review → 3 interview
rounds → RFA with 3 approvals → offer → onboarding.

Architecture (technical, incl. known risks): [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · Copilot plan: [docs/COPILOT_INTEGRATION.md](docs/COPILOT_INTEGRATION.md)

---

## 1. Run it

```powershell
powershell -ExecutionPolicy Bypass -File .\run.ps1
```

MITRA opens at **http://localhost:8001**. Port 8001 matches the Zoho redirect URI, so keep it.
The first run on a laptop takes about a minute while it sets up Python packages in
`%LOCALAPPDATA%\MITRA\venv`. That folder lives outside OneDrive on purpose.

### Using MITRA on another laptop (OneDrive)

The whole project lives in `OneDrive\Desktop\MyJohn`: the code, `mitra.db` (all jobs, candidates
and settings, including the Zoho connection) and `uploads\` (resume files). OneDrive syncs it to any
laptop where you sign in with the same Microsoft account.

1. On the old laptop, stop MITRA (Ctrl+C) and wait for the OneDrive icon to show the green tick.
2. On the new laptop, sign in to OneDrive with the same account and wait for `Desktop\MyJohn` to appear.
   Right-click the `MyJohn` folder and choose **Always keep on this device**.
3. Install Python 3.12+ from python.org (tick **Add python.exe to PATH**).
4. Open PowerShell in the `MyJohn` folder and run `powershell -ExecutionPolicy Bypass -File .\run.ps1`.

Only run MITRA on **one laptop at a time**. Two copies writing to the same synced database can
create a "conflict" copy. Zoho stays connected and no re-login is needed.

## 2. Add your Claude API key (needed for ranking)

1. Create a key at https://console.anthropic.com → **API keys**.
2. In MITRA go to **Settings & Integrations → Claude AI**, paste it, click **Test Claude**.

Defaults: model `claude-opus-5-5`, effort `medium`, 4 parallel workers
(about 100 resumes in a few minutes). Score weights and the shortlist
threshold can be changed on the same screen.

How a score is made: Claude returns sub-scores for skills, experience,
education and domain, plus matched/missing skills, strengths, concerns and
screening questions. MITRA combines the sub-scores with your weights, so
the ranking stays consistent. The prompt tells the model to ignore protected
attributes (name, gender, age and so on). People make every decision; the AI
only orders the list.

## 3. Connect Zoho Recruit (trial works) - guided, about 3 minutes

Open **Settings → Zoho Recruit** and follow the 3 steps on screen:

1. **Create API client.** Choose your data centre (`zoho.in` = India). Open the Zoho API Console, then
   **Add Client → Server-based Applications**, and set the Redirect URI to the one MITRA shows
   (`http://localhost:8000/zoho/callback`). Paste the Client ID and Secret.
2. **Sign in.** Click **Connect to Zoho**, log in and press **Accept**. You land back in MITRA, connected.
   (A Self Client "grant code" paste option is there too.)
3. **Live sync.** MITRA checks Zoho **every 2 minutes**. It imports new job openings, finds new applicants
   on every job, downloads their resume attachments and **ranks them straight away**. New top matches show up on Home.
   For *instant* updates, expose the app with `cloudflared tunnel --url http://localhost:8000`
   (or ngrok) and add the Zoho Workflow Rule webhook shown on that page.

If applicants don't come through, open **Diagnostics** on the Zoho page. It shows the raw data your Zoho
edition returns (field names differ slightly between editions), so the mapping in `app/zoho.py` can be adjusted.

## 3b. Find candidates online (AI sourcing)

Open a job → **🔍 Find online** (or the sidebar's *Find candidates online*) and add optional hints such as
location or industry. Claude uses web search to look through public professional profiles (GitHub, portfolios,
Stack Overflow, public profile pages) and returns people with a fit score and the reasons.
*"Link seen in search"* means the URL came straight from a search result. Click **Add to job** to put a person
into the ranked list. They are ranked on their public profile, and you can upload their resume later for a full ranking.
Only public professional info is used. Review each profile yourself and follow each site's terms and your privacy laws.

**Without Claude:** Settings → AI engine → **Find candidates online** → *Ollama web search*. Create a free key at
[ollama.com → Settings → Keys](https://ollama.com/settings/keys), paste it there and click **Save & test Ollama search**.
MITRA then searches with words built from the job (title, skills, location — never candidate data) and the AI engine
you chose (the local LLM, for example) picks the people from the results. With the local LLM a search takes about 5–10 minutes.


## 3c. Tracking candidates, interviews and emails

* **⭐ Candidate tracker** (sidebar): a board of every good match and every active candidate, by stage. Each card shows
  the next step and how long they've waited (amber = overdue), plus one-click actions (Shortlist, Outreach, Follow up,
  Ask HR, Schedule). Click ★ to track a candidate; "Tracked only" filters to them.
* **📅 Schedule interview** (candidate page or tracker): pick date/time/duration/mode, add interviewer emails, and
  MITRA emails the candidate an invite **with a calendar attachment (.ics)** plus a brief to the panel.
  Reschedule or cancel from the Interviews page, which groups interviews into Needs feedback / Today / Tomorrow / This week.
* **✉️ Emails**: every candidate has an email composer with templates (outreach, follow-up, interview invite,
  reschedule, rejection, offer) and AI-personalised outreach. Edit templates in **Settings → Email templates**.
  The **Communications** page lists every email and who has waited 3+ days for a follow-up.
* **Notes & timeline** on each candidate combine notes, emails and every stage change.
* **Ranking starts by itself**: as soon as a Claude API key is saved, every applicant who was waiting is ranked,
  and every new applicant is ranked as it arrives.

## 4. Copilot Studio agent flows (first choice) / Power Automate

MITRA sends events to flows over HTTP, and flows call MITRA back.
Set an **Inbound API key** in Settings. Every call a flow makes to MITRA
must send the header `X-API-Key: <that key>`.

### Flow A: job post → LinkedIn (after human approval)

In Copilot Studio go to **Flows → New agent flow**. (In Power Automate, create an *Instant cloud flow* instead.)

1. **Trigger:** *When an HTTP request is received* (in Power Automate this is the *Request* connector, a premium connector). Use this JSON schema:
   ```json
   {"type":"object","properties":{"event":{"type":"string"},"data":{"type":"object","properties":{
     "job_id":{"type":"integer"},"title":{"type":"string"},"location":{"type":"string"},
     "experience":{"type":"string"},"must_have_skills":{"type":"string"},
     "linkedin_post_text":{"type":"string"},"jd_text":{"type":"string"},
     "callback_posted_url":{"type":"string"},"callback_decision_url":{"type":"string"}}}}}
   ```
2. **LinkedIn V2 → Share an article / Create a share.** Text = `data.linkedin_post_text`, or build one from the title and skills.
3. **HTTP:** POST to `data.callback_posted_url` with header `X-API-Key`. Body: `{"linkedin_url": "<url of the post>"}`.
4. Save, copy the trigger URL, and paste it into **Settings → job_post.approved**. Click **Test**.

Where the human review happens:
* **In MITRA (default).** The recruiter clicks *Submit for human review*, HR approves on the **Approvals** page, and Flow A runs.
* **In Teams.** Set *Job post human review happens in* to **Teams**, and build **Flow B** on `job_post.review_requested`: trigger, then *Approvals → Start and wait for an approval* (post text in the details), then POST to `data.callback_decision_url` with body `{"decision":"approve"|"reject","comments":"...","by":"<approver>"}`. On approve, MITRA fires Flow A.

### Flow C: outreach email via Outlook (optional, SMTP also works)

Trigger on `candidate.outreach`, then *Office 365 Outlook → Send an email (V2)* with To = `data.to`, Subject = `data.subject`, Body = `data.body`.
For replies, a second flow (*When a new email arrives*, filtered on the subject) can POST to `data.reply_callback_url` (`/api/flows/candidate-reply`) with body
`{"email": "<from>", "message": "<body>", "notice_period_days": 30, "expected_ctc": "..."}`.
Use an *AI Builder / Copilot "extract information"* step to pull out the notice period and CTC.

### Flow D: approval notifications in Teams (optional)

Trigger on `approval.requested` (data: `type_label`, `title`, `level`/`of`, `approver_role`, `approvers` (+ backups), `chain`, `details` = the JRF or the candidate with score, interviews, documents and proposed terms, `details_text` = the same as plain text, `link`), then post a Teams message or adaptive card to the right person or channel.
To approve from Teams, POST to `/api/approvals/{approval_id}/decide` with `{"decision":"approve","comments":"","by":"name"}`.

### Copilot Studio agent: chat with your pipeline

Add these endpoints as **REST API / custom connector tools** on a Copilot agent (header `X-API-Key`):

| Tool | Endpoint |
|---|---|
| List jobs | `GET /api/jobs` |
| Top ranked candidates | `GET /api/jobs/{id}/ranked?limit=10` |
| Pending approvals | `GET /api/approvals/pending?role=CEO` |
| Decide approval | `POST /api/approvals/{id}/decide` |

The agent can then answer questions such as "Who are the top 5 for the Python role?" or "What's waiting for my approval?"

**Recommended: the MITRA Copilot API** (`/api/copilot/v1`, 21 operations, OFF by default; `list_pending_approvals` + `get_approval` show what is pending, who must approve and the candidate / JRF details). The full reference with
setup steps, who-can-do-what, inputs, examples and errors is **inside the portal: sidebar → 🧩 API docs (Copilot)**
(`/api-docs`). Short version: switch it on in Settings → LinkedIn & Microsoft → *Copilot Studio agent* with its own
API key; in Copilot Studio add a **REST API** tool from `https://<your address>/api/copilot/v1/openapi.json` (copy:
`docs/copilot-openapi.json`), API-key auth with header `X-API-Key`, and set `X-MITRA-User` → **System.User.Email** and
`X-MITRA-User-Id` → **System.User.Id** (fixed values, never AI-filled).

Operations: start here (`get_my_access`, `get_briefing`) · look-ups (`find_jobs`, `get_top_candidates`,
`find_candidates`, `get_candidate`, `get_search_results`) · hiring (`raise_requisition`, `publish_job`) · sourcing
(`source_candidates`) · engage (`reach_out`, `reach_out_top`, `chase_no_reply`) · interviews (`schedule_interview`,
`schedule_round`, `record_interview_result`) · closing (`selection_terms`, `update_stage`) · approvals (`decide_approval`).
Every answer has `say`, `data` and up to 3 `next_actions`; actions return a preview + `confirmation_token` first.

### Users & access (who may do what)

Settings → **Users & access**: download the template, fill one row per person (work email = Teams sign-in, role,
departments, Finance approval limit in LPA, can see CTC, extra / removed permissions, backup approver, active),
upload it (CSV or Excel), check the preview, apply. The role gives the defaults (matrix on the same page and on
`/api-docs`); the sheet adds the exceptions. The Teams Entra object ID is linked on a person's first chat and checked on
every call after that. An RFA within the approving Finance person's limit is final after Finance (the CEO level is
skipped and logged). Approval notices to flows list the approvers and their backups.

## 5. Email (SMTP)

In **Settings → Email**, for Office 365 use `smtp.office365.com:587` with an
account that has SMTP AUTH enabled. For Gmail use `smtp.gmail.com:587` with an
app password. You can also pick *I'll send it myself* when sending outreach, and
the email is just logged.

## 6. Day-to-day flow

| Who | Where | What |
|---|---|---|
| HOD / HR | Requisitions → New | Paste the HOD's email (the agent reads it) or fill in the form, incl. **MPP code** → **Submit to HR** |
| HR | Requisition → JRF | **MPP code**, role type (Onsite/MIT/Contract), budget, **Draft JD with AI** → **Raise JRF** |
| HR, Finance, CEO | Approvals | Approve in turn. On the last approval the job is created (and pushed to Zoho) |
| Recruiter | Job → Job post & LinkedIn | **Draft with AI** → **Submit for human review** → posted by the flow |
| Recruiter | Job → Ranked candidates | Resumes arrive from Zoho or by upload and are ranked. **Shortlist all ≥ 70** |
| Recruiter | Candidate | **Draft outreach email** → send → record reply (notice period, CTC) → **request HR approval** |
| HR | Approvals | Approve to proceed |
| Recruiter | Candidate | Screening notes → **Passed → send to panel** |
| Panel | Approvals | Approve profile for interview |
| Recruiter / Panel | Candidate | Schedule rounds 1-3, record feedback |
| Recruiter | Candidate | All 3 rounds passed → **Selected → HR discussion & documents** (checklist created) |
| Recruiter / HR | Candidate → documents | **Request documents by email**, upload what arrives (auto pre-check), **HR verifies** each one |
| HR | Candidate → HR discussion | Notes, agreed CTC, designation, joining date → **Raise RFA** (only when every document is verified/waived) |
| HR, Finance, CEO | Approvals | Approve RFA (interview feedback is shown) |
| HR | Candidate / Offers | **Release offer** → **Joined → Onboarded** |

## 6b. Local LLM (rank on this laptop instead of Claude)

**Settings → AI engine & Claude → AI engine for ranking**: choose **Claude API** or **Local LLM (on this laptop)**.
The local engine uses [Ollama](https://ollama.com) (installed here, starts with Windows) and the `qwen3:4b` model.
Resumes never leave the laptop and it costs nothing, but on this laptop's processor it takes about 1½–2 minutes per
resume (measured: 99 s) and is less accurate than Claude. Close other heavy apps while it ranks: when memory runs
short Windows swaps and a resume can take 10+ minutes. Ranking, JD / LinkedIn / outreach drafts and HOD-email reading follow the
switch; **Find candidates online** always uses Claude (web search). Every local call is logged (`local_llm_calls`).
More models: `ollama pull qwen3:8b` (more accurate, ~2× slower), then pick it in the same card.

## 6c. MITRA Agent (HR's flow, automated)

Sidebar → **🤖 MITRA Agent**. **OFF by default.** Use **Preview** to see what it would do, then switch it on.
While ON it checks every few minutes and, step by step (each step can be switched off):

1. reads a pasted HOD email into a requisition and captures the **MPP code** (only a code that really appears in the email);
2. raises the **JRF** once the MPP code and role type are known (drafts the JD if missing) → HR → Finance → CEO;
3. after JRF approval, **starts work**: drafts the LinkedIn post and sends it for HR review;
4. reminds approvers whose approval has waited too long (Teams flow if set up; max 3 reminders);
5. when a candidate passes all 3 rounds: **HR discussion & documents** stage, checklist, document-request email,
   reminders when overdue;
6. pre-checks uploaded documents — **HR verifies** them (the agent never does);
7. raises the **RFA** when every document is verified and HR has recorded the agreed CTC → HR → Finance → CEO;
8. **releases the offer** (and emails the candidate) when the RFA is fully approved.

It never approves or rejects anything. The document checklist and timings are on the same page.

**Live dashboard:** sidebar → **📈 Agent live** (`/agent/live`) — opens automatically when you switch the agent ON.
It refreshes every 3 seconds: agent status and a countdown to its next run, today's numbers (resumes in, ranked,
contacted, WhatsApp, interviews, approvals waiting, agent actions) that count up with a “+N” when they change, the
pipeline funnel, activity per hour, a live feed, and an estimate of recruiter hours saved.

**Outreach after ranking (OFF by default):** tick *After ranking: shortlist … and send the outreach email*. Everyone
ranked at or above the shortlist score (Settings → Ranking, default 70) is shortlisted and gets the **Outreach** email
template (max 20 per run, adjustable), then moves to *Contacted*. Never twice for the same application. The extra
option *Outreach also starts WhatsApp* treats the resume's phone number as agreeing to WhatsApp, so the WhatsApp step
sends the opt-in template; use it only when candidates agreed to WhatsApp contact when they applied.

**Resume inbox folder (OFF by default):** on the same page, *📂 Resume inbox folder*. Switch it on and MITRA creates one
folder per open job (default `resume-inbox\<Job title> #<id>`, or a folder you choose). Drop .pdf / .docx / .txt files
into a job's folder: within a minute each is imported (name, email and phone read from the resume), moved to
`_imported` (unreadable ones to `_failed` with the reason), and ranked if auto-ranking is ON. A folder named exactly
like a job (without `#id`) also works.

**Test set:** `python -m scripts.make_test_data --email you@… --phone … --pdf --load-jobs` writes 10 JDs and 100 made-up
resumes (3 strong / 4 partial / 3 weak per job, all with your contact details) to `test-data\` (git-ignored) and
creates the 10 jobs. Copy the folders in `test-data\Resumes` into the resume inbox to run the whole flow.

## 6d. WhatsApp chat bot (Meta WhatsApp Cloud API)

The MITRA Agent can chat with candidates on WhatsApp: it collects **notice period, current / expected CTC, preferred
location and availability**, answers questions about the job and the hiring process **from the JD only**, **offers
interview slots and books the one the candidate picks** (normal scheduling: interview row + `.ics` invite by email),
and **chases missing documents** for the HR discussion. Replies land on the candidate page (💬 WhatsApp card) and in
the timeline. Every AI reply goes through the AI engine switch (Claude via `claude_usage.create()`, or the local LLM).

**Two switches, both OFF by default:** the MITRA Agent itself and **Agent page → 💬 WhatsApp bot**. While either is
OFF, incoming messages are only stored for a recruiter and nothing is sent automatically.

**Extra options on the Agent page (both OFF by default):**
* **Message candidates directly** — no consent tick: every candidate from *Shortlisted* onwards with a phone number on
  the resume gets the opt-in message (one chat per number, max per run). Only reaches people who messaged you in the
  last 24 h unless you use approved templates + a Meta payment method.
* **Reply to anyone who messages your WhatsApp number** — a number that matches a resume is linked to that candidate
  and gets the normal bot; anyone else is asked whether they applied and for which role (open roles are shared). An
  email that matches an application is only flagged for a recruiter to confirm. Max replies per number per day.
* **Instructions for the bot** — your own rules in plain words; the fixed safety rules always win.
* The bot always uses **Claude Haiku** (Haiku 5.5 by default), whatever model ranking uses.

**It hands the chat to a recruiter** (and stays quiet until someone clicks *Hand back to the bot*) for: salary / budget
questions or negotiation, complaints, offer questions, rescheduling, "not interested", questions it can't answer from
the JD, two unclear replies in a row, or when the candidate asks for a person. Handovers show as **needs a person** on
the Agent page and in red on the candidate page. A recruiter can also click **👤 Take over** at any time.

**Opt-in (Meta rule):** a recruiter ticks **☑ Candidate agreed to WhatsApp** on the candidate page (e.g. after a call)
→ MITRA sends the approved opt-in template → the bot only chats after the candidate replies **YES**. **STOP** always
ends WhatsApp for that candidate. Free-form messages are only possible within **24 hours** of the candidate's last
message; after that MITRA sends the approved follow-up template and continues when they reply.

**Message type (Settings → WhatsApp):** the owner chose **plain text only** (default since 24 Nov 2026). MITRA then
never sends a template. Meta delivers plain text only to someone who messaged your WhatsApp number in the last 24
hours; otherwise Meta refuses it (error 131047) and the chat shows it as **failed** with the reason. A refused opt-in
is retried by the agent at most 3 times, spaced by the reminder hours. Switch to **Approved templates** to reach
candidates who haven't written to you (then the two templates below are needed).

### Setup checklist (owner)

Business verification is **not needed to start**: an unverified business can message about 250 new people a day
(replies are unlimited). Verify later (business.facebook.com → Settings → Security centre, once the app exists) to
raise the limit.

1. **App:** developers.facebook.com → My apps → Create app → use case **Connect on WhatsApp** → choose your business
   portfolio. (Done on 23 Nov 2026: app "MITRA".)
2. **Test number first:** Use cases → Customize → **Step 1. Try it out**: Meta's free test number, its **Phone number
   ID**, **Generate token** (lasts 24 hours), and the **To** list (up to 5 phones you may message — add your own).
3. **Own number later:** **Step 2. Production setup** → add a number that is **not** on the WhatsApp app and can get an
   SMS or call; Meta approves the display name. Use its Phone number ID instead.
4. **Permanent token (for daily use):** Business settings → Users → **System users** → Add (Admin) → assign the app and
   the WhatsApp account → **Generate token** with `whatsapp_business_messaging` and `whatsapp_business_management`,
   no expiry.
5. **App secret:** App settings → Basic → App secret → Show. MITRA uses it to verify every incoming message
   (`X-Hub-Signature-256`); unsigned or wrongly signed requests are refused.
6. **MITRA Settings → 💬 WhatsApp:** paste the Phone number ID, the token and the app secret, and type a long random
   **verify token**. Click **Save & check connection** — MITRA asks Meta about the number (sends no message).
7. **Public address — ngrok** (free; no domain needed). Sign up at ngrok.com, copy your **authtoken** (Getting
   Started → Your Authtoken) and claim your free **static domain** (Domains, e.g. `your-name.ngrok-free.app`). Then:
   ```powershell
   winget install ngrok.ngrok
   ngrok config add-authtoken <your authtoken>
   ngrok http 8001 --url=your-name.ngrok-free.app
   ```
   (Older ngrok versions use `--domain=` instead of `--url=`.) Keep that window open while MITRA runs. Put
   `https://your-name.ngrok-free.app` in Settings → WhatsApp → Public address.
   **Through the tunnel only `/webhooks/…`, `/api/flows/…` and `/api/copilot/…` answer** (each checks its own secret);
   every MITRA page returns 403 there and stays on this laptop (`_via_tunnel` in `app/main.py`).
8. **Webhook:** Meta → Use cases → Customize → **Configuration** → Callback URL
   `https://your-name.ngrok-free.app/webhooks/whatsapp`, Verify token = the same text → Verify and save → subscribe to
   **messages**.
9. **Templates** (WhatsApp Manager → Message templates → Create, category **Utility**, language English):
   * `mitra_optin`: *Hi {{1}}, this is {{2}} Talent Acquisition about your application for {{3}}. May we use WhatsApp
     to share updates and schedule interviews? Reply YES to agree or STOP to opt out. We will only use this chat for
     messages about your job application.*
   * `mitra_followup`: *Hi {{1}}, {{2}} Talent Acquisition here with an update on your {{3}} application. Please reply
     to this message to continue. We will only use this chat for messages about your job application.*
   (In the editor type only `{{` — it inserts the next variable number itself. Meta needs this length for 3 variables.)
   ({{1}} first name, {{2}} company, {{3}} job title.) Wait for **Approved**. Different names/language → change them
   in Settings → WhatsApp.
10. **Agent page → 💬 WhatsApp bot:** choose the steps, the interview days / times, length and joining link, then
    switch it ON (the MITRA Agent must be ON too). Try it first with a colleague's phone as a made-up candidate (with
    the test number, that phone must be on the **To** list).

MITRA uses Graph API **v25.0** (Settings → WhatsApp → Graph API version); an old `v21.0` setting is upgraded on start.

**Costs:** Meta charges per message template / conversation (India "utility" rates are low; replies inside the 24-hour
window are free). Each bot reply is one small AI call (shown as *WhatsApp chat (agent)* in Settings → AI usage).

## 6e. Hosting on Vercel (demo)

Vercel → Add New → Project → import this GitHub repo (Framework: FastAPI / Other; entry point `index.py`).
Set the **Production Branch** (Settings → Git) to the branch you want live, and add an environment variable
**`MITRA_ACCESS_KEY`** (any long password — type it yourself). Every page then asks for it (any user name).
Without it the site shows "MITRA is not open yet".

What is different on Vercel (it is a serverless platform):
- The database is a fresh SQLite file in `/tmp` — it **resets** whenever Vercel starts a new instance, and two
  instances don't share it. Settings, keys and imported candidates are not kept. Use it to demo, not to run hiring.
- No background work: no Zoho 2-minute sync, no agent loop, no resume-inbox folder, no ranking queue on startup.
  Buttons still work per request (a long AI ranking may be cut off by the function time limit).
- The local LLM (Ollama on the laptop) is not reachable — use Claude in Settings → AI engine.
- Zoho's redirect URL is `http://localhost:8001/zoho/callback`, so Zoho sign-in only works on the laptop.
For real use, host it on an always-on machine with a disk (see `docs/MITRA-Data-Storage-and-Connections.docx`).

**WhatsApp bot on Vercel.** Because the database resets, the bot reads its keys and switches from Vercel's
environment variables (on Vercel these always win over what the Settings / Agent pages saved). Add them in
Vercel → Project → Settings → Environment Variables, then **Redeploy**:

| Variable | Value |
|---|---|
| `WHATSAPP_PHONE_NUMBER_ID` | Phone number ID from Meta → WhatsApp → API Setup |
| `WHATSAPP_ACCESS_TOKEN` | permanent (system user) access token |
| `WHATSAPP_APP_SECRET` | Meta app → App settings → Basic → App secret |
| `WHATSAPP_VERIFY_TOKEN` | any word you choose; type the same in Meta's webhook form |
| `ANTHROPIC_API_KEY` | your Claude API key (the bot always uses Claude Haiku) |
| `AGENT_ENABLED` and `AGENT_WHATSAPP` | `1` (bot ON) |
| `WHATSAPP_OPEN_CHAT` | `1` to reply to anyone who writes (optional) |
| `COMPANY_NAME` | your company name (optional) |

Any other setting works the same way (its name in capitals, e.g. `WHATSAPP_BOT_INSTRUCTIONS`). Then in Meta →
WhatsApp → Configuration set the webhook **Callback URL** to `https://<your-vercel-domain>/webhooks/whatsapp` with
the same verify token, and subscribe to **messages**. Meta sends to one URL only — while it points to Vercel, the
laptop copy gets no WhatsApp messages. On Vercel the bot replies inside the webhook request (no background thread),
and it remembers a chat only while the same Vercel instance is warm; it doesn't see the laptop's candidates.

## 7. Important notes

* The role switcher is for a single-user, local setup. It is **not a login**. Add SSO (for example Entra ID) before you put this on a network.
* With the Claude engine, resume text is sent to the Claude API for ranking. Check that this fits your data-protection policy (or use the local LLM).
* Tests run with `MITRA_SAFE_MODE=1` on throwaway databases: no email, WhatsApp or flow message can be sent, and nothing is written to the real `uploads\`.
* Back up by copying `mitra.db` and the `uploads/` folder.
