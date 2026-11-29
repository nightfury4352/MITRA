"""Admin clean-up: delete a job position (Settings → Job positions, ADMIN only).

Removes the job, its applications and everything hanging off them (interviews, RFAs, offers, emails, notes, documents,
WhatsApp chats, Power Automate outbox items, approvals). Candidates who applied only to this job are removed too when
asked. Requisitions (JRFs), the activity history and the Claude / local-LLM usage logs are kept (usage rows lose
their link to the job). Nothing is sent anywhere.
"""
from . import db


def job_summary(jid):
    apps = db.query("SELECT id, candidate_id FROM applications WHERE job_id=?", (jid,))
    return {"applications": len(apps),
            "only_here": len(_only_here(jid, apps))}


def _only_here(jid, apps):
    out = []
    for a in apps:
        other = db.one("SELECT 1 FROM applications WHERE candidate_id=? AND job_id<>? LIMIT 1", (a["candidate_id"], jid))
        if not other:
            out.append(a["candidate_id"])
    return sorted(set(out))


def delete_job(jid, actor, with_candidates=True):
    """Returns a short summary text. Raises ValueError if the job doesn't exist."""
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    if not job:
        raise ValueError(f"Job #{jid} not found.")
    apps = db.query("SELECT id, candidate_id FROM applications WHERE job_id=?", (jid,))
    aids = [a["id"] for a in apps]
    cands = _only_here(jid, apps) if with_candidates else []
    with db.tx() as c:
        _delete_applications(c, aids)
        c.execute("DELETE FROM approvals WHERE entity_type='job_post' AND entity_id=?", (jid,))
        for t in ("source_searches", "sourced_leads"):
            if _has_table(c, t):
                c.execute(f"DELETE FROM {t} WHERE job_id=?", (jid,))
        for t in ("api_calls", "local_llm_calls"):
            if _has_table(c, t):
                c.execute(f"UPDATE {t} SET job_id=NULL WHERE job_id=?", (jid,))
        if cands:
            cq = ",".join("?" * len(cands))
            c.execute(f"DELETE FROM candidates WHERE id IN ({cq})", cands)
        c.execute("DELETE FROM jobs WHERE id=?", (jid,))
    text = (f"Job #{jid} '{job['title']}' deleted with {len(aids)} application(s)"
            + (f" and {len(cands)} candidate(s) who applied only to it" if cands else "") + ".")
    db.log("job", jid, "job_deleted", text, actor)
    return text


def delete_requisition(rid, actor, with_job=False):
    """Delete a JRF / requisition and its approval chain (pending or decided). Its job post is unlinked and kept,
    or deleted too (with everything under it) when with_job. Returns a summary text."""
    r = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    if not r:
        raise ValueError(f"JRF #{rid} not found.")
    label = (r.get("jrf_no") or f"JRF-{rid}") + f" '{r['title']}'"
    jobs = db.query("SELECT id, title FROM jobs WHERE requisition_id=?", (rid,))
    done_jobs = []
    if with_job:
        for j in jobs:
            done_jobs.append(delete_job(j["id"], actor))
    with db.tx() as c:
        c.execute("DELETE FROM approvals WHERE entity_type='jrf' AND entity_id=?", (rid,))
        c.execute("UPDATE jobs SET requisition_id=NULL WHERE requisition_id=?", (rid,))
        c.execute("DELETE FROM requisitions WHERE id=?", (rid,))
    text = f"{label} deleted with its approvals."
    if done_jobs:
        text += " " + " ".join(done_jobs)
    elif jobs:
        text += f" Its job post #{jobs[0]['id']} was kept (no longer linked to a JRF)."
    db.log("jrf", rid, "jrf_deleted", text, actor)
    return text


def _delete_applications(c, aids):
    """Every row hanging off these applications, then the applications. Candidate approvals (RFA, HR confirm, panel)
    use the application id as entity_id (workflow.start_chain('rfa', application_id))."""
    if not aids:
        return
    q = ",".join("?" * len(aids))
    c.execute(f"DELETE FROM approvals WHERE entity_type IN ('rfa','candidate_hr','panel') AND entity_id IN ({q})", aids)
    for t in ("interviews", "rfas", "offers", "emails", "notes", "candidate_documents", "wa_messages",
              "wa_conversations", "pa_outbox", "sourced_leads", "panel_reviews", "quality_reviews", "interview_answers", "candidate_portal"):
        if _has_table(c, t):
            c.execute(f"DELETE FROM {t} WHERE application_id IN ({q})", aids)
    c.execute(f"DELETE FROM applications WHERE id IN ({q})", aids)


def candidate_summary(cid):
    apps = db.query("""SELECT a.id, a.stage, j.title FROM applications a JOIN jobs j ON j.id=a.job_id
                       WHERE a.candidate_id=?""", (cid,))
    return {"applications": len(apps), "jobs": ", ".join(dict.fromkeys(a["title"] for a in apps))}


def _remove_file(path):
    import os
    try:
        if path and os.path.isfile(path):
            os.remove(path)
            return 1
    except OSError:
        pass
    return 0


def delete_candidate(cid, actor):
    """Owner (27 Nov 2026): delete a candidate like a job post - the candidate, every application of theirs and
    everything under them (interviews, RFAs + approvals, offers, emails, notes, documents, WhatsApp chats, panel
    reviews, Power Automate items), plus their resume / document / WhatsApp files on disk. History and usage logs are
    kept. Returns a summary text. Raises ValueError if the candidate doesn't exist."""
    cand = db.one("SELECT * FROM candidates WHERE id=?", (cid,))
    if not cand:
        raise ValueError(f"Candidate #{cid} not found.")
    aids = [a["id"] for a in db.query("SELECT id FROM applications WHERE candidate_id=?", (cid,))]
    files = [cand.get("resume_file")]
    if aids:
        q = ",".join("?" * len(aids))
        files += [r["file_path"] for r in db.query(f"SELECT file_path FROM candidate_documents WHERE application_id IN ({q})", aids)]
        for sql in (f"SELECT media_path FROM wa_messages WHERE application_id IN ({q})",
                    f"SELECT letter_file FROM offers WHERE application_id IN ({q})"):
            try:
                files += [list(r.values())[0] for r in db.query(sql, aids)]
            except Exception:
                pass
        for t in ("api_calls", "local_llm_calls"):
            try:
                db.execute(f"UPDATE {t} SET application_id=NULL WHERE application_id IN ({q})", aids)
            except Exception:
                pass
    with db.tx() as c:
        _delete_applications(c, aids)
        c.execute("DELETE FROM candidates WHERE id=?", (cid,))
    removed = sum(_remove_file(f) for f in files if f)
    text = (f"Candidate #{cid} '{cand['name']}' deleted with {len(aids)} application(s)"
            + (f" and {removed} file(s)" if removed else "") + ".")
    db.log("candidate", cid, "candidate_deleted", text, actor)
    return text


def _has_table(c, name):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
