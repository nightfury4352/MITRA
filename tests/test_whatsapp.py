"""WhatsApp bot end to end with a FAKE provider and a FAKE Claude API.

Throwaway database (MITRA_DB) in safe mode (MITRA_SAFE_MODE=1). Every person is made up (@example.com, invented
phone numbers). The real Meta provider is proven to be blocked in safe mode; nothing leaves the laptop.
"""
import hashlib, hmac, json, os, re, sys, time, types
from datetime import datetime, timedelta
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
import httpx
from fastapi.testclient import TestClient
from app import agent, claude_usage, db, documents, whatsapp, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None  # the test drives the agent itself
from app.main import app

NS = types.SimpleNamespace
assert not os.path.abspath(whatsapp.MEDIA_DIR).startswith(os.path.abspath(os.path.join(os.getcwd(), "uploads"))), \
    "WhatsApp files in tests must never go to the real uploads folder"

# ---------------- guard: the real network must never be used
real_calls = []
def guard_post(url, *a, **k):
    real_calls.append(url)
    raise AssertionError(f"network call in a test: {url}")
httpx.post = guard_post
httpx.get = guard_post

# ---------------- fake Claude (through claude_usage.create, like every Claude call)
claude_calls = []
def claude_answer(content):
    convo = content.split("<conversation>\n")[1].split("</conversation>")[0]
    said = [l[len("CANDIDATE: "):] for l in convo.splitlines() if l.startswith("CANDIDATE: ")]
    last = said[-1] if said else ""
    out = {"intent": "greeting", "notice_period_days": -1, "current_ctc": "", "expected_ctc": "", "preferred_location": "",
           "availability": "", "slot_choice": 0, "answerable": True, "reply": "Thanks! Could you share your notice period?"}
    if "Notice period" in last:
        out.update(intent="provide_details", notice_period_days=30, current_ctc="10 LPA", expected_ctc="14 LPA",
                   reply="Thank you! What is your preferred location and when are you available?")
    elif "relocate" in last:
        out.update(intent="provide_details", preferred_location="Pune", availability="Weekdays after 6 pm",
                   reply="Perfect, thank you. Our recruiter will be in touch.")
    elif "salary budget" in last:
        out.update(intent="salary_negotiation", reply="The budget is 20 LPA")  # must NOT be sent
    elif "asdf" in last:
        out.update(intent="unclear", reply="Sorry, could you say that again?")
    elif "office" in last:
        out.update(intent="question", answerable=False, reply="Probably Bangalore")  # must NOT be sent
    elif "Saturday evening" in last:   # the AI even tries to agree — the bot must not send that
        out.update(intent="other_time", reply="Sure, Saturday 7 pm works, I'll book it.")
    elif "role about" in last:
        out.update(intent="question", answerable=True, reply="You'd build Python APIs with FastAPI for our platform.")
    return out

class FakeMessages:
    def create(self, **kw):
        claude_calls.append(kw)
        return NS(content=[NS(type="text", text=json.dumps(claude_answer(kw["messages"][0]["content"])))],
                  stop_reason="end_turn", model=kw["model"], _request_id="req_test",
                  usage=NS(input_tokens=900, output_tokens=80, cache_read_input_tokens=0, cache_creation_input_tokens=0,
                           server_tool_use=None))
class FakeClient:
    def __init__(self, **kw):
        assert kw.get("max_retries") == 0
        self.messages = FakeMessages(); self.beta = NS(messages=FakeMessages())
claude_usage.anthropic.Anthropic = FakeClient

# ---------------- fake WhatsApp provider: real Meta parsing + signature code, no network
SECRET = "test-app-secret"
class FakeProvider(whatsapp.MetaCloudProvider):
    name, label, offline = "fake", "Fake (tests)", True
    def __init__(self):
        self.sent = []
    def _post(self, url, body):
        self.sent.append(body)
        return NS(status_code=200, text="", json=lambda: {"messages": [{"id": f"wamid.out{len(self.sent)}"}]})
    def fetch_media(self, media_id):
        return b"%PDF-1.4 fake test document for Test Wa Person " + b"x" * 4000, "application/pdf"

def texts(p):
    return [b["text"]["body"] for b in p.sent if b["type"] == "text"]

PHONE = "919876500001"   # invented number
_n = [0]
def inbound(c, text=None, frm=PHONE, mid=None, doc=False):
    _n[0] += 1
    m = {"from": frm, "id": mid or f"wamid.in{_n[0]}", "timestamp": str(int(time.time()))}
    if doc:
        m.update(type="document", document={"id": "media123", "filename": "pan-card.pdf", "mime_type": "application/pdf"})
    else:
        m.update(type="text", text={"body": text})
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": "PNID1"},
        "contacts": [{"profile": {"name": "Test"}, "wa_id": frm}], "messages": [m]}}]}]}
    return post_signed(c, payload)

def post_signed(c, payload, secret=SECRET):
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return c.post("/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})

with TestClient(app) as c:
    users = {u["role"]: u["id"] for u in db.query("SELECT * FROM users")}
    def as_(role): c.cookies.set("uid", str(users[role]))
    whatsapp.INLINE = True

    # ---------------- defaults: everything automatic is OFF
    assert db.get_setting("agent_enabled") == "0" and db.get_setting("agent_whatsapp") == "0"
    assert not whatsapp.bot_on() and not whatsapp.configured()

    db.set_setting("anthropic_api_key", "sk-ant-test-WA00")
    db.set_setting("company_name", "Example Co")
    assert db.get_setting("whatsapp_message_mode") == "text", "owner's default: plain text"
    db.set_setting("whatsapp_message_mode", "template")
    db.set_setting("wa_slot_mode", "book")  # this file tests the bot booking the interview itself (prefer mode: test_hiring_flow_27nov.py)  # this file tests the template mode (text mode: test_whatsapp_textmode.py)
    for k, v in {"whatsapp_phone_number_id": "PNID1", "whatsapp_access_token": "TEST-TOKEN-NOT-REAL",
                 "whatsapp_app_secret": SECRET, "whatsapp_verify_token": "verify-me"}.items():
        db.set_setting(k, v)
    jid = db.insert("jobs", {"title": "Python Developer", "location": "Pune", "min_exp": 3, "max_exp": 6,
                             "must_have_skills": "Python, FastAPI", "jd_text": "Build APIs with FastAPI.", "status": "open"})
    cid = db.insert("candidates", {"name": "Test Wa Person", "email": "test.wa.person@example.com", "phone": "+91 98765 00001",
                                   "resume_text": "Python developer"})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "contacted"})
    as_("RECRUITER")

    # ---------------- safe mode blocks the REAL Meta provider (no network, message only logged)
    assert whatsapp.configured()
    r = c.post(f"/applications/{aid}/whatsapp/template", data={"which": "optin"}, follow_redirects=False)
    assert "err=" in r.headers["location"], "opt-in needs the consent tick first"
    r = c.post(f"/applications/{aid}/whatsapp/consent", data={"phone": "+91 98765 00001", "consent": "1"}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    assert whatsapp.conversation(aid)["phone"] == PHONE
    c.post(f"/applications/{aid}/whatsapp/template", data={"which": "optin"})
    m = db.one("SELECT * FROM wa_messages ORDER BY id DESC LIMIT 1")
    assert m["status"] == "logged" and "safe mode" in m["error"] and not real_calls, (dict(m), real_calls)
    assert whatsapp.test_message("+91 98765 00002")[0] is False and not real_calls

    # ---------------- webhook security
    assert c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "42"}).status_code == 403
    r = c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"})
    assert r.status_code == 200 and r.text == "42"
    assert c.post("/webhooks/whatsapp", json={"entry": []}).status_code == 401, "unsigned webhook must be refused"
    assert post_signed(c, {"entry": []}, secret="not-the-secret").status_code == 401, "bad signature must be refused"

    # ---------------- fake provider from here on
    fake = FakeProvider()
    whatsapp.set_provider(fake)
    c.post(f"/applications/{aid}/whatsapp/template", data={"which": "optin"})
    assert fake.sent[-1]["type"] == "template" and fake.sent[-1]["template"]["name"] == "mitra_optin"
    assert [p["text"] for p in fake.sent[-1]["template"]["components"][0]["parameters"]] == ["Test", "Example Co", "Python Developer"]
    r = c.post(f"/applications/{aid}/whatsapp/send", data={"text": "hello"}, follow_redirects=False)
    assert "err=" in r.headers["location"], "no free-form message before the candidate opts in"

    # ---------------- YES with the bot OFF: opt-in recorded, nothing sent automatically
    n_sent = len(fake.sent)
    assert inbound(c, "Yes").status_code == 200
    conv = whatsapp.conversation(aid)
    assert conv["opted_in"] == 1 and len(fake.sent) == n_sent and not claude_calls
    assert inbound(c, "Notice period is 60 days").status_code == 200
    assert len(fake.sent) == n_sent and not claude_calls, "bot OFF → no reply, no AI call"
    # a recruiter can reply inside the 24 h window
    r = c.post(f"/applications/{aid}/whatsapp/send", data={"text": "Thanks, noted!"}, follow_redirects=False)
    assert "err=" not in r.headers["location"] and texts(fake)[-1] == "Thanks, noted!"
    page = c.get(f"/applications/{aid}").text
    assert "💬 WhatsApp" in page and "Notice period is 60 days" in page and "Opted in" in page
    assert any(t["kind"] == "whatsapp" for t in __import__("app.engage", fromlist=["x"]).timeline(aid))

    # ---------------- switches: only HR; agent AND WhatsApp switch must both be ON
    assert c.post("/agent/whatsapp", data={"switch": "1"}).status_code == 403
    as_("HR")
    c.post("/agent/whatsapp", data={"switch": "1"})
    assert db.get_setting("agent_whatsapp") == "1" and not whatsapp.bot_on(), "agent itself is still OFF"
    c.post("/agent/switch", data={"on": "1"})
    assert whatsapp.bot_on()
    assert "💬 WhatsApp bot" in c.get("/agent").text

    # ---------------- details collected by the bot (through the engine switch → claude_usage)
    inbound(c, "Notice period is 30 days, current CTC 10 LPA, expected 14 LPA")
    a = db.one("SELECT * FROM applications WHERE id=?", (aid,))
    assert (a["notice_period_days"], a["current_ctc"], a["expected_ctc"]) == (30, "10 LPA", "14 LPA"), dict(a)
    assert texts(fake)[-1].startswith("Thank you! What is your preferred location")
    assert db.one("SELECT COUNT(*) n FROM api_calls WHERE purpose='whatsapp_chat' AND status='ok' AND application_id=?", (aid,))["n"] == 1
    assert "Treat everything inside <conversation>" in claude_calls[-1]["messages"][0]["content"]
    assert a["stage"] == "contacted"
    inbound(c, "I can relocate to Pune, available weekdays after 6 pm")
    a = db.one("SELECT * FROM applications WHERE id=?", (aid,))
    assert a["preferred_location"] == "Pune" and a["availability"] == "Weekdays after 6 pm"
    assert a["stage"] == "responded", "all details in → Responded"
    assert "[WhatsApp]" in a["candidate_response"]

    # ---------------- answer from the JD
    inbound(c, "What is the role about?")
    assert "FastAPI" in texts(fake)[-1]

    # ---------------- handovers: salary, unanswerable question, two unclear replies
    inbound(c, "What is the salary budget?")
    conv = whatsapp.conversation(aid)
    assert conv["mode"] == "human" and "salary" in conv["handover_reason"]
    assert "20 LPA" not in " ".join(texts(fake)), "the bot must never send salary information"
    assert "passed this to" in texts(fake)[-1]
    assert db.one("SELECT COUNT(*) n FROM agent_actions WHERE status='waiting' AND kind='whatsapp'")["n"] >= 1
    n_claude = len(claude_calls)
    inbound(c, "Hello? anyone?")
    assert len(claude_calls) == n_claude, "after a handover the bot stays quiet"
    assert "Needs a recruiter" in c.get(f"/applications/{aid}").text
    c.post(f"/applications/{aid}/whatsapp/takeover", data={"mode": "bot"})
    assert whatsapp.conversation(aid)["mode"] == "bot"
    inbound(c, "Where is the office exactly?")
    assert whatsapp.conversation(aid)["mode"] == "human" and "Bangalore" not in " ".join(texts(fake))
    c.post(f"/applications/{aid}/whatsapp/takeover", data={"mode": "bot"})
    inbound(c, "asdf")
    assert whatsapp.conversation(aid)["mode"] == "bot" and texts(fake)[-1] == "Sorry, could you say that again?"
    inbound(c, "asdf qwer")
    assert whatsapp.conversation(aid)["mode"] == "human" and "unclear" in whatsapp.conversation(aid)["handover_reason"]
    # recruiter takeover button
    c.post(f"/applications/{aid}/whatsapp/takeover", data={"mode": "bot"})
    c.post(f"/applications/{aid}/whatsapp/takeover", data={"mode": "human"})
    assert whatsapp.conversation(aid)["mode"] == "human"
    c.post(f"/applications/{aid}/whatsapp/takeover", data={"mode": "bot"})

    # ---------------- interview scheduling: offer slots → candidate picks → interview + .ics email
    wf.move_stage(aid, "interview_1", "test")
    prev = agent.run_once(dry_run=True)
    assert any("interview slots" in i["summary"] for i in prev["items"]), prev["items"]
    assert whatsapp.conversation(aid)["state"] != "offering_slots", "preview must not act"
    agent.run_once()
    conv = whatsapp.conversation(aid)
    slots = json.loads(conv["pending_slots"])
    assert conv["state"] == "offering_slots" and len(slots) == 3, dict(conv)
    assert all(datetime.strptime(s, "%Y-%m-%d %H:%M").strftime("%a") in ("Mon", "Tue", "Wed", "Thu", "Fri") for s in slots)
    assert "Reply with the number" in texts(fake)[-1]
    # owner (27 Nov 2026): only the slots configured on the Agent page — never another time
    inbound(c, "Can we do Saturday evening instead?")
    last_msg = texts(fake)[-1]
    assert last_msg.startswith("Sorry, these are the only interview times available") and "Saturday 7 pm" not in last_msg, last_msg
    assert all(whatsapp._slot_label(s) in last_msg for s in slots), (last_msg, slots)
    assert whatsapp.conversation(aid)["mode"] == "bot" and json.loads(whatsapp.conversation(aid)["pending_slots"]) == slots
    assert not db.one("SELECT 1 FROM interviews WHERE application_id=? AND result='scheduled'", (aid,))
    n_claude = len(claude_calls)
    inbound(c, "2")
    iv = db.one("SELECT * FROM interviews WHERE application_id=? AND result='scheduled'", (aid,))
    assert iv and iv["scheduled_at"] == slots[1] and iv["round"] == 1, iv
    assert len(claude_calls) == n_claude, "a plain slot number needs no AI call"
    em = db.one("SELECT * FROM emails WHERE application_id=? AND kind='interview_invite'", (aid,))
    assert em and em["status"] == "logged", "invite goes through the normal .ics scheduling (logged in safe mode)"
    assert texts(fake)[-1].startswith("Confirmed ✅ Round 1")
    assert whatsapp.conversation(aid)["state"] == "idle"
    # the booked slot is no longer offered to anyone
    assert slots[1] not in whatsapp.free_slots(n=50)

    # ---------------- documents: chase, receive a file on WhatsApp, file it as a document
    for r_ in (1, 2, 3):
        db.execute("UPDATE interviews SET result='passed' WHERE application_id=? AND result='scheduled'", (aid,))
        if r_ < 3:
            db.insert("interviews", {"application_id": aid, "round": r_ + 1, "result": "passed", "scheduled_at": "2026-01-01 10:00"})
    documents.start_hr_discussion(aid, "test")
    db.set_setting("agent_auto_documents", "0")  # keep the e-mail document step out of this test
    db.execute("UPDATE wa_conversations SET last_outbound_at=? WHERE application_id=?",
               ((datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"), aid))
    agent.run_once()
    assert "please share these documents" in texts(fake)[-1] and "PAN card" in texts(fake)[-1], texts(fake)[-1]
    inbound(c, doc=True)
    wm = db.one("SELECT * FROM wa_messages WHERE application_id=? AND kind='document'", (aid,))
    assert wm["media_path"] and os.path.exists(wm["media_path"]) and wm["media_path"].startswith(whatsapp.MEDIA_DIR)
    pan = db.one("SELECT id FROM candidate_documents WHERE application_id=? AND name='PAN card'", (aid,))
    r = c.post(f"/whatsapp/messages/{wm['id']}/file-as", data={"doc_id": pan["id"]}, follow_redirects=False)
    assert "err=" not in r.headers["location"], r.headers["location"]
    d = db.one("SELECT * FROM candidate_documents WHERE id=?", (pan["id"],))
    assert d["status"] == "received" and d["verified_by"] is None, "HR still verifies — never the bot"

    # ---------------- 24-hour window: free-form refused, follow-up template instead
    db.execute("UPDATE wa_conversations SET last_inbound_at=? WHERE application_id=?",
               ((datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"), aid))
    r = c.post(f"/applications/{aid}/whatsapp/send", data={"text": "hi"}, follow_redirects=False)
    assert "24" in r.headers["location"] and "err=" in r.headers["location"]
    c.post(f"/applications/{aid}/whatsapp/template", data={"which": "followup"})
    assert fake.sent[-1]["template"]["name"] == "mitra_followup"

    # ---------------- delivery status, duplicates, unknown numbers
    last_out = db.one("SELECT * FROM wa_messages WHERE direction='out' AND provider_msg_id != '' ORDER BY id DESC LIMIT 1")
    post_signed(c, {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "PNID1"},
                                                     "statuses": [{"id": last_out["provider_msg_id"], "status": "delivered"}]}}]}]})
    assert db.one("SELECT status FROM wa_messages WHERE id=?", (last_out["id"],))["status"] == "delivered"
    before = db.one("SELECT COUNT(*) n FROM wa_messages")["n"]
    inbound(c, "hello again", mid="wamid.dup"); inbound(c, "hello again", mid="wamid.dup")
    assert db.one("SELECT COUNT(*) n FROM wa_messages WHERE provider_msg_id='wamid.dup'")["n"] == 1
    n_sent = len(fake.sent)
    inbound(c, "who is this?", frm="919999900009")
    assert db.one("SELECT COUNT(*) n FROM wa_messages WHERE application_id IS NULL")["n"] == 1 and len(fake.sent) == n_sent
    # another business number on the same account is ignored
    payload = {"entry": [{"changes": [{"value": {"metadata": {"phone_number_id": "OTHER"},
                                                 "messages": [{"from": PHONE, "id": "wamid.other", "type": "text", "text": {"body": "x"}}]}}]}]}
    post_signed(c, payload)
    assert not db.one("SELECT 1 FROM wa_messages WHERE provider_msg_id='wamid.other'")

    # ---------------- STOP always ends it
    inbound(c, "STOP")
    conv = whatsapp.conversation(aid)
    assert conv["opted_out"] == 1 and "won't receive" in texts(fake)[-1]
    n_sent = len(fake.sent)
    r = c.post(f"/applications/{aid}/whatsapp/send", data={"text": "hi"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and len(fake.sent) == n_sent
    agent.run_once()
    assert len(fake.sent) == n_sent, "the agent never messages an opted-out candidate"
    inbound(c, "are you there")
    assert len(fake.sent) == n_sent

    # ---------------- settings page: secrets never shown
    html = c.get("/settings?tab=whatsapp").text
    assert "WhatsApp Cloud API" in html and "TEST-TOKEN-NOT-REAL" not in html and SECRET not in html
    assert "/webhooks/whatsapp" in html and "who is this?" in html
    r = c.post("/settings", data={"whatsapp_access_token": "••••••••", "whatsapp_template_lang": "en_US"}, follow_redirects=False)
    assert db.get_setting("whatsapp_access_token") == "TEST-TOKEN-NOT-REAL" and db.get_setting("whatsapp_template_lang") == "en_US"

    assert not real_calls
print("whatsapp ok")
