r"""Import the 'Akannksha' sample folder: one job per JD, with that role's resumes attached.

Run:  $env:LOCALAPPDATA\TalentFlow\venv\Scripts\python -m scripts.import_folder
Safe to re-run: jobs are matched by title and resumes by file content, so nothing is duplicated.
"""
import hashlib
import os
import re
import shutil

from app import db, engage, resume_parser, sourcing, zoho

ROOT = r"C:\Users\ASUS\OneDrive\Desktop\items\Akannksha\Akannksha"
JDS = os.path.join(ROOT, "Job Discription", "Job Discription")
CONVERTED = os.environ.get("CONVERTED_DIR", "")  # optional folder with .doc files converted to .docx
SOURCE = "Folder import"

# title, JD file, resume folder, min/max exp (0/0 = not stated in the JD), location, must-have, nice-to-have
JOBS = [
    ("API Senior Developer", r"API\API Senior Developer JD.docx", r"JD\API", 6, 8, "Bangalore",
     "Java / J2EE, REST & SOAP API development, backend integration, Oracle SQL", "Apigee / API management, API security"),
    ("App Connect & IIB Developer", r"JD\APP Connect and IIB.docx", r"App Connect", 7, 0, "",
     "IBM App Connect Enterprise / IIB, integration design, HTTP / MQ / FTP, XML & JSON, XPath", "Docker, Kubernetes"),
    ("iOS Developer", r"JD\IOS Developer - JD.docx", r"iOS", 0, 0, "",
     "Swift, iOS SDK, UIKit / SwiftUI, Xcode, MVC / MVVM, Auto Layout", "Core Data, REST integration, App Store release"),
    ("Java Developer (Junior)", r"JD\Java developer - Junior.docx", r"Java", 0, 0, "",
     "Java 8+, Spring Boot, REST APIs, JUnit, Oracle PL/SQL, Bitbucket, Maven, Unix", "Jira, Confluence, Kafka / IBM MQ, Grafana / Prometheus"),
    ("Oracle DBA (L2)", r"JD\JD_Database Administrator - Oracle DBA.DOCX", r"Oracle DBA", 5, 8, "",
     "Oracle DB administration, MySQL / SQL Server, HA & DR, performance tuning, backup & recovery", "Change / incident management, team leadership"),
    ("SAP Commission Specialist", r"JD\Job Description - SAP Commission.docx", r"SAP Commission", 3, 5, "",
     "SAP Commission / SAP Callidus (mandatory), commission & incentive configuration, data validation", "Telecom domain, KPI & controls"),
    ("Telecom Tester (OSS/BSS)", r"JD\OSS BSS Testing.docx", r"Testing", 5, 8, "Bangalore",
     "Telecom OSS/BSS manual testing (5+ yrs), test cases & plans, regression testing", "Test automation, defect tracking tools"),
    ("Tafeely Developer", r"JD\Tafeely Developer JD.docx", r"Tafeely", 6, 8, "",
     "Java / J2EE, REST & SOAP API development, backend integration, Oracle SQL", "Apigee / API management"),
    ("Jira / Atlassian Administrator", None, os.path.join("..", "..", "Resumes"), 0, 0, "",
     "Jira Software, Jira Service Management, Confluence, Atlassian Cloud administration", "Groovy / ScriptRunner, migrations to Cloud, DevOps"),
]

NO_JD_TEXT = ("No job description was provided for this role - this placeholder was created because all six resumes in "
              "the 'Resumes' folder are Jira / Atlassian administrators (about 6-8 years). Replace this text with the real "
              "JD, then use 'Re-rank everyone'.\n\nWorking summary: administer and configure Jira Software, Jira Service "
              "Management and Confluence (workflows, schemes, permissions, automation), support users and integrations, "
              "and help with Server/Data Center to Cloud migrations.")


def clean_name(fname):
    stem = os.path.splitext(fname)[0]
    stem = re.sub(r"\(\d+\)$", "", stem).strip()
    stem = re.sub(r"^Naukri_", "", stem).lstrip("_ ")
    stem = re.split(r"[\[(_]", stem)[0]                      # drop "[3y_0m]", "(EXP-8 ...)", "_iOS Developer"
    stem = re.sub(r"\s+-\s+.*$", "", stem)                   # "Manohar Resume- Jira admin" -> handled below
    stem = re.sub(r"(?i)\bresume\b.*$", "", stem)
    stem = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", stem)         # CamelCase -> words
    stem = re.sub(r"\s+", " ", stem).strip()
    if stem.isupper() or stem.islower():
        stem = stem.title()
    return stem or fname


def exp_from_name(fname):
    m = re.search(r"(\d+)y_(\d+)m", fname)
    if m:
        return round(int(m.group(1)) + int(m.group(2)) / 12, 1)
    m = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:yrs|years|y_)", fname, re.I) or re.search(r"EXP-(\d+)", fname)
    return float(m.group(1)) if m else None


def run():
    db.init_db(); sourcing.init(); engage.init()
    digest = lambda t: hashlib.sha1((t or "").encode()).hexdigest()  # noqa: E731
    seen = {digest(r["resume_text"]) for r in db.query("SELECT resume_text FROM candidates WHERE source=?", (SOURCE,))}
    summary = []
    for title, jd_file, folder, mn, mx, loc, must, nice in JOBS:
        jd_text = NO_JD_TEXT
        if jd_file:
            p = os.path.join(JDS, jd_file)
            jd_text = resume_parser.extract_text(p, open(p, "rb").read())
        job = db.one("SELECT id FROM jobs WHERE title=?", (title,))
        if job:
            job_id = job["id"]
        else:
            job_id = db.insert("jobs", {"title": title, "department": "Technology", "location": loc, "role_type": "ONSITE",
                                        "min_exp": mn, "max_exp": mx, "must_have_skills": must, "nice_to_have_skills": nice,
                                        "jd_text": jd_text})
            db.log("job", job_id, "created", f"Imported from folder ({jd_file or 'no JD provided'})", "folder import")
        added, skipped = 0, []
        rdir = os.path.normpath(os.path.join(JDS, folder))
        for fname in sorted(os.listdir(rdir)):
            path = os.path.join(rdir, fname)
            if not os.path.isfile(path) or not fname.lower().endswith((".pdf", ".docx", ".doc")):
                continue
            if fname.lower().endswith(".doc"):
                alt = os.path.join(CONVERTED, os.path.splitext(fname)[0] + ".docx") if CONVERTED else ""
                if not alt or not os.path.exists(alt):
                    skipped.append(f"{fname} (old .doc format)")
                    continue
                path, read_as = alt, alt
            else:
                read_as = path
            data = open(path, "rb").read()
            text = resume_parser.extract_text(read_as, data)
            h = digest(text)
            if h in seen:
                skipped.append(f"{fname} (duplicate file)")
                continue
            seen.add(h)
            dest = os.path.join(db.UPLOAD_DIR, f"job{job_id}_{fname}")
            shutil.copyfile(os.path.join(rdir, fname), dest)
            cid = db.insert("candidates", {"name": clean_name(fname), "total_exp": exp_from_name(fname),
                                           "resume_file": dest, "resume_text": text, "source": SOURCE})
            zoho.ensure_application(cid, job_id, "folder import")
            added += 1
        summary.append((job_id, title, added, skipped))
    return summary


if __name__ == "__main__":
    for job_id, title, added, skipped in run():
        print(f"Job #{job_id:<3} {title:<34} +{added} resume(s)" + (f"   skipped: {', '.join(skipped)}" if skipped else ""))
