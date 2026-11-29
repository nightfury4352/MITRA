"""Owner's list of 29 Nov 2026:
- HR deletes a drafted or raised JRF (approved ones only via Admin settings)
- the candidate-portal sign-in (URL, user name, password) goes out when HR shortlists: in the shortlist email, and on
  WhatsApp — at once if the candidate already said YES, otherwise right after they reply YES

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.test); WhatsApp is a fake provider."""
import os, sys
from types import SimpleNamespace as NS
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, db, insights, portal, whatsapp, workflow as wf, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
insights.start_loop = lambda: None
from app.main import app


class FakeMeta(whatsapp.MetaCloudProvider):
    name, label, offline = "fake", "Fake (tests)", True
    def __init__(self):
        self.sent = []
    def _post(self, url, body):
        self.sent.append(body)
        return NS(status_code=200, text="", json=lambda: {"messages": [{"id": f"wamid.out{len(self.sent)}"}]})


texts = lambda f: [b["text"]["body"] for b in f.sent if b["type"] == "text"]

with TestClient(app) as c:
    hr = db.one("SELECT id FROM users WHERE role='HR' ORDER BY id")["id"]
    hod = db.one("SELECT id FROM users WHERE role='HOD' ORDER BY id")["id"]
    c.cookies.set("uid", str(hr))

    # ---------------- delete JRFs
    draft = db.insert("requisitions", {"title": "TEST Draft JRF", "status": "submitted"})
    raised = db.insert("requisitions", {"title": "TEST Raised JRF", "status": "jrf_pending"})
    wf.start_chain("jrf", raised, "test")
    done = db.insert("requisitions", {"title": "TEST Approved JRF", "status": "approved"})
    page = c.get("/requisitions").text
    assert f'/requisitions/{draft}/delete' in page and f'/requisitions/{raised}/delete' in page and f'/requisitions/{done}/delete' not in page
    assert "Delete JRF" in c.get(f"/requisitions/{raised}").text
    c.cookies.set("uid", str(hod))
    assert c.post(f"/requisitions/{draft}/delete", follow_redirects=False).status_code == 403
    c.cookies.set("uid", str(hr))
    for rid in (draft, raised):
        r = c.post(f"/requisitions/{rid}/delete", follow_redirects=False)
        assert "msg=" in r.headers["location"] and not db.one("SELECT 1 FROM requisitions WHERE id=?", (rid,))
    assert not db.one("SELECT 1 FROM approvals WHERE entity_type='jrf' AND entity_id=?", (raised,)), "its approvals go too"
    r = c.post(f"/requisitions/{done}/delete", follow_redirects=False)
    assert "err=" in r.headers["location"] and db.one("SELECT 1 FROM requisitions WHERE id=?", (done,))

    # ---------------- portal sign-in at shortlist
    for k, v in {"whatsapp_phone_number_id": "PNID1", "whatsapp_access_token": "TEST-TOKEN-NOT-REAL", "whatsapp_app_secret": "s",
                 "whatsapp_message_mode": "text", "approval_feed_token": "pa-secret", "pa_outbox_on": "1",
                 "public_base_url": "https://example-tunnel.test", "company_name": "Example Co"}.items():
        db.set_setting(k, v)
    fake = FakeMeta(); whatsapp.set_provider(fake)
    jid = db.insert("jobs", {"title": "TEST Java Developer", "status": "open"})
    cid = db.insert("candidates", {"name": "Meena Portaltest", "email": "meena@example.test", "phone": "+91 90000 00021"})
    aid, _ = zoho.ensure_application(cid, jid, "test")
    r = c.post(f"/applications/{aid}/stage", data={"stage": "shortlisted"}, follow_redirects=False)
    row = portal.for_app(aid)
    assert row and row["active"] and row["username"] == "meenaportaltest" and row["sent_at"] and not row["wa_sent_at"]
    mail = db.one("SELECT * FROM emails WHERE application_id=? AND kind='shortlist_details'", (aid,))
    assert "https://example-tunnel.test/portal/login" in mail["body"] and "User name: meenaportaltest" in mail["body"]
    assert mail["body"].index("portal/login") < mail["body"].index("Best regards"), "sign-in sits above the signature"
    assert db.one("SELECT COUNT(*) n FROM emails WHERE application_id=?", (aid,))["n"] == 1, "one email, not two"
    assert not any("portal/login" in t for t in texts(fake)), "no WhatsApp sign-in before YES"
    # candidate replies YES → sign-in on WhatsApp, once
    whatsapp.handle_message({"id": "wamid.in1", "from": "919000000021", "text": "YES", "kind": "text"})
    sent = [t for t in texts(fake) if "portal/login" in t]
    assert len(sent) == 1 and "meenaportaltest" in sent[0] and portal.for_app(aid)["wa_sent_at"]
    whatsapp.handle_message({"id": "wamid.in2", "from": "919000000021", "text": "yes", "kind": "text"})
    assert len([t for t in texts(fake) if "portal/login" in t]) == 1
    # proceed later: no second portal email
    from app.main import _proceed
    db.update("applications", aid, {"stage": "interview_1"})
    u = db.one("SELECT * FROM users WHERE id=?", (hr,))
    _proceed(aid, u)
    assert not db.one("SELECT 1 FROM emails WHERE application_id=? AND kind='portal_access'", (aid,))

    # already opted in → WhatsApp sign-in goes straight away with the shortlist
    cid2 = db.insert("candidates", {"name": "Ravi Optedin", "email": "ravi@example.test", "phone": "+91 90000 00022"})
    aid2, _ = zoho.ensure_application(cid2, jid, "test")
    whatsapp.set_consent(aid2, "919000000022", True, "test")
    whatsapp._conv_update(aid2, opted_in=1, opted_in_at=db.now(), last_inbound_at=db.now())
    c.post(f"/applications/{aid2}/stage", data={"stage": "shortlisted"})
    assert any("raviopted in".replace(" ", "") in t and "portal/login" in t for t in texts(fake)), texts(fake)[-2:]

print("OK JRF delete / portal sign-in at shortlist + after YES")
