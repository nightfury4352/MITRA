r"""Make a test set: 10 job descriptions and 10 made-up resumes per job (100), all with ONE contact email/phone.

Every person, company and college in the output is fictional (each resume says so in its footer), so the agent can
be tested end to end without touching real candidates. Per job: 3 strong, 4 partial and 3 weak matches, so the
ranking has something to sort.

Run (from the project folder):
    $env:LOCALAPPDATA\MITRA\venv\Scripts\python -m scripts.make_test_data --email you@example.com --phone 9999999999
    $env:LOCALAPPDATA\MITRA\venv\Scripts\python -m scripts.make_test_data --load-jobs   # also create the 10 jobs in MITRA

Output (git-ignored): test-data\Job Descriptions\*.docx, test-data\Resumes\<Job title>\*.docx|.pdf, test-data\jobs.json.
Copy the folders inside test-data\Resumes into the MITRA resume inbox: a folder named exactly like a job is matched to it.
--pdf converts every other resume to PDF with Microsoft Word (if installed).
"""
import argparse
import json
import os
import random

from docx import Document
from docx.shared import Pt, RGBColor

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "test-data")
FOOTER = "Sample resume for MITRA testing - fictional person; contact details belong to the tester."

COMPANIES = ["Bluepeak Systems", "Indigo Softworks", "Crestline Telecom", "Riverstone Infotech", "Nimbus Data Labs",
             "Saffron Digital", "Orbitel Networks", "Lotus Bay Technologies", "Granite Peak Solutions",
             "Monsoon Analytics", "Silverline Mobile", "Tealwave Consulting", "Kestrel Cloudworks", "Amberfield IT"]
COLLEGES = ["State Institute of Technology", "City College of Engineering", "Regional Engineering Institute",
            "National Polytechnic University", "Central University of Science", "Coastal Institute of Technology"]
FIRST = ["Aarav", "Diya", "Rohan", "Meera", "Karthik", "Ananya", "Vikram", "Sneha", "Arjun", "Kavya", "Nikhil", "Pooja",
         "Rahul", "Ishita", "Siddharth", "Lakshmi", "Varun", "Neha", "Aditya", "Shreya", "Manoj", "Divya", "Pranav",
         "Aishwarya", "Harish", "Swati", "Gautam", "Revathi", "Tarun", "Nandini", "Suresh", "Bhavana", "Ajay", "Fathima",
         "Joseph", "Anjali", "Farhan", "Keerthi", "Deepak", "Sana", "Vivek", "Ritika", "Naveen", "Priyanka", "Akhil",
         "Gayathri", "Imran", "Tanvi", "Sanjay", "Asha"]
LAST = ["Menon", "Iyer", "Sharma", "Nair", "Reddy", "Kulkarni", "Das", "Pillai", "Joshi", "Thomas", "Rao", "Varghese",
        "Patil", "Kapoor", "Banerjee", "Krishnan", "Mathew", "Shetty", "Chopra", "Hegde", "Kurian", "Bhat", "Sinha",
        "George", "Desai", "Qureshi", "Naidu", "Jacob", "Ghosh", "Mishra"]
CITIES = ["Bangalore", "Pune", "Hyderabad", "Chennai", "Kochi", "Mumbai", "Noida", "Thiruvananthapuram"]

# title, department, location, min/max exp, must-have, nice-to-have, duties, adjacent skills (partial), other-domain title
JOBS = [
    ("Java Backend Developer", "Technology", "Bangalore", 4, 7,
     ["Java 11+", "Spring Boot", "REST APIs", "Microservices", "Oracle SQL", "JUnit"], ["Kafka", "Docker", "AWS"],
     ["design and build Spring Boot microservices for billing and order management",
      "write clean REST APIs and integrate with internal telecom systems", "tune Oracle SQL queries and write unit tests"],
     ["Java 8", "Struts", "MySQL", "SOAP", "Tomcat"], "Graphic Designer"),
    ("Python Data Engineer", "Analytics", "Pune", 3, 6,
     ["Python", "SQL", "Apache Spark", "Airflow", "ETL pipelines", "Data modelling"], ["AWS Glue", "Kafka", "dbt"],
     ["build batch and streaming pipelines for customer usage data", "own Airflow DAGs and data quality checks",
      "model data for BI dashboards with the analytics team"],
     ["Python", "Pandas", "Excel", "Power BI", "MySQL"], "Mechanical Design Engineer"),
    ("DevOps Engineer", "Technology", "Bangalore", 4, 8,
     ["AWS", "Kubernetes", "Docker", "Terraform", "CI/CD (Jenkins / GitLab)", "Linux"], ["Prometheus", "Grafana", "Helm"],
     ["run Kubernetes clusters on AWS for customer-facing apps", "automate infrastructure with Terraform",
      "build CI/CD pipelines and on-call monitoring"],
     ["Linux administration", "Shell scripting", "VMware", "Nagios", "Jenkins"], "Sales Executive"),
    ("iOS Developer", "Digital Channels", "Hyderabad", 3, 6,
     ["Swift", "SwiftUI", "UIKit", "MVVM", "REST integration", "Xcode"], ["Combine", "Core Data", "App Store release"],
     ["build features for the customer self-care iPhone app", "integrate REST APIs and push notifications",
      "ship releases to the App Store with the QA team"],
     ["Objective-C", "Android", "Java", "Flutter", "Firebase"], "Accountant"),
    ("Android Developer", "Digital Channels", "Hyderabad", 3, 6,
     ["Kotlin", "Android SDK", "Jetpack Compose", "MVVM", "Coroutines", "REST integration"], ["Room", "Hilt", "Play Store release"],
     ["build the Android self-care app in Kotlin and Jetpack Compose", "integrate payment and recharge APIs",
      "improve app performance and crash-free rate"],
     ["Java", "Android XML layouts", "React Native", "Firebase", "SQLite"], "HR Executive"),
    ("QA Automation Engineer", "Quality Engineering", "Chennai", 3, 6,
     ["Selenium WebDriver", "Java", "TestNG", "API testing (Postman / RestAssured)", "CI integration", "Test planning"],
     ["Cucumber BDD", "Appium", "JMeter"],
     ["automate regression suites for web and API", "plan test cycles and report defects in Jira",
      "run tests in the CI pipeline"],
     ["Manual testing", "Test cases", "Jira", "SQL", "Postman"], "Civil Site Engineer"),
    ("Oracle DBA", "Infrastructure", "Bangalore", 5, 9,
     ["Oracle 19c administration", "RMAN backup & recovery", "Data Guard", "RAC", "Performance tuning", "Patching"],
     ["OCI", "PostgreSQL", "Shell scripting"],
     ["administer production Oracle 19c RAC databases", "own backup, recovery and Data Guard DR",
      "tune performance and apply quarterly patches"],
     ["SQL Server", "MySQL", "PL/SQL development", "Linux", "Backups"], "Content Writer"),
    ("Telecom OSS/BSS Test Engineer", "Quality Engineering", "Bangalore", 5, 8,
     ["Telecom OSS/BSS testing", "Billing / CRM testing", "Test case design", "Regression testing", "SQL", "Defect tracking"],
     ["Amdocs / Ericsson BSS", "Test automation", "Telecom provisioning"],
     ["test billing, CRM and order management releases end to end", "design test cases from telecom business flows",
      "track defects and sign off releases"],
     ["Manual testing", "Banking application testing", "SQL", "Jira", "Test cases"], "Hotel Manager"),
    ("Full Stack Developer (React / Node.js)", "Digital Channels", "Kochi", 3, 6,
     ["React", "TypeScript", "Node.js", "Express", "REST APIs", "MongoDB / PostgreSQL"], ["Next.js", "Docker", "AWS"],
     ["build the customer portal in React and TypeScript", "write Node.js / Express APIs",
      "work with designers on responsive UI"],
     ["HTML", "CSS", "JavaScript", "jQuery", "PHP"], "Electrical Maintenance Technician"),
    ("Business Analyst - Telecom BSS", "Product", "Mumbai", 4, 8,
     ["Business analysis", "Requirements (BRD / FRD)", "Telecom BSS", "Process mapping", "UAT", "Stakeholder management"],
     ["SQL", "Agile / Scrum", "Jira & Confluence"],
     ["gather requirements for billing and CRM changes", "write BRDs, user stories and process maps",
      "run UAT with business users"],
     ["Requirements gathering", "Excel", "Banking domain", "Documentation", "Agile"], "Fashion Designer"),
]

OTHER_SKILLS = {
    "Graphic Designer": ["Adobe Photoshop", "Illustrator", "Branding", "Typography", "Figma"],
    "Mechanical Design Engineer": ["AutoCAD", "SolidWorks", "GD&T", "Product design", "ANSYS"],
    "Sales Executive": ["B2B sales", "Lead generation", "CRM", "Negotiation", "Key accounts"],
    "Accountant": ["Tally", "GST filing", "Accounts payable", "Reconciliation", "MS Excel"],
    "HR Executive": ["Recruitment", "Onboarding", "Payroll", "Employee engagement", "HR policies"],
    "Civil Site Engineer": ["Site supervision", "AutoCAD", "Quantity surveying", "Estimation", "Safety"],
    "Content Writer": ["SEO writing", "Blogging", "Copy editing", "WordPress", "Social media"],
    "Hotel Manager": ["Front office", "Guest relations", "Revenue management", "F&B", "Housekeeping"],
    "Electrical Maintenance Technician": ["PLC basics", "Wiring", "Preventive maintenance", "Motors", "Panels"],
    "Fashion Designer": ["Pattern making", "Textiles", "Sketching", "Trend research", "CLO 3D"],
}


def jd_text(j):
    title, dept, loc, mn, mx, must, nice, duties, *_ = j
    return (f"{title}\n\nDepartment: {dept}\nLocation: {loc} (on-site, hybrid possible)\nExperience: {mn}-{mx} years\n\n"
            f"About the role\nMobily Infotech is hiring a {title} to join the {dept} team in {loc}. You will "
            + "; ".join(duties) + ".\n\nResponsibilities\n" + "\n".join(f"- {d[0].upper() + d[1:]}." for d in duties) +
            "\n- Work with product owners, testers and operations to deliver on time.\n- Document your work and "
            "help new team members.\n\nMust-have skills\n" + "\n".join(f"- {s}" for s in must) +
            "\n\nNice to have\n" + "\n".join(f"- {s}" for s in nice) +
            f"\n\nQualifications\n- Bachelor's degree in engineering, computer science or a related field.\n"
            f"- {mn}+ years of relevant experience.\n- Good communication in English.\n")


def people(rng, n):
    seen = set()
    while len(seen) < n:
        seen.add((rng.choice(FIRST), rng.choice(LAST)))
    return list(seen)


def resume(rng, j, name, fit, email, phone):
    title, dept, loc, mn, mx, must, nice, duties, adjacent, other = j
    if fit == "strong":
        role, exp = title, rng.randint(mn, mx)
        skills = must + rng.sample(nice, k=min(2, len(nice)))
        city = loc if rng.random() < .7 else rng.choice(CITIES)
        work = duties
    elif fit == "partial":
        role, exp = title.split(" (")[0].replace("Senior ", ""), max(1, mn - rng.randint(1, 3))
        skills = rng.sample(must, k=2) + adjacent[:4]
        city = rng.choice(CITIES)
        work = [duties[0].replace("design and build", "support").replace("build", "help build"),
                "maintain existing applications and fix production issues", "work with senior engineers on releases"]
    else:
        role, exp = other, rng.randint(2, 10)
        skills = OTHER_SKILLS[other]
        city = rng.choice(CITIES)
        work = [f"handle day-to-day {other.lower()} work for clients", "coordinate with internal teams and vendors",
                "prepare weekly reports for management"]
    jobs, left, year = [], exp, 2026
    for comp in rng.sample(COMPANIES, k=3 if exp >= 6 else 2):
        yrs = max(1, round(left / 2))
        jobs.append((comp, year - yrs, year))
        year -= yrs
        left -= yrs
        if left <= 0:
            break
    grad = year - rng.randint(0, 1)
    degree = ("B.Tech, Computer Science" if fit != "weak" else rng.choice(["B.Com", "B.A.", "Diploma", "B.Des", "B.E. Civil"]))

    d = Document()
    st = d.styles["Normal"]
    st.font.name, st.font.size = "Calibri", Pt(10.5)
    h = d.add_paragraph()
    r = h.add_run(name.upper())
    r.bold, r.font.size = True, Pt(18)
    d.add_paragraph(f"{role} | {city}")
    d.add_paragraph(f"{email} | +91 {phone}")
    d.add_heading("Summary", level=2)
    d.add_paragraph(f"{role} with {exp} years of experience. Strong in {', '.join(skills[:3])}. "
                    + ("Looking for a role in a product or telecom company." if fit != "weak" else
                       "Interested in growing in the current field."))
    d.add_heading("Skills", level=2)
    d.add_paragraph(", ".join(skills))
    d.add_heading("Experience", level=2)
    for i, (comp, start, end) in enumerate(jobs):
        p = d.add_paragraph()
        p.add_run(f"{role if i == 0 else role.replace('Senior ', '')} - {comp}").bold = True
        p.add_run(f"   {start} - {'Present' if i == 0 else end}")
        for w in work[: 3 if i == 0 else 2]:
            d.add_paragraph(w[0].upper() + w[1:], style="List Bullet")
    d.add_heading("Education", level=2)
    d.add_paragraph(f"{degree} - {rng.choice(COLLEGES)} ({grad})")
    if fit == "strong" and rng.random() < .6:
        d.add_heading("Certifications", level=2)
        d.add_paragraph(rng.choice(["AWS Certified Developer", "Oracle Certified Professional", "ISTQB Foundation",
                                    "Certified Scrum Master", "Google Associate Cloud Engineer"]))
    f = d.add_paragraph()
    fr = f.add_run(FOOTER)
    fr.italic, fr.font.size, fr.font.color.rgb = True, Pt(8), RGBColor(0x80, 0x80, 0x80)
    return d


def to_pdf(paths):
    """Convert with Microsoft Word (17 = PDF) and remove the .docx."""
    import subprocess
    import tempfile
    tmp = tempfile.mkdtemp(prefix="mitra-pdf-")
    lst, ps1 = os.path.join(tmp, "files.txt"), os.path.join(tmp, "convert.ps1")
    with open(lst, "w", encoding="utf-8") as f:
        f.write("\n".join(paths))
    with open(ps1, "w", encoding="utf-8") as f:
        f.write("param($List)\n$w = New-Object -ComObject Word.Application\n$w.Visible = $false\n"
                "foreach ($p in Get-Content -Encoding UTF8 $List) {\n"
                "  $doc = $w.Documents.Open($p)\n  $doc.SaveAs([ref]($p -replace '\\.docx$','.pdf'), [ref]17)\n"
                "  $doc.Close()\n  Remove-Item -LiteralPath $p\n}\n$w.Quit()\n")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1, "-List", lst], check=True)


def _local_number(n):
    """'+91 90000 12345' → '90000 12345' (the resume prints '+91 ' itself)."""
    n = n.strip()
    return n[3:].strip() if n.startswith("+91") else n


def make(email, phone, pdf=False, seed=2026, wa_numbers=()):
    """wa_numbers: give the 3 strong candidates of the FIRST job these phone numbers (one each) and copy their
    resumes to test-data\\Start with 3\\<job>, so the WhatsApp bot can chat with 3 different people."""
    rng = random.Random(seed)
    starters = []
    os.makedirs(os.path.join(OUT, "Job Descriptions"), exist_ok=True)
    names = people(rng, len(JOBS) * 10)
    meta, to_convert = [], []
    for ji, j in enumerate(JOBS):
        title = j[0]
        d = Document()
        for i, line in enumerate(jd_text(j).splitlines()):
            if i == 0:
                d.add_heading(line, level=1)
            elif line in ("About the role", "Responsibilities", "Must-have skills", "Nice to have", "Qualifications"):
                d.add_heading(line, level=2)
            elif line:
                d.add_paragraph(line)
        d.save(os.path.join(OUT, "Job Descriptions", f"{title.replace('/', '-')}.docx"))
        folder = os.path.join(OUT, "Resumes", title.replace("/", "-"))  # the inbox matches it to the job anyway
        os.makedirs(folder, exist_ok=True)
        for k, fit in enumerate(["strong"] * 3 + ["partial"] * 4 + ["weak"] * 3):
            first, last = names[ji * 10 + k]
            p = os.path.join(folder, f"{first} {last} - Resume.docx")
            ph = phone
            if ji == 0 and k < len(wa_numbers):
                ph = _local_number(wa_numbers[k])
                starters.append(p)
            resume(rng, j, f"{first} {last}", fit, email, _local_number(ph)).save(p)
            if pdf and k % 2:
                to_convert.append(p)
        meta.append({"title": title, "department": j[1], "location": j[2], "min_exp": j[3], "max_exp": j[4],
                     "must_have_skills": ", ".join(j[5]), "nice_to_have_skills": ", ".join(j[6]),
                     "jd_text": jd_text(j), "role_type": "ONSITE"})
    if to_convert:
        to_pdf(to_convert)
    if starters:
        import shutil
        dest = os.path.join(OUT, "Start with 3", JOBS[0][0].replace("/", "-"))
        os.makedirs(dest, exist_ok=True)
        for p in starters:
            src = p if os.path.exists(p) else p[:-5] + ".pdf"
            shutil.copy2(src, dest)
    with open(os.path.join(OUT, "jobs.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    return meta


def load_jobs():
    """Create the 10 test jobs in MITRA (skips titles that already exist)."""
    from app import db
    db.init_db()
    with open(os.path.join(OUT, "jobs.json"), encoding="utf-8") as f:
        meta = json.load(f)
    made = []
    for m in meta:
        if db.one("SELECT 1 FROM jobs WHERE title=?", (m["title"],)):
            continue
        jid = db.insert("jobs", dict(m))
        db.log("job", jid, "created", "Test job (scripts/make_test_data.py)", "test data")
        made.append((jid, m["title"]))
    return made


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--email")
    ap.add_argument("--phone")
    ap.add_argument("--pdf", action="store_true")
    ap.add_argument("--load-jobs", action="store_true")
    ap.add_argument("--wa-numbers", default="", help="comma-separated WhatsApp numbers for the first job's top 3")
    a = ap.parse_args()
    if a.email and a.phone:
        wa = [n for n in a.wa_numbers.split(",") if n.strip()]
        print(f"{len(make(a.email, a.phone, a.pdf, wa_numbers=wa))} jobs, {len(JOBS) * 10} resumes written to {OUT}")
    if a.load_jobs:
        for jid, t in load_jobs():
            print(f"created job #{jid}: {t}")
