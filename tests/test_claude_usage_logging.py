"""Usage logging: every attempt recorded (success, retry, auth error, refusal, web search loop, interrupted)."""
import os, sys, json, time, types
sys.path.insert(0, os.getcwd())
import httpx, anthropic
from fastapi.testclient import TestClient
from app import db, claude_usage, ranking, sourcing, zoho
zoho.start_poller = lambda: None
from app.main import app

NS = types.SimpleNamespace
RESULT = {"overall_score": 80, "skills_score": 85, "experience_score": 80, "education_score": 70, "domain_score": 70,
          "recommendation": "good_match", "summary": "ok", "matched_skills": [], "missing_skills": [], "strengths": [],
          "concerns": [], "screening_questions": [], "candidate_facts": {"full_name": "Test Person", "email": "", "phone": "",
          "total_experience_years": 5, "current_title": "", "current_company": "", "location": "", "notice_period": "",
          "highest_education": ""}}

def usage(i=1000, o=200, cr=0, cw=0, s=0):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=cr, cache_creation_input_tokens=cw,
              server_tool_use=NS(web_search_requests=s))

def resp(text, stop="end_turn", **u):
    return NS(content=[NS(type="text", text=text)], stop_reason=stop, model="claude-opus-5-5", usage=usage(**u), _request_id="req_x")

def err(cls, code):
    r = httpx.Response(code, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"), headers={"request-id": "req_err", "retry-after": "0"})
    return cls(f"fake {code}", response=r, body=None)

script = []          # queue of things the fake API returns / raises, in order
calls = []
class FakeMessages:
    def create(self, **kw):
        calls.append(kw)
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
class FakeClient:
    def __init__(self, **kw):
        assert kw.get("max_retries") == 0, "SDK silent retries must be off"
        self.messages = FakeMessages(); self.beta = NS(messages=FakeMessages())
claude_usage.anthropic.Anthropic = FakeClient
claude_usage.time = NS(sleep=lambda s: None, monotonic=time.monotonic)  # skip retry back-off only

with TestClient(app) as c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='ADMIN'")["id"]))
    db.set_setting("anthropic_api_key", "sk-ant-test-1234ABCD")
    jid = db.insert("jobs", {"title": "QA Engineer", "min_exp": 3, "max_exp": 6, "jd_text": "Selenium"})
    cid = db.insert("candidates", {"name": "Candidate X", "resume_text": "x " * 100})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid})

    # 1) ranking: 429 then 529 overloaded then success -> 3 rows, last ok with tokens/cost and links
    script[:] = [err(anthropic.RateLimitError, 429), err(anthropic.InternalServerError, 529), resp(json.dumps(RESULT), i=3000, o=400, cr=1200)]
    ranking.rank_application(aid)
    rows = db.query("SELECT * FROM api_calls ORDER BY id")
    print("ranking rows:", [(r["attempt"], r["status"], r["http_status"]) for r in rows])
    assert [r["status"] for r in rows] == ["error", "error", "ok"] and rows[-1]["application_id"] == aid and rows[-1]["job_id"] == jid
    assert rows[-1]["key_hint"] == "…ABCD" and rows[-1]["cost_usd"] > 0 and rows[-1]["input_tokens"] == 3000
    print("cost row:", rows[-1]["cost_usd"], "(expected", round((3000*4 + 400*20 + 1200*0.2)/1e6, 6), ")")
    assert db.one("SELECT rank_status FROM applications WHERE id=?", (aid,))["rank_status"] == "done"

    # 2) bad key: 401 is NOT retried, logged once
    n0 = len(rows)
    script[:] = [err(anthropic.AuthenticationError, 401)]
    ranking.rank_application(aid)
    r = db.query("SELECT * FROM api_calls WHERE id > ?", (rows[-1]["id"],))
    print("auth error rows:", [(x["status"], x["http_status"], x["error"][:40]) for x in r]); assert len(r) == 1 and r[0]["http_status"] == 401

    # 3) refusal is logged as refused
    script[:] = [resp("", stop="refusal")]
    ranking.rank_application(aid)
    assert db.one("SELECT status FROM api_calls ORDER BY id DESC")["status"] == "refused"

    # 4) key test, outreach + JD + LinkedIn drafting are tagged
    script[:] = [resp('{"ok":"ok"}')]
    c.post("/settings/test/claude", data={"_anchor": "?tab=ai"})
    script[:] = [resp('{"subject":"s","body":"b"}')]; ranking.draft_outreach(aid, "Sneha")
    script[:] = [resp('{"post":"p"}')]; ranking.draft_linkedin_post(db.one("SELECT * FROM jobs WHERE id=?", (jid,)))

    # 5) online search: pause_turn + continue + extraction = 3 rows
    search_resp1 = NS(content=[NS(type="web_search_tool_result", content=[NS(url="https://github.com/a", title="a")])],
                      stop_reason="pause_turn", model="claude-opus-5-5", usage=usage(i=5000, o=300, s=3), _request_id="r1")
    search_resp2 = NS(content=[NS(type="text", text="A - https://github.com/a")], stop_reason="end_turn", model="claude-opus-5-5",
                      usage=usage(i=6000, o=500, s=2), _request_id="r2")
    script[:] = [search_resp1, search_resp2, resp('{"leads":[]}')]
    sid = sourcing.start_search(jid, "", 10, "test")
    for _ in range(100):
        if db.one("SELECT status FROM source_searches WHERE id=?", (sid,))["status"] != "running": break
        time.sleep(0.05)
    s_rows = db.query("SELECT purpose, web_searches, job_id FROM api_calls WHERE purpose IN ('online_search','search_extract')")
    print("search rows:", s_rows); assert len(s_rows) == 3 and sum(x["web_searches"] for x in s_rows) == 5 and all(x["job_id"] == jid for x in s_rows)

    # 6) interrupted: an in_flight row left by a crash gets flagged on startup
    db.insert("api_calls", {"purpose": "ranking", "status": "in_flight", "key_hint": "…ABCD"})
    claude_usage.init()
    assert db.one("SELECT status FROM api_calls ORDER BY id DESC")["status"] == "interrupted"

    # 7) a new key is tracked separately
    db.set_setting("anthropic_api_key", "sk-ant-other-9999WXYZ")
    script[:] = [resp('{"ok":"ok"}')]; ranking._call("x", "y", {"type": "object", "properties": {"ok": {"type": "string"}}, "required": ["ok"], "additionalProperties": False}, purpose="key_test")

    # dashboard + filters + csv
    for q in ["", "&purpose=ranking", "&status=error", "&days=7", "&key=%E2%80%A6ABCD", "&page=1"]:
        r = c.get("/settings?tab=ai" + q); assert r.status_code == 200, (q, r.text[:1500])
    page = c.get("/settings?tab=ai").text
    assert "Claude API usage" in page and "…ABCD" in page and "…WXYZ" in page and "retry 3" in page
    csv = c.get("/settings/claude-usage.csv")
    lines = csv.text.strip().splitlines()
    total = db.one("SELECT COUNT(*) n FROM api_calls")["n"]
    print("csv lines (incl header):", len(lines), "| logged calls:", total, "| fake API calls made:", len(calls))
    assert len(lines) == total + 1
    # every request that reached the (fake) API has a row; the extra row is the simulated interrupted one
    assert total == len(calls) + 1
    d = claude_usage.dashboard()
    print("totals:", {k: (v["calls"], round(v["cost"], 4), v["failed"]) for k, v in d["totals"].items()})
    print("by feature:", [(p["purpose"], p["calls"]) for p in d["by_purpose"]])
    print("by key:", [(k["key_hint"], k["calls"]) for k in d["by_key"]])
print("ALL OK")
