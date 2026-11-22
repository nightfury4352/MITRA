r"""Resume inbox folder: drop resume files into a job's subfolder and MITRA imports them by itself.

Layout (created automatically for every open job):
    <inbox folder>\<Job title> #<job id>\resume.pdf      ← drop files here (.pdf, .docx, .txt)
    <inbox folder>\<Job title> #<job id>\_imported\      ← MITRA moves each imported file here
    <inbox folder>\<Job title> #<job id>\_failed\        ← unreadable files + a .txt with the reason

Each file becomes a candidate + application on that job (name, email and phone read from the resume text), then the
normal flow takes over: auto-ranking (if ON) → MITRA Agent outreach (if ON). The watcher is OFF by default
(`inbox_enabled`); the folder defaults to `resume-inbox` next to the project.
"""
import hashlib
import os
import re
import shutil
import threading
import time

from . import db, resume_parser, zoho

SOURCE = "Resume inbox folder"
EXTS = (".pdf", ".docx", ".txt")
SETTLE_SECONDS = 3          # skip files still being copied
_lock = threading.Lock()
_started = False

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<![\w])(\+?\d[\d \-().]{8,16}\d)(?![\w])")
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z.'\-]*(?: [A-Za-z][A-Za-z.'\-]*){1,3}$")
NOT_NAME = {"curriculum vitae", "resume", "profile", "contact", "summary"}


def project_dir():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def folder():
    return (db.get_setting("inbox_folder", "") or "").strip() or os.path.join(project_dir(), "resume-inbox")


def enabled():
    return db.get_setting("inbox_enabled", "0") == "1"


def job_folder_name(job):
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", job["title"] or "Job").strip().rstrip(".")
    return f"{re.sub(r'\s+', ' ', title)[:80]} #{job['id']}"


def _key(title):
    """Folder name ↔ job title match that ignores characters Windows can't use and dashes/brackets/spaces."""
    return re.sub(r"[\W_]+", " ", (title or "").lower()).strip()


def ensure_folders():
    """Create the inbox and one subfolder per open job. Returns {folder path: job}."""
    root = folder()
    os.makedirs(root, exist_ok=True)
    jobs = db.query("SELECT * FROM jobs WHERE status='open' ORDER BY id")
    by_id = {j["id"]: j for j in jobs}
    by_title = {_key(j["title"]): j for j in jobs}
    out = {}
    for j in jobs:  # make sure every open job has its folder
        p = os.path.join(root, job_folder_name(j))
        if not any(_job_for(n, by_id, by_title) == j for n in os.listdir(root)):
            os.makedirs(p, exist_ok=True)
    for name in os.listdir(root):
        p = os.path.join(root, name)
        if os.path.isdir(p):
            j = _job_for(name, by_id, by_title)
            if j:
                out[p] = j
    return out


def _job_for(name, by_id, by_title):
    m = re.search(r"#(\d+)\s*$", name)
    if m:
        return by_id.get(int(m.group(1)))
    return by_title.get(_key(name))


def parse_contact(text):
    """(name, email, phone) read from the top of a resume; any of them may be None."""
    email = EMAIL_RE.search(text or "")
    phone = None
    for m in PHONE_RE.finditer(text or ""):
        digits = re.sub(r"\D", "", m.group(1))
        if 10 <= len(digits) <= 13:
            phone = m.group(1).strip()
            break
    name = None
    for line in (text or "").splitlines()[:8]:
        s = re.sub(r"\s+", " ", line).strip()
        if s and NAME_RE.match(s) and s.lower() not in NOT_NAME and len(s) <= 50:
            name = s.title() if s.isupper() else s
            break
    return name, email.group(0) if email else None, phone


def _move(path, sub, reason=None):
    d = os.path.join(os.path.dirname(path), sub)
    os.makedirs(d, exist_ok=True)
    base, ext = os.path.splitext(os.path.basename(path))
    dest = os.path.join(d, base + ext)
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(d, f"{base} ({n}){ext}")
        n += 1
    shutil.move(path, dest)
    if reason:
        with open(dest + ".reason.txt", "w", encoding="utf-8") as f:
            f.write(reason)
    return dest


def import_file(path, job, actor=SOURCE):
    """Import one resume file into `job`. Returns ('imported'|'duplicate'|'failed', detail)."""
    fname = os.path.basename(path)
    with open(path, "rb") as f:
        data = f.read()
    text = resume_parser.extract_text(fname, data)
    if len((text or "").strip()) < 50:
        _move(path, "_failed", "Couldn't read enough text from this file (scanned image or empty?).")
        return "failed", fname
    h = hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()
    for r in db.query("""SELECT c.resume_text FROM applications a JOIN candidates c ON c.id=a.candidate_id
                         WHERE a.job_id=?""", (job["id"],)):
        if hashlib.sha1((r["resume_text"] or "").encode("utf-8", "ignore")).hexdigest() == h:
            _move(path, "_imported")
            return "duplicate", fname
    dest = os.path.join(db.UPLOAD_DIR, f"job{job['id']}_{db.now().replace(':', '').replace(' ', '_')}_{fname}")
    shutil.copyfile(path, dest)
    name, email, phone = parse_contact(text)
    cid = db.insert("candidates", {"name": name or os.path.splitext(fname)[0], "email": email, "phone": phone,
                                   "resume_file": dest, "resume_text": text, "source": SOURCE})
    db.log("candidate", cid, "imported_from_inbox", f"{fname} → job #{job['id']}", actor)
    zoho.ensure_application(cid, job["id"], actor)  # queues ranking when auto-ranking is ON
    _move(path, "_imported")
    return "imported", fname


def scan_once():
    """Import every settled resume file in the job folders. Returns counts."""
    counts = {"imported": 0, "duplicate": 0, "failed": 0}
    if not _lock.acquire(blocking=False):
        return counts
    try:
        for p, job in ensure_folders().items():
            for fname in sorted(os.listdir(p)):
                fp = os.path.join(p, fname)
                if not os.path.isfile(fp) or not fname.lower().endswith(EXTS) or fname.endswith(".reason.txt"):
                    continue
                try:
                    if time.time() - os.path.getmtime(fp) < SETTLE_SECONDS:
                        continue
                    status, _ = import_file(fp, job)
                except Exception as e:
                    status = "failed"
                    try:
                        _move(fp, "_failed", f"Import error: {e}")
                    except Exception:
                        pass
                counts[status] += 1
        if any(counts.values()):
            db.log("system", 0, "inbox_scan", ", ".join(f"{k}: {v}" for k, v in counts.items() if v), SOURCE)
        db.set_setting("inbox_last_scan", db.now())
        return counts
    finally:
        _lock.release()


def status():
    root = folder()
    waiting = 0
    if os.path.isdir(root):
        for name in os.listdir(root):
            p = os.path.join(root, name)
            if os.path.isdir(p):
                waiting += sum(1 for f in os.listdir(p) if f.lower().endswith(EXTS) and os.path.isfile(os.path.join(p, f)))
    return {"folder": root, "enabled": enabled(), "waiting": waiting, "last_scan": db.get_setting("inbox_last_scan", "")}


def start_watcher():
    """Background thread: scans the inbox every `inbox_interval_seconds` while it is switched ON."""
    global _started
    if _started:
        return
    _started = True

    def loop():
        time.sleep(15)
        while True:
            try:
                if enabled():
                    scan_once()
            except Exception as e:
                try:
                    db.log("system", 0, "inbox_error", str(e)[:500], SOURCE)
                except Exception:
                    pass
            time.sleep(max(10, int(db.get_setting("inbox_interval_seconds", "60") or 60)))

    threading.Thread(target=loop, daemon=True, name="mitra-inbox").start()
