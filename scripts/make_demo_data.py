r"""Demo jobs and candidates for showing MITRA (owner, 29 Nov 2026).

Writes a folder (default: Desktop\MITRA Demo Data) with one sub-folder per job: the job description and one resume per
candidate (Word), plus demo.json, which MITRA reads in Settings → Job posts, JRFs & candidates → "Load demo data".

Every person, company and college is made up. Emails use example.com (a reserved domain nobody receives mail on) and
phone numbers start with +91 00000 (not a real number). MITRA marks everything it loads as demo data: nothing about
it is ever emailed, sent on WhatsApp, put in Teams or shown on the careers / vendor sites.

Run:  %LOCALAPPDATA%\MITRA\venv\Scripts\python scripts\make_demo_data.py ["C:\path\to\folder"]
"""
import json
import os
import random
import sys

from docx import Document
from docx.shared import Pt, RGBColor

random.seed(2911)
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.expanduser("~"), "Desktop", "MITRA Demo Data")
FOOT = "Demo resume for MITRA — fictional person; contact details are not real."

FIRST = ["Aarav", "Diya", "Rohan", "Meera", "Karthik", "Ananya", "Vikram", "Sneha", "Arjun", "Kavya", "Nikhil", "Pooja",
         "Rahul", "Ishita", "Siddharth", "Lakshmi", "Varun", "Neha", "Aditya", "Shreya", "Manoj", "Divya", "Pranav",
         "Aishwarya", "Harish", "Swati", "Gautam", "Revathi", "Tarun", "Nandini", "Suresh", "Bhavana", "Ajay", "Fathima",
         "Joseph", "Anjali", "Farhan", "Keerthi", "Deepak", "Sana", "Vivek", "Ritika", "Naveen", "Priyanka", "Akhil",
         "Gayathri", "Imran", "Tanvi", "Sanjay", "Asha", "Rehan", "Maya", "Kiran", "Leena", "Omar", "Zoya"]
LAST = ["Menon", "Iyer", "Sharma", "Nair", "Reddy", "Kulkarni", "Das", "Pillai", "Joshi", "Thomas", "Rao", "Varghese",
        "Patil", "Kapoor", "Banerjee", "Krishnan", "Mathew", "Shetty", "Chopra", "Hegde", "Kurian", "Bhat", "Sinha",
        "George", "Desai", "Qureshi", "Naidu", "Jacob", "Ghosh", "Mishra"]
COMPANIES = ["Bluepeak Systems", "Indigo Softworks", "Crestline Telecom", "Riverstone Infotech", "Nimbus Data Labs",
             "Saffron Digital", "Orbitel Networks", "Lotus Bay Technologies", "Granite Peak Solutions",
             "Monsoon Analytics", "Silverline Mobile", "Tealwave Consulting", "Kestrel Cloudworks", "Amberfield IT"]
COLLEGES = ["State Institute of Technology", "City College of Engineering", "Regional Engineering Institute",
            "National Polytechnic University", "Central University of Science", "Coastal Institute of Technology"]
CITIES = ["Bangalore", "Pune", "Hyderabad", "Chennai", "Kochi", "Mumbai", "Noida", "Thiruvananthapuram"]

JOBS = [
    ("Java Backend Developer", "Technology", "Bangalore", 4, 8, "Java 17, Spring Boot, Microservices, REST APIs, SQL",
     "Kafka, Kubernetes, AWS", "Mobily Infotech careers website", 2),
    ("Oracle SCM Functional Consultant", "Enterprise Applications", "Hyderabad", 6, 10,
     "Oracle Fusion SCM, Procurement, Inventory, Order Management", "OTBI reports, Oracle Cloud certification",
     "Mobily Infotech careers website", 1),
    ("Azure Data Engineer", "Data & Analytics", "Pune", 3, 6, "Azure Data Factory, Databricks, PySpark, SQL",
     "Power BI, Synapse, Delta Lake", "Mobily Infotech careers website", 2),
    ("DevOps Engineer", "Cloud & Infrastructure", "Kochi", 4, 7, "Kubernetes, Terraform, CI/CD, Linux, Azure DevOps",
     "Helm, Prometheus, Grafana", "Vendor", 1),
    ("Telecom Business Analyst", "Digital Channels", "Remote", 5, 9, "Telecom BSS/OSS, Requirements, UAT, JIRA",
     "SQL, Agile certification", "Mobily Infotech careers website", 1),
    ("React Frontend Developer", "Technology", "Chennai", 2, 5, "React, TypeScript, Redux, HTML/CSS, REST APIs",
     "Next.js, Jest, Figma", "Vendor", 2),
    ("QA Automation Engineer", "Quality Engineering", "Noida", 3, 6, "Selenium, Java, TestNG, API testing, CI",
     "Playwright, Postman, Appium", "Mobily Infotech careers website", 1),
    ("SAP S/4HANA MM Consultant", "Enterprise Applications", "Mumbai", 6, 12, "SAP MM, S/4HANA, Procurement, Inventory",
     "SAP Ariba, Fiori", "Mobily Infotech careers website", 1),
]

# stage plan per job (the last three rotate so the dashboard shows offers, joiners and rejections)
BASE_PLAN = ["new", "ranked", "ranked", "ranked", "shortlisted", "contacted", "responded", "screening", "interview_1",
             "interview_2"]
TAIL = [["hr_discussion", "offer", "rejected"], ["rfa", "onboarded", "rejected"], ["hr_discussion", "interview_3", "rejected"],
        ["offer", "onboarded", "on_hold"]]
SOURCES = ["careers", "careers", "LinkedIn", "Naukri", "Employee referral", "careers"]


def jd_text(title, dept, loc, lo, hi, must, nice):
    return (f"{title} — {dept}, {loc}\n\nAbout the role\nMobily Infotech is looking for a {title} to join the {dept} team. "
            f"You will design, build and support solutions for large enterprise customers, working closely with "
            f"product owners, architects and the delivery team.\n\nWhat you will do\n"
            f"• Deliver high-quality work in {must.split(',')[0].strip()} and related areas\n"
            f"• Work with stakeholders to understand requirements and turn them into solutions\n"
            f"• Review designs and code, and help the team improve\n• Support releases and production issues\n\n"
            f"What you need\n• {lo}–{hi} years of relevant experience\n• Strong skills in {must}\n"
            f"• Good communication and ownership\n\nNice to have\n• {nice}\n")


def write_doc(path, title, lines, foot=None):
    d = Document()
    h = d.add_heading(title, level=1)
    h.runs[0].font.color.rgb = RGBColor(0x0B, 0x1F, 0x45)
    for ln in lines:
        if ln.startswith("## "):
            d.add_heading(ln[3:], level=2)
        elif ln.startswith("• "):
            d.add_paragraph(ln[2:], style="List Bullet")
        else:
            d.add_paragraph(ln)
    if foot:
        p = d.add_paragraph(foot)
        p.runs[0].font.size = Pt(8)
        p.runs[0].font.color.rgb = RGBColor(0x88, 0x88, 0x88)
    d.save(path)


def main():
    os.makedirs(OUT, exist_ok=True)
    used, manifest, n_person = set(), {"jobs": []}, 0
    for ji, (title, dept, loc, lo, hi, must, nice, sourcing, headcount) in enumerate(JOBS):
        folder = os.path.join(OUT, f"{ji + 1:02d} - {title}")
        os.makedirs(folder, exist_ok=True)
        jd = jd_text(title, dept, loc, lo, hi, must, nice)
        write_doc(os.path.join(folder, "Job description.docx"), title, jd.split("\n")[2:])
        plan = BASE_PLAN + TAIL[ji % len(TAIL)]
        random.shuffle(plan[1:4])
        cands = []
        for si, stage in enumerate(plan):
            while True:
                name = f"{random.choice(FIRST)} {random.choice(LAST)}"
                if name not in used:
                    used.add(name)
                    break
            n_person += 1
            exp = round(random.uniform(lo - 0.5, hi + 1.5), 1)
            strong = stage not in ("new", "ranked", "rejected") or random.random() < .4
            score = random.randint(78, 94) if strong else random.randint(42, 76)
            if stage == "rejected":
                score = random.randint(38, 58)
            company, college, city = random.choice(COMPANIES), random.choice(COLLEGES), random.choice(CITIES)
            skills = [s.strip() for s in must.split(",")]
            have = skills if strong else random.sample(skills, max(1, len(skills) - 2))
            first, last = name.split(" ")
            email = f"{first.lower()}.{last.lower()}{n_person}@example.com"
            phone = f"+91 00000 {10000 + n_person:05d}"
            role_now = title.replace("Senior ", "")
            resume = [f"{email} · {phone} · {city}", "",
                      "## Summary",
                      f"{role_now} with {exp} years of experience at {company}. Skilled in {', '.join(have)}.",
                      "## Experience",
                      f"{company} — {role_now} ({max(1, int(exp) - 2)} years)",
                      f"• Delivered projects using {', '.join(have[:3])}",
                      "• Worked with business teams on requirements, testing and go-live",
                      f"{random.choice(COMPANIES)} — Associate ({min(2, int(exp))} years)",
                      "• Supported production systems and automated routine tasks",
                      "## Skills", ", ".join(have + ([nice.split(',')[0].strip()] if strong else [])),
                      "## Education", f"B.Tech, {college}"]
            fname = f"{name.replace(' ', '_')}_Resume.docx"
            write_doc(os.path.join(folder, fname), name, resume, FOOT)
            src = "vendor" if sourcing == "Vendor" and si % 2 == 0 else random.choice(SOURCES)
            cands.append({"name": name, "email": email, "phone": phone, "current_title": role_now,
                          "current_company": company, "location": city, "total_exp": exp, "resume": fname,
                          "resume_text": "\n".join([name] + resume), "source": src, "stage": stage, "score": score,
                          "skills": have, "notice_days": random.choice([15, 30, 45, 60, 90]),
                          "current_ctc": f"{round(random.uniform(6, 24), 1)} LPA",
                          "expected_ctc": f"{round(random.uniform(9, 32), 1)} LPA",
                          "days_ago": random.randint(2, 55)})
        manifest["jobs"].append({"title": title, "department": dept, "location": loc, "min_exp": lo, "max_exp": hi,
                                 "must": must, "nice": nice, "sourcing": sourcing, "headcount": headcount,
                                 "folder": os.path.basename(folder), "jd": jd, "candidates": cands})
    with open(os.path.join(OUT, "demo.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, "README.txt"), "w", encoding="utf-8") as f:
        f.write("MITRA demo data — made-up jobs and candidates for showing MITRA.\n\n"
                "Load it: MITRA → Settings → Job posts, JRFs & candidates → Demo data → Load demo data.\n"
                "Remove it: same place → Remove demo data.\n\n"
                "Everything here is fictional. Emails end in @example.com and phone numbers start with +91 00000,\n"
                "and MITRA never sends anything about demo candidates (email, WhatsApp, Teams, careers site).\n")
    print(f"{len(JOBS)} jobs, {n_person} candidates → {OUT}")


if __name__ == "__main__":
    main()
