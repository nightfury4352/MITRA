"""Approvals for a Standard-only Power Automate licence: RSS feed of pending approvals + RSS-style decision URL.

Throwaway database (MITRA_DB) in safe mode; every person is made up (@example.com); nothing is sent anywhere.
"""
import os, sys
import xml.etree.ElementTree as ET
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\run_tests.ps1"
from fastapi.testclient import TestClient
from app.main import app
from app import db, workflow as wf

c = TestClient(app)


def items(xml):
    return ET.fromstring(xml).findall("./channel/item")


with c:
    for role, name, email in (("HR", "Hana HR", "hana@example.com"), ("FINANCE", "Faiz Fin", "faiz@example.com"),
                              ("CEO", "Cleo CEO", "cleo@example.com")):
        u = db.one("SELECT id FROM users WHERE role=?", (role,))
        db.update("users", u["id"], {"name": name, "email": email, "active": 1})
    rid = db.insert("requisitions", {"title": "TEST Bridge Engineer", "department": "Technology", "headcount": 1,
                                     "location": "Remote", "budget_min": "10 LPA", "budget_max": "12 LPA", "status": "jrf_pending"})
    wf.start_chain("jrf", rid)
    tunnel = {"ngrok-skip-browser-warning": "1", "X-Forwarded-For": "1.2.3.4", "X-Forwarded-Host": "x.ngrok-free.dev"}

    # off by default
    assert db.get_setting("approval_feed_on") == "0"
    assert c.get("/webhooks/approvals/feed", params={"token": "x"}).status_code == 404

    db.set_setting("approval_feed_token", "s3cret-feed"); db.set_setting("approval_feed_on", "1")
    # this test covers the full chain incl. the optional approvals (owner switched them off by default on 27 Nov 2026)
    db.set_setting("approval_feed_types", "jrf,job_post,candidate_hr,panel,rfa")
    db.set_setting("candidate_hr_approval", "1"); db.set_setting("panel_approval", "1")
    assert c.get("/webhooks/approvals/feed", params={"token": "wrong"}).status_code == 401
    assert c.get("/webhooks/approvals/feed").status_code == 401
    assert c.get("/webhooks/approvals/feed", params={"token": "••••••••"}).status_code == 401, "masked secret → 401, not 500"

    def feed():
        r = c.get("/webhooks/approvals/feed", params={"token": "s3cret-feed"}, headers=tunnel)
        assert r.status_code == 200 and "rss" in r.headers["content-type"], (r.status_code, r.text[:300])
        return items(r.text)

    def mine():
        return [i for i in feed() if "TEST Bridge Engineer" in i.findtext("title")]

    def decide(apid, **q):
        r = c.get(f"/webhooks/approvals/{apid}/decide", params={"token": "s3cret-feed", **q}, headers=tunnel)
        assert r.status_code == 200, r.text[:300]
        return items(r.text)[0].findtext("title")

    # pubDate = first time the feed handed the item out (not its creation time) and stable after that, so the
    # RSS trigger (which reads a ~30 min cached copy) still sees it as new on the refresh that first shows it
    with db.tx() as cx:
        cx.execute("UPDATE approvals SET pending_since='2026-01-01 09:00:00' WHERE entity_type='jrf' AND entity_id=?", (rid,))
    first = mine()[0].findtext("pubDate")
    assert "2026" in first and "01 Jan" not in first, first
    assert mine()[0].findtext("pubDate") == first, "date must not move on later fetches"
    it = mine(); assert len(it) == 1, "one item per pending level"
    assert "level 1 of 3" in it[0].findtext("title") and "hana@example.com" in [x.text for x in it[0].findall("category")]
    assert "10 LPA" in it[0].findtext("description")
    a1 = it[0].findtext("guid")

    # unknown decision and bad token are not recorded
    assert decide(a1, decision="maybe").startswith("NOT RECORDED")
    r = c.get(f"/webhooks/approvals/{a1}/decide", params={"token": "nope", "decision": "Approve"}); assert r.status_code == 401
    assert mine()[0].findtext("guid") == a1

    # level 1 â†’ 2 â†’ 3 with Teams-style outcomes
    assert decide(a1, decision="Approve", by="hana@example.com", comments="ok").startswith("OK")
    it = mine(); assert "level 2 of 3" in it[0].findtext("title") and "faiz@example.com" in [x.text for x in it[0].findall("category")]
    a2 = it[0].findtext("guid"); assert a2 != a1
    t = decide(a1, decision="Approve")
    assert t.startswith("ALREADY DECIDED: Already approved by hana@example.com"), t
    assert "changed nothing" in t, "an old level cannot be decided twice"
    # level 2 approved in the MITRA PORTAL first → the later Teams answer for it changes nothing and says so
    fin = db.one("SELECT * FROM users WHERE role='FINANCE'")
    c.cookies.set("uid", str(fin["id"]))
    r = c.post(f"/approvals/{a2}/decide", data={"decision": "approve", "comments": "ok in portal"}, follow_redirects=False)
    assert r.status_code in (200, 303), r.status_code
    assert db.one("SELECT status FROM approvals WHERE id=?", (int(a2),))["status"] == "approved"
    t = decide(a2, decision="Reject", by="faiz@example.com")
    assert t.startswith("ALREADY DECIDED: Already approved by ") and fin["name"] in t, t
    assert db.one("SELECT status FROM approvals WHERE id=?", (int(a2),))["status"] == "approved", "portal decision stands"
    assert db.one("SELECT 1 FROM activity_log WHERE action='teams_answer_ignored'")
    assert "level 3 of 3" in mine()[0].findtext("title"), "the chain moved on from the portal decision"
    a3 = mine()[0].findtext("guid")
    assert decide(a3, decision="Approve", by="cleo@example.com").startswith("OK")
    assert mine() == []
    assert all(r["status"] == "approved" for r in wf.chain("jrf", rid))
    assert db.one("SELECT 1 FROM activity_log WHERE action='approval_via_power_automate'")

    # a reject via the feed
    rid2 = db.insert("requisitions", {"title": "TEST Bridge Engineer 2", "headcount": 1, "status": "jrf_pending"})
    wf.start_chain("jrf", rid2)
    b1 = [i for i in feed() if "TEST Bridge Engineer 2" in i.findtext("title")][0].findtext("guid")
    assert decide(b1, decision="Reject", comments="no budget").startswith("OK")
    assert [r["status"] for r in wf.chain("jrf", rid2)][0] == "rejected"

    # loop mode: the decide reply carries the next level, which then stays out of the feed (no 2nd Teams card)
    rid3 = db.insert("requisitions", {"title": "TEST Loop Role", "headcount": 1, "status": "jrf_pending"})
    wf.start_chain("jrf", rid3)
    loopers = lambda: [i for i in feed() if "TEST Loop Role" in i.findtext("title")]
    l1 = loopers()[0].findtext("guid")

    def decide_loop(apid, d):
        r = c.get(f"/webhooks/approvals/{apid}/decide", params={"token": "s3cret-feed", "decision": d, "loop": "1",
                                                                 "by": "x@example.com"}, headers=tunnel)
        assert r.status_code == 200, r.text[:300]
        return items(r.text)

    res = decide_loop(l1, "Approve")
    assert len(res) == 2 and res[0].findtext("title").startswith("OK") and "Next:" in res[0].findtext("title")
    l2 = res[1].findtext("guid"); assert l2 != l1 and "level 2 of 3" in res[1].findtext("title")
    assert "faiz@example.com" in [x.text for x in res[1].findall("category")]
    assert loopers() == [], "handed to the running flow → not in the feed again"
    res = decide_loop(l2, "Approve"); l3 = res[1].findtext("guid"); assert "level 3 of 3" in res[1].findtext("title")
    res = decide_loop(l3, "Approve"); assert len(res) == 1 and res[0].findtext("title").startswith("OK"), "chain done → loop ends"
    assert all(r["status"] == "approved" for r in wf.chain("jrf", rid3))
    # a reject ends the loop; a stale card answer neither records nor hands out anything
    rid4 = db.insert("requisitions", {"title": "TEST Loop Role 4", "headcount": 1, "status": "jrf_pending"})
    wf.start_chain("jrf", rid4)
    m1 = [i for i in feed() if "TEST Loop Role 4" in i.findtext("title")][0].findtext("guid")
    assert len(decide_loop(m1, "Reject")) == 1
    assert len(decide_loop(m1, "Approve")) == 1
    # without loop=1 (old flow design) nothing is held back from the feed
    rid5 = db.insert("requisitions", {"title": "TEST Loop Role 5", "headcount": 1, "status": "jrf_pending"})
    wf.start_chain("jrf", rid5)
    n1 = [i for i in feed() if "TEST Loop Role 5" in i.findtext("title")][0].findtext("guid")
    assert decide(n1, decision="Approve").startswith("OK")
    assert [i for i in feed() if "TEST Loop Role 5" in i.findtext("title")], "level 2 still comes via the feed"

    # switching off hides it again
    db.set_setting("approval_feed_on", "0")
    assert c.get("/webhooks/approvals/feed", params={"token": "s3cret-feed"}).status_code == 404
    assert c.get(f"/webhooks/approvals/{a1}/decide", params={"token": "s3cret-feed", "decision": "Approve"}).status_code == 404

    # settings page shows the card; the token is a secret
    admin = db.one("SELECT * FROM users WHERE role='ADMIN'"); c.cookies.set("uid", str(admin["id"]))
    page = c.get("/settings?tab=linkedin").text
    assert "approvals-rss" in page and "Start and wait for an approval" in page
print("approval bridge OK")

# RFA cards carry every candidate detail (owner, 27 Nov 2026); other candidate approvals still don't by default
with c:
    db.set_setting("approval_feed_on", "1")
    cid = db.insert("candidates", {"name": "Zed Fictional", "email": "zed@example.com", "phone": "+10000000000"})
    jid = db.insert("jobs", {"title": "TEST Bridge Job", "status": "open"})
    aid = db.insert("applications", {"candidate_id": cid, "job_id": jid, "stage": "selected"})
    db.insert("approvals", {"entity_type": "rfa", "entity_id": aid, "level": 1, "approver_role": "HR", "status": "pending",
                            "pending_since": db.now()})
    xml = c.get("/webhooks/approvals/feed", params={"token": "s3cret-feed"}).text
    assert "RFA" in xml and "Zed Fictional" in xml and "zed@example.com" in xml and "+10000000000" in xml, xml[-800:]
    db.execute("DELETE FROM approvals WHERE entity_type='rfa' AND entity_id=?", (aid,))
    db.insert("approvals", {"entity_type": "candidate_hr", "entity_id": aid, "level": 1, "approver_role": "HR",
                            "status": "pending", "pending_since": db.now()})
    xml = c.get("/webhooks/approvals/feed", params={"token": "s3cret-feed"}).text
    assert "Zed Fictional" not in xml and "zed@example.com" not in xml, "non-RFA candidate approvals stay without details"
print("RFA details in feed / others without OK")
