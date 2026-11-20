# Connecting a Copilot Studio agent to TalentFlow — high-level plan

> A design overview, not a build guide. Nothing here is built yet, except the event webhooks and the small inbound API that already exist.

## The idea in one line

**TalentFlow is the brain and the record; the Copilot agent is the voice in Teams and the hands in Microsoft 365.**

| | TalentFlow | Copilot Studio agent ("TA Copilot") |
|---|---|---|
| Owns | Jobs, candidates, pipeline, approvals, audit trail | Conversations in Teams / Outlook / M365 Copilot |
| AI job | Ranks resumes with Claude (consistent, logged, cost-tracked) | Understands requests, picks the right tool, drafts and summarises |
| Reaches | Zoho Recruit, Claude | Outlook mail and calendars, Teams meetings and cards, Approvals, LinkedIn |
| Never does | Chat with every user | Store candidate data or re-score resumes |

```
   HR · Recruiter · HOD · Finance · CEO · Panel   (in Teams / Outlook)
                      │
                      ▼
            Copilot Studio — TA Copilot
       (sourcing · approvals · scheduling · comms · reporting)
        │  tools (MCP server or OpenAPI connector)      │  Microsoft 365 connectors
        ▼                                               ▼
   TalentFlow API  ◄── events (webhooks) ── TalentFlow   Outlook · Teams · Calendar · Approvals · LinkedIn
        │
   Zoho Recruit · Claude
```

## 1. Give the agent "arms": TalentFlow tools in three tiers

| Tier | Examples | Agent may… |
|---|---|---|
| **Read** | list jobs, top candidates for a job, candidate profile and AI analysis, pipeline summary, my pending approvals, interviews this week, follow-ups due, Claude usage | use freely |
| **Prepare** | draft email / JD / LinkedIn post, suggest interview slots, start an online search, re-rank a job | do the work; nothing leaves the system |
| **Act** | shortlist / reject / move stage, add note, send email, schedule interview, record feedback, approve / reject, create requisition, submit JRF or job post | only after the person confirms |

**How to connect them:** TalentFlow publishes its tools as an **MCP server** (the agent discovers tools automatically;
preferred if your tenant supports MCP in Copilot Studio) or as an **OpenAPI spec → Power Platform custom connector** (works everywhere).

## 2. Who is asking: identity

- People sign in with **Microsoft Entra ID**. The agent calls TalentFlow **on behalf of that person**, with no shared key.
- TalentFlow maps each account to its role (HR, Finance, CEO, HOD, Recruiter, Panel) and **enforces permissions itself**, so the CEO approval really is the CEO.
- An **agent action log** (like the Claude usage log) records every tool call: who, what, which candidate, result, "via Copilot".

## 3. What the agent does on its own (event-driven)

| When this happens in TalentFlow | The agent… |
|---|---|
| A strong match is ranked | posts a Teams card to the recruiter: score, summary, **Shortlist / Reject / Open** |
| An approval is waiting (JRF, RFA, HR, panel) | sends the approver an approval card; one tap records the decision |
| A candidate replies by email | reads the reply, extracts notice period / CTC / location, records them, suggests the next step |
| Screening or panel review is passed | finds a free slot for the panel, creates the Teams meeting, schedules after confirmation, sends invites |
| An interview ends | collects each panelist's ratings in a card based on your assessment sheet (1–5, mandatory, secondary and behavioural skills) |
| All three rounds are passed | drafts the RFA from the feedback and offers to raise it |
| A candidate is silent for 3+ days | drafts a follow-up and asks "send?" |
| Every morning | sends each person a digest: new matches, follow-ups, today's interviews, approvals waiting |

**Knowledge sources** (no code): your hiring policy PDF, the JD library and the interview-assessment guidelines, so the
agent can answer policy questions and grade feedback on your scale.

## 4. Example

> **Recruiter (Teams):** Best 3 for Oracle DBA? Anyone not contacted?
> **TA Copilot:** Manjunath Reddy 84, B Pavithra Shet 79, Ubaid Sheikh 71. None contacted. Draft outreach?
> **Recruiter:** Yes, send to the top two.
> **TA Copilot:** *(shows both drafts)* Send? **[Send] [Edit]** → sent, stage moved to Contacted, logged.

## 5. What TalentFlow needs first

1. **Reachable from Microsoft's cloud**: host on Azure App Service (recommended), or a secure tunnel to your laptop for a pilot.
2. **Entra ID login and roles** (also closes the biggest security gap; see ARCHITECTURE.md §10).
3. **A versioned tool API** (`/api/v1`) plus an MCP endpoint, with each tool's risk tier in its description.
4. **An agent action log** and dashboard.
5. **Signed event webhooks** that the agent's flows can trust.

## 6. Rollout

| Phase | Delivers |
|---|---|
| 0 | Hosting, Entra ID login, tool API, action log |
| 1 | Read-only Q&A agent in Teams (pipeline, candidates, policy) |
| 2 | Approvals in Teams (biggest time saver for HR, Finance, CEO) |
| 3 | Email replies, follow-ups, interview scheduling, feedback collection |
| 4 | Proactive alerts, daily digests, RFA drafting |
| 5 | Split into specialist agents once volume justifies it |

## 7. Guardrails

- A human confirms anything that leaves the building or changes a decision (emails, rejections, approvals, offers).
- No silent bulk actions: the agent shows the list first.
- Ranking stays in TalentFlow (one engine, one fairness rule, one cost log). The agent cannot re-score.
- Power Platform data-loss-prevention (DLP) policies limit where candidate data can flow. Track Copilot Studio message costs next to Claude costs.

## 8. Decisions needed before building

1. Hosting: Azure (recommended) or a laptop with a tunnel for a pilot.
2. Licences: Copilot Studio availability in your Microsoft 365 tenant, and permission to register an Entra ID app.
3. Connector type: MCP (if supported) or OpenAPI custom connector.
4. Start scope: Phases 0–2 (foundation, read-only agent, approvals in Teams).
