const fs = require("fs");
const {
  Document, Packer, Paragraph, TextRun, Table, TableRow, TableCell, WidthType, ShadingType, AlignmentType,
  HeadingLevel, LevelFormat, PageBreak, Footer, Header, PageNumber, BorderStyle, TableOfContents, VerticalAlign,
} = require("docx");

const OUT = process.argv[2];
const FONT = "Arial";
const BLUE = "3B5BDB", INK = "1D2430", MUTED = "6B7280";
const W = 9638; // A4 content width in DXA (11906 - 2 x 1134 margins)

// ---------- helpers ----------
const run = (text, o = {}) => new TextRun({ text, font: FONT, ...o });
const P = (parts, o = {}) => new Paragraph({
  spacing: { after: 120, line: 290 }, ...o,
  children: (Array.isArray(parts) ? parts : [parts]).map(x => typeof x === "string" ? run(x) : x),
});
const B = (t) => run(t, { bold: true });
const Bs = (t) => run(t, { bold: true, size: 18 });
const H1 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_1, children: [run(t)] });
const H2 = (t) => new Paragraph({ heading: HeadingLevel.HEADING_2, children: [run(t)] });
const bullet = (parts, level = 0) => new Paragraph({
  numbering: { reference: "bullets", level }, spacing: { after: 60, line: 280 },
  children: (Array.isArray(parts) ? parts : [parts]).map(x => typeof x === "string" ? run(x) : x),
});
const step = (parts, ref = "steps") => new Paragraph({
  numbering: { reference: ref, level: 0 }, spacing: { after: 60, line: 280 },
  children: (Array.isArray(parts) ? parts : [parts]).map(x => typeof x === "string" ? run(x) : x),
});
const note = (text, fill = "EEF2FF") => new Table({
  width: { size: W, type: WidthType.DXA }, columnWidths: [W],
  rows: [new TableRow({ children: [new TableCell({
    width: { size: W, type: WidthType.DXA }, shading: { type: ShadingType.CLEAR, color: "auto", fill },
    margins: { top: 120, bottom: 120, left: 180, right: 180 },
    borders: { top: { style: BorderStyle.NONE }, bottom: { style: BorderStyle.NONE }, right: { style: BorderStyle.NONE },
               left: { style: BorderStyle.SINGLE, size: 24, color: BLUE } },
    children: (Array.isArray(text) ? text : [text]).map(t => typeof t === "string" ? P(t, { spacing: { after: 40 } }) : t),
  })] })],
});
const gap = () => new Paragraph({ spacing: { after: 60 }, children: [] });

const border = { style: BorderStyle.SINGLE, size: 4, color: "D9DEE5" };
const borders = { top: border, bottom: border, left: border, right: border };
function table(widths, header, rows, opts = {}) {
  const total = widths.reduce((a, b) => a + b, 0);
  const cell = (content, i, isHead, fill) => new TableCell({
    width: { size: widths[i], type: WidthType.DXA }, borders, verticalAlign: VerticalAlign.CENTER,
    margins: { top: 70, bottom: 70, left: 110, right: 110 },
    shading: { type: ShadingType.CLEAR, color: "auto", fill: isHead ? BLUE : (fill || "FFFFFF") },
    children: (Array.isArray(content) ? content : [content]).map(c => typeof c === "string" || c instanceof TextRun
      ? new Paragraph({ spacing: { after: 0, line: 260 }, children: [typeof c === "string"
          ? run(c, { size: isHead ? 18 : 18, bold: isHead, color: isHead ? "FFFFFF" : INK }) : c] })
      : c),
  });
  return new Table({
    width: { size: total, type: WidthType.DXA }, columnWidths: widths,
    rows: [
      new TableRow({ tableHeader: true, children: header.map((h, i) => cell(h, i, true)) }),
      ...rows.map((r, ri) => new TableRow({ cantSplit: true, children: r.map((c, i) =>
        cell(c, i, false, opts.fills ? opts.fills(r, ri, i) : (ri % 2 ? "F7F8FA" : "FFFFFF"))) })),
    ],
  });
}
const sm = (t, o = {}) => run(t, { size: 18, ...o });

// status chips: colour + words (never colour alone)
const STATUS = {
  live:   { label: "WORKING",          fill: "E6F4EA", color: "2B8A3E" },
  built:  { label: "READY, NOT YET USED", fill: "EEF2FF", color: "3B5BDB" },
  setup:  { label: "NEEDS SETUP",      fill: "FFF4E0", color: "B26A00" },
  todo:   { label: "NOT BUILT YET",    fill: "FDECEC", color: "C92A2A" },
};
const chip = (k) => sm(STATUS[k].label, { bold: true, color: STATUS[k].color });

// ---------- content ----------
const statusRows = [
  // [area, feature, status, what is true today, what's needed next]
  ["Running", "Start the app on a laptop (run.ps1 → localhost:8001)", "live", "Runs on this laptop; tested moving it to a new folder from the transfer zip.", "Python 3.12+ on any new laptop."],
  ["Zoho", "Connect to Zoho Recruit (sign-in)", "live", "Connected to your trial, India data centre (zoho.in). Checks Zoho every 2 minutes; last check succeeded.", "—"],
  ["Zoho", "Import job openings and applicants (with resumes) from Zoho", "built", "Built and tested with simulated Zoho data. Your Zoho trial has no jobs or candidates yet, so it hasn't pulled real data.", "Create a job + 1–2 test candidates (with resumes) in Zoho and confirm they appear."],
  ["Zoho", "Create job in Zoho from an approved JRF; push stage back to Zoho", "built", "Built, never run against your Zoho account.", "Test once; field names may need small fixes."],
  ["Zoho", "Instant updates (Zoho webhook)", "setup", "Needs a public web address (tunnel or hosting).", "Optional; the 2-minute check already works."],
  ["Resumes", "Upload resumes / import a folder", "live", "47 resumes imported into 9 jobs from the 'Akannksha' folder.", "—"],
  ["AI ranking", "Rank every resume against the JD with Claude", "live", "All 47 ranked using your Claude key: 10 strong, 19 good, 17 possible, 1 not a fit.", "These were ranked with Opus 5.5; re-rank to compare with Haiku 5.5."],
  ["AI ranking", "Choose the AI model (default: cheapest, Haiku 5.5)", "live", "Live on Haiku 5.5 (≈ $0.12 per 100 resumes); confirmed with a real call. Tested all model types.", "—"],
  ["AI ranking", "Auto-ranking ON/OFF switch", "live", "ON. Tested: when OFF, nothing is sent to Claude automatically.", "—"],
  ["AI ranking", "Claude usage & cost dashboard", "live", "Confirmed live: 9 real calls logged (1 AI outreach draft on Haiku 5.5 for $0.0004; 8 failed key-test attempts during a short network outage, all recorded). The 47 earlier rankings (~$1.36) are estimates.", "—"],
  ["Recruiting", "Hiring dashboard, jobs, ranked lists, candidate pages", "live", "Working with your 47 candidates.", "—"],
  ["Recruiting", "Candidate tracker board (★ track, next step, one-click actions)", "live", "Working; 1 candidate shortlisted so far.", "—"],
  ["Workflow", "Requisition → JRF → HR/Finance/CEO approvals → job", "live", "Tested end to end with test data; no real requisitions created yet.", "Create your first real requisition."],
  ["Workflow", "Screening, panel review, 3 interview rounds, RFA approvals, offer, onboarding", "live", "Tested end to end with test data.", "—"],
  ["Email", "Outreach / follow-up / rejection emails with templates", "setup", "Works in 'log only' mode (saved, not sent).", "Add SMTP (Settings → Email sending) or an Outlook flow to really send."],
  ["Interviews", "Schedule interviews + calendar invites to candidate and panel", "setup", "Scheduling works; invites are logged, not emailed, until email sending is set up.", "Same as email. Invites carry no time zone (fine for India)."],
  ["LinkedIn", "Post approved jobs to LinkedIn", "setup", "Approval step works; posting needs a Copilot Studio / Power Automate flow.", "Build the flow and paste its URL in Settings → LinkedIn & Microsoft."],
  ["AI extras", "Draft JD, LinkedIn post and outreach email with AI", "live", "AI outreach email drafted successfully with your key (Haiku 5.5). JD and LinkedIn drafting not tried yet.", "Try 'Draft with AI' on a job."],
  ["AI extras", "Find candidates online (AI web search)", "built", "Built and tested with simulated Claude; never run for real. Uses Sonnet 5.5.", "Run one search to confirm."],
  ["Microsoft", "Flow callbacks (LinkedIn URL, Teams decision, candidate reply)", "setup", "API built; no flow key or flows configured.", "Set the flow key when building flows."],
  ["Security", "Real login / user accounts", "todo", "Not built. 'Acting as' only switches role; anyone with the page can act as anyone.", "Microsoft Entra ID sign-in before sharing or hosting."],
  ["Copilot", "Copilot Studio agent in Teams", "todo", "Design ready (see section 9); nothing built.", "Decide hosting + licences."],
  ["Moving", "Move everything to another laptop", "live", "Transfer zip on the Desktop; restore tested.", "—"],
];

const jobsRows = [
  ["iOS Developer", "6", "6", "88"], ["Jira / Atlassian Administrator", "6", "6", "87"],
  ["Telecom Tester (OSS/BSS)", "8", "6", "83"], ["Java Developer (Junior)", "5", "5", "78"],
  ["App Connect & IIB Developer", "5", "3", "76"], ["SAP Commission Specialist", "2", "2", "74"],
  ["Oracle DBA (L2)", "4", "1", "72"], ["Tafeely Developer", "5", "0", "61"], ["API Senior Developer", "6", "0", "60"],
];

const children = [
  // ---------- cover ----------
  new Paragraph({ spacing: { before: 2600, after: 120 }, children: [run("TalentFlow", { size: 64, bold: true, color: BLUE })] }),
  new Paragraph({ spacing: { after: 360 }, children: [run("AI resume ranking and hiring workflow on Zoho Recruit", { size: 30, color: INK })] }),
  new Paragraph({ spacing: { after: 80 }, children: [run("Guide and current status", { size: 26, bold: true })] }),
  new Paragraph({ spacing: { after: 80 }, children: [run("Status as of 19 November 2026", { size: 22, color: MUTED })] }),
  new Paragraph({ spacing: { after: 80 }, children: [run("For: the hiring team (HR, recruiters, approvers) and whoever runs the app", { size: 22, color: MUTED })] }),
  new Paragraph({ children: [new PageBreak()] }),

  new Paragraph({ spacing: { after: 200 }, children: [run("Contents", { size: 32, bold: true, color: BLUE })] }),
  new TableOfContents("Contents", { hyperlink: true, headingStyleRange: "1-2" }),
  P(run("(If page numbers don't show, right-click the contents and choose Update Field.)", { size: 18, color: MUTED })),
  new Paragraph({ children: [new PageBreak()] }),

  // ---------- 1 ----------
  H1("1. TalentFlow in one page"),
  P("TalentFlow is our hiring assistant. It sits next to Zoho Recruit, reads every resume that comes in, scores it against the job description with AI (Claude), and then walks each candidate through our hiring steps, from the job requisition to onboarding, with the right approvals at each stage."),
  H2("What it does for you"),
  bullet([B("Ranks resumes automatically. "), "Each applicant gets a 0–100 match score, a 2-line summary, matched and missing skills, strengths, concerns and suggested screening questions."]),
  bullet([B("Keeps hiring moving. "), "A tracker board shows every good candidate, their stage, the next step and how long they have been waiting."]),
  bullet([B("Handles approvals. "), "JRF and RFA go HR → Finance → CEO; HR approves candidates to proceed; the panel reviews profiles."]),
  bullet([B("Saves typing. "), "Email templates, AI-written outreach, interview invites with calendar attachments, AI-drafted JDs and LinkedIn posts."]),
  bullet([B("Shows the numbers. "), "A hiring dashboard, plus a Claude usage dashboard that logs every AI call and its cost."]),
  H2("Who uses it"),
  table([2200, 7438], ["Role", "What they do in TalentFlow"], [
    ["HOD", "Raises a job requisition (role, experience, skills, headcount)."],
    ["HR", "Turns it into a JRF (role type, budget, JD); approves JRFs, candidates and RFAs; releases offers."],
    ["Finance / CEO", "Approve JRFs and RFAs."],
    ["Recruiter", "Works the ranked lists and the tracker; emails candidates; schedules interviews."],
    ["Interview panel", "Approves profiles for interview; records interview feedback."],
  ]),
  gap(),
  note(["Today there are no separate logins. Everyone uses the “Acting as” box (bottom-left) to pick a role. This is fine on one laptop, but real logins are needed before others use it (see section 8)."], "FFF4E0"),

  new Paragraph({ children: [new PageBreak()] }),
  // ---------- 2 ----------
  H1("2. What works today (status as of 19 November 2026)"),
  P("Every feature, with its honest status, checked against the live app and its data."),
  table([3000, 3200, 3438], ["Status", "Meaning", ""], [
    [chip("live"), sm("Working and in use, or tested end to end"), sm("Use it now.")],
    [chip("built"), sm("Built and tested, but not yet run with real data"), sm("Try it once to confirm.")],
    [chip("setup"), sm("Built, but needs a connection or setting first"), sm("See 'What's needed'.")],
    [chip("todo"), sm("Designed but not built"), sm("Future work.")],
  ], { fills: (r, ri, i) => i === 0 ? STATUS[["live", "built", "setup", "todo"][ri]].fill : "FFFFFF" }),
  gap(),
  table([1250, 2600, 1500, 2400, 1888], ["Area", "Feature", "Status", "What is true today", "What's needed"],
    statusRows.map(r => [sm(r[0], { bold: true }), sm(r[1]), chip(r[2]), sm(r[3]), sm(r[4], { color: r[4] === "—" ? MUTED : INK })]),
    { fills: (r, ri, i) => i === 2 ? STATUS[statusRows[ri][2]].fill : (ri % 2 ? "F7F8FA" : "FFFFFF") }),
  gap(),
  H2("Summary"),
  bullet([B(`${statusRows.filter(r => r[2] === "live").length} features working`), ": ranking, AI outreach drafting, tracker, dashboards, the full approval and interview workflow, Zoho connection, model choice, usage tracking, moving laptops."]),
  bullet([B(`${statusRows.filter(r => r[2] === "built").length} ready but not yet used`), " with real data: Zoho applicant import (the trial is empty), writing to Zoho, online search."]),
  bullet([B(`${statusRows.filter(r => r[2] === "setup").length} need setup`), ": email sending, LinkedIn flow, Zoho instant webhook, Microsoft flow callbacks. Interview invites come with email."]),
  bullet([B(`${statusRows.filter(r => r[2] === "todo").length} not built`), ": real logins, Copilot agent."]),

  H2("Data in the system right now"),
  P("9 jobs and 47 candidates (imported from the sample folder), all ranked. Average score of strong matches: 85; good matches: 74."),
  table([4400, 1700, 1800, 1738], ["Job", "Applicants", "Good or strong", "Best score"], jobsRows),
  gap(),
  note("Note: the API Senior Developer and Tafeely Developer jobs have no good matches yet. The Jira / Atlassian Administrator job has a placeholder JD because no JD was provided; paste the real one and re-rank."),

  new Paragraph({ children: [new PageBreak()] }),
  // ---------- 3 ----------
  H1("3. How the whole thing fits together"),
  P("TalentFlow runs as one program on a laptop and keeps everything in one database file. It talks to three outside services:"),
  table([2300, 3800, 3538], ["Connects to", "Used for", "Status"], [
    [Bs("Zoho Recruit"), sm("Source of jobs, applicants and resume files"), chip("live")],
    [Bs("Claude (Anthropic)"), sm("Ranking resumes; drafting text; online search"), chip("live")],
    [Bs("Microsoft (Copilot Studio / Power Automate)"), sm("LinkedIn posting, Outlook email, Teams approvals"), chip("setup")],
  ], { fills: (r, ri, i) => i === 2 ? STATUS[["live", "live", "setup"][ri]].fill : "FFFFFF" }),
  gap(),
  H2("The hiring journey"),
  step([B("Requisition. "), "HOD raises it → HR completes the JRF → HR, Finance and CEO approve → the job is created (and sent to Zoho)."]),
  step([B("Job post. "), "AI drafts a LinkedIn post → a person approves it → the Microsoft flow posts it (once set up)."]),
  step([B("Applicants arrive. "), "From Zoho every 2 minutes, or by upload. Each resume is ranked automatically if auto-ranking is ON."]),
  step([B("Shortlist and contact. "), "The recruiter shortlists good matches and emails them (template or AI-written)."]),
  step([B("Candidate replies. "), "The recruiter records notice period and CTC → HR approves the candidate to proceed."]),
  step([B("Screening and panel review. "), "The recruiter screens, then the panel approves the profile for interview."]),
  step([B("Three interview rounds. "), "Each round is scheduled with calendar invites; the panel records ratings and feedback."]),
  step([B("RFA and offer. "), "The RFA (CTC, joining date, feedback summary) goes HR → Finance → CEO → HR releases the offer → candidate joins."]),

  new Paragraph({ children: [new PageBreak()] }),
  // ---------- 4 ----------
  H1("4. How resume ranking works"),
  note("In short: the resume file is never sent to the AI. TalentFlow reads the text out of the file on the laptop, sends that text with the job description, and gets back a structured score."),
  gap(),
  step([B("Text extraction (on the laptop). "), "PDF and Word files are turned into plain text. Scanned image PDFs have no text and can't be read (there's no OCR yet). Old .doc files must be converted to .docx first."], "steps2"),
  step([B("The request to Claude. "), "Three parts: (a) a fixed scoring rulebook, which also tells the AI to ignore name, gender, age, religion, caste and photo; (b) the job: title, experience range, skills and the full JD; (c) the resume text, capped at about 15,000 words."], "steps2"),
  step([B("A fixed answer format. "), "Claude must return four sub-scores (skills, experience, education, domain), a label (strong / good / possible / not a fit), a summary, matched and missing skills, strengths, concerns, screening questions and contact facts."], "steps2"),
  step([B("The final score. "), "TalentFlow combines the four sub-scores with your weights: Skills 40%, Experience 30%, Domain 20%, Education 10% (editable in Settings → Ranking & scoring)."], "steps2"),
  step([B("Saved and shown. "), "The candidate moves to Ranked; blank contact details are filled in from the resume."], "steps2"),
  H2("When does ranking happen?"),
  table([5200, 4438], ["Situation", "Ranks automatically?"], [
    ["A new resume arrives (Zoho, upload, import, online search)", "Yes, when auto-ranking is ON"],
    ["The app starts, or a Claude key is saved", "Yes (anything waiting), when auto-ranking is ON"],
    ["You click Rank / Re-rank on a job or candidate", "Always, even when auto-ranking is OFF"],
    ["You edit a job description or change the AI model", "No. Click 'Re-rank everyone' to refresh scores"],
  ]),
  gap(),
  H2("Choosing the AI model (Settings → Claude AI)"),
  table([3800, 2600, 3238], ["Model", "Price per 1M tokens (in / out)*", "≈ cost per 100 resumes"], [
    [Bs("Claude Haiku 5.5 (default, cheapest)"), "$0.10 / $0.50", "≈ $0.12"],
    ["Claude Sonnet 5.5 (balanced)", "$2 / $10", "≈ $2.48"],
    ["Claude Opus 5.5 (most thorough Opus)", "$4 / $20", "≈ $4.96"],
    ["Claude Fable 5.2 (most capable)", "$8 / $40", "≈ $9.92"],
  ]),
  P(run("* Prices are per million tokens; a token is roughly ¾ of a word. Costs are estimates; the Anthropic Console shows the real bill.", { size: 18, color: MUTED })),

  new Paragraph({ children: [new PageBreak()] }),
  // ---------- 5 ----------
  H1("5. Daily use"),
  H2("Starting the app"),
  step(["Open PowerShell in the TalentFlow folder."], "steps3"),
  step([run("Run: "), run("powershell -ExecutionPolicy Bypass -File .\\run.ps1", { font: "Consolas", size: 19 })], "steps3"),
  step(["The browser opens http://localhost:8001. To stop, press Ctrl+C in that window."], "steps3"),
  H2("Where things are (left menu)"),
  table([2600, 7038], ["Menu", "Use it to"], [
    ["Dashboard", "See applicants per day, match quality, the hiring funnel, jobs, people to act on, interviews and your approvals."],
    ["Jobs & ranking", "Open a job: ranked applicants (best first), upload resumes, find online, LinkedIn post, JD."],
    ["Candidate tracker", "Board of good and active candidates by stage, with the next step and one-click actions. ★ to track."],
    ["All candidates", "Search everyone across jobs."],
    ["Find online", "AI web search for people who match a job."],
    ["Interviews", "Needs feedback / today / tomorrow / this week; reschedule or cancel."],
    ["Communications", "Every email sent, and who needs a follow-up."],
    ["Requisitions (JRF)", "Raise and complete requisitions."],
    ["Approvals", "Everything waiting for your role."],
    ["Offers & onboarding", "Release offers and mark joining."],
    ["Settings", "Connections (Zoho, Claude, Microsoft, email), ranking, templates, users, logs."],
  ]),
  gap(),
  H2("Common tasks"),
  bullet([B("Review a job's best candidates: "), "Jobs & ranking → job → ✓ Shortlist or ✕ on each row."]),
  bullet([B("Email a candidate: "), "candidate page → ✉️ Email → pick a template (or AI outreach) → Send."]),
  bullet([B("Schedule an interview: "), "candidate page → 📅 Schedule interview → date, time, panel → Schedule & send invites."]),
  bullet([B("Approve something: "), "switch 'Acting as' to your role → Approvals → Approve / Reject."]),
  bullet([B("Check AI spending: "), "Settings → Claude AI → Claude API usage (CSV download available)."]),

  // ---------- 6 ----------
  H1("6. Settings explained"),
  table([2600, 4800, 2238], ["Section", "What it controls", "Status"], [
    ["Zoho Recruit", "Sign-in, check frequency (2 min), auto-import of jobs, diagnostics", chip("live")],
    ["Claude AI", "API key, auto-ranking switch, AI model, monthly budget bar, usage dashboard", chip("live")],
    ["LinkedIn & Microsoft", "Flow URLs for LinkedIn posting, Outlook email, Teams approvals", chip("setup")],
    ["Email sending", "SMTP server for real emails; company name", chip("setup")],
    ["Ranking & scoring", "Shortlist threshold, score weights, thoroughness", chip("live")],
    ["Email templates", "Edit the 7 templates (outreach, follow-up, invite, …)", chip("live")],
    ["Users & roles / Integration log", "Who is who; record of every webhook", chip("live")],
  ], { fills: (r, ri, i) => i === 2 ? STATUS[["live", "live", "setup", "setup", "live", "live", "live"][ri]].fill : "FFFFFF" }),

  new Paragraph({ children: [new PageBreak()] }),
  // ---------- 7 ----------
  H1("7. AI usage and cost tracking"),
  bullet("Every request to Claude is logged before it is sent, including automatic retries, failures and requests cut off by a restart."),
  bullet("For each call you see: when, what for (ranking, drafting, search …), which candidate or job, tokens, time taken and estimated cost."),
  bullet("Usage is split per API key (only the last 4 characters are stored)."),
  bullet("Today: 47 ranking calls (about $1.36) made before tracking was added; their cost is a rough estimate that doesn't include the AI's thinking time, so check the Anthropic Console for exact figures. Since then, 9 real calls have been logged exactly: one outreach draft ($0.0004) and 8 key-test attempts that failed during a short network outage (no charge)."),

  // ---------- 8 ----------
  H1("8. Known limitations and risks"),
  P("Important to know before relying on the app or sharing it. The first three should be fixed before anyone else uses it or it goes online."),
  table([600, 3600, 5438], ["#", "Limitation", "What it means"], [
    ["1", Bs("No real logins"), "Anyone who can open the page can act as HR, Finance or CEO. Safe only on your own laptop."],
    ["2", Bs("Passwords and keys stored unencrypted"), "The Claude key, Zoho access and email password sit in the database file, and in the transfer zip. Keep the zip private."],
    ["3", Bs("Candidate personal data"), "Resumes, phone numbers and CTC are stored unencrypted; resume text is sent to Anthropic. There's no consent tracking or delete-candidate option yet (India's DPDP Act applies)."],
    ["4", "Scanned PDFs and old .doc files", "Image-only PDFs can't be read (no OCR); .doc must be converted first."],
    ["5", "Scores can shift", "Changing the model, the JD or the weights changes scores; old scores only update when you re-rank."],
    ["6", "Label vs score", "The label (strong/good …) comes from the AI; the number is our weighted score. They can occasionally disagree."],
    ["7", "Zoho not proven with real data", "The trial is empty, so applicant import and writing back to Zoho still need a real test."],
    ["8", "Duplicates", "The same person from Zoho and from an upload becomes two candidates."],
    ["9", "One laptop at a time", "Running two copies on the same synced folder can corrupt the data. There's no automatic backup."],
    ["10", "Emails and invites", "Nothing is really sent until email is set up; invites have no time zone; cancelling an interview doesn't email the candidate."],
    ["11", "Online search results", "Can include wrong or outdated people and links; treat them as leads and check each profile."],
    ["12", "Costs are estimates", "Based on list prices; the Anthropic Console is the real bill."],
  ]),

  new Paragraph({ children: [new PageBreak()] }),
  // ---------- 9 ----------
  H1("9. Copilot agent plan (not built yet)"),
  P([B("Idea: "), "TalentFlow stays the brain and the record. A Copilot Studio agent becomes the voice in Teams and the hands in Microsoft 365."]),
  table([3200, 6438], ["The agent could…", "Example"], [
    ["Answer questions", "“Who are the best 3 for Oracle DBA? Anyone not contacted?”"],
    ["Alert on strong matches", "A Teams card with score + summary and Shortlist / Reject buttons."],
    ["Run approvals in Teams", "JRF and RFA approval cards: one tap to approve."],
    ["Handle replies", "Reads candidate emails, extracts notice period and CTC, suggests the next step."],
    ["Schedule interviews", "Finds a free slot for the panel, creates the Teams meeting, sends invites (after you confirm)."],
    ["Collect feedback", "Sends each panelist a rating card based on our assessment sheet."],
    ["Daily digest", "New matches, follow-ups, today's interviews and pending approvals each morning."],
  ]),
  gap(),
  P([B("Needed first: "), "hosting the app online (e.g. Azure), Microsoft sign-in, a tool API for the agent, and an agent activity log. ",
     B("Rule: "), "a person always confirms emails, rejections, approvals and offers."]),

  // ---------- 10 ----------
  H1("10. Recommended next steps"),
  step([B("Add one test job and candidate in Zoho "), "to prove the Zoho import end to end."], "steps4"),
  step([B("Set up email sending "), "(SMTP or Outlook flow) so outreach and interview invites really go out."], "steps4"),
  step([B("Paste the real Jira Administrator JD "), "and re-rank that job."], "steps4"),
  step([B("Try one JD / LinkedIn draft and one online search "), "to confirm them with your key."], "steps4"),
  step([B("Build the LinkedIn flow "), "in Copilot Studio / Power Automate."], "steps4"),
  step([B("Before sharing: "), "add Microsoft logins and protect the stored keys."], "steps4"),
  step([B("Then: "), "host online and start the Copilot agent (approvals in Teams first)."], "steps4"),

  // ---------- 11 ----------
  H1("11. Glossary"),
  table([2400, 7238], ["Term", "Meaning"], [
    ["JRF", "Job Requisition Form: HR's completed version of the HOD's request; needs HR, Finance and CEO approval."],
    ["RFA", "Request for Approval: offer details plus interview feedback; needs HR, Finance and CEO approval."],
    ["Match score", "0–100 weighted score from the four AI sub-scores."],
    ["Auto-ranking", "When ON, every new resume is scored the moment it arrives."],
    ["Token", "The unit AI usage is billed in; about ¾ of a word."],
    ["Haiku / Sonnet / Opus / Fable", "Claude AI models, from cheapest and fastest to most capable."],
    ["Zoho sync", "TalentFlow checking Zoho for new jobs and applicants (every 2 minutes)."],
    ["Flow", "An automation built in Copilot Studio or Power Automate (e.g. posting to LinkedIn)."],
    ["Transfer zip", "One file with the app, data and resumes, for moving to another laptop."],
  ]),
];

const numbering = { config: [
  { reference: "bullets", levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT,
      style: { paragraph: { indent: { left: 540, hanging: 270 } } } }] },
  ...["steps", "steps2", "steps3", "steps4"].map(ref => ({ reference: ref, levels: [{ level: 0, format: LevelFormat.DECIMAL,
      text: "%1.", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 540, hanging: 360 } } } }] })),
] };

const doc = new Document({
  creator: "TalentFlow", title: "TalentFlow — Guide and current status",
  styles: {
    default: { document: { run: { font: FONT, size: 21, color: INK } } },
    paragraphStyles: [
      { id: "Heading1", name: "Heading 1", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 32, bold: true, color: BLUE },
        paragraph: { spacing: { before: 360, after: 160 }, keepNext: true, outlineLevel: 0 } },
      { id: "Heading2", name: "Heading 2", basedOn: "Normal", next: "Normal", quickFormat: true,
        run: { font: FONT, size: 24, bold: true, color: INK },
        paragraph: { spacing: { before: 240, after: 100 }, keepNext: true, outlineLevel: 1 } },
    ],
  },
  numbering,
  features: { updateFields: true },
  sections: [{
    properties: { page: { size: { width: 11906, height: 16838 }, margin: { top: 1134, bottom: 1134, left: 1134, right: 1134 } } },
    headers: { default: new Header({ children: [new Paragraph({ alignment: AlignmentType.RIGHT,
      children: [run("TalentFlow — Guide and current status", { size: 16, color: MUTED })] })] }) },
    footers: { default: new Footer({ children: [new Paragraph({ alignment: AlignmentType.CENTER,
      children: [run("Page ", { size: 16, color: MUTED }), new TextRun({ children: [PageNumber.CURRENT], font: FONT, size: 16, color: MUTED })] })] }) },
    children,
  }],
});

Packer.toBuffer(doc).then(buf => { fs.writeFileSync(OUT, buf); console.log("wrote", OUT, buf.length, "bytes"); });
