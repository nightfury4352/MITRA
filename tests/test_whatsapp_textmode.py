"""WhatsApp 'plain text only' mode (owner's choice, 24 Nov 2026): no templates are ever sent; when Meta refuses a text
(no message from the candidate in the last 24 hours, error 131047) it is stored as failed with a clear reason, and an
opt-in is retried at most 3 times, spaced out.

Throwaway database (MITRA_DB) in safe mode; fake Meta provider; made-up people only.
"""
import json, os, sys, types
from datetime import datetime, timedelta
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
import httpx
from fastapi.testclient import TestClient
from app import agent, db, whatsapp, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

NS = types.SimpleNamespace
def guard(url, *a, **k):
    raise AssertionError(f"network call in a test: {url}")
httpx.post = guard
httpx.get = guard


class FakeMeta(whatsapp.MetaCloudProvider):
    """Real Meta request building / error handling; the 'server' refuses texts to people outside the 24 h window."""
    offline = True

    def __init__(self):
        self.sent, self.window_open = [], set()

    def _post(self, url, body):
        self.sent.append(body)
        if body["type"] == "text" and body["to"] not in self.window_open:
            err = {"error": {"code": 131047, "message": "Re-engagement message"}}
            return NS(status_code=400, text=json.dumps(err), json=lambda: err)
        return NS(status_code=200, text="", json=lambda: {"messages": [{"id": f"wamid.t{len(self.sent)}"}]})


def ago(hours):
    return (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


with TestClient(app) as c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='HR'")["id"]))
    whatsapp.INLINE = True
    assert db.get_setting("whatsapp_message_mode") == "text" and whatsapp.text_mode()
    for k, v in {"whatsapp_phone_number_id": "PNID1", "whatsapp_access_token": "TEST-TOKEN-NOT-REAL",
                 "whatsapp_app_secret": "s", "company_name": "Example Co", "agent_enabled": "1", "agent_whatsapp": "1"}.items():
        db.set_setting(k, v)
    fake = FakeMeta()
    whatsapp.set_provider(fake)
    jid = db.insert("jobs", {"title": "Python Developer", "status": "open", "jd_text": "APIs"})
    cid = db.insert("candidates", {"name": "Tara Textmode", "email": "tara.textmode@example.com", "phone": "+91 90000 00077"})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "shortlisted"})
    PHONE = "919000000077"
    c.post(f"/applications/{aid}/whatsapp/consent", data={"phone": "+91 90000 00077", "consent": "1"})

    # ---------------- opt-in goes as plain text; Meta refuses it (candidate hasn't written) → failed, clear reason
    r = c.post(f"/applications/{aid}/whatsapp/template", data={"which": "optin"}, follow_redirects=False)
    assert "err=" in r.headers["location"], r.headers["location"]
    assert fake.sent[-1]["type"] == "text" and "template" not in fake.sent[-1], "text mode never sends a template"
    assert "Reply YES to agree or STOP" in fake.sent[-1]["text"]["body"]
    m = db.one("SELECT * FROM wa_messages ORDER BY id DESC LIMIT 1")
    assert m["status"] == "failed" and m["kind"] == "text" and m["template"] is None
    assert "ask the candidate to message you first" in m["error"], m["error"]
    conv = whatsapp.conversation(aid)
    assert conv["optin_sent_at"] is None and conv["optin_attempts"] == 1 and conv["optin_tried_at"]

    # ---------------- the agent does not hammer Meta: retry only after the reminder hours, at most 3 attempts
    n = len(fake.sent)
    agent.run_once()
    assert len(fake.sent) == n, "no retry right after a refused opt-in"
    for attempt in (2, 3):
        db.execute("UPDATE wa_conversations SET optin_tried_at=? WHERE application_id=?", (ago(25), aid))
        agent.run_once()
        assert len(fake.sent) == n + attempt - 1 and whatsapp.conversation(aid)["optin_attempts"] == attempt
    db.execute("UPDATE wa_conversations SET optin_tried_at=? WHERE application_id=?", (ago(25), aid))
    agent.run_once()
    assert len(fake.sent) == n + 2, "stops after 3 attempts"
    assert all(b["type"] == "text" for b in fake.sent)

    # ---------------- once the candidate has written, plain text is delivered
    fake.window_open.add(PHONE)
    db.execute("UPDATE wa_conversations SET optin_attempts=0, optin_tried_at=NULL WHERE application_id=?", (aid,))
    ok, info = whatsapp.send_template(aid, "optin", "test")
    assert ok and info == "sent" and whatsapp.conversation(aid)["optin_sent_at"]
    whatsapp.handle_message({"id": "wamid.in1", "from": PHONE, "text": "YES", "kind": "text"})
    conv = whatsapp.conversation(aid)
    assert conv["opted_in"] == 1

    # ---------------- recruiter reply after 24 h: text mode lets it try (template mode would block it)
    db.execute("UPDATE wa_conversations SET last_inbound_at=? WHERE application_id=?", (ago(48), aid))
    fake.window_open.discard(PHONE)
    page = c.get(f"/applications/{aid}").text
    assert "Write a WhatsApp reply" in page and "Send follow-up template" not in page
    assert "Meta will probably refuse" in page
    r = c.post(f"/applications/{aid}/whatsapp/send", data={"text": "Hi Tara, any update?"}, follow_redirects=False)
    assert "err=" in r.headers["location"] and fake.sent[-1]["type"] == "text"
    # the bot's messages (_say) are plain text too, never the follow-up template
    n = len(fake.sent)
    whatsapp._say(aid, "Could you share your notice period?")
    assert len(fake.sent) == n + 1 and fake.sent[-1]["type"] == "text"

    # ---------------- Settings: the mode is shown and can be switched back to templates
    html = c.get("/settings?tab=whatsapp").text
    assert "Plain text messages only" in html and "Meta only delivers it to someone who messaged" in html
    c.post("/settings", data={"whatsapp_message_mode": "template"})
    assert not whatsapp.text_mode()
    n = len(fake.sent)
    ok, _ = whatsapp.send_template(aid, "followup", "test")
    assert fake.sent[-1]["type"] == "template" and fake.sent[-1]["template"]["name"] == "mitra_followup"
    db.set_setting("whatsapp_message_mode", "text")

    # ---------------- Settings test message in text mode: plain text, Meta's refusal explained
    ok, info = whatsapp.test_message("+91 90000 00088")
    assert not ok and "131047" in info and fake.sent[-1]["type"] == "text"
    fake.window_open.add("919000000088")
    ok, info = whatsapp.test_message("+91 90000 00088")
    assert ok and fake.sent[-1]["text"]["body"].startswith("MITRA test message")
print("whatsapp text mode ok")
