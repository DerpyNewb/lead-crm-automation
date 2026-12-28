"""Start n8n, PostgreSQL, the engine and a stand-in HubSpot in Docker, with the workflows imported and running.

    python stack.py          start, or apply a change to .env or a workflow
    python stack.py down     stop, keeping the data

The first run writes .env with random secrets. Put a HubSpot key there to use a real test account.
"""

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

ROOT = Path(__file__).parent
ENV = ROOT / '.env'
WORKFLOWS = ('errors', 'form', 'review-form', 'dispatch', 'intake', 'review', 'events')
# One token each, so a website that may send leads cannot approve them.
WEBHOOKS = {'lead-intake': 'INTAKE_TOKEN', 'lead-review': 'REVIEW_TOKEN', 'instantly-events': 'EVENTS_TOKEN'}
SECRETS = ('ENGINE_API_TOKEN', *WEBHOOKS.values(), 'REVIEW_PASSWORD', 'POSTGRES_PASSWORD', 'N8N_ENCRYPTION_KEY')


def write_env():
    lines = ['# Made by stack.py. Never commit this file.', '# Leave blank to use the stand-in HubSpot. See SETUP.md for making a key.', 'HUBSPOT_ACCESS_TOKEN=',
              '', '# Without a Gemini key every lead goes to a person with no score.', 'GEMINI_API_KEY=', 'GEMINI_MODEL=gemini-3.5-flash-lite',
              '', '# Any hard-to-guess name; subscribe to it in the ntfy app to get the alerts.', 'ALERT_TOPIC=lead-crm-' + secrets.token_hex(8), '']
    with os.fdopen(os.open(ENV, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as file:
        file.write('\n'.join(lines))


def add_secrets():
    missing = [name for name in SECRETS if not read_env().get(name)]
    with ENV.open('a', encoding='utf-8') as file:
        file.writelines(f'\n{name}={secrets.token_urlsafe(32)}' for name in missing)


def read_env():
    pairs = (line.split('=', 1) for line in ENV.read_text(encoding='utf-8').splitlines() if '=' in line and line[0] != '#')
    saved = {name.strip(): value.strip() for name, value in pairs}
    # Compose prefers a variable set in Windows or the shell over the same line in .env, so this does too.
    return {name: os.environ.get(name) or value for name, value in saved.items()}


def credentials(env):
    def entry(key, name, kind, data):
        return {'id': key, 'name': name, 'type': kind, 'data': data}
    return {
        'engine': entry('leadCrmCredEngine', 'Lead engine', 'httpHeaderAuth',
                        {'name': 'Authorization', 'value': 'Bearer ' + env['ENGINE_API_TOKEN']}),
        **{path: entry(f'leadCrm-{path}', f'Webhook {path}', 'httpHeaderAuth', {'name': 'X-Workflow-Token', 'value': env[name]})
           for path, name in WEBHOOKS.items()},
        'review': entry('leadCrmCredReview', 'Reviewer sign-in', 'httpBasicAuth',
                        {'user': 'reviewer', 'password': env['REVIEW_PASSWORD']}),
        'alerts': entry('leadCrmCredAlerts', 'Alerts', 'httpCustomAuth',
                        {'json': json.dumps({'body': {'topic': env['ALERT_TOPIC']}})}),
    }


def bind(workflow, made):
    """The exports carry no credentials; attach the ones made here."""
    for node in workflow['nodes']:
        kind = node['type'].rsplit('.', 1)[-1]
        parameters = node['parameters']
        which = {'webhook': parameters.get('path'), 'formTrigger': 'review' if parameters.get('authentication') else None,
                 'httpRequest': 'alerts' if parameters.get('genericAuthType') == 'httpCustomAuth' else 'engine'}.get(kind)
        if which:
            node['credentials'] = {made[which]['type']: {'id': made[which]['id'], 'name': made[which]['name']}}
    return workflow


def compose(*args, env=None, **kwargs):
    return subprocess.run(['docker', 'compose', *args], cwd=ROOT, check=True, env={**os.environ, **(env or {})}, **kwargs)


def main():
    if sys.argv[1:] == ['down']:
        compose('down')
        return
    if not ENV.exists():
        write_env()
    add_secrets()
    env = read_env()
    real = bool(env.get('HUBSPOT_ACCESS_TOKEN'))
    # Each target keeps its own database, so stand-in receipts never hide work a real account still needs.
    target = {'HUBSPOT_BASE_URL': '' if real else 'http://hubspot:8766', 'ENGINE_DB': 'hubspot.sqlite' if real else 'stand-in.sqlite'}
    compose('up', '-d', '--wait', env=target)

    made = credentials(env)
    workflows = [bind(json.loads((ROOT / f'n8n-{name}.json').read_text(encoding='utf-8')), made) for name in WORKFLOWS]
    for command, value in (('credentials', list(made.values())), ('workflow', workflows)):
        compose('exec', '-T', 'n8n', 'sh', '-c', f'cat > /tmp/import.json && n8n import:{command} --input=/tmp/import.json; '
                'code=$?; rm /tmp/import.json; exit $code', input=json.dumps(value).encode())
    compose('exec', '-T', 'n8n', 'sh', '-c', ' && '.join(f"n8n publish:workflow --id={flow['id']}" for flow in workflows))

    base = f"http://localhost:{env.get('N8N_HOST_PORT', '5678')}"
    print(f"\nCRM:          {'HubSpot, through your key' if real else 'the stand-in on http://127.0.0.1:8766/_state'}")
    print(f'Contact form: {base}/form/contact')
    print(f'Review form:  {base}/form/review  (user "reviewer", REVIEW_PASSWORD in .env)')
    print(f'n8n:          {base}')
    print(f"Alerts:       https://ntfy.sh/{env['ALERT_TOPIC']}")


if __name__ == '__main__':
    main()
