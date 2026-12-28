"""Check a HubSpot key and create the contact fields this project writes to. Safe to run again.

    set HUBSPOT_ACCESS_TOKEN, then: python hubspot_setup.py
"""

import json
import os
import sys

from providers import http_request

API = 'https://api.hubapi.com'
FIELDS = {'automation_stage': ('Automation stage', 'text'), 'automation_fit': ('Automation fit', 'text'),
          'automation_intent': ('Automation intent', 'text'), 'automation_summary': ('Automation summary', 'textarea'),
          'automation_evidence': ('Automation evidence', 'textarea')}
SCOPES = ('crm.objects.contacts.read', 'crm.objects.contacts.write', 'crm.schemas.contacts.write', 'crm.objects.owners.read')


def setup(token, http=http_request):
    headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}

    def call(what, method, path, payload=None, also=()):
        status, raw = http(method, API + path, headers, payload)
        if status == 401:
            raise SystemExit('HubSpot refused the key. Copy it again from Development > Keys > Service keys.')
        if status == 403:
            raise SystemExit(f'The key may not {what}. Give it these scopes: {", ".join(SCOPES)}')
        if not 200 <= status < 300 and status not in also:
            raise SystemExit(f'HubSpot answered {status} when asked to {what}.')
        return status, raw

    call('read contacts', 'GET', '/crm/objects/2026-09/contacts?limit=1')
    for name, (label, kind) in FIELDS.items():
        status, _ = call('create contact fields', 'POST', '/crm/properties/2026-09/contacts',
                         {'groupName': 'contactinformation', 'name': name, 'label': label, 'type': 'string', 'fieldType': kind}, also=(409,))
        yield f'{name}: {"already there" if status == 409 else "created"}'
    owners = json.loads(call('read owners', 'GET', '/crm/owners/2026-09')[1])['results']
    for owner in owners:
        yield f'Owner ID {owner["id"]}: {owner.get("firstName", "")} {owner.get("lastName", "")}'.rstrip()


if __name__ == '__main__':
    token = os.environ.get('HUBSPOT_ACCESS_TOKEN', '').strip()
    if not token:
        sys.exit('Set HUBSPOT_ACCESS_TOKEN first. SETUP.md shows where to make the key.')
    for line in setup(token):
        print(line, flush=True)
