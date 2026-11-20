"""Zoho Recruit REST v2 integration (OAuth2 refresh-token / Self Client).

Endpoints used (all under https://recruit.zoho.<dc>/recruit/v2):
  GET  /Job_Openings                         list job openings
  POST /Job_Openings                         create job opening
  GET  /Job_Openings/{id}/associate          candidates associated (applied) to a job
  GET  /Candidates/{id}                      candidate record
  GET  /Candidates/{id}/Attachments          attachment list (resume)
  GET  /Candidates/{id}/Attachments/{att}    download attachment
  PUT  /Candidates/status                    change candidate status for a job
"""
import os
import threading
import time

import httpx

from . import db, resume_parser

_token = {"value": None, "expires": 0}
_tlock = threading.Lock()


SCOPES = "ZohoRecruit.modules.ALL,ZohoRecruit.settings.ALL,ZohoRecruit.users.READ"
DATA_CENTRES = [("in", "India  (zoho.in)"), ("com", "US / Global  (zoho.com)"), ("eu", "Europe  (zoho.eu)"),
                ("com.au", "Australia  (zoho.com.au)"), ("jp", "Japan  (zoho.jp)"), ("ca", "Canada  (zohocloud.ca)"),
                ("sa", "Saudi Arabia  (zoho.sa)")]


def configured():
    return all(db.get_setting(k) for k in ("zoho_client_id", "zoho_client_secret", "zoho_refresh_token"))


def _dc():
    return (db.get_setting("zoho_dc", "com") or "com").strip().lstrip(".")


def accounts_base():
    dc = _dc()
    return "https://accounts.zohocloud.ca" if dc == "ca" else f"https://accounts.zoho.{dc}"


def api_console_url():
    dc = _dc()
    return "https://api-console.zohocloud.ca" if dc == "ca" else f"https://api-console.zoho.{dc}"


def api_base():
    dc = _dc()
    host = "recruit.zohocloud.ca" if dc == "ca" else f"recruit.zoho.{dc}"
    return f"https://{host}/recruit/v2"


def redirect_uri():
    return db.get_setting("public_base_url", "http://localhost:8000").rstrip("/") + "/zoho/callback"


def authorize_url(state):
    from urllib.parse import urlencode
    return accounts_base() + "/oauth/v2/auth?" + urlencode({
        "scope": SCOPES, "client_id": db.get_setting("zoho_client_id"), "response_type": "code",
        "access_type": "offline", "prompt": "consent", "redirect_uri": redirect_uri(), "state": state})


def exchange_code(code, use_redirect=True):
    """Swap a grant code (from the Connect button or a Self Client) for a refresh token and store it."""
    params = {"grant_type": "authorization_code", "client_id": db.get_setting("zoho_client_id"),
              "client_secret": db.get_setting("zoho_client_secret"), "code": code.strip()}
    if use_redirect:
        params["redirect_uri"] = redirect_uri()
    data = httpx.post(accounts_base() + "/oauth/v2/token", params=params, timeout=30).json()
    if "refresh_token" not in data:
        raise RuntimeError(f"Zoho did not return a refresh token: {data.get('error', data)}")
    db.set_setting("zoho_refresh_token", data["refresh_token"])
    with _tlock:
        _token["value"] = data.get("access_token")
        _token["expires"] = time.time() + int(data.get("expires_in", 3600))
    if not db.get_setting("zoho_poll_minutes") or db.get_setting("zoho_poll_minutes") == "0":
        db.set_setting("zoho_poll_minutes", "2")
    db.log("system", 0, "zoho_connected", _dc())
    return True


def disconnect():
    db.set_setting("zoho_refresh_token", "")
    with _tlock:
        _token["value"], _token["expires"] = None, 0


def access_token():
    with _tlock:
        if _token["value"] and time.time() < _token["expires"] - 60:
            return _token["value"]
        r = httpx.post(accounts_base() + "/oauth/v2/token", params={
            "refresh_token": db.get_setting("zoho_refresh_token"),
            "client_id": db.get_setting("zoho_client_id"),
            "client_secret": db.get_setting("zoho_client_secret"),
            "grant_type": "refresh_token",
        }, timeout=30)
        data = r.json()
        if "access_token" not in data:
            raise RuntimeError(f"Zoho token error: {data}")
        _token["value"] = data["access_token"]
        _token["expires"] = time.time() + int(data.get("expires_in", 3600))
        return _token["value"]


def _req(method, path, **kw):
    headers = {"Authorization": f"Zoho-oauthtoken {access_token()}"}
    r = httpx.request(method, api_base() + path, headers=headers, timeout=60, **kw)
    if r.status_code == 204:
        return {}
    if r.status_code >= 400:
        raise RuntimeError(f"Zoho {method} {path} -> {r.status_code}: {r.text[:500]}")
    ctype = r.headers.get("content-type", "")
    return r.json() if "json" in ctype else r


def test_connection():
    data = _req("GET", "/Job_Openings", params={"per_page": 200})
    n = len(data.get("data", [])) if isinstance(data, dict) else 0
    return f"Connected to Zoho Recruit ({_dc()}). Job openings visible: {n}{'+' if n == 200 else ''}"


def diagnostics():
    """Raw samples of what Zoho returns, to check field names on this account/edition."""
    out = {}

    def grab(label, path, params=None):
        try:
            d = _req("GET", path, params=params or {"per_page": 2})
            out[label] = d if isinstance(d, dict) else {"non_json": True}
        except Exception as e:
            out[label] = {"error": str(e)}
        return out[label]
    jobs = grab("Job_Openings", "/Job_Openings")
    grab("Candidates", "/Candidates")
    grab("Applications", "/Applications")
    first = (jobs.get("data") or [{}])[0].get("id") if isinstance(jobs, dict) else None
    if first:
        grab(f"Job_Openings/{first}/associate", f"/Job_Openings/{first}/associate")
    return out


# ---------------------------------------------------------------- jobs
def list_job_openings():
    out, page = [], 1
    while True:
        data = _req("GET", "/Job_Openings", params={"page": page, "per_page": 200})
        rows = data.get("data", []) if isinstance(data, dict) else []
        out.extend(rows)
        if not data.get("info", {}).get("more_records"):
            break
        page += 1
    return out


def import_job_openings(actor="system"):
    created = 0
    for z in list_job_openings():
        zid = str(z.get("id"))
        if db.one("SELECT id FROM jobs WHERE zoho_job_id=?", (zid,)):
            continue
        title = z.get("Posting_Title") or z.get("Job_Opening_Name") or f"Zoho job {zid}"
        exp = str(z.get("Work_Experience") or "")
        mn, mx = _parse_exp(exp)
        skills = z.get("Required_Skills")
        if isinstance(skills, list):
            skills = ", ".join(map(str, skills))
        job_id = db.insert("jobs", {
            "title": title, "department": _name(z.get("Department_Name") or z.get("Department")),
            "location": ", ".join(filter(None, [z.get("City"), z.get("State"), z.get("Country")])),
            "role_type": z.get("Job_Type"), "min_exp": mn, "max_exp": mx,
            "must_have_skills": skills or "", "jd_text": _strip_html(z.get("Job_Description") or ""),
            "zoho_job_id": zid, "posting_status": "posted" if z.get("Publish") else "draft",
        })
        db.log("job", job_id, "imported_from_zoho", zid, actor)
        created += 1
    return created


def create_job_opening(job):
    payload = {"data": [{
        "Posting_Title": job["title"],
        "Job_Opening_Status": "In-progress",
        "Number_of_Positions": "1",
        "Job_Description": (job["jd_text"] or "").replace("\n", "<br>"),
        "Work_Experience": f"{db.exp_range(job['min_exp'], job['max_exp'])}",
        "City": job["location"] or "",
        "Job_Type": {"ONSITE": "Full time", "MIT": "Full time", "CONTRACT": "Contract"}.get(job["role_type"] or "", "Full time"),
        "Required_Skills": job["must_have_skills"] or "",
    }]}
    data = _req("POST", "/Job_Openings", json=payload)
    try:
        return str(data["data"][0]["details"]["id"])
    except Exception:
        raise RuntimeError(f"Unexpected Zoho response: {data}")


# ---------------------------------------------------------------- candidates
def associated_candidates(zoho_job_id):
    """Candidates who applied / were associated to a job opening.

    Primary: GET /Job_Openings/{id}/associate. Fallback (newer Recruit editions that use the
    Applications module): scan /Applications and keep the ones that point at this job opening.
    Returns a list of (candidate_id, record) tuples.
    """
    zoho_job_id = str(zoho_job_id)
    try:
        out, page = [], 1
        while True:
            data = _req("GET", f"/Job_Openings/{zoho_job_id}/associate", params={"page": page, "per_page": 200})
            rows = data.get("data", []) if isinstance(data, dict) else []
            out.extend((str(r.get("id") or r.get("Candidate_ID") or ""), r) for r in rows)
            if not (isinstance(data, dict) and data.get("info", {}).get("more_records")):
                break
            page += 1
        return [(cid, r) for cid, r in out if cid]
    except Exception as primary_error:
        try:
            return _applications_for_job(zoho_job_id)
        except Exception:
            raise primary_error


def _ref_id(v):
    return str(v.get("id")) if isinstance(v, dict) and v.get("id") else None


def _applications_for_job(zoho_job_id, max_pages=10):
    out, page = [], 1
    while page <= max_pages:
        data = _req("GET", "/Applications", params={"page": page, "per_page": 200,
                                                    "sort_by": "Modified_Time", "sort_order": "desc"})
        rows = data.get("data", []) if isinstance(data, dict) else []
        for r in rows:
            job_ref = next((_ref_id(v) for k, v in r.items() if "job" in k.lower() and _ref_id(v)), None)
            cand_ref = next((_ref_id(v) for k, v in r.items() if "candidate" in k.lower() and _ref_id(v)), None)
            if job_ref == zoho_job_id and cand_ref:
                out.append((cand_ref, {}))
        if not data.get("info", {}).get("more_records"):
            break
        page += 1
    return out


def fetch_resume(zoho_cand_id):
    """Return (filename, bytes) of the candidate's resume attachment, or (None, None)."""
    data = _req("GET", f"/Candidates/{zoho_cand_id}/Attachments")
    atts = data.get("data", []) if isinstance(data, dict) else []
    if not atts:
        return None, None

    def is_resume(a):
        cat = a.get("Category") or a.get("Attachment_Category") or ""
        cat = cat.get("name", "") if isinstance(cat, dict) else str(cat)
        return "resume" in cat.lower()
    att = next((a for a in atts if is_resume(a)), atts[0])
    r = _req("GET", f"/Candidates/{zoho_cand_id}/Attachments/{att['id']}")
    content = r.content if hasattr(r, "content") else b""
    return att.get("File_Name") or "resume.pdf", content


def import_candidate(zoho_cand_id, job_id, record=None, actor="zoho"):
    """Create/refresh the local candidate + application for a Zoho candidate, then queue ranking."""
    zoho_cand_id = str(zoho_cand_id)
    if db.one("SELECT 1 FROM candidates WHERE zoho_candidate_id=?", (zoho_cand_id,)):
        record = record or {}
    elif not record or not (record.get("Full_Name") or record.get("First_Name") or record.get("Last_Name")):
        record = None
    if record is None:
        data = _req("GET", f"/Candidates/{zoho_cand_id}")
        record = (data.get("data") or [{}])[0]
    name = record.get("Full_Name") or " ".join(filter(None, [record.get("First_Name"), record.get("Last_Name")])) \
        or f"Candidate {zoho_cand_id}"
    cand = db.one("SELECT * FROM candidates WHERE zoho_candidate_id=?", (zoho_cand_id,))
    if not cand:
        fname, blob = fetch_resume(zoho_cand_id)
        text, path = "", None
        if blob:
            path = os.path.join(db.UPLOAD_DIR, f"zoho_{zoho_cand_id}_{os.path.basename(fname)}")
            with open(path, "wb") as f:
                f.write(blob)
            text = resume_parser.extract_text(fname, blob)
        exp = record.get("Experience_in_Years")
        cid = db.insert("candidates", {
            "zoho_candidate_id": zoho_cand_id, "name": name, "email": record.get("Email"),
            "phone": record.get("Mobile") or record.get("Phone"),
            "current_title": record.get("Current_Job_Title"), "current_company": record.get("Current_Employer"),
            "location": record.get("City"), "total_exp": float(exp) if exp not in (None, "") else None,
            "resume_file": path, "resume_text": text, "source": record.get("Source") or "Zoho Recruit",
        })
        db.log("candidate", cid, "imported_from_zoho", zoho_cand_id, actor)
    else:
        cid = cand["id"]
    return ensure_application(cid, job_id, actor)


def ensure_application(candidate_id, job_id, actor="system"):
    from . import ranking
    existing = db.one("SELECT id FROM applications WHERE candidate_id=? AND job_id=?", (candidate_id, job_id))
    if existing:
        return existing["id"], False
    app_id = db.insert("applications", {"candidate_id": candidate_id, "job_id": job_id})
    db.log("application", app_id, "created", f"Job #{job_id}", actor)
    if db.get_setting("auto_rank") == "1" and ranking.configured():
        ranking.enqueue([app_id])
    return app_id, True


def sync_job(job, actor="system"):
    if not job["zoho_job_id"]:
        return 0
    new = 0
    for zid, rec in associated_candidates(job["zoho_job_id"]):
        _, created = import_candidate(zid, job["id"], record=rec, actor=actor)
        new += int(created)
    return new


def sync_all(actor="system"):
    total = 0
    if db.get_setting("zoho_auto_import_jobs", "1") == "1":
        try:
            import_job_openings(actor)
        except Exception as e:
            db.set_setting("zoho_last_error", f"{db.now()} job import: {str(e)[:300]}")
    for job in db.query("SELECT * FROM jobs WHERE status='open' AND zoho_job_id IS NOT NULL"):
        try:
            total += sync_job(job, actor)
        except Exception as e:
            db.log("job", job["id"], "zoho_sync_error", str(e)[:1000], actor)
            db.set_setting("zoho_last_error", f"{db.now()} job #{job['id']}: {str(e)[:300]}")
    db.set_setting("zoho_last_sync", db.now())
    db.set_setting("zoho_last_new", str(total))
    return total


def push_status(app_id, status_label):
    a = db.one("SELECT a.*, c.zoho_candidate_id, j.zoho_job_id FROM applications a "
               "JOIN candidates c ON c.id=a.candidate_id JOIN jobs j ON j.id=a.job_id WHERE a.id=?", (app_id,))
    if not a or not a["zoho_candidate_id"]:
        return
    body = {"data": [{"ids": [a["zoho_candidate_id"]], "Candidate_Status": status_label}]}
    if a["zoho_job_id"]:
        body["data"][0]["jobids"] = [a["zoho_job_id"]]
    _req("PUT", "/Candidates/status", json=body)


# ---------------------------------------------------------------- poller
_wake = threading.Event()
_sync_lock = threading.Lock()


def sync_now_async():
    """Ask the poller to run immediately (used by the 'Sync now' button)."""
    _wake.set()


def start_poller():
    def loop():
        while True:
            mins = float(db.get_setting("zoho_poll_minutes", "2") or 0)
            if configured() and (mins > 0 or _wake.is_set()):
                with _sync_lock:
                    try:
                        sync_all("auto-sync")
                    except Exception as e:
                        db.set_setting("zoho_last_error", f"{db.now()} {str(e)[:300]}")
            _wake.clear()
            _wake.wait(timeout=max(mins, 0.5) * 60 if mins > 0 else 60)
    threading.Thread(target=loop, daemon=True, name="zoho-poller").start()


# ---------------------------------------------------------------- helpers
def _name(v):
    if isinstance(v, dict):
        return v.get("name") or ""
    return v or ""


def _strip_html(s):
    import re
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"</p>", "\n", s, flags=re.I)
    return re.sub(r"<[^>]+>", "", s).strip()


def _parse_exp(s):
    import re
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", s)]
    if not nums:
        return 0, 0
    return (nums[0], nums[1]) if len(nums) > 1 else (nums[0], nums[0] + 3)
