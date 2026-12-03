r"""Builds the two Word documents in docs\ (no Node needed — python-docx):

  docs\MITRA-How-It-Works-and-User-Guide.docx   high level: what MITRA does, how it works, how each person uses it
  docs\MITRA-SIT-Deployment-Guide.docx          moving the code to the SIT environment, step by step

Run:  %LOCALAPPDATA%\MITRA\venv\Scripts\python docs\source\build_word_docs.py
Public repo: no real names, emails, phone numbers, addresses or secrets in here — placeholders only.
"""
import os
from datetime import date

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor, Cm

NAVY, BLUE, CYAN, MUTED = RGBColor(0x0B, 0x1F, 0x45), RGBColor(0x1F, 0x6F, 0xFF), RGBColor(0x16, 0xC1, 0xE8), RGBColor(0x5B, 0x6B, 0x82)
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VERSION = "v1.2"
TODAY = date.today().strftime("%d %B %Y")


# ---------------------------------------------------------------- helpers
def new_doc(title, subtitle):
    d = Document()
    sec = d.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Cm(2.2))
    sec.top_margin, sec.bottom_margin = Cm(2.0), Cm(2.0)
    st = d.styles
    st["Normal"].font.name = "Calibri"
    st["Normal"].font.size = Pt(11)
    st["Normal"].paragraph_format.space_after = Pt(6)
    for name, size, color in (("Heading 1", 18, NAVY), ("Heading 2", 14, BLUE), ("Heading 3", 12, NAVY)):
        s = st[name]
        s.font.name, s.font.size, s.font.bold, s.font.color.rgb = "Calibri", Pt(size), True, color
        s.element.rPr.rFonts.set(qn("w:asciiTheme"), "") if s.element.rPr is not None and s.element.rPr.rFonts is not None else None
        s.paragraph_format.space_before = Pt(16 if name == "Heading 1" else 12)
        s.paragraph_format.space_after = Pt(6)
        s.paragraph_format.keep_with_next = True
    # cover
    p = d.add_paragraph()
    p.paragraph_format.space_before = Pt(120)
    r = p.add_run("MITRA")
    r.font.size, r.font.bold, r.font.color.rgb = Pt(40), True, NAVY
    p = d.add_paragraph()
    r = p.add_run("Mobily Infotech Recruitment Assistant")
    r.font.size, r.font.color.rgb = Pt(14), BLUE
    p = d.add_paragraph()
    p.paragraph_format.space_before = Pt(36)
    r = p.add_run(title)
    r.font.size, r.font.bold = Pt(24), True
    p = d.add_paragraph()
    r = p.add_run(subtitle)
    r.font.size, r.font.color.rgb = Pt(13), MUTED
    p = d.add_paragraph()
    p.paragraph_format.space_before = Pt(48)
    r = p.add_run(f"Version {VERSION} · {TODAY}")
    r.font.size, r.font.color.rgb = Pt(11), MUTED
    footer = sec.footer.paragraphs[0]
    footer.text = f"MITRA — {title} · {VERSION}"
    footer.runs[0].font.size, footer.runs[0].font.color.rgb = Pt(8), MUTED
    page_break(d)
    return d


def page_break(d):
    d.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def h(d, text, level=1):
    return d.add_heading(text, level=level)


def para(d, text, bold_lead=None, italic=False):
    p = d.add_paragraph()
    if bold_lead:
        p.add_run(bold_lead).bold = True
    r = p.add_run(text)
    r.italic = italic
    return p


def bullets(d, items, style="List Bullet"):
    for it in items:
        p = d.add_paragraph(style=style)
        if isinstance(it, tuple):
            p.add_run(it[0]).bold = True
            p.add_run(it[1])
        else:
            p.add_run(it)


def steps(d, items, start=1):
    """Numbered steps that restart at 1 for every list (Word's List Number style keeps counting across the document)."""
    for n, it in enumerate(items, start=start):
        p = d.add_paragraph()
        p.paragraph_format.left_indent = Cm(0.9)
        p.paragraph_format.first_line_indent = Cm(-0.6)
        p.add_run(f"{n}.  ").bold = True
        if isinstance(it, tuple):
            p.add_run(it[0]).bold = True
            p.add_run(it[1])
        else:
            p.add_run(it)


def shade(cell, hex_fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcPr.append(shd)


def table(d, header, rows, widths=None):
    t = d.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, text in enumerate(header):
        c = t.rows[0].cells[i]
        c.text = ""
        r = c.paragraphs[0].add_run(text)
        r.bold, r.font.color.rgb, r.font.size = True, RGBColor(0xFF, 0xFF, 0xFF), Pt(10)
        c.paragraphs[0].paragraph_format.keep_with_next = True   # header never alone at the bottom of a page
        shade(c, "0B1F45")
    trPr = t.rows[0]._tr.get_or_add_trPr()
    rep = OxmlElement("w:tblHeader"); rep.set(qn("w:val"), "true"); trPr.append(rep)   # repeat on each page
    for ri, row in enumerate(rows):
        cells = t.add_row().cells
        for i, text in enumerate(row):
            cells[i].text = ""
            r = cells[i].paragraphs[0].add_run(str(text))
            r.font.size = Pt(10)
            if i == 0:
                r.bold = True
            if ri % 2:
                shade(cells[i], "F2F6FC")
    if widths:   # fixed layout, or Word squeezes narrow columns into one-letter lines
        t.autofit = False
        tblPr = t._tbl.tblPr
        lay = OxmlElement("w:tblLayout"); lay.set(qn("w:type"), "fixed"); tblPr.append(lay)
        for i, w in enumerate(widths):
            t.columns[i].width = Cm(w)
        for row in t.rows:
            for i, w in enumerate(widths):
                row.cells[i].width = Cm(w)
    d.add_paragraph()
    return t


def note(d, text, label="Note"):
    t = d.add_table(rows=1, cols=1)
    c = t.rows[0].cells[0]
    shade(c, "EAF6FD")
    c.text = ""
    p = c.paragraphs[0]
    r = p.add_run(label + ": ")
    r.bold, r.font.color.rgb = True, BLUE
    p.add_run(text)
    d.add_paragraph()


def code(d, text):
    for line in text.strip("\n").split("\n"):
        p = d.add_paragraph()
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.left_indent = Cm(0.6)
        r = p.add_run(line)
        r.font.name, r.font.size = "Consolas", Pt(9.5)
        r._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
    d.add_paragraph()


# ================================================================ 1. How it works + user guide
def guide():
    d = new_doc("How it works and how to use it", "A high-level guide for HR, approvers, recruiters, interview panels, vendors and admins")

    h(d, "1. What MITRA is")
    para(d, "MITRA is Mobily Infotech's recruitment assistant. It runs the whole hiring journey in one place — from the job "
            "requisition (JRF) to the new joiner's first day — and connects to the tools the company already uses: Microsoft "
            "Teams and Outlook (through Power Automate), WhatsApp, email, the careers website and Claude AI.")
    para(d, "Routine work is automatic (ranking CVs, asking candidates for details, sending invites, collecting documents). "
            "Every decision — approvals, document checks, hiring decisions — stays with people.")

    h(d, "2. The hiring journey")
    table(d, ["#", "Step", "Who", "What happens"], [
        ["1", "Job requisition (JRF)", "HR team", "HR raises the JRF in MITRA. 'Create with AI' writes the job description and fills title, department, location, experience and skills."],
        ["2", "3-level approval", "HR head → Finance head → CEO", "Each level approves in Microsoft Teams or in MITRA. Approvers can view and edit the JRF while it waits for them."],
        ["3", "Job post review", "HR team (HR, HR head, recruiters)", "Anyone in the HR team reviews the LinkedIn / careers post and approves it."],
        ["4", "Job published", "Automatic", "Sourcing 'Mobily Infotech careers website' (default) → careers website. Sourcing 'Vendor' → vendor portal only."],
        ["5", "Applications arrive", "Candidates, vendors", "From the careers website, the vendor portal, Zoho Recruit or the resume inbox folder."],
        ["6", "AI ranking", "Automatic (Claude AI)", "Every CV is scored against the job and sorted: strong / good / possible / not a fit."],
        ["7", "Shortlist", "HR / recruiter", "One click sends WhatsApp + email asking for notice period, current and expected CTC, location — plus the candidate-portal sign-in."],
        ["8", "Panel review & interviews", "Panel, HR", "Panel reviews the profile by email buttons. HR schedules up to 3 rounds; Teams meetings are created automatically; feedback 1–10 by email buttons."],
        ["9", "Documents", "Candidate, HR", "Candidate uploads documents in the candidate portal or sends them on WhatsApp; HR verifies each one."],
        ["10", "RFA (offer approval)", "HR head → Finance head → CEO", "Request for approval in the company RFA format, with every candidate detail and the budget check."],
        ["11", "Offer & onboarding", "HR, candidate", "HR uploads the offer letter; the candidate accepts online; HR marks the candidate onboarded. Portal access then ends."],
    ], widths=[0.8, 3.4, 3.6, 8.8])

    h(d, "3. Who uses MITRA and what they see")
    table(d, ["Person", "Signs in at", "What they see and do"], [
        ["Admin", "MITRA login", "Everything, including Settings, users and roles, approvers, demo data and deleting data."],
        ["HR head", "MITRA login", "Approves JRF and RFA level 1; full HR work; reviews job posts."],
        ["HR / HR executive", "MITRA login", "Raises JRFs, reviews job posts, works candidates, schedules interviews, documents, RFA, offers, vendors."],
        ["Recruiter", "MITRA login", "Candidate work: shortlisting, contact, interviews, job-post review, vendors. An HR extra role adds HR rights."],
        ["Hiring manager (HOD)", "MITRA login", "Sees jobs and candidates of their area and their requisitions; records interview results."],
        ["Finance head / CEO", "MITRA login", "View JRFs; approve (and edit while approving) JRF and RFA levels 2 and 3; a dashboard of the big picture."],
        ["Interview panel", "MITRA login", "Only their own interviews: candidate, role, round, time and the Teams link. Nothing else."],
        ["Vendor (agency)", "MITRA → Vendor sign-in", "Open requirements for vendors, submit candidates with a resume, follow every profile they sent."],
        ["Candidate", "MITRA → Candidate sign-in", "Their application status, interviews and the document checklist with upload buttons."],
    ], widths=[3.4, 3.6, 9.6])
    para(d, "An Admin can change any person's role, add extra roles (for example a recruiter who also acts as HR) and switch "
            "single rights on or off on the person's Edit page (Settings → Users & roles → ✏️ Edit).")

    h(d, "4. How it works")
    h(d, "4.1 The parts", 2)
    table(d, ["Part", "What it does"], [
        ["MITRA application", "The web application (Python / FastAPI) with its database (SQLite file) and uploaded files. All pages, rules and data live here."],
        ["Claude AI", "Ranks CVs, writes job descriptions, drafts messages and runs the WhatsApp assistant. Every call is logged with its cost."],
        ["Power Automate (Microsoft)", "Flows that collect work from MITRA every 2 minutes: Teams approval cards (JRF, RFA), Outlook emails, Teams interview meetings, panel questions with buttons."],
        ["WhatsApp (Meta Cloud API)", "Candidate chat: first message, details, interview slots, documents, portal sign-in."],
        ["Careers website", "Public site (Vercel) that shows approved jobs and sends applications with the resume into MITRA."],
        ["Vendor portal and candidate portal", "Pages inside MITRA with their own sign-in, reachable from the internet through MITRA's public address."],
        ["Public address (ngrok today)", "A fixed https address that lets Microsoft, Meta, the careers website, vendors and candidates reach MITRA. Pages for staff stay private unless Remote access is switched on."],
        ["Zoho Recruit (optional)", "Imports jobs and applicants."],
    ], widths=[4.6, 12])
    h(d, "4.2 How the pieces talk", 2)
    bullets(d, [
        ("MITRA never logs in to Microsoft. ", "It puts work in an outbox (emails, meetings, approvals). Power Automate flows ask MITRA every 2 minutes for new items through the public address, do the work in Teams / Outlook, and report back."),
        ("Approvals come back by link. ", "When an approver presses Approve in Teams, the flow calls MITRA's decision address; the next level starts at once."),
        ("WhatsApp is pushed by Meta. ", "Meta sends every candidate reply to MITRA's signed webhook; MITRA answers through the WhatsApp Cloud API."),
        ("The careers website asks MITRA. ", "It reads the list of approved jobs and posts applications to MITRA with a shared secret."),
        ("So the public address must be running ", "whenever MITRA runs — otherwise emails, Teams invites, WhatsApp replies and the careers website stop."),
    ])
    h(d, "4.3 Safety built in", 2)
    bullets(d, [
        "Everyone signs in. From outside the laptop, a password must be 8+ characters and not the user name.",
        "Webhooks check their own secret or signature; secrets are entered in Settings, never in code.",
        "Automatic features are switches in Settings; new ones start OFF.",
        "Demo data (sample jobs and candidates) is never emailed, sent on WhatsApp, put in Teams or shown on the careers site.",
        "Interview panels, vendors and candidates see only their own items.",
    ])

    h(d, "5. Using MITRA, step by step")
    h(d, "5.1 Signing in and the dashboard", 2)
    para(d, "Open MITRA and sign in with your user name and password. The dashboard greets you with what needs you today: "
            "approvals waiting for you (grouped by type), your to-do list and a few numbers for your role. HR, recruiters "
            "and Admin also see the full hiring charts below.")
    h(d, "5.2 Raising a JRF (HR)", 2)
    steps(d, ["Requisitions (JRF) → + New requisition.",
              "Click 'Create with AI', describe the role in two or three lines, and let Claude fill the job description, title, department, location (Bangalore by default), experience, skills and more. Check every field.",
              "Sourcing Details: 'Mobily Infotech careers website' (default) or 'Vendor'.",
              "Save the draft, then Raise. The approval goes to the HR head, then Finance head, then CEO.",
              "A draft or a JRF still in approval can be deleted with 🗑 Delete JRF."])
    h(d, "5.3 Approving (HR head, Finance head, CEO)", 2)
    para(d, "Approve from the Teams card, or in MITRA → Approvals (grouped by type: JRF, RFA, job post …). Open the item to "
            "read or edit the full form before approving. Only the person named for a level in Settings → Approvers (or "
            "their backup) can decide it.")
    h(d, "5.4 Job post and publishing (HR team)", 2)
    para(d, "After the JRF is approved, the job post is drafted. Anyone in the HR team approves it under Approvals or on the "
            "job's 'Job post & LinkedIn' tab. It then appears on the careers website, or on the vendor portal for vendor jobs.")
    h(d, "5.5 Working candidates (HR, recruiters)", 2)
    steps(d, ["Open the job: candidates are already ranked by AI with a short reason.",
              "Click Shortlist. MITRA sends the WhatsApp message and the email asking for notice period and CTC, with the candidate-portal sign-in.",
              "Replies land on the candidate page; the WhatsApp assistant collects the details.",
              "Send the profile to the panel (email with Proceed / Hold / Not suitable buttons).",
              "Schedule the interview: the Teams meeting goes to the candidate, the panel and anyone you add.",
              "After the interview the panel answers 1–10 by email buttons; you decide: next round, proceed or reject.",
              "Proceed asks the candidate for documents (portal, WhatsApp and email). Verify each document.",
              "Raise the RFA in the company format; after approval upload the offer letter. The candidate accepts online; mark them onboarded when they join."])
    h(d, "5.6 Interview panel", 2)
    para(d, "Sign in to see 'My interviews': candidate, role, round, date and time, and the 'Join Teams meeting' button. "
            "Feedback is requested by email with buttons after each interview.")
    h(d, "5.7 Vendors", 2)
    para(d, "HR or a recruiter creates the agency under Vendors (the vendor gets a welcome email with the sign-in). The vendor "
            "signs in through 'Vendor sign-in', opens a requirement, submits candidates with a resume and follows each "
            "profile: received, shortlisted, interview scheduled, selected, offer released, joined.")
    h(d, "5.8 Candidates", 2)
    para(d, "At shortlist the candidate receives the portal link, user name and password by email (and on WhatsApp after "
            "replying YES). In the portal they see their status and interviews and upload the documents HR asks for. "
            "Access ends automatically when they are onboarded or rejected.")
    h(d, "5.9 Admin", 2)
    bullets(d, [
        ("Users & roles: ", "add people, set sign-in, edit role / extra roles / rights, email the sign-in through Power Automate."),
        ("Approvers: ", "name the HR head, Finance head and CEO (and backups) who receive each approval level."),
        ("Settings: ", "Claude key, WhatsApp, email route, Power Automate secret, careers and vendor secrets, remote access, first WhatsApp message, automatic switches."),
        ("Demo data: ", "load or remove sample jobs and candidates for demonstrations (never sent anywhere)."),
    ])

    h(d, "6. Daily running checklist")
    table(d, ["Start", "Why", "If it is not running"], [
        ["Start MITRA", "The application itself (port 8001).", "Nobody can use MITRA."],
        ["Start MITRA ngrok", "The fixed public address for Power Automate, WhatsApp, the careers site, vendors and candidates.", "No emails, Teams invites, WhatsApp replies; careers site shows no jobs."],
        ["Start MITRA tunnel (optional)", "Cloudflare address for staff who use MITRA from another computer (Remote access ON).", "Only people on the MITRA computer can use it."],
    ], widths=[4, 6.6, 6])

    h(d, "7. Common questions")
    table(d, ["Question", "Answer"], [
        ["Emails or Teams invites are not going out", "Check the ngrok window is open, the Power Automate flows are on and their secret matches Settings."],
        ["A job is approved but not on the careers site", "Check ngrok is running and Settings → Careers website connection is ON. Vendor-sourced jobs go only to the vendor portal."],
        ["An approver does not see the approval", "Check Settings → Approvers names that person's work email for the level."],
        ["A WhatsApp message shows 'failed'", "Meta only delivers plain messages to people who wrote in the last 24 hours; the first message needs the candidate's YES."],
        ["Someone cannot sign in from outside", "Remote access must be ON and their password 8+ characters, not their user name."],
    ], widths=[5.6, 11])
    out = os.path.join(OUT, "MITRA-How-It-Works-and-User-Guide.docx")
    d.save(out)
    return out


# ================================================================ 2. SIT deployment guide
def sit():
    d = new_doc("SIT deployment guide", "Moving MITRA from the development laptop to the SIT (System Integration Testing) environment")

    h(d, "1. Purpose and scope")
    para(d, "This guide moves MITRA to a SIT server so that HR, approvers and testers can test it end to end with the "
            "company's Teams, Outlook, WhatsApp and careers website, without depending on a laptop. It covers the server, "
            "the code, configuration, integrations, testing, backups and updates.")
    note(d, "SIT must start with an empty database and test candidates only. Never copy real candidate data into SIT.", "Rule")

    h(d, "2. Target architecture in SIT")
    table(d, ["Component", "In SIT"], [
        ["Server", "One VM (VMware) — Windows Server 2022 or Ubuntu 22.04 LTS."],
        ["MITRA", "Python 3.12 virtual environment, run as a service on 127.0.0.1:8001 (one process: the database is a single SQLite file)."],
        ["Reverse proxy", "IIS (with URL Rewrite + ARR) on Windows, or nginx on Linux, serving HTTPS on port 443 and forwarding to 127.0.0.1:8001."],
        ["Public address", "A company hostname, e.g. https://mitra-sit.<company-domain>, reachable from the internet (needed by Microsoft Power Automate, Meta WhatsApp and the careers website). Alternative: a Cloudflare named tunnel on a company domain."],
        ["Data", "The database file and the uploads folder on the VM data disk, backed up daily."],
        ["Integrations", "SIT copies of the Power Automate flows, a WhatsApp test number, the careers website (Vercel) pointed to the SIT address, an SMTP relay if used."],
    ], widths=[3.6, 13])

    h(d, "3. What to ask the service desk (prerequisites)")
    table(d, ["Item", "Requirement"], [
        ["VM size", "4 vCPU, 8 GB RAM, 60 GB disk (more disk if many resumes are expected)."],
        ["Operating system", "Windows Server 2022 or Ubuntu 22.04 LTS, with a local admin / sudo account for the install."],
        ["Software", "Python 3.12, Git; IIS with URL Rewrite + Application Request Routing (Windows) or nginx (Linux)."],
        ["DNS + certificate", "A hostname (e.g. mitra-sit.<company-domain>) and a TLS certificate for it."],
        ["Inbound (internet → VM)", "HTTPS 443 to the reverse proxy — used by Power Automate, Meta (WhatsApp webhook), the careers website, vendors and candidates."],
        ["Outbound (VM → internet), HTTPS 443", "api.anthropic.com (Claude AI) · graph.facebook.com (WhatsApp) · accounts.zoho.in and recruit.zoho.in (Zoho, if used) · pypi.org and files.pythonhosted.org (install) · github.com (code)."],
        ["Email", "An SMTP relay host, port and sender address (if candidate emails go by SMTP), otherwise Power Automate sends them."],
        ["Accounts", "A service account for Power Automate flows in the company tenant; a Meta WhatsApp test number for SIT."],
    ], widths=[4.4, 12.2])

    h(d, "4. Moving the code to SIT")
    p = para(d, "The code lives in the GitHub repository (branch for this release: ")
    p.add_run(f"{VERSION}-sit-ready-full-hiring").bold = True
    p.add_run(").")
    para(d, "Data never travels with the code: the database, uploads, backups and local user lists are excluded by .gitignore.")
    h(d, "4.1 Windows Server", 2)
    steps(d, ["Install Python 3.12 (tick 'Add python.exe to PATH') and Git.",
              "Choose folders: code in D:\\MITRA\\app, data in D:\\MITRA\\data.",
              "Clone and check out the release branch:"])
    code(d, f"""
git clone https://github.com/<owner>/MITRA.git D:\\MITRA\\app
cd D:\\MITRA\\app
git checkout {VERSION}-sit-ready-full-hiring
python -m venv D:\\MITRA\\venv
D:\\MITRA\\venv\\Scripts\\python -m pip install --upgrade pip
D:\\MITRA\\venv\\Scripts\\python -m pip install -r requirements.txt
""")
    steps(d, ["Point MITRA to the data folder and turn on safe mode for the very first start (nothing is sent):"])
    code(d, r"""
setx MITRA_DB "D:\MITRA\data\mitra.db" /M
$env:MITRA_DB = "D:\MITRA\data\mitra.db"; $env:MITRA_SAFE_MODE = "1"
D:\MITRA\venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
""")
    para(d, "The first start creates every table and the uploads folder next to the database. Stop it with Ctrl+C.")
    h(d, "4.2 Ubuntu (alternative)", 2)
    code(d, f"""
sudo apt update && sudo apt install -y python3.12 python3.12-venv git nginx
sudo mkdir -p /opt/mitra && sudo chown $USER /opt/mitra
git clone https://github.com/<owner>/MITRA.git /opt/mitra/app && cd /opt/mitra/app
git checkout {VERSION}-sit-ready-full-hiring
python3.12 -m venv /opt/mitra/venv && /opt/mitra/venv/bin/pip install -r requirements.txt
mkdir -p /opt/mitra/data
""")
    h(d, "4.3 Users for SIT", 2)
    para(d, "Copy scripts/users.example.json to scripts/users.local.json on the server, put in the SIT testers (name, role, "
            "extra roles, work email, user name, password) and the approver for each level, then run:")
    code(d, r"""
$env:MITRA_DB = "D:\MITRA\data\mitra.db"
D:\MITRA\venv\Scripts\python scripts\reset_and_seed_users.py --yes
""")
    note(d, "This script empties the database before adding the users. Run it only on a new SIT database. Give every SIT "
            "user a password of 8+ characters that is not their user name.", "Careful")

    h(d, "5. Run MITRA as a service")
    h(d, "5.1 Windows (NSSM)", 2)
    code(d, r"""
nssm install MITRA D:\MITRA\venv\Scripts\python.exe "-m uvicorn app.main:app --host 127.0.0.1 --port 8001"
nssm set MITRA AppDirectory D:\MITRA\app
nssm set MITRA AppEnvironmentExtra MITRA_DB=D:\MITRA\data\mitra.db
nssm set MITRA AppStdout D:\MITRA\data\logs\mitra.log
nssm set MITRA AppStderr D:\MITRA\data\logs\mitra.log
nssm set MITRA Start SERVICE_AUTO_START
nssm start MITRA
""")
    para(d, "Then in IIS create a site for mitra-sit.<company-domain> with the HTTPS certificate and a URL Rewrite reverse-proxy "
            "rule to http://127.0.0.1:8001. Keep the original Host header and add X-Forwarded-Proto = https.")
    h(d, "5.2 Ubuntu (systemd + nginx)", 2)
    code(d, """
# /etc/systemd/system/mitra.service
[Unit]
Description=MITRA
After=network.target
[Service]
WorkingDirectory=/opt/mitra/app
Environment=MITRA_DB=/opt/mitra/data/mitra.db
ExecStart=/opt/mitra/venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --proxy-headers
Restart=always
User=mitra
[Install]
WantedBy=multi-user.target

# /etc/nginx/sites-available/mitra   (then: ln -s, nginx -t, systemctl reload nginx)
server {
  listen 443 ssl;  server_name mitra-sit.<company-domain>;
  ssl_certificate /etc/ssl/mitra-sit.crt;  ssl_certificate_key /etc/ssl/mitra-sit.key;
  client_max_body_size 20m;
  location / { proxy_pass http://127.0.0.1:8001; proxy_set_header Host $host;
               proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for; proxy_set_header X-Forwarded-Proto https; }
}
""")
    note(d, "MITRA treats any request that arrives with forwarding headers as coming 'from outside': staff pages then need "
            "Settings → Remote access = ON and real passwords. Webhooks, the vendor portal and the candidate portal always work.")

    h(d, "6. Configure MITRA in SIT (Settings)")
    table(d, ["Setting", "Value in SIT"], [
        ["Public address of MITRA", "https://mitra-sit.<company-domain> (replaces the ngrok address)."],
        ["Remote access", "ON, so testers can sign in from their own computers."],
        ["Claude AI", "A SIT API key (separate from production, so costs are visible)."],
        ["Power Automate secret (approval feed token)", "A new long random secret — paste the same value into the SIT flows."],
        ["Careers / vendor secrets", "New secrets; the same values go into the SIT careers website (Vercel) environment variables."],
        ["WhatsApp", "The SIT test number's Phone number ID, a token, the app secret, a verify token; webhook in Meta = https://mitra-sit.<company-domain>/webhooks/whatsapp."],
        ["Email", "SMTP relay details, or leave candidate mails on the Power Automate route."],
        ["Approvers", "The SIT HR head, Finance head and CEO testers."],
        ["Automatic switches (agent, auto-contact, auto-rank)", "Start OFF; switch on one at a time while testing."],
        ["Zoho (optional)", "Register https://mitra-sit.<company-domain>/zoho/callback as the redirect URI in the Zoho API console."],
    ], widths=[5.6, 11])

    h(d, "7. Integrations to point at SIT")
    h(d, "7.1 Power Automate", 2)
    steps(d, ["Export each MITRA flow (approvals, emails, interviews, panel mail, panel questions) and import it as a SIT copy, or 'Save as' with ' SIT' in the name.",
              "In each SIT flow replace the old address with https://mitra-sit.<company-domain> in every HTTP step (feeds such as /webhooks/outbox/mail?claim=1 and the done / decide / answer calls).",
              "Replace the token placeholder with the SIT secret from Settings.",
              "Turn the SIT flows on; keep the laptop flows off during SIT so two copies don't pick up the same work."])
    h(d, "7.2 Careers website", 2)
    para(d, "Create a SIT deployment (or a Vercel preview) of the careers repository with MITRA_URL = https://mitra-sit.<company-domain> "
            "and MITRA_CAREERS_TOKEN = the SIT careers secret. In MITRA set the Careers website address to that URL.")
    h(d, "7.3 WhatsApp", 2)
    para(d, "In the Meta developer app, set the webhook to the SIT address with the SIT verify token and subscribe to "
            "'messages'. Use a test number and only testers' phones.")

    h(d, "8. SIT test plan (smoke tests)")
    table(d, ["#", "Test", "Expected result"], [
        ["1", "Sign in as each role (Admin, HR head, HR, recruiter, HOD, Finance, CEO, panel)", "Each sees only their own menu and dashboard."],
        ["2", "HR raises a JRF with 'Create with AI'", "Fields filled; JRF goes to HR head; Teams card arrives within ~2 minutes."],
        ["3", "Approve all three levels (Teams and portal)", "Job created; job post appears for the HR team to review."],
        ["4", "Approve the job post", "Job visible on the SIT careers website (or vendor portal for Vendor sourcing)."],
        ["5", "Apply on the careers site with a test CV", "Candidate in MITRA, ranked by AI; thank-you email (if ON)."],
        ["6", "Shortlist", "Email with CTC questions + portal sign-in; WhatsApp first message; portal sign-in after YES."],
        ["7", "Panel review + schedule interview", "Panel email with buttons; Teams meeting for candidate and panel."],
        ["8", "Panel feedback 1–10, proceed", "Score recorded; documents requested; candidate uploads in the portal."],
        ["9", "RFA → offer → accept → onboarded", "Approvals in Teams; offer letter email; acceptance banner; portal access ends."],
        ["10", "Vendor: create, sign in, submit, follow status", "Welcome email; submission visible to HR; status updates for the vendor."],
        ["11", "Panel account", "Sees only own interviews and the Teams link."],
        ["12", "Automated tests on the server", "tests\\run_tests.ps1 (or the same files with python) → all pass."],
    ], widths=[0.8, 7, 8.8])
    para(d, "Demo data can be loaded for demonstrations (Settings → Job posts, JRFs & candidates → Load demo data) — it is "
            "never sent anywhere.")

    h(d, "9. Backups, logs and monitoring")
    bullets(d, [
        ("Database: ", "one file (mitra.db). Back it up daily with a scheduled copy while MITRA is stopped, or with SQLite's online backup; keep 14 days."),
        ("Files: ", "the uploads folder (resumes, documents, offer letters) next to the database."),
        ("Logs: ", "the service log file plus Settings → Integration log and Claude AI usage inside MITRA."),
        ("Health check: ", "https://mitra-sit.<company-domain>/login must answer; Power Automate run history shows each 2-minute poll."),
    ])

    h(d, "10. Updating SIT to a new version")
    steps(d, ["Back up the database and the uploads folder.",
              "git fetch, then git checkout the new release branch (each release has its own vX.Y branch).",
              "pip install -r requirements.txt (picks up new libraries).",
              "Restart the MITRA service. New tables and columns are added automatically on start.",
              "Run the smoke tests in section 8."])
    para(d, "Rollback: stop the service, check out the previous branch, restore the database backup taken before the update, start the service.")

    h(d, "11. Security checklist before testers join")
    bullets(d, [
        "Every SIT user has a personal password (8+ characters, not the user name); the default admin password is changed.",
        "HTTPS only; the certificate is valid; port 8001 is not open to the network (only the reverse proxy reaches it).",
        "Secrets (Claude key, WhatsApp token, flow secret, careers / vendor secrets) are entered in Settings — never in code or chat.",
        "Only test candidates; no production data copied.",
        "The GitHub repository is public: never commit databases, uploads, users.local.json or secrets (all are in .gitignore).",
    ])

    h(d, "12. Known limits and next steps")
    bullets(d, [
        "One MITRA process per database (SQLite). For production, plan a managed database (e.g. PostgreSQL) before scaling out.",
        "The LinkedIn posting flow is not built yet; the careers website is a demo page.",
        "Production will need the same steps with production flows, a production WhatsApp number and a company domain.",
    ])
    out = os.path.join(OUT, "MITRA-SIT-Deployment-Guide.docx")
    d.save(out)
    return out


if __name__ == "__main__":
    for path in (guide(), sit()):
        print("wrote", path)
