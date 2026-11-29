# Copilot Studio setup: MITRA agent in Teams

Prepared 2026-11-26, the day before the Copilot Studio licence is configured. Part A answers the cross-tenant
question from Microsoft's documentation. Part B is the step-by-step setup. Part C covers identity mapping.

Two Microsoft 365 tenants are involved:

| Tenant | Who is there | Today |
|---|---|---|
| **mobilyinfotech.in** ("Infotech tenant") | The owner's Infotech account. MITRA users may have @mobilyinfotech.in emails. | Where the Copilot Studio licence was probably approved |
| **mobily.com.sa** ("SA tenant") | All company staff use Teams and Outlook here. The Power Automate approval, email and interview flows run here. | Teams approvals work only for users of this tenant |

Both tenants have Microsoft 365 (Teams, Outlook, SharePoint) and a "basic" Copilot licence. **Check which one it is**
before reading the licence notes below. *Microsoft 365 Copilot Chat* is the free one. *Microsoft 365 Copilot* is the
paid add-on. They are billed differently (see A.3).

---

## Part A — Can an agent published in mobilyinfotech.in be used by mobily.com.sa staff in their Teams?

**Short answer:** not in a way that works with MITRA today. The only cross-tenant route Microsoft documents is the
**multitenant mode**. It is in **public preview**, and it gives the agent **no user identity**. MITRA needs that
identity to decide who may do what. Get the Copilot Studio licence and capacity set up **in mobily.com.sa** and build
the agent there.

### A.1 The options

| # | Option | Supported? | Works with MITRA's per-user permissions? |
|---|---|---|---|
| 1 | **Licence and agent in mobily.com.sa** (normal, same-tenant) | ✅ Yes. This is the standard setup. | ✅ Yes |
| 2 | **Multitenant mode (preview)**: agent hosted in Infotech, used from SA users' own Teams | ⚠️ Preview only | ❌ No user identity (see below) |
| 3 | **B2B guest accounts** in Infotech, and users switch tenant in Teams | ❓ Not documented for chatting. Guests are excluded from multitenant mode. | ❓ Untested. Poor experience. |
| 4 | **Your own multi-tenant Entra app or Azure Bot** in front of the agent | ❌ Not a Copilot Studio feature. It would be custom development. | Only with custom code |
| 5 | **Teams shared channels / B2B direct connect** | ❌ Bots aren't supported in shared channels | — |
| 6 | **Web channel or SharePoint embed** with sign-in | ❓ Cross-tenant sign-in isn't documented. SharePoint knowledge doesn't work across tenants. | ❓ Untested |

#### 1. Licence and agent in mobily.com.sa: recommended

Everything stays in one tenant. The agent, the Teams users and the Power Automate flows are all in mobily.com.sa.
Microsoft's Teams channel uses **Authenticate with Microsoft** in this setup ([authentication][auth]). The agent then
gets `System.User.Email`, `System.User.Id` and `System.User.PrincipalName` for the signed-in user
([system variables][vars]). MITRA uses those to identify each person.

- **SA tenant admin:** buys Copilot Studio capacity in mobily.com.sa: a prepaid Copilot Credit pack or pay-as-you-go
  through an Azure subscription ([licensing][lic-billing]). Then assigns the owner a *Copilot Studio User License*.
  That licence is "free", but the tenant needs a prepaid pack before it can be assigned ([licensing][lic-billing]).
  The admin also approves the agent for the org catalog, or the owner shares it with a security group (see B.6).
- **Infotech tenant:** nothing.
- **Admin consent:** none for the REST API tool with an API key. Approving the Teams app in the org catalog is done
  by a Teams admin in mobily.com.sa ([Teams publishing][teams]).
- **What to ask for:** if the approved licence is a subscription bought in mobilyinfotech.in, ask IT or the
  Microsoft partner to provide it in mobily.com.sa instead. Microsoft's pages don't describe moving a Copilot Studio
  subscription between tenants. The tenant-level licence is bought by the tenant admin and "can't be assigned to
  individual users" ([requirements-licensing][lic-req]). So in practice it means buying it in mobily.com.sa.

#### 2. Multitenant mode (public preview)

Documented in [multitenant overview][mt], [make it available in Teams][mt-teams] and
[best practices / roadmap][mt-road]. All three pages were last updated 2026-10-29. The agent is hosted in one tenant
(Infotech), and users in another tenant (SA) chat with it from their own Teams, signed in to their home tenant.

What the docs say:
- **Status:** "public preview". Preview features "aren't supported for use in a generally available capacity".
- **Host tenant needs a full Copilot Studio license** (tenant capacity, not just a user licence). The host tenant pays
  for every message. If credits run out, SA users get an error.
- **Channels:** Teams and Microsoft Copilot only. **One-to-one chats only**, no group chats.
- **Tools:** REST API tools are "supported in public preview across tenants", so MITRA's REST API tool would load.
  Custom connectors, agent flows, MCP tools and computer use are **not** supported. The HTTP node works for public
  endpoints.
- **Identity (the deciding problem):** "End-user authentication: Not supported". "User variables: Not available or
  supported in public preview". Client-tenant users show up as "anonymous" and "don't show a User GUID". **So
  `System.User.Email` and `System.User.Id` can't be relied on.** MITRA would not know who is asking. Every call would
  fail with `unknown_user`, and per-person permissions, department scope, CTC visibility and approvals can't work.
  The docs don't say what the variables contain cross-tenant. They only say user variables aren't supported.
- **Guests:** "Guest users: Not supported". B2B users "aren't treated as users of the host tenant".
- **Other limits:** conversation transcripts and analytics are off, multi-geo isn't supported, and data policies run in
  the host tenant. You can't unpublish from the Microsoft Copilot channel.
- **Setup:** in the Infotech tenant, PPAC tenant isolation must allow it, optionally with an allow list naming
  mobily.com.sa. You export the Teams app .zip from Channels → Microsoft 365 and Teams → Edit details → Availability
  options. You add `india.token.botframework.com` (match the environment's region) and `api.botframework.com` to
  `validDomains`. Then **an SA admin**, or a user that admin allows to upload custom apps, uploads the .zip in
  mobily.com.sa. The alternative is publishing through Partner Center to the Teams Store. The docs say no other
  changes are needed in the client tenant. They don't mention Entra admin consent or app registrations.

**Verdict:** usable only for a read-only demo that doesn't need to know the user. Making MITRA work with it would need
a code change: an in-chat link code that ties an anonymous Teams conversation to a MITRA user. That would be weaker
than the current identity check, and it would still sit on a preview feature. **Not recommended.**

#### 3. B2B guest accounts and switching tenant in Teams

SA staff would be invited as guests into mobilyinfotech.in, switch Teams to that organisation, and chat with the
agent there.
- Copilot Studio docs say only that "guest users of your tenant can't access Copilot Studio", meaning the authoring
  tool ([requirements-licensing][lic-req]). They **don't say** whether a guest can chat with a published Teams agent.
- The Teams docs say guests can use an app "if the app was added by an organization's user". Guests "can't access" a
  bot that was preinstalled through an app setup policy, except the global default policy
  ([apps for external users][teams-ext]).
- `System.User.Email` / `System.User.Id` for a guest are **not documented**. The Id would be the guest object in the
  Infotech tenant, not the person's SA object ID.
- The experience is poor. People must switch organisation in Teams to chat, and they miss messages while they are in
  their home tenant. Approvals cards from the SA tenant flows wouldn't sit next to the agent.

**Verdict:** possible only as an experiment with one test guest. It is undocumented, so don't plan on it.

#### 4. Your own multi-tenant Entra app or Azure Bot

Copilot Studio's built-in Teams channel manages its own bot registration, and the docs offer no setting to replace it
with your own multi-tenant bot. Separately, the Teams platform docs say the *Multi Tenant* Azure Bot type is
**deprecated**. Tenancy now comes from the Entra app registration, on a Single Tenant bot resource
([agent registration type][bot-reg]). Doing this would mean building and hosting your own Teams bot in front of the
agent, with app consent by an SA admin. That is custom development outside Copilot Studio. **Not recommended.**

#### 5. Teams shared channels / B2B direct connect

Bots, connectors and message extensions **aren't supported in shared channels** ([shared channels][shared]). B2B
direct connect also needs both tenants to allow each other in cross-tenant access settings, and it is blocked by
default ([B2B direct connect][b2b-dc]). **Not an option for a bot.**

#### 6. Web channel or SharePoint embed with sign-in

The web channel embeds the agent with a token endpoint. The docs' demo site uses "No authentication", which is "not
intended for production use" ([web channel][web]). The docs **don't say** whether users from another tenant can sign
in on the web or SharePoint channel. The multitenant page says SharePoint knowledge "doesn't work across tenants". It
also means using the agent outside Teams. **Not recommended.**

### A.2 Who needs which licence (same-tenant setup, option 1)

| Person | Needs |
|---|---|
| **Maker (the owner)** | A *Copilot Studio User License*, assigned in the **same tenant** as the environment. It is free, but needs a tenant prepaid pack first. A Microsoft 365 Copilot licence also allows authoring. A **trial can't publish.** ([licensing][lic-billing], [requirements-licensing][lic-req]) |
| **People who only chat in Teams** | **No licence.** "Users of your agents don't need a special license" ([requirements-licensing][lic-req]). They need access through the share or security group, plus the normal Teams licence they already have. |
| **The tenant** | Copilot Credits capacity, as a prepaid pack or pay-as-you-go. It is pooled across the tenant ([requirements-licensing][lic-req]). |

**Docs disagree:** the sharing page says "you can only share an agent with users who have a Microsoft Copilot Studio
per user license" ([sharing][share]). The licensing page says users don't need a special licence. The licensing page
is the dedicated one, so it is the safer reading, but **test it with one unlicensed user tomorrow.**

### A.3 How chats are billed

- If the person has the paid **Microsoft 365 Copilot** licence and the agent runs as that person, most messages are
  "No charge", within fair-use limits ([billing rates][rates]).
- Everyone else uses tenant credits. Examples: classic answer 1 credit, generative answer 2, tenant Graph grounding 10
  ([billing rates][rates]). The billing page doesn't treat free *Microsoft 365 Copilot Chat* users as a separate case,
  so count them as unlicensed. MITRA's REST API tool calls count as agent actions.
- At 125% of prepaid capacity, the agents are blocked, even mid-conversation. With pay-as-you-go overage turned on,
  they aren't blocked ([billing rates][rates]).

---

## Part B — Setup tomorrow (in mobily.com.sa)

Before you start: MITRA must be running, and the ngrok tunnel must be up. Don't restart either; they are run from
another session. The Copilot API is **OFF** by default, and it stays OFF until step B.2.

> **Found on 2026-11-26 in the mobily.com.sa "Mobily (default)" environment.** The *Standard* agent and *Agent
> flows* options are greyed out: "This build option isn't included in your current license". Only the
> **Microsoft Copilot** type of agent can be created there. Its "Add a tool" offers only **MCP** and **Workflow**
> (plus built-in connectors). There is **no REST API tool**, so the steps in B.5 need either the Standard licence
> or an MCP endpoint in MITRA, which is a code change.

### B.0 Decide and collect (10 minutes)
1. Confirm with IT **which tenant** the licence and capacity are in. If it is mobilyinfotech.in only, ask for it in
   mobily.com.sa (see A.1 option 1) before building anything. An agent can't be moved between tenants by switching a
   setting.
2. Confirm whether the "basic Copilot" is *Copilot Chat* (free) or *Microsoft 365 Copilot* (paid). This decides
   billing (A.3).
3. Pick the **Power Platform environment**. The obvious choice is the *Mobily Infotech* environment in mobily.com.sa,
   where the MITRA approvals, emails and interviews flows already run. The SA admin must assign Copilot Studio
   capacity to that environment (Power Platform admin center → Licensing / capacity).

### B.1 MITRA: public address
1. **Settings → Advanced → Public base URL** must hold the ngrok **https** address. The `/api-docs` page shows a red
   warning if it is still `http://`.
2. Open `<public base URL>/api/copilot/v1/openapi.json` in a browser. It should show `"host"` as the ngrok domain and
   `"schemes": ["https"]`.
   - The ngrok free domain shows a browser warning page to browsers. Copilot Studio's server calls aren't a browser,
     so they shouldn't get it. If the test pane shows HTML instead of JSON, that is the cause. Add a fixed header
     `ngrok-skip-browser-warning: 1` to the tool, or ask for a code change.

### B.2 MITRA: switch the API on (the owner, in the app)
1. **Settings → LinkedIn & Microsoft → Copilot Studio agent**:
   - *API key (X-API-Key)*: generate a long random value yourself, for example with
     `[guid]::NewGuid().ToString() + [guid]::NewGuid().ToString()` in PowerShell. Paste it into MITRA and keep it for
     B.4. Don't put it in chat, email or the repo.
   - *Copilot API*: **ON**.
   - *Allow approving / rejecting from chat*: leave it **No** for the first day. Chat can still explain approvals.
     Switch it on after testing.
2. Open **/api-docs** in MITRA. The top line should say "Copilot API is ON".

### B.3 MITRA: users who will chat
**Settings → Users & access**, one row per person (or the CSV/Excel access sheet):
- **Work email (Teams sign-in)** = the address the person signs in to Teams with in **mobily.com.sa**. See Part C
  before you change anything.
- Role, departments, approval limit, CTC visibility, extra/removed permissions, as needed.
- Leave **Entra object ID** blank. It is linked automatically on the person's first chat.

### B.4 Copilot Studio: create the agent
1. Go to copilotstudio.microsoft.com, signed in with your **mobily.com.sa** account. Pick the environment from B.0.
2. **Create → New agent**. Name: *MITRA*. Description: recruitment assistant for MITRA.
3. **Instructions**: paste the text from MITRA's `/api-docs` page, "Set up in Copilot Studio", step 7. It tells the
   agent to relay `say`, offer `next_actions`, and always show the preview and get a clear yes before sending the
   `confirmation_token`.
4. **Settings → Security → Authentication: Authenticate with Microsoft.** This is required for the Teams channel, and
   it fills `System.User.*` ([authentication][auth]). Publish after changing it.
5. Turn off general web knowledge if you want answers to come only from MITRA.

### B.5 Copilot Studio: add MITRA as a REST API tool
([REST API tool][rest]. The feature is marked preview. Auth types: None, API key, OAuth 2.0.)
1. **Tools → Add a tool → New tool → REST API**.
2. Upload `openapi.json`. Download it from the `/api-docs` button, or use the copy at `docs/copilot-openapi.json`
   **only if** its `host` is the current ngrok domain. The spec is Swagger 2.0, which is what the tool expects.
3. **Authentication: API key.** Parameter label *MITRA key*, name `X-API-Key`, location **Header**. Paste the key from
   B.2 when the connection is created.
4. Select the operations. Start with the read-only ones: `get_my_access`, `get_briefing`, `find_jobs`,
   `get_top_candidates`, `find_candidates`, `get_candidate`, `list_pending_approvals`, `get_approval`. Add the
   confirm-style actions after the first test.
5. **For every operation, set the identity inputs as fixed values, never "Dynamically fill with AI":**
   - `X-MITRA-User` → **System.User.Email**
   - `X-MITRA-User-Id` → **System.User.Id**

   If these were AI-filled, a user could type someone else's email. MITRA's Entra ID check catches that after the
   first link, but don't rely on it alone.
6. For the confirm operations (`reach_out`, `reach_out_top`, `chase_no_reply`, `schedule_interview`,
   `schedule_round`, `record_interview_result`, `selection_terms`, `update_stage`, `raise_requisition`,
   `publish_job`, `decide_approval`), leave `confirmation_token` as AI-filled. The agent copies it from the first
   reply. Check that each one's description mentions the two steps; it comes from the spec.

### B.6 Test (test pane first, then Teams)
**Hard rule:** test only with test data. Don't ask the agent to reach out to, schedule or move real candidates from
`mitra.db`. Read-only lookups are fine. For actions, use a test job and test candidates, and stop at the **preview**
step: say "no" to the confirmation.

1. Test pane: *"What can I do in MITRA?"* should call `get_my_access` and answer with your role.
   - `unknown_user`: the email Copilot sends isn't in Users & access. See C.2 to find out which email it sends.
   - `bad_key`: the key in the connection is different from MITRA's.
   - `api_off`: B.2 isn't saved.
2. *"What's on my plate?"* should call `get_briefing`.
3. *"Show pending approvals"* should call `list_pending_approvals`, with no decisions yet.
4. In MITRA's **activity log**, calls appear as "Copilot (your name)", plus one `entra_id_linked` entry the first time.
   Settings → Users & access shows the first 8 characters of your linked Entra ID.
5. **Publish**, then **Channels → Teams and Microsoft 365 Copilot → Add channel**. Under Availability options, either:
   - share with a **security group** of the pilot users. Teams-app sharing works only with security groups, not
     individuals ([sharing][share]). Or
   - **Submit to the org catalog** for a Teams admin in mobily.com.sa to approve ([Teams publishing][teams]).
   The install link doesn't work in the Teams mobile app.
6. Repeat test 1 in Teams desktop with one pilot user who has **no** Copilot Studio licence. This settles the
   licence question in A.2.
7. When everything reads correctly, turn on *Allow approving / rejecting from chat* if you want it. Test
   `decide_approval` on a **test** approval only: preview, then yes, then check MITRA.

### B.7 Afterwards
- Watch Copilot Credit use in the Power Platform admin center next to MITRA's Claude usage page.
- Rotate the API key if it ever leaks: change it in MITRA and in the Copilot Studio connection.
- When the ngrok domain changes, update Public base URL **and** re-import the spec. The host is baked into it.

---

## Part C — Identity mapping between the two domains

### C.1 How MITRA matches a caller (`app/access.py` `find_identity`)
1. Takes `X-MITRA-User` (System.User.Email), lowercases it, and looks for a **user with exactly that email**. There
   are no aliases and no domain rewriting.
2. If none is found, the call fails with `unknown_user`. If the person is inactive, it fails with `inactive`.
3. If the user already has an Entra ID, `X-MITRA-User-Id` must equal it, or the call fails with `id_mismatch`.
   Otherwise MITRA stores the incoming ID on the first call, which links it.

So **the email in MITRA must equal the email Copilot Studio reports for the person's mobily.com.sa sign-in.** A MITRA
user stored as `jane.doe@mobilyinfotech.in` won't match a Teams user signed in as `jane.doe@mobily.com.sa`.

### C.2 Find out what Copilot sends (first thing tomorrow)
Microsoft defines `User.Email` as "the email address of the user". It doesn't say whether that is the mail attribute
or the UPN ([system variables][vars]). They are usually the same, but not always. Before editing users, add a
temporary topic in the test pane, triggered by "who am I". Have it send a message showing `System.User.Email`,
`System.User.PrincipalName` and `System.User.Id`. Use that value in Users & access, and delete the topic afterwards.

### C.3 What to do with @mobilyinfotech.in users (no code change)
For each person who will chat, MITRA needs a user row whose **work email is their mobily.com.sa sign-in**.
- In Users & access, rows are keyed by email. Saving an existing email edits it; a new email adds a person. So the
  change is: **add the person again with the mobily.com.sa email** and the same role and settings, then **deactivate**
  the old @mobilyinfotech.in row if it isn't needed for web login. The access-sheet import can do many at once.
- Things that also key on email: approver heads and backups (Settings → Users & roles → Approvers), interview panel
  emails, and Power Automate approval assignees. Teams approvals already work only for mobily.com.sa users, so
  switching people to their mobily.com.sa address keeps all of these consistent. Update the Approvers page to the
  same addresses.
- **Check before deactivating:** whether that person signs in to the MITRA web app with the old email. History rows
  stay attached to the old user.
- If someone's Entra ID was linked from the wrong account (for example a test from another tenant), set
  **Entra object ID** to `-` and save. That clears it, and the next chat links it again.

### C.4 Optional code change (not made; needs your OK)
If keeping two rows per person is awkward, a small change would let one MITRA user have a **second "Teams sign-in
email"**:
- a new `teams_email` column in `users`, an extra field in Users & access and the access sheet, and `find_identity`
  matching on `email` **or** `teams_email`;
- optionally, once an Entra ID is linked, matching on the Entra ID first. That survives email renames.
It touches `app/access.py`, `app/db.py`, the settings template and tests, so it should be done in the session that
owns `app/`. Say if you want it.

---

## Sources (Microsoft Learn, checked 2026-11-26)
- [mt]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/multi-tenant-overview — multitenant mode overview (preview), updated 2026-10-29
- [mt-teams]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/multi-tenant-make-agent-available-teams-microsoft-365-copilot — make a multitenant agent available in Teams
- [mt-road]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/multi-tenant-best-practices-roadmap — known issues ("anonymous" users)
- [lic-billing]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/billing-licensing — licensing, updated 2026-11-17
- [lic-req]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/requirements-licensing — user licences, guests, tenant licence, updated 2026-08-03
- [rates]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/requirements-messages-management — billing rates, updated 2026-11-25
- [share]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/admin-share-bots — sharing, security groups
- [auth]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/configuration-end-user-authentication — authentication options
- [vars]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/authoring-variables-about — System.User.* variables
- [teams]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/publication-add-bot-to-microsoft-teams — publish to Teams, updated 2026-11-24
- [rest]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/agent-extend-action-rest-api — REST API tool (preview)
- [web]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/publication-connect-bot-to-web-channels — web channel
- [teams-ext]: https://learn.microsoft.com/en-us/microsoftteams/apps-external-users — Teams apps for guests and external users
- [shared]: https://learn.microsoft.com/en-us/microsoftteams/shared-channels — shared channels (no bots)
- [b2b-dc]: https://learn.microsoft.com/en-us/entra/external-id/b2b-direct-connect-overview — B2B direct connect
- [bot-reg]: https://learn.microsoft.com/en-us/microsoftteams/platform/agents-in-teams/choose-agent-registration-type — bot registration type (Multi Tenant deprecated)

[mt]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/multi-tenant-overview
[mt-teams]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/multi-tenant-make-agent-available-teams-microsoft-365-copilot
[mt-road]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/multi-tenant-best-practices-roadmap
[lic-billing]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/billing-licensing
[lic-req]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/requirements-licensing
[rates]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/requirements-messages-management
[share]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/admin-share-bots
[auth]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/configuration-end-user-authentication
[vars]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/authoring-variables-about
[teams]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/publication-add-bot-to-microsoft-teams
[rest]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/agent-extend-action-rest-api
[web]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/publication-connect-bot-to-web-channels
[teams-ext]: https://learn.microsoft.com/en-us/microsoftteams/apps-external-users
[shared]: https://learn.microsoft.com/en-us/microsoftteams/shared-channels
[b2b-dc]: https://learn.microsoft.com/en-us/entra/external-id/b2b-direct-connect-overview
[bot-reg]: https://learn.microsoft.com/en-us/microsoftteams/platform/agents-in-teams/choose-agent-registration-type
