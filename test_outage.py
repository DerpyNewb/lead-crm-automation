"""The whole path from approval to the CRM, against a stand-in HubSpot that fails on demand."""

import copy
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest

from engine import Engine
from fake_hubspot import FakeHubSpot, make_server
from providers import LiveProvider, http_request

LEADS = json.loads((Path(__file__).parent / 'samples/leads.json').read_text())
ENV = {'HUBSPOT_ACCESS_TOKEN': 'fictional'}


class Provider(LiveProvider):
    def assess(self, lead):
        return copy.deepcopy(lead['assessment'])


class OutageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.hubspot = FakeHubSpot()
        self.engine = self.start(Provider(self.hubspot, ENV))

    def start(self, provider):
        return Engine(Path(self.temp.name) / 'state.sqlite', provider)

    def approve(self, lead):
        self.engine.ingest([lead])
        self.engine.review(lead['email'], 'approve', 'R', '101', 'Checked', True)

    def statuses(self):
        return [op['status'] for op in self.engine.snapshot()['operations']]

    def test_leads_wait_through_an_outage_and_arrive_once(self):
        self.hubspot.mode = 'down'
        for lead in LEADS:
            self.approve(lead)
        for _ in range(3):
            self.engine.dispatch()
        self.assertEqual((self.hubspot.contacts, self.hubspot.tasks), ({}, {}))
        self.assertEqual(self.statuses(), ['failed', 'pending', 'failed', 'pending'])
        self.hubspot.mode = 'up'
        self.engine.dispatch()
        self.engine.dispatch()
        self.assertEqual(self.statuses(), ['done'] * 4)
        self.assertEqual((len(self.hubspot.contacts), len(self.hubspot.tasks)), (2, 2))

    def test_a_contact_saved_without_a_reply_is_found_again_not_doubled(self):
        self.approve(LEADS[0])
        self.hubspot.mode = 'drop-contacts'
        self.engine.dispatch()
        self.assertEqual((len(self.hubspot.contacts), self.statuses()), (1, ['failed', 'pending']))
        self.engine.dispatch()
        self.assertEqual((len(self.hubspot.contacts), len(self.hubspot.tasks)), (1, 1))

    def test_a_task_saved_without_a_reply_waits_for_a_person(self):
        self.approve(LEADS[0])
        self.hubspot.mode = 'drop-tasks'
        self.engine.dispatch()
        self.engine.dispatch()
        self.assertEqual(self.statuses(), ['done', 'uncertain'])
        self.assertEqual(len(self.hubspot.tasks), 1)
        self.engine.reconcile(self.engine.snapshot()['operations'][1]['key'], remote_id='7001')
        self.engine.dispatch()
        self.assertEqual((self.statuses(), len(self.hubspot.tasks)), (['done', 'done'], 1))

    def test_the_same_run_works_over_http(self):
        server = make_server(self.hubspot)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f'http://127.0.0.1:{server.server_port}'
            self.engine = self.start(Provider(http_request, {**ENV, 'HUBSPOT_BASE_URL': base}))
            self.approve(LEADS[0])
            http_request('POST', base + '/_mode/down', {}, None)
            self.assertEqual(self.engine.dispatch()[0]['status'], 'failed')
            http_request('POST', base + '/_mode/up', {}, None)
            self.engine.dispatch()
            state = json.loads(http_request('GET', base + '/_state', {}, None)[1])
            self.assertEqual((len(state['contacts']), len(state['tasks'])), (1, 1))
            self.assertEqual(http_request('GET', base + '/crm/objects/2026-09/contacts', {}, None)[0], 401)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
