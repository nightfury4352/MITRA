"""Demo data that never leaves the laptop (owner, 29 Nov 2026: fill MITRA with nice sample jobs and candidates).

Rows loaded by scripts/load_demo_data.py carry is_demo=1 (requisitions, jobs, candidates). HR can move them through
every stage in MITRA as usual, but nothing about them is ever sent anywhere:
  * emails (mailer.send) and WhatsApp messages (whatsapp._deliver) are stored as 'logged — demo';
  * nothing is queued for Power Automate (mail, panel mail, panel questions, Teams meetings, LinkedIn);
  * no Teams approval card (approval feed) and no approval / flow event (flows.emit, approval notices);
  * demo jobs are not shown on the public careers website or to real vendors.
"""
from . import db

NOTE = "demo data — not sent"


def init():
    with db.tx() as c:
        for table in ("candidates", "jobs", "requisitions"):
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
            if "is_demo" not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN is_demo INTEGER DEFAULT 0")
    db._cols_cache.clear()


def app(aid):
    if not aid:
        return False
    try:
        r = db.one("SELECT c.is_demo FROM applications a JOIN candidates c ON c.id=a.candidate_id WHERE a.id=?", (aid,))
        return bool(r and r.get("is_demo"))
    except Exception:
        return False


def job(jid):
    if not jid:
        return False
    try:
        r = db.one("SELECT is_demo FROM jobs WHERE id=?", (jid,))
        return bool(r and r.get("is_demo"))
    except Exception:
        return False


def requisition(rid):
    if not rid:
        return False
    try:
        r = db.one("SELECT is_demo FROM requisitions WHERE id=?", (rid,))
        return bool(r and r.get("is_demo"))
    except Exception:
        return False


def entity(entity_type, entity_id):
    if entity_type == "jrf":
        return requisition(entity_id)
    if entity_type == "job_post":
        return job(entity_id)
    return app(entity_id)


def payload(p):
    """flows.emit payloads: any demo application / job / approval in it?"""
    if not isinstance(p, dict):
        return False
    if app(p.get("application_id")) or job(p.get("job_id")):
        return True
    if p.get("type") and p.get("entity_id") and entity(p["type"], p["entity_id"]):
        return True
    if p.get("approval_id"):
        ap = db.one("SELECT entity_type, entity_id FROM approvals WHERE id=?", (p["approval_id"],))
        if ap and entity(ap["entity_type"], ap["entity_id"]):
            return True
    return False


# SQL kept out of the Teams approval feed
FEED_EXCLUDE = (" AND NOT ((entity_type='jrf' AND entity_id IN (SELECT id FROM requisitions WHERE is_demo=1))"
                " OR (entity_type='job_post' AND entity_id IN (SELECT id FROM jobs WHERE is_demo=1))"
                " OR (entity_type IN ('rfa','candidate_hr','panel') AND entity_id IN (SELECT a.id FROM applications a"
                " JOIN candidates c ON c.id=a.candidate_id WHERE c.is_demo=1)))")
