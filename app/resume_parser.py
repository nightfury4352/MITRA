"""Extract plain text from PDF / DOCX / TXT resumes and JDs."""
import io
import logging
import os

logging.getLogger("pypdf").setLevel(logging.ERROR)  # silence "Ignoring wrong pointing object" noise


def extract_text(filename: str, data: bytes) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            return "\n".join((p.extract_text() or "") for p in reader.pages).strip()
        if ext == ".docx":
            import docx
            d = docx.Document(io.BytesIO(data))
            parts = [p.text for p in d.paragraphs]
            seen_cells = set()
            for t in d.tables:
                for row in t.rows:
                    cells = []
                    for c in row.cells:  # merged cells repeat the same text: keep each once
                        txt = c.text.strip()
                        if txt and txt not in seen_cells:
                            seen_cells.add(txt)
                            cells.append(txt)
                    if cells:
                        parts.append(" | ".join(cells))
            return "\n".join(parts).strip()
        if ext in (".txt", ".md", ".rtf", ""):
            return data.decode("utf-8", errors="ignore").strip()
    except Exception as e:
        return f"[Could not extract text: {e}]"
    return f"[Unsupported resume format: {ext}. Upload PDF, DOCX or TXT.]"
