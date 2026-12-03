# MITRA release log

Every release is pushed on its own branch named `vMAJOR.MINOR-short-topic` (a new, higher version each time).
To get a release: `git fetch` then `git checkout <branch>`. The newest release is at the top.

| Version | Branch | Date | What it contains |
|---|---|---|---|
| v1.3 | `v1.3-zoho-two-way-sync` | 2026-12-03 | Zoho Recruit both ways (details below) |
| v1.2 | `v1.2-sit-ready-full-hiring` | 2026-11-29 | Full hiring flow, vendor and candidate portals, sign-in, roles, SIT-ready Word guides |
| v1.1 | `v1.1-whatsapp-bot-vercel` | 2026-11-24 | WhatsApp bot (open chat, direct contact, HR instructions, Haiku only), runs on Vercel |
| – | `mitra-three-level-approvals` | 2026-11-23 | HR → Finance → CEO approvals for JRF and RFA, WhatsApp inbox, applicant ageing, resume viewer |
| – | `mitra-copilot-api` | 2026-11-22 | MITRA rename, agent, WhatsApp bot, Copilot API, live agent dashboard |

## v1.3 — Zoho Recruit both ways (2026-12-03)
- MITRA → Zoho: approved jobs are pushed as job openings, new candidates (with resume) are created and linked to the
  job, and stage changes update the Zoho candidate status (`STATUS_MAP`, override in Settings).
- Zoho → MITRA: job and applicant import as before (full record fetched when the email is missing); Rejected,
  On-Hold, Hired and Joined statuses set in Zoho move the MITRA applicant; closed or filled job openings close the job.
- Zoho redirect address is its own setting (default `http://localhost:8001/zoho/callback`).
- Settings → Zoho: separate "MITRA → Zoho" and "Zoho → MITRA" switches. Demo data never goes to Zoho.
- Tests: `tests/test_zoho_two_way.py`; live check with TEST records only: `scripts/zoho_live_check.py` (`--clean`).
- Word guides rebuilt (`docs/source/build_word_docs.py`).
- Not included: the live hiring flow / "MITRA at a glance" map tried on 2026-12-03 was rolled back at the owner's request.
