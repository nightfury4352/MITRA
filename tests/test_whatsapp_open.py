"""WhatsApp bot extras (owner, 24 Nov 2026): the bot is pinned to Claude Haiku, HR's own instructions, "reply to anyone"
(open chat: verify by resume number, otherwise ask whether they applied) and "message candidates directly" (no consent
tick). Every switch is OFF by default.

Throwaway database (MITRA_DB) in safe mode; fake Meta provider; fake Claude API; made-up people only.
"""
import json, os, sys, types
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
import httpx
from fastapi.testclient import TestClient
from app import agent, claude_usage, db, whatsapp, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

NS = types.SimpleNamespace
def guard(url, *a, **k):
    raise AssertionError(f"network call in a test: {url}")
httpx.post = guard
httpx.get = guard

# ---------------- fake Claude
calls = []
def answer(system, content):
    convo = content.split("<conversation>\n")[1].split("</conversation>")[0]
    lines = convo.splitlines()
    last = lines[-1].split(": ", 1)[-1] if lines else ""
    if "does not match any job application" in system:        # guest prompt
        out = {"intent": "greeting", "name": "", "email": "", "role": "", "reply": "Hello! Have you applied for a role with us?"}
        if "I applied" in last:
            out.update(intent="has_applied", name="Gita Guest", role="Python Developer",
                       reply="Thanks Gita! Which email did you apply with?")
        if "@" in last:
            out.update(intent="has_applied", email=last.strip(), reply="Yes, I can see your application is shortlisted!")
        if "person" in last:
            out.update(intent="wants_human", reply="I'll ask a recruiter to contact you.")
        return out
    return {"intent": "greeting", "notice_period_days": -1, "current_ctc": "", "expected_ctc": "", "preferred_location": "",
            "availability": "", "slot_choice": 0, "answerable": True, "reply": "Hi! Could you share your notice period?"}

class FakeMessages:
    def create(self, **kw):
        calls.append(kw)
        out = answer(kw["system"], kw["messages"][0]["content"])
        return NS(content=[NS(type="text", text=json.dumps(out))], stop_reason="end_turn", model=kw["model"],
                  _request_id="req_test", usage=NS(input_tokens=500, output_tokens=40, cache_read_input_tokens=0,
                                                   cache_creation_input_tokens=0, server_tool_use=None))
class FakeClient:
    def __init__(self, **kw):
        self.messages = FakeMessages(); self.beta = NS(messages=FakeMessages())
claude_usage.anthropic.Anthropic = FakeClient

class FakeMeta(whatsapp.MetaCloudProvider):
    offline = True
    def __init__(self):
        self.sent = []
    def _post(self, url, body):
        self.sent.append(body)
        return NS(status_code=200, text="", json=lambda: {"messages": [{"id": f"wamid.o{len(self.sent)}"}]})

def to(fake, num):
    return [b for b in fake.sent if b["to"] == num]

_n = [0]
def inbound(text, frm):
    _n[0] += 1
    whatsapp.handle_message({"id": f"wamid.i{_n[0]}", "from": frm, "text": text, "kind": "text"})

with TestClient(app) as c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='ADMIN'")["id"]))
    whatsapp.INLINE = True
    # ---------------- defaults: every new switch OFF, Haiku pinned
    for k, v in {"whatsapp_auto_contact": "0", "whatsapp_open_chat": "0", "whatsapp_bot_model": "claude-haiku-5-5"}.items():
        assert db.get_setting(k) == v, k
    assert db.get_setting("whatsapp_bot_instructions")
    for k, v in {"whatsapp_phone_number_id": "PNID1", "whatsapp_access_token": "TEST-TOKEN-NOT-REAL",
                 "whatsapp_app_secret": "s", "company_name": "Example Co", "agent_enabled": "1", "agent_whatsapp": "1",
                 "anthropic_api_key": "sk-ant-test-OPEN", "agent_wa_details": "1"}.items():
        db.set_setting(k, v)
    fake = FakeMeta()
    whatsapp.set_provider(fake)
    jid = db.insert("jobs", {"title": "Python Developer", "status": "open", "location": "Pune", "jd_text": "Build APIs."})
    cand = db.insert("candidates", {"name": "Olga Opentest", "email": "olga.opentest@example.com", "phone": "+91 90000 11111"})
    aid = db.insert("applications", {"candidate_id": cand, "job_id": jid, "stage": "shortlisted"})
    other = db.insert("candidates", {"name": "Gita Guest", "email": "gita.guest@example.com", "phone": "+91 90000 33333"})
    aid_g = db.insert("applications", {"candidate_id": other, "job_id": jid, "stage": "contacted"})
    STRANGER, OLGA = "919000022222", "919000011111"

    # ---------------- open chat OFF: unknown numbers get no reply and no AI call
    inbound("Hi, any jobs?", STRANGER)
    assert not fake.sent and not calls
    assert db.one("SELECT application_id FROM wa_messages WHERE phone=?", (STRANGER,))["application_id"] is None

    # ---------------- model is Haiku even when ranking uses Sonnet or the local engine
    db.set_setting("claude_model", "claude-sonnet-5-5")
    db.set_setting("ranking_engine", "local")
    r = c.post("/agent/whatsapp", data={"whatsapp_open_chat": "1", "whatsapp_open_daily_limit": "3",
                                        "whatsapp_bot_model": "claude-opus-5-5",   # not a Haiku → ignored
                                        "whatsapp_bot_instructions": "Always mention that Example Co is hiring in Pune.",
                                        "agent_wa_optin": "1", "agent_wa_details": "1", "agent_wa_answer": "1"},
               follow_redirects=False)
    assert r.status_code in (302, 303)
    assert db.get_setting("whatsapp_open_chat") == "1" and db.get_setting("whatsapp_bot_model") == "claude-haiku-5-5"
    assert whatsapp.open_chat_on() and whatsapp.bot_model() == "claude-haiku-5-5"
    page = c.get("/agent").text
    assert "Reply to anyone who messages your WhatsApp number" in page and "Claude Haiku 5.5" in page
    assert "Message candidates directly" in page

    # ---------------- a stranger: guest chat (asks whether they applied), HR instructions in the prompt
    inbound("Hello", STRANGER)
    assert calls[-1]["model"] == "claude-haiku-5-5", calls[-1]["model"]
    assert "Always mention that Example Co is hiring in Pune." in calls[-1]["system"]
    assert "Python Developer" in calls[-1]["messages"][0]["content"], "open roles are given to the bot"
    assert to(fake, STRANGER)[-1]["text"]["body"] == "Hello! Have you applied for a role with us?"
    assert db.one("SELECT * FROM api_calls ORDER BY id DESC LIMIT 1")["purpose"] == "whatsapp_chat"
    inbound("Yes I applied last week", STRANGER)
    g = db.one("SELECT * FROM wa_guests WHERE phone=?", (STRANGER,))
    assert g["name"] == "Gita Guest" and g["role"] == "Python Developer"

    # an email that matches an application from ANOTHER number: never linked or confirmed, HR is asked
    inbound("gita.guest@example.com", STRANGER)
    body = to(fake, STRANGER)[-1]["text"]["body"]
    assert "shortlisted" not in body and "recruiter will check" in body, body
    assert whatsapp.conversation(aid_g) is None, "not linked automatically"
    assert db.one("SELECT claimed_application_id FROM wa_guests WHERE phone=?", (STRANGER,))["claimed_application_id"] == aid_g
    assert db.one("SELECT 1 FROM agent_actions WHERE entity_id=? AND status='waiting' AND summary LIKE '%gave Gita Guest%'", (aid_g,))
    inbox = c.get("/whatsapp").text
    assert "Told the bot" in inbox and "The bot answers them" in inbox

    # daily limit per unknown number (3 replies set above)
    n = len(fake.sent)
    inbound("one more question", STRANGER)
    assert len(fake.sent) == n, "limit reached: no more replies today"

    # ---------------- a number that matches a resume: linked, counts as agreeing, normal candidate bot
    inbound("Hi, this is Olga", OLGA)
    conv = whatsapp.conversation(aid)
    assert conv and conv["consent"] == 1 and conv["opted_in"] == 1 and conv["phone"] == OLGA
    assert "wrote first" in conv["consent_by"]
    assert db.one("SELECT COUNT(*) n FROM wa_messages WHERE phone=? AND application_id IS NULL", (OLGA,))["n"] == 0
    assert "notice period" in to(fake, OLGA)[-1]["text"]["body"]
    assert "Known details" in calls[-1]["messages"][0]["content"] and calls[-1]["model"] == "claude-haiku-5-5"
    assert "Always mention that Example Co is hiring in Pune." in calls[-1]["system"]

    # ---------------- STOP from a guest: one confirmation, then silence; START comes back
    db.set_setting("whatsapp_open_daily_limit", "30")
    G2 = "919000044444"
    inbound("STOP", G2)
    assert "won't receive" in to(fake, G2)[-1]["text"]["body"]
    k = len(calls)
    inbound("hello?", G2)
    assert len(to(fake, G2)) == 1 and len(calls) == k
    inbound("START", G2)
    assert len(to(fake, G2)) == 2

    # ---------------- open chat follows the bot switch
    db.set_setting("agent_whatsapp", "0")
    n = len(fake.sent)
    inbound("anyone there?", "919000055555")
    assert len(fake.sent) == n
    db.set_setting("agent_whatsapp", "1")

    # ---------------- direct WhatsApp (no consent tick)
    c3 = db.insert("candidates", {"name": "Dev Direct", "email": "dev.direct@example.com", "phone": "+91 90000 66666"})
    a3 = db.insert("applications", {"candidate_id": c3, "job_id": jid, "stage": "interview_1"})
    c4 = db.insert("candidates", {"name": "Rina Ranked", "email": "rina.ranked@example.com", "phone": "+91 90000 77777"})
    a4 = db.insert("applications", {"candidate_id": c4, "job_id": jid, "stage": "ranked"})
    c5 = db.insert("candidates", {"name": "Sam Samephone", "email": "sam.samephone@example.com", "phone": "+91 90000 66666"})
    a5 = db.insert("applications", {"candidate_id": c5, "job_id": jid, "stage": "shortlisted"})
    # switch OFF: the manual opt-in still needs the tick, the agent messages nobody new
    ok, msg = whatsapp.send_template(a3, "optin", "HR test")
    assert not ok
    agent.run_once()
    assert whatsapp.conversation(a3) is None and whatsapp.conversation(a4) is None
    # switch ON
    c.post("/agent/whatsapp", data={"whatsapp_auto_contact": "1", "whatsapp_open_chat": "1", "agent_wa_optin": "1",
                                    "whatsapp_auto_contact_per_run": "5"})
    assert whatsapp.auto_contact_on()
    prev = agent.run_once(dry_run=True)
    assert whatsapp.conversation(a3) is None, "preview changes nothing"
    agent.run_once()
    w3 = whatsapp.conversation(a3)
    assert w3["consent"] == 1 and w3["optin_sent_at"] and "direct WhatsApp" in w3["consent_by"]
    assert to(fake, "919000066666")[-1]["text"]["body"].startswith("Hi Dev, this is Example Co")
    assert whatsapp.conversation(a4) is None, "ranked (not moved forward by a recruiter) is not messaged"
    assert whatsapp.conversation(a5) is None, "one chat per number"
    assert len(to(fake, "919000066666")) == 1
    agent.run_once()
    assert len(to(fake, "919000066666")) == 1, "not sent twice"
    # the candidate page button works without the tick
    c6 = db.insert("candidates", {"name": "Mia Manual", "email": "mia.manual@example.com", "phone": "+91 90000 88888"})
    a6 = db.insert("applications", {"candidate_id": c6, "job_id": jid, "stage": "contacted"})
    ok, msg = whatsapp.send_template(a6, "optin", "HR test")
    assert ok and whatsapp.conversation(a6)["consent"] == 1
    # the guest who said STOP is never messaged directly even if they become a candidate
    c7 = db.insert("candidates", {"name": "Stop Person", "email": "stop.person@example.com", "phone": "+91 90000 44444"})
    db.insert("applications", {"candidate_id": c7, "job_id": jid, "stage": "shortlisted"})
    inbound("STOP", G2)
    n = len(to(fake, G2))
    agent.run_once()
    assert len(to(fake, G2)) == n
print("whatsapp open chat + direct ok")
