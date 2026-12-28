# Handoff

Last updated: 28 December 2026.

**State:** the engine, the Docker stack, the seven n8n workflows and the browser demo work, and two made-up leads went through to a real HubSpot account with the real Gemini API. README.md lists what has been tested.

**Next:** Instantly is the last unticked box in SETUP.md.

**Not tried yet:** pressing **Retry** on a failed run in n8n, which SOP.md recommends. n8n keeps the data of failed runs for it.

**Good to know**

- The rules live in `engine.py`. The workflows only carry data, so change a rule there and add a test.
- `web/samples.json` holds Gemini's real answers for the four demo messages. `python web/make_samples.py` asks again.
- The demo page loads Pyodide 314.0.8 from jsDelivr. When changing the version, play through every breaker once.
- `python stack.py` puts back the workflows from this folder, including over changes made in n8n.
- A later message from a known person sets `unread` on the lead. The review page shows anyone with `stage` "pending_review" or `unread` above zero, and sends back how many messages it showed, so a message that arrives mid-review is never approved unseen.
- One contact step may be repeated safely, because it is looked up by email. Tasks may not. Keep that difference if another CRM is added.
