"""Schedule-trigger mode (?claim=1): flows poll every 1–3 min with 'List all RSS feed items' instead of the 30-min RSS
trigger. Each pending approval level / outbox item must be handed out exactly once.

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.com); nothing is sent anywhere.
"""
import os, sys
import xml.etree.ElementTree as ET
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import db, workflow as wf, pa_outbox

c = TestClient(app)
T = {"token": "s3cret-feed"}


def items(r):
    assert r.status_code == 200, (r.status_code, r.text[:300])
    return ET.fromstring(r.text).findall("./channel/item")


with c:
    for role, name, email in (("HR", "Hana HR", "hana@example.com"), ("FINANCE", "Faiz Fin", "faiz@example.com"),
                              ("CEO", "Cleo CEO", "cleo@example.com")):
        u = db.one("SELECT id FROM users WHERE role=?", (role,))
        db.update("users", u["id"], {"name": name, "email": email, "active": 1})
    db.set_setting("approval_feed_token", "s3cret-feed"); db.set_setting("approval_feed_on", "1")
    db.set_setting("pa_outbox_on", "1")
    r1 = db.insert("requisitions", {"title": "TEST Claim One", "department": "Technology", "headcount": 1,
                                    "location": "Remote", "status": "jrf_pending"})
    r2 = db.insert("requisitions", {"title": "TEST Claim Two", "department": "Technology", "headcount": 1,
                                    "location": "Remote", "status": "jrf_pending"})
    wf.start_chain("jrf", r1); wf.start_chain("jrf", r2)

    # ---- approvals: one level per poll, never twice
    assert c.get("/webhooks/approvals/feed", params={"token": "bad", "claim": "1"}).status_code == 401
    first = items(c.get("/webhooks/approvals/feed", params={**T, "claim": "1"}))
    assert len(first) == 1, "default limit = 1 level per poll"
    second = items(c.get("/webhooks/approvals/feed", params={**T, "claim": "1"}))
    assert len(second) == 1 and second[0].findtext("guid") != first[0].findtext("guid"), "next poll → the other request"
    assert items(c.get("/webhooks/approvals/feed", params={**T, "claim": "1"})) == [], "nothing left to claim"
    # claimed levels are also out of the plain RSS feed
    assert not [i for i in items(c.get("/webhooks/approvals/feed", params=T)) if "TEST Claim" in i.findtext("title")]

    # loop mode still hands level 2 straight back after a Teams decision, and it's not claimable again
    a1 = first[0].findtext("guid")
    r = c.get(f"/webhooks/approvals/{a1}/decide", params={**T, "loop": "1", "decision": "Approve", "by": "hana@example.com"})
    got = items(r)
    assert got[0].findtext("title").startswith("OK") and len(got) == 2 and "level 2 of 3" in got[1].findtext("title")
    assert items(c.get("/webhooks/approvals/feed", params={**T, "claim": "1"})) == []

    # a level claimed by a run that died is offered again after CLAIM_RELEASE_DAYS
    a2 = second[0].findtext("guid")
    with db.tx() as cx:
        cx.execute("UPDATE approvals SET teams_loop_at='2020-01-01 00:00:00' WHERE id=?", (int(a2),))
    again = items(c.get("/webhooks/approvals/feed", params={**T, "claim": "1"}))
    assert [i.findtext("guid") for i in again] == [a2]

    # ---- outbox: each item once, retried only after CLAIM_RETRY_MIN without a done callback
    ids = [pa_outbox.queue_mail(None, f"p{i}@example.com", f"TEST claim mail {i}", "hello") for i in range(3)]
    got = items(c.get("/webhooks/outbox/mail", params={**T, "claim": "1", "limit": "2"}))
    assert [int(i.findtext("guid")) for i in got] == ids[:2]
    got = items(c.get("/webhooks/outbox/mail", params={**T, "claim": "1"}))
    assert [int(i.findtext("guid")) for i in got] == ids[2:]
    assert items(c.get("/webhooks/outbox/mail", params={**T, "claim": "1"})) == []
    assert items(c.get("/webhooks/outbox/meetings", params={**T, "claim": "1"})) == [], "kinds stay separate"
    assert c.get(f"/webhooks/outbox/{ids[0]}/done", params={**T, "ok": "1"}).status_code == 200
    with db.tx() as cx:
        cx.execute("UPDATE pa_outbox SET claimed_at='2020-01-01 00:00:00' WHERE id IN (?, ?)", (ids[0], ids[1]))
    got = items(c.get("/webhooks/outbox/mail", params={**T, "claim": "1"}))
    assert [int(i.findtext("guid")) for i in got] == [ids[1]], "done item never comes back; stale claim does"

    # plain RSS feed (old trigger mode) unchanged: still lists every queued item
    plain = [int(i.findtext("guid")) for i in items(c.get("/webhooks/outbox/mail", params=T))]
    assert ids[1] in plain and ids[2] in plain and ids[0] not in plain

print("feed claim mode OK")
