"""Pre-fill a JRF draft (owner, 26 Nov 2026: "the field values should be filled from the details you have").

1. From what MITRA already knows: the linked job post (title, department, location, role type, experience, skills,
   job description) and the person who raised it (Requestor), plus safe defaults (Role = title, Team = department,
   New / Replacement = New, Employment Type from the role type).
2. With Claude (always the Claude model in Settings — Haiku): reads the job description and fills the fields that are
   still empty and can be read from it (mandatory / nice-to-have skills, experience, role, team, employment type,
   niche). It never invents PO / contract / codes / names / money — those stay for HR.
   If the job description is empty, Claude writes one.
Only EMPTY fields are filled; HR can change everything before raising the JRF.
"""
import os
import threading

from . import db, jrf_fields, models_catalog

EDITABLE = ("submitted", "draft", "rejected")

FILL_SCHEMA = {
    "type": "object",
    "properties": {
        "department": {"type": "string"},
        "must_have_skills": {"type": "string", "description": "comma-separated mandatory skills"},
        "nice_to_have_skills": {"type": "string", "description": "comma-separated nice-to-have skills"},
        "min_exp": {"type": "number", "description": "-1 if not stated"},
        "max_exp": {"type": "number", "description": "-1 if not stated"},
        "role": {"type": "string"}, "team": {"type": "string"},
        "employment_type": {"type": "string", "enum": ["", "Permanent", "Contract", "Temporary", "Consultant", "Intern"]},
        "niche": {"type": "string", "enum": ["", "Niche", "Non Niche"]},
    },
    "required": ["department", "must_have_skills", "nice_to_have_skills", "min_exp", "max_exp", "role", "team",
                 "employment_type", "niche"],
    "additionalProperties": False,
}

PROMPT = ("You fill a Job Requisition Form (JRF) for a recruitment team from a job title and job description. "
          "Use ONLY facts in the text. Skills: short comma-separated skill names (no sentences), mandatory skills "
          "separate from nice-to-have. Experience in years (-1 if not stated). role = the role name (e.g. "
          "'Oracle SCM Functional Consultant'); team = the practice / team if it is clear (else ''). "
          "employment_type and niche only if the text makes them clear, else ''. Never invent anything.")

MESSY = 300  # a 'skills' field longer than this is really a pasted job description


def _empty(v):
    return v is None or (isinstance(v, str) and not v.strip())


def fill(rid, actor="MITRA", use_ai=True):
    """Fill the empty fields of JRF rid. Returns the list of filled field labels ([] if nothing / not a draft)."""
    r = db.one("SELECT r.*, u.name hod_name FROM requisitions r LEFT JOIN users u ON u.id=r.hod_id WHERE r.id=?", (rid,))
    if not r or r["status"] not in EDITABLE:
        return []
    job = db.one("SELECT * FROM jobs WHERE requisition_id=? ORDER BY id LIMIT 1", (rid,))
    upd = {}

    def put(k, v):
        if v not in (None, "") and _empty(r.get(k)) and _empty(upd.get(k)):
            upd[k] = v

    # a job description pasted into a skills box → move it to the job description
    for k in ("must_have_skills", "nice_to_have_skills"):
        if len((r.get(k) or "").strip()) > MESSY:
            if _empty(r.get("jd_text")) and not upd.get("jd_text"):
                upd["jd_text"] = r[k].strip()
            upd[k] = ""
            r[k] = ""
    if job:
        for k in ("title", "department", "location", "role_type", "jd_text"):
            put(k, job.get(k))
        for k in ("must_have_skills", "nice_to_have_skills"):
            if len((job.get(k) or "").strip()) <= MESSY:
                put(k, job.get(k))
        if not (r.get("min_exp") or r.get("max_exp")) and (job.get("min_exp") or job.get("max_exp")):
            upd["min_exp"], upd["max_exp"] = job["min_exp"], job["max_exp"]
    cur = dict(r, **upd)
    put("requestor", r.get("hod_name"))
    put("role", cur.get("title"))
    put("team", cur.get("department"))
    put("new_or_replacement", "New")
    if (cur.get("role_type") or "") == "CONTRACT":
        put("employment_type", "Contract")

    if use_ai:
        from . import ranking
        if ranking.claude_ready():
            cur = dict(r, **upd)
            if _empty(cur.get("jd_text")):
                try:
                    upd["jd_text"] = ranking.draft_jd(cur)
                except Exception as e:
                    db.log("jrf", rid, "jrf_autofill_failed", f"JD: {str(e)[:200]}", actor)
            cur = dict(r, **upd)
            text = (cur.get("jd_text") or "").strip()
            if text:
                try:
                    ai = ranking._call(PROMPT, f"Title: {cur.get('title') or '-'}\nDepartment: {cur.get('department') or '-'}\n"
                                               f"Location: {cur.get('location') or '-'}\n\nJob description:\n{text[:8000]}",
                                       FILL_SCHEMA, max_tokens=2000, effort="low", purpose="jrf_autofill",
                                       model=db.get_setting("claude_model", models_catalog.DEFAULT_MODEL),
                                       detail=cur.get("title") or "JRF")
                except Exception as e:
                    ai = {}
                    db.log("jrf", rid, "jrf_autofill_failed", str(e)[:200], actor)
                for k in ("department", "role", "team", "employment_type", "niche"):
                    put(k, (ai.get(k) or "").strip())
                for k in ("must_have_skills", "nice_to_have_skills"):
                    put(k, ranking._skills(ai.get(k)))
                lo, hi = ai.get("min_exp"), ai.get("max_exp")
                if not (cur.get("min_exp") or cur.get("max_exp")) and isinstance(lo, (int, float)) and lo >= 0:
                    upd["min_exp"] = float(lo)
                    upd["max_exp"] = float(hi) if isinstance(hi, (int, float)) and hi >= lo else float(lo)
    if not upd:
        return []
    db.update("requisitions", rid, dict(upd, updated_at=db.now()))
    labels = {**jrf_fields.LABELS, "title": "Position Title", "department": "Department", "location": "Work Location",
              "role_type": "Role type", "jd_text": "Job description", "must_have_skills": "Mandatory Skills",
              "nice_to_have_skills": "Nice-to-have skills", "min_exp": "Years of Experience",
              "max_exp": "Years of Experience"}
    done = list(dict.fromkeys(labels.get(k, k) for k in upd))
    db.log("jrf", rid, "jrf_autofilled", "Filled: " + ", ".join(done), actor)
    return done


def fill_later(rid, actor="MITRA"):
    """Fill in the background so creating a job / requisition stays instant (inline in tests and when hosted)."""
    if db.HOSTED or os.environ.get("MITRA_SAFE_MODE") == "1":
        return fill(rid, actor)
    threading.Thread(target=_safe, args=(rid, actor), daemon=True).start()


def _safe(rid, actor):
    try:
        fill(rid, actor)
    except Exception as e:  # never break the app on a background fill
        db.log("jrf", rid, "jrf_autofill_failed", str(e)[:200], actor)


def sync_from_job(job_id, actor="MITRA"):
    """A job post was edited: copy its details into its JRF while that JRF is still a draft (not raised yet)."""
    j = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j or not j["requisition_id"]:
        return False
    r = db.one("SELECT status FROM requisitions WHERE id=?", (j["requisition_id"],))
    if not r or r["status"] not in EDITABLE:
        return False
    upd = {k: j[k] for k in ("title", "department", "location", "role_type", "min_exp", "max_exp", "jd_text")
           if j[k] not in (None, "")}
    for k in ("must_have_skills", "nice_to_have_skills"):
        if j[k] not in (None, "") and len(j[k].strip()) <= MESSY:
            upd[k] = j[k]
    if upd:
        db.update("requisitions", j["requisition_id"], dict(upd, updated_at=db.now()))
        db.log("jrf", j["requisition_id"], "jrf_synced_from_job", f"From job post #{job_id}", actor)
    return bool(upd)
