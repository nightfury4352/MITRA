"""Vercel (hosted) mode: password gate, own-key APIs untouched, no background threads, new logo.

Throwaway database (MITRA_DB from the test runner), safe mode. VERCEL is set only inside this process.
"""
import base64, os, sys, threading
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
os.environ["VERCEL"] = "1"
os.environ.pop("MITRA_ACCESS_KEY", None)
from fastapi.testclient import TestClient
from app import db
import index

assert db.HOSTED and db.DB_PATH == os.environ["MITRA_DB"], "an explicit MITRA_DB wins over /tmp"
before = {t.name for t in threading.enumerate()}
c = TestClient(index.app)
with c:
    r = c.get("/"); assert r.status_code == 503 and "MITRA_ACCESS_KEY" in r.text
    os.environ["MITRA_ACCESS_KEY"] = "demo-key-123"
    assert c.get("/").status_code == 401 and "Basic" in c.get("/").headers["www-authenticate"]
    H = lambda pw: {"Authorization": "Basic " + base64.b64encode(f"anyone:{pw}".encode()).decode()}
    assert c.get("/", headers=H("wrong")).status_code == 401
    r = c.get("/", headers=H("demo-key-123"))
    assert r.status_code == 200 and '<span class="mit">MIT</span>RA' in r.text
    assert c.get("/static/style.css", headers=H("demo-key-123")).status_code == 200
    assert c.get("/api/copilot/v1/me").json()["error"] == "api_off", "Copilot API uses its own key, not the password"
    assert c.get("/webhooks/whatsapp").status_code == 403, "Meta's webhook check is not behind the password"
    new = {t.name for t in threading.enumerate()} - before
    assert not [n for n in new if "poll" in n.lower() or "agent" in n.lower() or "inbox" in n.lower()], new
print("ALL OK")
