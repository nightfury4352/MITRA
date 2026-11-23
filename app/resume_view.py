"""Show a candidate's resume document in the browser (candidate page → Resume card).

PDF / images / text: served inline as they are. DOCX: browsers can't show Word files, so the document is turned into a
simple read-only HTML page (headings, bold / italic, bullet lists, tables, in document order) with python-docx — no
extra library, nothing leaves the laptop. Everything taken from the file is HTML-escaped.
"""
import html
import os

INLINE_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp", ".txt": "text/plain; charset=utf-8"}


def kind(path):
    ext = os.path.splitext(path or "")[1].lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".docx":
        return "docx"
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
        return "image"
    if ext in (".txt", ".md"):
        return "text"
    return "other"   # .doc, .rtf, … → download only


def _runs(p):
    out = []
    for r in p.runs:
        t = html.escape(r.text or "")
        if not t:
            continue
        if r.bold:
            t = f"<b>{t}</b>"
        if r.italic:
            t = f"<i>{t}</i>"
        if r.underline:
            t = f"<u>{t}</u>"
        out.append(t)
    return "".join(out) or html.escape(p.text or "")


def _is_list(p):
    name = (p.style.name if p.style is not None else "") or ""
    return "List" in name or p._p.pPr is not None and p._p.pPr.numPr is not None


def docx_html(path, title="Resume"):
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(path)
    body, in_list = [], False
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, d)
            text = _runs(p)
            if _is_list(p) and (p.text or "").strip():
                if not in_list:
                    body.append("<ul>"); in_list = True
                body.append(f"<li>{text}</li>")
                continue
            if in_list:
                body.append("</ul>"); in_list = False
            if not (p.text or "").strip():
                continue
            style = (p.style.name if p.style is not None else "") or ""
            if style == "Title":
                body.append(f"<h1>{text}</h1>")
            elif style.startswith("Heading"):
                lvl = min(max(int(style.split()[-1]) if style.split()[-1].isdigit() else 2, 1) + 1, 4)
                body.append(f"<h{lvl}>{text}</h{lvl}>")
            else:
                body.append(f"<p>{text}</p>")
        elif tag == "tbl":
            if in_list:
                body.append("</ul>"); in_list = False
            t = Table(el, d)
            rows = []
            for row in t.rows:
                cells, last = [], None
                for c in row.cells:
                    if c._tc is last:   # merged cells repeat: show once
                        continue
                    last = c._tc
                    cells.append("<td>" + "<br>".join(html.escape(p.text) for p in c.paragraphs if p.text.strip()) + "</td>")
                rows.append("<tr>" + "".join(cells) + "</tr>")
            body.append("<table>" + "".join(rows) + "</table>")
    if in_list:
        body.append("</ul>")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>
html{{background:#e9ecef}}
body{{max-width:800px;margin:16px auto;padding:40px 48px;background:#fff;color:#1d1d1f;font:14px/1.55 Calibri,'Segoe UI',Arial,sans-serif;
     box-shadow:0 1px 4px rgba(0,0,0,.15);border-radius:4px}}
h1{{font-size:24px;margin:0 0 6px}} h2{{font-size:17px;margin:20px 0 6px;padding-bottom:3px;border-bottom:1px solid #d0d7de}}
h3,h4{{font-size:15px;margin:14px 0 4px}} p{{margin:0 0 6px}} ul{{margin:0 0 8px;padding-left:22px}} li{{margin:2px 0}}
table{{border-collapse:collapse;width:100%;margin:8px 0}} td{{border:1px solid #d0d7de;padding:5px 8px;vertical-align:top}}
@media (max-width:640px){{body{{margin:0;padding:20px 16px;border-radius:0;box-shadow:none}}}}
</style></head><body>{''.join(body) or '<p><i>The document is empty.</i></p>'}</body></html>"""
