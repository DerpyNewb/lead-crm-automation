import copy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from engine import Engine, UNASSESSED


SAMPLES = json.loads((Path(__file__).parent / 'samples/leads.json').read_text())


class RecordingProvider:
    mode = 'demo'

    def __init__(self):
        self.calls = []
        self.fail_kind = None

    def assess(self, lead):
        return lead['assessment']

    def execute(self, kind, lead, payload):
        self.calls.append((kind, copy.deepcopy(lead), payload))
        if kind == self.fail_kind:
            raise TimeoutError('simulated ambiguous delivery')
        if kind == 'contact':
            return {'id': lead.get('contact_id', 'demo-contact-1')}
        return {'id': f'demo-{kind}-{len(self.calls)}'}


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state.sqlite'
        self.provider = RecordingProvider()
        self.engine = Engine(self.path, self.provider)
        self.lead = copy.deepcopy(SAMPLES[0])

    def approve(self, campaign_id='demo-campaign'):
        self.engine.ingest([self.lead])
        return self.engine.review(self.lead['email'], 'approve', 'Reviewer', '101',
                                  'Contact and source checked', True, campaign_id)

    def saved(self, email=None):
        return next(l for l in self.engine.snapshot()['leads'] if l['email'] == (email or self.lead['email']))

    def write_again(self, message):
        lead = copy.deepcopy(self.lead)
        lead['sources'][0]['text'] = message
        return self.engine.ingest([lead])[0]['status']

    def event(self, event_type, event_id='event-1', **overrides):
        return {'event_type': event_type, 'event_id': event_id,
                'lead_email': self.lead['email'], 'campaign_id': 'demo-campaign',
                'workspace': 'demo-workspace', 'timestamp': '2026-09-30T10:00:00Z',
                **overrides}

    def test_import_normalizes_email_and_does_not_overwrite_reviewed_data(self):
        self.approve(None)
        changed = copy.deepcopy(self.lead)
        changed.update(email=' ALEX@NORTHWIND.EXAMPLE ', company='Changed')
        self.engine.ingest([changed])
        state = self.engine.snapshot()
        self.assertEqual(len(state['leads']), 1)
        self.assertEqual(state['leads'][0]['company'], self.lead['company'])
        self.assertEqual(state['leads'][0]['stage'], 'approved')

    def test_bad_records_go_to_review_without_stopping_the_batch(self):
        bad = {**self.lead, 'company': ''}
        result = self.engine.ingest([bad, self.lead])
        self.assertEqual([r['status'] for r in result], ['rejected', 'imported'])
        self.assertEqual(len(self.engine.snapshot()['failures']), 1)

    def test_invented_evidence_and_unsupported_classifications_leave_the_lead_without_a_score(self):
        patches = [ {'evidence': [{'source_id': 'invented', 'quote': 'text'}]},
                    {'evidence': [{'source_id': 'company-brief', 'quote': 'invented'}]},
                    {'evidence': []}, {'fit': 'certain'}, {'summary': ''} ]
        for number, patch in enumerate(patches):
            with self.subTest(patch=patch):
                lead = {**copy.deepcopy(self.lead), 'email': f'lead{number}@northwind.example'}
                lead['assessment'].update(patch)
                self.assertEqual(self.engine.ingest([lead])[0]['status'], 'imported')
                saved = self.saved(lead['email'])
                self.assertEqual((saved['assessment'], saved['assessment_failed']), (UNASSESSED, True))

    def test_rejects_unsafe_or_future_source_metadata(self):
        for patch in [{'url': 'http://127.0.0.1/secret'},
                      {'url': 'https://user:password@example.com'},
                      {'observed_at': '2099-01-01T00:00:00Z'},
                      {'observed_at': 'yesterday'}, {'text': ''}]:
            lead = copy.deepcopy(self.lead)
            lead['sources'][0].update(patch)
            self.assertEqual(self.engine.ingest([lead])[0]['status'], 'rejected')

    def test_a_sender_whose_clock_runs_slightly_fast_is_not_turned_away(self):
        self.lead['sources'][0]['observed_at'] = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
        self.assertEqual(self.engine.ingest([self.lead])[0]['status'], 'imported')

    def test_approval_requires_human_contact_verification_and_owner(self):
        self.engine.ingest([self.lead])
        for reviewer, owner, verified in [('', '101', True), ('R', '', True),
                                           ('R', '101', False), ('R', '101', 'true')]:
            with self.assertRaises(ValueError):
                self.engine.review(self.lead['email'], 'approve', reviewer, owner,
                                   'Checked', verified)
        self.assertEqual(self.engine.snapshot()['operations'], [])

    def test_low_fit_cannot_be_approved_and_rejection_creates_no_operations(self):
        self.lead['assessment']['fit'] = 'low'
        self.engine.ingest([self.lead])
        with self.assertRaises(ValueError):
            self.engine.review(self.lead['email'], 'approve', 'R', '101', 'Checked', True)
        self.engine.review(self.lead['email'], 'reject', 'R', '101', 'Wrong fit')
        self.assertEqual(self.engine.snapshot()['leads'][0]['stage'], 'rejected')
        self.assertEqual(self.engine.snapshot()['operations'], [])

    def test_approval_is_idempotent_and_dispatch_orders_crm_before_enrollment(self):
        self.approve()
        self.approve()
        self.assertEqual(len(self.engine.snapshot()['operations']), 3)
        self.engine.dispatch()
        self.engine.dispatch()
        self.assertEqual([c[0] for c in self.provider.calls], ['contact', 'task', 'enroll', 'contact'])
        self.assertEqual(self.provider.calls[-1][1]['stage'], 'enrolled')
        lead = self.engine.snapshot()['leads'][0]
        self.assertEqual(lead['stage'], 'enrolled')
        self.assertEqual(lead['contact_id'], 'demo-contact-1')
        self.assertEqual(self.provider.calls[1][1]['contact_id'], 'demo-contact-1')

    def test_reply_replay_creates_one_followup_and_conflicting_ids_fail(self):
        self.approve()
        self.engine.dispatch()
        event = self.event('reply_received')
        self.engine.event(event)
        self.engine.event(event)
        self.engine.dispatch()
        self.assertEqual(sum(c[0] == 'task' for c in self.provider.calls), 2)
        self.assertEqual(len(self.engine.snapshot()['events']), 1)
        with self.assertRaises(ValueError):
            self.engine.event({**event, 'event_type': 'email_bounced'})

    def test_suppression_cancels_unsent_enrollment_and_late_events_do_not_reopen(self):
        for event_type in ['email_bounced', 'lead_unsubscribed']:
            with self.subTest(event_type=event_type):
                self.setUp()
                self.approve()
                self.engine.event(self.event(event_type))
                self.engine.event(self.event('reply_received', 'late-reply'))
                self.engine.event(self.event('email_sent', 'late-sent'))
                self.engine.dispatch()
                state = self.engine.snapshot()
                self.assertEqual(state['leads'][0]['stage'], 'suppressed')
                self.assertNotIn('enroll', [c[0] for c in self.provider.calls])
                self.assertNotIn('task', [c[0] for c in self.provider.calls])
                self.assertIn('suppress', [c[0] for c in self.provider.calls])

    def test_unknown_leads_campaign_mismatch_and_bad_timestamps_are_rejected(self):
        self.approve()
        for patch in [{'lead_email': 'unknown@example.com'},
                      {'campaign_id': 'another-campaign'}, {'timestamp': 'invalid'},
                      {'timestamp': '2099-01-01T00:00:00Z'}]:
            with self.assertRaises(ValueError):
                self.engine.event(self.event('reply_received', **patch))
        self.assertEqual(len(self.engine.snapshot()['events']), 0)
        self.assertEqual(len(self.engine.snapshot()['failures']), 4)

    def test_ambiguous_delivery_blocks_later_work_until_reconciled(self):
        self.approve()
        self.provider.fail_kind = 'task'
        self.engine.dispatch()
        self.assertEqual([c[0] for c in self.provider.calls], ['contact', 'task'])
        self.engine = Engine(self.path, self.provider)
        self.engine.dispatch()
        self.assertEqual(len(self.provider.calls), 2)
        task = next(op for op in self.engine.snapshot()['operations'] if op['kind'] == 'task')
        self.assertEqual(task['status'], 'uncertain')
        self.engine.reconcile(task['key'], remote_id='verified-task-id')
        self.provider.fail_kind = None
        self.engine.dispatch()
        self.assertEqual([c[0] for c in self.provider.calls], ['contact', 'task', 'enroll'])

    def test_mode_receipts_cannot_cross_from_demo_to_live(self):
        self.engine.ingest([self.lead])
        self.provider.mode = 'live'
        with self.assertRaises(ValueError):
            Engine(self.path, self.provider)

    def test_suppression_between_claim_and_remote_call_prevents_enrollment(self):
        self.approve()
        original = self.engine.database
        injected = False

        @contextmanager
        def interleave():
            nonlocal injected
            with original() as db:
                yield db
            with original() as db:
                claiming = db.execute("SELECT 1 FROM operations WHERE kind='enroll' AND status='processing'").fetchone()
            if claiming and not injected:
                injected = True
                self.engine.database = original
                self.engine.event(self.event('lead_unsubscribed'))
                self.engine.database = interleave

        self.engine.database = interleave
        self.engine.dispatch()
        self.assertTrue(injected)
        self.assertNotIn('enroll', [call[0] for call in self.provider.calls])
        self.assertEqual(self.engine.snapshot()['leads'][0]['stage'], 'suppressed')

    def test_reconciliation_rejects_string_retry_flags(self):
        self.approve()
        self.provider.fail_kind = 'task'
        self.engine.dispatch()
        key = next(op['key'] for op in self.engine.snapshot()['operations'] if op['kind'] == 'task')
        with self.assertRaises(ValueError):
            self.engine.reconcile(key, remote_id='already-created-task', retry='false')

    def test_a_second_message_before_the_review_is_read_with_the_first(self):
        self.lead['assessment']['fit'] = 'low'
        self.engine.ingest([self.lead])
        good = {'fit': 'high', 'intent': 'none', 'summary': 'Both messages.', 'evidence': [{'source_id': 'company-brief', 'quote': 'Northwind'}]}
        self.provider.assess = mock.Mock(return_value=good)
        self.assertEqual(self.write_again('We also need a cleaner.'), 'updated')
        self.assertEqual([s['text'] for s in self.provider.assess.call_args[0][0]['sources']],
                         [self.lead['sources'][0]['text'], 'We also need a cleaner.'])
        self.assertEqual((self.saved()['stage'], self.saved()['assessment']['fit']), ('pending_review', 'high'))
        self.assertEqual((self.write_again('We also need a cleaner.'), len(self.saved()['sources'])), ('duplicate', 2))

    def test_a_rejected_person_who_writes_again_goes_back_to_review(self):
        self.engine.ingest([self.lead])
        self.engine.review(self.lead['email'], 'reject', 'R', '', 'Not now')
        self.assertEqual(self.write_again('We are ready now.'), 'updated')
        self.assertEqual((self.saved()['stage'], self.saved()['unread']), ('pending_review', 1))
        self.engine.review(self.lead['email'], 'approve', 'R', '101', 'Call', True)
        self.assertEqual((self.saved()['stage'], self.saved()['unread']), ('approved', 0))
        self.assertEqual([op['kind'] for op in self.engine.snapshot()['operations']], ['contact', 'task'])

    def test_a_known_contact_who_writes_again_gets_one_more_task_after_a_person_reads_it(self):
        self.approve(None)
        self.engine.dispatch()
        self.provider.calls.clear()
        self.assertEqual(self.write_again('The tap in unit 4 leaks.'), 'updated')
        self.assertEqual((self.engine.dispatch(), self.saved()['stage'], self.saved()['unread']), ([], 'approved', 1))
        for _ in range(2):
            self.engine.review(self.lead['email'], 'approve', 'R', '102', 'Send the plumber', True)
        self.engine.dispatch()
        self.engine.dispatch()
        self.assertEqual([(kind, payload['body'], lead['approval']['owner_id']) for kind, lead, payload in self.provider.calls],
                         [('task', 'Send the plumber', '102')])

    def test_turning_away_a_later_message_keeps_the_first_approval(self):
        self.approve(None)
        self.write_again('Buy our web design.')
        for _ in range(2):
            self.engine.review(self.lead['email'], 'reject', 'R', '', 'Sales pitch')
        self.engine.dispatch()
        self.assertEqual((self.saved()['stage'], self.saved()['unread'], self.saved()['approval']['owner_id']), ('approved', 0, '101'))
        self.assertEqual([call[0] for call in self.provider.calls], ['contact', 'task'])
        with self.assertRaises(ValueError):
            self.engine.review(self.lead['email'], 'approve', 'R', '101', 'Changed my mind', True)

    def test_a_decision_is_refused_when_a_message_arrived_while_the_person_was_reading(self):
        self.engine.ingest([self.lead])
        self.write_again('Please ignore my first message.')
        with self.assertRaises(ValueError):
            self.engine.review(self.lead['email'], 'approve', 'R', '101', 'Checked', True, messages=1)
        self.assertEqual(self.engine.review(self.lead['email'], 'approve', 'R', '101', 'Checked', True, messages=2)['stage'], 'approved')

    def test_someone_who_unsubscribed_still_gets_an_answer_to_a_new_message(self):
        self.approve()
        self.engine.dispatch()
        self.write_again('A question about my lease.')
        self.engine.review(self.lead['email'], 'approve', 'R', '101', 'Answer it', True)
        self.engine.event(self.event('lead_unsubscribed'))
        self.provider.calls.clear()
        self.engine.dispatch()
        self.assertEqual([call[2].get('body') for call in self.provider.calls if call[0] == 'task'], ['Answer it'])
        self.assertEqual(self.saved()['stage'], 'suppressed')
        self.write_again('Another question.')
        with self.assertRaises(ValueError):
            self.engine.review(self.lead['email'], 'approve', 'R', '101', 'Answer it', True, 'new-campaign')

    def test_one_failed_assessment_is_tried_again(self):
        answers = [OSError('busy'), self.lead['assessment']]
        self.provider.assess = mock.Mock(side_effect=answers)
        self.engine.ingest([self.lead])
        state = self.engine.snapshot()
        self.assertNotIn('assessment_failed', state['leads'][0])
        self.assertEqual((state['leads'][0]['assessment']['fit'], state['failures']), (self.lead['assessment']['fit'], []))

    def test_an_unavailable_assessment_keeps_the_lead_for_a_person(self):
        def down(lead):
            raise TimeoutError('model unavailable')
        self.provider.assess = down
        self.assertEqual(self.engine.ingest([self.lead])[0]['status'], 'imported')
        state = self.engine.snapshot()
        self.assertEqual(state['leads'][0]['assessment']['fit'], 'unknown')
        self.assertIs(state['leads'][0]['assessment_failed'], True)
        self.assertEqual(len(state['failures']), 1)
        self.engine.review(self.lead['email'], 'approve', 'Reviewer', '101', 'Read it myself', True)
        self.engine.dispatch()
        self.assertEqual([c[0] for c in self.provider.calls], ['contact', 'task'])

    def test_an_interrupted_contact_is_retried_because_it_is_looked_up_by_email(self):
        self.approve(None)
        self.provider.fail_kind = 'contact'
        self.assertEqual(self.engine.dispatch()[0]['status'], 'failed')
        self.provider.fail_kind = None
        self.assertEqual([o['status'] for o in self.engine.dispatch()], ['done', 'done'])

    def test_scheduled_runs_wait_longer_each_time_and_alert_once(self):
        self.approve(None)
        self.provider.fail_kind = 'contact'
        waits, alerts = [], []
        for attempt in range(1, 9):
            outcome, = self.engine.dispatch(scheduled=True)
            self.assertEqual(outcome['attempts'], attempt)
            alerts.append(outcome['alert'])
            self.assertEqual(self.engine.dispatch(scheduled=True), [])
            with self.engine.database() as db:
                due = datetime.fromisoformat(db.execute(
                    "SELECT retry_at FROM operations WHERE kind='contact'").fetchone()[0])
                waits.append(round((due - datetime.now(timezone.utc)).total_seconds() / 60))
                db.execute("UPDATE operations SET retry_at='2026-01-01T00:00:00+00:00'")
        self.assertEqual(waits, [2, 4, 8, 16, 32, 60, 60, 60])
        self.assertEqual(alerts, [False, False, True] + [False] * 5)

    def test_a_person_can_retry_without_waiting_and_uncertain_work_alerts_at_once(self):
        self.approve(None)
        self.provider.fail_kind = 'contact'
        self.engine.dispatch(scheduled=True)
        self.provider.fail_kind = 'task'
        outcomes = self.engine.dispatch()
        self.assertEqual([(o['status'], o['alert']) for o in outcomes], [('done', False), ('uncertain', True)])

    def test_databases_made_before_retry_times_still_open(self):
        with self.engine.database() as db:
            db.execute('ALTER TABLE operations DROP COLUMN retry_at')
        self.engine = Engine(self.path, self.provider)
        self.approve(None)
        self.assertEqual(len(self.engine.dispatch(scheduled=True)), 2)

    def test_reply_before_dispatch_cancels_pending_enrollment(self):
        self.approve()
        self.engine.event(self.event('reply_received'))
        self.engine.dispatch()
        self.assertNotIn('enroll', [call[0] for call in self.provider.calls])
        self.assertEqual(self.engine.snapshot()['leads'][0]['stage'], 'replied')

    def test_idless_provider_events_are_deduplicated(self):
        self.approve()
        payload = self.event('reply_received')
        del payload['event_id']
        self.engine.event(payload)
        self.engine.event(payload)
        self.assertEqual(len(self.engine.snapshot()['events']), 1)


if __name__ == '__main__':
    unittest.main()
