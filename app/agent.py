"""MITRA Agent — runs HR's recruitment flow automatically.

HR's flow (as written by the HR team):
  1. Requisition (opening) from the HOD — capture the email and the MPP code
  2. Raise JRF  →  3. JRF approval: HR → Finance → CEO
  4. Once approved — start working (job opened, job post sent for review)
  5. Once selected — collect documents on or before the HR discussion
  6. Verify documents  →  7. Raise RFA  →  8. RFA approval: HR → Finance → CEO
  9. Once approved — release the offer

What the agent does by itself (each step can be switched off in the Agent page):
  * reads a pasted HOD email into a requisition (title, skills, MPP code …)
  * raises the JRF when the MPP code and role type are known (drafts the JD if missing)
  * opens work on an approved JRF: drafts the LinkedIn post and sends it for human review
  * (OFF by default) shortlists candidates ranked at/above the shortlist score and sends the outreach email,
    optionally marking WhatsApp consent so the WhatsApp step sends the opt-in template
  * reminds approvers whose approval has been waiting too long
  * moves a candidate who cleared all 3 interviews to "HR discussion & docs", creates the document checklist
    and emails the candidate the document request; sends reminders when documents are overdue
  * pre-checks uploaded documents (HR verifies them — the agent never marks a document verified)
  * raises the RFA once every document is verified and HR has recorded the agreed CTC
  * releases the offer (and emails the candidate) once the RFA is fully approved

It NEVER approves or rejects anything: every approval stays with HR, Finance and the CEO.
It is OFF by default — nothing happens until someone switches it on.
"""
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

from . import db, documents, engage, flows, mailer, ranking, workflow as wf

ACTOR = "MITRA Agent"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS agent_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT,
    run_id TEXT,
    kind TEXT,
    entity_type TEXT,
    entity_id INTEGER,
    status TEXT,          -- done, waiting (needs a person), error
    summary TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_agent_actions_created ON agent_actions(created_at);
"""

STEPS = [  # (setting, label shown on the Agent page)
    ("agent_auto_jrf", "Raise the JRF from a submitted requisition (drafts the JD if missing)"),
    ("agent_auto_post", "After JRF approval: draft the LinkedIn post and send it for HR review"),
    ("agent_auto_outreach", "After ranking: shortlist everyone at or above the shortlist score and send the outreach "
                            "email (plus the WhatsApp opt-in if that option is on) — OFF by default"),
    ("agent_reminders", "Remind approvers whose approval is waiting too long"),
    ("agent_auto_documents", "After 3 interviews passed: start HR discussion, request documents, send reminders"),
    ("rfa_draft_after_round2", "After interview round 2 is passed: prepare the RFA as a draft (no approvals until HR raises it)"),
    ("agent_auto_rfa", "Raise the RFA when all documents are verified and the agreed CTC is recorded"),
    ("agent_auto_offer", "Release the offer when the RFA is fully approved"),
]

_run_lock = threading.Lock()
_loop_started = False


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)


def enabled():
    return db.get_setting("agent_enabled", "0") == "1"


def _on(key):
    return db.get_setting(key, "1") == "1"


def _hours_since(ts):
    try:
        return (datetime.now() - datetime.strptime((ts or "")[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
    except Exception:
        return 1e9


# ---------------------------------------------------------------- HOD email → requisition
REQ_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"}, "department": {"type": "string"}, "location": {"type": "string"},
        "min_exp": {"type": "number"}, "max_exp": {"type": "number"}, "headcount": {"type": "integer"},
        "must_have_skills": {"type": "string"}, "nice_to_have_skills": {"type": "string"},
        "justification": {"type": "string"}, "mpp_code": {"type": "string"},
        "role_type": {"type": "string", "enum": ["ONSITE", "MIT", "CONTRACT", ""]},
        "budget_min": {"type": "string"}, "budget_max": {"type": "string"},
    },
    "required": ["title", "department", "location", "min_exp", "max_exp", "headcount", "must_have_skills",
                 "nice_to_have_skills", "justification", "mpp_code", "role_type", "budget_min", "budget_max"],
    "additionalProperties": False,
}

REQ_PROMPT = """You read an email from a Head of Department asking HR to open a job (a requisition) and extract
the details. Only use facts stated in the email; use "" or 0 when something isn't mentioned. mpp_code is the
Manpower Plan (MPP) code exactly as written in the email. role_type is ONSITE, MIT or CONTRACT only if the email
says so. Skills are comma-separated. justification: one or two sentences on why the role is needed."""

MPP_RE = re.compile(r"\bMPP\s*(?:code|no\.?|number|id|#)?\s*[:#\-]?\s*([A-Z0-9][A-Z0-9/_\-]{2,})", re.I)


def find_mpp_code(text):
    m = MPP_RE.search(text or "")
    if not m:
        return ""
    code = m.group(1).strip("-/_")
    return code if any(ch.isdigit() for ch in code) else ""


def requisition_from_email(email_text, actor, mpp_code=""):
    """Create a submitted requisition from the HOD's email. Returns the requisition id."""
    data = {}
    if ranking.configured():
        data = ranking._call(REQ_PROMPT, "<email>\n" + email_text[:12000] + "\n</email>", REQ_SCHEMA,
                             max_tokens=3000, effort="low", purpose="hod_email", detail="HOD requisition email")
    # Trust only an MPP code that really appears in the email (guards against an invented code).
    code = (mpp_code or "").strip()
    if not code:
        ai_code = (data.get("mpp_code") or "").strip()
        code = ai_code if ai_code and ai_code.lower() in email_text.lower() else find_mpp_code(email_text)
    title = (data.get("title") or "").strip()
    if not title:
        m = re.search(r"(?im)^\s*(?:subject|position|role|title)\s*[:\-]\s*(.+)$", email_text)
        title = (m.group(1).strip() if m else "New position (from HOD email)")[:120]
    hod = db.one("SELECT id FROM users WHERE role='HOD' ORDER BY id LIMIT 1")
    rid = db.insert("requisitions", {
        "title": title, "department": data.get("department", ""), "location": data.get("location", ""),
        "min_exp": float(data.get("min_exp") or 0), "max_exp": float(data.get("max_exp") or 0),
        "headcount": max(1, int(data.get("headcount") or 1)), "must_have_skills": data.get("must_have_skills", ""),
        "nice_to_have_skills": data.get("nice_to_have_skills", ""), "justification": data.get("justification", ""),
        "role_type": data.get("role_type") or None, "budget_min": data.get("budget_min", ""),
        "budget_max": data.get("budget_max", ""), "mpp_code": code, "source_email": email_text[:20000],
        "hod_id": hod["id"] if hod else None, "status": "submitted"})
    from . import jrf_fields
    jrf_fields.ensure_no(rid)
    db.log("jrf", rid, "requisition_from_email", f"Read by {ACTOR}" + (f" · MPP {code}" if code else " · no MPP code found"), actor)
    return rid


# ---------------------------------------------------------------- one agent run
class _Run:
    def __init__(self, dry_run):
        self.dry_run = dry_run
        self.id = uuid.uuid4().hex[:8]
        self.items = []

    def record(self, kind, entity_type, entity_id, status, summary, detail=""):
        item = {"kind": kind, "entity_type": entity_type, "entity_id": entity_id, "status": status,
                "summary": summary, "detail": detail, "link": _link(entity_type, entity_id)}
        self.items.append(item)
        if self.dry_run:
            return
        if status == "waiting":  # don't repeat the same "waiting for a person" note more than once a day
            last = db.one("SELECT created_at FROM agent_actions WHERE kind=? AND entity_type=? AND entity_id=? "
                          "AND summary=? ORDER BY id DESC LIMIT 1", (kind, entity_type, entity_id, summary))
            if last and _hours_since(last["created_at"]) < 24:
                return
        db.insert("agent_actions", {"created_at": db.now(), "run_id": self.id, "kind": kind, "entity_type": entity_type,
                                    "entity_id": entity_id, "status": status, "summary": summary, "detail": detail[:2000]})


def _link(entity_type, entity_id):
    return {"jrf": f"/requisitions/{entity_id}", "job": f"/jobs/{entity_id}",
            "application": f"/applications/{entity_id}", "approval": "/approvals",
            "whatsapp": "/whatsapp#unknown"}.get(entity_type, "/agent")


def run_once(dry_run=False):
    """Do (or, with dry_run, only list) everything the agent would do right now."""
    if not _run_lock.acquire(blocking=False):
        return {"run_id": None, "items": [], "busy": True}
    try:
        run = _Run(dry_run)
        for key, step in (("agent_auto_jrf", _step_jrf), ("agent_auto_post", _step_start_work),
                          ("agent_auto_outreach", _step_outreach),
                          ("agent_reminders", _step_reminders), ("agent_auto_documents", _step_documents),
                          ("rfa_draft_after_round2", _step_rfa_draft), ("agent_auto_rfa", _step_rfa), ("agent_auto_offer", _step_offer)):
            if not _on(key):
                continue
            try:
                step(run)
            except Exception as e:  # one failing step never stops the others
                run.record(key, "system", 0, "error", f"{key} failed: {e}")
        if db.get_setting("agent_whatsapp", "0") == "1":  # WhatsApp chat bot: its own switch, OFF by default
            from . import whatsapp
            try:
                whatsapp.agent_step(run)
            except Exception as e:
                run.record("whatsapp", "system", 0, "error", f"whatsapp failed: {e}")
        if not dry_run:
            db.set_setting("agent_last_run", db.now())
        return {"run_id": run.id, "items": run.items, "busy": False}
    finally:
        _run_lock.release()


# 1-2: requisition → JRF
def _step_jrf(run):
    for r in db.query("SELECT * FROM requisitions WHERE status='submitted' ORDER BY id"):
        missing = [n for n, v in (("MPP code", r.get("mpp_code")), ("role type", r.get("role_type"))) if not v]
        if missing:
            run.record("jrf", "jrf", r["id"], "waiting", f"JRF for '{r['title']}' waits for HR: add {' and '.join(missing)}")
            continue
        if run.dry_run:
            run.record("jrf", "jrf", r["id"], "done", f"Would raise the JRF for '{r['title']}' (MPP {r['mpp_code']})"
                       + ("" if r["jd_text"] else " after drafting the JD"))
            continue
        if not (r["jd_text"] or "").strip():
            db.update("requisitions", r["id"], {"jd_text": ranking.draft_jd(r)})
            db.log("jrf", r["id"], "jd_drafted", "", ACTOR)
        db.update("requisitions", r["id"], {"status": "jrf_pending", "updated_at": db.now()})
        wf.start_chain("jrf", r["id"], ACTOR)
        run.record("jrf", "jrf", r["id"], "done", f"Raised the JRF for '{r['title']}' (MPP {r['mpp_code']}) → HR → Finance → CEO")


# 4: approved JRF → start working
def _step_start_work(run):
    for j in db.query("""SELECT j.* FROM jobs j JOIN requisitions r ON r.id=j.requisition_id
                         WHERE r.status='approved' AND j.status='open' AND j.posting_status='draft' ORDER BY j.id"""):
        if run.dry_run:
            run.record("start_work", "job", j["id"], "done", f"Would draft the LinkedIn post for '{j['title']}' and send it for HR review")
            continue
        _start_work_job(j)
        run.record("start_work", "job", j["id"], "done", f"Drafted the LinkedIn post for '{j['title']}' and sent it for HR review")


def _start_work_job(j):
    text = j["linkedin_post_text"] or ranking.draft_linkedin_post(j)
    db.update("jobs", j["id"], {"linkedin_post_text": text})
    wf.submit_job_post_for_review(j["id"], ACTOR)


def start_work_now(job_id):
    """Called the moment a JRF's last level approves: the agent drafts the LinkedIn / careers post and sends it to HR
    for review right away instead of on its next run. Same switches as the agent step (agent_enabled + agent_auto_post).
    Runs in a thread (Claude call) unless hosted / safe mode."""
    if not (_on("agent_auto_post") and db.get_setting("agent_enabled", "0") == "1"):
        return False

    def go():
        try:
            j = db.one("SELECT * FROM jobs WHERE id=? AND status='open' AND posting_status='draft'", (job_id,))
            if j:
                _start_work_job(j)
                db.log("job", job_id, "agent_post_drafted_on_approval", "JRF approved → post drafted for HR review", ACTOR)
        except Exception as e:
            db.log("job", job_id, "agent_post_draft_error", str(e), ACTOR)

    if db.HOSTED or os.environ.get("MITRA_SAFE_MODE") == "1":
        go()
    else:
        threading.Thread(target=go, daemon=True).start()
    return True


# 3 & 8: approval reminders (the agent never decides an approval)
def _step_reminders(run):
    hours = float(db.get_setting("agent_reminder_hours", "24") or 24)
    for ap in db.query("SELECT * FROM approvals WHERE status='pending' ORDER BY id"):
        since = ap.get("reminded_at") or ap.get("pending_since") or ap["created_at"]
        if _hours_since(since) < hours or (ap.get("reminders") or 0) >= 3:
            continue
        what = f"{wf.APPROVAL_LABELS.get(ap['entity_type'], ap['entity_type'])} — {wf.describe_entity(ap['entity_type'], ap['entity_id'])}"
        if run.dry_run:
            run.record("reminder", "approval", ap["id"], "done", f"Would remind {ap['approver_role']}: {what}")
            continue
        sent = flows.emit("approval.requested", {
            "approval_id": ap["id"], "type": ap["entity_type"], "type_label": wf.APPROVAL_LABELS.get(ap["entity_type"]),
            "entity_id": ap["entity_id"], "level": ap["level"], "approver_role": ap["approver_role"],
            "title": wf.describe_entity(ap["entity_type"], ap["entity_id"]), "reminder": True,
            "link": f"{db.get_setting('public_base_url')}/approvals"})
        db.update("approvals", ap["id"], {"reminded_at": db.now(), "reminders": (ap.get("reminders") or 0) + 1})
        run.record("reminder", "approval", ap["id"], "done",
                   f"Reminded {ap['approver_role']}: {what}" + ("" if sent else " (shown on the Approvals page — no Teams flow set up)"))


# 5: selected → HR discussion + documents
def _step_documents(run):
    selected = db.query("""SELECT a.id, c.name, c.email FROM applications a JOIN candidates c ON c.id=a.candidate_id
                           WHERE COALESCE(c.is_demo,0)=0 AND a.stage='interview_3'
                           AND (SELECT COUNT(*) FROM interviews i WHERE i.application_id=a.id AND i.result='passed') >= 3
                           AND NOT EXISTS (SELECT 1 FROM interviews i WHERE i.application_id=a.id AND i.result='scheduled')""")
    for a in selected:
        if run.dry_run:
            run.record("documents", "application", a["id"], "done",
                       f"Would move {a['name']} to HR discussion and request {len(documents.checklist())} documents")
            continue
        documents.start_hr_discussion(a["id"], ACTOR)
        run.record("documents", "application", a["id"], "done", f"{a['name']} cleared 3 rounds → HR discussion; checklist created")
    hours = float(db.get_setting("agent_reminder_hours", "24") or 24)
    for a in db.query("""SELECT a.*, c.name, c.email FROM applications a JOIN candidates c ON c.id=a.candidate_id
                         WHERE COALESCE(c.is_demo,0)=0 AND a.stage='hr_discussion' ORDER BY a.id"""):
        s = documents.summary(a["id"])
        if s["missing"] and not a["docs_requested_at"]:
            if not a["email"]:
                run.record("documents", "application", a["id"], "waiting", f"Can't request documents from {a['name']}: no email address")
            elif run.dry_run:
                run.record("documents", "application", a["id"], "done", f"Would email {a['name']} the document request ({len(s['missing'])} documents)")
            else:
                ok, msg = documents.request_documents(a["id"], ACTOR, recruiter=_recruiter())
                run.record("documents", "application", a["id"], "done" if ok else "error", f"Document request to {a['name']}: {msg}")
        elif s["missing"] and a["docs_due"] and a["docs_due"] < db.now()[:10] and (a["docs_reminders"] or 0) < 2 \
                and _hours_since(a.get("docs_reminded_at") or a["docs_requested_at"]) >= hours:
            if run.dry_run:
                run.record("documents", "application", a["id"], "done", f"Would remind {a['name']} about {len(s['missing'])} overdue document(s)")
            else:
                ok, msg = documents.request_documents(a["id"], ACTOR, recruiter=_recruiter(), reminder=True)
                run.record("documents", "application", a["id"], "done" if ok else "error", f"Overdue documents, {a['name']}: {msg}")
        if s["to_verify"]:
            run.record("documents", "application", a["id"], "waiting",
                       f"{a['name']}: HR to verify {len(s['to_verify'])} document(s) — {', '.join(s['to_verify'][:3])}")


# round 2 passed → RFA draft (catches results recorded anywhere, e.g. from Teams)
def _step_rfa_draft(run):
    for a in db.query("""SELECT DISTINCT a.id, c.name FROM applications a JOIN candidates c ON c.id=a.candidate_id
                         JOIN interviews i ON i.application_id=a.id AND i.round=? AND i.result='passed'
                         WHERE COALESCE(c.is_demo,0)=0 AND a.stage NOT IN ('rejected','withdrawn')
                           AND NOT EXISTS (SELECT 1 FROM rfas r WHERE r.application_id=a.id) ORDER BY a.id""",
                      (documents.RFA_DRAFT_ROUND,)):
        if run.dry_run:
            run.record("rfa", "application", a["id"], "done", f"Would prepare the RFA draft for {a['name']}")
            continue
        if documents.draft_rfa(a["id"], ACTOR):
            run.record("rfa", "application", a["id"], "done", f"Prepared the RFA draft for {a['name']} (not raised)")


# 6-7: verified → RFA
def _step_rfa(run):
    for a in db.query("""SELECT a.*, c.name, j.title job_title FROM applications a JOIN candidates c ON c.id=a.candidate_id
                         JOIN jobs j ON j.id=a.job_id WHERE COALESCE(c.is_demo,0)=0 AND a.stage='hr_discussion' ORDER BY a.id"""):
        if not documents.summary(a["id"])["all_verified"]:
            continue
        if not (a.get("hr_ctc") or "").strip():
            run.record("rfa", "application", a["id"], "waiting", f"RFA for {a['name']} waits for HR: record the agreed CTC in the HR discussion")
            continue
        if run.dry_run:
            run.record("rfa", "application", a["id"], "done", f"Would raise the RFA for {a['name']} at {a['hr_ctc']}")
            continue
        ivs = db.query("SELECT round, rating, feedback FROM interviews WHERE application_id=? AND result='passed' ORDER BY round", (a["id"],))
        just = (a.get("hr_discussion_notes") or "").strip()
        draft = db.one("SELECT justification FROM rfas WHERE application_id=? AND status='draft'", (a["id"],))
        if draft and draft["justification"]:
            just = (just + "\n\n" if just else "") + draft["justification"].split("\n", 2)[-1].strip()
        just += ("\n\n" if just else "") + "Interviews: " + "; ".join(f"R{i['round']} {i['rating'] or '-'}/5" for i in ivs)
        documents.raise_rfa(a["id"], ACTOR, a["hr_ctc"], a.get("hr_designation") or a["job_title"],
                            a.get("hr_joining_date") or "", just + "\nAll documents verified.")
        run.record("rfa", "application", a["id"], "done", f"Raised the RFA for {a['name']} ({a['hr_ctc']}) → HR → Finance → CEO")


# 9: RFA approved → offer
def _step_outreach(run):
    """Ranked at/above the shortlist score → shortlist → outreach email → (option) WhatsApp consent, so the WhatsApp
    step sends the opt-in template. At most `agent_outreach_per_run` candidates per run (mail-provider limits)."""
    threshold = float(db.get_setting("shortlist_threshold", "70") or 70)
    limit = max(1, int(db.get_setting("agent_outreach_per_run", "20") or 20))
    wa = db.get_setting("agent_outreach_whatsapp", "0") == "1"
    rows = db.query("""SELECT a.id, a.stage, a.ai_score, c.name, c.email, c.phone, j.title FROM applications a
                       JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id
                       WHERE COALESCE(c.is_demo,0)=0 AND j.status='open' AND a.rank_status='done' AND a.ai_score >= ?
                         AND a.stage IN ('ranked','shortlisted')
                         AND NOT EXISTS (SELECT 1 FROM emails e WHERE e.application_id=a.id AND e.kind='outreach')
                       ORDER BY a.ai_score DESC, a.id""", (threshold,))
    done = 0
    for a in rows:
        if not a["email"]:
            run.record("outreach", "application", a["id"], "waiting",
                       f"{a['name']} scored {a['ai_score']:.0f} for {a['title']} but has no email address")
            continue
        if done >= limit:
            break
        done += 1
        if run.dry_run:
            run.record("outreach", "application", a["id"], "done",
                       f"Would shortlist {a['name']} ({a['ai_score']:.0f}) for {a['title']} and send the outreach email"
                       + (" + WhatsApp opt-in" if wa and a["phone"] else ""))
            continue
        if a["stage"] == "ranked":
            wf.move_stage(a["id"], "shortlisted", ACTOR)
        subject, body = engage.render_template("outreach", a["id"], _recruiter())
        status, err = engage.send_email(a["id"], a["email"], subject, body, mailer.default_channel(), "outreach", ACTOR)
        if status == "failed":
            run.record("outreach", "application", a["id"], "error", f"Outreach email to {a['name']} failed: {err}")
            continue
        wf.move_stage(a["id"], "contacted", ACTOR)
        note = f"outreach email {status}"
        if wa and a["phone"]:
            from . import whatsapp
            ok, msg = whatsapp.set_consent(a["id"], a["phone"], True, ACTOR)
            note += "; WhatsApp opt-in queued" if ok else f"; WhatsApp skipped ({msg})"
        run.record("outreach", "application", a["id"], "done",
                   f"{a['name']} ({a['ai_score']:.0f}) shortlisted for {a['title']}: {note}")


def _step_offer(run):
    for a in db.query("""SELECT a.id, c.name, c.email FROM applications a JOIN candidates c ON c.id=a.candidate_id
                         WHERE COALESCE(c.is_demo,0)=0 AND a.stage='rfa' AND NOT EXISTS (SELECT 1 FROM offers o WHERE o.application_id=a.id)"""):
        if wf.chain_status("rfa", a["id"]) != "approved":
            continue
        rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (a["id"],))
        if run.dry_run:
            run.record("offer", "application", a["id"], "done", f"Would release the offer to {a['name']} ({rfa['proposed_ctc']})")
            continue
        db.insert("offers", {"application_id": a["id"], "ctc": rfa["proposed_ctc"], "designation": rfa["proposed_designation"],
                             "joining_date": rfa["proposed_joining_date"], "status": "released"})
        wf.move_stage(a["id"], "offer", ACTOR)
        note = ""
        if a["email"]:
            subject, body = engage.render_template("offer", a["id"], _recruiter())
            status, err = engage.send_email(a["id"], a["email"], subject, body, mailer.default_channel(), "offer", ACTOR)
            note = f"; offer email {status}" + (f" ({err})" if err else "")
        run.record("offer", "application", a["id"], "done", f"RFA approved → offer released to {a['name']}{note}")


def _recruiter():
    u = db.one("SELECT name FROM users WHERE role='HR' ORDER BY id LIMIT 1")
    return (u["name"].split(" (")[0] if u else "HR")


# ---------------------------------------------------------------- background loop
def start_loop():
    """Background thread: runs the agent every few minutes while it is switched ON."""
    global _loop_started
    if _loop_started:
        return
    _loop_started = True

    def loop():
        time.sleep(30)
        while True:
            try:
                if enabled():
                    run_once()
            except Exception as e:
                try:
                    db.log("system", 0, "agent_error", str(e)[:500], ACTOR)
                except Exception:
                    pass
            time.sleep(max(1, int(db.get_setting("agent_interval_minutes", "5") or 5)) * 60)

    threading.Thread(target=loop, daemon=True, name="mitra-agent").start()


def recent(limit=60):
    return [dict(r, link=_link(r["entity_type"], r["entity_id"]))
            for r in db.query("SELECT * FROM agent_actions ORDER BY id DESC LIMIT ?", (limit,))]
