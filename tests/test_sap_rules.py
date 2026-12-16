"""Automatic takeover of a SAP export: pure rules, the file stop and the upload flow.

Only synthetic people and person numbers; nothing resembles real data.
"""
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import pandas as pd

from webapp import create_app
from webapp.db import get_db
from webapp.migrations import migrate
from webapp.services import cycles, part_responsibilities as parts, sap_rules as rules, sap_staging as sap


# --- Pure rules --------------------------------------------------------------------------------

def employment(assignment='1', *, managers=('700001',), active=1, entry='2020-01-01', exit='', probation='',
               degree=100, org_unit='Testbereich', position='Testfunktion'):
    return {'assignment_number': assignment, 'position': position, 'org_unit': org_unit,
            'employment_degree': degree, 'entry_date': entry, 'exit_date': exit, 'probation_end': probation,
            'active': active, 'managers': list(managers), 'permissions': []}


def person(*, email='person@example.invalid', active=1, employments=None):
    return {'person': {'first_name': 'Vorname', 'last_name': 'Nachname', 'email': email, 'salutation': ''},
            'active': active, 'employments': employments if employments is not None else [employment()]}


KNOWN = frozenset({'700001', '700002'})
OPEN = rules.PersonFacts(open_parts_as_employee=True)
MANAGER_OPEN = rules.PersonFacts(open_parts_as_manager=True)


class RulesTest(unittest.TestCase):
    def judge(self, category, before, after, facts=rules.PersonFacts(), issues=()):
        return rules.judge(category, before, after, issues, facts, KNOWN)

    def test_conflict_missing_and_excluded_are_held(self):
        self.assertEqual(self.judge('conflict', person(), person()), rules.Verdict('hold', 'none', ('conflict',)))
        self.assertEqual(self.judge('missing', person(), {}), rules.Verdict('hold', 'none', ('missing',)))
        self.assertEqual(self.judge('excluded', person(), person()).reasons, ('excluded',))
        blocking = ({'blocking': True, 'text': 'Widerspruch', 'rows': []},)
        self.assertEqual(self.judge('changed', person(), person(email=''), issues=blocking).action, 'hold')

    def test_unchanged_and_new_are_applied_without_followup(self):
        self.assertEqual(self.judge('unchanged', person(), person(), OPEN), rules.Verdict('apply', 'none'))
        self.assertEqual(self.judge('new', {}, person(), OPEN), rules.Verdict('apply', 'none'))

    def test_cosmetic_change_has_no_followup_even_with_open_parts(self):
        after = person(employments=[employment(org_unit='Neue OE', position='Neue Funktion')])
        self.assertEqual(self.judge('changed', person(), after, OPEN), rules.Verdict('apply', 'none'))

    def test_structural_change_opens_followup_only_with_open_parts(self):
        cases = {
            'manager_changed': [employment(managers=('700002',))],
            'exit_or_inactive': [employment(exit='2026-12-31')],
            'dates_changed': [employment(probation='2026-03-31')],
            'employment_changed': [employment(), employment('2', managers=('700002',))],
        }
        for code, employments in cases.items():
            with self.subTest(code=code):
                after = person(employments=employments)
                self.assertEqual(self.judge('changed', person(), after, OPEN), rules.Verdict('apply', 'open', (code,)))
                self.assertEqual(self.judge('changed', person(), after), rules.Verdict('apply', 'none'))
        inactive = person(active=0, employments=[employment(active=0)])
        self.assertEqual(self.judge('changed', person(), inactive, OPEN).reasons, ('exit_or_inactive',))
        moved = person(employments=[employment(exit='2025-06-30')])
        self.assertEqual(self.judge('changed', moved, person(employments=[employment(exit='2025-09-30')]), OPEN).reasons,
                         ('dates_changed',))

    def test_leaving_manager_with_open_parts_opens_a_followup(self):
        leaving = person(employments=[employment(exit='2026-12-31')])
        self.assertEqual(self.judge('changed', person(), leaving, MANAGER_OPEN),
                         rules.Verdict('apply', 'open', ('manager_leaves',)))
        both = rules.PersonFacts(open_parts_as_employee=True, open_parts_as_manager=True)
        self.assertEqual(self.judge('changed', person(), leaving, both).reasons, ('exit_or_inactive', 'manager_leaves'))
        inactive = person(active=0, employments=[employment(active=0)])
        self.assertEqual(self.judge('changed', person(), inactive, MANAGER_OPEN).reasons, ('manager_leaves',))
        # Any other structural change of a manager's own employment concerns no document of the team.
        moved = person(employments=[employment(managers=('700002',))])
        self.assertEqual(self.judge('changed', person(), moved, MANAGER_OPEN), rules.Verdict('apply', 'none'))

    def test_emptied_email_of_manager_with_open_parts_is_kept_with_a_notice(self):
        verdict = self.judge('changed', person(), person(email=''), MANAGER_OPEN)
        self.assertEqual(verdict, rules.Verdict('apply', 'none', (), ('manager_email_kept',)))
        self.assertEqual(rules.effective_after(verdict, person(), person(email='')), person())
        employee = self.judge('changed', person(), person(email=''), OPEN)
        self.assertEqual((employee.action, employee.notices), ('apply', ()))
        self.assertEqual(rules.effective_after(employee, person(), person(email='')), person(email=''))
        self.assertEqual(self.judge('changed', person(), person(email='neu@example.invalid'), MANAGER_OPEN).notices, ())

    def test_missing_person_is_marked_as_left_only_with_a_past_exit_and_no_open_parts(self):
        left = person(employments=[employment(exit='2026-06-30')])
        today = '2026-12-16'
        verdict = rules.judge('missing', left, {}, (), rules.PersonFacts(), KNOWN, today)
        self.assertEqual(verdict, rules.Verdict('exit', 'none', ('exited',)))
        for before, facts in ((left, OPEN), (left, MANAGER_OPEN), (person(), rules.PersonFacts()),
                              (person(employments=[employment(exit='2026-12-16')]), rules.PersonFacts()),
                              (person(employments=[employment(exit='2026-06-30'), employment('2')]), rules.PersonFacts())):
            with self.subTest(before=before, facts=facts):
                self.assertEqual(rules.judge('missing', before, {}, (), facts, KNOWN, today).reasons, ('missing',))
        inactive_second = person(employments=[employment(exit='2026-06-30'), employment('2', active=0)])
        self.assertEqual(rules.judge('missing', inactive_second, {}, (), rules.PersonFacts(), KNOWN, today).action, 'exit')

    def test_person_without_known_manager_gets_a_notice(self):
        for employments in ([employment(managers=())], [employment(managers=('799999',))]):
            with self.subTest(employments=employments):
                verdict = self.judge('new', {}, person(employments=employments))
                self.assertEqual((verdict.action, verdict.notices), ('apply', ('no_manager',)))
        self.assertEqual(self.judge('new', {}, person(active=0, employments=[employment(managers=())])).notices, ())
        self.assertEqual(self.judge('new', {}, person()).notices, ())

    def test_file_stop_thresholds(self):
        base = dict(stock_people=100, active_stock_people=100, file_people=100, missing_people=0, new_people=0,
                    emails_removed=0)
        self.assertIsNone(rules.file_stop(**base))
        self.assertIsNone(rules.file_stop(**{**base, 'missing_people': 10, 'new_people': 20, 'emails_removed': 5}))
        for key, value, code in (('missing_people', 11, 'many_missing'), ('new_people', 21, 'many_new'),
                                 ('emails_removed', 6, 'many_emails_removed')):
            with self.subTest(code=code):
                stop = rules.file_stop(**{**base, key: value})
                self.assertEqual(stop.codes, (code,))
                self.assertEqual(stop.numbers[key], value)
        stop = rules.file_stop(missing_columns=['Plans. Bez.'], **base)
        self.assertEqual((stop.codes, stop.numbers['missing_columns']), (('missing_columns',), 1))

    def test_first_import_is_never_a_strong_deviation(self):
        self.assertIsNone(rules.file_stop(stock_people=0, active_stock_people=0, file_people=50,
                                          missing_people=0, new_people=50, emails_removed=0))
        self.assertEqual(rules.file_stop(missing_columns=['BG'], stock_people=0, active_stock_people=0, file_people=50,
                                         missing_people=0, new_people=50, emails_removed=0).codes, ('missing_columns',))


# --- Flow over the route -----------------------------------------------------------------------

TOP = '700000'
MANAGERS = ('700001', '700002', '700003', '700004')
EMPLOYEES = tuple(str(710001 + index) for index in range(36))


def sap_row(pn, manager, **changes):
    row = {'ID_NO_ZERO': pn, 'Rufname': 'Vorname' + pn[-2:], 'Nachname': 'Test' + pn[-3:], 'Austritt': None,
           'BsGrd': 100, 'Eintritt': '2020-01-01', 'Ende Probezeit': '2020-04-01', 'OE Bez.': 'Testbereich',
           'Dir. Vorgesetzter (PN)': manager, 'Ans.': '1', 'Plans. Bez.': 'Testfunktion',
           'lange ID/Nummer': pn + '@example.invalid', 'Anredeschlüssel': None, 'Beginn Bewilligung': None,
           'Ende Bewilligung': None, 'Bewilligung': None, 'Bewilligung für': None}
    row.update(changes)
    return row


def stock_rows():
    rows = [sap_row(TOP, MANAGERS[0])] + [sap_row(pn, TOP) for pn in MANAGERS]
    rows += [sap_row(pn, MANAGERS[index % len(MANAGERS)]) for index, pn in enumerate(EMPLOYEES)]
    return rows


def workbook(rows):
    buffer = io.BytesIO()
    pd.DataFrame(rows).to_excel(buffer, index=False)
    return buffer.getvalue()


def changed(rows, pn, **changes):
    return [{**row, **changes} if row['ID_NO_ZERO'] == pn else row for row in rows]


class TakeoverFixture:
    """A fresh migrated app with the automatic takeover; no legacy import."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.app = create_app({'HR_GOAL_WORKFLOW': False, 'TESTING': True, 'AUTH_DISABLED': True, 'SECRET_KEY': 'test',
                               'DATABASE': str(self.root / 'db.sqlite3'), 'STORAGE_ROOT': str(self.root / 'data'),
                               'BACKUP_ROOT': str(self.root / 'backup'), 'DOSSIER_HANDOFF_ROOT': str(self.root / 'handoff')})
        context = self.app.app_context()
        context.push()
        self.addCleanup(context.pop)
        self.db = get_db()
        migrate(self.db)
        self.app.config['HR_GOAL_WORKFLOW'] = True
        self.client = self.app.test_client()
        self.client.get('/stammdaten/abgleich')
        with self.client.session_transaction() as session:
            self.csrf = session['goal_csrf']
        self.uploads = 0

    # helpers

    def upload(self, rows, name=None):
        self.uploads += 1
        name = name or f'export-{self.uploads}.xlsx'
        return self.client.post('/stammdaten/abgleich/upload', follow_redirects=True, data={
            'csrf_token': self.csrf, 'sap_file': (io.BytesIO(workbook(rows)), name)})

    def scalar(self, sql, params=()):
        return self.db.execute(sql, params).fetchone()[0]

    def latest_batch(self):
        return self.db.execute('SELECT * FROM hr_sap_batches ORDER BY id DESC LIMIT 1').fetchone()

    def result(self, batch=None):
        batch = batch or self.latest_batch()
        return json.loads(batch['summary_json'])['auto']

    def change(self, pn, batch=None):
        batch = batch or self.latest_batch()
        return self.db.execute('SELECT * FROM hr_sap_changes WHERE batch_id=? AND person_number=?', (batch['id'], pn)).fetchone()

    def employee(self, pn):
        return self.db.execute('SELECT * FROM employees WHERE pn=?', (pn,)).fetchone()

    def with_cycle(self, sent=True):
        """Initial import and a cycle, so that every employee has open required parts.

        ``sent``: one part of the cycle was already sent, so the cycle no longer follows the
        master data by itself (``cycle_follow``) and changes wait for a decision.
        """
        self.upload(stock_rows())
        import_id = self.result()['import_id']
        self.cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=import_id)
        self.db.commit()
        if sent:
            self.dispatch(self.cycle_id)

    def dispatch(self, cycle_id, status='sent_confirmed'):
        """A package of the cycle in Outlook or sent: the review of the top manager's own case (else the first case)."""
        case_id = self.scalar('SELECT case_id FROM dialog_cases WHERE cycle_id=? ORDER BY employee_pn<>?,id LIMIT 1',
                              (cycle_id, TOP))
        moment = '2026-11-01T10:00:00+00:00'
        with self.db:
            package = self.db.execute('''INSERT INTO word_dispatch_packages(export_id,cycle_id,manager_pn,stored_path,sha256,
                source_fingerprint,manifest_json,created_at) VALUES (?,?,?,?,?,?,?,?)''',
                (f'test-dispatch-{cycle_id}-{status}', cycle_id, MANAGERS[0], 'nicht-vorhanden.zip', '0' * 64, 'x',
                 json.dumps({'manager_pn': MANAGERS[0], 'documents': [{'case_id': case_id, 'kind': 'review'}]}), moment)).lastrowid
            self.db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,
                created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)''',
                (package, 'hr@example.invalid', MANAGERS[0] + '@example.invalid', 'Test', '', status, moment, moment))
        return package

    def case_of(self, pn):
        return self.scalar('SELECT case_id FROM dialog_cases WHERE employee_pn=?', (pn,))

    def part_state(self, case_id):
        keys = ('obligation_id', 'manager_pn', 'form_org_unit', 'period_start', 'period_end', 'required', 'obligation_status')
        return [{key: part[key] for key in keys} for part in parts.case_parts(self.db, case_id)]

    def close_parts(self, pn):
        with self.db:
            self.db.execute('''UPDATE document_obligations SET status='complete' WHERE id IN
                (SELECT id FROM hr_resolved_obligations WHERE employee_pn=?)''', (pn,))

    def employee_manager(self, pn):
        return next(row['Dir. Vorgesetzter (PN)'] for row in stock_rows() if row['ID_NO_ZERO'] == pn)


class TakeoverFlowTest(TakeoverFixture, unittest.TestCase):
    def test_initial_import_takes_over_everyone_without_followups(self):
        response = self.upload(stock_rows())
        self.assertIn('Übernommen: 0 unverändert, 0 geändert, 41 neu.', response.text)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM employees'), 41)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM hr_sap_changes WHERE data_status='applied' AND followup_status='none'"), 41)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM hr_sap_decisions WHERE action='auto_apply'"), 41)
        self.assertEqual(self.result()['applied'], {'unchanged': 0, 'changed': 0, 'new': 41})
        self.assertEqual(len(list((self.root / 'backup').glob('MD_Backup_*.zip'))), 1)
        decision = self.db.execute("SELECT * FROM hr_sap_decisions WHERE action='auto_apply' LIMIT 1").fetchone()
        self.assertEqual(decision['reason'], sap.AUTO_REASON)
        details = json.loads(decision['details_json'])
        self.assertEqual((details['followup'], details['reasons']), ('none', []))
        # The open task list counts nothing for the export.
        self.assertEqual(self.scalar('''SELECT COUNT(*) FROM hr_sap_changes WHERE superseded_by IS NULL
            AND ((data_status='pending' AND category<>'unchanged') OR followup_status='open')'''), 0)
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('Ergebnis der letzten Datei', page)
        self.assertIn('41 neu.', page)

    def test_cosmetic_change_is_applied_without_followup(self):
        self.with_cycle()
        case_id = self.case_of(EMPLOYEES[0])
        before = self.part_state(case_id)
        response = self.upload(changed(stock_rows(), EMPLOYEES[0], **{'Plans. Bez.': 'Neue Funktion', 'OE Bez.': 'Neue OE'}))
        self.assertIn('Übernommen: 40 unverändert, 1 geändert, 0 neu.', response.text)
        self.assertEqual(self.employee(EMPLOYEES[0])['org_unit'], 'Neue OE')
        self.assertEqual(self.change(EMPLOYEES[0])['followup_status'], 'none')
        self.assertEqual(self.part_state(case_id), before)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), 2)

    def test_manager_change_with_open_parts_opens_a_followup_and_keeps_parts(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        case_id = self.case_of(pn)
        cases = [tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases ORDER BY id')]
        before = self.part_state(case_id)
        self.assertTrue(before)
        new_manager = next(m for m in MANAGERS if m != self.employee_manager(pn))
        self.upload(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new_manager}))
        row = self.change(pn)
        self.assertEqual((row['data_status'], row['followup_status']), ('applied', 'open'))
        self.assertEqual(self.result()['followups'], 1)
        details = json.loads(self.scalar("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='auto_apply'", (row['id'],)))
        self.assertEqual(details['reasons'], ['manager_changed'])
        self.assertEqual(self.part_state(case_id), before)
        self.assertEqual(cases, [tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases ORDER BY id')])
        # The open follow-up is the one task left for the export.
        self.assertIn('<strong>Führungswechsel bei offenen Unterlagen</strong> · 1', self.client.get('/stammdaten/abgleich').text)

    def test_manager_change_without_open_parts_has_no_followup(self):
        self.with_cycle()
        pn = EMPLOYEES[1]
        self.close_parts(pn)
        new_manager = next(m for m in MANAGERS if m != self.employee_manager(pn))
        self.upload(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new_manager}))
        row = self.change(pn)
        self.assertEqual((row['data_status'], row['followup_status']), ('applied', 'none'))
        self.assertEqual(self.result()['followups'], 0)

    def test_conflict_and_missing_person_wait_while_the_rest_is_applied(self):
        self.with_cycle()
        rows = changed(stock_rows(), EMPLOYEES[2], **{'Plans. Bez.': 'Neue Funktion'})
        rows = [row for row in rows if row['ID_NO_ZERO'] != EMPLOYEES[3]]
        rows.append(sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Widersprechende OE'}))
        response = self.upload(rows)
        self.assertIn('<strong>Widersprüche in der Datei</strong> · 1', response.text)
        self.assertIn('<strong>Fehlen in der Datei</strong> · 1', response.text)
        self.assertEqual(self.change(EMPLOYEES[2])['data_status'], 'applied')
        for pn, category in ((EMPLOYEES[3], 'missing'), (EMPLOYEES[4], 'conflict')):
            row = self.change(pn)
            self.assertEqual((row['category'], row['data_status']), (category, 'pending'))
        self.assertEqual(self.employee(EMPLOYEES[3])['active'], 1)
        self.assertEqual(self.employee(EMPLOYEES[4])['org_unit'], 'Testbereich')
        self.assertEqual(self.result()['held'], {'conflict': 1, 'missing': 1})
        self.assertEqual(self.employee(EMPLOYEES[2])['position'], 'Neue Funktion')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), 2)
        # The missing person keeps the reporting line in the new import.
        imported = self.result()['import_id']
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM reporting_lines WHERE sap_import_id=? AND employee_pn=?',
                                     (imported, EMPLOYEES[3])), 1)

    def test_emptied_mail_address_of_a_manager_with_open_parts_is_kept(self):
        self.with_cycle()
        address = MANAGERS[0] + '@example.invalid'
        imports = self.scalar('SELECT COUNT(*) FROM sap_imports')
        backups = len(list((self.root / 'backup').glob('*.zip')))
        # A file that only empties the address writes nothing, but counts the notice.
        response = self.upload(changed(stock_rows(), MANAGERS[0], **{'lange ID/Nummer': None}))
        self.assertEqual(self.result()['outcome'], 'nothing')
        self.assertEqual((self.result()['held'], self.result()['notices']), ({}, {'manager_email_kept': 1}))
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), imports)
        self.assertEqual(len(list((self.root / 'backup').glob('*.zip'))), backups)
        self.assertEqual(self.employee(MANAGERS[0])['email'], address)
        self.assertEqual(self.change(MANAGERS[0])['category'], 'unchanged')
        self.assertIn('Bei 1 Führungskraft mit offenen Unterlagen wurde die leere Mailadresse nicht übernommen.', response.text)
        # The next file empties it again beside other changes: taken over, address kept, counted again.
        rows = changed(stock_rows(), MANAGERS[0], **{'lange ID/Nummer': None})
        rows = changed(rows, EMPLOYEES[5], **{'lange ID/Nummer': None, 'OE Bez.': 'Neue OE'})
        response = self.upload(rows)
        row = self.change(MANAGERS[0])
        self.assertEqual((row['data_status'], row['category']), ('applied', 'unchanged'))
        self.assertEqual(self.employee(MANAGERS[0])['email'], address)
        self.assertEqual(json.loads(row['after_json'])['person']['email'], address)
        details = json.loads(self.scalar("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='auto_apply'", (row['id'],)))
        self.assertEqual((details['applied']['person']['email'], details['notices']), (address, ['manager_email_kept']))
        self.assertEqual(self.change(EMPLOYEES[5])['data_status'], 'applied')
        self.assertEqual(self.employee(EMPLOYEES[5])['email'], '')
        result = self.result()
        self.assertEqual((result['outcome'], result['held'], result['recompared']), ('applied', {}, 0))
        self.assertEqual(result['notices'], {'manager_email_kept': 1})
        self.assertEqual(result['applied'], {'unchanged': 40, 'changed': 1, 'new': 0})
        self.assertIn('wurde die leere Mailadresse nicht übernommen', response.text)

    def test_person_without_responsible_manager_is_counted(self):
        self.with_cycle()
        response = self.upload(changed(stock_rows(), EMPLOYEES[6], **{'Dir. Vorgesetzter (PN)': '799999'}))
        self.assertEqual(self.result()['notices'], {'no_manager': 1})
        self.assertEqual(self.change(EMPLOYEES[6])['data_status'], 'applied')
        self.assertIn('<strong>Ohne zuständige Führungskraft</strong> · 1', response.text)

    def test_team_of_an_inactive_manager_counts_as_without_responsible_manager(self):
        self.with_cycle()
        with self.db:
            for table, column in (('employees', 'pn'), ('persons', 'person_number'), ('employment_assignments', 'person_number')):
                self.db.execute(f'UPDATE {table} SET active=0 WHERE {column}=?', (MANAGERS[0],))
        rows = [row for row in stock_rows() if row['ID_NO_ZERO'] != MANAGERS[0]]
        self.upload(changed(rows, EMPLOYEES[1], **{'OE Bez.': 'Anderer Bereich'}))
        team = sum(row['Dir. Vorgesetzter (PN)'] == MANAGERS[0] for row in rows)
        self.assertGreater(team, 1)
        self.assertEqual(self.result()['outcome'], 'applied')
        self.assertEqual(self.result()['notices'], {'no_manager': team})

    def test_leaving_manager_with_open_parts_opens_a_followup_in_the_flow(self):
        self.with_cycle()
        self.upload(changed(stock_rows(), MANAGERS[0], Austritt='2099-12-31'))
        change = self.change(MANAGERS[0])
        self.assertEqual((change['data_status'], change['followup_status']), ('applied', 'open'))
        details = json.loads(self.db.execute(
            "SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='auto_apply'", (change['id'],)).fetchone()[0])
        self.assertIn('manager_leaves', details['reasons'])

    def test_team_of_a_held_new_manager_counts_as_without_responsible_manager(self):
        self.with_cycle()
        new_manager = '730001'
        rows = stock_rows() + [sap_row(new_manager, TOP), sap_row(new_manager, TOP, Nachname='Anders')]
        rows = changed(rows, EMPLOYEES[4], **{'Dir. Vorgesetzter (PN)': new_manager})
        self.upload(rows)
        self.assertEqual(self.change(new_manager)['data_status'], 'pending')
        self.assertEqual(self.change(new_manager)['category'], 'conflict')
        self.assertIsNone(self.employee(new_manager))
        self.assertEqual(self.change(EMPLOYEES[4])['data_status'], 'applied')
        self.assertEqual(self.result()['notices'], {'no_manager': 1})

    def test_employment_degree_alone_opens_no_followup_and_names_no_kind(self):
        self.assertEqual(self.judge_degree(OPEN), rules.Verdict('apply', 'none'))
        both = person(employments=[employment(degree=80, managers=('700002',))])
        self.assertEqual(rules.judge('changed', person(), both, (), OPEN, frozenset({'700002'})).reasons,
                         ('manager_changed',))

    def judge_degree(self, facts):
        return rules.judge('changed', person(), person(employments=[employment(degree=80)]), (), facts,
                           frozenset({'700001'}))

    def test_missing_columns_stop_until_the_one_confirmation(self):
        self.with_cycle()
        rows = [{key: value for key, value in row.items() if key != 'Plans. Bez.'}
                for row in changed(stock_rows(), EMPLOYEES[7], **{'OE Bez.': 'Neue OE'})]
        response = self.upload(rows)
        self.assertIn('Bis dahin wurde nichts geändert.', response.text)
        self.assertIn('In der Datei fehlen 1 Spalten', response.text)
        self.assertEqual(self.result()['outcome'], 'stopped')
        self.assertEqual(self.result()['stop'], ['missing_columns'])
        self.assertEqual(self.employee(EMPLOYEES[7])['org_unit'], 'Testbereich')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), 1)
        batch = self.latest_batch()
        self.assertEqual(self.client.post(f"/stammdaten/abgleich/{batch['id']}/bestaetigen").status_code, 400)
        response = self.client.post(f"/stammdaten/abgleich/{batch['id']}/bestaetigen", data={'csrf_token': self.csrf},
                                    follow_redirects=True)
        self.assertIn('Übernommen: 40 unverändert, 1 geändert, 0 neu.', response.text)
        self.assertEqual(self.employee(EMPLOYEES[7])['org_unit'], 'Neue OE')
        self.assertEqual(self.employee(EMPLOYEES[7])['position'], 'Testfunktion')
        self.assertEqual(self.result()['stop'], ['missing_columns'])
        self.assertEqual(self.client.post('/stammdaten/abgleich/9999/bestaetigen', data={'csrf_token': self.csrf}).status_code, 404)

    def test_strong_deviation_stops_and_the_confirmation_never_deactivates(self):
        self.with_cycle()
        gone = set(EMPLOYEES[10:15])
        rows = [row for row in changed(stock_rows(), EMPLOYEES[8], **{'OE Bez.': 'Neue OE'}) if row['ID_NO_ZERO'] not in gone]
        self.upload(rows)
        result = self.result()
        self.assertEqual((result['outcome'], result['stop']), ('stopped', ['many_missing']))
        self.assertEqual(result['stop_numbers']['missing_people'], 5)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), 1)
        batch = self.latest_batch()
        self.client.post(f"/stammdaten/abgleich/{batch['id']}/bestaetigen", data={'csrf_token': self.csrf})
        self.assertEqual(self.result()['outcome'], 'applied')
        self.assertEqual(self.employee(EMPLOYEES[8])['org_unit'], 'Neue OE')
        for pn in gone:
            self.assertEqual(self.employee(pn)['active'], 1)
            self.assertEqual(self.change(pn)['data_status'], 'pending')

    def test_same_file_again_creates_no_second_import(self):
        self.with_cycle()
        rows = changed(stock_rows(), EMPLOYEES[9], **{'OE Bez.': 'Neue OE'})
        self.upload(rows, 'same.xlsx')
        imports = self.scalar('SELECT COUNT(*) FROM sap_imports')
        decisions = self.scalar('SELECT COUNT(*) FROM hr_sap_decisions')
        backups = len(list((self.root / 'backup').glob('*.zip')))
        response = self.upload(rows, 'same.xlsx')
        self.assertIn('es wurde nichts übernommen', response.text)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), imports)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM hr_sap_decisions'), decisions)
        self.assertEqual(len(list((self.root / 'backup').glob('*.zip'))), backups)
        # The page still shows the result of the takeover itself.
        self.assertEqual(self.result()['outcome'], 'applied')

    def test_stale_row_is_compared_afresh_instead_of_stopping_the_takeover(self):
        self.with_cycle()
        rows = changed(stock_rows(), EMPLOYEES[16], **{'OE Bez.': 'Neue OE'})
        path = self.root / 'stale.xlsx'
        path.write_bytes(workbook(rows))
        batch = sap.stage(self.db, path, original_filename=path.name)
        with self.db:
            self.db.execute("UPDATE employees SET email='geaendert@example.invalid' WHERE pn=?", (EMPLOYEES[17],))
        result = sap.apply_clear(self.db, batch)
        self.assertEqual((result.outcome, result.recompared), ('applied', 1))
        self.assertEqual(self.employee(EMPLOYEES[16])['org_unit'], 'Neue OE')
        # The file value wins after the fresh comparison; the step is in the audit.
        self.assertEqual(self.employee(EMPLOYEES[17])['email'], EMPLOYEES[17] + '@example.invalid')
        row = self.db.execute('SELECT * FROM hr_sap_changes WHERE batch_id=? AND person_number=?', (batch, EMPLOYEES[17])).fetchone()
        self.assertEqual((row['category'], row['data_status']), ('changed', 'applied'))
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM hr_sap_decisions WHERE change_id=? AND action='auto_recompare'", (row['id'],)), 1)

    def test_failed_backup_takes_over_nothing(self):
        self.with_cycle()
        imports = self.scalar('SELECT COUNT(*) FROM sap_imports')
        rows = changed(stock_rows(), EMPLOYEES[18], **{'OE Bez.': 'Neue OE'})
        with patch('webapp.sap_routes.backup_before_takeover', side_effect=OSError('Test: kein Speicherplatz')):
            response = self.upload(rows, 'backup.xlsx')
        self.assertIn('Die Sicherung vor der Übernahme ist fehlgeschlagen', response.text)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sap_imports'), imports)
        self.assertEqual(self.employee(EMPLOYEES[18])['org_unit'], 'Testbereich')
        self.assertEqual(self.change(EMPLOYEES[18])['data_status'], 'pending')
        self.assertNotIn('auto', json.loads(self.latest_batch()['summary_json']))
        # The same file again takes it over once the backup works.
        self.upload(rows, 'backup.xlsx')
        self.assertEqual(self.employee(EMPLOYEES[18])['org_unit'], 'Neue OE')

    def test_hand_path_still_serves_held_rows(self):
        self.with_cycle()
        rows = [row for row in stock_rows() if row['ID_NO_ZERO'] != EMPLOYEES[19]]
        self.upload(rows)
        row = self.change(EMPLOYEES[19])
        self.assertEqual(row['category'], 'missing')
        response = self.client.get(f"/stammdaten/abgleich/person/{row['id']}")
        self.assertEqual(response.status_code, 200)
        first = self.db.execute('SELECT * FROM hr_sap_batches ORDER BY id LIMIT 1').fetchone()
        applied = self.change(EMPLOYEES[20], first)
        history = self.client.get(f"/stammdaten/abgleich/person/{applied['id']}").text
        self.assertIn('Automatisch übernommen', history)


class TakeoverVolumeTest(TakeoverFixture, unittest.TestCase):
    """2'500 people: first import and a second file with about 5 % changes."""
    PEOPLE = 2500
    LIMIT_SECONDS = 120  # generous: CI machines are slow

    def test_volume(self):
        managers = [str(720000 + index) for index in range(100)]
        rows = [sap_row(pn, managers[0] if pn != managers[0] else managers[1]) for pn in managers]
        rows += [sap_row(str(730000 + index), managers[index % len(managers)]) for index in range(self.PEOPLE - len(managers))]
        path = self.root / 'volume-1.xlsx'
        path.write_bytes(workbook(rows))
        started = time.perf_counter()
        batch = sap.stage(self.db, path, original_filename=path.name)
        staged = time.perf_counter()
        result = sap.apply_clear(self.db, batch)
        first = (staged - started, time.perf_counter() - staged)
        self.assertEqual(result.applied['new'], self.PEOPLE)
        cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        self.db.commit()
        self.dispatch(cycle_id)  # a cycle with a dispatch: changes open follow-ups instead of following
        for index in range(0, self.PEOPLE, 20):  # 5 %: manager changes and cosmetic changes
            key = 'Dir. Vorgesetzter (PN)' if index % 40 == 0 else 'OE Bez.'
            value = managers[(index // 20 + 3) % len(managers)] if key != 'OE Bez.' else 'Neue OE'
            if rows[index][key] != value and rows[index]['ID_NO_ZERO'] != value:
                rows[index] = {**rows[index], key: value}
        path = self.root / 'volume-2.xlsx'
        path.write_bytes(workbook(rows))
        started = time.perf_counter()
        batch = sap.stage(self.db, path, original_filename=path.name)
        staged = time.perf_counter()
        result = sap.apply_clear(self.db, batch)
        second = (staged - started, time.perf_counter() - staged)
        print(f'\nSAP volume {self.PEOPLE}: first stage {first[0]:.1f}s apply {first[1]:.1f}s; '
              f'second stage {second[0]:.1f}s apply {second[1]:.1f}s; applied {result.applied}, followups {result.followups}')
        self.assertEqual(result.outcome, 'applied')
        self.assertGreater(result.applied['changed'], 100)
        self.assertGreater(result.followups, 0)
        self.assertLess(first[1], self.LIMIT_SECONDS)
        self.assertLess(second[1], self.LIMIT_SECONDS)


if __name__ == '__main__':
    unittest.main()
