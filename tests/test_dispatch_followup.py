"""After the first dispatch: what is to be sent later shows by itself; reminded is only what was sent.

Invented data only (synthetic SAP sample, generated Word templates). Outlook is
replaced by a stand-in; no COM is used and no mail leaves the test.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch
import uuid

from flask import url_for

from tests.test_cycle_follow import FollowFixture
from tests.test_dispatch_runs import RunFixture
from tests.test_return_requests import Crash
from tests.test_sap_rules import MANAGERS, sap_row, stock_rows, workbook
from webapp.services import cycle_additions as additions
from webapp.services import cycle_follow, dispatch_runs as runs, dispatch_summary, hr_views as views
from webapp.services import part_responsibilities as parts, reminder_batches, today

NEW = ('719001', '719002')
REMINDERS = '/arbeit/erinnern'


def lines(db):
    """``{line key: line}`` of every block of «Heute»."""
    return {item['key']: item for block in today.overview(db)['blocks'] for item in block['lines']}


@contextmanager
def proposed_only():
    """Master data written as before the app took up clear new people by itself (``take_up_by_app``):
    they stay proposed on the cycle page, as people proposed before that change."""
    with patch('webapp.services.cycle_additions.take_up_by_app', return_value=[]):
        yield


class AdditionFixture(FollowFixture):
    """The SAP sample with a cycle; new people come with a later upload.

    ``newcomers`` leaves them proposed (``proposed_only``): these tests cover the proposal
    and its buttons; the take-up by the app is covered in ``tests/test_weniger_stammdaten.py``.
    """

    def newcomers(self, *pns, manager=MANAGERS[1]):
        with proposed_only():
            self.upload(stock_rows() + [sap_row(pn, manager) for pn in pns])

    def proposed(self):
        return sorted((item.person_number, item.assignment) for item in additions.proposal(self.db, self.cycle_id))

    def cycle_page(self):
        response = self.client.get(f'/durchlauf?cycle_id={self.cycle_id}')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def decide(self, action, *pns):
        keys = [f'{pn}|1' for pn in pns]
        return self.client.post(f'/durchlauf/{self.cycle_id}/neue-personen', follow_redirects=True,
                                data={'csrf_token': self.csrf, 'action': action, 'person': keys}).get_data(as_text=True)

    def ready_parts(self):
        """``(person, kind)`` the page «Versand» would send now."""
        return {(part['employee_pn'], part['kind']) for group in runs.plan(self.db, self.cycle_id)['groups']
                for part in group['parts']}


class AdditionTest(AdditionFixture, unittest.TestCase):
    def test_untouched_cycle_follows_by_itself_and_proposes_nobody(self):
        self.with_cycle(sent=False)
        self.newcomers(NEW[0])
        self.assertEqual(len(self.active_cases(NEW[0])), 1)
        self.assertEqual(self.proposed(), [])
        self.assertFalse(dispatch_summary.summary(self.db)['after_first'])
        self.assertNotIn('cycle_additions', lines(self.db))
        self.assertNotIn('neue-personen', self.cycle_page())

    def test_after_the_first_dispatch_new_people_are_proposed_not_added(self):
        self.with_cycle()
        self.newcomers(*NEW)
        self.assertEqual([self.active_cases(pn) for pn in NEW], [[], []])
        self.assertEqual(self.proposed(), [(NEW[0], '1'), (NEW[1], '1')])
        page = self.cycle_page()
        self.assertIn('id="neue-personen"', page)
        self.assertIn('Neue Personen: 2', page)
        self.assertIn('Namen ansehen', page)
        self.assertIn('Vorname01 Test001', page)
        self.assertIn('Alle 2 in den Durchlauf aufnehmen', page)
        self.assertIn('Nicht aufnehmen', page)
        # Only people without a conversation: everybody else of the stock has one.
        planned = {(r['employee_pn'], r['employment_assignment']) for r in self.db.execute(
            'SELECT employee_pn,employment_assignment FROM dialog_cases WHERE cycle_id=? AND active=1', (self.cycle_id,))}
        self.assertFalse(set(self.proposed()) & planned)

    def test_take_up_creates_the_conversations_and_their_documents_are_ready(self):
        self.with_cycle()
        self.newcomers(*NEW)
        self.assertFalse({pn for pn, _kind in self.ready_parts()} & set(NEW))
        html = self.decide('add', *NEW)
        self.assertIn('2 Personen in den Durchlauf aufgenommen.', html)
        for pn in NEW:
            cases = self.active_cases(pn)
            self.assertEqual([(c['manager_pn'], c['suggested_scope']) for c in cases], [(MANAGERS[1], 'full')])
            self.assertEqual(self.open_parts(pn), {'review': (MANAGERS[1], 'open'), 'outlook': (MANAGERS[1], 'open')})
        self.assertLessEqual({(pn, kind) for pn in NEW for kind in ('review', 'outlook')}, self.ready_parts())
        self.assertEqual(self.proposed(), [])
        self.assertNotIn('neue-personen', self.cycle_page())
        stored = {(r['person_number'], r['decision']) for r in self.db.execute('SELECT * FROM hr_cycle_additions')}
        self.assertEqual(stored, {(NEW[0], 'added'), (NEW[1], 'added')})
        audit = json.dumps([r[0] for r in self.db.execute(
            "SELECT details_json FROM audit_log WHERE action LIKE 'cycle_addition%'")])
        self.assertNotIn(NEW[0], audit)
        self.assertNotIn('Vorname', audit)
        # The cycle still does not follow by itself; nothing else of it changed.
        self.assertFalse(cycle_follow.follows(self.db, self.cycle_id))

    def test_entry_after_the_review_year_gets_the_outlook_only_and_nothing_is_held(self):
        # No day of the employment lies in the review year (2025): a review could never be created.
        self.with_cycle()
        late = sap_row(NEW[0], MANAGERS[1], Eintritt='2026-01-05', **{'Ende Probezeit': '2026-04-05'})
        with proposed_only():
            self.upload(stock_rows() + [late])
        self.decide('add', NEW[0])
        cases = self.active_cases(NEW[0])
        self.assertEqual([(c['manager_pn'], c['suggested_scope']) for c in cases], [(MANAGERS[1], 'outlook_only')])
        self.assertIn('Eintritt am 05.01.2026, nach dem Rückblickjahr 2025', cases[0]['suggestion_reason'])
        self.assertEqual(self.open_parts(NEW[0]), {'outlook': (MANAGERS[1], 'open')})
        self.assertIn((NEW[0], 'outlook'), self.ready_parts())
        plan = runs.plan(self.db, self.cycle_id)
        self.assertEqual([part['reason'] for part in plan['held'] if part['employee_pn'] == NEW[0]], [])
        parts.resolve(self.db, cases[0]['case_id'], 'outlook')

    def test_decline_is_kept_also_after_the_next_upload(self):
        self.with_cycle()
        self.newcomers(NEW[0])
        html = self.decide('decline', NEW[0])
        self.assertIn('1 Person wird nicht aufgenommen und nicht mehr vorgeschlagen.', html)
        self.assertEqual((self.proposed(), self.active_cases(NEW[0])), ([], []))
        self.newcomers(*NEW)
        self.assertEqual(self.proposed(), [(NEW[1], '1')])
        self.assertIn('Neue Personen: 1', self.cycle_page())
        self.assertEqual(self.scalar("SELECT decision FROM hr_cycle_additions WHERE person_number=?", (NEW[0],)),
                         'declined')

    def test_only_the_people_shown_and_still_proposed_are_decided(self):
        self.with_cycle()
        self.newcomers(*NEW)
        self.decide('add', NEW[0])
        self.assertEqual(self.proposed(), [(NEW[1], '1')])
        html = self.decide('add', NEW[0])
        self.assertIn('Es ist niemand mehr vorgeschlagen.', html)
        with self.assertRaises(ValueError):
            additions.decline(self.db, self.cycle_id, ['ohne-anstellung'])
        self.assertEqual(self.client.post(f'/durchlauf/{self.cycle_id}/neue-personen',
                                          data={'action': 'add', 'person': f'{NEW[1]}|1'}).status_code, 400)
        self.assertEqual(self.proposed(), [(NEW[1], '1')])

    def test_people_decided_by_hand_or_with_an_open_decision_are_not_proposed(self):
        self.with_cycle()
        self.newcomers(*NEW)
        batch = self.latest_batch()['id']
        with self.db:
            # An open decision in the SAP comparison for the one, a decision by hand for the other.
            self.db.execute('''UPDATE hr_sap_changes SET data_status='applied',followup_status='open'
                WHERE batch_id=? AND person_number=?''', (batch, NEW[0]))
            change = self.db.execute('SELECT id FROM hr_sap_changes WHERE batch_id=? AND person_number=?',
                                     (batch, NEW[1])).fetchone()[0]
            self.db.execute('''INSERT INTO hr_sap_decisions(change_id,action,reason,details_json,created_at)
                VALUES (?,'followup_keep','Von Hand entschieden','{}','2999-01-01T00:00:00+00:00')''', (change,))
        self.assertEqual(self.proposed(), [])
        self.assertNotIn('cycle_additions', lines(self.db))

    def test_today_and_the_task_list_point_to_the_cycle_page(self):
        self.with_cycle()
        self.newcomers(*NEW)
        item = lines(self.db)['cycle_additions']
        self.assertEqual((item['count'], item['text']), (2, 'neue Personen für den Durchlauf'))
        with self.app.test_request_context():
            href = url_for(item['endpoint'], **item['args'])
        self.assertEqual(href, f'/durchlauf?cycle_id={self.cycle_id}#neue-personen')
        rows = views.work(self.db, kind='Durchlauf', state='open')['rows']
        self.assertEqual([row['title'] for row in rows], ['2 neue Personen für den Durchlauf'])
        page = self.client.get('/arbeit', query_string={'kind': 'Durchlauf'}).get_data(as_text=True)
        self.assertIn(f'/durchlauf?cycle_id={self.cycle_id}#neue-personen', page)
        self.assertIn('<strong>2</strong> neue Personen für den Durchlauf', self.client.get('/start').get_data(as_text=True))
        self.decide('decline', *NEW)
        self.assertNotIn('cycle_additions', lines(self.db))
        self.assertEqual(views.work(self.db, kind='Durchlauf', state='open')['rows'], [])

    def test_texts_have_no_sharp_s(self):
        source = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('services/cycle_additions.py', 'services/dispatch_summary.py', 'templates/hr/cycle_plan.html',
                     'migrations/022_cycle_additions.sql', 'hr_routes.py', 'templates/reminders/batch.html'):
            with self.subTest(name=name):
                self.assertNotIn('ß', (source / name).read_text(encoding='utf-8'))


class ReminderRuleTest(RunFixture):
    """Reminded is only what was confirmed as sent to the manager responsible today."""

    def setUp(self):
        super().setUp()
        self.overdue()

    def overdue(self):
        """The deadlines are past; a dispatch sets new ones, so this is repeated after it."""
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2020-01-31'")

    def reminded(self):
        value = reminder_batches.plan(self.db, self.cycle_id)
        return {group['manager_pn']: len(group['parts']) for group in value['groups']}, value['not_sent']

    def reminder_page(self):
        response = self.client.get(f'{REMINDERS}?cycle_id={self.cycle_id}')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_never_sent_overdue_part_is_not_reminded_but_counted_with_a_link_to_the_dispatch(self):
        self.assertEqual(self.reminded(), ({}, 15))
        html = self.reminder_page()
        self.assertIn('15 überfällige Unterlagen wurden noch nie versendet.', html)
        self.assertIn(f'href="/arbeit/versandetappen/{self.cycle_id}">Zum Versand</a>', html)
        self.assertIn('Zurzeit gibt es niemanden zu erinnern.', html)
        self.assertNotIn('Noch nie an die heute', html)  # one line, no list per person
        self.assertNotIn('reminders:', ' '.join(lines(self.db)))

    def test_sent_part_is_reminded_the_others_are_not(self):
        self.begin('send', manager_pn='111116')
        self.assertEqual(self.reminded(), ({}, 10))
        self.overdue()
        self.assertEqual(self.reminded(), ({'111116': 5}, 10))
        html = self.reminder_page()
        self.assertIn('1 Führungskraft, 5 Unterlagen', html)
        self.assertIn('10 überfällige Unterlagen wurden noch nie versendet.', html)
        self.assertEqual(lines(self.db)[f'reminders:{self.cycle_id}']['count'], 1)
        # The batch reminds the one manager; the parts never sent are no part of its result.
        self.app.extensions[reminder_batches.ADAPTER_EXTENSION] = self.mails
        html = self.client.post(REMINDERS + '/start', follow_redirects=True, data={
            'csrf_token': self.csrf, 'cycle_id': self.cycle_id, 'mode': 'send',
            'request_key': uuid.uuid4().hex}).get_data(as_text=True)
        result = html.split('Erinnern beendet.')[1].split('</div>')[0]
        self.assertEqual(result.strip(), '</strong> 1 Mail gesendet (5 Unterlagen).')

    def test_word_file_that_came_back_proves_the_receipt_without_a_dispatch_on_record(self):
        review = self.part('111113', 'review')
        with self.db:
            self.db.execute("""INSERT INTO hr_word_returns(sha256,original_filename,stored_path,parsed_json,
                obligation_id,created_at,assigned_at) VALUES ('0','Rueckblick.docx','nicht-vorhanden.docx','{}',?,
                '2020-02-01T10:00:00+00:00','2020-02-01T10:00:00+00:00')""", (review['id'],))
        value = reminder_batches.plan(self.db, self.cycle_id)
        reminded = [part for group in value['groups'] for part in group['parts']]
        self.assertEqual([part['obligation_id'] for part in reminded], [review['id']])
        self.assertIn('Rueckblick.docx', reminded[0]['line'])
        self.assertEqual(value['not_sent'], 14)

    def test_draft_counts_only_once_confirmed_as_sent(self):
        self.begin('draft')
        self.overdue()
        self.assertEqual(self.reminded(), ({}, 15))
        drafts = runs.drafts(self.db, self.cycle_id)
        runs.settle_drafts(self.db, self.cycle_id, [d['package_id'] for d in drafts], 'sent')
        self.assertEqual(self.reminded(), ({'111116': 5, '111117': 5, '111118': 5}, 0))
        self.assertNotIn('noch nie versendet', self.reminder_page())

    def test_after_a_change_of_manager_the_rule_holds_for_the_new_manager(self):
        self.begin('send')
        self.overdue()
        self.assertEqual(self.reminded()[1], 0)
        case_id = self.part('111113', 'outlook')['case_id']
        part = parts.resolve(self.db, case_id, 'outlook')
        parts.assign(self.db, case_id, kind='outlook', manager_pn='111117', form_org_source=part['form_org_source'],
                     period_start=part['period_start'], period_end=part['period_end'],
                     expected_revision=part['responsibility_revision'], reason='Fiktiver Führungswechsel')
        self.assertEqual(self.reminded(), ({'111116': 4, '111117': 5, '111118': 5}, 1))
        # The part is ready for the new manager on «Versand»; once sent there, it is reminded.
        self.assertEqual([(g['manager_pn'], len(g['parts'])) for g in self.plan()['groups']], [('111117', 1)])
        self.begin('send')
        # The later dispatch gave the part a deadline of its own: reminded again only once that is over.
        self.assertEqual(self.reminded(), ({'111116': 4, '111117': 5, '111118': 5}, 0))
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2020-01-31'")
        self.assertEqual(self.reminded(), ({'111116': 4, '111117': 6, '111118': 5}, 0))


class DispatchLinesTest(RunFixture):
    """«Heute», the task list and the cycle page count the dispatch of the current cycle."""

    def href(self, item):
        with self.app.test_request_context():
            return url_for(item['endpoint'], **item['args'])

    def assert_counts_like_the_plan(self):
        plan = self.plan()
        reasons = [part['reason'] for part in plan['held']]
        self.assertEqual(runs.counts(self.db, self.cycle_id),
                         {'managers': plan['messages'], 'documents': plan['documents'], 'held': len(plan['held']),
                          'held_conflict': reasons.count('conflict'), 'held_no_email': reasons.count('no_email')})

    def cycle_page(self):
        return self.client.get(f'/durchlauf?cycle_id={self.cycle_id}').get_data(as_text=True)

    def test_ready_before_the_first_dispatch(self):
        self.assert_counts_like_the_plan()
        shown = lines(self.db)
        item = shown['dispatch_ready']
        self.assertEqual((item['prefix'], item['count'], item['text']), ('Versand:', 3, 'Führungskräfte, 15 Unterlagen bereit'))
        self.assertEqual(self.href(item), self.url)
        self.assertNotIn('dispatch_held', shown)
        self.assertNotIn('cycle_additions', shown)
        self.assertNotIn('open:Versand', shown)
        self.assertIn('Versand: <strong>3</strong> Führungskräfte, 15 Unterlagen bereit',
                      self.client.get('/start').get_data(as_text=True))
        rows = views.work(self.db, kind='Versand', state='open')['rows']
        self.assertEqual([row['title'] for row in rows], ['Versand: 3 Führungskräfte, 15 Unterlagen bereit'])
        # The rows stay under the year filter of the task list, and only under their own year.
        year = self.db.execute('SELECT review_year FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()[0]
        self.assertEqual(views.work(self.db, kind='Versand', state='open', year=year)['total'], 1)
        self.assertEqual(views.work(self.db, kind='Versand', state='open', year=year - 1)['total'], 0)
        self.assertIn(f'href="{self.url}"', self.client.get('/arbeit', query_string={'kind': 'Versand'}).get_data(as_text=True))
        self.assertIn('Versand: 3 Führungskräfte, 15 Unterlagen bereit', self.cycle_page())

    def test_nothing_when_nothing_is_due(self):
        self.begin('send')
        self.assert_counts_like_the_plan()
        shown = lines(self.db)
        for key in ('dispatch_ready', 'dispatch_held', 'cycle_additions', 'open:Versand'):
            self.assertNotIn(key, shown)
        self.assertEqual(views.work(self.db, kind='Versand', state='open')['rows'], [])
        self.assertNotIn('bereit</strong>', self.cycle_page())

    def test_held_and_later_dispatch(self):
        with self.db:
            self.db.execute("UPDATE employees SET email='' WHERE pn='111117'")
        self.assert_counts_like_the_plan()
        shown = lines(self.db)
        self.assertEqual((shown['dispatch_ready']['count'], shown['dispatch_ready']['text']),
                         (2, 'Führungskräfte, 10 Unterlagen bereit'))
        # A missing address is settled only in SAP: no decision in the app, a note with the reason instead.
        self.assertNotIn('dispatch_held', shown)
        held = shown['dispatch_held:no_email']
        self.assertEqual((held['prefix'], held['count'], held['text'], self.href(held)),
                         ('Im SAP nachtragen:', 5, 'Unterlagen angehalten, Mailadresse der Führungskraft fehlt',
                          self.url + '#angehalten-no_email'))
        self.begin('send')
        with self.db:
            self.db.execute("UPDATE employees SET email='person-111117@example.invalid' WHERE pn='111117'")
        self.assert_counts_like_the_plan()
        item = lines(self.db)['dispatch_ready']
        self.assertEqual((item['prefix'], item['count'], item['text']), ('Nachversand:', 1, 'Führungskraft, 5 Unterlagen bereit'))
        self.assertIn('Nachversand: 1 Führungskraft, 5 Unterlagen bereit', self.cycle_page())
        self.assertEqual([row['title'] for row in views.work(self.db, kind='Versand', state='open')['rows']],
                         ['Nachversand: 1 Führungskraft, 5 Unterlagen bereit'])

    def test_counts_follow_the_plan_for_conflicts_open_decisions_and_parts_without_manager(self):
        self.conflict('111113')
        self.assert_counts_like_the_plan()
        with self.db:
            self.db.execute("UPDATE dialog_cases SET manager_pn='999999' WHERE employee_pn='111112'")
        self.assert_counts_like_the_plan()
        self.assertGreater(runs.counts(self.db, self.cycle_id)['held'], 2)

    def test_run_going_on_or_unclear_continues_on_the_dispatch_page(self):
        self.app.config['DISPATCH_RUN_LIMIT'] = 1
        self.begin('send')
        self.assertIsNotNone(runs.active(self.db))
        item = lines(self.db)['open:Versand']
        self.assertEqual((item['count'], item['endpoint']), (1, 'dispatch_stages.entry'))
        self.assertEqual(self.client.get(self.href(item)).status_code, 302)
        self.app.config['DISPATCH_RUN_LIMIT'] = None
        self.mails.failures[2] = Crash()
        with self.assertRaises(Crash):
            self.proceed()
        self.assertEqual(lines(self.db)['open:Versand']['count'], 1)
        self.assertEqual(lines(self.db)['open:Versand']['text'], 'Angefangener Versand fortsetzen')


class DispatchVolumeTest(AdditionFixture, unittest.TestCase):
    """2'500 people after the first dispatch with 50 new people: «Heute» stays fast."""
    PEOPLE = 2500
    LIMIT_SECONDS = 5  # generous: CI machines are slow

    def test_today_volume(self):
        from webapp.services import cycles, sap_staging as sap
        managers = [str(720000 + index) for index in range(100)]
        rows = [sap_row(pn, managers[0] if pn != managers[0] else managers[1]) for pn in managers]
        rows += [sap_row(str(730000 + index), managers[index % 100]) for index in range(self.PEOPLE - 100)]
        path = self.root / 'volume-1.xlsx'
        path.write_bytes(workbook(rows))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        self.cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        self.db.commit()
        self.dispatch(self.cycle_id)
        path = self.root / 'volume-2.xlsx'
        path.write_bytes(workbook(rows + [sap_row(str(740000 + index), managers[index]) for index in range(50)]))
        with proposed_only():
            sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        started = time.perf_counter()
        shown = lines(self.db)
        seconds = time.perf_counter() - started
        started = time.perf_counter()
        plan = runs.plan(self.db, self.cycle_id)
        plan_seconds = time.perf_counter() - started
        print(f'\nDispatch counts {self.PEOPLE}: «Heute» {seconds:.2f}s (plan of «Versand» alone {plan_seconds:.2f}s)')
        self.assertEqual(shown['cycle_additions']['count'], 50)
        self.assertEqual((shown['dispatch_ready']['prefix'], shown['dispatch_ready']['count']),
                         ('Nachversand:', plan['messages']))
        self.assertEqual(runs.counts(self.db, self.cycle_id)['documents'], plan['documents'])
        self.assertLess(seconds, self.LIMIT_SECONDS)


if __name__ == '__main__':
    unittest.main()
