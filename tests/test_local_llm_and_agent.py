"""Local LLM engine + HOD email reading + MITRA Agent, end to end.

Runs on a throwaway database (MITRA_DB) in safe mode (MITRA_SAFE_MODE=1): Ollama is simulated, every person is
made up (@example.com), and no email or flow message can leave the laptop.
"""
import json, os, sys, types
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import agent, db, documents, local_llm, ranking, workflow as wf

c = TestClient(app)
assert not os.path.abspath(db.UPLOAD_DIR).startswith(os.path.abspath(os.path.join(os.getcwd(), "uploads"))), \
    "tests must never write into the real uploads folder"

# ---------------- simulated Ollama
calls = []
RANK = {"overall_score": 78, "skills_score": 140, "experience_score": 70, "education_score": 60, "domain_score": 65,
        "recommendation": "good_match", "summary": "Solid Python background.", "matched_skills": ["Python"],
        "missing_skills": ["AWS"], "strengths": ["APIs"], "concerns": [], "screening_questions": ["Tell me about FastAPI"],
        "candidate_facts": {"full_name": "Test Person", "email": "test.person@example.com", "phone": "", "total_experience_years": 5,
                            "current_title": "Developer", "current_company": "ExampleCo", "location": "Pune",
                            "notice_period": "", "highest_education": "B.E."}}
REQ = {"title": "Data Engineer", "department": "Analytics", "location": "Pune", "min_exp": 3, "max_exp": 6, "headcount": 2,
       "must_have_skills": "Python, SQL, Spark", "nice_to_have_skills": "Airflow", "justification": "New data platform.",
       "mpp_code": "MPP-9999-INVENTED", "role_type": "ONSITE", "budget_min": "10 LPA", "budget_max": "16 LPA"}


def fake_post(url, json=None, timeout=None):
    calls.append(json)
    system = json["messages"][0]["content"]
    if "Head of Department" in system:
        out = REQ
    elif "screening resumes" in system:
        out = RANK
    elif "LinkedIn" in system:
        out = {"post": "We're hiring a Data Engineer!"}
    elif "job description" in system:
        out = {"jd": "About the role ..."}
    else:
        out = {"ok": "ok"}
    return types.SimpleNamespace(status_code=200, text="", raise_for_status=lambda: None,
                                 json=lambda: {"message": {"content": __import__("json").dumps(out)},
                                               "prompt_eval_count": 900, "eval_count": 300})


def fake_get(url, timeout=None):
    data = {"version": "test"} if url.endswith("/api/version") else {"models": [{"name": "qwen3:4b"}]}
    return types.SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: data)


local_llm.httpx.post = fake_post
local_llm.httpx.get = fake_get

with c:
    users = {u["role"]: u["id"] for u in db.query("SELECT * FROM users")}
    def as_(role): c.cookies.set("uid", str(users[role]))

    # Safe-mode guard: even with SMTP configured, nothing is actually sent.
    db.set_setting("smtp_host", "smtp.example.com"); db.set_setting("smtp_from", "hr@example.com")

    # ---------------- engine switch
    assert db.get_setting("agent_enabled") == "0", "agent must be OFF by default"
    assert ranking.engine() == "claude"
    as_("HR")
    r = c.post("/settings/engine", data=dict(ranking_engine="local", local_llm_model="qwen3:4b", local_llm_workers="1"), follow_redirects=False)
    assert r.status_code == 303 and "err=" not in r.headers["location"], r.headers["location"]
    assert ranking.engine() == "local" and ranking.configured()
    assert "Local LLM" in c.get("/settings?tab=ai").text
    r = c.post("/settings/test/local", follow_redirects=False); assert "works" in r.headers["location"], r.headers["location"]
    as_("FINANCE"); assert c.post("/settings/engine", data=dict(ranking_engine="claude")).status_code == 403

    # ---------------- ranking with the local engine (made-up resume)
    job_id = db.insert("jobs", {"title": "Python Dev", "must_have_skills": "Python", "jd_text": "Build APIs"})
    cand = db.insert("candidates", {"name": "Test Person", "email": "test.person@example.com", "source": "Manual upload",
                                    "resume_text": "Test Person — Python developer, 5 years, FastAPI, SQL. " * 20})
    aid = db.insert("applications", {"candidate_id": cand, "job_id": job_id})
    ranking.rank_application(aid)
    a = db.one("SELECT * FROM applications WHERE id=?", (aid,))
    assert a["rank_status"] == "done", a["rank_error"]
    res = json.loads(a["ai_result_json"])
    assert res["skills_score"] == 100, "out-of-range scores are clamped"
    assert res["ranked_by"].startswith("Local LLM"), res["ranked_by"]
    assert calls[-1]["format"]["required"], "structured output schema is sent to Ollama"
    assert db.one("SELECT COUNT(*) n FROM local_llm_calls WHERE purpose='ranking' AND status='ok'")["n"] == 1
    assert db.one("SELECT COUNT(*) n FROM api_calls")["n"] == 0, "no Claude call when the local engine is selected"

    # Ollama down → clear error, re-queued automatically later
    def down(*a, **k): raise local_llm.httpx.ConnectError("refused")
    local_llm.httpx.post = down
    ranking.rank_application(aid)
    assert "Ollama" in db.one("SELECT rank_error FROM applications WHERE id=?", (aid,))["rank_error"]
    local_llm.httpx.post = fake_post

    # ---------------- HOD email → requisition (MPP code guard)
    as_("HR")
    email = ("Subject: Opening - Data Engineer\nHi HR, please open 2 Data Engineer positions in Analytics, Pune. "
             "3-6 years, Python, SQL, Spark. MPP Code: MPP-2026-AN-017. Budget 10-16 LPA, onsite.\nThanks, HOD")
    r = c.post("/requisitions/from-email", data=dict(email_text=email), follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    rid = int(r.headers["location"].split("/")[2].split("?")[0])
    req = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    assert req["mpp_code"] == "MPP-2026-AN-017", ("invented code must be ignored", req["mpp_code"])
    assert req["status"] == "submitted" and req["title"] == "Data Engineer" and req["headcount"] == 2
    assert "Original HOD email" in c.get(f"/requisitions/{rid}").text

    # ---------------- agent OFF: the background loop does nothing; preview changes nothing
    r = c.post("/agent/preview"); assert r.status_code == 200 and "Would raise the JRF" in r.text
    assert db.one("SELECT status FROM requisitions WHERE id=?", (rid,))["status"] == "submitted", "preview must not act"
    assert db.one("SELECT COUNT(*) n FROM agent_actions")["n"] == 0
    assert "err=" in c.post("/agent/run", follow_redirects=False).headers["location"], "run needs the agent ON"
    as_("RECRUITER"); assert c.post("/agent/switch", data=dict(on="1")).status_code == 403
    as_("HR"); c.post("/agent/switch", data=dict(on="1"), follow_redirects=False)
    assert agent.enabled()

    # ---------------- 1-2: agent raises the JRF
    agent.run_once()
    assert db.one("SELECT status FROM requisitions WHERE id=?", (rid,))["status"] == "jrf_pending"
    assert wf.chain_status("jrf", rid) == "pending"
    agent.run_once()  # nothing new; never approves by itself
    assert wf.chain_status("jrf", rid) == "pending"
    for role in ("HR", "FINANCE", "CEO"):
        wf.decide(wf.pending_for_role(role)[0]["id"], "approve", "", role, role)
    job = db.one("SELECT * FROM jobs WHERE requisition_id=?", (rid,))

    # ---------------- 4: start working — LinkedIn post drafted and sent for HR review
    agent.run_once()
    job = db.one("SELECT * FROM jobs WHERE id=?", (job["id"],))
    assert job["posting_status"] == "review_pending" and "hiring" in job["linkedin_post_text"]

    # ---------------- reminders (old pending approval)
    ap = db.one("SELECT * FROM approvals WHERE entity_type='job_post' AND status='pending'")
    db.update("approvals", ap["id"], {"pending_since": "2020-01-01 09:00:00"})
    agent.run_once()
    assert db.one("SELECT reminders FROM approvals WHERE id=?", (ap["id"],))["reminders"] == 1
    agent.run_once()
    assert db.one("SELECT reminders FROM approvals WHERE id=?", (ap["id"],))["reminders"] == 1, "not again within the window"
    assert db.one("SELECT status FROM approvals WHERE id=?", (ap["id"],))["status"] == "pending", "agent never approves"

    # ---------------- 5: selected → HR discussion + document request (made-up candidate)
    cand2 = db.insert("candidates", {"name": "Riya Example", "email": "riya@example.com", "resume_text": "x" * 80})
    aid2 = db.insert("applications", {"candidate_id": cand2, "job_id": job["id"], "stage": "interview_3", "expected_ctc": "15 LPA"})
    for rnd in (1, 2, 3):
        db.insert("interviews", {"application_id": aid2, "round": rnd, "result": "passed", "rating": 4})
    agent.run_once()
    a2 = db.one("SELECT * FROM applications WHERE id=?", (aid2,))
    assert a2["stage"] == "hr_discussion" and a2["docs_requested_at"], a2
    docs = documents.for_app(aid2)
    assert len(docs) == len(documents.checklist()) == 8
    mail = db.one("SELECT * FROM emails WHERE application_id=? AND kind='document_request'", (aid2,))
    assert mail and mail["status"] == "logged", "safe mode: logged, never sent"
    assert "PAN card" in mail["body"] and "riya@example.com" == mail["to_email"]

    # overdue → one reminder
    db.update("applications", aid2, {"docs_due": "2020-01-01", "docs_requested_at": "2020-01-01 09:00:00"})
    agent.run_once()
    assert db.one("SELECT docs_reminders FROM applications WHERE id=?", (aid2,))["docs_reminders"] == 1

    # ---------------- 6: upload → pre-check; agent waits for HR to verify (never verifies itself)
    as_("RECRUITER")
    for d in docs:
        c.post(f"/documents/{d['id']}/upload", files={"file": ("doc.txt", b"Riya Example " * 300, "text/plain")})
    assert "name appears" in documents.for_app(aid2)[0]["check_notes"]
    agent.run_once()
    assert all(d["status"] == "received" for d in documents.for_app(aid2)), "agent must not verify documents"
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid2,))["stage"] == "hr_discussion"
    as_("HR")
    for d in documents.for_app(aid2):
        c.post(f"/documents/{d['id']}/decide", data=dict(decision="verified"))

    # ---------------- 7: RFA waits for the agreed CTC, then the agent raises it
    agent.run_once()
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid2,))["stage"] == "hr_discussion"
    assert db.one("SELECT COUNT(*) n FROM agent_actions WHERE kind='rfa' AND status='waiting'")["n"] == 1
    c.post(f"/applications/{aid2}/hr-discussion/save", data=dict(hr_discussion_notes="Agreed terms", hr_ctc="15 LPA", hr_joining_date="2027-01-04"))
    agent.run_once()
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid2,))["stage"] == "rfa"
    rfa = db.one("SELECT * FROM rfas WHERE application_id=?", (aid2,))
    assert rfa["proposed_ctc"] == "15 LPA" and "documents verified" in rfa["justification"]

    # ---------------- 8-9: RFA approvals by people → agent releases the offer
    agent.run_once()
    assert not db.one("SELECT 1 FROM offers WHERE application_id=?", (aid2,)), "no offer before approvals"
    for role in ("HR", "FINANCE", "CEO"):
        wf.decide(db.one("SELECT id FROM approvals WHERE entity_type='rfa' AND entity_id=? AND status='pending'", (aid2,))["id"],
                  "approve", "", role, role)
    agent.run_once()
    offer = db.one("SELECT * FROM offers WHERE application_id=?", (aid2,))
    assert offer and offer["ctc"] == "15 LPA" and offer["joining_date"] == "2027-01-04"
    assert db.one("SELECT stage FROM applications WHERE id=?", (aid2,))["stage"] == "offer"
    om = db.one("SELECT status FROM emails WHERE application_id=? AND kind='offer'", (aid2,))
    assert om and om["status"] == "logged"
    assert db.one("SELECT COUNT(*) n FROM emails WHERE status='sent'")["n"] == 0, "safe mode: nothing was sent"

    # ---------------- pages render
    for p in ["/agent", "/", "/tracker", f"/applications/{aid2}", "/approvals", "/settings?tab=ai", "/requisitions/new"]:
        assert c.get(p).status_code == 200, p
    r = c.post("/agent/settings", data={"agent_auto_jrf": "1", "agent_interval_minutes": "10",
                                        "document_checklist": "PAN card\nPhoto"}, follow_redirects=False)
    assert db.get_setting("agent_auto_offer") == "0" and db.get_setting("agent_interval_minutes") == "10"
    assert documents.checklist() == ["PAN card", "Photo"]
    c.post("/agent/switch", data=dict(on="0"))
    assert not agent.enabled()
print("local LLM + agent checks passed")
