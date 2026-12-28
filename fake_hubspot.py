"""A stand-in for the HubSpot calls this project makes, with outages on demand.

Used by the tests, the Docker stack (python fake_hubspot.py) and the browser demo.
"""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
from urllib.parse import parse_qs, unquote, urlsplit

MODES = ('up', 'down', 'drop-contacts', 'drop-tasks')


class FakeHubSpot:
    """Call it like providers.http_request. The drop modes save the next contact or task but lose the reply, once."""

    def __init__(self):
        self.mode, self.contacts, self.tasks, self.calls = 'up', {}, {}, []

    def __call__(self, method, url, headers, payload):
        call = {'method': method, 'path': urlsplit(url).path, 'status': 503}
        self.calls.append(call)
        if self.mode == 'down':
            return 503, b''
        status, body = self.answer(method, url, headers, payload)
        if method != 'GET' and status < 300 and self.mode == 'drop-' + call['path'].split('/')[4]:
            call['status'], self.mode = 'no reply', 'up'
            raise TimeoutError('The reply never arrived')
        call['status'] = status
        return status, json.dumps(body).encode()

    def answer(self, method, url, headers, payload):
        parts = urlsplit(url)
        if not re.fullmatch(r'Bearer \S+', headers.get('Authorization', '')):
            return 401, {'message': 'Authentication credentials not found'}
        match = re.fullmatch(r'/crm/objects/2026-09/(contacts|tasks)(?:/([^/]+))?', parts.path)
        if not match:
            return 404, {'message': 'Unknown path'}
        kind, key = match[1], unquote(match[2] or '')
        store = getattr(self, kind)
        if parse_qs(parts.query).get('idProperty') == ['email']:
            key = next((i for i, c in store.items() if c['properties']['email'] == key.lower()), '')
        if method == 'GET' and match[2]:
            return (200, store[key]) if key in store else (404, {'message': 'resource not found'})
        if method == 'GET':
            return 200, {'results': list(store.values())}
        properties = (payload or {}).get('properties')
        if not isinstance(properties, dict):
            return 400, {'message': 'properties are required'}
        if method == 'PATCH':
            if key not in store:
                return 404, {'message': 'resource not found'}
            store[key]['properties'].update(properties)
            return 200, store[key]
        if method != 'POST' or match[2]:
            return 405, {'message': 'Method not allowed'}
        if kind == 'contacts':
            if any(c['properties']['email'] == properties.get('email') for c in store.values()):
                return 409, {'message': 'Contact already exists'}
        else:
            linked = [a['to']['id'] for a in payload.get('associations', [])]
            if not properties.get('hs_timestamp') or any(i not in self.contacts for i in linked):
                return 400, {'message': 'hs_timestamp and an existing contact are required'}
        record = {'id': str((101 if kind == 'contacts' else 7001) + len(store)), 'properties': dict(properties)}
        if kind == 'tasks':
            record['contact_ids'] = linked
        store[record['id']] = record
        return 201, record


def make_server(hubspot, host='127.0.0.1', port=0):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, raw):
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def handle_route(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            if self.path == '/_state':
                return self.reply(200, json.dumps({k: getattr(hubspot, k) for k in ('mode', 'contacts', 'tasks', 'calls')}).encode())
            if self.path.startswith('/_mode/'):
                mode = self.path.removeprefix('/_mode/')
                if mode not in MODES:
                    return self.reply(400, b'{"error":"use up, down, drop-contacts or drop-tasks"}')
                hubspot.mode = mode
                return self.reply(200, json.dumps({'mode': mode}).encode())
            try:
                self.reply(*hubspot(self.command, self.path, self.headers, json.loads(raw) if raw else None))
            except TimeoutError:
                self.close_connection = True

        do_GET = do_POST = do_PATCH = handle_route

    return HTTPServer((host, port), Handler)


if __name__ == '__main__':
    with make_server(FakeHubSpot(), os.environ.get('HOST', '127.0.0.1'), 8766) as server:
        print('Stand-in HubSpot on port 8766', flush=True)
        server.serve_forever()
