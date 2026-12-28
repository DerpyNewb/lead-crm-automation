import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import app
from engine import Engine, normalize
from providers import DemoProvider
import stack


ROOT = Path(__file__).parent
TOKEN = 'test-only-' + 'x' * 32
LEAD = json.loads((ROOT / 'samples/leads.json').read_text())[0]


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(callable(getattr(app, 'make_server', None)), 'loopback API factory missing')
        self.temp = tempfile.TemporaryDirectory()
        self.engine = Engine(Path(self.temp.name) / 'state.sqlite', DemoProvider())
        self.server = app.make_server(self.engine, TOKEN)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, data=None, method='POST', token=TOKEN, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        request_headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        request_headers.update(headers or {})
        conn.request(method, path, None if data is None else json.dumps(data), request_headers)
        response = conn.getresponse()
        status, body = response.status, response.read()
        conn.close()
        return status, json.loads(body)

    def raw(self, extra, body=b'{}', path='/dispatch'):
        with socket.create_connection(self.server.server_address, timeout=3) as conn:
            conn.sendall(('POST ' + path + ' HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer ' +
                          TOKEN + '\r\nContent-Type: application/json\r\n' + extra +
                          '\r\n').encode() + body)
            conn.shutdown(socket.SHUT_WR)
            response = b''
            while chunk := conn.recv(4096):
                response += chunk
            return int(response.split(b' ')[1])

    def test_token_required_and_loopback_only(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        self.assertEqual(self.request('/state', method='GET', token='wrong')[0], 401)
        with self.assertRaises(ValueError):
            app.make_server(self.engine, 'short')
        with self.assertRaises(ValueError):
            app.make_server(self.engine, 'x' * 31 + '\n')

    def test_real_import_review_dispatch_and_replayed_events(self):
        self.assertEqual(self.request('/ingest', {'records': [LEAD]})[1][0]['status'], 'imported')
        review = {'email': LEAD['email'], 'decision': 'approve', 'reviewer': 'Demo Reviewer',
                  'owner_id': '101', 'note': 'Source and contact checked',
                  'contact_verified': True, 'campaign_id': 'demo-campaign'}
        self.assertEqual(self.request('/review', review)[1]['stage'], 'approved')
        self.assertEqual(len(self.request('/dispatch', {})[1]), 3)
        event = {'event_type': 'reply_received', 'event_id': 'demo-event',
                 'lead_email': LEAD['email'], 'campaign_id': 'demo-campaign',
                 'workspace': 'demo-workspace', 'timestamp': '2026-09-30T10:00:00Z',
                 'reply_text': 'Please call', 'email_id': 'demo-email',
                 'campaign_name': 'Demo', 'email_account': 'sender@example.com',
                 'custom_lead_field': {'company_context': 'Custom provider field'}}
        self.assertEqual(self.request('/events', event)[1]['status'], 'recorded')
        self.assertEqual(self.request('/events', event)[1]['status'], 'duplicate')
        self.assertEqual(self.request('/state', method='GET')[1]['leads'][0]['stage'], 'replied')

    def test_reconciliation_routes_to_durable_engine(self):
        self.engine.ingest([LEAD])
        self.engine.review(LEAD['email'], 'approve', 'Demo', '101', 'Checked', True)
        key = 'contact:' + LEAD['email']
        with self.engine.database() as db:
            db.execute("UPDATE operations SET status='uncertain' WHERE key=?", (key,))
        self.assertEqual(self.request('/reconcile', {'key': key, 'remote_id': 'verified-id'})[1]['status'], 'done')
        self.assertEqual(self.request('/reconcile', {'key': key, 'retry': True})[0], 400)

    def test_invalid_shapes_fields_routes_and_methods(self):
        for route, body in [('/dispatch', []), ('/dispatch', {'unknown': 1}),
                            ('/review', {}), ('/ingest', {}), ('/ingest', {'records': 'bad'}),
                            ('/events', {'secret_field': 1}),
                            ('/reconcile', {'key': 'missing', 'retry': 'true'})]:
            with self.subTest(route=route, body=body):
                self.assertEqual(self.request(route, body)[0], 400)
        self.assertEqual(self.request('/missing', {})[0], 404)
        self.assertEqual(self.request('/state', {})[0], 405)
        self.assertEqual(self.request('/dispatch', method='GET')[0], 405)
        self.assertEqual(self.request('/dispatch', {}, method='PUT')[0], 405)
        self.assertEqual(self.request('/dispatch', {}, headers={'Content-Type': 'text/plain'})[0], 415)

    def test_framing_and_strict_json(self):
        for extra, body, status in [('', b'', 411), ('Content-Length: -1\r\n', b'', 400),
            ('Content-Length: 999999999\r\n', b'', 413),
            ('Content-Length: 2\r\nContent-Length: 2\r\n', b'{}', 400),
            ('Transfer-Encoding: chunked\r\n', b'0\r\n\r\n', 400),
            ('Content-Length: 8\r\n', b'{}', 400),
            ('Content-Length: 1\r\n', b'{', 400),
            ('Content-Length: 3\r\n', b'NaN', 400),
            ('Content-Length: 15\r\n', b'{"x":Infinity}', 400),
            ('Content-Length: 2\r\n', b'\xff\xff', 400),
            ('Content-Length: 15\r\n', b'{"x":1,"x":2}', 400)]:
            with self.subTest(extra=extra, body=body):
                self.assertEqual(self.raw(extra, body), status)

    def test_generic_errors_and_no_request_logging(self):
        for error in (RuntimeError, TypeError):
            def fail():
                raise error('secret PII and provider credentials')
            self.engine.snapshot = fail
            captured = io.StringIO()
            with contextlib.redirect_stderr(captured):
                status, body = self.request('/state', method='GET')
            self.assertEqual(status, 500)
            self.assertEqual(body, {'error': 'Internal server error'})
            self.assertEqual(captured.getvalue(), '')

    def test_early_rejections_preserve_http_response_when_client_sends_body_separately(self):
        for _ in range(500):
            self.assertEqual(self.request('/missing', {'note': 'body'})[0], 404)

    def test_nonfinite_values_and_duplicate_fields_are_rejected_before_engine(self):
        for body in (b'{"records":[NaN]}', b'{"records":[Infinity]}',
                     b'{"records":[-Infinity]}', b'{"records":[],"records":[]}'):
            self.assertEqual(self.raw(f'Content-Length: {len(body)}\r\n', body, '/ingest'), 400)

    def test_body_limit_boundary_and_timeout(self):
        body = b'{}' + b' ' * (256 * 1024 - 2)
        self.assertEqual(self.raw(f'Content-Length: {len(body)}\r\n', body), 200)
        old_timeout = app.REQUEST_TIMEOUT
        app.REQUEST_TIMEOUT = 0.05
        try:
            with socket.create_connection(self.server.server_address, timeout=3) as conn:
                conn.sendall(('POST /dispatch HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer ' +
                              TOKEN + '\r\nContent-Type: application/json\r\nContent-Length: 10\r\n\r\n').encode())
                self.assertIn(b' 408 ', conn.recv(4096).split(b'\r\n')[0])
        finally:
            app.REQUEST_TIMEOUT = old_timeout

    def test_cli_state_and_requests_use_environment_token_and_preserve_failure_exit(self):
        env = {**os.environ, 'ENGINE_API_TOKEN': TOKEN}
        port = str(self.server.server_port)
        result = subprocess.run(['python', str(ROOT / 'app.py'), 'state', '--port', port],
                                env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)['mode'], 'demo')
        body = Path(self.temp.name) / 'body.json'
        body.write_text(json.dumps({'records': [LEAD]}))
        result = subprocess.run(['python', str(ROOT / 'app.py'), 'request', 'ingest', str(body),
                                 '--port', port], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)[0]['status'], 'imported')
        body.write_text('{"unknown":true}')
        result = subprocess.run(['python', str(ROOT / 'app.py'), 'request', '/dispatch', str(body),
                                 '--port', port], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {'error': 'Invalid request'})
        env.pop('ENGINE_API_TOKEN')
        result = subprocess.run(['python', str(ROOT / 'app.py'), 'state', '--port', port],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(TOKEN, result.stderr)


class WorkflowTests(unittest.TestCase):
    def evaluate(self, expression, data):
        self.assertTrue(expression.startswith('={{') and expression.endswith('}}'))
        script = 'const input=JSON.parse(process.argv[1]); const $json=input.data; ' + \
                 'process.stdout.write(JSON.stringify(eval(input.code)));'
        result = subprocess.run(['node', '-e', script, json.dumps({
            'data': data, 'code': expression[3:-2]})], capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def workflow(self, name):
        workflow = json.loads((ROOT / f'n8n-{name}.json').read_text(encoding='utf-8'))
        return workflow, {node['name']: node for node in workflow['nodes']}

    def test_exports_are_switched_off_credential_free_and_connected(self):
        names = [path.stem.removeprefix('n8n-') for path in ROOT.glob('n8n-*.json')]
        self.assertEqual(sorted(names), sorted(stack.WORKFLOWS))
        ids, hooks = [], []
        for name in names:
            with self.subTest(name=name):
                workflow, nodes = self.workflow(name)
                ids.append(workflow['id'])
                hooks += [node['webhookId'] for node in workflow['nodes'] if 'webhookId' in node]
                self.assertIs(workflow['active'], False)
                self.assertTrue(all('credentials' not in node for node in workflow['nodes']))
                linked = {link['node'] for out in workflow['connections'].values() for branch in out['main'] for link in branch}
                self.assertLessEqual(linked | set(workflow['connections']), set(nodes))
                starts = {n['name'] for n in workflow['nodes'] if n['type'].endswith(('Trigger', '.webhook'))}
                self.assertEqual(linked | starts, set(nodes))
                for node in workflow['nodes']:
                    url = node['parameters'].get('url')
                    if url and url != 'https://ntfy.sh/':
                        route = url.removeprefix('http://127.0.0.1:8765')
                        self.assertIn(route, app.ROUTES)
        self.assertEqual((len(set(ids)), len(set(hooks))), (len(ids), len(hooks)))

    def test_webhooks_need_a_token_and_forward_the_engine_reply(self):
        for name in ('intake', 'review', 'events'):
            with self.subTest(name=name):
                workflow, nodes = self.workflow(name)
                hook, call, reply = workflow['nodes']
                self.assertEqual(hook['parameters']['authentication'], 'headerAuth')
                self.assertEqual(hook['parameters']['responseMode'], 'responseNode')
                response = call['parameters']['options']['response']['response']
                self.assertTrue(response['neverError'] and response['fullResponse'])
                payload = {'records': [LEAD]} if name == 'intake' else {'note': 'Quoted "text"\nnext'}
                self.assertEqual(json.loads(self.evaluate(call['parameters']['jsonBody'], {'body': payload})), payload)
                for status in (200, 400, 401, 413, 500):
                    output = {'statusCode': status, 'body': {'error': 'Example'}}
                    self.assertEqual(self.evaluate(reply['parameters']['options']['responseCode'], output), status)
                    self.assertEqual(self.evaluate(reply['parameters']['responseBody'], output), output['body'])

    def test_a_form_message_becomes_a_lead_the_engine_accepts(self):
        _, nodes = self.workflow('form')
        body = json.loads(self.evaluate(nodes['Save and assess']['parameters']['jsonBody'], {
            'First name': 'Maria', 'Last name': 'Example', 'Email': 'maria@pinecrest.example', 'Company': 'Pinecrest "Rentals"',
            'How can we help?': 'Nine apartments.\nFrom February.', 'submittedAt': '2026-12-28T08:00:00.000+08:00'}))
        lead = normalize(body['records'][0])
        self.assertEqual((lead['company'], lead['sources'][0]['text']), ('Pinecrest "Rentals"', 'Nine apartments.\nFrom February.'))

    def test_the_review_page_escapes_what_a_stranger_typed(self):
        _, nodes = self.workflow('review-form')
        lead = {**LEAD, 'stage': 'pending_review', 'created_at': '2026-12-28T00:00:00Z', 'company': '<script>alert(1)</script>'}
        code = nodes['Pick the oldest']['parameters']['jsCode']
        run = lambda leads: json.loads(subprocess.run(['node', '-e', f"""const $input = {{ first: () => ({{ json: JSON.parse(process.argv[1]) }}) }};
            process.stdout.write(JSON.stringify((() => {{ {code} }})()))""", json.dumps({'leads': leads})],
            capture_output=True, text=True, check=True).stdout)[0]['json']
        shown = run([lead])
        self.assertNotIn('<script>', shown['fields'][0]['html'])
        self.assertIn('&lt;script&gt;', shown['fields'][0]['html'])
        self.assertEqual(run([{**lead, 'stage': 'approved'}]), {'waiting': 0})

        first = lead['sources'][0]
        again = {**lead, 'stage': 'approved', 'unread': 1, 'sources': [first, {**first, 'text': 'The <b>tap</b> leaks'}]}
        newer = {**lead, 'email': 'new@example.test', 'created_at': '2026-12-28T01:00:00Z'}
        again['sources'][1]['observed_at'] = '2026-12-28T10:00:00+08:00'
        shown = run([again])
        html = shown['fields'][0]['html']
        self.assertEqual(shown['messages'], 2)
        self.assertLess(html.index('The &lt;b&gt;tap&lt;/b&gt; leaks'), html.index('Earlier messages'))
        self.assertLess(html.index('Earlier messages'), html.index(first['text'][:20]))
        self.assertNotIn('AI check', html)
        self.assertEqual(run([again, newer])['email'], 'new@example.test')

    def test_a_lead_who_writes_again_sends_an_alert_and_a_form_that_is_turned_away_is_kept(self):
        workflow, nodes = self.workflow('form')
        body = lambda **result: json.loads(self.evaluate(nodes['Send alert']['parameters']['jsonBody'], result))
        self.assertEqual(body(status='updated', email='jane@example.test')['title'], 'A lead wrote again')
        self.assertNotIn('jane', json.dumps(body(status='updated', email='jane@example.test')))
        self.assertEqual(body(status='imported')['title'], 'New lead to review')
        stop = workflow['connections']['Turned away?']['main'][0][0]['node']
        self.assertEqual((nodes[stop]['type'], workflow['settings']['saveDataErrorExecution']), ('n8n-nodes-base.stopAndError', 'all'))

    def test_alerts_carry_no_names_or_addresses(self):
        _, nodes = self.workflow('dispatch')
        message = json.loads(self.evaluate(nodes['Send alert']['parameters']['jsonBody'], {
            'data': [{'key': 'contact:jane@example.test', 'status': 'failed'}]}))
        self.assertNotIn('jane', json.dumps(message))
        self.assertIn('contact failed', message['message'])

    def test_the_stack_attaches_the_right_credential_to_each_node(self):
        made = stack.credentials({name: 'x' for name in (*stack.SECRETS, 'ALERT_TOPIC')})
        bound = {node['name']: next(iter(node.get('credentials', {}).values()), {}).get('name')
                 for name in ('review-form', 'form', 'intake', 'review', 'events') for node in stack.bind(self.workflow(name)[0], made)['nodes']}
        self.assertEqual(bound['Open the review form'], 'Reviewer sign-in')
        self.assertEqual([bound[f'{name} Webhook'] for name in ('Intake', 'Review', 'Events')],
                         ['Webhook lead-intake', 'Webhook lead-review', 'Webhook instantly-events'])
        self.assertEqual(bound['Save and assess'], 'Lead engine')
        self.assertEqual(bound['Send alert'], 'Alerts')
        self.assertIsNone(bound['Contact form'])

    def test_every_secret_is_different_and_an_older_env_file_gets_the_new_ones(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(stack, 'ENV', Path(folder) / '.env'), patch.dict('os.environ', clear=True):
            stack.ENV.write_text('ENGINE_API_TOKEN=kept\nREVIEW_TOKEN=', encoding='utf-8')
            stack.add_secrets()
            env = stack.read_env()
            self.assertEqual(env['ENGINE_API_TOKEN'], 'kept')
            self.assertEqual(len({env[name] for name in stack.SECRETS} - {''}), len(stack.SECRETS))
            before = stack.ENV.read_text(encoding='utf-8')
            stack.add_secrets()
            self.assertEqual(stack.ENV.read_text(encoding='utf-8'), before)

    def test_a_broken_schedule_alerts_once_an_hour_but_every_lost_form_does(self):
        code = self.workflow('errors')[1]['Once an hour for scheduled runs']['parameters']['jsCode']
        runs = [['queue', 'trigger', 0], ['queue', 'trigger', 1], ['form', 'webhook', 2], ['form', 'webhook', 3], ['queue', 'trigger', 61]]
        sent = json.loads(subprocess.run(['node', '-e', f"""const kept = {{}}, $getWorkflowStaticData = () => kept;
            process.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(([id, mode, minute]) => {{
              const item = {{ json: {{ workflow: {{ id }}, execution: {{ mode }} }} }}, $input = {{ first: () => item, all: () => [item] }}, Date = {{ now: () => 1e12 + minute * 6e4 }};
              return (() => {{ {code} }})().length; }})))""", json.dumps(runs)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(sent, [1, 0, 1, 1, 1])


if __name__ == '__main__':
    unittest.main()
