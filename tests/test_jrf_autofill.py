"""JRF draft auto-fill: from the job post (and who raised it), defaults, and Claude (simulated) for the rest; a JD pasted
into a skills box moves to the JD; job edits flow into a draft JRF; Raise with no JD uses the job's JD / writes one.
Throwaway database, safe mode, Claude simulated, nothing sent."""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, db, ranking, zoho, workflow as wf
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

calls = []


def fake_call(system, content, schema, **kw):
    calls.append(kw.get("purpose"))
    if kw.get("purpose") == "jd_draft":
        return {"jd": "TEST written JD for the role."}
    return {"department": "SCM", "must_have_skills": "Oracle Fusion SCM, Procurement, Inventory",
            "nice_to_have_skills": "OTBI, OIC", "min_exp": 7, "max_exp": 10, "role": "Oracle SCM Functional Consultant",
            "team": "Oracle Practice", "employment_type": "Permanent", "niche": "Niche"}


LONG = "SCM Functional Consultant. 7+ years in Oracle SCM implementation and support. " * 8

c = TestClient(app)
with c:
    hr = db.one("SELECT * FROM users WHERE role='HR'")
    c.cookies.set("uid", str(hr["id"]))
    # no Claude key: job details + defaults only; JD pasted into nice-to-have moves to the JD
    r = c.post("/jobs", data={"title": "TEST SCM Consultant", "location": "Bengaluru", "role_type": "ONSITE",
                              "min_exp": "6", "max_exp": "6", "nice_to_have_skills": LONG}, follow_redirects=False)
    jid = int(r.headers["location"].split("/jobs/")[1].split("?")[0])
    rid = db.one("SELECT requisition_id FROM jobs WHERE id=?", (jid,))["requisition_id"]
    q = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    assert q["requestor"] == hr["name"] and q["role"] == "TEST SCM Consultant" and q["new_or_replacement"] == "New"
    assert q["location"] == "Bengaluru" and q["min_exp"] == 6
    assert not q["must_have_skills"] and not q["nice_to_have_skills"], "a pasted JD is not a skills list"
    assert not calls, "no Claude call without a key"

    # job edited (JD added) → the draft JRF follows
    c.post(f"/jobs/{jid}/edit", data={"title": "TEST SCM Consultant", "location": "Bengaluru", "role_type": "ONSITE",
                                      "min_exp": "6", "max_exp": "8", "jd_text": "Job JD from the job post",
                                      "nice_to_have_skills": LONG})
    q = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    assert q["jd_text"] == "Job JD from the job post" and q["max_exp"] == 8

    # with Claude (Haiku setting): the button fills the empty fields from the JD; filled fields are left alone
    db.set_setting("anthropic_api_key", "sk-test-not-real"); db.set_setting("claude_model", "claude-haiku-5-5")
    seen_models = []
    def spy(system, content, schema, **kw):
        seen_models.append(kw.get("model"))
        return fake_call(system, content, schema, **kw)
    ranking._call = spy
    r = c.post(f"/requisitions/{rid}/autofill", follow_redirects=False)
    assert "Filled" in r.headers["location"] or "Filled".lower() in r.headers["location"].lower(), r.headers["location"]
    q = db.one("SELECT * FROM requisitions WHERE id=?", (rid,))
    assert q["must_have_skills"] == "Oracle Fusion SCM, Procurement, Inventory" and q["nice_to_have_skills"] == "OTBI, OIC"
    assert q["employment_type"] == "Permanent" and q["niche"] == "Niche" and q["team"] == "Oracle Practice"
    assert q["role"] == "TEST SCM Consultant", "already filled → kept"
    assert q["min_exp"] == 6 and q["max_exp"] == 8, "experience already given → kept"
    assert not q["po_number"] and not q["pay_band"] and not q["contract_name"], "never invented"
    assert seen_models and all(m == "claude-haiku-5-5" for m in seen_models)
    assert "Fill empty fields from the job details" in c.get(f"/requisitions/{rid}").text

    # Raise with an empty JD → Claude writes one instead of refusing
    rid2 = db.insert("requisitions", {"title": "TEST No JD", "status": "submitted", "mpp_code": "M-9", "role_type": "MIT"})
    r = c.post(f"/requisitions/{rid2}/jrf", data={"title": "TEST No JD", "role_type": "MIT", "mpp_code": "M-9",
                                                  "jd_text": "", "action": "submit"}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    q2 = db.one("SELECT * FROM requisitions WHERE id=?", (rid2,))
    assert q2["status"] == "jrf_pending" and q2["jd_text"] == "TEST written JD for the role." and wf.chain("jrf", rid2)
print("JRF auto-fill OK")
