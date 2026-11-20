import os, sys, json
sys.path.insert(0, os.getcwd())
from app import db, ranking
db.init_db()
# 1) no key -> clean error
jid = db.insert("jobs", {"title": "T", "min_exp": 4, "max_exp": 8, "jd_text": "Python SQL"})
cid = db.insert("candidates", {"name": "Candidate x", "resume_text": open("sample_resumes/aarav_mehta.txt").read()})
aid = db.insert("applications", {"candidate_id": cid, "job_id": jid})
ranking.rank_application(aid)
print("no-key:", db.one("SELECT rank_status, rank_error FROM applications WHERE id=?", (aid,)))
# 2) mocked model output -> scores, facts merged
ranking._call = lambda *a, **k: {"overall_score": 84, "skills_score": 90, "experience_score": 85, "education_score": 70, "domain_score": 75,
    "recommendation": "strong_match", "summary": "Strong backend fit.", "matched_skills": ["Python"], "missing_skills": ["Kafka"],
    "strengths": ["AWS"], "concerns": [], "screening_questions": ["?"],
    "candidate_facts": {"full_name": "Aarav Mehta", "email": "aarav@x.com", "phone": "", "total_experience_years": 6,
                        "current_title": "Senior Backend Engineer", "current_company": "FinPay", "location": "Bengaluru",
                        "notice_period": "30 days", "highest_education": "B.E."}}
ranking.rank_application(aid)
print("ranked:", db.one("SELECT stage, rank_status, ai_score, ai_recommendation FROM applications WHERE id=?", (aid,)))
print("candidate:", db.one("SELECT name, email, total_exp, current_title FROM candidates WHERE id=?", (cid,)))
# schema sanity: every object has additionalProperties false and required == properties
def check(s, path="root"):
    if s.get("type") == "object":
        assert s.get("additionalProperties") is False, path
        assert set(s["required"]) == set(s["properties"]), path
        for k, v in s["properties"].items(): check(v, path + "." + k)
    if s.get("type") == "array": check(s["items"], path + "[]")
for sch in (ranking.RESULT_SCHEMA, ranking.EMAIL_SCHEMA, ranking.LINKEDIN_SCHEMA, ranking.JD_SCHEMA): check(sch)
print("schemas ok")
