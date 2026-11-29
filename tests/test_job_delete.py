"""Settings → Job positions (ADMIN): deleting a job removes its applications and everything under them; candidates
who applied only to that job go too (unless unticked); JRFs, other jobs and usage logs stay.
Throwaway database, safe mode, made-up people only (@example.test)."""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, db, pa_outbox, zoho, workflow as wf
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

c = TestClient(app)
with c:
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    hr = db.one("SELECT * FROM users WHERE role='HR'")
    rid = db.insert("requisitions", {"title": "TEST Req", "status": "approved"})
    j1 = db.insert("jobs", {"title": "TEST Delete Me", "requisition_id": rid})
    j2 = db.insert("jobs", {"title": "TEST Keep Me"})
    only = db.insert("candidates", {"name": "Olly Only", "email": "olly@example.test"})
    both = db.insert("candidates", {"name": "Bea Both", "email": "bea@example.test"})
    a1 = db.insert("applications", {"candidate_id": only, "job_id": j1, "stage": "interview_1"})
    a2 = db.insert("applications", {"candidate_id": both, "job_id": j1, "stage": "shortlisted"})
    a3 = db.insert("applications", {"candidate_id": both, "job_id": j2, "stage": "shortlisted"})
    iv = db.insert("interviews", {"application_id": a1, "round": 1})
    rfa = db.insert("rfas", {"application_id": a1, "status": "pending"})
    wf.start_chain("rfa", rfa)
    wf.start_chain("job_post", j1)
    db.insert("emails", {"application_id": a1, "to_email": "olly@example.test", "subject": "x", "status": "logged"})
    db.insert("notes", {"application_id": a2, "body": "note"})
    pa_outbox.queue_mail(a1, "olly@example.test", "TEST", "x")
    db.insert("emails", {"application_id": a3, "to_email": "bea@example.test", "subject": "keep", "status": "logged"})

    # HR can't see or use it
    c.cookies.set("uid", str(hr["id"]))
    assert "Job positions" not in c.get("/settings?tab=users").text
    assert c.post(f"/settings/jobs/{j1}/delete", data={"confirm_title": str(j1)}).status_code == 403

    c.cookies.set("uid", str(admin["id"]))
    page = c.get("/settings?tab=jobs").text
    assert "TEST Delete Me" in page and "TEST Keep Me" in page and f"/settings/jobs/{j1}/delete" in page
    # wrong confirmation → nothing deleted
    r = c.post(f"/settings/jobs/{j1}/delete", data={"confirm_title": "nope", "with_candidates": "1"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and db.one("SELECT id FROM jobs WHERE id=?", (j1,))

    r = c.post(f"/settings/jobs/{j1}/delete", data={"confirm_title": str(j1), "with_candidates": "1"}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    assert not db.one("SELECT id FROM jobs WHERE id=?", (j1,))
    assert not db.query("SELECT id FROM applications WHERE job_id=?", (j1,))
    for t in ("interviews", "rfas", "notes", "pa_outbox"):
        assert not db.query(f"SELECT id FROM {t} WHERE application_id IN (?,?)", (a1, a2)), t
    assert not db.query("SELECT id FROM emails WHERE application_id=?", (a1,))
    assert not wf.chain("rfa", rfa) and not wf.chain("job_post", j1)
    assert not db.one("SELECT id FROM candidates WHERE id=?", (only,)), "applied only here → removed"
    assert db.one("SELECT id FROM candidates WHERE id=?", (both,)), "also applied elsewhere → kept"
    assert db.one("SELECT id FROM applications WHERE id=?", (a3,)) and db.one("SELECT id FROM jobs WHERE id=?", (j2,))
    assert db.query("SELECT id FROM emails WHERE application_id=?", (a3,))
    assert db.one("SELECT id FROM requisitions WHERE id=?", (rid,)), "the JRF stays"
    assert db.one("SELECT id FROM activity_log WHERE action='job_deleted' AND entity_id=?", (j1,))

    # untick "also candidates" → candidates kept
    j3 = db.insert("jobs", {"title": "TEST Third"})
    k = db.insert("candidates", {"name": "Kim Keep", "email": "kim@example.test"})
    db.insert("applications", {"candidate_id": k, "job_id": j3, "stage": "new"})
    c.post(f"/settings/jobs/{j3}/delete", data={"confirm_title": str(j3)}, follow_redirects=False)
    assert not db.one("SELECT id FROM jobs WHERE id=?", (j3,)) and db.one("SELECT id FROM candidates WHERE id=?", (k,))
    # ---------------- JRF delete (ADMIN): approvals go, job post kept + unlinked, or deleted when ticked
    r1 = db.insert("requisitions", {"title": "TEST JRF One", "status": "jrf_pending", "jrf_no": "JRF-X1"})
    wf.start_chain("jrf", r1)
    jk = db.insert("jobs", {"title": "TEST Job of JRF One", "requisition_id": r1})
    page = c.get("/settings?tab=jobs").text
    assert "JRF-X1" in page and f"/settings/jrfs/{r1}/delete" in page and "approval(s) pending" in page
    c.cookies.set("uid", str(hr["id"]))
    assert c.post(f"/settings/jrfs/{r1}/delete", data={"confirm_no": str(r1)}).status_code == 403
    c.cookies.set("uid", str(admin["id"]))
    r = c.post(f"/settings/jrfs/{r1}/delete", data={"confirm_no": "x"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and db.one("SELECT id FROM requisitions WHERE id=?", (r1,))
    r = c.post(f"/settings/jrfs/{r1}/delete", data={"confirm_no": str(r1)}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    assert not db.one("SELECT id FROM requisitions WHERE id=?", (r1,)) and not wf.chain("jrf", r1)
    assert db.one("SELECT requisition_id FROM jobs WHERE id=?", (jk,))["requisition_id"] is None, "job kept, unlinked"
    r2 = db.insert("requisitions", {"title": "TEST JRF Two", "status": "submitted"})
    jd2 = db.insert("jobs", {"title": "TEST Job of JRF Two", "requisition_id": r2})
    c.post(f"/settings/jrfs/{r2}/delete", data={"confirm_no": str(r2), "with_job": "1"}, follow_redirects=False)
    assert not db.one("SELECT id FROM requisitions WHERE id=?", (r2,)) and not db.one("SELECT id FROM jobs WHERE id=?", (jd2,))
print("Delete job positions and JRFs OK")
