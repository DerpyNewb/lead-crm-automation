# Working with the lead queue

This guide is for the person who reads the leads and the person who looks after the system. In a small business that may be one person.

## Every day: read the new leads

1. You get an alert that says "New lead to review". Open the review page and sign in.
2. It shows the lead that has waited longest: the message, what the AI thinks and the words it based that on.
3. Read the message itself. The AI can be wrong, and a compliment or a sales pitch is not a request.
4. Check that the person and company are real, for example by their website or a call. An address that looks right may still not exist.
5. Choose **approve** or **reject**, add a note about what to do next, and save. The note becomes the text of the follow-up task.
6. If someone you already decided on writes again, the alert says "A lead wrote again". The page shows the new message first and the earlier ones below it. Approve to add a follow-up task to their contact, or reject to leave the CRM as it is.
7. Open the page again for the next lead. It says "Nothing is waiting" when you are done.

An approved lead reaches the CRM within a minute, with a task due the next day. A rejected lead goes nowhere. A decision cannot be changed on the page; ask the person who looks after the system.

You cannot approve a lead that the AI scored low, or one whose contact you have not checked. If the AI was unavailable, the page says so, and you decide from the message alone.

## When an alert says a delivery needs a look

| The alert says | What it means | What to do |
| --- | --- | --- |
| `contact failed` or `task failed` | The CRM was off or refused it three times. It keeps trying, up to once an hour. | Check that the CRM is up and the key still works. Then open the delivery workflow in n8n and run **Retry now**. |
| `task uncertain` | It was sent, but no reply came back. The CRM may or may not have it. | Look in the CRM first, then follow the next section. |
| `Workflow failed: Contact form to lead queue`, stopped at `Form was turned away` | The form was filled in wrongly, for example with a broken email address, so there is no lead. | Open the link to read the message and what was wrong, then answer the person yourself. **Retry** will not help. |
| `Workflow failed` | n8n could not finish a run. If it is the every-minute delivery, you get this at most once an hour until it is fixed. | Open the link. After fixing the cause, choose **Retry** on that run. For the contact form, this sends the saved message again. |

### Clearing an uncertain task

Look at the contact in the CRM.

- **The task is there.** Copy its ID and send `{"key": "<the step's key>", "remote_id": "<the ID>"}` to `/reconcile`.
- **The task is not there.** Send `{"key": "<the step's key>", "retry": true}` to `/reconcile`. It goes out on the next run.

`python app.py state` lists the steps with their keys. In Docker, put `docker compose exec engine` in front, and save the JSON to a file inside the project folder:

```
docker compose exec engine python app.py state
docker compose exec engine python app.py request /reconcile reconcile.json
```

Never send it again without looking first. That is how a customer ends up with two follow-up calls.

## Campaign emails, if they are switched on

The events webhook takes replies, bounces and unsubscribes from Instantly. A reply makes a follow-up task and stops any email that has not gone out. A bounce or an unsubscribe blocks the address and cancels the unsent work. It cannot take back an email that was already sent.

## Looking after the system

- Back up the engine's database before changing versions. It holds the receipts that prevent duplicates, so never delete it to clear a problem.
- After changing a workflow in n8n, export it back into the project, or `python stack.py` will replace it.
- HubSpot suggests changing the key every six months.
- Do not say in public that this saved time or money until someone has measured it.
