"""WhatsApp template check (Settings → WhatsApp → Check connection): reads the templates' status from Meta (simulated)
and says whether the opt-in / follow-up templates are approved, in the right language, with the 3 variables MITRA sends.
Throwaway database, safe mode, no real provider, no candidate data."""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import agent, db, whatsapp, zoho
zoho.start_poller = lambda: None
agent.start_loop = lambda: None
from app.main import app

with TestClient(app):
    pass  # startup creates the throwaway database's tables


class FakeMeta(whatsapp.Provider):
    offline = True

    def __init__(self, rows):
        self.rows = rows

    def templates(self):
        return self.rows

    def configured(self):
        return True


def tpl(name, status="APPROVED", lang="en", body="Hi {{1}}, this is {{2}} about {{3}}."):
    return {"name": name, "status": status, "language": lang, "components": [{"type": "BODY", "text": body}]}


whatsapp.set_provider(FakeMeta([tpl("mitra_optin"), tpl("mitra_followup")]))
ok, text = whatsapp.template_status()
assert ok and "mitra_optin (en): APPROVED" in text and "mitra_followup (en): APPROVED" in text, text

# Meta's approved wording is kept in MITRA and used (variables filled) for what the chat stores
assert db.get_setting("whatsapp_template_body_optin") == "Hi {{1}}, this is {{2}} about {{3}}."
assert db.get_setting("whatsapp_template_status_optin") == "APPROVED"
db.set_setting("company_name", "Test Co")
jid = db.insert("jobs", {"title": "TEST Analyst"})
cid = db.insert("candidates", {"name": "Tara Test", "phone": "+91 90000 00001"})
aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "shortlisted"})
params, text = whatsapp._template_params(aid, "optin")
assert params == ["Tara", "Test Co", "TEST Analyst"] and text == "Hi Tara, this is Test Co about TEST Analyst.", text
with TestClient(app) as c:
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'")
    c.cookies.set("uid", str(admin["id"]))
    page = c.get("/settings?tab=whatsapp").text
    assert "APPROVED in Meta" in page and "this is {{2}} about {{3}}" in page

# candidates never mix: a number shared by two DIFFERENT candidates stops automatic saving (bot hands over);
# one candidate with two applications on the same number is fine
jid2 = db.insert("jobs", {"title": "TEST Second Job"})
aid_same = db.insert("applications", {"candidate_id": cid, "job_id": jid2, "stage": "shortlisted"})
whatsapp.set_consent(aid, "919000000001", True, "test")
whatsapp.set_consent(aid_same, "919000000001", True, "test")
assert not whatsapp.shared_number(aid), "same person, two applications"
other = db.insert("candidates", {"name": "Omar Other", "phone": "+91 90000 00001"})
aid_other = db.insert("applications", {"candidate_id": other, "job_id": jid, "stage": "shortlisted"})
whatsapp.set_consent(aid_other, "919000000001", True, "test")
assert whatsapp.shared_number(aid) and whatsapp.shared_number(aid_other), "two people on one number"
# answers are saved on that application only
whatsapp._save_details(aid, whatsapp._app(aid), {"notice_period_days": 30, "expected_ctc": "20 LPA"})
assert db.one("SELECT expected_ctc FROM applications WHERE id=?", (aid,))["expected_ctc"] == "20 LPA"
assert not db.one("SELECT expected_ctc FROM applications WHERE id=?", (aid_other,))["expected_ctc"]

whatsapp.set_provider(FakeMeta([tpl("mitra_optin", status="PENDING"), tpl("mitra_followup", body="Hi {{1}}")]))
ok, text = whatsapp.template_status()
assert not ok and "PENDING" in text and "has 1 variables" in text, text

whatsapp.set_provider(FakeMeta([tpl("mitra_optin", lang="en_US")]))
ok, text = whatsapp.template_status()
assert not ok and "language differs" in text and "mitra_followup: not found" in text, text
print("WhatsApp template check OK")
