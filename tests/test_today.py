"""The page «Heute» on invented data: three blocks, numbers equal to the linked pages."""
from pathlib import Path
import unittest

from flask import url_for

from tests import test_goal_workflow as fixtures
from tests import test_return_review as return_fixtures
from tests.test_return_requests import Crash, RequestFixture, SENDER
from tests.test_sap_export_workflow import SapWorkflowTest
from webapp.services import hr_views as views
from webapp.services import intake_views
from webapp.services import reminder_batches
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_requests as requests
from webapp.services import today


class TodayHelpers:
    def blocks(self):
        return {block['key']: block for block in today.overview(self.db)['blocks']}

    def lines(self, key):
        """``{line key: count}`` of the lines shown in a block."""
        return {item['key']: item['count'] for item in self.blocks()[key]['lines']}

    def href(self, key, line):
        item = next(item for item in self.blocks()[key]['lines'] if item['key'] == line)
        with self.app.test_request_context():
            return url_for(item['endpoint'], **item['args'])

    def today_page(self):
        response = self.client.get('/start')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def all_links_answer(self):
        for block in self.blocks().values():
            for item in block['lines']:
                with self.subTest(line=item['key']):
                    self.assertEqual(self.client.get(self.href(block['key'], item['key'])).status_code, 200)


class IntakeTest(TodayHelpers, RequestFixture, unittest.TestCase):
    """Stage «Vorschlag»: exceptions decide, asked for again waits, unambiguous ones are ready."""

    def test_blocks_count_like_the_intake_page(self):
        requested = self.missing('first', '111113', '111116')
        self.start('send')
        self.assertEqual(requests.request_state(self.db)[requested]['status'], 'sent_confirmed')
        accepted = self.stage('review')
        self.missing('second', '111115', '111117')
        self.letter()
        decide, waiting, ready = self.lines('decide'), self.lines('waiting'), self.lines('ready')
        self.assertEqual(decide['exceptions'], 2)
        self.assertEqual(decide['request_new'], 1)
        self.assertNotIn('request_unclear', decide)
        self.assertNotIn('unevaluated', decide)
        self.assertEqual(waiting['requested'], 1)
        self.assertEqual(ready['accepted'], 1)
        self.assertNotIn('clarified', ready)
        # The same numbers on the intake page (same function ``return_overview``).
        data = overview.overview(self.db)
        self.assertEqual(data['tabs'][0], (overview.EXCEPTIONS, 'Alle Ausnahmen', 2))
        self.assertEqual((data['counts']['request'], data['counts']['requested'], data['counts']['accepted']), (1, 1, 1))
        self.assertIn('Alle Ausnahmen <span>2</span>', self.page(self.href('decide', 'exceptions')))
        self.assertIn('Nachgefordert <span>1</span>', self.page(self.href('waiting', 'requested')))
        self.assertIn('Eindeutig <span>1</span>', self.page(self.href('ready', 'accepted')))
        # The task list: exceptions to do, the requested one waits, the unambiguous one is no single task.
        self.assertEqual(views.work(self.db, kind='PDF-Prüfung', state='open')['total'], 2)
        waiting_rows = views.work(self.db, kind='PDF-Prüfung', state='waiting')['rows']
        self.assertEqual([row['record_id'] for row in waiting_rows], [requested])
        self.assertNotIn(accepted, [row['record_id'] for row in views.work(self.db, kind='PDF-Prüfung', state='all')['rows']])
        html = self.today_page()
        self.assertNotIn(f'/word-pdf-imports/{accepted}', html)
        self.assertNotIn(f'/word-pdf-imports/{requested}', html)
        self.all_links_answer()

    def test_unclear_request_and_unevaluated_intake_are_to_decide(self):
        first = self.missing('first', '111113', '111116')
        second = self.missing('second', '111115', '111117')
        self.outlook.failures[1] = Crash()
        batch_id = requests.start(self.db, mode='send', sender_email=SENDER)
        with self.assertRaises(Crash):
            requests.step(self.db, batch_id, adapter=self.outlook)
        decide = self.lines('decide')
        self.assertEqual(decide['exceptions'], 2)
        self.assertEqual(decide['request_unclear'], 1)
        self.assertEqual(decide['request_new'], 1)
        self.assertEqual(overview.overview(self.db)['counts']['request'], 2)
        self.assertEqual(sorted(str(self.state(i)) for i in (first, second)), ['None', 'processing'])
        # An intake without a current decision stays a task and has its own line.
        with self.db:
            self.db.execute('DELETE FROM hr_return_rule_outcomes WHERE import_id=?', (second,))
        decide = self.lines('decide')
        self.assertEqual(decide['unevaluated'], decisions.unevaluated_count(self.db))
        self.assertEqual(decide['unevaluated'], 1)
        self.assertEqual(views.work(self.db, kind='PDF-Prüfung', state='open')['total'], 2)

    def test_stage_off_keeps_every_open_intake_to_do(self):
        self.stage('review')
        self.missing('second', '111115', '111117')
        decisions.set_mode(self.db, 'off')
        decide, ready = self.lines('decide'), self.lines('ready')
        self.assertEqual(decide['pdf'], 2)
        self.assertEqual(intake_views.counts(self.db)['pdf'], 2)
        self.assertNotIn('exceptions', decide)
        self.assertNotIn('accepted', ready)
        self.assertNotIn('requested', self.lines('waiting'))
        self.assertEqual(views.work(self.db, kind='PDF-Prüfung', state='open')['total'], 2)
        self.assertEqual(views.work(self.db, kind='PDF-Prüfung', state='waiting')['total'], 0)
        self.all_links_answer()

    def test_without_return_rules_every_open_intake_is_to_do(self):
        self.stage('review')
        with self.db:
            self.db.executescript('''DROP TABLE hr_return_rule_runs; DROP TABLE hr_return_rule_settings;
                DROP TABLE hr_return_rule_outcomes;''')
        self.assertEqual(self.lines('decide')['pdf'], 1)
        self.assertEqual(views.work(self.db, kind='PDF-Prüfung', state='open')['total'], 1)
        self.today_page()

    def test_page_answers_and_has_no_sharp_s(self):
        self.stage('review')
        self.letter()
        html = self.today_page()
        for title in ('Zu entscheiden', 'Wir warten auf Führungskräfte', 'Bereit'):
            self.assertIn(title, html)
        self.assertNotIn('ß', html)
        root = Path(__file__).resolve().parents[1] / 'webapp'
        for path in (root / 'templates' / 'hr' / 'start.html', root / 'services' / 'today.py'):
            self.assertNotIn('ß', path.read_text(encoding='utf-8'))


class PartTest(TodayHelpers, unittest.TestCase):
    """Synthetic cycle with 15 open parts past their due date and three managers."""
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown
    imported = return_fixtures.ReturnReviewTest.imported
    current = return_fixtures.ReturnReviewTest.current
    publish = return_fixtures.ReturnReviewTest.publish

    def test_parts_wait_and_overdue_managers_can_be_reminded(self):
        waiting, ready = self.lines('waiting'), self.lines('ready')
        parts = views.work(self.db, kind='Gesprächsteil', state='waiting')['total']
        overdue = views.work(self.db, kind='Gesprächsteil', state='waiting', due='overdue')['total']
        self.assertEqual((parts, overdue), (15, 15))
        self.assertEqual(waiting['parts'], parts)
        self.assertEqual(waiting['parts_overdue'], overdue)
        self.assertEqual(views.work(self.db, kind='Gesprächsteil', state='open')['total'], 0)
        self.assertIn('15 Treffer', self.client.get(self.href('waiting', 'parts_overdue')).get_data(as_text=True))
        # The page «Erinnern» of the cycle: the same managers as its plan.
        text = f'reminders:{self.cycle_id}'
        plan = reminder_batches.plan(self.db, self.cycle_id)
        self.assertEqual((ready[text], plan['messages'], plan['documents']), (3, 3, 15))
        self.assertIn('<strong>3 Führungskräfte, 15 Unterlagen</strong>',
                      self.client.get(self.href('ready', text)).get_data(as_text=True))
        html = self.today_page()
        self.assertIn('Nichts zu entscheiden.', html)
        self.assertIn('Alle 0 anzeigen', html)
        self.all_links_answer()

    def test_return_to_file_then_waiting_for_the_scan(self):
        doc, _ = self.imported()
        text = 'open:Rücklauf'
        self.assertEqual(self.lines('decide')[text], 1)
        self.assertEqual(views.work(self.db, kind='Rücklauf', state='open')['total'], 1)
        self.assertIn('1 Treffer', self.client.get(self.href('decide', text)).get_data(as_text=True))
        self.assertIn('Rücklauf: Ablage im Personaldossier oder Nachweis klären', self.today_page())
        self.assertIn(f'/arbeit/ruecklaeufe/{doc}', self.today_page())
        self.assertEqual(self.lines('waiting')['parts'], 14)
        self.publish(doc)
        self.assertNotIn(text, self.lines('decide'))
        self.assertEqual(self.lines('waiting')['scan'], 1)
        self.assertEqual(views.work(self.db, kind='Rücklauf', state='waiting')['total'], 1)
        self.assertIn('<strong>1</strong> Dokument mit Vermerk «Scan erforderlich»', self.today_page())
        self.assertNotIn(f'/arbeit/ruecklaeufe/{doc}', self.today_page())

    def test_waiting_goals(self):
        source = fixtures.GoalWorkflowTest.stage(self)
        fixtures.GoalWorkflowTest.confirm(self, source, status='waiting')
        self.assertEqual(self.lines('waiting')['goals'], 1)
        self.assertEqual(views.work(self.db, kind='Ziele', state='waiting')['total'], 1)

    def test_empty_blocks_say_so(self):
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='complete'")
        blocks = self.blocks()
        self.assertEqual([blocks[key]['lines'] for key in ('decide', 'waiting', 'ready')], [[], [], []])
        html = self.today_page()
        for sentence in today.EMPTY.values():
            self.assertIn(sentence, html)


class SapTest(TodayHelpers, unittest.TestCase):
    setUp = SapWorkflowTest.setUp
    tearDown = SapWorkflowTest.tearDown
    document = SapWorkflowTest.document

    def test_sap_ready_and_to_clarify_match_the_export_page(self):
        from webapp.services import export_closure_views
        self.document()
        other = self.db.execute("SELECT case_id FROM dialog_cases WHERE case_id<>? AND employee_pn<>? LIMIT 1",
                                (self.case_id, '111113')).fetchone()[0]
        self.document(other, rating='')
        counts = export_closure_views.export_plan(self.db, self.cycle_id)['counts']
        self.assertEqual((counts['ready'], counts['attention']), (1, 1))
        clarify = f'sap_attention:{self.cycle_id}'
        ready = f'sap_ready:{self.cycle_id}'
        self.assertEqual(self.lines('decide')[clarify], counts['attention'])
        self.assertEqual(self.lines('ready')[ready], counts['ready'])
        self.assertIn('Zuerst klären (1)', self.client.get(self.href('decide', clarify)).get_data(as_text=True))
        self.assertIn('<strong>1 Rückblick kommt in die Datei</strong>', self.client.get(self.href('ready', ready)).get_data(as_text=True))
        # Only the cycle with something to clarify is a single task.
        self.assertEqual(views.work(self.db, kind='SAP-Export', state='open')['total'], 1)
        with self.db:
            self.db.execute("UPDATE dialog_cases SET overall_rating_code='C' WHERE case_id=?", (other,))
        self.assertEqual(export_closure_views.export_plan(self.db, self.cycle_id)['counts']['attention'], 0)
        self.assertNotIn(clarify, self.lines('decide'))
        self.assertEqual(views.work(self.db, kind='SAP-Export', state='open')['total'], 0)


if __name__ == '__main__':
    unittest.main()
