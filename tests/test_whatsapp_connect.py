"""Connecting WhatsApp: tunnel guard (only webhooks reachable through ngrok), Graph API version, Check connection.

Throwaway database (MITRA_DB) in safe mode (MITRA_SAFE_MODE=1); Meta is simulated, no network.
"""
import os, sys, types
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
import httpx
from fastapi.testclient import TestClient
from app import agent, db, whatsapp, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

NS = types.SimpleNamespace
real_calls = []
def guard(url, *a, **k):
    real_calls.append(url)
    raise AssertionError(f"network call in a test: {url}")
httpx.post = guard
httpx.get = guard

TUNNEL = {"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https", "Host": "demo.ngrok-free.app"}

with TestClient(app) as c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='HR'")["id"]))

    # ---------------- tunnel guard: pages stay laptop-only, webhooks stay reachable
    assert c.get("/").status_code == 200, "local browser works as before"
    for path in ("/", "/settings?tab=whatsapp", "/candidates", "/whatsapp", "/agent"):
        r = c.get(path, headers=TUNNEL)
        assert r.status_code == 403 and "only be opened on its own laptop" in r.text, (path, r.status_code)
    assert c.get("/", headers={"ngrok-trace-id": "x"}).status_code == 403
    assert c.get("/", headers={"Cf-Connecting-Ip": "203.0.113.7"}).status_code == 403
    assert c.post("/settings", data={"whatsapp_access_token": "x"}, headers=TUNNEL).status_code == 403
    assert db.get_setting("whatsapp_access_token") == "", "a remote POST must not change settings"
    db.set_setting("whatsapp_verify_token", "verify-me")
    r = c.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "77"},
              headers=TUNNEL)
    assert r.status_code == 200 and r.text == "77", "Meta's webhook check must work through the tunnel"
    assert c.post("/webhooks/whatsapp", json={"entry": []}, headers=TUNNEL).status_code == 401, \
        "the webhook is reachable but still refuses unsigned requests"

    # ---------------- Graph API version
    assert db.get_setting("whatsapp_api_version") == whatsapp.API_VERSION == "v25.0"
    db.set_setting("whatsapp_api_version", "v21.0"); whatsapp.init()
    assert db.get_setting("whatsapp_api_version") == "v25.0", "the retired first default is upgraded"
    db.set_setting("whatsapp_api_version", "v24.0"); whatsapp.init()
    assert db.get_setting("whatsapp_api_version") == "v24.0", "a version the owner chose is kept"
    db.set_setting("whatsapp_api_version", "v25.0")

    # ---------------- Check connection
    ok, msg = whatsapp.check_connection()
    assert not ok and "Phone number ID" in msg
    db.set_setting("whatsapp_phone_number_id", "1000000000001")
    db.set_setting("whatsapp_access_token", "TEST-TOKEN-NOT-REAL")
    ok, msg = whatsapp.check_connection()
    assert not ok and "Safe mode" in msg and not real_calls, "the real provider is never contacted in tests"

    class FakeMeta(whatsapp.MetaCloudProvider):
        offline = True
        def __init__(self, reply, status=200):
            self.reply, self.status, self.urls = reply, status, []
        def _get(self, url):
            self.urls.append(url)
            return NS(status_code=self.status, text="", json=lambda: self.reply)

    fake = FakeMeta({"display_phone_number": "+1 555-000-0000", "verified_name": "Example Co", "quality_rating": "GREEN",
                     "id": "1000000000001"})
    whatsapp.set_provider(fake)
    ok, msg = whatsapp.check_connection()
    assert ok and "+1 555-000-0000" in msg and "Example Co" in msg and "app secret still missing" in msg, msg
    assert fake.urls[-1].startswith("https://graph.facebook.com/v25.0/1000000000001?fields="), fake.urls[-1]
    db.set_setting("whatsapp_app_secret", "test-secret")
    ok, msg = whatsapp.check_connection()
    assert ok and "app secret" not in msg
    # the Settings button
    r = c.post("/settings/test/whatsapp_check", follow_redirects=False)
    assert r.status_code == 303 and "tab=whatsapp" in r.headers["location"] and "msg=" in r.headers["location"], r.headers["location"]
    # an expired token gets a plain-language hint
    whatsapp.set_provider(FakeMeta({"error": {"code": 190, "message": "Error validating access token"}}, status=401))
    ok, msg = whatsapp.check_connection()
    assert not ok and "expired" in msg, msg
    r = c.post("/settings/test/whatsapp_check", follow_redirects=False)
    assert "err=" in r.headers["location"] and "tab=whatsapp" in r.headers["location"]
    page = c.get("/settings?tab=whatsapp").text
    assert "check connection" in page and "/settings/test/whatsapp_check" in page and "ngrok" in page and "TEST-TOKEN-NOT-REAL" not in page

    assert not real_calls
print("whatsapp connect ok")
