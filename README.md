# TalentFlow — AI resume ranking + TA workflow for Zoho Recruit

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

TalentFlow opens at **http://localhost:8001**. Port 8001 matches the Zoho redirect URI, so keep it.
The first run on a laptop takes about a minute while it sets up Python packages in
`%LOCALAPPDATA%\TalentFlow\venv`. That folder lives outside OneDrive on purpose.

macOS / Linux: `./run.sh` (creates `.venv` in the project folder). Tests: `./tests/run_tests.sh`.

### Running from a fresh clone of this repository

The repository holds the code and docs only. `talentflow.db` (jobs, candidates, settings, Claude key,
Zoho token) and `uploads\` (resume files) are private and are **not** in Git.

```powershell
git clone https://github.com/nightfury4352/MITRA.git
cd MITRA
```

- **Keep your existing data:** copy `talentflow.db` and the `uploads\` folder from your current project
  folder (e.g. `D:\MyJohn`) into the clone, then run `run.ps1`. Zoho and Claude stay connected.
- **Start empty:** just run `run.ps1`; a new database is created. Then add the Claude key (section 2)
  and connect Zoho (section 3) in Settings. Optional demo data: `& $env:LOCALAPPDATA\TalentFlow\venv\Scripts\python -m scripts.seed_demo` (macOS/Linux: `.venv/bin/python -m scripts.seed_demo`).

TalentFlow must run on the same computer as the browser you sign in to Zoho with: Zoho's sign-in
sends you back to `http://localhost:8001/zoho/callback`, which only reaches a TalentFlow on that machine.

### Using TalentFlow on another laptop (OneDrive)

The whole project lives in `OneDrive\Desktop\MyJohn`: the code, `talentflow.db` (all jobs, candidates
and settings, including the Zoho connection) and `uploads\` (resume files). OneDrive syncs it to any
laptop where you sign in with the same Microsoft account.

1. On the old laptop, stop TalentFlow (Ctrl+C) and wait for the OneDrive icon to show the green tick.
2. On the new laptop, sign in to OneDrive with the same account and wait for `Desktop\MyJohn` to appear.
   Right-click the `MyJohn` folder and choose **Always keep on this device**.
3. Install Python 3.12+ from python.org (tick **Add python.exe to PATH**).
4. Open PowerShell in the `MyJohn` folder and run `powershell -ExecutionPolicy Bypass -File .\run.ps1`.

Only run TalentFlow on **one laptop at a time**. Two copies writing to the same synced database can
create a "conflict" copy. Zoho stays connected and no re-login is needed.

## 2. Add your Claude API key (needed for ranking)

1. Create a key at https://console.anthropic.com → **API keys**.
2. In TalentFlow go to **Settings & Integrations → Claude AI**, paste it, click **Test Claude**.

Defaults: model `claude-opus-5-5`, effort `medium`, 4 parallel workers
(about 100 resumes in a few minutes). Score weights and the shortlist
threshold can be changed on the same screen.

How a score is made: Claude returns sub-scores for skills, experience,
education and domain, plus matched/missing skills, strengths, concerns and
screening questions. TalentFlow combines the sub-scores with your weights, so
the ranking stays consistent. The prompt tells the model to ignore protected
attributes (name, gender, age and so on). People make every decision; the AI
only orders the list.

## 3. Connect Zoho Recruit (trial works) - guided, about 3 minutes

Open **Settings → Zoho Recruit** and follow the 3 steps on screen:

1. **Create API client.** Choose your data centre (`zoho.in` = India). Open the Zoho API Console, then
   **Add Client → Server-based Applications**, and set the Redirect URI to the one TalentFlow shows
   (`http://localhost:8000/zoho/callback`). Paste the Client ID and Secret.
2. **Sign in.** Click **Connect to Zoho**, log in and press **Accept**. You land back in TalentFlow, connected.
   (A Self Client "grant code" paste option is there too.)
3. **Live sync.** TalentFlow checks Zoho **every 2 minutes**. It imports new job openings, finds new applicants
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


## 3c. Tracking candidates, interviews and emails

* **⭐ Candidate tracker** (sidebar): a board of every good match and every active candidate, by stage. Each card shows
  the next step and how long they've waited (amber = overdue), plus one-click actions (Shortlist, Outreach, Follow up,
  Ask HR, Schedule). Click ★ to track a candidate; "Tracked only" filters to them.
* **📅 Schedule interview** (candidate page or tracker): pick date/time/duration/mode, add interviewer emails, and
  TalentFlow emails the candidate an invite **with a calendar attachment (.ics)** plus a brief to the panel.
  Reschedule or cancel from the Interviews page, which groups interviews into Needs feedback / Today / Tomorrow / This week.
* **✉️ Emails**: every candidate has an email composer with templates (outreach, follow-up, interview invite,
  reschedule, rejection, offer) and AI-personalised outreach. Edit templates in **Settings → Email templates**.
  The **Communications** page lists every email and who has waited 3+ days for a follow-up.
* **Notes & timeline** on each candidate combine notes, emails and every stage change.
* **Ranking starts by itself**: as soon as a Claude API key is saved, every applicant who was waiting is ranked,
  and every new applicant is ranked as it arrives.

## 4. Copilot Studio agent flows (first choice) / Power Automate

TalentFlow sends events to flows over HTTP, and flows call TalentFlow back.
Set an **Inbound API key** in Settings. Every call a flow makes to TalentFlow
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
* **In TalentFlow (default).** The recruiter clicks *Submit for human review*, HR approves on the **Approvals** page, and Flow A runs.
* **In Teams.** Set *Job post human review happens in* to **Teams**, and build **Flow B** on `job_post.review_requested`: trigger, then *Approvals → Start and wait for an approval* (post text in the details), then POST to `data.callback_decision_url` with body `{"decision":"approve"|"reject","comments":"...","by":"<approver>"}`. On approve, TalentFlow fires Flow A.

### Flow C: outreach email via Outlook (optional, SMTP also works)

Trigger on `candidate.outreach`, then *Office 365 Outlook → Send an email (V2)* with To = `data.to`, Subject = `data.subject`, Body = `data.body`.
For replies, a second flow (*When a new email arrives*, filtered on the subject) can POST to `data.reply_callback_url` (`/api/flows/candidate-reply`) with body
`{"email": "<from>", "message": "<body>", "notice_period_days": 30, "expected_ctc": "..."}`.
Use an *AI Builder / Copilot "extract information"* step to pull out the notice period and CTC.

### Flow D: approval notifications in Teams (optional)

Trigger on `approval.requested` (data: `type_label`, `title`, `approver_role`, `link`), then post a Teams message or adaptive card to the right person or channel.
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

## 5. Email (SMTP)

In **Settings → Email**, for Office 365 use `smtp.office365.com:587` with an
account that has SMTP AUTH enabled. For Gmail use `smtp.gmail.com:587` with an
app password. You can also pick *I'll send it myself* when sending outreach, and
the email is just logged.

## 6. Day-to-day flow

| Who | Where | What |
|---|---|---|
| HOD | Requisitions → New | Title, experience, skills, headcount → **Submit to HR** |
| HR | Requisition → JRF | Role type (Onsite/MIT/Contract), budget, **Draft JD with AI** → **Raise JRF** |
| HR, Finance, CEO | Approvals | Approve in turn. On the last approval the job is created (and pushed to Zoho) |
| Recruiter | Job → Job post & LinkedIn | **Draft with AI** → **Submit for human review** → posted by the flow |
| Recruiter | Job → Ranked candidates | Resumes arrive from Zoho or by upload and are ranked. **Shortlist all ≥ 70** |
| Recruiter | Candidate | **Draft outreach email** → send → record reply (notice period, CTC) → **request HR approval** |
| HR | Approvals | Approve to proceed |
| Recruiter | Candidate | Screening notes → **Passed → send to panel** |
| Panel | Approvals | Approve profile for interview |
| Recruiter / Panel | Candidate | Schedule rounds 1-3, record feedback |
| Recruiter | Candidate | **Raise RFA** (CTC, joining date, justification) |
| HR, Finance, CEO | Approvals | Approve RFA (interview feedback is shown) |
| HR | Candidate / Offers | **Release offer** → **Joined → Onboarded** |

## 7. Important notes

* The role switcher is for a single-user, local setup. It is **not a login**. Add SSO (for example Entra ID) before you put this on a network.
* Resume text is sent to the Claude API for ranking. Check that this fits your data-protection policy.
* Back up by copying `talentflow.db` and the `uploads/` folder.
