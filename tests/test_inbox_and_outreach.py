"""Resume inbox folder + agent outreach step, end to end.

Throwaway database (MITRA_DB) in safe mode: made-up people (@example.com), emails only logged, ranking simulated.
"""
import os, shutil, sys, tempfile, time
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import agent, db, inbox, whatsapp

c = TestClient(app)
root = os.path.join(tempfile.gettempdir(), "mitra-test-inbox")
shutil.rmtree(root, ignore_errors=True)

RESUME = """PRIYA TESTCASE
Senior Python Developer | Pune
priya.testcase@example.com | +91 90000 11111

SUMMARY
Seven years building Python and FastAPI services, SQL, AWS. Led a team of four engineers.
"""

with c:
    hr = db.one("SELECT id FROM users WHERE role='HR'")["id"]
    c.cookies.set("uid", str(hr))
    # contact parsing
    n, e, p = inbox.parse_contact(RESUME)
    assert (n, e, p) == ("Priya Testcase", "priya.testcase@example.com", "+91 90000 11111"), (n, e, p)

    job = db.insert("jobs", {"title": "Python Developer: Backend/API", "location": "Pune", "must_have_skills": "Python",
                             "jd_text": "Python, FastAPI"})
    db.set_setting("auto_rank", "0")       # ranking is simulated below
    r = c.post("/inbox/settings", data={"inbox_folder": "relative\\path"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    r = c.post("/inbox/settings", data={"inbox_folder": root, "inbox_interval_seconds": "30"}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    jf = os.path.join(root, "Python Developer  Backend API #%d" % job)  # unsafe characters replaced
    folders = [d for d in os.listdir(root) if d.endswith(f"#{job}")]
    assert len(folders) == 1, os.listdir(root)
    jf = os.path.join(root, folders[0])
    assert ":" not in folders[0] and "/" not in folders[0]

    with open(os.path.join(jf, "priya.txt"), "w", encoding="utf-8") as f:
        f.write(RESUME)
    with open(os.path.join(jf, "copy-of-priya.txt"), "w", encoding="utf-8") as f:
        f.write(RESUME)
    with open(os.path.join(jf, "empty.txt"), "w", encoding="utf-8") as f:
        f.write("x")
    with open(os.path.join(jf, "notes.md"), "w", encoding="utf-8") as f:
        f.write("ignored: not a resume type")
    past = time.time() - 60
    for fn in os.listdir(jf):
        os.utime(os.path.join(jf, fn), (past, past))
    assert inbox.status()["waiting"] == 3
    r = c.post("/inbox/scan", follow_redirects=False)
    assert "1+imported" in r.headers["location"] or "1%20imported" in r.headers["location"], r.headers["location"]
    cand = db.one("SELECT * FROM candidates WHERE source=?", (inbox.SOURCE,))
    assert cand["name"] == "Priya Testcase" and cand["email"] == "priya.testcase@example.com" and cand["phone"]
    assert not os.path.abspath(cand["resume_file"]).startswith(os.path.abspath(os.path.join(os.getcwd(), "uploads")))
    assert sorted(os.listdir(os.path.join(jf, "_imported"))) == ["copy-of-priya.txt", "priya.txt"]
    assert any(f.endswith(".reason.txt") for f in os.listdir(os.path.join(jf, "_failed")))
    assert os.path.exists(os.path.join(jf, "notes.md"))
    assert inbox.scan_once() == {"imported": 0, "duplicate": 0, "failed": 0}
    aid = db.one("SELECT id FROM applications WHERE candidate_id=?", (cand["id"],))["id"]

    # a second, low-scoring made-up candidate and one without email
    low = db.insert("candidates", {"name": "Low Score", "email": "low@example.com", "resume_text": "x" * 80})
    low_aid = db.insert("applications", {"candidate_id": low, "job_id": job})
    nomail = db.insert("candidates", {"name": "No Mail", "resume_text": "x" * 80})
    nomail_aid = db.insert("applications", {"candidate_id": nomail, "job_id": job})
    for a, score in ((aid, 86), (low_aid, 40), (nomail_aid, 90)):
        db.update("applications", a, {"rank_status": "done", "ai_score": score, "stage": "ranked"})

    # outreach step is OFF by default
    assert db.get_setting("agent_auto_outreach") == "0" and db.get_setting("inbox_enabled") == "0"
    db.set_setting("agent_enabled", "1")
    for k, _ in agent.STEPS:
        db.set_setting(k, "0")
    prev = agent.run_once(dry_run=True)
    assert not [i for i in prev["items"] if i["kind"] == "outreach"]

    r = c.post("/agent/settings", data={"agent_auto_outreach": "1", "agent_outreach_whatsapp": "1",
                                        "agent_outreach_per_run": "5"}, follow_redirects=False)
    assert db.get_setting("agent_auto_outreach") == "1" and db.get_setting("agent_outreach_whatsapp") == "1"
    prev = agent.run_once(dry_run=True)
    kinds = [(i["entity_id"], i["status"]) for i in prev["items"] if i["kind"] == "outreach"]
    assert (aid, "done") in kinds and (nomail_aid, "waiting") in kinds and all(k[0] != low_aid for k in kinds), kinds
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid,))["stage"] == "ranked"  # dry run changed nothing

    res = agent.run_once()
    a = db.one("SELECT stage FROM applications WHERE id=?", (aid,))
    assert a["stage"] == "contacted", a
    em = db.query("SELECT * FROM emails WHERE application_id=?", (aid,))
    assert len(em) == 1 and em[0]["kind"] == "outreach" and em[0]["status"] == "logged" and em[0]["to_email"] == cand["email"]
    assert db.one("SELECT stage FROM applications WHERE id=?", (low_aid,))["stage"] == "ranked"
    conv = whatsapp.conversation(aid)
    assert conv and conv["consent"] == 1 and conv["phone"].endswith("9000011111"), conv
    agent.run_once()
    assert len(db.query("SELECT * FROM emails WHERE application_id=?", (aid,))) == 1, "never emails twice"
    r = c.get("/agent"); assert r.status_code == 200 and "Resume inbox folder" in r.text and "shortlist" in r.text
    print("inbox + outreach ok")

shutil.rmtree(root, ignore_errors=True)
print("ALL OK")
