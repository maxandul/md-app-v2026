"""Single corrections and repeated deliveries set a new deadline like a dispatch run.

Invented data only; Outlook is a stand-in. ``deadlines._today`` is a fixed day of the test.
"""
from datetime import date, timedelta
import json
import re
import unittest
from unittest.mock import patch

from tests import dispatch_packages, test_case_requirements, test_goal_workflow as fixtures, test_probation_requests
from tests.test_word_dispatch import FakeOutlook
from webapp.services import deadlines, person_corrections as corrections, person_history, redeliveries, reminder_batches
from webapp.services import part_responsibilities as parts, saved_redeliveries, word_dispatch

DATE = re.compile(r'\d\d\.\d\d\.\d{4}')
SENDER = 'hr@example.invalid'


class DayFixture:
    """A fixed day, the deadlines of the parts and their changes."""

    def fix_day(self):
        self.day = date.today()
        patcher = patch.object(deadlines, '_today', side_effect=lambda: self.day)
        patcher.start()
        self.addCleanup(patcher.stop)

    def iso(self, days):
        return (self.day + timedelta(days=days)).isoformat()

    def label(self, days):
        return (self.day + timedelta(days=days)).strftime('%d.%m.%Y')

    def due(self, days, obligation_id=None):
        value = '' if days is None else self.iso(days)
        with self.db:
            if obligation_id is None:
                self.db.execute('UPDATE cycles SET review_due_date=?,outlook_due_date=?', (value, value))
            self.db.execute('UPDATE document_obligations SET due_date=? WHERE ? IS NULL OR id=?',
                            (value, obligation_id, obligation_id))

    def part_id(self, kind, case_id=None):
        return parts.resolve(self.db, case_id or self.case_id, kind)['obligation_id']

    def due_date(self, kind, case_id=None):
        return parts.resolve(self.db, case_id or self.case_id, kind)['due_date']

    def changes(self):
        return [tuple(row) for row in self.db.execute('''SELECT obligation_id,document_kind,old_due_date,new_due_date,reason
            FROM deadline_changes ORDER BY id''')]

    def change(self, kind, old, new):
        return (self.part_id(kind), kind, '' if old is None else self.iso(old), self.iso(new), deadlines.DISPATCH_REASON)


class RuleTest(DayFixture, unittest.TestCase):
    def test_deadline_that_holds(self):
        self.fix_day()
        for due, chosen, expected in ((-1, '', 14), (13, '', 14), (14, '', 14), (15, '', 15), (-1, 5, 5), (10, 5, 10),
                                      (10, 20, 20), (30, 20, 30)):
            with self.subTest(due=due, chosen=chosen):
                self.assertEqual(deadlines.for_dispatch(self.iso(due), chosen and self.iso(chosen)), self.iso(expected))
        self.assertEqual(deadlines.for_dispatch(''), self.iso(14))


class CorrectionTest(DayFixture, unittest.TestCase):
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def setUp(self):
        fixtures.GoalWorkflowTest.setUp(self)
        self.fix_day()
        self.due(60)

    def prepare(self, kinds=('review', 'outlook')):
        ids, errors = corrections.prepare_groups(
            self.db, case=corrections.person(self.db, self.case_id, self.cycle_id), kinds=list(kinds),
            template_paths=self.paths, output_dir=self.root / 'corrections')
        self.assertEqual((len(ids), errors), (1, []))
        return ids[0]

    def row(self, correction):
        return self.db.execute('SELECT * FROM word_person_corrections WHERE id=?', (correction,)).fetchone()

    def draft(self, correction, body=None, fail=False):
        outlook, row = FakeOutlook(fail=fail), self.row(correction)
        corrections.act(self.db, correction_id=correction, action='draft', template_paths=self.paths, sender_email=SENDER,
                        subject=row['subject'], body=row['body_text'] if body is None else body, checked=True,
                        adapter=outlook)
        return outlook.calls[0]['body_html']

    def settle(self, correction, action):
        corrections.act(self.db, correction_id=correction, action=action, template_paths=self.paths, sender_email=SENDER,
                        checked=True)

    def test_only_the_part_concerned_gets_a_deadline_and_the_mail_names_both(self):
        self.due(3, self.part_id('review'))
        body = self.draft(self.prepare())
        self.assertEqual((self.due_date('review'), self.due_date('outlook')), (self.iso(14), self.iso(60)))
        self.assertEqual(self.changes(), [self.change('review', 3, 14)])
        self.assertIn(f'<p>Frist für die Rücksendung: Rückblick bis {self.label(14)}, Ausblick bis {self.label(60)}.</p>'
                      '<p>Freundliche Grüsse', body)
        self.assertNotIn(self.label(3), body)
        texts = [row['text'] for row in person_history.entries(self.db, '111113')['rows']]
        self.assertIn(f'Frist für den Rückblick 2025 von {self.label(3)} auf {self.label(14)} geändert (beim Versand).', texts)

    def test_preparing_and_looking_write_nothing_and_the_page_shows_the_sentence(self):
        self.due(-30)
        correction = self.prepare()
        page = self.client.get(f'/cycles/{self.cycle_id}/cases/{self.case_id}/word-correction').text
        sentence = f'Frist für die Rücksendung: Rückblick bis {self.label(14)}, Ausblick bis {self.label(14)}.'
        self.assertIn(f'Vor dem Gruss ergänzt die App: «{sentence}»', page)
        self.assertEqual((self.changes(), self.due_date('review')), ([], self.iso(-30)))
        # Handed over days later: the date of that day, in the mail and in the database.
        self.day += timedelta(days=5)
        self.assertIn(f'Rückblick bis {self.label(14)}, Ausblick bis {self.label(14)}.', self.draft(correction))
        self.assertEqual(self.changes(), [self.change('review', -35, 14), self.change('outlook', -35, 14)])
        self.assertIn(self.label(14), self.row(correction)['body_text'])

    def test_discarded_draft_and_a_new_one_record_the_deadline_once(self):
        self.due(None)
        first = self.prepare(['outlook'])
        self.draft(first)
        self.settle(first, 'cancelled')
        self.draft(self.prepare(['outlook']))
        self.assertEqual(self.changes(), [self.change('outlook', None, 14)])

    def test_failed_handover_keeps_mail_text_and_deadline_together(self):
        self.due(-1)
        correction = self.prepare(['review'])
        with self.assertRaises(ValueError):
            self.draft(correction, fail=True)
        self.assertEqual(self.row(correction)['status'], 'failed')
        self.assertIn(f'Rückblick bis {self.label(14)}.', self.row(correction)['body_text'])
        self.assertEqual(self.changes(), [self.change('review', -1, 14)])

    def test_refused_handover_writes_nothing(self):
        self.due(-1)
        correction = self.prepare(['review'])
        with self.assertRaisesRegex(ValueError, 'Betreff und Nachricht'):
            self.draft(correction, body=' ')
        self.assertEqual((self.changes(), self.row(correction)['status']), ([], 'prepared'))

    def test_edited_text_keeps_the_sentence(self):
        self.due(-1)
        body = self.draft(self.prepare(['review']), body='Hallo\r\n\r\nKurzer Text ohne Schluss.')
        self.assertTrue(body.endswith(f'<p>Frist für die Rücksendung: Rückblick bis {self.label(14)}.</p>'))

    def test_reminded_only_after_the_new_deadline(self):
        self.due(-30)
        correction = self.prepare(['outlook'])
        self.draft(correction)
        self.settle(correction, 'sent_confirmed')

        def reminded(days):
            value = reminder_batches.plan(self.db, self.cycle_id, today=self.day + timedelta(days=days))
            return {p['obligation_id'] for group in value['groups'] for p in group['parts']}
        part = self.part_id('outlook')
        self.assertEqual([part in reminded(days) for days in (0, 14, 15)], [False, False, True])

    def test_repeated_correction_names_the_deadline_of_today(self):
        first = self.prepare()
        self.draft(first)
        self.settle(first, 'sent_confirmed')
        self.assertEqual(self.changes(), [])
        self.due(-2)
        options = dict(template_paths=self.paths, dispatch_dir=self.root / 'dispatches')
        plan = saved_redeliveries.source(self.db, 'person', first, self.paths, dispatch_dir=self.root / 'dispatches')
        again = saved_redeliveries.prepare(self.db, 'person', first, output_dir=self.root / 'again', request_key='k',
                                           expected=plan['fingerprint'], reason='Auf Anfrage', **options)['id']
        self.assertEqual(self.changes(), [])
        body = self.draft(again)
        self.assertEqual(DATE.findall(body), [self.label(14)] * 2)
        self.assertEqual(len(self.changes()), 2)


class RestOfYearTest(DayFixture, unittest.TestCase):
    source = test_case_requirements.CaseRequirementsTest
    tearDown = source.tearDown
    stage = source.stage
    probation = source.probation
    probation_proposal = source.probation_proposal
    probation_decision = source.probation_decision

    def setUp(self):
        self.source.setUp(self)
        self.fix_day()

    def test_rest_of_year_mail_names_the_new_deadline_also_when_it_was_empty(self):
        target = self.probation_decision(self.probation())
        cycle = parts.resolve(self.db, target, 'outlook')['cycle_id']
        for old in (-40, None):
            with self.subTest(old=old):
                self.due(old, self.part_id('outlook', target))
                correction = corrections.prepare(
                    self.db, case=corrections.person(self.db, target, cycle), kinds=['outlook'],
                    template_paths=self.paths, output_dir=self.root / 'outputs')
                row = self.db.execute('SELECT * FROM word_person_corrections WHERE id=?', (correction,)).fetchone()
                self.assertIn('Ausblick fürs Restjahr', row['subject'])
                outlook = FakeOutlook()
                args = dict(correction_id=correction, template_paths=self.paths, sender_email=SENDER)
                corrections.act(self.db, action='draft', subject=row['subject'], body=row['body_text'], adapter=outlook, **args)
                corrections.act(self.db, action='cancelled', checked=True, **args)
                # The period and the deadline, nothing else.
                self.assertEqual(DATE.findall(outlook.calls[0]['body_html']), ['01.04.2025', '31.12.2025', self.label(14)])
                self.assertEqual(self.due_date('outlook', target), self.iso(14))


class RedeliveryTest(DayFixture, unittest.TestCase):
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def setUp(self):
        fixtures.GoalWorkflowTest.setUp(self)
        self.fix_day()
        self.due(60)
        _batch, ids = dispatch_packages.prepare(self.db, self.cycle_id, manager_pns=['111116'], template_paths=self.paths,
                                                output_dir=self.root / 'initial')
        self.source = ids[0]
        self.hand_over(self.source, delivery_mode='send')
        self.assertEqual(self.changes(), [])

    def hand_over(self, package, outlook=None, **values):
        outlook = outlook or FakeOutlook()
        word_dispatch.dispatch_word_packages(self.db, cycle_id=self.cycle_id, package_ids=[package],
                                             template_paths=self.paths, sender_email=SENDER, adapter=outlook, **values)
        return outlook.calls[0]['body_html']

    def repeat(self, case_id='', key='request'):
        plan = redeliveries.source(self.db, self.source, self.paths, case_id=case_id)
        return redeliveries.prepare(self.db, self.source, case_id=case_id, expected_fingerprint=plan['fingerprint'],
                                    request_key=key, reason='Auf Anfrage', template_paths=self.paths,
                                    output_dir=self.root / 'again')['id']

    def preview(self, package, **text):
        response = self.client.post(f'/versand/pakete/{package}/vorschau', data={'csrf_token': self.csrf, **text})
        self.assertEqual(response.status_code, 200)
        return response.json['body_html']

    def test_preview_equals_the_mail_and_writes_nothing(self):
        self.app.config['HR_MAILBOX_EMAIL'] = SENDER
        self.due(-30)
        self.due(40, self.part_id('review'))
        package = self.repeat()
        page = self.client.get(f'/versand/pakete/{package}').text
        body = re.search(r'<textarea name="body_template"[^>]*>(.*?)</textarea>', page, re.S)[1]
        for text in ({'subject_template': 'Erneut', 'body_template': body},
                     {'subject_template': 'Erneut', 'body_template': 'Bis {review_due} und {outlook_due}.'}):
            with self.subTest(text=text):
                preview = self.preview(package, **text)
                self.assertEqual(self.changes(), [])
                self.assertIn(f'· Frist {self.label(40)}', preview)
                self.assertIn(f'· Frist {self.label(14)}', preview)
                self.assertNotIn(self.label(-30), preview)
        self.assertEqual(self.hand_over(package, **text), preview)
        documents = len(json.loads(self.db.execute('SELECT manifest_json FROM word_dispatch_packages WHERE id=?',
                                                   (package,)).fetchone()[0])['documents'])
        self.assertEqual(preview.count('· Frist '), documents)
        # One part stays, the others of this mail change, parts of other managers do not.
        self.assertEqual(len(self.changes()), documents - 1)
        self.assertEqual({row[2:4] for row in self.changes()}, {(self.iso(-30), self.iso(14))})
        self.assertEqual(self.due_date('review'), self.iso(40))

    def test_failed_attempt_can_be_repeated_and_records_once(self):
        self.due(-30)
        package = self.repeat()
        self.hand_over(package, FakeOutlook(fail=True))
        expected = self.changes()
        self.assertTrue(expected)
        self.assertIn(f'· Frist {self.label(14)}', self.hand_over(package, retry_confirmed=True, body_template='Erneut'))
        self.assertEqual(self.changes(), expected)
        word_dispatch.confirm_word_draft_sent(self.db, package)
        # The new deadlines are no changed basis: the documents can go out once more.
        self.source = package
        self.assertTrue(self.repeat(key='second'))

    def test_deadline_changed_by_hr_after_the_dispatch_is_named(self):
        with self.db:
            self.db.execute('UPDATE document_obligations SET due_date=? WHERE id=?', (self.iso(90), self.part_id('review')))
        body = self.hand_over(self.repeat(), body_template='Erneut')
        self.assertIn(f'· Frist {self.label(90)}', body)
        self.assertEqual(self.changes(), [])

    def test_changed_name_still_blocks(self):
        def rename(name):
            with self.db:
                self.db.execute("UPDATE employees SET first_name=? WHERE pn='111113'", (name,))
        rename('Anders')
        for case_id in ('', self.case_id):
            with self.subTest(case_id=bool(case_id)), self.assertRaisesRegex(ValueError, 'Grundlagen'):
                redeliveries.source(self.db, self.source, self.paths, case_id=case_id)
        rename('Rufname3')
        package = self.repeat()
        rename('Anders')
        with self.assertRaisesRegex(ValueError, 'Grundlagen'):
            self.hand_over(package)

    def test_documents_of_one_person_and_their_repetition(self):
        self.due(-30)
        correction = self.repeat(self.case_id)
        args = dict(template_paths=self.paths, sender_email=SENDER, checked=True)
        outlook = FakeOutlook()

        def send(item):
            row = self.db.execute('SELECT * FROM word_person_corrections WHERE id=?', (item,)).fetchone()
            corrections.act(self.db, correction_id=item, action='draft', subject=row['subject'], body=row['body_text'],
                            adapter=outlook, **args)
            self.assertIn(f'Rückblick bis {self.label(14)}, Ausblick bis {self.label(14)}.', outlook.calls[-1]['body_html'])
        send(correction)
        self.assertEqual(sorted(self.changes()), sorted([self.change('review', -30, 14), self.change('outlook', -30, 14)]))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM deadline_changes').fetchone()[0], 2)


class ProbationRequestTest(DayFixture, unittest.TestCase):
    source = test_probation_requests.ProbationRequestsTest
    tearDown = source.tearDown
    values, plan, apply = source.values, source.plan, source.apply
    record, output, send = source.record, source.output, source.send

    def setUp(self):
        self.source.setUp(self)
        self.fix_day()

    def test_probation_request_keeps_its_deadlines_also_when_repeated(self):
        request = self.apply()
        self.send(request)
        source = self.record(request)['package_id']
        word_dispatch.confirm_word_draft_sent(self.db, source)
        before = [tuple(row) for row in self.db.execute('SELECT id,due_date FROM document_obligations ORDER BY id')]
        plan = redeliveries.source(self.db, source, self.paths)
        again = redeliveries.prepare(self.db, source, expected_fingerprint=plan['fingerprint'], request_key='k',
                                     reason='Auf Anfrage', template_paths=self.paths, output_dir=self.root / 'again')['id']
        outlook = FakeOutlook()
        word_dispatch.dispatch_word_packages(
            self.db, cycle_id=plan['cycle_id'], package_ids=[again], template_paths=self.paths, sender_email=SENDER,
            subject_template='Erneut', body_template='Nochmals unverändert.', adapter=outlook)
        self.assertNotIn('Frist', outlook.calls[0]['body_html'])
        self.assertEqual(self.changes(), [])
        self.assertEqual([tuple(row) for row in self.db.execute('SELECT id,due_date FROM document_obligations ORDER BY id')],
                         before)
