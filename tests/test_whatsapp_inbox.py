"""WhatsApp inbox: unmatched numbers → assign to a candidate (+ link the number), move a misrouted message,
dismiss spam, export a chat. Nothing is ever sent.

Throwaway database (MITRA_DB) in safe mode; every person and number is made up.
"""
import os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
from fastapi.testclient import TestClient
from app import db, whatsapp
from app.main import app

c = TestClient(app)
sent = []
whatsapp._deliver = lambda *a, **k: sent.append(a)  # must never be called in this test


def inbound(phone, text, mid):
    whatsapp.handle_message({"id": mid, "from": phone, "text": text, "kind": "text"})


with c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='HR'")["id"]))
    job = db.insert("jobs", {"title": "Java Backend Developer", "department": "Technology"})
    def cand(name, phone):
        cid = db.insert("candidates", {"name": name, "email": f"{name.split()[0].lower()}@example.com", "phone": phone})
        return db.insert("applications", {"candidate_id": cid, "job_id": job, "stage": "contacted"})
    tara, vik, uma = cand("Tara Example", "+91 90000 00011"), cand("Vik Example", "+91 90000 00022"), cand("Uma Example", "+91 90000 00033")
    whatsapp.set_consent(tara, "+91 90000 00011", True, "test")
    wes = cand("Wes Example", "+91 90000 00044")
    whatsapp.set_consent(uma, "+91 90000 00044", True, "test")       # same number on two applications
    whatsapp.set_consent(wes, "+91 90000 00044", True, "test")

    # ------------------------------------------------ unmatched numbers
    inbound("919000000099", "Hi, this is Tara, my new number", "w1")
    inbound("919000000099", "Any update?", "w2")
    inbound("919000000022", "Hello, Vik here", "w3")              # Vik's resume number, but no consent yet
    inbound("911111111111", "WIN A PRIZE", "w4")
    data = whatsapp.inbox()
    assert data["counts"]["unknown_numbers"] == 3 and data["counts"]["unknown_messages"] == 4
    g = {x["phone"]: x for x in data["unknown"]}
    assert [s["id"] for s in g["919000000022"]["suggest"]] == [vik], "same number on the resume is suggested"
    page = c.get("/whatsapp")
    assert page.status_code == 200 and "Unmatched messages" in page.text and "Hi, this is Tara" in page.text
    assert "Same number on the resume" in page.text
    assert 'title="Unmatched messages">3<' in page.text, "nav pill shows unmatched numbers"

    # assign + link: messages move, next message from that number arrives in Tara's chat
    r = c.post("/whatsapp/assign", data={"phone": "919000000099", "application_id": tara, "link_number": "1"}, follow_redirects=False)
    assert r.status_code in (302, 303) and f"/applications/{tara}" in r.headers["location"]
    assert db.one("SELECT COUNT(*) n FROM wa_messages WHERE application_id=?", (tara,))["n"] == 2
    assert whatsapp.conversation(tara)["phone"] == "919000000099"
    inbound("919000000099", "Third message", "w5")
    assert db.one("SELECT application_id FROM wa_messages WHERE provider_msg_id='w5'")["application_id"] == tara

    # assign WITHOUT consent (Vik): kept in Vik's chat, never processed — even a YES doesn't opt in
    c.post("/whatsapp/assign", data={"phone": "919000000022", "application_id": vik, "link_number": "1"})
    inbound("919000000022", "YES", "w6")
    assert db.one("SELECT application_id FROM wa_messages WHERE provider_msg_id='w6'")["application_id"] == vik
    assert not whatsapp.conversation(vik)["opted_in"], "no consent → YES must not opt in"
    assert db.one("SELECT 1 FROM agent_actions WHERE entity_id=? AND summary LIKE '%consent isn''t ticked%'", (vik,))

    # bad requests
    r = c.post("/whatsapp/assign", data={"phone": "919000000099", "application_id": tara}, follow_redirects=False)
    assert "err=" in r.headers["location"], "nothing left to assign"

    # ------------------------------------------------ shared number: move a misrouted reply
    inbound("919000000044", "This is Uma, about my interview", "w7")
    m = db.one("SELECT * FROM wa_messages WHERE provider_msg_id='w7'")
    wrong = m["application_id"]; right = uma if wrong == wes else wes
    assert wrong in (uma, wes)
    assert "number shared by 2 chats" in c.get("/whatsapp").text
    c.post(f"/whatsapp/messages/{m['id']}/move", data={"application_id": right})
    assert db.one("SELECT application_id FROM wa_messages WHERE id=?", (m["id"],))["application_id"] == right
    assert db.one("SELECT 1 FROM activity_log WHERE action='whatsapp_message_moved' AND entity_id=?", (wrong,))

    # ------------------------------------------------ dismiss spam
    c.post("/whatsapp/dismiss", data={"phone": "911111111111"})
    assert not db.one("SELECT 1 FROM wa_messages WHERE phone='911111111111'")
    assert whatsapp.inbox()["counts"]["unknown_numbers"] == 0
    assert "Every message belongs to a candidate" in c.get("/whatsapp").text

    # ------------------------------------------------ search + export + candidate page
    assert "Vik Example" in c.get("/whatsapp", params={"q": "vik"}).text
    assert "Tara Example" not in c.get("/whatsapp", params={"q": "vik"}).text.split("Candidate chats")[1]
    ex = c.get(f"/applications/{tara}/whatsapp/export.txt")
    assert ex.status_code == 200 and "attachment" in ex.headers["content-disposition"]
    assert "Candidate: Hi, this is Tara, my new number" in ex.text and "Third message" in ex.text
    ap = c.get(f"/applications/{tara}").text
    assert "Download the complete chat" in ap and "Wrong candidate?" in ap

    # a recruiter-only page
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='CEO'")["id"]))
    assert c.get("/whatsapp").status_code == 403
    assert not sent, "the inbox must never send anything"
print("ALL OK")
