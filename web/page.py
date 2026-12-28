"""Runs the project's own engine for the demo page. Only the AI's saved answers and the CRM are stand-ins."""

import json
from pathlib import Path

from engine import Engine, now
from fake_hubspot import FakeHubSpot
from providers import LiveProvider, ProviderError

SAMPLES = {s['message']: s['assessment'] for s in json.loads(Path('samples.json').read_text(encoding='utf-8'))['samples']}


class Provider(LiveProvider):
    mode = 'browser-demo'
    ai_on = True

    def assess(self, lead):
        saved = SAMPLES.get(lead['sources'][0]['text'])
        if not self.ai_on or not saved or len(lead['sources']) > 1:
            raise ProviderError('No answer from the AI')
        return saved


def reset():
    global hubspot, provider, engine, log
    Path('demo.sqlite').unlink(missing_ok=True)
    hubspot, log = FakeHubSpot(), []
    provider = Provider(hubspot, {'HUBSPOT_ACCESS_TOKEN': 'made-up'})
    engine = Engine('demo.sqlite', provider)
    return state()


def state():
    current = engine.snapshot()
    return json.dumps({'leads': current['leads'], 'operations': current['operations'], 'log': log,
                       'contacts': list(hubspot.contacts.values()), 'tasks': list(hubspot.tasks.values()),
                       'crm': hubspot.mode, 'ai': provider.ai_on})


def say(text, kind='', calls=()):
    log.append({'text': text, 'kind': kind, 'calls': list(calls)})


def breaker(name, on):
    if name == 'ai':
        provider.ai_on = on
        say('AI check switched ' + ('on.' if on else 'off.'))
    elif name == 'crm':
        hubspot.mode = 'up' if on else 'down'
        say('CRM switched ' + ('on.' if on else 'off.'))
    else:
        hubspot.mode = 'up' if on else 'drop-tasks'
        say('Replies arrive again.' if on else 'The reply to the next task will get lost.')
    return state()


def send(form):
    form = json.loads(form)
    result = engine.ingest([{**{k: form[k] for k in ('email', 'company', 'first_name', 'last_name')}, 'sources': [{
        'id': 'contact-form', 'url': 'https://halcyon.example/contact', 'observed_at': now(), 'text': form['message']}]}])[0]
    if result['status'] == 'duplicate':
        say(f"{result['email']} sent this message before, so nothing was added.")
    elif result['status'] == 'updated':
        say(f"{form['first_name']} wrote again. The new message waits for a person.", 'wait')
    elif result['status'] == 'rejected':
        say(f"Turned away: {result['error']}.", 'bad')
    elif engine.snapshot()['leads'] and next(l for l in engine.snapshot()['leads'] if l['email'] == result['email']).get('assessment_failed'):
        say(f"{form['first_name']}'s message was saved without an AI check. A person reads it as it is.", 'wait')
    else:
        say(f"{form['first_name']}'s message was saved and checked by the AI. It waits for a person.")
    return state()


def decide(email, decision, note):
    known = next(l for l in engine.snapshot()['leads'] if l['email'] == email)['stage'] != 'pending_review'
    try:
        engine.review(email, decision, 'Demo visitor', '101', note, decision == 'approve')
    except ValueError as error:
        say(f'Not saved: {error}.', 'bad')
        return state()
    queued = 'A follow-up task is' if known else 'A contact and a follow-up task are'
    say(f'Approved. {queued} queued for the CRM.' if decision == 'approve' else 'Rejected. Nothing goes to the CRM.')
    return run(True)


def run(scheduled):
    before = len(hubspot.calls)
    outcomes = engine.dispatch(scheduled)
    calls = hubspot.calls[before:]
    words = {'done': 'saved in the CRM', 'failed': 'not delivered, and will be tried again',
             'uncertain': 'sent, but no reply came back, so it waits for a person'}
    for position, outcome in enumerate(outcomes):
        kind, email = outcome['key'].split(':', 1)
        name = next(l['first_name'] for l in engine.snapshot()['leads'] if l['email'] == email)
        say(f"{'Contact' if kind == 'contact' else 'Task'} for {name}: {words[outcome['status']]}. Try {outcome['attempts']}.",
            {'done': 'ok', 'failed': 'wait', 'uncertain': 'bad'}[outcome['status']], calls if position == 0 else ())
        if outcome['alert']:
            say('Alert sent to the owner: a delivery needs a look.', 'bad')
    return state()


def reconcile(key, saved):
    if saved:
        lead = next(l for l in engine.snapshot()['leads'] if l['email'] == key.split(':', 1)[1])
        found = [i for i, task in hubspot.tasks.items() if lead['contact_id'] in task['contact_ids']]
        engine.reconcile(key, remote_id=found[-1])
        say('You found the task in the CRM, so it was marked as saved and not sent again.', 'ok')
        return state()
    engine.reconcile(key, retry=True)
    say('You said the task was missing, so it was sent again.', 'wait')
    return run(True)


reset()
