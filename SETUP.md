# Setup

## The whole stack in Docker

```
python stack.py          start, or apply a change to .env or a workflow
python stack.py down     stop, keeping the data
```

The first run writes `.env` with random passwords and an alert channel, and it never leaves your computer. The script prints these addresses:

- **Contact form:** http://localhost:5678/form/contact
- **Review page:** http://localhost:5678/form/review, user `reviewer`, password `REVIEW_PASSWORD` in `.env`
- **n8n:** http://localhost:5678. The first visit asks you to make an owner account, which stays on your computer.
- **Alerts:** install the ntfy app and subscribe to `ALERT_TOPIC` from `.env`

Put `GEMINI_API_KEY` in `.env`, or set it in your system, and run `python stack.py` again. Without it every lead goes to a person with no score. If port 5678 is taken, add `N8N_HOST_PORT=5690` to `.env`.

The stack uses the stand-in HubSpot until there is a real key. Each keeps its own database, so a rehearsal never hides work the real account still needs.

## HubSpot

HubSpot stopped new private apps in October 2026. Their replacement is a service key.

1. Sign up for a free HubSpot account, or open one you use for testing.
2. Go to **Development > Keys > Service keys** and click **Create service key**.
3. Add these scopes: `crm.objects.contacts.read`, `crm.objects.contacts.write`, `crm.schemas.contacts.write`, `crm.objects.owners.read`.
4. Copy the key into the `HUBSPOT_ACCESS_TOKEN` variable, in your system or in `.env`.
5. Run `python hubspot_setup.py`. It checks the key, creates the five contact fields and prints the owner IDs. The review page asks for one of those IDs.
6. Run `python stack.py`. It should say that the CRM is HubSpot.

HubSpot's scope list doesn't name one for tasks. If a contact arrives but its task is refused, add the scope HubSpot names in the error.

## Without Docker

Python 3.11 or later is enough for the engine on its own:

```powershell
python demo.py
$env:ENGINE_API_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
python app.py serve --mode demo
```

In a second terminal with the same `ENGINE_API_TOKEN`:

```powershell
python app.py request /ingest samples/ingest.json
python app.py request /review samples/review.json
python app.py state
```

To deliver the queue, POST `{}` to `/dispatch`. `{"scheduled": true}` leaves failed work alone until its next retry time. To use your own n8n, import the `n8n-*.json` files, run it on the same computer, and attach these credentials: a header `Authorization: Bearer <ENGINE_API_TOKEN>` for the engine calls, a header `X-Workflow-Token` for each of the three webhooks (use a different token for each, or whoever can send leads can also approve them), a user and password for the review form, and a custom credential `{"body": {"topic": "<your ntfy topic>"}}` for the alerts.

## Gemini and Instantly

Set environment variables using `.env.example` as a list. The app does not automatically load `.env`; use your shell or a secret manager. Live input sources go to Gemini for assessment; only use information suitable for the configured provider account.

- `GEMINI_API_KEY`: Gemini API access.
- `GEMINI_MODEL`: a supported model name available to your account, without the `models/` prefix. Model availability is intentionally not hard-coded.
- `HUBSPOT_ACCESS_TOKEN`: the selected test account's token.
- `INSTANTLY_API_KEY`: API v2 access for lead creation and blocklist entry creation.
- `ALLOW_OUTREACH`: `false` by default. Only `true` enables enrollment; the adapter never activates a campaign. Enrollment into an already active campaign may cause sending.

Start with `python app.py serve --mode live` using a separate database. Omit the sample assessment fixture from live intake. Replace fictional sources, the demo owner ID, and demo campaign ID with deliberately chosen test values. Do not send to reserved `.example` addresses; use only controlled test inboxes for connected checks.

For real sending, configure and review the campaign itself, including its stop-on-reply behavior and unsubscribe handling. The application handles four event types; configure Instantly subscriptions for `reply_received`, `email_sent`, `email_bounced`, and `lead_unsubscribed`.

## Still to check on real accounts

- [x] Gemini returns an assessment the engine accepts (28 December 2026)
- [x] An approved contact and its task appear in HubSpot (28 December 2026)
- [x] Approving again, or delivering again, makes no second contact or task (28 December 2026)
- [x] A lead sent with a dead HubSpot key waits, and is delivered once after a working key is back (28 December 2026)
- [ ] A test enrollment appears in Instantly, and an unsubscribe is blocked there

[docs/API_REFERENCES.md](docs/API_REFERENCES.md) lists the exact calls.
