# MITRA mail (Outlook) — Copilot Studio agent flow

Every email MITRA sends (candidates, approvers, the weekly leadership report, SLA alerts, quality-of-hire reminders)
can go out of **your Outlook account** through one Copilot Studio agent flow. MITRA posts each email to the flow; the
flow sends it with Outlook and answers MITRA. Teams interview meetings keep using the Power Automate outbox flow.

```
MITRA (mailer.send) ──HTTP POST──▶ Copilot Studio agent flow ──▶ Office 365 Outlook "Send an email (V2)"
        ▲                                   │
        └──────── 200 "sent" / error ◀──────┘
```

## 1. Build the flow (Copilot Studio → Flows → New agent flow)

1. **Trigger:** *When an HTTP request is received* (Request connector).
   - Who can trigger: **Anyone** (the URL carries its own signature).
   - Request body JSON schema:
     ```json
     {"type":"object","properties":{
       "email_id":{"type":"integer"},"to":{"type":"string"},"subject":{"type":"string"},
       "body_html":{"type":"string"},"body_text":{"type":"string"},
       "attachments":{"type":"array","items":{"type":"object","properties":{
         "name":{"type":"string"},"content_base64":{"type":"string"},"type":{"type":"string"}}}}}}
     ```
2. **Office 365 Outlook → Send an email (V2)** — signed in with the Outlook account that should send.
   - To: `triggerBody()?['to']` (semicolon-separated)
   - Subject: `triggerBody()?['subject']`
   - Body: `triggerBody()?['body_html']`
   - Attachments (switch to array input): `Select` over `triggerBody()?['attachments']` with
     `Name` = `item()?['name']`, `ContentBytes` = `item()?['content_base64']` — or leave empty if you don't need the
     interview `.ics` invite attached.
3. **Response** (Request connector): status `200`, body `sent`.
   Add a second **Response** with status `500` and body = the Outlook error, set to *run after → has failed*.
4. **Save**, then open the trigger and copy the **HTTP POST URL**.

## 2. Switch MITRA over

MITRA → **Settings → Email** → *Send through Outlook via Copilot Studio*:
- Paste the HTTP POST URL into **Agent flow HTTP POST URL** (stored masked, like a password).
- **Email via Copilot Studio** → ON → Save.

From then on `mailer.default_channel()` is `copilot`, and mail that would have gone through the Power Automate outbox,
SMTP or the old outreach flow goes to the agent flow instead. Each email row shows channel `copilot` and status
`sent` / `failed` (with the flow's error) on the Communications page; Settings → LinkedIn & Microsoft → flow log shows
event `mail.send`.

Turn the Power Automate "MITRA emails" flow OFF once this works (it would only find an empty mail outbox anyway).

## Notes
- The flow runs in the tenant where the Copilot Studio licence is. Sending email to people in other tenants
  (mobily.com.sa) is ordinary email and works; only Teams chat with the agent has the cross-tenant limits described in
  `copilot-studio-setup.md`.
- The *When an HTTP request is received* trigger is a premium connector; in Copilot Studio agent flows it is covered by
  the Copilot Studio licence (agent flow runs use Copilot credits).
- MITRA on the laptop calls out to Microsoft, so no tunnel is needed for this flow.
- Tests never call the flow (`MITRA_SAFE_MODE=1` → stored as `logged`). Test: `tests/test_copilot_mail.py`.
