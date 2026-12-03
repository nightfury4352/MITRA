"""SQLite storage layer for MITRA (Mobily Infotech Recruitment AI)."""
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Hosted on Vercel: the code folder is read-only and only /tmp is writable (and wiped when the function restarts),
# so the database and uploads live in /tmp there. Demo hosting only — data does not persist.
HOSTED = bool(os.environ.get("VERCEL"))
if HOSTED and "MITRA_DB" not in os.environ:
    os.makedirs("/tmp/mitra", exist_ok=True)
    os.environ["MITRA_DB"] = "/tmp/mitra/mitra.db"
DB_PATH = os.environ.get("MITRA_DB", os.path.join(BASE_DIR, "mitra.db"))
# The app was called TalentFlow before 2026-11-21: adopt an old talentflow.db (e.g. a copy synced from another laptop).
_OLD_DB = os.path.join(BASE_DIR, "talentflow.db")
if "MITRA_DB" not in os.environ and not os.path.exists(DB_PATH) and os.path.exists(_OLD_DB):
    os.rename(_OLD_DB, DB_PATH)
# Real data: uploads\ in the project. A test/demo database (MITRA_DB) keeps its files next to itself,
# so test runs never write into the real uploads folder.
UPLOAD_DIR = (os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "uploads") if "MITRA_DB" in os.environ
              else os.path.join(BASE_DIR, "uploads"))
os.makedirs(UPLOAD_DIR, exist_ok=True)

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT,
    role TEXT NOT NULL            -- HOD, HR, FINANCE, CEO, RECRUITER, PANEL, ADMIN
);

CREATE TABLE IF NOT EXISTS requisitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    department TEXT,
    hod_id INTEGER REFERENCES users(id),
    min_exp REAL DEFAULT 0,
    max_exp REAL DEFAULT 0,
    must_have_skills TEXT,
    nice_to_have_skills TEXT,
    headcount INTEGER DEFAULT 1,
    location TEXT,
    justification TEXT,
    -- JRF (filled by HR)
    role_type TEXT,               -- ONSITE, MIT, CONTRACT
    budget_min TEXT,
    budget_max TEXT,
    jd_text TEXT,
    hr_id INTEGER REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'draft',
        -- draft, submitted, jrf_pending, approved, rejected, closed
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requisition_id INTEGER REFERENCES requisitions(id),
    title TEXT NOT NULL,
    department TEXT,
    location TEXT,
    role_type TEXT,
    min_exp REAL DEFAULT 0,
    max_exp REAL DEFAULT 0,
    must_have_skills TEXT,
    nice_to_have_skills TEXT,
    jd_text TEXT,
    linkedin_post_text TEXT,
    zoho_job_id TEXT,
    posting_status TEXT NOT NULL DEFAULT 'draft',
        -- draft, review_pending, approved, posted, rejected
    linkedin_url TEXT,
    status TEXT NOT NULL DEFAULT 'open',   -- open, on_hold, closed
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    zoho_candidate_id TEXT UNIQUE,
    name TEXT NOT NULL,
    email TEXT,
    phone TEXT,
    current_title TEXT,
    current_company TEXT,
    location TEXT,
    total_exp REAL,
    resume_file TEXT,
    resume_text TEXT,
    source TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    candidate_id INTEGER NOT NULL REFERENCES candidates(id),
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    stage TEXT NOT NULL DEFAULT 'new',
    rank_status TEXT NOT NULL DEFAULT 'pending',   -- pending (waiting), queued, running, done, error
    rank_error TEXT,
    ai_score REAL,
    ai_recommendation TEXT,
    ai_summary TEXT,
    ai_result_json TEXT,
    ranked_at TEXT,
    notice_period_days INTEGER,
    current_ctc TEXT,
    expected_ctc TEXT,
    candidate_response TEXT,
    screening_notes TEXT,
    rejection_reason TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(candidate_id, job_id)
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,     -- jrf, job_post, candidate_hr, panel, rfa
    entity_id INTEGER NOT NULL,
    level INTEGER NOT NULL,
    approver_role TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',   -- waiting, pending, approved, rejected, skipped
    comments TEXT,
    decided_by TEXT,
    decided_at TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_approvals_entity ON approvals(entity_type, entity_id);

CREATE TABLE IF NOT EXISTS interviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    round INTEGER NOT NULL,
    panel_names TEXT,
    scheduled_at TEXT,
    mode TEXT,                      -- online, in_person, phone
    meeting_link TEXT,
    rating INTEGER,                 -- 1..5
    feedback TEXT,
    result TEXT DEFAULT 'scheduled',-- scheduled, passed, failed, no_show
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS rfas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL UNIQUE REFERENCES applications(id),
    proposed_ctc TEXT,
    proposed_designation TEXT,
    proposed_joining_date TEXT,
    justification TEXT,
    status TEXT DEFAULT 'pending',  -- pending, approved, rejected
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL UNIQUE REFERENCES applications(id),
    ctc TEXT,
    designation TEXT,
    joining_date TEXT,
    status TEXT DEFAULT 'released', -- released, accepted, declined, joined
    released_at TEXT DEFAULT CURRENT_TIMESTAMP,
    onboarded_at TEXT
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER REFERENCES applications(id),
    to_email TEXT,
    subject TEXT,
    body TEXT,
    channel TEXT,                   -- smtp, flow, manual
    status TEXT,                    -- sent, failed, logged
    error TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS activity_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT,
    entity_id INTEGER,
    action TEXT,
    details TEXT,
    actor TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS flow_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    direction TEXT,                 -- out, in
    event TEXT,
    payload TEXT,
    status TEXT,
    response TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

DEFAULT_SETTINGS = {
    "anthropic_api_key": "",
    "claude_model": "claude-haiku-5-5",          # cheapest by default; switch in Settings → Claude AI
    "ranking_effort": "medium",
    "claude_monthly_budget": "0",
    "ranking_workers": "4",
    "auto_rank": "1",
    "shortlist_threshold": "70",
    "weight_skills": "40",
    "weight_experience": "30",
    "weight_education": "10",
    "weight_domain": "20",
    # AI engine: "claude" (Claude API) or "local" (Ollama on this laptop)
    "ranking_engine": "claude",
    "local_llm_url": "http://127.0.0.1:11434",
    "local_llm_model": "qwen3:4b",
    "local_llm_workers": "1",
    "local_llm_timeout": "900",
    # MITRA Agent (HR workflow automation). OFF by default — the owner switches it on in Settings.
    "agent_enabled": "0",
    "agent_interval_minutes": "5",
    "agent_auto_jrf": "1",
    "agent_auto_post": "1",
    "agent_auto_documents": "1",
    "agent_auto_rfa": "1",
    "rfa_draft_after_round2": "0",          # draft the RFA (no approvals) once interview round 2 is passed
    "agent_auto_offer": "1",
    "agent_reminders": "1",
    "agent_reminder_hours": "24",
    "doc_due_days": "5",
    # WhatsApp (Meta Cloud API). The bot switch agent_whatsapp is OFF by default.
    "agent_whatsapp": "0",
    # Agent outreach after ranking (OFF by default) and the resume inbox folder (OFF by default)
    "agent_auto_outreach": "0",
    "agent_outreach_per_run": "20",
    "agent_outreach_whatsapp": "0",
    # Copilot API (/api/copilot/v1) for a Copilot Studio agent — OFF by default; approvals from chat need a 2nd switch
    "copilot_api_enabled": "0",
    "copilot_api_key": "",
    "copilot_allow_approvals": "0",
    # email the people holding the pending approval level, with the candidate / JRF details — OFF by default
    "approval_email_notify": "0",
    # Approvals through Power Automate STANDARD connectors (RSS feed + decision link, app/approval_bridge.py). OFF.
    "approval_feed_on": "0",
    "pa_outbox_on": "0", "pa_timezone": "India Standard Time",   # emails + Teams interviews via Power Automate (OFF)
    "approval_feed_token": "", "approval_feed_candidate_details": "0",
    # careers website (Vercel) → MITRA, and what happens to its applicants — all OFF by default
    "careers_on": "0", "careers_token": "", "careers_site_url": "", "careers_ack_email": "0",
    "careers_whatsapp": "0", "careers_hr_review": "0",
    # offer letter link (WhatsApp + email); whatsapp_template_offer = optional approved Meta template (3 variables)
    "offer_auto_send": "0", "whatsapp_template_offer": "",
    "inbox_enabled": "0",
    "inbox_folder": "",
    "inbox_interval_seconds": "60",
    "agent_wa_optin": "1",
    "agent_wa_details": "1",
    "agent_wa_answer": "1",
    "agent_wa_schedule": "1",
    "agent_wa_documents": "1",
    "wa_slot_weekdays": "Mon,Tue,Wed,Thu,Fri",
    "wa_slot_times": "10:30,12:00,15:00,16:30",
    "wa_slot_count": "3",
    "wa_slot_min_hours": "18",
    "wa_interview_minutes": "45",
    "wa_meeting_link": "",
    # WhatsApp bot extras (owner, 24 Nov 2026) - both switches OFF by default
    "whatsapp_auto_contact": "0",          # message candidates directly, no recruiter consent tick
    "whatsapp_auto_contact_per_run": "20",
    "whatsapp_open_chat": "0",             # reply to anyone who writes (numbers without a candidate chat)
    "whatsapp_open_daily_limit": "30",     # bot replies per unknown number per day
    "whatsapp_bot_model": "claude-haiku-5-5",  # the bot always uses Claude Haiku
    "whatsapp_bot_instructions": ("Greet people by name when you know it. If the person is not a known applicant, ask "
                                  "whether they have applied for a role with us and which one. If they haven't, tell "
                                  "them about the open roles that fit and how to apply."),
    "whatsapp_provider": "meta",
    "whatsapp_phone_number_id": "",
    "whatsapp_waba_id": "",
    "whatsapp_access_token": "",
    "whatsapp_app_secret": "",
    "whatsapp_verify_token": "",
    "whatsapp_api_version": "v25.0",
    "whatsapp_default_country": "91",
    "whatsapp_message_mode": "text",   # owner's choice (24 Nov 2026): plain text only; "template" = approved templates
    "whatsapp_template_optin": "mitra_optin",
    "whatsapp_template_followup": "mitra_followup",
    "whatsapp_template_lang": "en",
    "document_checklist": ("Photo ID proof (Aadhaar / Passport / Driving licence)\nPAN card\nAddress proof\n"
                           "Education certificates and mark sheets\nOffer and relieving letters from previous employers\n"
                           "Last 3 months' payslips\nPassport-size photograph\nUpdated, signed resume"),
    "company_name": "Our Company",
    "public_base_url": "http://localhost:8000",
    # Zoho
    "zoho_dc": "com",
    "zoho_client_id": "",
    "zoho_client_secret": "",
    "zoho_refresh_token": "",
    "zoho_webhook_token": "",
    "zoho_poll_minutes": "2",
    "zoho_auto_import_jobs": "1",
    "zoho_last_sync": "",
    "zoho_last_error": "",
    "zoho_last_new": "",
    "zoho_push_status": "0",
    # Microsoft flows
    "flow_api_key": "",
    "flow_url_job_post_review": "",
    "flow_url_job_post_approved": "",
    "flow_url_outreach": "",
    "flow_url_approval_requested": "",
    "flow_url_stage_changed": "",
    "job_post_review_mode": "app",   # app = approve inside MITRA, flow = Teams approval via flow
    # SMTP
    "smtp_host": "",
    "smtp_port": "587",
    "smtp_user": "",
    "smtp_password": "",
    "smtp_from": "",
    # Insights for leadership (app/insights.py) — every automatic part OFF by default
    "report_weekly_on": "0",          # Monday leadership report by email
    "report_weekly_to": "",           # comma-separated emails; blank = HR head + Finance head + CEO
    "report_weekly_day": "0",         # 0 = Monday … 6 = Sunday
    "report_weekly_hour": "9",
    "report_weekly_last": "",         # ISO week already sent (e.g. 2026-W48)
    "sla_alerts_on": "0",             # escalate roles open too long
    "sla_days": "30,45,60",
    "qoh_reminders_on": "0",          # quality-of-hire review reminders at 90 days / 6 months
    "silver_auto_add": "0",           # add matching silver medalists to a job when it goes live (no messages)
    "silver_min_match": "2",          # must-have skills a silver medalist must match
    "flow_url_report_weekly": "",     # optional Power Automate / Copilot HTTP trigger for the weekly report
    "flow_url_sla_breached": "",      # optional HTTP trigger for SLA escalations
    # Email via Copilot Studio agent flow (HTTP trigger → Outlook "Send an email (V2)") — OFF by default
    "email_via_copilot": "0",
    # Approvals (owner, 27 Nov 2026): only JRFs go to Power Automate / Teams; no approval after the candidate's reply
    # and no panel approval — the panel reviews the profile by email instead (app/panel_review.py)
    "approval_feed_types": "jrf,rfa", # Teams feed (owner, 27 Nov 2026): RFA goes through the same flow as the JRF,
                                      # same 3 levels HR head → Finance head → CEO; the card carries the full RFA form
    "candidate_hr_approval": "0",     # 1 = old 'HR approval to proceed' step after the candidate replied
    "panel_approval": "0",            # 1 = old in-portal panel approval instead of the email review
    "panel_review_show_ctc": "0",
    "candidate_mail_channel": "smtp",
    "wa_slot_mode": "prefer",          # WhatsApp: candidate's slot pick is noted for HR (prefer) or booked directly (book)
    "wa_slots_after_panel": "0",       # ask the candidate for interview slots on WhatsApp when the panel says proceed
    "wa_first_message": "auto",        # first WhatsApp message (text mode): auto | friendly | details | formal | short | standard | custom
    "wa_first_message_custom": "",
    "shortlist_auto_contact": "1",     # owner 28 Nov 2026: HR's Shortlist button asks for CTC etc. on WhatsApp + email
    "shortlist_mail_route": "infotech",  # infotech = Power Automate "MITRA panel mail" flow (mobilyinfotech.in) | default
    "candidate_portal_on": "1",        # owner 29 Nov 2026: candidate portal sign-in sent when HR shortlists (email + WhatsApp after YES)
    "zoho_push_candidates": "0",       # owner 30 Nov 2026: MITRA candidates (careers / vendor / upload) -> Zoho with resume
    "zoho_push_jobs": "1",             # MITRA jobs -> Zoho job openings (when Zoho is connected)
    "zoho_pull_status": "1",           # Zoho decisions (rejected / on hold / hired) -> MITRA stage
    "zoho_redirect_uri": "http://localhost:8001/zoho/callback",
    "remote_access_on": "0",           # owner 29 Nov 2026: pages through the tunnel (Cloudflare) after sign-in; OFF by default
    "remote_access_url": "",           # the tunnel address people use, e.g. https://mitra.example.com
    "vendor_token": "",                # vendor portal secret (blank = same as the careers secret)
    "vendor_site_url": "",
    "interview_feedback_ask": "0",     # email the interviewers a feedback question (buttons) after each interview # owner 27 Nov: mails to candidates by normal mail (SMTP) once SMTP is set; "auto" = old route
    "panel_mail_queue": "panel",      # panel emails → own PA queue /webhooks/outbox/panel_mail (mobilyinfotech.in flow); "mail" = normal queue     # include current / expected CTC in the panel review email
    "copilot_mail_flow_url": "",      # the agent flow's HTTP POST URL (contains a signature: treat as a secret)
}

DEFAULT_USERS = [
    ("Priya (HOD - Engineering)", "hod@example.com", "HOD"),
    ("Rahul (HR Manager)", "hr@example.com", "HR"),
    ("Anita (Finance)", "finance@example.com", "FINANCE"),
    ("Vikram (CEO)", "ceo@example.com", "CEO"),
    ("Sneha (Recruiter)", "recruiter@example.com", "RECRUITER"),
    ("Arjun (Interview Panel)", "panel@example.com", "PANEL"),
    ("Admin", "admin@example.com", "ADMIN"),
]


def _connect():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # Single-file journal: the database lives in OneDrive, and WAL's side files (-wal/-shm) can sync
    # out of step with the main file. One process uses the DB at a time, so WAL isn't needed.
    conn.execute("PRAGMA journal_mode = DELETE")
    return conn


_conn = None


def conn():
    global _conn
    if _conn is None:
        _conn = _connect()
    return _conn


def close():
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


@contextmanager
def tx():
    with _lock:
        c = conn()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


def init_db():
    with tx() as c:
        c.executescript(SCHEMA)
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
        # owner (27 Nov 2026, night): RFA approvals use the same Teams flow as the JRF — once, 'jrf' becomes 'jrf,rfa'
        if not c.execute("SELECT 1 FROM settings WHERE key='feed_types_rfa_v3'").fetchone():
            c.execute("UPDATE settings SET value='jrf,rfa' WHERE key='approval_feed_types' AND value='jrf'")
            c.execute("INSERT INTO settings(key, value) VALUES ('feed_types_rfa_v3', '1')")
        # one-time switch of the old default (Opus 5.5) to the cheapest model, as the owner asked
        if not c.execute("SELECT 1 FROM settings WHERE key='model_default_v2'").fetchone():
            c.execute("UPDATE settings SET value='claude-haiku-5-5' WHERE key='claude_model' AND value='claude-opus-5-5'")
            c.execute("INSERT INTO settings(key, value) VALUES ('model_default_v2', '1')")
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            c.executemany("INSERT INTO users(name, email, role) VALUES (?, ?, ?)", DEFAULT_USERS)


def query(sql, params=()):
    with _lock:
        return [dict(r) for r in conn().execute(sql, params).fetchall()]


def one(sql, params=()):
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql, params=()):
    with tx() as c:
        cur = c.execute(sql, params)
        return cur.lastrowid


_cols_cache = {}


def _columns(table):
    if table not in _cols_cache:
        with _lock:
            _cols_cache[table] = {r[1] for r in conn().execute(f"PRAGMA table_info({table})").fetchall()}
    return _cols_cache[table]


def insert(table, data: dict):
    # SQLite's CURRENT_TIMESTAMP default is UTC; store local time so the UI and date maths agree.
    if "created_at" in _columns(table) and "created_at" not in data:
        data = dict(data, created_at=now())
    cols = ", ".join(data.keys())
    marks = ", ".join("?" for _ in data)
    return execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(data.values()))


def update(table, row_id, data: dict):
    if not data:
        return
    sets = ", ".join(f"{k} = ?" for k in data)
    execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*data.values(), row_id))


def get_setting(key, default=""):
    env_val = os.environ.get(key.upper())
    if HOSTED and env_val:
        # Vercel: the /tmp database resets on every new instance, so the owner's environment variables (Vercel →
        # Settings → Environment Variables, e.g. WHATSAPP_ACCESS_TOKEN, AGENT_ENABLED=1) always win there.
        return env_val
    row = one("SELECT value FROM settings WHERE key = ?", (key,))
    val = row["value"] if row else None
    if val:
        return val
    return env_val if env_val else default


def set_setting(key, value):
    execute("INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def log(entity_type, entity_id, action, details="", actor="system"):
    if isinstance(details, (dict, list)):
        details = json.dumps(details)
    insert("activity_log", {"entity_type": entity_type, "entity_id": entity_id,
                            "action": action, "details": details, "actor": actor})


def exp_range(mn, mx):
    """'6–8 yrs', '7+ yrs' or 'not specified' (0/0 means the JD gave no range)."""
    mn, mx = float(mn or 0), float(mx or 0)
    if mn <= 0 and mx <= 0:
        return "experience not specified"
    if mx <= 0 or mx < mn:
        return f"{mn:g}+ yrs"
    return f"{mn:g}–{mx:g} yrs"


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
