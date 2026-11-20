r"""Create a demo job and load the sample resumes so you can try ranking right away.
Run:  $env:LOCALAPPDATA\TalentFlow\venv\Scripts\python -m scripts.seed_demo
"""
import glob
import os

from app import db, resume_parser, zoho

db.init_db()
JD = """About the role
We are looking for a Senior Python Backend Developer to build and scale our core APIs.

Key responsibilities
- Design and build REST APIs and microservices in Python (FastAPI preferred)
- Own data models and queries in PostgreSQL / SQL
- Deploy and operate services on AWS with Docker
- Review code, mentor junior engineers, improve reliability

Must-have requirements
- 4-8 years of backend development experience
- Strong Python, FastAPI or Django, SQL, AWS, Docker

Nice to have
- Kubernetes, Redis, Kafka, Terraform, fintech/SaaS experience"""
job_id = db.insert("jobs", {
    "title": "Senior Python Backend Developer (Demo)", "department": "Engineering", "location": "Bengaluru",
    "role_type": "ONSITE", "min_exp": 4, "max_exp": 8,
    "must_have_skills": "Python, FastAPI or Django, SQL, AWS, Docker",
    "nice_to_have_skills": "Kubernetes, Redis, Kafka, Terraform", "jd_text": JD})
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in sorted(glob.glob(os.path.join(here, "sample_resumes", "*.txt"))):
    data = open(path, "rb").read()
    name = os.path.splitext(os.path.basename(path))[0].replace("_", " ").title()
    cid = db.insert("candidates", {"name": name, "resume_text": resume_parser.extract_text(path, data),
                                   "source": "Demo sample"})
    db.insert("applications", {"candidate_id": cid, "job_id": job_id})
print(f"Demo job #{job_id} created with sample resumes. Open http://localhost:8000/jobs/{job_id} and click 'Rank unranked'.")
