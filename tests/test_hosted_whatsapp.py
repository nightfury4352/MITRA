"""WhatsApp bot on Vercel (hosted mode): settings come from environment variables (the /tmp database resets), the bot
replies inside the webhook request (no background thread — serverless freezes after the response), and a bot error is
logged instead of failing the webhook (Meta would resend the message again and again).

Throwaway database (MITRA_DB) in safe mode; fake Meta provider; fake Claude API; made-up numbers only.
"""
import hashlib, hmac, json, os, sys, threading, types
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
os.environ["VERCEL"] = "1"
ENV = {"WHATSAPP_PHONE_NUMBER_ID": "PNID-ENV", "WHATSAPP_ACCESS_TOKEN": "TEST-TOKEN-NOT-REAL",
       "WHATSAPP_APP_SECRET": "env-secret", "WHATSAPP_VERIFY_TOKEN": "env-verify", "ANTHROPIC_API_KEY": "sk-ant-test-ENV",
       "AGENT_ENABLED": "1", "AGENT_WHATSAPP": "1", "WHATSAPP_OPEN_CHAT": "1", "COMPANY_NAME": "Example Co",
       "MITRA_ACCESS_KEY": "demo-key-123"}
os.environ.update(ENV)
import httpx
from fastapi.testclient import TestClient
from app import claude_usage, db, whatsapp
import index

assert db.HOSTED and whatsapp.INLINE, "on Vercel the bot must reply inside the request"
NS = types.SimpleNamespace
def guard(url, *a, **k):
    raise AssertionError(f"network call in a test: {url}")
httpx.post = guard
httpx.get = guard

calls, fail = [], [False]
class FakeMessages:
    def create(self, **kw):
        calls.append(kw)
        if fail[0]:
            raise RuntimeError("Claude is down (test)")
        out = {"intent": "greeting", "name": "", "email": "", "role": "", "reply": "Hello! Have you applied for a role with us?"}
        return NS(content=[NS(type="text", text=json.dumps(out))], stop_reason="end_turn", model=kw["model"],
                  _request_id="req_test", usage=NS(input_tokens=400, output_tokens=30, cache_read_input_tokens=0,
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

def hook(c, msg_id, frm, text):
    body = json.dumps({"entry": [{"changes": [{"value": {"messages": [
        {"id": msg_id, "from": frm, "type": "text", "text": {"body": text}}]}}]}]}).encode()
    sig = "sha256=" + hmac.new(b"env-secret", body, hashlib.sha256).hexdigest()
    return c.post("/webhooks/whatsapp", content=body, headers={"x-hub-signature-256": sig, "content-type": "application/json"})

with TestClient(index.app) as c:
    # environment variables win over the (resettable) database on Vercel
    db.set_setting("whatsapp_open_chat", "0")
    db.set_setting("whatsapp_access_token", "old-db-value")
    assert db.get_setting("whatsapp_open_chat") == "1" and db.get_setting("whatsapp_access_token") == "TEST-TOKEN-NOT-REAL"
    assert whatsapp.bot_on() and whatsapp.open_chat_on() and whatsapp.configured()
    assert db.get_setting("whatsapp_bot_model") == "claude-haiku-5-5", "no env var → the database default"

    # Meta's webhook check uses the env verify token and is not behind the access key
    r = c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "env-verify", "hub.challenge": "42"})
    assert r.status_code == 200 and r.text == "42", r.text
    assert c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "x",
                                               "hub.challenge": "42"}).status_code == 403

    fake = FakeMeta()
    whatsapp.set_provider(fake)
    threads = {t.name for t in threading.enumerate()}
    STRANGER = "919000044444"
    r = hook(c, "wamid.h1", STRANGER, "Hi, any jobs?")
    assert r.status_code == 200, r.text
    # the reply was sent before the webhook answered — no background thread was needed
    assert [b for b in fake.sent if b["to"] == STRANGER], fake.sent
    assert not [t for t in {t.name for t in threading.enumerate()} - threads if t.startswith("wa-")]
    assert calls and calls[-1]["model"] == "claude-haiku-5-5"
    # a retry of the same message is ignored
    n = len(fake.sent)
    assert hook(c, "wamid.h1", STRANGER, "Hi, any jobs?").status_code == 200 and len(fake.sent) == n
    # a bad signature is refused
    assert c.post("/webhooks/whatsapp", content=b"{}", headers={"x-hub-signature-256": "sha256=00"}).status_code == 401

    # Claude fails: the webhook still answers 200 (no endless resends) and the error is logged
    fail[0] = True
    r = hook(c, "wamid.h2", STRANGER, "Hello again")
    assert r.status_code == 200, r.text
    assert db.one("SELECT 1 FROM activity_log WHERE action='whatsapp_bot_error'"), "the bot error must be logged"
print("ALL OK")
