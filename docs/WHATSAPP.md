# WhatsApp for Admission Setu

The desk on this site is for its own WhatsApp number: connection health, templates, lists, campaigns, the inbox, and a 30-day usage estimate. Login codes stay on the Authentication template.

Staff still sign in to `/admin` with email and password. A student login does not exist yet. The send and verify calls are ready for that login:

- `POST /api/otp/send` with `{ "phone": "98xxxxxxxx" }`
- `POST /api/otp/verify` with `{ "phone": "98xxxxxxxx", "code": "1234" }`

The code is 4 digits, expires in 5 minutes, and is stored only as a hash. Meta’s Authentication template writes the message. A copy button is included.

Setup lives under `/admin/whatsapp`: Connection, Templates, and Inbox. The admin pastes the Meta values on Connection. Nothing for WhatsApp goes in `.env`. The tables are in `db/whatsapp.sql` and `db/whatsapp_desk.sql`.

The rest of this document is the reference taken from the school CRM. School automations and WhatsApp Flows are not part of this desk.

## What stays out

These school features only choose when a message is sent. They are not part of WhatsApp itself, and they will not be built here.

- Attendance and punch
- Homework and exam marks
- Fee reminders and fee notices
- Birthday and anniversary wishes
- Student, batch, and course audiences from the school database
- The Filament admin, the licence switch, and the Laravel queue

The people we message on Admission Setu will be numbers we store here: uploaded lists, and later student accounts. The sender is the same.

## What the school WhatsApp system does

The school app talks to Meta directly. There is no Wati, AiSensy, or Twilio in the middle.

Credentials saved in its database:

- Phone number ID
- WhatsApp Business account ID (WABA)
- Access token
- App secret
- Verify token

Every send is `POST https://graph.facebook.com/v20.0/{phone-number-id}/messages` with that token. Meta calls back `POST /webhooks/meta/whatsapp` with new messages and delivery updates. The app checks the `X-Hub-Signature-256` header with the app secret, then saves the event.

| Piece | What it does | Where it lives in the school app |
|---|---|---|
| Connection | Save credentials, test the number, show if the account is healthy | `ManageMetaWhatsAppSettings`, `MetaWhatsAppService` |
| Templates | Create a template, submit it to Meta, sync Approved / Pending / Rejected. Categories are Marketing, Utility, and Authentication. Variables and a photo, video, or document header are supported | `MetaWhatsAppTemplateResource`, `MetaWhatsAppTemplateSubmitService` |
| Bulk send | Pick an approved template and a list of numbers. A background job sends one by one and stores pending, sent, or failed for each number | `WhatsAppCampaignService`, `RunWhatsAppCampaignJob` |
| Marketing list | Upload names and numbers that are not already students, then send one template | `ManageWhatsAppMarketing` |
| Inbox | Show incoming chats. A free-text or media reply works only inside Meta’s 24-hour window. After that, staff must send an approved template | `MetaWhatsAppInboxService`, `WhatsAppInboxThread` |
| Flows | A form inside WhatsApp. Publish it to Meta. It can open when someone types a word | `WhatsAppFlowService`, `ManageWhatsAppInchatForms` |
| Cost | Meta bills the WhatsApp Business account. The app estimates India rates and also reads Meta’s `pricing_analytics` | `config/meta_whatsapp.php`, `WhatsAppAnalyticsService` |
| Message log | Every outbound and inbound message, with sent, delivered, read, or failed | `MetaWhatsAppMessageLogger` |

A template is the only way to start a chat. A normal reply is allowed only after that person has written to the number in the last 24 hours. The school inbox returns: “The 24-hour reply window is closed. Ask them to message you first, or send an approved template.”

India rate card used as the estimate, in INR per message:

| Category | Estimate |
|---|---|
| Marketing | ₹0.8631 |
| Utility | ₹0.1150 |
| Authentication | ₹0.1150 |
| Service reply inside the open 24-hour window | ₹0 |
| Authentication international | ₹2.3000 |

These are estimates. The amount Meta actually charges is on the WhatsApp Business account. The usage screen compares the estimate with Meta’s own report.

## What we will build here

Same WhatsApp behaviour, in this repo.

| Screen in admin | What staff can do |
|---|---|
| Settings → WhatsApp | Paste the Phone number ID, WABA ID, token, app secret, and verify token. Test the connection. Copy the webhook URL. |
| Templates | List templates synced from Meta. Create one and submit it. See Approved, Pending, or Rejected. |
| Lists | Upload a CSV of name and mobile. Save the list. This replaces the school “class / batch” picker. |
| Campaigns | Choose an approved template and a list. Preview the message. See the estimated cost before sending. Send. Watch pending, sent, delivered, read, and failed. |
| Inbox | One row per phone number. Read the thread. Reply with text, or a photo, while the 24-hour window is open. If it is closed, the reply box sends a template instead. |
| Flows | Publish a WhatsApp Flow and a keyword that opens it. |
| Usage | Count by category, estimated rupees, and Meta’s billed total when the WABA ID is set. |
| Message log | Search every message by phone, template, status, and date. |

The public site does not show WhatsApp. Students do not get a chat widget in this first build. Staff use `/admin`.

## How it will be made

The current site is Astro for the pages and FastAPI plus Postgres for the data. WhatsApp is another router on the same API and another group in the same admin. No second server and no second database.

```text
Admin (Astro)  →  FastAPI  →  Postgres
                    ↓
              graph.facebook.com
                    ↑
         Meta webhook  /api/whatsapp/webhook
```

New Python modules, next to the existing API:

- `api/whatsapp_meta.py` — the only file that calls Meta. Send a template, send text, send media, list templates, submit a template, read pricing, check the signature.
- `api/whatsapp_webhook.py` — verify the webhook and save the event. It answers Meta immediately.
- `api/whatsapp_send.py` — the campaign worker. It claims a pending row, calls Meta, and writes the result.
- `api/whatsapp.py` — the admin routes: settings, templates, lists, campaigns, inbox, usage.

New tables in the same Postgres database, `admission_setu1`:

- `whatsapp_settings` — one row. The access token and app secret are encrypted before they are stored.
- `whatsapp_templates` — Meta’s id, name, language, category, status, body, and variable names.
- `whatsapp_lists` and `whatsapp_list_members` — name plus mobile in E.164.
- `whatsapp_campaigns` and `whatsapp_campaign_recipients` — one row per number, with status and the Meta message id.
- `whatsapp_messages` — inbox and log. Indexed by phone and by Meta message id.
- `whatsapp_flows` — flow id, keyword, and published state.

Admin pages, in the same style as the college editor:

- `/admin/settings/whatsapp`
- `/admin/whatsapp/templates`
- `/admin/whatsapp/lists`
- `/admin/whatsapp/campaigns`
- `/admin/whatsapp/inbox`
- `/admin/whatsapp/usage`

Astro only renders the screens and posts forms to the API. It never holds the Meta token.

### Speed

Meta’s throughput is the limit, not our language. A Python call to the Graph API is the same speed as the school app’s PHP call.

What keeps this copy fast:

- The webhook writes one row and returns `200`. It does not send the next message inside that request.
- The inbox reads Postgres. Opening a chat does not call Meta.
- Template names and approval status are stored here. A send does not ask Meta for the template again.
- The campaign worker sends several messages at once, up to the number Meta allows on that phone number, then backs off when Meta returns a rate-limit error.
- Phone numbers are stored as digits only, with an index, so a reply finds the thread without a scan.
- The usage page reads the stored cost. It calls Meta’s pricing report only when someone presses Refresh.

### Send rules we will keep

1. Starting a chat always uses an approved template.
2. Free text and media replies are sent only when that phone number has an inbound message newer than 24 hours.
3. Marketing templates are the expensive ones. The campaign screen shows the estimate before the send starts.
4. A failed send stores Meta’s error on that recipient. The rest of the list continues.
5. Delivery and read updates arrive on the webhook and update the same message row. They do not create a second message.

### One WhatsApp number, one webhook

Meta sends inbound messages to a single callback URL. If the school CRM and Admission Setu use the same phone number, only the app whose URL is saved in the Meta app will receive replies.

Use a separate WhatsApp number for Admission Setu if the school inbox must keep working. Templates approved on the school number do not transfer to a new number. They are submitted again and Meta reviews them.

The same Meta Business Manager can own both numbers.

## Order of work

Each step is usable before the next one starts.

1. **Connection.** Settings screen, encrypted token, test call, webhook that verifies and stores raw events.
2. **Templates.** Sync from Meta. Create and submit. Show approval status.
3. **Lists and one send.** Upload numbers. Send one approved template to one number, then to a list, with a recipient row for each result.
4. **Cost.** Store the category rate on each outbound message. Show the estimate on the campaign and the total on Usage.
5. **Inbox.** Threads from stored messages. Reply inside 24 hours. Template reply when the window is closed.
6. **Flows.** Publish one flow and open it from a keyword.
7. **Usage vs Meta.** Refresh button that reads `pricing_analytics` and shows it next to our estimate.

Steps 1 to 5 are the system the school desk uses every day. Flows and the Meta bill comparison come after that.

## Before the first send

Meta must approve the business and the phone number. We cannot send until these exist:

- A Meta app with the WhatsApp product
- A WhatsApp Business account and a phone number ID
- A permanent access token
- The webhook URL on the public site, `https://admissionsetu.co.in/api/whatsapp/webhook`, reachable by Meta
- At least one approved template

Local `localhost` cannot receive Meta’s webhook. Inbound messages and delivery ticks work on the live site, or through a tunnel while we test.
