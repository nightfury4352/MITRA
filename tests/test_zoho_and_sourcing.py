"""Tests for Zoho wizard/sync (mocked Zoho API) and checks that "Find online" is gone."""
import os, sys, time, types
sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient
from app.main import app
from app import db, zoho, ranking, claude_usage

c = TestClient(app)
with c:
    admin = db.one("SELECT id FROM users WHERE role='ADMIN'")["id"]
    c.cookies.set("uid", str(admin))
    for p in ["/", "/jobs", "/setup/zoho", "/settings?tab=ai", "/settings?tab=zoho", "/settings?tab=linkedin",
              "/settings?tab=email", "/settings?tab=advanced", "/settings?tab=log"]:
        r = c.get(p); assert r.status_code == 200, (p, r.status_code, r.text[:2000])
    print("pages ok")

    # --- wizard step 1 -> 2
    r = c.post("/setup/zoho/credentials", data={"zoho_dc": "in", "zoho_client_id": "1000.ABC", "zoho_client_secret": "sec"}, follow_redirects=False)
    assert r.status_code == 303
    assert "Connect to Zoho" in c.get("/setup/zoho").text
    r = c.get("/zoho/connect", follow_redirects=False)
    loc = r.headers["location"]; print("auth url:", loc[:160])
    assert loc.startswith("https://accounts.zoho.in/oauth/v2/auth") and "access_type=offline" in loc
    state = r.cookies.get("zoho_state") or c.cookies.get("zoho_state")

    # --- callback with mocked token exchange + mocked Zoho API
    calls = []
    def fake_post(url, params=None, timeout=None):
        calls.append(url)
        return types.SimpleNamespace(json=lambda: {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600})
    zoho.httpx.post = fake_post
    JOBS = {"data": [{"id": "5001", "Posting_Title": "Java Developer", "Job_Description": "<p>Java, Spring</p>",
                      "Work_Experience": "3-6 years", "City": "Pune", "Required_Skills": "Java, Spring"}], "info": {"more_records": False}}
    ASSOC = {"data": [{"id": "9001", "First_Name": "Ravi", "Last_Name": "K", "Email": "ravi@x.com"},
                      {"id": "9002", "Full_Name": "Meena S"}], "info": {"more_records": False}}
    class Resp:
        def __init__(self, content): self.content = content
    def fake_req(method, path, **kw):
        if path == "/Job_Openings": return JOBS
        if path.endswith("/associate"): return ASSOC
        if path.endswith("/Attachments"): return {"data": [{"id": "a1", "File_Name": "cv.txt", "Category": {"name": "Resume"}}]}
        if "/Attachments/" in path: return Resp(b"Ravi K - Java developer 5 years Spring Boot microservices AWS Pune. Notice 30 days." * 2)
        if path.startswith("/Candidates/"): return {"data": [{"id": path.split("/")[2], "Full_Name": "Meena S", "Email": "m@x.com"}]}
        raise RuntimeError("unexpected " + path)
    zoho._req = fake_req
    r = c.get(f"/zoho/callback?code=CODE&state={state}&accounts-server=https%3A%2F%2Faccounts.zoho.in", follow_redirects=False)
    print("callback ->", r.headers["location"][:140])
    assert "err=" not in r.headers["location"] and zoho.configured()
    assert db.get_setting("zoho_poll_minutes") == "2"
    # manual sync now
    r = c.post("/setup/zoho/sync-now", follow_redirects=False); print("sync ->", r.headers["location"][:140])
    job = db.one("SELECT * FROM jobs WHERE zoho_job_id='5001'"); assert job, "job imported"
    apps = db.query("SELECT a.*, c.name, c.resume_text FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE job_id=?", (job["id"],))
    print("imported applicants:", [(a["name"], len(a["resume_text"] or "")) for a in apps])
    assert len(apps) == 2
    # second sync is idempotent
    assert zoho.sync_all("test") == 0
    # fallback path: associate fails -> Applications module
    def fake_req2(method, path, **kw):
        if path.endswith("/associate"): raise RuntimeError("404")
        if path == "/Applications": return {"data": [{"id": "x", "$Job_Opening_Id": None, "Job_Opening_Name": {"id": "5001", "name": "Java"},
                                                      "Candidate_Name": {"id": "9003", "name": "New P"}}], "info": {}}
        return fake_req(method, path, **kw)
    zoho._req = fake_req2
    print("fallback assoc:", zoho.associated_candidates("5001"))
    r = c.get("/setup/zoho"); assert "Connected to Zoho" in r.text or "Connected" in r.text
    for p in [f"/jobs/{job['id']}", f"/jobs/{job['id']}?tab=online", "/"]:
        r = c.get(p); assert r.status_code == 200, (p, r.text[:2000])
    # quick shortlist button
    r = c.post(f"/jobs/{job['id']}/bulk", data={"quick": f"shortlisted:{apps[0]['id']}"}, follow_redirects=False)
    assert db.one("SELECT stage FROM applications WHERE id=?", (apps[0]["id"],))["stage"] == "shortlisted"
    print("quick shortlist ok")

    # --- "Find online" was removed: no menu link, no job tab, no settings card, no routes
    assert c.get("/find").status_code == 404
    assert c.post(f"/jobs/{job['id']}/source", data={"max_results": 10}).status_code in (404, 405)
    assert c.post("/leads/1/add").status_code in (404, 405)
    page = c.get(f"/jobs/{job['id']}").text
    assert "Find online" not in page and "tab=online" not in page and 'href="/find"' not in page
    r = c.get("/settings?tab=ai"); assert 'id="search"' not in r.text and "Ollama API key" not in r.text
    import importlib.util; assert importlib.util.find_spec("app.sourcing") is None
    print("find online removed ok")
    print("ALL OK")

