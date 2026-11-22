"""HR discussion & candidate documents (HR's flow: collect documents on or before the HR discussion → verify → RFA).

Also holds the small schema additions for the HR flow: requisitions get an MPP code and the HOD's original email.
"""
import os
import re
from datetime import datetime, timedelta

from . import db, engage, mailer, workflow as wf

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS candidate_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'requested',   -- requested, received, verified, rejected, waived
    file_path TEXT,
    original_name TEXT,
    uploaded_at TEXT,
    check_notes TEXT,                           -- automatic pre-check (file type, size, name on document)
    verified_by TEXT,
    verified_at TEXT,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_docs_app ON candidate_documents(application_id);
"""

NEW_COLUMNS = {
    "requisitions": [("mpp_code", "TEXT"), ("source_email", "TEXT")],
    "applications": [("docs_requested_at", "TEXT"), ("docs_due", "TEXT"), ("docs_reminders", "INTEGER DEFAULT 0"),
                     ("docs_reminded_at", "TEXT"), ("hr_discussion_notes", "TEXT"), ("hr_ctc", "TEXT"),
                     ("hr_designation", "TEXT"), ("hr_joining_date", "TEXT")],
    "approvals": [("pending_since", "TEXT"), ("reminded_at", "TEXT"), ("reminders", "INTEGER DEFAULT 0")],
}

TEMPLATES = [
    ("document_request", "Documents before the HR discussion", "Documents needed: {job_title} at {company}",
     "Hi {first_name},\n\nCongratulations on clearing the interviews for the {job_title} role! Before our HR "
     "discussion, please send us the following documents by {due_date}:\n\n{document_list}\n\n"
     "Clear scans or photos (PDF or JPG) are fine. Reply to this email with the documents attached.\n\n"
     "Best regards,\n{recruiter}\n{company} Talent Acquisition"),
    ("document_reminder", "Documents — reminder", "Reminder: documents for {job_title} at {company}",
     "Hi {first_name},\n\nA quick reminder: we still need these documents for your {job_title} application:\n\n"
     "{document_list}\n\nPlease send them by {due_date} so we can complete the HR discussion.\n\n"
     "Thanks,\n{recruiter}\n{company} Talent Acquisition"),
]

ALLOWED_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".doc", ".docx", ".txt"}
DOC_DIR = os.path.join(db.UPLOAD_DIR, "documents")


def init():
    with db.tx() as c:
        c.executescript(SCHEMA_SQL)
        for table, cols in NEW_COLUMNS.items():
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, ddl in cols:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        for kind, name, subject, body in TEMPLATES:
            c.execute("INSERT OR IGNORE INTO email_templates(kind, name, subject, body) VALUES (?,?,?,?)",
                      (kind, name, subject, body))
    db._cols_cache.clear()
    os.makedirs(DOC_DIR, exist_ok=True)


def checklist():
    return [ln.strip(" -•\t") for ln in (db.get_setting("document_checklist") or "").splitlines() if ln.strip(" -•\t")]


def for_app(aid):
    return db.query("SELECT * FROM candidate_documents WHERE application_id=? ORDER BY id", (aid,))


def summary(aid):
    docs = for_app(aid)
    needed = [d for d in docs if d["status"] != "waived"]
    s = {"total": len(docs), "verified": sum(d["status"] == "verified" for d in docs),
         "received": sum(d["status"] == "received" for d in docs),
         "missing": [d["name"] for d in docs if d["status"] in ("requested", "rejected")],
         "to_verify": [d["name"] for d in docs if d["status"] == "received"]}
    s["all_verified"] = bool(docs) and all(d["status"] == "verified" for d in needed)
    return s


# ---------------------------------------------------------------- HR discussion stage
def start_hr_discussion(aid, actor):
    """Candidate selected after the interviews: move to 'HR discussion & docs' and create the checklist."""
    a = db.one("SELECT * FROM applications WHERE id=?", (aid,))
    if a["stage"] != "hr_discussion":
        wf.move_stage(aid, "hr_discussion", actor)
    if not for_app(aid):
        for name in checklist():
            db.insert("candidate_documents", {"application_id": aid, "name": name})
        db.log("application", aid, "documents_checklist_created", f"{len(checklist())} document(s)", actor)


def save_hr_discussion(aid, data, actor):
    db.update("applications", aid, {k: (data.get(k) or "").strip() for k in
                                    ("hr_discussion_notes", "hr_ctc", "hr_designation", "hr_joining_date")})
    db.log("application", aid, "hr_discussion_saved", "", actor)


def add_document(aid, name, actor):
    if name.strip():
        db.insert("candidate_documents", {"application_id": aid, "name": name.strip()})
        db.log("application", aid, "document_added", name.strip(), actor)


# ---------------------------------------------------------------- emails
def _doc_email(aid, kind, recruiter):
    a = db.one("SELECT a.*, c.email FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE a.id=?", (aid,))
    missing = [d["name"] for d in for_app(aid) if d["status"] in ("requested", "rejected")]
    due = a["docs_due"] or (datetime.now() + timedelta(days=int(db.get_setting("doc_due_days", "5") or 5))).strftime("%Y-%m-%d")
    ctx = engage.context(aid, recruiter)
    ctx.update(document_list="\n".join(f"  {i}. {n}" for i, n in enumerate(missing, 1)),
               due_date=datetime.strptime(due, "%Y-%m-%d").strftime("%d %B %Y"))
    t = db.one("SELECT * FROM email_templates WHERE kind=?", (kind,))
    return a, missing, due, t["subject"].format_map(ctx), t["body"].format_map(ctx)


def request_documents(aid, actor, recruiter=None, reminder=False):
    """Email the candidate the list of documents still needed. Returns (ok, message)."""
    recruiter = recruiter or actor
    a, missing, due, subject, body = _doc_email(aid, "document_reminder" if reminder else "document_request", recruiter)
    if not missing:
        return False, "No documents are outstanding."
    if not a["email"]:
        return False, "The candidate has no email address — add it before requesting documents."
    status, error = engage.send_email(aid, a["email"], subject, body, mailer.default_channel(),
                                      "document_reminder" if reminder else "document_request", actor)
    if status == "failed":
        return False, f"Email failed: {error}"
    upd = {"docs_due": due}
    if reminder:
        upd["docs_reminders"] = (a["docs_reminders"] or 0) + 1
        upd["docs_reminded_at"] = db.now()
    else:
        upd["docs_requested_at"] = db.now()
    db.update("applications", aid, upd)
    db.log("application", aid, "documents_reminder_sent" if reminder else "documents_requested",
           f"{len(missing)} document(s), due {due} ({status})", actor)
    return True, ("Reminder" if reminder else "Document request") + (" sent." if status == "sent" else " logged (send it yourself).")


# ---------------------------------------------------------------- upload, pre-check, verify
def save_upload(doc_id, filename, data, actor):
    d = db.one("SELECT * FROM candidate_documents WHERE id=?", (doc_id,))
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_EXT:
        raise ValueError(f"File type {ext or '(none)'} isn't allowed. Use PDF, JPG, PNG, DOC(X) or TXT.")
    if not data:
        raise ValueError("The file is empty.")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(filename))[-80:]
    path = os.path.join(DOC_DIR, f"app{d['application_id']}_doc{doc_id}_{datetime.now():%Y%m%d%H%M%S}_{safe}")
    with open(path, "wb") as f:
        f.write(data)
    db.update("candidate_documents", doc_id, {"file_path": path, "original_name": filename, "uploaded_at": db.now(),
                                              "status": "received", "verified_by": None, "verified_at": None})
    db.update("candidate_documents", doc_id, {"check_notes": precheck(doc_id)})
    db.log("application", d["application_id"], "document_received", d["name"], actor)


def precheck(doc_id):
    """Automatic checks to help HR verify — never marks a document verified by itself."""
    d = db.one("""SELECT d.*, c.name cand FROM candidate_documents d JOIN applications a ON a.id=d.application_id
                  JOIN candidates c ON c.id=a.candidate_id WHERE d.id=?""", (doc_id,))
    notes = []
    path = d["file_path"]
    if not path or not os.path.exists(path):
        return "File missing."
    size = os.path.getsize(path)
    notes.append(f"{os.path.splitext(path)[1].lstrip('.').upper()} file, {size / 1024:.0f} KB")
    if size < 2048:
        notes.append("⚠ very small file — may be blank or unreadable")
    text = ""
    try:
        if path.lower().endswith(".pdf"):
            from pypdf import PdfReader
            text = " ".join((p.extract_text() or "") for p in PdfReader(path).pages[:5])
        elif path.lower().endswith(".txt"):
            text = open(path, encoding="utf-8", errors="ignore").read()
        elif path.lower().endswith(".docx"):
            import docx
            text = " ".join(p.text for p in docx.Document(path).paragraphs)
    except Exception:
        notes.append("couldn't read the text")
    if text.strip():
        parts = [p for p in re.split(r"\s+", (d["cand"] or "").lower()) if len(p) > 2]
        found = [p for p in parts if p in text.lower()]
        if parts and not found:
            notes.append("⚠ candidate's name not found in the document text")
        elif found:
            notes.append("✓ candidate's name appears in the document")
    elif path.lower().endswith((".jpg", ".jpeg", ".png")):
        notes.append("image — check it by eye")
    return "; ".join(notes)


def decide(doc_id, decision, actor, notes=""):
    if decision not in ("verified", "rejected", "waived", "requested"):
        raise ValueError("Unknown decision")
    d = db.one("SELECT * FROM candidate_documents WHERE id=?", (doc_id,))
    if decision == "verified" and not d["file_path"]:
        raise ValueError("Upload the document before marking it verified (or waive it).")
    db.update("candidate_documents", doc_id, {"status": decision, "notes": notes or d["notes"],
                                              "verified_by": actor if decision in ("verified", "rejected", "waived") else None,
                                              "verified_at": db.now() if decision in ("verified", "rejected", "waived") else None})
    db.log("application", d["application_id"], f"document_{decision}", d["name"] + (f": {notes}" if notes else ""), actor)
    return d["application_id"]


def file_for(doc_id):
    d = db.one("SELECT * FROM candidate_documents WHERE id=?", (doc_id,))
    if not d or not d["file_path"]:
        return None, None
    path = d["file_path"]
    if not os.path.exists(path):
        path = os.path.join(DOC_DIR, os.path.basename(path.replace("\\", "/")))
    return (path if os.path.exists(path) else None), d["original_name"]


# ---------------------------------------------------------------- RFA
def raise_rfa(aid, actor, proposed_ctc, designation="", joining_date="", justification=""):
    """RFA only after the HR discussion with every required document verified (HR's flow)."""
    a = db.one("SELECT * FROM applications WHERE id=?", (aid,))
    if a["stage"] != "hr_discussion":
        raise ValueError("Move the candidate to 'HR discussion & documents' first (after the interviews).")
    if not summary(aid)["all_verified"]:
        raise ValueError("All documents must be verified (or waived) before raising the RFA.")
    if not (proposed_ctc or "").strip():
        raise ValueError("Enter the proposed CTC.")
    data = {"proposed_ctc": proposed_ctc, "proposed_designation": designation,
            "proposed_joining_date": joining_date, "justification": justification, "status": "pending"}
    existing = db.one("SELECT id FROM rfas WHERE application_id=?", (aid,))
    if existing:
        db.update("rfas", existing["id"], data)
    else:
        db.insert("rfas", dict(data, application_id=aid))
    wf.move_stage(aid, "rfa", actor)
    wf.start_chain("rfa", aid, actor)
