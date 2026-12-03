r"""Live check of the MITRA ↔ Zoho Recruit link (owner, 30 Nov 2026). Run AFTER connecting Zoho in Settings.

    %LOCALAPPDATA%\MITRA\venv\Scripts\python scripts\zoho_live_check.py          run the checks (keeps the test records)
    %LOCALAPPDATA%\MITRA\venv\Scripts\python scripts\zoho_live_check.py --clean  delete the TEST records in Zoho + MITRA

Uses only made-up TEST records ("TEST – MITRA Zoho sync", zoho.sync.test@example.com): never a real candidate.
Steps: 1 connection · 2 MITRA job → Zoho job opening · 3 MITRA candidate → Zoho (record, resume, linked to the job) ·
4 MITRA stage → Zoho status · 5 Zoho candidate → MITRA · 6 Zoho decision (Rejected) → MITRA stage.
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import access, auth, careers, cleanup, db, demo, documents, engage, pa_outbox, portal, vendor_portal, zoho  # noqa: E402
from app import workflow as wf  # noqa: E402

TITLE = "TEST – MITRA Zoho sync"
MITRA_CAND = ("Test Zohosync", "zoho.sync.test@example.com")
ZOHO_CAND = ("Test Fromzoho", "zoho.from.test@example.com")
ACTOR = "Zoho live check"


def ok(msg):
    print("  ✅", msg)
    return True


def fail(msg):
    print("  ❌", msg)
    return False


def init():
    db.init_db()
    for m in (access, auth, engage, portal, vendor_portal, demo, documents, pa_outbox, careers, zoho):
        m.init()
    zoho.PUSH_INLINE = True


def clean():
    job = db.one("SELECT * FROM jobs WHERE title=?", (TITLE,))
    zc = [r["zoho_candidate_id"] for r in db.query("SELECT zoho_candidate_id FROM candidates WHERE email IN (?,?)",
                                                   (MITRA_CAND[1], ZOHO_CAND[1])) if r["zoho_candidate_id"]]
    if zc:
        try:
            zoho._req("DELETE", "/Candidates", params={"ids": ",".join(zc)})
            ok(f"deleted {len(zc)} test candidate(s) in Zoho")
        except Exception as e:
            print("  ⚠ Zoho candidates:", e)
    if job and job["zoho_job_id"]:
        try:
            zoho._req("DELETE", "/Job_Openings", params={"ids": job["zoho_job_id"]})
            ok("deleted the test job opening in Zoho")
        except Exception as e:
            print("  ⚠ Zoho job opening:", e)
    if job:
        print("  ", cleanup.delete_job(job["id"], ACTOR))
    for email in (MITRA_CAND[1], ZOHO_CAND[1]):
        for c in db.query("SELECT id FROM candidates WHERE email=?", (email,)):
            try:
                cleanup.delete_candidate(c["id"], ACTOR)
            except Exception:
                pass
    ok("MITRA test records removed")


def run():
    good = True
    print("1. Connection")
    if not zoho.configured():
        return fail("Zoho is not connected — Settings → Zoho → Connect to Zoho first.")
    try:
        ok(zoho.test_connection())
    except Exception as e:
        return fail(f"Zoho answered with an error: {e}")
    print("2. MITRA job → Zoho job opening")
    job = db.one("SELECT * FROM jobs WHERE title=?", (TITLE,))
    jid = job["id"] if job else db.insert("jobs", {"title": TITLE, "status": "open", "location": "Bangalore", "min_exp": 2,
                                                   "max_exp": 5, "must_have_skills": "Testing", "posting_status": "draft",
                                                   "jd_text": "Test job created by MITRA's Zoho live check. Safe to delete."})
    zjob = zoho.push_job(jid, ACTOR)
    z = (zoho._req("GET", f"/Job_Openings/{zjob}").get("data") or [{}])[0]
    good &= ok(f"job opening {zjob} in Zoho: {z.get('Posting_Title')}") if z.get("Posting_Title") == TITLE else fail("job not found in Zoho")
    print("3. MITRA candidate → Zoho (record + resume + linked to the job)")
    cand = db.one("SELECT * FROM candidates WHERE email=?", (MITRA_CAND[1],))
    if not cand:
        path = os.path.join(db.UPLOAD_DIR, "zoho_live_check_resume.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{MITRA_CAND[0]}\n{MITRA_CAND[1]}\nTest resume made by MITRA's Zoho live check. Fictional person.")
        cid = db.insert("candidates", {"name": MITRA_CAND[0], "email": MITRA_CAND[1], "source": "careers", "resume_file": path,
                                       "current_title": "QA Engineer"})
    else:
        cid = cand["id"]
    aid, _ = zoho.ensure_application(cid, jid, ACTOR)
    print("  ", zoho.push_candidate(aid, ACTOR))
    zcid = db.one("SELECT zoho_candidate_id FROM candidates WHERE id=?", (cid,))["zoho_candidate_id"]
    rec = (zoho._req("GET", f"/Candidates/{zcid}").get("data") or [{}])[0] if zcid else {}
    good &= ok(f"candidate {zcid} in Zoho: {rec.get('Full_Name') or rec.get('Last_Name')} <{rec.get('Email')}>") \
        if rec.get("Email") == MITRA_CAND[1] else fail("candidate not found in Zoho")
    atts = zoho._req("GET", f"/Candidates/{zcid}/Attachments") if zcid else {}
    n_att = len(atts.get("data", [])) if isinstance(atts, dict) else 0
    good &= ok(f"{n_att} attachment(s) (resume) on the Zoho candidate") if n_att else fail("no resume attachment in Zoho")
    linked = [str(c) for c, _ in zoho.associated_candidates(zjob)]
    good &= ok("linked to the job opening in Zoho") if zcid in linked else fail("not linked to the job opening")
    print("4. MITRA stage → Zoho status")
    wf.move_stage(aid, "shortlisted", ACTOR)
    zs = zoho.push_status(aid)
    rows = dict(zoho.associated_candidates(zjob))
    st = (rows.get(zcid) or {}).get("Candidate_Status") or "(Zoho did not report it here)"
    good &= ok(f"status sent to Zoho: {zs} · Zoho shows: {st}") if zs else fail("status was not sent")
    print("5. Zoho candidate → MITRA")
    found = zoho._search_candidate(ZOHO_CAND[1])
    if not found:
        first, last = ZOHO_CAND[0].split()
        data = zoho._req("POST", "/Candidates", json={"data": [{"First_Name": first, "Last_Name": last, "Email": ZOHO_CAND[1],
                                                                "Source": "Zoho live check"}]})
        found = str(data["data"][0]["details"]["id"])
    zoho._req("PUT", "/Candidates/actions/associate", json={"data": [{"ids": [found], "jobids": [zjob]}]})
    time.sleep(2)
    new = zoho.sync_job(db.one("SELECT * FROM jobs WHERE id=?", (jid,)), ACTOR)
    got = db.one("SELECT c.id, a.id aid, a.stage FROM candidates c JOIN applications a ON a.candidate_id=c.id WHERE c.email=?", (ZOHO_CAND[1],))
    good &= ok(f"imported into MITRA ({new} new) — stage {got['stage']}") if got else fail("Zoho candidate not imported")
    print("6. Zoho decision → MITRA")
    if got:
        zoho._req("PUT", "/Candidates/status", json={"data": [{"ids": [found], "jobids": [zjob], "Candidate_Status": "Rejected"}]})
        time.sleep(2)
        zoho.sync_job(db.one("SELECT * FROM jobs WHERE id=?", (jid,)), ACTOR)
        st = db.one("SELECT stage FROM applications WHERE id=?", (got["aid"],))["stage"]
        good &= ok("Rejected in Zoho → rejected in MITRA") if st == "rejected" else fail(
            f"MITRA stage is still {st} (Zoho may not report the status on this edition — see Settings → Zoho → Diagnostics)")
    print("\nRESULT:", "everything works both ways ✅" if good else "some checks failed ❌ (see above)")
    print("Remove the test records with:  scripts\\zoho_live_check.py --clean")
    return good


if __name__ == "__main__":
    init()
    clean() if "--clean" in sys.argv else run()
