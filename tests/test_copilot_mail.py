"""Email via a Copilot Studio agent flow (27 Nov 2026): every MITRA email → HTTP POST → Outlook "Send an email (V2)".

Throwaway database (MITRA_DB) in safe mode; the HTTP call is faked; addresses are made up (@example.test)."""
import os, sys, json
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, db, insights, mailer, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app

c = TestClient(app)
with c:
    assert db.get_setting("email_via_copilot") == "0" and not mailer.copilot_ok(), "OFF by default"
    assert mailer.default_channel() != "copilot"

    # settings page shows the switch; the URL is stored like a secret (masked)
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    c.cookies.set("uid", str(admin["id"]))
    url = "https://example.test/flow/mail?sig=SECRET-NOT-REAL"
    assert c.post("/settings", data={"email_via_copilot": "1", "copilot_mail_flow_url": url, "_anchor": "?tab=email"},
                  follow_redirects=False).status_code == 303
    page = c.get("/settings", params={"tab": "email"}).text
    assert "Email via Copilot Studio" in page and "SECRET-NOT-REAL" not in page
    assert mailer.copilot_ok() and mailer.default_channel() == "copilot"

    # safe mode: nothing is posted, stored as logged
    st, err = mailer.send(None, "boss@example.test", "TEST subject", "Hello\nworld", "pa")
    row = db.one("SELECT * FROM emails ORDER BY id DESC")
    assert st == "logged" and row["channel"] == "copilot" and row["status"] == "logged", row

    # real path with a faked flow: payload shape, attachments, success and failure
    import httpx
    calls = []

    class R:
        def __init__(self, code, text="ok"):
            self.status_code, self.text = code, text

    answer = {"code": 200}
    httpx.post = lambda u, json=None, headers=None, timeout=None: (calls.append((u, json, headers)), R(answer["code"], "done"))[1]
    mailer.safe_mode = lambda: False
    st, err = mailer.send(None, "a@example.test, b@example.test", "Interview", "Line 1\nLine 2", "smtp",
                          attachments=[("invite.ics", b"BEGIN:VCALENDAR", "text/calendar")])
    assert st == "sent" and err is None
    u, body, headers = calls[-1]
    assert u == url and headers["X-MITRA-Event"] == "mail.send"
    assert body["to"] == "a@example.test;b@example.test" and body["subject"] == "Interview"
    assert "<br>" in body["body_html"] or "<p" in body["body_html"]
    assert body["attachments"][0]["name"] == "invite.ics" and body["attachments"][0]["content_base64"]
    assert db.one("SELECT status FROM emails WHERE id=?", (body["email_id"],))["status"] == "sent"
    answer["code"] = 502
    st, err = mailer.send(None, "a@example.test", "X", "Y", "pa")
    assert st == "failed" and "502" in err
    assert db.one("SELECT status FROM flow_events WHERE event='mail.send' ORDER BY id DESC")["status"] == "error"

    # the weekly report uses it too
    db.set_setting("report_weekly_to", "boss@example.test")
    answer["code"] = 200
    n, err = insights.send_weekly("tester")
    assert n == 1 and calls[-1][1]["subject"].startswith("MITRA weekly hiring report")

    # switched OFF again → old behaviour
    db.set_setting("email_via_copilot", "0")
    assert mailer.default_channel() != "copilot"
print("copilot mail OK")
