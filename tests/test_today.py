"""The page «Heute» on invented data: three blocks, numbers equal to the linked pages."""
from pathlib import Path
import time
import unittest

from flask import url_for

from tests import test_goal_workflow as fixtures
from tests import test_return_review as return_fixtures
from tests.test_return_requests import Crash, RequestFixture, SENDER
from tests.test_sap_export_workflow import SapWorkflowTest
from tests.test_sap_overview import SapGroupsFixture
from tests.test_sap_rules import EMPLOYEES, changed, sap_row, stock_rows, workbook
from webapp.services import hr_views as views
from webapp.services import intake_views
from webapp.services import reminder_batches
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_requests as requests
from webapp.services import sap_overview
from webapp.services import sap_staging as sap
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
        from tests.test_reminder_batches import send_everything
        send_everything(self.db, self.cycle_id)  # reminded is only what was sent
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
        self.assertIn('Erinnerungen an 3 Führungskräfte, 15 Unterlagen</h3>',
                      self.client.get(self.href('ready', text)).get_data(as_text=True))
        html = self.today_page()
        self.assertIn('Nichts zu entscheiden.', html)
        self.assertIn('Alle 0 anzeigen', html)
        self.all_links_answer()

    def test_we_wait_only_for_parts_delivered_to_todays_manager(self):
        """Never sent, or sent only to a former manager: no waiting; «Heute» and the task list agree."""
        import json
        from tests.test_reminder_batches import send_everything
        def counts():
            waiting = self.lines('waiting')
            return ((waiting.get('parts', 0), waiting.get('parts_overdue', 0)),
                    (views.work(self.db, kind='Gesprächsteil', state='waiting')['total'],
                     views.work(self.db, kind='Gesprächsteil', state='waiting', due='overdue')['total']))
        self.assertEqual(counts(), ((0, 0), (0, 0)))
        part = self.db.execute("""SELECT id,case_id,document_kind FROM hr_resolved_obligations
            WHERE cycle_id=? AND document_kind='review' ORDER BY id LIMIT 1""", (self.cycle_id,)).fetchone()
        moment = '2019-12-01T10:00:00+00:00'
        with self.db:  # sent to someone who is not the manager responsible today
            package = self.db.execute('''INSERT INTO word_dispatch_packages(export_id,cycle_id,manager_pn,stored_path,sha256,
                source_fingerprint,manifest_json,created_at) VALUES (?,?,?,?,?,?,?,?)''',
                ('test-former', self.cycle_id, '999990', 'nicht-vorhanden.zip', '0' * 64, 'x',
                 json.dumps({'manager_pn': '999990', 'documents': [{'case_id': part['case_id'], 'kind': 'review'}]}), moment)).lastrowid
            self.db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,
                created_at,updated_at) VALUES (?,?,?,?,?,'sent_confirmed',?,?)''',
                (package, SENDER, 'former@example.invalid', 'Test', '', moment, moment))
        self.assertEqual(counts(), ((0, 0), (0, 0)))
        with self.db:  # a Word file that came back proves the receipt without a dispatch on record
            self.db.execute("""INSERT INTO hr_word_returns(sha256,original_filename,stored_path,parsed_json,
                obligation_id,created_at,assigned_at) VALUES ('0','Rueckblick.docx','nicht-vorhanden.docx','{}',?,?,?)""",
                            (part['id'], moment, moment))
        self.assertEqual(counts(), ((1, 1), (1, 1)))
        send_everything(self.db, self.cycle_id)
        self.assertEqual(counts(), ((15, 15), (15, 15)))
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2999-12-31'")
        self.assertEqual(counts(), ((15, 0), (15, 0)))

    def test_return_to_file_then_waiting_for_the_scan(self):
        from tests.test_reminder_batches import send_everything
        send_everything(self.db, self.cycle_id)  # we wait only for what was sent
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
        self.assertEqual(views.work(self.db, kind='SAP-Datei', state='open')['total'], 1)
        with self.db:
            self.db.execute("UPDATE dialog_cases SET overall_rating_code='C' WHERE case_id=?", (other,))
        self.assertEqual(export_closure_views.export_plan(self.db, self.cycle_id)['counts']['attention'], 0)
        self.assertNotIn(clarify, self.lines('decide'))
        self.assertEqual(views.work(self.db, kind='SAP-Datei', state='open')['total'], 0)


class MasterDataTest(TodayHelpers, SapGroupsFixture, unittest.TestCase):
    """The comparison page counts decisions; «Heute», the task list and the cycle page take its numbers."""

    def sap_tasks(self):
        return views.work(self.db, kind='Stammdaten', state='open')['rows']

    def work_page(self):
        return self.client.get('/arbeit', query_string={'kind': 'Stammdaten', 'state': 'open'}).get_data(as_text=True)

    def cycle_page(self):
        response = self.client.get('/durchlauf')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def assert_counts_like_the_page(self):
        counts = sap_overview.counts(self.db)
        shown = {g['code']: g['total'] for g in sap_overview.overview(self.db)['groups']}
        self.assertEqual({code: n for code, n in counts['groups'].items() if n}, shown)
        self.assertEqual(counts['decisions'], sap_overview.overview(self.db)['decisions'])
        return counts

    def test_nothing_to_decide_has_no_line_and_no_task(self):
        self.upload(stock_rows())
        counts = self.assert_counts_like_the_page()
        self.assertEqual((counts['decisions'], counts['no_manager'], counts['waiting']), (0, 0, None))
        decide = self.lines('decide')
        self.assertNotIn('sap_decisions', decide)
        self.assertNotIn('sap_waiting', decide)
        self.assertEqual(self.sap_tasks(), [])
        self.assertIn('Nichts zu entscheiden.', self.cycle_page())
        self.assertNotIn('ohne zuständige Führungskraft', self.cycle_page())

    def test_one_decision_in_the_singular(self):
        self.with_cycle()
        self.upload(stock_rows() + [sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Widersprechende OE'})])
        self.assertEqual(self.assert_counts_like_the_page()['groups']['conflict'], 1)
        self.assertEqual(self.lines('decide')['sap_decisions'], 1)
        self.assertEqual(self.href('decide', 'sap_decisions'), '/stammdaten/abgleich#zu-entscheiden')
        self.assertIn('<strong>1</strong> Entscheid im Stammdaten-Abgleich</a>', self.today_page())
        tasks = self.sap_tasks()
        self.assertEqual([(t['title'], t['context'], t['target'], t['record_id']) for t in tasks],
                         [(sap_overview.TITLES['conflict'], '1 Entscheid', 'sap_group', 'conflict')])
        self.assertIn('/stammdaten/abgleich#gruppe-conflict', self.work_page())
        self.assertIn('1 Entscheid offen</a>', self.cycle_page())
        self.all_links_answer()

    def test_several_decisions_one_task_per_group(self):
        self.with_cycle()
        rows = [row for row in stock_rows() if row['ID_NO_ZERO'] not in (EMPLOYEES[3], EMPLOYEES[5])]
        rows.append(sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Widersprechende OE'}))
        rows = changed(rows, EMPLOYEES[0], **{'Dir. Vorgesetzter (PN)': self.new_manager_for(EMPLOYEES[0])})
        self.upload(rows)
        counts = self.assert_counts_like_the_page()
        self.assertEqual({code: n for code, n in counts['groups'].items() if n},
                         {'conflict': 1, 'missing': 2, 'manager_change': 1})
        self.assertEqual(counts['decisions'], 4)
        self.assertEqual(self.lines('decide')['sap_decisions'], 4)
        self.assertIn('<strong>4</strong> Entscheide im Stammdaten-Abgleich</a>', self.today_page())
        self.assertNotIn('open:Stammdaten', self.lines('decide'))
        tasks = {t['record_id']: t for t in self.sap_tasks()}
        self.assertEqual({code: t['context'] for code, t in tasks.items()},
                         {'conflict': '1 Entscheid', 'missing': '2 Entscheide', 'manager_change': '1 Entscheid'})
        self.assertEqual(tasks['missing']['title'], 'Fehlen in der Datei')
        # The task list and «Heute» take the same numbers.
        self.assertEqual(views.task_counts(self.db)[('Stammdaten', 'open')]['count'], 3)
        self.assertEqual(sum(int(t['context'].split()[0]) for t in tasks.values()), self.lines('decide')['sap_decisions'])
        page = self.work_page()
        for code in tasks:
            self.assertIn(f'/stammdaten/abgleich#gruppe-{code}', page)
        self.assertIn('4 Entscheide offen</a>', self.cycle_page())
        self.all_links_answer()

    def test_people_without_manager_are_no_decision_but_named_on_the_cycle_page(self):
        self.with_cycle()
        for pn in EMPLOYEES[6:8]:
            self.close_parts(pn)
        rows = changed(stock_rows(), EMPLOYEES[6], **{'Dir. Vorgesetzter (PN)': '799999'})
        self.upload(changed(rows, EMPLOYEES[7], **{'Dir. Vorgesetzter (PN)': '799999'}))
        counts = self.assert_counts_like_the_page()
        self.assertEqual((counts['decisions'], counts['no_manager']), (0, 2))
        self.assertNotIn('sap_decisions', self.lines('decide'))
        self.assertNotIn('ohne zuständige Führungskraft', self.today_page())
        self.assertEqual(self.sap_tasks(), [])
        page = self.cycle_page()
        self.assertIn('Nichts zu entscheiden.', page)
        self.assertIn('2 aktive Personen ohne zuständige Führungskraft erhalten in einem neuen Durchlauf kein Gespräch.', page)
        self.assertIn('#gruppe-no_manager">Liste ansehen</a>', page)
        with self.db:
            self.db.execute('UPDATE employees SET active=0 WHERE pn=?', (EMPLOYEES[7],))
        self.assertIn('1 aktive Person ohne zuständige Führungskraft erhält in einem neuen Durchlauf kein Gespräch.',
                      self.cycle_page())

    def test_stopped_file_waits_for_the_confirmation(self):
        self.with_cycle()
        rows = [{key: value for key, value in row.items() if key != 'Plans. Bez.'}
                for row in changed(stock_rows(), EMPLOYEES[7], **{'OE Bez.': 'Neue OE'})]
        self.upload(rows)
        batch = self.latest_batch()
        self.assertEqual(self.result()['outcome'], 'stopped')
        counts = self.assert_counts_like_the_page()
        self.assertEqual((counts['waiting'], counts['decisions']), (batch['id'], 0))
        self.assertEqual(self.lines('decide')['sap_waiting'], 1)
        self.assertNotIn('sap_decisions', self.lines('decide'))
        self.assertIn('Stammdaten-Datei wartet auf deine Bestätigung', self.today_page())
        self.assertIn('Datei trotzdem übernehmen', self.client.get(self.href('decide', 'sap_waiting')).get_data(as_text=True))
        tasks = self.sap_tasks()
        self.assertEqual([(t['title'], t['target'], t['record_id']) for t in tasks],
                         [('Stammdaten-Datei wartet auf deine Bestätigung', 'sap', batch['id'])])
        self.assertIn(f"/stammdaten/abgleich?batch_id={batch['id']}", self.work_page())
        self.assertIn('Stammdaten-Datei wartet auf deine Bestätigung.', self.cycle_page())
        self.client.post(f"/stammdaten/abgleich/{batch['id']}/bestaetigen", data={'csrf_token': self.csrf})
        self.assertEqual(self.result()['outcome'], 'applied')
        self.assertIsNone(sap_overview.counts(self.db)['waiting'])
        self.assertNotIn('sap_waiting', self.lines('decide'))
        self.assertEqual(self.sap_tasks(), [])

    def test_stopped_file_replaced_by_a_newer_upload_waits_no_more(self):
        self.with_cycle()
        self.upload([{key: value for key, value in row.items() if key != 'Plans. Bez.'} for row in stock_rows()])
        self.upload(changed(stock_rows(), EMPLOYEES[7], **{'OE Bez.': 'Neue OE'}))
        self.assertIsNone(sap_overview.counts(self.db)['waiting'])

    def test_texts_have_no_sharp_s(self):
        root = Path(__file__).resolve().parents[1] / 'webapp'
        for path in (root / 'templates' / 'hr' / 'cycle_plan.html', root / 'services' / 'help_content.py',
                     root / 'services' / 'hr_views.py'):
            self.assertNotIn('ß', path.read_text(encoding='utf-8'))


class MasterDataVolumeTest(SapGroupsFixture, unittest.TestCase):
    """2'500 people with 170 open follow-ups, 60 missing and 20 without manager: ``counts`` stays fast."""
    PEOPLE = 2500
    LIMIT_SECONDS = 5  # generous: CI machines are slow

    def test_counts_volume(self):
        from webapp.services import cycles
        managers = [str(720000 + index) for index in range(100)]
        rows = [sap_row(pn, managers[0] if pn != managers[0] else managers[1]) for pn in managers]
        rows += [sap_row(str(730000 + index), managers[index % len(managers)]) for index in range(self.PEOPLE - len(managers))]
        path = self.root / 'volume-1.xlsx'
        path.write_bytes(workbook(rows))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        self.cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        self.db.commit()
        self.dispatch(self.cycle_id)  # a cycle with a dispatch: changes open follow-ups instead of following
        employees = [r for r in rows if r['ID_NO_ZERO'] not in managers]
        replaced = {}
        for index, row in enumerate(employees[:150]):
            if index % 2:
                replaced[row['ID_NO_ZERO']] = {**row, 'Dir. Vorgesetzter (PN)': managers[(managers.index(row['Dir. Vorgesetzter (PN)']) + 1) % 100]}
            else:
                replaced[row['ID_NO_ZERO']] = {**row, 'Austritt': '2099-12-31'}
        for row in employees[300:320]:  # also a manager change: they have open parts
            replaced[row['ID_NO_ZERO']] = {**row, 'Dir. Vorgesetzter (PN)': '799999'}
        gone = {r['ID_NO_ZERO'] for r in employees[150:210]}
        second = [replaced.get(r['ID_NO_ZERO'], r) for r in rows if r['ID_NO_ZERO'] not in gone]
        path = self.root / 'volume-2.xlsx'
        path.write_bytes(workbook(second))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        self.assertEqual(result.outcome, 'applied')
        started = time.perf_counter()
        counts = sap_overview.counts(self.db)
        counts_seconds = time.perf_counter() - started
        started = time.perf_counter()
        page = sap_overview.overview(self.db)
        page_seconds = time.perf_counter() - started
        started = time.perf_counter()
        blocks = today.overview(self.db)
        today_seconds = time.perf_counter() - started
        print(f'\nSAP counts {self.PEOPLE}: counts {counts_seconds:.3f}s, page groups {page_seconds:.2f}s, «Heute» {today_seconds:.2f}s')
        self.assertEqual({g['code']: g['total'] for g in page['groups']}, {code: n for code, n in counts['groups'].items() if n})
        self.assertEqual((counts['groups']['manager_change'], counts['groups']['other_changes'], counts['groups']['missing'],
                          counts['no_manager']), (95, 75, 60, 20))
        self.assertEqual(counts['decisions'], 230)
        decide = {item['key']: item['count'] for item in blocks['blocks'][0]['lines']}
        self.assertEqual(decide['sap_decisions'], 230)
        self.assertLess(counts_seconds, self.LIMIT_SECONDS)


if __name__ == '__main__':
    unittest.main()
