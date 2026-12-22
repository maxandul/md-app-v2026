"""Dispatch runs: everything ready of a cycle, prepared and sent with one confirmation.

Invented data only (synthetic SAP sample and generated Word templates). Outlook
is replaced by a stand-in that records which method was called; no COM is used
and no mail leaves the test.
"""
from datetime import date
import io
import json
from pathlib import Path
import re
import time
import unittest
from unittest.mock import patch
import uuid
from zipfile import ZipFile

from tests import dispatch_packages, test_goal_workflow as fixtures
from tests.test_return_requests import Crash, RecordingOutlook
from webapp.adapters.outlook import OutlookUnavailableError
from webapp.services import dispatch_runs as runs
from webapp.services import dispatch_stages as stages
from webapp.services import part_delivery
from webapp.services import part_responsibilities as parts
from webapp.services.outlook_lock import package_lock

SENDER = 'hr@example.invalid'
MANAGERS = ['person-111116@example.invalid', 'person-111117@example.invalid', 'person-111118@example.invalid']


def unclear_error():
    error = OutlookUnavailableError('Outlook brach nach der Übergabe ab.')
    error.outcome_uncertain = True
    return error


class RunFixture(unittest.TestCase):
    """Three managers (111116, 111117, 111118) with five open parts each."""

    def setUp(self):
        fixtures.GoalWorkflowTest.setUp(self)
        self.app.config['HR_MAILBOX_EMAIL'] = SENDER
        self.mails = RecordingOutlook()
        self.app.extensions[runs.ADAPTER_EXTENSION] = self.mails
        self.url = f'/arbeit/versandetappen/{self.cycle_id}'

    tearDown = fixtures.GoalWorkflowTest.tearDown

    def page(self, query=''):
        response = self.client.get(self.url + query)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def post(self, path, **values):
        return self.client.post(self.url + path, data={'csrf_token': self.csrf, **values}, follow_redirects=True)

    def begin(self, mode='send', key=None, **values):
        return self.post('/start', mode=mode, request_key=key or uuid.uuid4().hex, **values).get_data(as_text=True)

    def proceed(self):
        return self.post('/weiter', run_id=runs.active(self.db)['id']).get_data(as_text=True)

    def plan(self, **values):
        return runs.plan(self.db, self.cycle_id, **values)

    def deliveries(self):
        return [dict(row) for row in self.db.execute('''SELECT p.id,p.manager_pn,d.status,d.error_message
            FROM word_mail_deliveries d JOIN word_dispatch_packages p ON p.id=d.package_id ORDER BY p.id''')]

    def sent(self):
        return sorted(row['manager_pn'] for row in self.deliveries() if row['status'] == 'sent_confirmed')

    def items(self):
        return [dict(row) for row in self.db.execute('SELECT * FROM hr_dispatch_run_items ORDER BY id')]

    def count(self, table):
        return self.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]

    def part(self, pn, kind='review'):
        return self.db.execute('''SELECT o.id,o.case_id FROM hr_resolved_obligations o
            WHERE o.employee_pn=? AND o.document_kind=? AND o.cycle_id=? ORDER BY o.id LIMIT 1''',
                               (pn, kind, self.cycle_id)).fetchone()

    def conflict(self, pn):
        with self.db:
            return self.db.execute('''INSERT INTO sap_import_issues(sap_import_id,issue_type,severity,person_number,
                created_at) SELECT sap_import_id,'conflicting_duplicate','blocking',?,'2026-12-01' FROM cycles WHERE id=?''',
                                   (pn, self.cycle_id)).lastrowid

    def covered(self):
        """Every part of the cycle with the status of the output covering it (``part_delivery``)."""
        return {part['obligation_id']: (part['covered'] or {}).get('status')
                for part in stages.inventory(self.db, self.cycle_id)}

    def covered_kinds(self, case_id):
        """The parts of a conversation a confirmed mail covers."""
        return {part['kind'] for part in stages.inventory(self.db, self.cycle_id, on_error=lambda row, error: None)
                if part['case_id'] == case_id and (part['covered'] or {}).get('status') == 'sent_confirmed'}


class PageTest(RunFixture):
    def test_one_line_ready_two_buttons_and_no_check_marks(self):
        html = self.page()
        self.assertIn('Bereit: 3 Führungskräfte, 15 Unterlagen', html)
        self.assertIn('Rufname6 Nachname6 · 5 Unterlagen', html)
        self.assertIn('Jetzt senden', html)
        self.assertIn('Als Outlook-Entwürfe anlegen', html)
        self.assertIn('data-confirm="3 Mails mit 15 Unterlagen jetzt verschlüsselt senden?"', html)
        self.assertIn('Eingrenzen', html)
        self.assertIn('Nachricht bearbeiten', html)
        self.assertIn('Beispielpaket herunterladen', html)
        # No mandatory check mark and no confirmation per manager.
        self.assertNotIn('type="checkbox"', html)
        self.assertNotIn('retry_confirmed', html)
        self.assertNotIn('name="checked"', html)
        self.assertNotIn('Angehalten', html)
        self.assertEqual(self.mails.calls, [])
        self.assertEqual(self.count('word_dispatch_packages'), 0)
        self.assertEqual(self.count('hr_dispatch_runs'), 0)

    def test_package_prepared_on_the_earlier_page_is_never_sent_twice(self):
        _batch, ids = dispatch_packages.prepare(self.db, self.cycle_id, manager_pns=['111116'],
                                                template_paths=self.paths, output_dir=self.root / 'word_dispatch')
        html = self.page()
        # Never handed to Outlook: its documents are ready again and go with the run, once.
        self.assertNotIn('bisherigen Versandseite', html)
        self.assertIn('Bereit: 3 Führungskräfte, 15 Unterlagen', html)
        self.begin('send')
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_mail_deliveries WHERE package_id=?',
                                         (ids[0],)).fetchone()[0], 0)

    def test_navigation_and_links_lead_to_the_new_page(self):
        response = self.client.get('/arbeit/versandetappen')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith(self.url))
        # «Versand» is step 3 of the cycle page, one click from the menu.
        start = self.client.get('/start').get_data(as_text=True)
        self.assertIn('href="/durchlauf"', start)
        self.assertIn(f'href="{self.url}"', self.client.get('/durchlauf').get_data(as_text=True))
        plan = self.client.get('/durchlauf', query_string={'cycle_id': self.cycle_id})
        self.assertIn(f'href="{self.url}"', plan.get_data(as_text=True))
        # The ledger stays; the earlier dispatch page leads to «Versand».
        self.assertEqual(self.client.get('/versand', query_string={'view': 'overview'}).status_code, 200)
        response = self.client.get('/versand', query_string={'cycle_id': self.cycle_id})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith(f'/arbeit/versandetappen?cycle_id={self.cycle_id}'))

    def test_task_list_leads_regular_dispatch_to_the_page(self):
        from webapp.hr_routes import task_link
        self.mails.failures[1] = OutlookUnavailableError('Outlook fehlt.')
        self.begin('send')
        package = self.deliveries()[0]['id']
        with self.app.test_request_context('/arbeit'):
            self.assertEqual(task_link({'target': 'dispatch', 'record_id': package, 'cycle_id': self.cycle_id}),
                             self.url)

    def test_sample_and_preview_register_nothing(self):
        response = self.client.get(self.url + '/beispiel', query_string={'beispiel': '111117'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response.headers['Content-Disposition'])
        self.assertIn('111117', response.headers['Content-Disposition'])
        with ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(len([name for name in archive.namelist() if name.startswith(('Rückblick', 'Ausblick'))]), 5)
        response = self.post('/vorschau', preview_manager_pn='111118', subject_template='Unterlagen {years}',
                             body_template='{greeting}\n\nBitte bis {review_due} zurück an {sender_email}.')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['subject'], 'Unterlagen 2025/2026')
        self.assertIn('Rufname8', response.json['body_html'])
        self.assertIn('Unterlagen dieser Versandetappe', response.json['body_html'])
        self.assertIn('Rufname8 Nachname8', response.json['recipient'])
        response = self.post('/vorschau', body_template='{greeting} {liste}')
        self.assertEqual(response.status_code, 400)
        self.assertIn('{liste}', response.json['error'])
        self.assertEqual(self.count('word_dispatch_packages'), 0)
        self.assertEqual(self.count('hr_dispatch_runs'), 0)
        self.assertEqual(self.mails.calls, [])


class SendTest(RunFixture):
    def test_everything_ready_goes_out_with_one_confirmation(self):
        with self.db:  # far enough away: the dispatch sets no new deadline
            self.db.execute("UPDATE document_obligations SET due_date='2999-01-31'")
        html = self.begin('send')
        self.assertEqual([call['method'] for call in self.mails.calls], ['send'] * 3)
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)
        self.assertIn('Versand beendet.', html)
        self.assertIn('3 Mails gesendet (15 Unterlagen).', html)
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])
        call = self.mails.calls[0]
        self.assertEqual(call['sender_email'], SENDER)
        self.assertEqual(call['subject'], 'MD-Unterlagen Durchlauf 2025/2026')
        self.assertIn('Der jährliche Mitarbeitenden-Dialog steht an.', call['body_html'])
        self.assertIn('Unterlagen dieser Versandetappe', call['body_html'])
        # One stage key for the whole run; each package documents its run.
        manifests = [json.loads(row[0]) for row in self.db.execute('SELECT manifest_json FROM word_dispatch_packages')]
        self.assertEqual(len({manifest['stage_key'] for manifest in manifests}), 1)
        self.assertEqual({manifest['dispatch_run_id'] for manifest in manifests}, {1})
        # Visible as sent for part_delivery, the reminders and the next run.
        self.assertEqual(set(self.covered().values()), {'sent_confirmed'})
        from webapp.services import reminder_batches
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2020-01-31'")
        reminded = reminder_batches.plan(self.db, self.cycle_id)
        self.assertEqual((reminded['messages'], reminded['documents']), (3, 15))
        self.assertNotIn('not_delivered', {row['reason'] for row in reminded['excluded']})
        self.assertEqual(self.plan()['messages'], 0)
        self.assertIn('Zurzeit ist nichts bereit zum Versand.', self.page())
        audit = [json.loads(row[0]) for row in self.db.execute(
            "SELECT details_json FROM audit_log WHERE action LIKE 'dispatch_run%' ORDER BY id")]
        self.assertEqual(audit[0], {'mode': 'send', 'cycle_id': self.cycle_id, 'managers': 3, 'documents': 15,
                                    'held': {}, 'limited': False, 'edited': False})
        text = json.dumps(audit, ensure_ascii=False)
        for secret in ('Rufname', '@example', '.zip', 'person-', str(self.root)):
            self.assertNotIn(secret, text)

    def test_logs_hold_no_names_or_paths(self):
        with patch.object(stages, 'create_word_package', side_effect=ValueError('Rufname6 /pfad/datei.zip')):
            with self.assertLogs('webapp.services.dispatch_runs', level='WARNING') as logs:
                runs_id = runs.start(self.db, self.cycle_id, mode='send', sender_email=SENDER, request_key='log',
                                     template_paths=self.paths)
                runs.step(self.db, runs_id, template_paths=self.paths, output_dir=self.root / 'out', adapter=self.mails)
        text = ' '.join(logs.output)
        for secret in ('Rufname', '/pfad', '.zip', '1111'):
            self.assertNotIn(secret, text)

    def test_drafts_are_confirmed_together(self):
        html = self.begin('draft')
        self.assertEqual([call['method'] for call in self.mails.calls], ['draft'] * 3)
        self.assertIn('3 Entwürfe in Outlook angelegt (15 Unterlagen).', html)
        self.assertIn('Entwürfe in Outlook: 3', html)
        self.assertIn('Alle 3 Entwürfe sind versendet', html)
        self.assertIn('Entwürfe verworfen', html)
        self.assertNotIn('type="checkbox"', html)
        self.assertEqual({row['status'] for row in self.deliveries()}, {'draft_created'})
        self.assertEqual(self.plan()['messages'], 0)
        ids = [str(row['id']) for row in self.deliveries()]
        html = self.post('/entwuerfe', outcome='sent', package_id=ids).get_data(as_text=True)
        self.assertIn('3 Entwürfe als versendet vermerkt.', html)
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])
        self.assertNotIn('Entwürfe in Outlook', html)
        self.assertEqual(len(self.mails.calls), 3)

    def test_discarded_drafts_are_ready_again(self):
        self.begin('draft')
        ids = [str(row['id']) for row in self.deliveries()]
        self.post('/entwuerfe', outcome='discarded', package_id=ids[:2])
        self.assertEqual(sorted(row['status'] for row in self.deliveries()), ['cancelled', 'cancelled', 'draft_created'])
        self.assertEqual(self.plan()['messages'], 2)
        # A draft confirmed with the next click is only one HR saw.
        html = self.post('/entwuerfe', outcome='sent', package_id=ids[:2]).get_data(as_text=True)
        self.assertIn('keine offenen Entwürfe mehr', html)
        self.begin('send')
        self.assertEqual(self.sent(), ['111116', '111117'])

    def test_limit_to_a_manager_or_an_area(self):
        self.assertIn('Eingegrenzt auf 1 Führungskraft', self.page('?manager_pn=111117'))
        self.assertIn('Bereit: 1 Führungskraft, 5 Unterlagen', self.page('?manager_pn=111117'))
        self.begin('send', manager_pn='111117')
        self.assertEqual(self.mails.recipients(), [MANAGERS[1]])
        self.assertEqual(self.plan()['messages'], 2)
        area = self.plan(limit=runs.scope(['abt2']))
        self.assertTrue(area['groups'])
        self.assertTrue(all(part['form_org_unit'] == 'abt2' for group in area['groups'] for part in group['parts']))
        self.begin('send', org_unit='abt2')
        self.assertFalse(self.plan(limit=runs.scope(['abt2']))['groups'])
        self.assertTrue(self.plan()['groups'])

    def test_same_confirmation_starts_one_run(self):
        self.begin('send', key='einmal')
        self.begin('send', key='einmal')
        self.assertEqual(self.count('hr_dispatch_runs'), 1)
        self.assertEqual(len(self.mails.calls), 3)
        self.assertEqual(runs.start(self.db, self.cycle_id, mode='send', sender_email=SENDER, request_key='einmal',
                                    template_paths=self.paths), 1)
        # While a run goes on, no second one starts.
        self.mails.failures[4] = OutlookUnavailableError('Outlook fehlt.')
        with self.db:
            self.db.execute("UPDATE word_mail_deliveries SET status='cancelled'")
        self.begin('send', key='zweiter')
        with self.assertRaisesRegex(ValueError, 'läuft bereits'):
            runs.start(self.db, self.cycle_id, mode='send', sender_email=SENDER, request_key='dritter',
                       template_paths=self.paths)

    def test_sandbox_blocks_the_run(self):
        self.app.config['HR_REVIEW_SANDBOX'] = True
        response = self.client.post(self.url + '/start', data={'csrf_token': self.csrf, 'mode': 'send',
                                                                'request_key': 'test'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.mails.calls, [])
        self.assertEqual(self.count('hr_dispatch_runs'), 0)
        self.assertEqual(self.client.post(self.url + '/weiter', data={'csrf_token': self.csrf, 'run_id': 1}).status_code,
                         403)


class HeldTest(RunFixture):
    def test_manager_without_address_holds_only_their_documents(self):
        with self.db:
            self.db.execute("UPDATE employees SET email='' WHERE pn='111117'")
        with self.assertRaisesRegex(ValueError, 'E-Mail-Adresse'):
            dispatch_packages.plan(self.db, self.cycle_id, manager_pns=['111116', '111117'], template_paths=self.paths)
        html = self.page()
        self.assertIn('Bereit: 2 Führungskräfte, 10 Unterlagen', html)
        self.assertIn('Angehalten: 5 Unterlagen', html)
        self.assertIn('Keine Mailadresse der Führungskraft: 5 Unterlagen', html)
        self.assertIn('Rufname7 Nachname7 · 5 Unterlagen', html)
        self.assertIn('href="/mitarbeitende/111117#team"', html)
        html = self.begin('send')
        self.assertEqual(sorted(self.mails.recipients()), [MANAGERS[0], MANAGERS[2]])
        self.assertIn('5 Unterlagen angehalten: Keine Mailadresse der Führungskraft.', html)
        with self.db:
            self.db.execute("UPDATE employees SET email='person-111117@example.invalid' WHERE pn='111117'")
        self.assertEqual([group['manager_pn'] for group in self.plan()['groups']], ['111117'])
        self.begin('send')
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])

    def test_conversation_without_manager_holds_only_its_documents(self):
        part = self.part('111113')
        with self.db:
            self.db.execute("UPDATE dialog_cases SET manager_pn='999999' WHERE case_id=?", (part['case_id'],))
        with self.assertRaisesRegex(ValueError, 'Führungskraft fehlt'):
            stages.inventory(self.db, self.cycle_id)
        html = self.page()
        self.assertIn('Bereit: 3 Führungskräfte, 13 Unterlagen', html)
        self.assertIn('Keine zuständige Führungskraft: 2 Unterlagen', html)
        self.assertIn('Rufname3 Nachname3 · 2 Unterlagen', html)
        self.assertIn(f'href="/arbeit/dialogteile/{part["case_id"]}/review"', html)
        self.begin('send')
        self.assertEqual(len(self.mails.calls), 3)
        self.assertEqual(sum(item['documents'] for item in self.items()), 13)
        with self.db:
            self.db.execute("UPDATE dialog_cases SET manager_pn='111116' WHERE case_id=?", (part['case_id'],))
        current = self.plan()
        self.assertEqual([(group['manager_pn'], len(group['parts'])) for group in current['groups']], [('111116', 2)])
        self.begin('send')
        self.assertEqual(len(self.mails.calls), 4)
        self.assertEqual(set(self.covered().values()), {'sent_confirmed'})

    def test_assigned_part_goes_out_while_its_sibling_waits_for_a_manager(self):
        part = self.part('111113')
        current = parts.resolve(self.db, part['case_id'], 'review')
        parts.assign(self.db, part['case_id'], kind='review', manager_pn='111116', form_org_source='employee',
                     period_start=current['period_start'], period_end=current['period_end'],
                     expected_revision=current['responsibility_revision'],
                     reason='Rückblick ausdrücklich zugeordnet')
        with self.db:
            self.db.execute("UPDATE dialog_cases SET manager_pn='999999' WHERE case_id=?", (part['case_id'],))
        html = self.page()
        self.assertIn('Bereit: 3 Führungskräfte, 14 Unterlagen', html)
        self.assertIn('Keine zuständige Führungskraft: 1 Unterlage', html)
        html = self.begin('send')
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])
        self.assertEqual([item['status'] for item in self.items()], ['sent_confirmed'] * 3)
        self.assertEqual(sum(item['documents'] for item in self.items()), 14)
        self.assertEqual(self.covered_kinds(part['case_id']), {'review'})

    def test_contradiction_holds_only_the_person(self):
        issue = self.conflict('111113')
        with self.assertRaisesRegex(ValueError, 'SAP-Zuordnungskonflikte'):
            dispatch_packages.plan(self.db, self.cycle_id, manager_pns=['111116'], template_paths=self.paths)
        html = self.page()
        self.assertIn('Widerspruch in den Stammdaten: 2 Unterlagen', html)
        self.assertIn('Rufname3 Nachname3 · 2 Unterlagen', html)
        self.assertIn('Widerspruch ansehen', html)
        self.begin('send')
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)
        package = json.loads(self.db.execute("SELECT manifest_json FROM word_dispatch_packages WHERE manager_pn='111116'")
                             .fetchone()[0])
        self.assertEqual(len(package['documents']), 3)
        with self.db:
            self.db.execute("UPDATE sap_import_issues SET status='resolved' WHERE id=?", (issue,))
        self.assertEqual([(group['manager_pn'], len(group['parts'])) for group in self.plan()['groups']], [('111116', 2)])
        self.begin('send')
        self.assertEqual(set(self.covered().values()), {'sent_confirmed'})

    def test_open_decision_in_the_sap_comparison_holds_only_the_person(self):
        import pandas as pd
        from tests import test_sap_staging as sap_fixtures
        from webapp.services import sap_actions, sap_overview
        # 111113 is in the file twice, with two managers: a contradiction that waits for HR.
        frame = sap_fixtures.SapStagingTest.frame(self)
        copy = frame[frame['ID_NO_ZERO'].astype(str) == '111113'].copy()
        copy['Dir. Vorgesetzter (PN)'] = '111118'
        sap_fixtures.SapStagingTest.preview(self, pd.concat([frame, copy], ignore_index=True))
        rows = sap_overview.classify(self.db, sap_overview.open_rows(self.db))[sap_overview.CONFLICT]
        waiting = {row['person_number'] for row in rows}
        self.assertIn('111113', waiting)
        current = self.plan()
        held = [part for part in current['held'] if part['reason'] == 'decision_open']
        self.assertEqual({part['employee_pn'] for part in held}, waiting)
        self.assertEqual({part['group'] for part in held}, {'conflict'})
        self.assertFalse(any(part['employee_pn'] in waiting for group in current['groups'] for part in group['parts']))
        self.assertEqual(current['documents'] + len(held), 15)
        html = self.page()
        self.assertIn(f'Offener Entscheid im Stammdaten-Abgleich: {len(held)} Unterlagen', html)
        self.assertIn('href="/stammdaten/abgleich#gruppe-conflict"', html)
        self.begin('send')
        self.assertEqual(sum(item['documents'] for item in self.items()), 15 - len(held))
        # Once decided, their documents go along with the next run.
        result = sap_actions.decide(self.db, 'conflict', [sap_actions.Entry(row['id'], row['revision'], 'keep')
                                                          for row in rows])
        self.assertEqual(result.decided, len(rows))
        current = self.plan()
        self.assertEqual((current['documents'], current['held']), (len(held), []))
        self.begin('send')
        self.assertEqual(set(self.covered().values()), {'sent_confirmed'})

    def test_contradiction_of_a_manager_holds_their_documents(self):
        self.conflict('111117')
        current = self.plan()
        # Their own documents, and those about them as an employee (to 111118).
        self.assertTrue(all(part['manager_pn'] == '111117' or part['employee_pn'] == '111117'
                            for part in current['held']))
        self.assertEqual(len([part for part in current['held'] if part['manager_pn'] == '111117']), 5)
        self.assertEqual(len(current['held']), 7)
        self.assertEqual([group['manager_pn'] for group in current['groups']], ['111116', '111118'])

    def test_global_obstacles_hold_everything_with_one_message(self):
        self.paths['review'] = str(self.root / 'fehlt.docx')
        html = self.page()
        self.assertEqual(html.count('Word-Vorlage fehlt: Rückblick.'), 1)
        self.assertNotIn('Jetzt senden', html)
        with self.assertRaisesRegex(ValueError, 'Word-Vorlage fehlt'):
            runs.start(self.db, self.cycle_id, mode='send', sender_email=SENDER, request_key='v',
                       template_paths=self.paths)
        self.paths['review'] = str(self.root / 'review.docx')
        self.app.config['HR_MAILBOX_EMAIL'] = ''
        html = self.page()
        self.assertEqual(html.count('Bitte die HR-Absenderadresse lokal konfigurieren.'), 1)
        self.assertNotIn('Jetzt senden', html)
        self.app.config['HR_MAILBOX_EMAIL'] = SENDER
        with package_lock(Path(self.app.config['DATABASE']).with_suffix('.dispatch')):
            html = self.begin('send')
        self.assertIn('Ein anderer Outlook-Vorgang läuft gerade.', html)
        self.assertEqual(self.mails.calls, [])
        self.proceed()
        self.assertEqual(len(self.mails.calls), 3)


class FailureTest(RunFixture):
    def test_failing_package_holds_up_nobody_else(self):
        from webapp.services.word_packages import create_word_package

        def fail_for_one(*args, **values):
            if values['manager_pn'] == '111117':
                raise ValueError('synthetischer Fehler')
            return create_word_package(*args, **values)

        with patch.object(stages, 'create_word_package', side_effect=fail_for_one):
            html = self.begin('send')
        self.assertEqual(sorted(self.mails.recipients()), [MANAGERS[0], MANAGERS[2]])
        self.assertIn('1 nicht gesendet.', html)
        self.assertIn('Erneut versuchen', html)
        self.assertNotIn('retry_confirmed', html)
        self.assertEqual(runs.active(self.db)['pause_code'], 'failed')
        self.assertEqual(self.items()[1]['error_code'], 'package_error')
        self.assertEqual(list((self.root / 'data' / 'word_dispatch').glob('WORD-RUN-*/*/*.zip')).__len__(), 2)
        html = self.proceed()
        self.assertIn('Versand beendet.', html)
        self.assertIn('3 Mails gesendet (15 Unterlagen).', html)
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)

    def test_retry_sends_only_the_missing_with_a_new_package_and_never_twice(self):
        self.mails.failures[2] = OutlookUnavailableError('Outlook ist nicht gestartet.')
        html = self.begin('send')
        self.assertIn('Outlook ist nicht erreichbar.', html)
        self.assertEqual(self.sent(), ['111116'])
        failed = next(row for row in self.deliveries() if row['status'] == 'failed')
        self.assertEqual(failed['error_message'], 'Outlook nicht erreichbar')
        # The data of the manager not reached changes before the retry: a new package is made.
        with self.db:
            self.db.execute("UPDATE employees SET position='Neue Funktion' WHERE pn IN "
                            "(SELECT employee_pn FROM dialog_cases WHERE manager_pn=?)", (failed['manager_pn'],))
        html = self.proceed()
        self.assertIn('3 Mails gesendet (15 Unterlagen).', html)
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])
        self.assertEqual(len(self.mails.calls), 4)
        self.assertEqual([call['recipient_email'] for call in self.mails.calls].count(MANAGERS[1]), 2)
        retired = next(row for row in self.deliveries() if row['id'] == failed['id'])
        self.assertEqual((retired['status'], retired['error_message']), ('cancelled', runs.RETIRED))
        renewed = self.db.execute('''SELECT p.* FROM word_dispatch_packages p JOIN word_mail_deliveries d
            ON d.package_id=p.id WHERE p.manager_pn=? AND d.status='sent_confirmed' ''', (failed['manager_pn'],)).fetchone()
        self.assertNotEqual(renewed['id'], failed['id'])
        from webapp.services.word_dispatch import source_fingerprint
        manifest = json.loads(renewed['manifest_json'])
        self.assertEqual(renewed['source_fingerprint'],
                         source_fingerprint(self.db, cycle_id=self.cycle_id, manager_pn=renewed['manager_pn'],
                                            template_paths=self.paths, selected_parts=manifest['selected_parts']))
        self.assertEqual(set(self.covered().values()), {'sent_confirmed'})
        # Another click sends nothing more.
        self.begin('send')
        self.assertEqual(len(self.mails.calls), 4)

    def test_unclear_outcome_is_neither_sent_nor_failed_until_resolved(self):
        self.mails.failures[1] = unclear_error()
        html = self.begin('send')
        self.assertIn('Outlook meldete einen unerwarteten Fehler.', html)
        self.assertIn('In Outlook nachsehen: 1', html)
        unclear = self.items()[0]
        self.assertEqual(unclear['status'], 'processing')
        self.assertEqual(self.deliveries()[0]['status'], 'processing')
        html = self.proceed()
        self.assertIn('1 mit unklarem Ausgang', html)
        self.assertEqual(len(self.mails.calls), 3)
        self.assertEqual(self.deliveries()[0]['status'], 'processing')
        # Not offered again while unclear.
        self.assertNotIn(unclear['manager_pn'], [group['manager_pn'] for group in self.plan()['groups']])
        html = self.post('/klaeren', outcome='sent', item_id=str(unclear['id'])).get_data(as_text=True)
        self.assertIn('1 als gesendet vermerkt.', html)
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])
        self.assertEqual(self.items()[0]['error_code'], 'confirmed_by_hr')

    def test_several_unclear_released_at_once_go_with_the_next_run(self):
        self.mails.failures[1] = unclear_error()
        self.mails.failures[2] = Crash()
        self.begin('send')
        with self.assertRaises(Crash):
            self.proceed()
        self.assertEqual([row['status'] for row in self.items()], ['processing', 'processing'])
        html = self.page()
        self.assertIn('In Outlook nachsehen: 2', html)
        self.assertIn('Weiter', html)
        ids = [str(row['id']) for row in self.items()]
        html = self.post('/klaeren', outcome='not_sent', item_id=ids).get_data(as_text=True)
        self.assertIn('2 als nicht gesendet vermerkt', html)
        self.assertEqual(sorted(row['status'] for row in self.deliveries()), ['cancelled', 'cancelled'])
        # The run still going on tries them again; nobody gets a mail twice.
        self.proceed()
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])
        self.assertIsNone(runs.active(self.db))
        self.assertEqual(len(self.mails.calls), 5)

    def test_ended_run_frees_what_was_not_sent(self):
        self.mails.failures[1] = OutlookUnavailableError('Outlook ist nicht gestartet.')
        self.begin('send')
        run = runs.active(self.db)
        html = self.post('/beenden', run_id=run['id']).get_data(as_text=True)
        self.assertIn('Versand beendet.', html)
        self.assertIn('1 nicht gesendet: Outlook nicht erreichbar.', html)
        self.assertEqual([row['status'] for row in self.deliveries()], ['cancelled'])
        self.assertEqual(self.plan()['messages'], 3)
        self.begin('send')
        self.assertEqual(self.sent(), ['111116', '111117', '111118'])


class RunVolumeTest(unittest.TestCase):
    """250 managers and 2'000 documents: page, plan and a whole run in steps."""
    MANAGERS = 250
    EMPLOYEES = 750
    LIMIT_SECONDS = 300  # generous: CI machines are slow; the Word rendering is replaced

    def setUp(self):
        from tests.test_sap_rules import TakeoverFixture
        from tests.test_word_packages import synthetic_template
        TakeoverFixture.setUp(self)
        self.paths = {kind: str(self.root / f'{kind}.docx') for kind in ('review', 'outlook', 'probation')}
        for kind, prefix in [('review', 'rb'), ('outlook', 'ab'), ('probation', 'pz')]:
            synthetic_template(Path(self.paths[kind]), prefix)
        self.app.config.update(WORD_TEMPLATE_PATHS=self.paths, HR_MAILBOX_EMAIL=SENDER, DISPATCH_RUN_TIME_BUDGET=2)
        self.mails = RecordingOutlook()
        self.app.extensions[runs.ADAPTER_EXTENSION] = self.mails

    def test_volume(self):
        from tests.test_sap_rules import sap_row, workbook
        from webapp.services import cycles, sap_staging as sap
        managers = [str(740000 + index) for index in range(self.MANAGERS)]
        rows = [sap_row(pn, managers[(index - 1) // 10] if index else managers[1]) for index, pn in enumerate(managers)]
        rows += [sap_row(str(750000 + index), managers[index % self.MANAGERS]) for index in range(self.EMPLOYEES)]
        path = self.root / 'volume.xlsx'
        path.write_bytes(workbook(rows))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        self.db.commit()
        url = f'/arbeit/versandetappen/{cycle_id}'
        started = time.perf_counter()
        response = self.client.get(url)
        page_seconds = time.perf_counter() - started
        self.assertEqual(response.status_code, 200)
        self.assertIn('Bereit: 250 Führungskräfte, 2000 Unterlagen', response.text)
        with self.client.session_transaction() as session:
            csrf = session['goal_csrf']
        with patch('webapp.services.word_packages.render_word_form', return_value=b'docx'), \
                patch('webapp.services.word_packages.render_feedback_form', return_value=b'feedback'):
            started = time.perf_counter()
            response = self.client.post(url + '/start', data={'csrf_token': csrf, 'mode': 'send', 'request_key': 'v'},
                                        follow_redirects=True)
            steps = 1
            while runs.active(self.db) and steps < 100:
                run = runs.active(self.db)
                self.assertFalse(run['pause_code'], run['pause_code'])
                response = self.client.post(url + '/weiter', data={'csrf_token': csrf, 'run_id': run['id']},
                                            follow_redirects=True)
                steps += 1
            run_seconds = time.perf_counter() - started
        print(f'\nDispatch run {self.MANAGERS} managers / 2000 documents: page {page_seconds:.2f}s, '
              f'run {run_seconds:.2f}s in {steps} steps')
        self.assertGreater(steps, 1)
        self.assertIn('250 Mails gesendet (2', response.text)
        self.assertEqual(len(self.mails.calls), self.MANAGERS)
        self.assertEqual(len(set(self.mails.recipients())), self.MANAGERS)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM word_mail_deliveries WHERE status='sent_confirmed'")
                         .fetchone()[0], self.MANAGERS)
        self.assertEqual(runs.plan(self.db, cycle_id)['messages'], 0)
        self.assertLess(page_seconds, self.LIMIT_SECONDS)
        self.assertLess(run_seconds, self.LIMIT_SECONDS)


if __name__ == '__main__':
    unittest.main()
