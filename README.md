# Lead-to-CRM automation

A message comes in through a contact form, an AI reads it, a person decides, and the CRM gets a contact and a follow-up task. The point of the project is what happens when something breaks: a lead is never lost, and the CRM never gets it twice.

**[Try it in your browser](https://derpynewb.github.io/lead-crm-automation/)**: send a made-up lead, then switch off the CRM or the AI. The page runs this repo's own `engine.py`, `providers.py` and `fake_hubspot.py`.

![The review page's workflow in n8n](web/img/review.webp)

## What happens when it breaks

| What goes wrong | What the program does |
| --- | --- |
| The same person writes twice | Recognised by email address, so there is no second lead or contact. The same message again is ignored. A new message goes to the review page, and approving it adds a follow-up task to the contact they already have. |
| The AI is down, or quotes something the message doesn't say | It is asked once more. If that fails too, the lead is kept without a score and goes to a person. |
| The CRM is down | The work waits and is tried again after 2 minutes, then 4, 8, and so on up to an hour. The third failure sends one alert. |
| The CRM saves a task but its reply is lost | Sending again could make a second task, so it stops, sends an alert and waits for a person to look. A contact is safe to repeat, because it is looked up by email first. |
| Someone unsubscribes before the follow-up | The unsent work is cancelled. |
| The program itself stops | The queue is on disk, so it carries on from there. A new message is tried three times; after that n8n keeps it and sends an alert. |
| A workflow fails in n8n | A separate workflow sends an alert with a link to the failed run, which can be run again. The delivery runs every minute, so its alerts are kept to one an hour. |

## Run the whole thing

You need Docker and Python 3.11 or later. Nothing to install with pip.

```
python stack.py
```

It starts n8n with PostgreSQL, the engine, and a stand-in HubSpot, imports the seven workflows and switches them on. It prints the addresses of the contact form and the review page. Set `GEMINI_API_KEY` first to have messages scored; a free key is enough.

To break the CRM: `curl -X POST http://127.0.0.1:8766/_mode/down` (or `up`, `drop-tasks`, `drop-contacts`).

To use a real HubSpot account, make a key and run `python hubspot_setup.py`. [SETUP.md](SETUP.md) has the steps. [SOP.md](SOP.md) is the guide for the person who runs it day to day.

## How it fits together

```mermaid
flowchart LR
  F[Contact form in n8n] --> E[Engine: check, save, ask the AI]
  E --> R[Review page in n8n]
  R -->|Approved| Q[Queue in SQLite]
  S[n8n, every minute] --> Q
  Q --> C[HubSpot contact]
  C --> T[Follow-up task]
  Q -->|Stuck| A[Alert]
```

n8n runs the forms, the schedule and the alerts. The rules about duplicates, approval and retries live in the Python engine, where they can be tested, so nobody can break them by moving a box on a canvas. The engine listens only on 127.0.0.1; n8n shares its network, and nothing else can reach it. Each webhook has its own token, so a website that may send leads cannot approve them.

| File | What it does |
| --- | --- |
| `engine.py` | Checks leads, stores them, holds the queue, decides what to retry |
| `providers.py` | Calls HubSpot, Gemini and Instantly |
| `fake_hubspot.py` | The stand-in HubSpot, with outages on demand |
| `app.py` | The engine's local web API and command line |
| `n8n-*.json` | The seven workflows, without credentials |
| `stack.py`, `docker-compose.yml` | The Docker setup |
| `hubspot_setup.py` | Checks a HubSpot key and creates the contact fields |
| `web/` | The browser demo; `python web/build.py` puts it together |

## What has been tested, and what hasn't

- 64 automated tests, run on every push: `python -m unittest discover`
- On 28 December 2026 the Docker stack ran a full outage in real time. A lead went in through the form, Gemini scored it (`gemini-3.5-flash-lite`), a person approved it, and the CRM was off. It was tried at 0, 2 and 6 minutes and sent one alert. When the CRM came back, the contact arrived once, and a task whose reply was dropped on purpose was held for a person with a second alert.
- The same day the engine was frozen while messages came in. One sent during a two-minute freeze was saved once, on the form's second try. In a six-minute freeze the form ran out of tries and sent an alert, and the message was saved once when the engine woke up. Five delivery runs failed in that time without another alert, because one had gone out within the hour.
- It has also run against a real HubSpot account, with two made-up leads on 28 December 2026. The first was approved in the review form, and its contact and follow-up task appeared in HubSpot on the first try. The second went out with a dead key: HubSpot refused it, the lead waited, and after the real key came back the next try delivered it. Writing again as the first lead, and repeating its approval and delivery, added nothing. HubSpot ended with one contact and one task for each.
- Repeat messages went through the real n8n forms the same day, with the stand-in HubSpot. A decision made before a second message had been read was refused. A third message, sent after the approval, was reviewed on its own, and the CRM ended with one contact and two tasks. A form with a name that was too long made no lead, but n8n kept the message and sent an alert.
- Not tried on the real account: a task whose reply gets lost. That case has only been tested against the stand-in.
- The Instantly email part has only been tested against made-up replies. It stays off unless `ALLOW_OUTREACH=true`.
- The company, the people and their messages are made up. No business uses this yet, so there is no time-saved figure to give.

## Limits

- A later message keeps the name and company from the first one, even if the form was filled in differently.
- One person reviews, and the queue runs one step at a time. That suits a small business, not thousands of leads an hour.
- Messages go to Google for scoring. On a free Gemini key Google may use them to improve its products, so use a paid key for real customers.
- Alerts go through ntfy.sh and carry only counts and links, never names or addresses.
