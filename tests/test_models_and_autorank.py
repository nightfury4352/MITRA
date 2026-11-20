"""Model switching (request shape per model) + auto-rank toggle respected everywhere."""
import os, sys, json, types, time
sys.path.insert(0, os.getcwd())
from fastapi.testclient import TestClient
from app import db, claude_usage, ranking, zoho, models_catalog
zoho.start_poller = lambda: None
from app.main import app
NS = types.SimpleNamespace
sent = []
RESULT = {"overall_score": 80, "skills_score": 85, "experience_score": 80, "education_score": 70, "domain_score": 70,
          "recommendation": "good_match", "summary": "ok", "matched_skills": [], "missing_skills": [], "strengths": [],
          "concerns": [], "screening_questions": [], "candidate_facts": {"full_name": "", "email": "", "phone": "",
          "total_experience_years": -1, "current_title": "", "current_company": "", "location": "", "notice_period": "", "highest_education": ""}}
class FM:
    def __init__(self, beta): self.beta = beta
    def create(self, **kw):
        sent.append(dict(kw, _beta=self.beta))
        return NS(content=[NS(type="text", text=json.dumps(RESULT))], stop_reason="end_turn", model=kw["model"],
                  usage=NS(input_tokens=3400, output_tokens=1800, cache_read_input_tokens=0, cache_creation_input_tokens=0, server_tool_use=None), _request_id="r")
class FC:
    def __init__(self, **kw): self.messages = FM(False); self.beta = NS(messages=FM(True))
claude_usage.anthropic.Anthropic = FC

# fresh DB: default model is the cheapest
db.init_db()
print("default model:", db.get_setting("claude_model"), "| search model:", db.get_setting("claude_search_model"))
assert db.get_setting("claude_model") == "claude-haiku-5-5"

with TestClient(app) as c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='ADMIN'")["id"]))
    db.set_setting("anthropic_api_key", "sk-ant-test-KEY1")
    jid = db.insert("jobs", {"title": "QA", "min_exp": 2, "max_exp": 5, "jd_text": "Selenium"})
    def new_app():
        cid = db.insert("candidates", {"name": "Candidate Y", "resume_text": "z " * 100})
        return db.insert("applications", {"candidate_id": cid, "job_id": jid})

    for model in ["claude-haiku-5-5", "claude-haiku-4-5", "claude-sonnet-5-5", "claude-opus-5-5"]:
        r = c.post("/settings/model", data={"claude_model": model, "claude_search_model": "claude-sonnet-5-5"}, follow_redirects=False)
        assert "err=" not in r.headers["location"], r.headers["location"]
        sent.clear(); ranking.rank_application(new_app())
        k = sent[-1]
        row = db.one("SELECT model_requested, cost_usd, endpoint FROM api_calls ORDER BY id DESC")
        print(f"{model:<20} beta={k['_beta']!s:<5} fallbacks={'fallbacks' in k!s:<5} effort={'effort' in k['output_config']!s:<5} "
              f"logged={row['model_requested']} cost=${row['cost_usd']}")
        assert k["model"] == model and row["model_requested"] == model
        assert ("fallbacks" in k) == models_catalog.info(model)["fallbacks"]
        assert ("effort" in k["output_config"]) == models_catalog.info(model)["effort"]
    assert c.post("/settings/model", data={"claude_model": "gpt-4"}, follow_redirects=False).headers["location"].count("err=") == 1
    print("haiku 5.5 long-prompt price:", claude_usage.estimate_cost("claude-haiku-5-5", 150000, 1000, 0, 0, 0))

    # auto-rank OFF: new applicants are not queued, startup/key-save don't rank
    queued = []
    real_enqueue = ranking.enqueue
    ranking.enqueue = lambda ids: queued.extend(ids)
    r = c.post("/settings/auto-rank", data={"on": "0"}, follow_redirects=False); print("toggle off ->", r.headers["location"][:90])
    assert db.get_setting("auto_rank") == "0"
    cid = db.insert("candidates", {"name": "Late", "resume_text": "q " * 100})
    aid, _ = zoho.ensure_application(cid, jid, "test")
    assert ranking.rank_waiting() == 0 and not queued, "nothing ranks while off"
    db.set_setting("anthropic_api_key", "")
    c.post("/settings", data={"anthropic_api_key": "sk-ant-new-KEY2", "_anchor": "?tab=ai"})
    assert not queued, "saving a key must not rank while auto-rank is off"
    page = c.get(f"/jobs/{jid}").text; assert "Auto-ranking is switched off" in page
    # manual button still works while off
    c.post(f"/jobs/{jid}/rank", data={"scope": "unranked"}); assert aid in queued; queued.clear()
    # toggle ON ranks the waiting ones immediately
    r = c.post("/settings/auto-rank", data={"on": "1"}, follow_redirects=False); print("toggle on ->", r.headers["location"][:120])
    assert aid in queued and db.get_setting("auto_rank") == "1"
    queued.clear()
    cid2 = db.insert("candidates", {"name": "New", "resume_text": "w " * 100})
    aid2, _ = zoho.ensure_application(cid2, jid, "test"); assert aid2 in queued, "new resume auto-queued when on"
    ranking.enqueue = real_enqueue
    p = c.get("/settings?tab=ai").text
    assert "Ranking model" in p and "Auto-ranking" in p and 'class="switch on"' in p and "Claude Haiku 5.5" in p
print("ALL OK")
