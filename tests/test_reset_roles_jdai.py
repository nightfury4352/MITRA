"""Owner's list of 29 Nov 2026 (later):
- Create with AI fills title, department, location (Bangalore by default), experience and more JRF fields
- full reset script: clears data and users, adds the owner's users with roles / extra roles / approver heads
- Admin edits each person's role, extra roles and rights; extra roles open those actions
- compact approvals page

Throwaway database (MITRA_DB) in safe mode; Claude is simulated; nothing is sent anywhere."""
import os, subprocess, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"

# ---------------- the reset script on this throwaway database (with something in it first)
from fastapi.testclient import TestClient
from app import agent, access, auth, db, insights, ranking, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app

with TestClient(app) as c0:
    db.insert("jobs", {"title": "TEST old job", "status": "open"})
r = subprocess.run([sys.executable, os.path.join("scripts", "reset_and_seed_users.py")], capture_output=True, text=True)
assert "--yes" in r.stdout
r = subprocess.run([sys.executable, os.path.join("scripts", "reset_and_seed_users.py"), "--yes"], capture_output=True, text=True,
                   env=dict(os.environ, LOCALAPPDATA=os.path.dirname(os.environ["MITRA_DB"]),
                            MITRA_USERS_FILE=os.path.join("scripts", "users.example.json")))
assert r.returncode == 0, r.stderr
assert db.one("SELECT COUNT(*) n FROM jobs")["n"] == 0
names = {u["username"]: u for u in db.query("SELECT * FROM users")}
assert set(names) == {"admin", "hrhead", "finance", "ceo", "recruiter1", "hod", "recruiter2", "hrexec", "panel"}, set(names)
assert names["finance"]["role"] == "FINANCE" and not names["finance"]["extra_roles"]
assert db.get_setting("approver_head_HR") == "hr.head@example.com" and db.get_setting("approver_head_CEO") == "ceo@example.com"
assert auth.authenticate("recruiter1", "recruiter1") and auth.authenticate("admin", "admin")
assert db.one("SELECT 1 FROM vendor_accounts WHERE username='vendor'")

with TestClient(app) as c:
    def as_(username):
        c.cookies.clear()
        c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE username=?", (username,))["id"]))
    # ---------------- only HR raises JRFs (owner, 29 Nov 2026): Finance / CEO / HOD can't; HR head and a recruiter with an HR extra role can
    for who in ("finance", "ceo", "hod"):
        as_(who)
        assert "raise_requisition" not in access.permissions(db.one("SELECT * FROM users WHERE username=?", (who,)))
        assert c.post("/requisitions", data={"title": "X"}, follow_redirects=False).status_code == 403, who
        assert c.get("/requisitions/new").status_code == 403 and "+ New requisition" not in c.get("/requisitions").text
    as_("recruiter1")
    assert c.get("/requisitions/new").status_code == 200
    as_("hrhead")
    r = c.post("/requisitions", data={"title": "TEST Data Engineer", "department": "Data", "min_exp": "3", "max_exp": "6",
                                      "headcount": "1", "location": "Bangalore"}, follow_redirects=False)
    assert r.status_code == 303 and db.one("SELECT 1 FROM requisitions WHERE title='TEST Data Engineer'"), r.text[:300]
    # approvals reach the named heads: HR level → the HR head; Finance → finance head, CEO → CEO
    rid = db.one("SELECT id FROM requisitions WHERE title='TEST Data Engineer'")["id"]
    db.update("requisitions", rid, {"status": "jrf_pending"})
    wf.start_chain("jrf", rid, "test")
    assert [a["entity_id"] for a in wf.pending_for_user(db.one("SELECT * FROM users WHERE username='hrhead'"))] == [rid]
    assert not wf.pending_for_user(db.one("SELECT * FROM users WHERE username='hrexec'")), "HR who is not the head: nothing"
    as_("hrhead")
    page = c.get("/approvals").text
    assert 'class="arow"' in page and "TEST Data Engineer" in page and "acard" not in page

    # ---------------- Admin edits a person's role, extra roles and rights
    as_("admin")
    rahul = db.one("SELECT * FROM users WHERE username='recruiter2'")
    page = c.get(f"/settings/users/{rahul['id']}/edit").text
    assert "Also acts as" in page and "What they can do" in page
    perms = sorted(access.role_defaults({"RECRUITER", "HR"}) - {"see_ctc"}) + ["publish_job"]
    r = c.post(f"/settings/users/{rahul['id']}/edit", data={"name": "Recruiter Two", "email": "recruiter.two@example.com",
               "role": "RECRUITER", "active": "1", "extra_roles": ["HR"], "perm": perms}, follow_redirects=False)
    assert "msg=" in r.headers["location"], r.headers
    rahul = db.one("SELECT * FROM users WHERE username='recruiter2'")
    p = access.permissions(rahul)
    assert rahul["extra_roles"] == "HR" and "publish_job" in p and "see_ctc" not in p and "raise_requisition" in p
    assert "✏️ Edit" in c.get("/settings?tab=users").text
    me = db.one("SELECT id FROM users WHERE username='admin'")["id"]
    r = c.post(f"/settings/users/{me}/edit", data={"name": "Admin", "role": "HR", "active": "1"}, follow_redirects=False)
    assert "err=" in r.headers["location"], "can't drop your own Admin role"
    as_("hrexec")
    assert c.get(f"/settings/users/{me}/edit").status_code == 403

    # ---------------- Create with AI fills the other fields (Claude simulated)
    db.set_setting("anthropic_api_key", "sk-test-not-real")
    seen = {}
    def fake_call(system, content, schema, **kw):
        seen["schema"] = schema; seen["system"] = system
        return {"jd": "About the role ...", "must_have_skills": "Java, Spring", "nice_to_have_skills": "Kafka",
                "title": "Java Backend Developer", "department": "Technology", "location": "", "min_exp": 4, "max_exp": 8,
                "employment_type": "Permanent", "role": "Backend Developer", "team": "Payments", "niche": "Non Niche",
                "headcount": 2, "justification": "New payments project."}
    ranking._call = fake_call
    as_("hrhead")
    r = c.post("/jd/ai", data={"jd_brief": "Java backend developer for the payments team, 4-8 years, two people."})
    out = r.json()
    f = out["fields"]
    assert f["title"] == "Java Backend Developer" and f["department"] == "Technology" and f["location"] == "Bangalore"
    assert f["min_exp"] == 4 and f["max_exp"] == 8 and f["headcount"] == 2 and f["employment_type"] == "Permanent"
    assert "Bangalore" in seen["system"] and "location" in seen["schema"]["properties"]
    page = c.get("/requisitions/new").text
    assert 'name="location" value="Bangalore"' in page and "Filled from the AI job description" in page

print("OK reset / roles / AI fields / compact approvals")
