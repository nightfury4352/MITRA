"""Approvals in Teams / Outlook with Power Automate's STANDARD connectors only (no Premium HTTP trigger).

Power Automate side (all Standard connectors, works with a Microsoft 365 / Office 365 licence):
  1. RSS  "When a feed item is published"  → polls  GET /webhooks/approvals/feed?token=…
     One feed item per pending approval level (guid = the approval id, published = when it became pending).
     The approvers' emails are the item's categories.
  2. Approvals "Start and wait for an approval" (Approve/Reject) → Teams + Outlook.
  3. RSS  "List all RSS feed items"  → GET /webhooks/approvals/{id}/decide?loop=1&token=…&decision=…&by=…&comments=…
     MITRA records the decision and answers with an RSS feed: item 1 = the result; with loop=1, item 2 = the next
     level of the same request (handed straight back, kept out of the feed).
  The live flow (26 Nov 2026): trigger → Initialize variable `item` = triggerBody() → Do until empty(item)
  [approval (title/assignedTo/details from `item`) → decide → Teams Flow-bot message → Set `item` = the non-"decision-"
  item or {}]. Only level 1 waits for the RSS poll (~30 min); later levels follow within seconds.

Both URLs sit under /webhooks/ (the only paths the ngrok tunnel guard lets through) and need the secret
`approval_feed_token`. The whole bridge is OFF unless `approval_feed_on` = 1 (Settings → LinkedIn & Microsoft).
"""
import hmac
from datetime import datetime, timedelta
from email.utils import format_datetime
from xml.sax.saxutils import escape

from . import db


def enabled():
    return db.get_setting("approval_feed_on", "0") == "1" and bool(db.get_setting("approval_feed_token"))


def token_ok(token):
    expected = db.get_setting("approval_feed_token") or ""
    return enabled() and bool(token) and hmac.compare_digest(str(token).encode("utf8"), expected.encode("utf8"))


def _rfc822(local_ts):
    """MITRA stores local time; RSS needs a real timezone so Power Automate doesn't see items as 'future'."""
    try:
        dt = datetime.strptime(local_ts or "", "%Y-%m-%d %H:%M:%S").astimezone()
    except ValueError:
        dt = datetime.now().astimezone()
    return format_datetime(dt)


def _rss(title, items, base):
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', '<rss version="2.0"><channel>',
             f"<title>{escape(title)}</title><link>{escape(base or 'http://localhost')}</link>",
             "<description>MITRA approvals</description>"]
    for it in items:
        parts.append("<item>")
        parts.append(f'<guid isPermaLink="false">{escape(it["guid"])}</guid>')
        parts.append(f"<title>{escape(it['title'])}</title>")
        parts.append(f"<link>{escape(it['link'])}</link>")
        parts.append(f"<description>{escape(it['description'])}</description>")
        parts.append(f"<pubDate>{it['pubDate']}</pubDate>")
        for cat in it.get("categories", []):
            parts.append(f"<category>{escape(cat)}</category>")
        parts.append("</item>")
    parts.append("</channel></rss>")
    return "".join(parts)


def first_seen(table, rows):
    """pubDate = when Power Automate FIRST got the item, not when it was created.

    Microsoft's RSS connector caches a feed for ~30 minutes, while its trigger checks that cache every minute and fires
    only for items published after its previous check. An item dated by its creation time is therefore already "old"
    when the cache refreshes and is silently skipped (seen 26 Nov 2026: JRF approvals never reached Teams). Dating it
    by the first fetch makes it new on exactly one refresh, so it fires once."""
    now, out = db.now(), {}
    for r in rows:
        if not r.get("feed_seen_at"):
            db.update(table, r["id"], {"feed_seen_at": now})
        out[r["id"]] = r.get("feed_seen_at") or now
    return out


CLAIM_RELEASE_DAYS = 31   # a claimed level still pending after this (the flow's approval timed out / run died) is offered again


def feed_types():
    """Approval types the Teams / Power Automate feed carries (owner, 27 Nov 2026: JRF and RFA, each HR → Finance → CEO).
    Others stay in the MITRA Approvals page."""
    t = [x.strip() for x in (db.get_setting("approval_feed_types", "jrf,rfa") or "").split(",") if x.strip()]
    return t or ["jrf"]


def _types_sql():
    from . import demo
    t = feed_types()
    return f" AND entity_type IN ({','.join('?' * len(t))})" + demo.FEED_EXCLUDE, t


def feed_xml(claim=False, limit=None):
    """RSS of pending approval levels.

    claim=False (RSS trigger, ~30 min): every unclaimed pending level; the trigger itself remembers what it saw.
    claim=True (schedule trigger, every 1–3 min → 'List all RSS feed items' on ...feed?claim=1): hands out at most `limit`
    levels (default 1) and marks each `teams_loop_at`, so the next poll can't start a second Teams card for it."""
    base = (db.get_setting("public_base_url") or "").rstrip("/")
    if not claim:
        # levels already handed to a running flow (loop mode / claim mode) stay out, or Teams would get a 2nd card
        ts, tp = _types_sql()
        rows = db.query("SELECT * FROM approvals WHERE status='pending' AND teams_loop_at IS NULL" + ts +
                        " ORDER BY pending_since, id", tp)
        seen = first_seen("approvals", rows)
        return _rss("MITRA pending approvals", [_item(ap, base, seen[ap["id"]]) for ap in rows], base)
    stale = (datetime.now() - timedelta(days=CLAIM_RELEASE_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    ts, tp = _types_sql()
    rows = db.query("SELECT * FROM approvals WHERE status='pending' AND (teams_loop_at IS NULL OR teams_loop_at < ?)" + ts +
                    " ORDER BY pending_since, id", (stale, *tp))
    now, got = db.now(), []
    for ap in rows:
        if len(got) >= max(1, int(limit or 1)):
            break
        with db.tx() as c:   # atomic: two overlapping polls can't both claim the same level
            n = c.execute("UPDATE approvals SET teams_loop_at=?, feed_seen_at=COALESCE(feed_seen_at, ?) WHERE id=? "
                          "AND status='pending' AND (teams_loop_at IS NULL OR teams_loop_at < ?)",
                          (now, now, ap["id"], stale)).rowcount
        if n:
            got.append(ap)
            db.log(ap["entity_type"], ap["entity_id"], "approval_claimed_by_flow",
                   f"#{ap['id']} level {ap['level']} handed to the scheduled Teams flow", "power-automate")
    return _rss("MITRA pending approvals", [_item(ap, base, now) for ap in got], base)


def next_level(apid):
    """Loop mode (`&loop=1` on the decide URL): after a recorded decision, hand the next pending level of the same
    request straight back to the flow run that is still going, so Finance / CEO get their card within seconds instead of
    waiting for the next RSS poll (~30 min). The level is marked `teams_loop_at` and left out of the feed."""
    ap = db.one("SELECT entity_type, entity_id FROM approvals WHERE id=?", (apid,))
    if not ap:
        return None
    nxt = db.one("SELECT * FROM approvals WHERE entity_type=? AND entity_id=? AND status='pending' AND teams_loop_at IS NULL "
                 "ORDER BY level LIMIT 1", (ap["entity_type"], ap["entity_id"]))
    if not nxt:
        return None
    now = db.now()
    db.update("approvals", nxt["id"], {"teams_loop_at": now, "feed_seen_at": nxt.get("feed_seen_at") or now})
    db.log(nxt["entity_type"], nxt["entity_id"], "approval_sent_to_teams_loop",
           f"#{nxt['id']} level {nxt['level']} handed straight to the running Teams flow", "power-automate")
    return _item(nxt, (db.get_setting("public_base_url") or "").rstrip("/"), now)


def _item(ap, base, seen_at):
    """One RSS item for one pending approval level (feed and loop mode use the same shape)."""
    from . import workflow as wf
    et, eid = ap["entity_type"], ap["entity_id"]
    people = wf._approvers(ap["approver_role"])
    emails = list(dict.fromkeys([p["email"] for p in people if p.get("email")]
                                + [p["backup_email"] for p in people if p.get("backup_email")]))
    n = len(wf.APPROVAL_CHAINS.get(et, [])) or ap["level"]
    role = wf.ROLE_LABELS.get(ap["approver_role"], ap["approver_role"])
    # JRF / job post: always full; RFA: always full (owner, 27 Nov 2026 — the approvers need every detail to take the
    # candidate in); other candidate approvals only when approval_feed_candidate_details=1
    if et in ("jrf", "job_post", "rfa") or db.get_setting("approval_feed_candidate_details", "0") == "1":
        try:
            details = wf.packet_text(wf.approval_packet(et, eid, show_ctc=True))
        except Exception:
            details = ""
        what = wf.describe_entity(et, eid)
    else:   # candidate approvals: no candidate data leaves MITRA unless the owner switches it on
        details, what = "Candidate details are not sent to Teams. Open MITRA → Approvals to review them.", f"#{eid}"
    title = f"{wf.APPROVAL_LABELS.get(et, et)} · level {ap['level']} of {n} ({role}): {what}"
    try:
        from . import insights
        summ = insights.summary(et, eid)
    except Exception:
        summ = ""
    desc = (f"Approval #{ap['id']}\n{title}\n" + (f"\nSUMMARY\n{summ}\n" if summ else "") + f"\n{details}\n\n"
            f"Approvers: {', '.join(p['name'] for p in people) or 'nobody set'}")
    return {"guid": str(ap["id"]), "title": title, "link": f"{base}/approvals", "description": desc,
            "pubDate": _rfc822(seen_at), "categories": emails}


def decide(apid, decision, by, comments):
    """Returns (ok, message). Never raises for a bad decision — the flow just gets the message back."""
    from . import workflow as wf
    d = (decision or "").strip().lower()
    d = {"approved": "approve", "rejected": "reject"}.get(d, d)
    if d not in ("approve", "reject"):
        return False, f"Unknown decision '{decision}' (use Approve or Reject)."
    ap = db.one("SELECT * FROM approvals WHERE id=?", (apid,))
    if not ap:
        return False, f"Approval #{apid} not found."
    who = (by or "").strip() or "Power Automate approver"
    if ap["status"] != "pending":
        # decided meanwhile in the MITRA portal (or by someone else in Teams): the first decision stands, this Teams
        # answer changes nothing, and the approver is told so (the flow posts this text back to them in Teams)
        what = {"approved": "approved", "rejected": "rejected", "skipped": "not needed any more",
                "waiting": "not open yet"}.get(ap["status"], ap["status"])
        by_when = (f" by {ap['decided_by']}" if ap.get("decided_by") else "") + \
                  (f" on {ap['decided_at'][:16]}" if ap.get("decided_at") else "")
        msg = (f"Already {what}{by_when} — your Teams answer ({'approve' if d == 'approve' else 'reject'}) "
               f"was not needed and changed nothing.")
        db.log(ap["entity_type"], ap["entity_id"], "teams_answer_ignored", f"#{apid} {d} by {who}: {msg}", "power-automate")
        return False, msg
    try:
        wf.decide(apid, d, (comments or "").strip(), f"{who} via Teams", ap["approver_role"])
    except (ValueError, PermissionError) as e:
        return False, str(e)
    db.log(ap["entity_type"], ap["entity_id"], "approval_via_power_automate", f"#{apid} {d} by {who}", "power-automate")
    return True, f"Approval #{apid} {'approved' if d == 'approve' else 'rejected'} by {who}."


def result_xml(apid, ok, message, nxt=None):
    """First item = the result (its title is posted back to the approver). In loop mode a second item = the next level
    to put to Teams (guid = its approval id); no second item = the flow's loop ends."""
    base = (db.get_setting("public_base_url") or "").rstrip("/")
    items = [{
        "guid": f"decision-{apid}-{datetime.now().timestamp():.0f}",
        "title": ("OK: " if ok else ("ALREADY DECIDED: " if message.startswith("Already ") else "NOT RECORDED: ")) + message
                 + (f" Next: {nxt['title']}" if nxt else ""),
        "link": f"{base}/approvals", "description": message, "pubDate": _rfc822(db.now()),
        "categories": ["ok" if ok else "error"]}]
    if nxt:
        items.append(nxt)
    return _rss("MITRA approval decision", items, base)
