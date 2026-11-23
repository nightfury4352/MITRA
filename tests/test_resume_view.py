"""Resume document on the candidate page: PDF inline, DOCX rendered as a safe HTML page, other types download only.

Throwaway database (MITRA_DB) in safe mode; the documents are made up here (no real resumes).
"""
import io, os, sys
sys.path.insert(0, os.getcwd())
assert os.environ.get("MITRA_DB") and os.environ.get("MITRA_SAFE_MODE") == "1", "run via tests\\run_tests.ps1"
import docx
from pypdf import PdfWriter
from fastapi.testclient import TestClient
from app import db
from app.main import app

c = TestClient(app)
with c:
    c.cookies.set("uid", str(db.one("SELECT id FROM users WHERE role='HR'")["id"]))
    os.makedirs(db.UPLOAD_DIR, exist_ok=True)
    job = db.insert("jobs", {"title": "Java Backend Developer"})

    def cand(name, filename, data):
        path = os.path.join(db.UPLOAD_DIR, filename)
        if data is not None:
            with open(path, "wb") as f:
                f.write(data)
        cid = db.insert("candidates", {"name": name, "resume_file": path if data is not None else None, "resume_text": "Java"})
        return cid, db.insert("applications", {"candidate_id": cid, "job_id": job, "rank_status": "done", "ai_score": 80})

    # DOCX with a heading, a bullet, a table and an attempted script
    d = docx.Document()
    d.add_heading("Tara Example", 0)
    d.add_heading("Experience", level=1)
    p = d.add_paragraph(); p.add_run("Senior Engineer").bold = True; p.add_run(" at Example Co")
    d.add_paragraph("Built Spring Boot APIs", style="List Bullet")
    t = d.add_table(rows=1, cols=2); t.cell(0, 0).text = "Java"; t.cell(0, 1).text = "8 years"
    d.add_paragraph("<script>alert(1)</script>")
    buf = io.BytesIO(); d.save(buf)
    dcid, daid = cand("Tara Example", "tara.docx", buf.getvalue())
    r = c.get(f"/resume/{dcid}/view")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in r.headers["content-security-policy"]
    h = r.text
    assert "<h1>Tara Example</h1>" in h and "<h2>Experience</h2>" in h and "<b>Senior Engineer</b>" in h
    assert "<li>Built Spring Boot APIs</li>" in h and "<td>Java</td><td>8 years</td>" in h
    assert "<script>" not in h and "&lt;script&gt;" in h, "file text is escaped"
    page = c.get(f"/applications/{daid}").text
    assert 'id="resume"' in page and f'src="/resume/{dcid}/view"' in page and "📄 View resume" in page

    # PDF: inline with the browser's viewer
    w = PdfWriter(); w.add_blank_page(width=595, height=842); buf = io.BytesIO(); w.write(buf)
    pcid, paid = cand("Uma Example", "uma.pdf", buf.getvalue())
    r = c.get(f"/resume/{pcid}/view")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")
    assert c.get(f"/resume/{pcid}").headers["content-disposition"].startswith("attachment")
    page = c.get(f"/applications/{paid}").text
    assert f'src="/resume/{pcid}/view"' in page and "The original document as submitted" in page

    # .doc (old Word): download only; no file at all: a note
    ocid, oaid = cand("Old Example", "old.doc", b"\xd0\xcf\x11\xe0 fake")
    assert c.get(f"/resume/{ocid}/view").status_code == 415
    assert "can't be shown in the browser" in c.get(f"/applications/{oaid}").text
    ncid, naid = cand("None Example", "none.pdf", None)
    assert c.get(f"/resume/{ncid}/view").status_code == 404
    assert "No resume document was submitted" in c.get(f"/applications/{naid}").text
print("ALL OK")
