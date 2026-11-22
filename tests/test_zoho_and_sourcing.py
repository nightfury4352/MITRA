"""Tests for Zoho wizard/sync (mocked Zoho API) and online sourcing (mocked Claude)."""
import os, sys, time, types
sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient
from app.main import app
from app import db, zoho, sourcing, ranking, claude_usage

c = TestClient(app)
with c:
    admin = db.one("SELECT id FROM users WHERE role='ADMIN'")["id"]
    c.cookies.set("uid", str(admin))
    for p in ["/", "/jobs", "/find", "/setup/zoho", "/settings?tab=ai", "/settings?tab=zoho", "/settings?tab=linkedin",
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

    # --- sourcing with mocked Claude
    db.set_setting("anthropic_api_key", "sk-test")
    Block = types.SimpleNamespace
    class FakeMessages:
        n = 0
        def create(self, **kw):
            FakeMessages.n += 1
            assert kw["tools"][0]["type"] == "web_search_20260209"
            if FakeMessages.n == 1:
                return Block(stop_reason="pause_turn", content=[Block(type="web_search_tool_result", content=[Block(url="https://github.com/ravidev", title="ravidev")])])
            return Block(stop_reason="end_turn", content=[Block(type="text", text="1. Ravi Dev - https://github.com/ravidev - Java/Spring in Pune")])
    claude_usage.anthropic.Anthropic = lambda **kw: Block(messages=FakeMessages())
    ranking._call = lambda system, content, schema, **k: {"leads": [
        {"name": "Ravi Dev", "headline": "Java Engineer", "location": "Pune", "profile_url": "https://github.com/ravidev/", "source_site": "GitHub",
         "summary": "Spring Boot microservices.", "skills": ["Java", "Spring"], "estimated_experience_years": 5, "match_score": 81, "match_reasons": "Java+Spring, Pune"},
        {"name": "Ghost", "headline": "x", "location": "", "profile_url": "https://example.com/ghost", "source_site": "web",
         "summary": "s", "skills": [], "estimated_experience_years": -1, "match_score": 40, "match_reasons": "r"}]} if "leads" in schema["properties"] else {}
    r = c.post(f"/jobs/{job['id']}/source", data={"instructions": "Pune", "max_results": 10}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    for _ in range(50):
        srch = db.one("SELECT * FROM source_searches ORDER BY id DESC")
        if srch["status"] != "running": break
        time.sleep(0.1)
    print("search:", srch["status"], srch["error"], srch["result_count"], "pause_turn resumed:", FakeMessages.n == 2)
    leads = db.query("SELECT name, link_verified, est_experience FROM sourced_leads")
    print("leads:", leads)
    r = c.get(f"/jobs/{job['id']}?tab=online"); assert r.status_code == 200 and "Ravi Dev" in r.text
    lid = db.one("SELECT id FROM sourced_leads WHERE name='Ravi Dev'")["id"]
    r = c.post(f"/leads/{lid}/add", follow_redirects=False); print("add lead ->", r.headers["location"][:120])
    r = c.post(f"/leads/{lid}/add", follow_redirects=False)  # idempotent
    print("lead apps:", db.one("SELECT COUNT(*) n FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE c.name='Ravi Dev'")["n"])
    r = c.get("/find"); assert "Recent searches" in r.text

    # --- Ollama web search engine (search faked; the real API is blocked in safe mode)
    db.set_setting("search_engine", "ollama")
    ok, why = sourcing.ready(); assert not ok and "Ollama API key" in why, why
    r = c.post(f"/jobs/{job['id']}/source", data={"max_results": 10}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    db.set_setting("ollama_api_key", "test-key")
    try:
        sourcing.ollama_web_search("x"); raise AssertionError("real search must be blocked in safe mode")
    except RuntimeError as e:
        assert "safe mode" in str(e)
    queries = []
    def fake_search(q, n):
        queries.append(q)
        return [{"title": "Asha P - Java Developer - Pune", "url": "https://www.linkedin.com/in/asha-p", "content": "Java, Spring Boot, 6 yrs"},
                {"title": "Java jobs in Pune", "url": "https://jobs.example.com/java", "content": "50 openings"}]
    sourcing.set_search_fn(fake_search)
    seen_content = []
    def fake_call(system, content, schema, **k):
        seen_content.append(content)
        assert "result_no" in schema["properties"]["leads"]["items"]["properties"]
        return {"leads": [
            {"result_no": 1, "name": "Asha P", "headline": "Java Developer", "location": "Pune", "summary": "Spring Boot.",
             "skills": ["Java"], "estimated_experience_years": 6, "match_score": 140, "match_reasons": "Java, Pune"},
            {"result_no": 99, "name": "Invented", "headline": "x", "location": "", "summary": "s", "skills": [],
             "estimated_experience_years": -1, "match_score": 50, "match_reasons": "r"}]}
    ranking._call = fake_call
    r = c.post(f"/jobs/{job['id']}/source", data={"instructions": "fintech", "max_results": 10}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    for _ in range(50):
        srch = db.one("SELECT * FROM source_searches ORDER BY id DESC")
        if srch["status"] != "running": break
        time.sleep(0.1)
    assert srch["status"] == "done", srch
    assert queries and any(job["title"] in q for q in queries), queries
    assert not any(n in q for q in queries for n in ("Ravi", "Meena")), "search words must never hold candidate data"
    assert len(seen_content) == 1 and "jobs.example.com" in seen_content[0]  # duplicates removed, one batch
    asha = db.one("SELECT * FROM sourced_leads WHERE name='Asha P'")
    assert asha and asha["profile_url"] == "https://www.linkedin.com/in/asha-p" and asha["link_verified"] == 1
    assert asha["source_site"] == "linkedin.com" and asha["match_score"] == 100
    assert not db.one("SELECT 1 FROM sourced_leads WHERE name='Invented'"), "a lead must point at a real result"
    r = c.get(f"/jobs/{job['id']}?tab=online"); assert "Ollama web search" in r.text and "Asha P" in r.text
    r = c.post("/settings/test/ollama_search", follow_redirects=False)
    assert "Ollama+web+search+works" in r.headers["location"] or "Ollama%20web%20search%20works" in r.headers["location"], r.headers["location"]
    r = c.get("/settings?tab=ai"); assert 'id="search"' in r.text and "Ollama API key" in r.text
    print("ollama search ok:", srch["result_count"], "lead(s);", len(queries), "queries")
    print("ALL OK")

