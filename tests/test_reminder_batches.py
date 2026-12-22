"""Reminders as a batch: one encrypted mail per manager with all overdue documents of a cycle.

Invented data only (synthetic SAP sample and generated PDFs). Outlook is
replaced by a stand-in that records which method was called; no COM is used.
"""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import unittest
import uuid

from tests import test_goal_workflow as workflow_fixtures
from tests.test_return_requests import Crash, RecordingOutlook, RequestFixture, SENDER
from tests.test_return_scan_files import SCAN_SECTION, ScanFixture
from webapp.adapters.outlook import EncryptionVerificationError, OutlookUnavailableError
from webapp.services import reminder_batches as batches
from webapp.services import return_decisions as decisions
from webapp.services.outlook_lock import package_lock

PAGE = '/arbeit/erinnern'
SUBJECT = 'Mitarbeitenden-Dialog: Erinnerung an 5 überfällige Unterlage(n)'
MANAGERS = ['person-111116@example.invalid', 'person-111117@example.invalid', 'person-111118@example.invalid']


def old_reminder(db, cycle_id, manager_pn, *, status, created_at, obligations=(), verified=0):
    """A reminder of the earlier single way (table ``reminders``)."""
    with db:
        reminder = db.execute('''INSERT INTO reminders(cycle_id,manager_pn,sender_email,recipient_email,subject,body_html,
            status,encryption_flag_verified,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)''',
                              (cycle_id, manager_pn, SENDER, 'manager@example.invalid', 'Alte Erinnerung', 'Text',
                               status, verified, created_at, created_at)).lastrowid
        for obligation in obligations:
            db.execute('INSERT INTO reminder_obligations VALUES (?,?,?)', (reminder, obligation, '2020-01-31'))
    return reminder


def send_everything(db, cycle_id):
    """Every part of the cycle confirmed as sent to the manager responsible today: one package per manager.

    Reminded is only what was sent (``part_delivery.delivered``); the batch tests start from there.
    """
    documents: dict = {}
    for row in db.execute("""SELECT case_id,document_kind,manager_pn FROM hr_resolved_obligations
            WHERE cycle_id=? AND document_kind IN ('review','outlook') ORDER BY id""", (cycle_id,)):
        documents.setdefault(row['manager_pn'], []).append({'case_id': row['case_id'], 'kind': row['document_kind']})
    moment = '2019-12-01T10:00:00+00:00'
    with db:
        for manager, docs in sorted(documents.items()):
            package = db.execute('''INSERT INTO word_dispatch_packages(export_id,cycle_id,manager_pn,stored_path,sha256,
                source_fingerprint,manifest_json,created_at) VALUES (?,?,?,?,?,?,?,?)''',
                                 (f'test-sent-{cycle_id}-{manager}', cycle_id, manager, 'nicht-vorhanden.zip', '0' * 64, 'x',
                                  json.dumps({'manager_pn': manager, 'documents': docs}), moment)).lastrowid
            db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,
                created_at,updated_at) VALUES (?,?,?,?,?,'sent_confirmed',?,?)''',
                       (package, SENDER, f'person-{manager}@example.invalid', 'Test', '', moment, moment))


def ago(days):
    return (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec='seconds')


class BatchFixture(RequestFixture):
    """Three managers (111116, 111117, 111118) with five overdue parts each."""

    def setUp(self):
        RequestFixture.setUp(self)
        self.mails = RecordingOutlook()
        self.app.extensions[batches.ADAPTER_EXTENSION] = self.mails
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2020-01-31'")
        send_everything(self.db, self.cycle_id)

    def reminder_page(self, query=''):
        response = self.client.get(PAGE + '?cycle_id=' + str(self.cycle_id) + query)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def begin(self, mode='send', key=None, **values):
        values.setdefault('cycle_id', self.cycle_id)
        return self.post(PAGE + '/start', mode=mode, request_key=key or uuid.uuid4().hex,
                         **values).get_data(as_text=True)

    def proceed(self, batch_id):
        return self.post(PAGE + '/weiter', batch_id=batch_id, cycle_id=self.cycle_id).get_data(as_text=True)

    def plan(self, **values):
        return batches.plan(self.db, self.cycle_id, **values)

    def rows(self):
        return [dict(row) for row in self.db.execute('SELECT * FROM hr_reminder_messages ORDER BY id')]

    def excluded(self, **values):
        return {row['obligation_id']: row['reason'] for row in self.plan(**values)['excluded']}

    def obligation(self, case_id, kind):
        return self.db.execute('SELECT id FROM hr_resolved_obligations WHERE case_id=? AND document_kind=?',
                               (case_id, kind)).fetchone()[0]

    def body(self, recipient):
        return next(call['body_html'] for call in self.mails.calls if call['recipient_email'] == recipient)


class PlanTest(BatchFixture, unittest.TestCase):
    def test_page_shows_counts_text_preview_and_both_buttons(self):
        html = self.reminder_page()
        self.assertIn('3 Führungskräfte, 15 Unterlagen', html)
        self.assertIn('Rufname6 Nachname6 · 5 Unterlagen', html)
        self.assertIn('Rufname3 Nachname3 · Rückblick', html)
        self.assertIn('Mindestabstand', html)
        self.assertIn('value="7"', html)
        self.assertIn('Vorschau: Mail an Rufname6 Nachname6', html)
        self.assertIn(SUBJECT, html)
        self.assertIn('<p>Guten Tag Rufname6 Nachname6</p>', html)
        self.assertIn('{greeting}, {anzahl}, {aelteste_frist}, {liste}, {sender_email}', html)
        self.assertIn('Jetzt senden', html)
        self.assertIn('Als Entwürfe in Outlook ablegen', html)
        self.assertIn('dispatch.js', html)
        self.assertEqual(self.mails.calls, [])
        self.assertEqual(self.count('hr_reminder_batches'), 0)

    def test_only_after_the_deadline(self):
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2999-01-31' WHERE id IN (1,2,3)")
        current = self.plan()
        self.assertEqual((current['messages'], current['documents']), (3, 12))
        self.assertNotIn(1, {part['obligation_id'] for group in current['groups'] for part in group['parts']})

    def test_every_reason_to_leave_out(self):
        requested = self.missing('first', '111113', '111116')
        RequestFixture.start(self, 'draft')
        self.stage('open', pn='111112', manager='111116')
        with self.db:
            self.db.execute("UPDATE employees SET email='' WHERE pn='111117'")
        old_reminder(self.db, self.cycle_id, '111118', status='draft_created', created_at='2020-01-01',
                     obligations=[11], verified=1)
        reasons = self.excluded()
        self.assertEqual(reasons[self.obligation('2025-111116-111113', 'review')], 'requested')
        self.assertEqual(reasons[3], 'pending_intake')
        self.assertEqual(reasons[8], 'pending_intake')
        self.assertEqual(reasons[11], 'legacy_open')
        self.assertEqual({reasons[value] for value in (6, 7, 9, 10)}, {'no_email'})
        current = self.plan()
        self.assertEqual([group['manager_pn'] for group in current['groups']], ['111116', '111118'])
        self.assertEqual(sorted(part['obligation_id'] for part in current['groups'][0]['parts']), [1, 2, 5])
        self.assertIsNotNone(requested)
        html = self.reminder_page()
        self.assertIn('2 Führungskräfte, 7 Unterlagen', html)
        for text in ('Nachforderung läuft: 1 Unterlage', 'Offener Eingang zu dieser Person: 2 Unterlagen',
                     'Frühere Erinnerung nicht bestätigt: 1 Unterlage',
                     'Keine Mailadresse der Führungskraft: 4 Unterlagen'):
            self.assertIn(text, html)

    def test_recent_and_unclear_leave_out_the_manager(self):
        old_reminder(self.db, self.cycle_id, '111117', status='sent_confirmed', created_at=ago(3))
        old_reminder(self.db, self.cycle_id, '111118', status='sent_confirmed', created_at=ago(10))
        self.assertEqual(set(self.excluded().values()), {'recent'})
        self.assertEqual(len(self.excluded()), 5)
        self.assertEqual(self.excluded(gap_days=0), {})
        self.assertEqual(len(self.excluded(gap_days=11)), 10)
        self.assertIn('Kürzlich erinnert: 5 Unterlagen', self.reminder_page())
        self.assertIn('3 Führungskräfte', self.reminder_page('&abstand=0'))
        self.assertIn('ganzen Tagen', self.reminder_page('&abstand=x'))
        # A mail with an unclear outcome holds the manager back, whatever the gap.
        self.mails.failures[1] = Crash()
        batch_id = batches.start(self.db, self.cycle_id, mode='send', sender_email=SENDER, request_key='k',
                                 gap_days=0)
        with self.assertRaises(Crash):
            batches.step(self.db, batch_id, adapter=self.mails)
        batches.end(self.db, batch_id)
        unclear = self.rows()[0]['manager_pn']
        self.assertEqual({reason for obligation, reason in self.excluded(gap_days=0).items()}, {'unclear'})
        self.assertIn('Früherer Sendestand unklar: 5 Unterlagen', self.reminder_page('&abstand=0'))
        self.assertTrue(all(row['manager_pn'] == unclear for row in self.plan(gap_days=0)['excluded']))

    def test_open_intake_holds_back_the_person_hr_named_not_the_one_of_the_file_name(self):
        from webapp.services import return_clarifications as clarifications
        item = self.stage('named', pn='', manager='111116', filename='Rückblick_2025_Nachname2_111112.pdf')

        def held():
            people = {row['person'] for row in self.plan()['excluded'] if row['reason'] == 'pending_intake'}
            return sorted(people)

        self.assertEqual(held(), ['Rufname2 Nachname2'])
        # HR says in the line that the document is of another person; the intake stays open until taken over.
        clarifications.store(self.db, item, 'person_number', '111113')
        self.assertEqual(self.db.execute('SELECT status FROM word_pdf_imports WHERE id=?', (item,)).fetchone()[0],
                         'pending')
        self.assertEqual(held(), ['Rufname3 Nachname3'])

    def test_open_intake_without_person_holds_back_nobody(self):
        self.letter()
        self.assertEqual(self.excluded(), {})
        self.assertEqual(self.plan()['messages'], 3)

    def test_independent_of_the_return_rules_setting(self):
        self.missing('first', '111113', '111116')
        RequestFixture.start(self, 'send')
        for mode in ('off', 'propose', 'apply'):
            decisions.set_mode(self.db, mode)
            with self.subTest(mode=mode):
                self.assertEqual(self.excluded(), {4: 'requested'})


class SendTest(BatchFixture, unittest.TestCase):
    def test_one_mail_per_manager_sent_encrypted_without_single_confirmation(self):
        html = self.begin('send')
        self.assertEqual([call['method'] for call in self.mails.calls], ['send'] * 3)
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)
        call = next(call for call in self.mails.calls if call['recipient_email'] == MANAGERS[0])
        self.assertEqual((call['sender_email'], call['subject'], call['attachments']), (SENDER, SUBJECT, []))
        body = call['body_html']
        self.assertTrue(body.startswith('<p>Guten Tag Rufname6 Nachname6</p>'))
        self.assertIn('Die älteste Frist war am 31.01.2020.', body)
        self.assertIn('<p><strong>Diese Rückblicke fehlen noch</strong></p><ul><li>Rufname1 Nachname1 · abt1 · '
                      'Frist 31.01.2020 – PDF ausstehend.</li>', body)
        self.assertIn('<strong>Diese Ausblicke fehlen noch</strong>', body)
        self.assertIn(SENDER, body)
        self.assertIn('S/MIME-verschlüsselt', body)
        self.assertTrue(body.endswith('<p>Freundliche Grüsse<br>Human Resources</p>'))
        self.assertIn('Erinnern beendet.', html)
        self.assertIn('3 Mails gesendet (15 Unterlagen).', html)
        self.assertEqual({row['status'] for row in self.rows()}, {'sent_confirmed'})
        self.assertEqual(self.count('hr_reminder_message_parts'), 15)
        # Counted as reminded: the next plan leaves everybody out for the gap, without any confirmation.
        self.assertEqual(set(self.excluded().values()), {'recent'})
        self.assertIn('Kürzlich erinnert: 15 Unterlagen', self.reminder_page())
        audit = [json.loads(row[0]) for row in self.db.execute(
            "SELECT details_json FROM audit_log WHERE action LIKE 'reminder_batch%' ORDER BY id")]
        self.assertEqual(audit[0], {'mode': 'send', 'cycle_id': self.cycle_id, 'messages': 3, 'documents': 15,
                                    'excluded': {}, 'gap_days': 7, 'edited': False})
        self.assertNotIn('Rufname', json.dumps(audit, ensure_ascii=False))
        self.assertNotIn('example.invalid', json.dumps(audit, ensure_ascii=False))
        # The part pages show the reminder.
        self.assertNotIn('Noch nicht erinnert', self.client.get(f'/arbeit/jahresabschluss/{self.cycle_id}').get_data(
            as_text=True).split('Rufname3 Nachname3')[1].split('</section>')[0])

    def test_drafts_count_as_reminded(self):
        html = self.begin('draft')
        self.assertEqual([call['method'] for call in self.mails.calls], ['draft'] * 3)
        self.assertIn('3 Entwürfe (15 Unterlagen) liegen in Outlook und müssen dort noch gesendet werden. '
                      'Die Führungskräfte gelten als erinnert.', html)
        self.assertEqual({row['status'] for row in self.rows()}, {'draft_created'})
        self.assertEqual({row['outlook_entry_id'] for row in self.rows()}, {'entry-1', 'entry-2', 'entry-3'})
        self.assertEqual(self.plan()['messages'], 0)

    def test_edited_text_arrives_and_invalid_text_is_refused(self):
        html = self.begin('send', subject_template='Bitte nachreichen', body_template='Hallo {sender_email}')
        self.assertIn('Im Text fehlt der Platzhalter {liste}', html)
        self.assertIn('Hallo {sender_email}', html)
        self.assertIn('Ungültiger Platzhalter im Mailtext: {name}',
                      self.begin('send', body_template='{greeting}\n\n{liste}\n\n{name}'))
        self.assertIn('Der Platzhalter {liste} gehört in den Text', self.begin('send', subject_template='{liste}'))
        self.assertIn('Ungültiger Platzhalter', self.begin('send', body_template='{liste} {greeting.x}'))
        self.assertIn('Bitte «Jetzt senden»', self.begin('immer'))
        self.assertIn('ganzen Tagen', self.begin('send', gap_days='-1'))
        self.assertEqual((self.mails.calls, self.count('hr_reminder_batches')), ([], 0))
        response = self.client.post(PAGE + '/vorschau', data={'csrf_token': self.csrf, 'cycle_id': self.cycle_id,
                                                              'subject_template': 'X', 'body_template': 'ohne'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('{liste}', response.get_json()['error'])
        response = self.client.post(PAGE + '/vorschau', data={
            'csrf_token': self.csrf, 'cycle_id': self.cycle_id, 'subject_template': '{anzahl} offen, {greeting}',
            'body_template': '{liste}\n\nAn {sender_email} bis {aelteste_frist}'})
        self.assertEqual(response.get_json()['subject'], '5 offen, Guten Tag Rufname6 Nachname6')
        self.begin('send', subject_template='{anzahl} offen', body_template='{greeting}\n\n{liste}\n\nAn {sender_email}')
        call = self.mails.calls[0]
        self.assertEqual(call['subject'], '5 offen')
        self.assertTrue(call['body_html'].startswith('<p>Guten Tag '))
        self.assertTrue(call['body_html'].endswith('<p>An ' + SENDER + '</p>'))
        audit = self.db.execute("SELECT details_json FROM audit_log WHERE action='reminder_batch_started'").fetchone()
        self.assertTrue(json.loads(audit[0])['edited'])

    def test_gap_is_kept_and_zero_allows_a_new_reminder(self):
        self.begin('send')
        self.assertIn('Es gibt niemanden zu erinnern.', self.begin('send'))
        self.assertEqual(len(self.mails.calls), 3)
        self.begin('draft', gap_days='0')
        self.assertEqual(len(self.mails.calls), 6)
        start = self.db.execute("SELECT details_json FROM audit_log WHERE action='reminder_batch_started' "
                                'ORDER BY id DESC').fetchone()
        self.assertEqual(json.loads(start[0])['gap_days'], 0)

    def test_requested_part_is_not_in_the_mail(self):
        self.missing('first', '111113', '111116')
        RequestFixture.start(self, 'send')
        self.begin('send')
        body = self.body(MANAGERS[0])
        lines = [line for line in body.split('<li>') if 'Rufname3' in line]
        self.assertEqual(len(lines), 1)
        self.assertIn('Diese Ausblicke fehlen noch</strong></p><ul><li>Rufname1', body)
        self.assertEqual(self.db.execute('''SELECT COUNT(*) FROM hr_reminder_message_parts WHERE obligation_id=4''')
                         .fetchone()[0], 0)

    def test_open_intake_leaves_out_only_that_person(self):
        self.stage('open', pn='111112', manager='111116')
        html = self.begin('send')
        self.assertEqual(len(self.mails.calls), 3)
        self.assertNotIn('Rufname2', ' '.join(call['body_html'] for call in self.mails.calls))
        self.assertIn('2 Unterlagen ausgelassen: Offener Eingang zu dieser Person.', html)

    def test_scan_after_the_deadline_is_asked_for_in_the_same_mail(self):
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='scan_pending' WHERE id=4")
        self.begin('send')
        body = self.body(MANAGERS[0])
        self.assertIn(f'<p><strong>{SCAN_SECTION}</strong></p><ul><li>Rufname3 Nachname3 · abt1 · Frist 31.01.2020 – '
                      'PDF bereits eingegangen; bitte nur den vollständigen unterschriebenen Scan nachreichen.</li></ul>',
                      body)


class StepTest(BatchFixture, unittest.TestCase):
    def test_steps_with_limit_go_on_and_send_each_mail_once(self):
        self.app.config['REMINDER_BATCH_LIMIT'] = 1
        html = self.begin('send')
        self.assertEqual(len(self.mails.calls), 1)
        self.assertIn('data-auto-continue', html)
        self.assertIn('Versand der Erinnerungen läuft', html)
        self.assertIn('Erinnerungen werden erstellt: 1 Mail bisher gesendet.', html)
        batch_id = batches.active(self.db)['id']
        for _ in range(2):
            html = self.proceed(batch_id)
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)
        self.assertIn('3 Mails gesendet (15 Unterlagen).', html)
        self.assertIn('bereits beendet', self.proceed(batch_id))
        self.assertEqual(len(self.mails.calls), 3)

    def test_time_budget(self):
        self.app.config['REMINDER_BATCH_TIME_BUDGET'] = 0
        self.begin('draft')
        self.assertEqual(len(self.mails.calls), 1)
        self.assertIsNotNone(batches.active(self.db))

    def test_double_click_and_second_window_create_nothing_twice(self):
        self.app.config['REMINDER_BATCH_LIMIT'] = 1
        self.begin('send', key='same')
        html = self.begin('send', key='same')
        # The same confirmation goes on with its batch instead of starting another.
        self.assertEqual(self.count('hr_reminder_batches'), 1)
        self.assertEqual(len(set(self.mails.recipients())), len(self.mails.calls))
        html = self.begin('send', key='other')
        self.assertIn('Ein Versand der Erinnerungen läuft bereits.', html)
        self.assertEqual(self.count('hr_reminder_batches'), 1)
        batch_id = batches.active(self.db)['id']
        with package_lock(Path(self.app.config['DATABASE']).with_suffix('.reminders')):
            html = self.proceed(batch_id)
        self.assertIn('in einem anderen Fenster', html)
        calls = len(self.mails.calls)
        with package_lock(Path(self.app.config['DATABASE']).with_suffix('.dispatch')):
            html = self.proceed(batch_id)
        self.assertIn('Ein anderer Outlook-Vorgang läuft gerade.', html)
        self.assertIn('data-auto-continue="5000"', html)
        self.assertEqual(len(self.mails.calls), calls)
        self.assertEqual(self.rows()[-1]['error_code'], '')
        while batches.active(self.db):
            self.proceed(batch_id)
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)

    def test_interrupted_batch_is_continued_without_a_second_mail(self):
        self.mails.failures[2] = Crash()
        batch_id = batches.start(self.db, self.cycle_id, mode='send', sender_email=SENDER, request_key='k')
        with self.assertRaises(Crash):
            batches.step(self.db, batch_id, adapter=self.mails)
        self.assertEqual([row['status'] for row in self.rows()], ['sent_confirmed', 'processing'])
        html = self.reminder_page()
        self.assertIn('Versand der Erinnerungen läuft', html)
        self.assertIn('Ausgang unklar: 1', html)
        self.mails.failures.clear()
        self.proceed(batch_id)
        self.assertEqual(len(self.mails.calls), 3)
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)
        self.assertIsNone(batches.active(self.db))
        unclear = self.rows()[1]
        self.assertEqual(unclear['status'], 'processing')
        html = self.post(PAGE + '/klaeren', outcome='sent', message_id=unclear['id']).get_data(as_text=True)
        self.assertIn('1 als erinnert vermerkt.', html)
        self.assertEqual(self.rows()[1]['status'], 'sent_confirmed')
        html = self.post(PAGE + '/klaeren', outcome='not_sent', message_id=unclear['id']).get_data(as_text=True)
        self.assertIn('nicht mehr offen', html)

    def test_hr_can_end_a_batch(self):
        self.app.config['REMINDER_BATCH_LIMIT'] = 1
        self.begin('send')
        batch_id = batches.active(self.db)['id']
        html = self.post(PAGE + '/beenden', batch_id=batch_id, cycle_id=self.cycle_id).get_data(as_text=True)
        self.assertIn('1 Mail gesendet (5 Unterlagen).', html)
        self.assertIn('beendet, bevor alle', html)
        self.assertIsNone(batches.active(self.db))
        self.assertEqual(self.plan()['messages'], 2)


class FailureTest(BatchFixture, unittest.TestCase):
    def test_outlook_not_reachable_holds_the_batch(self):
        self.mails.failures[1] = OutlookUnavailableError('Outlook fehlt')
        html = self.begin('send')
        self.assertEqual(len(self.mails.calls), 1)
        self.assertIn('Outlook ist nicht erreichbar. Der Versand der Erinnerungen ist angehalten.', html)
        self.assertNotIn('data-auto-continue', html)
        self.assertEqual([(row['status'], row['error_code']) for row in self.rows()], [('failed', 'outlook_unavailable')])
        batch = batches.active(self.db)
        self.assertEqual(batch['pause_code'], 'outlook_unavailable')
        # Outlook is back: «Weiter» tries the failed mail again and the others, each once.
        self.mails.failures.clear()
        html = self.proceed(batch['id'])
        self.assertEqual(len(self.mails.calls), 4)
        self.assertEqual(sorted(self.mails.recipients()[1:]), MANAGERS)
        self.assertIn('3 Mails gesendet (15 Unterlagen).', html)
        self.assertNotIn('fehlgeschlagen', html)

    def test_safe_failure_ended_batch_is_a_candidate_again(self):
        self.mails.failures[1] = OutlookUnavailableError('Outlook fehlt')
        self.begin('send')
        self.post(PAGE + '/beenden', batch_id=batches.active(self.db)['id'], cycle_id=self.cycle_id)
        self.assertEqual(self.plan()['messages'], 3)

    def test_unclear_outcome_holds_the_manager_until_hr_decides(self):
        failure = OutlookUnavailableError('Senden fehlgeschlagen')
        failure.outcome_uncertain = True
        self.mails.failures[1] = failure
        with self.assertLogs('webapp.services.reminder_batches', 'ERROR') as logs:
            html = self.begin('send')
        self.assertIn('Outlook meldete einen unerwarteten Fehler.', html)
        self.assertIn('Ausgang unklar: 1', html)
        self.assertNotIn('Rufname', ' '.join(logs.output))
        unclear = self.rows()[0]
        self.assertEqual(unclear['status'], 'processing')
        self.mails.failures.clear()
        self.proceed(batches.active(self.db)['id'])
        self.assertEqual(len(self.mails.calls), 3)
        self.assertEqual(len(set(self.mails.recipients())), 3)
        self.assertEqual({row['reason'] for row in self.plan(gap_days=0)['excluded']}, {'unclear'})
        # Collected: HR says «not sent»; the manager is a candidate again.
        html = self.post(PAGE + '/klaeren', outcome='not_sent', message_id=unclear['id']).get_data(as_text=True)
        self.assertIn('1 als nicht gesendet vermerkt', html)
        self.assertEqual(self.rows()[0]['error_code'], 'released_by_hr')
        self.assertEqual([group['manager_pn'] for group in self.plan()['groups']], [unclear['manager_pn']])

    def test_unexpected_error_is_unclear(self):
        self.mails.failures[2] = RuntimeError('COM-Fehler mit Namen Rufname7')
        with self.assertLogs('webapp.services.reminder_batches', 'ERROR') as logs:
            self.begin('draft')
        self.assertEqual([row['status'] for row in self.rows()], ['draft_created', 'processing'])
        self.assertNotIn('Rufname', ' '.join(logs.output))
        self.assertIn('Entwurf', self.reminder_page())
        self.assertEqual(batches.active(self.db)['pause_code'], 'outlook_error')

    def test_unconfirmed_encryption_holds_the_batch(self):
        self.mails.failures[1] = EncryptionVerificationError('nicht verschlüsselt')
        self.assertIn('Outlook hat die Verschlüsselung nicht bestätigt.', self.begin('draft'))
        self.mails.failures.clear()
        self.mails.verified = False
        self.proceed(batches.active(self.db)['id'])
        self.assertEqual(len(self.mails.calls), 2)
        self.assertEqual({(row['status'], row['error_code']) for row in self.rows()},
                         {('failed', 'encryption_unverified')})
        self.assertEqual(self.plan()['messages'], 3)

    def test_several_unclear_mails_are_settled_together(self):
        for number in (1, 2):
            failure = OutlookUnavailableError('Senden fehlgeschlagen')
            failure.outcome_uncertain = True
            self.mails.failures[number] = failure
        with self.assertLogs('webapp.services.reminder_batches', 'ERROR'):
            self.begin('draft')
            self.proceed(batches.active(self.db)['id'])
        ids = [row['id'] for row in self.rows() if row['status'] == 'processing']
        self.assertEqual(len(ids), 2)
        html = self.client.post(PAGE + '/klaeren', data={'csrf_token': self.csrf, 'outcome': 'sent',
                                                         'message_id': [str(value) for value in ids]},
                                follow_redirects=True).get_data(as_text=True)
        self.assertIn('2 als erinnert vermerkt.', html)
        self.assertEqual({row['status'] for row in self.rows() if row['id'] in ids}, {'draft_created'})
        self.assertEqual(batches.unclear(self.db), [])

    def test_nothing_but_technical_errors_holds_the_batch_instead_of_ending_it(self):
        from unittest.mock import patch
        with patch.object(batches, '_reserve', side_effect=RuntimeError('Datenbank gesperrt')), \
                self.assertLogs('webapp.services.reminder_batches', 'ERROR'):
            html = self.begin('send')
        self.assertIn('Ein technischer Fehler ist aufgetreten. Der Versand der Erinnerungen ist angehalten.', html)
        batch = batches.active(self.db)
        self.assertEqual((batch['pause_code'], batch['finished_at'], self.mails.calls, self.rows()),
                         ('technical_error', '', [], []))
        # «Weiter» goes on: every manager gets the mail once.
        self.assertIn('3 Mails gesendet (15 Unterlagen).', self.proceed(batch['id']))
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)

    def test_one_technical_error_among_sent_mails_holds_the_batch_too(self):
        from unittest.mock import patch
        reserve, calls = batches._reserve, []

        def failing_once(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError('Datenbank gesperrt')
            return reserve(*args, **kwargs)

        with patch.object(batches, '_reserve', side_effect=failing_once), \
                self.assertLogs('webapp.services.reminder_batches', 'ERROR'):
            html = self.begin('send')
        self.assertIn('Ein technischer Fehler ist aufgetreten. Der Versand der Erinnerungen ist angehalten.', html)
        batch = batches.active(self.db)
        self.assertEqual((batch['pause_code'], batch['finished_at'], len(self.mails.calls)), ('technical_error', '', 2))
        # «Weiter» reminds the manager left out, and nobody twice.
        self.assertIn('3 Mails gesendet (15 Unterlagen).', self.proceed(batch['id']))
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)

    def test_today_shows_who_can_be_reminded_and_an_unclear_mail_to_settle(self):
        from webapp.services import today

        def lines(key):
            block = next(block for block in today.overview(self.db)['blocks'] if block['key'] == key)
            return {item['key']: (item['count'], item['endpoint']) for item in block['lines']}

        name = f'reminders:{self.cycle_id}'
        self.assertEqual(lines('ready')[name], (3, 'reminder_batches.index'))
        self.assertNotIn('reminders_unclear', lines('decide'))
        failure = OutlookUnavailableError('Senden fehlgeschlagen')
        failure.outcome_uncertain = True
        self.mails.failures[1] = failure
        with self.assertLogs('webapp.services.reminder_batches', 'ERROR'):
            self.begin('send')
        self.proceed(batches.active(self.db)['id'])
        # Two managers are reminded, the third waits for HR: nobody is left to remind.
        self.assertNotIn(name, lines('ready'))
        self.assertEqual(lines('decide')['reminders_unclear'], (1, 'reminder_batches.index'))
        self.assertIn('Erinnerung mit unklarem Sendestand klären', self.client.get('/start').get_data(as_text=True))

    def test_sender_not_configured(self):
        from unittest.mock import patch
        with patch('webapp.organisation.local_configuration', return_value={'hr_email': ''}):
            self.app.config['HR_MAILBOX_EMAIL'] = ''
            html = self.reminder_page()
            self.assertIn('Bitte die HR-Absenderadresse lokal konfigurieren.', html)
            self.assertNotIn('Jetzt senden', html)
            html = self.begin('send')
        self.assertIn('Bitte die HR-Absenderadresse lokal konfigurieren.', html)
        self.assertEqual((self.mails.calls, self.count('hr_reminder_batches')), ([], 0))


class LegacyTest(BatchFixture, unittest.TestCase):
    def test_open_single_reminders_are_settled_together(self):
        verified = old_reminder(self.db, self.cycle_id, '111118', status='draft_created', created_at='2020-01-01',
                                obligations=[11, 12], verified=1)
        unclear = old_reminder(self.db, self.cycle_id, '111117', status='prepared', created_at='2020-01-01',
                               obligations=[6])
        self.assertEqual(self.excluded(), {11: 'legacy_open', 12: 'legacy_open', 6: 'legacy_open'})
        html = self.reminder_page()
        self.assertIn('Frühere Erinnerungen nicht bestätigt: 2', html)
        html = self.post(PAGE + '/altbestand', cycle_id=self.cycle_id, reason='In Outlook geprüft').get_data(as_text=True)
        self.assertIn('Bitte bestätigen', html)
        html = self.post(PAGE + '/altbestand', cycle_id=self.cycle_id, reason='In Outlook geprüft',
                         checked='yes').get_data(as_text=True)
        self.assertIn('1 als gesendet bestätigt. 1 verworfen.', html)
        outcomes = dict(self.db.execute('SELECT reminder_id,outcome FROM hr_reminder_resolutions'))
        self.assertEqual(outcomes, {verified: 'sent_confirmed', unclear: 'cancelled'})
        self.assertEqual(self.excluded(), {})
        self.assertNotIn('Frühere Erinnerungen nicht bestätigt', self.reminder_page())


class ScanReminderTest(ScanFixture, unittest.TestCase):
    def test_missing_scan_of_d_or_e_is_in_the_mail_after_the_deadline(self):
        item = self.stage('review', rating='Ungenügend')
        self.end_of_intake()
        obligation = self.obligation(item)
        self.assertEqual(obligation['status'], 'scan_pending')
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2999-01-31' WHERE id=?", (obligation['id'],))
        cycle_id = self.state(item)['cycle_id']
        self.assertNotIn(obligation['id'], [part['obligation_id'] for group in batches.plan(self.db, cycle_id)['groups']
                                            for part in group['parts']])
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2026-01-31' WHERE id=?", (obligation['id'],))
        current = batches.plan(self.db, cycle_id, today=date(2030, 1, 1))
        group = next(group for group in current['groups']
                     if obligation['id'] in [part['obligation_id'] for part in group['parts']])
        _subject, body = batches.compose(group, group['parts'], sender_email=SENDER)
        self.assertIn(SCAN_SECTION, body)


class LockTest(unittest.TestCase):
    """A mail in work or unclear holds back changes of its parts; a sent or drafted one does not."""
    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def probation_values(self):
        from webapp.services import probation_requests
        values = probation_requests.defaults(probation_requests.context(self.db, self.case_id))
        values.update(request_date='2025-03-20', review_due_date='2025-04-15', outlook_due_date='2025-05-31',
                      reason='Probezeitunterlagen angefragt')
        return values

    def interrupted(self):
        from webapp.services.dialog_events import _create_manual_event
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='2025-01-01',probation_end='2025-03-31' "
                            "WHERE person_number='111113' AND assignment_number='1'")
        values = self.probation_values()
        self.assertEqual(values['manager_pn'], '111116')
        _create_manual_event(self.db, employee_pn='111113', assignment_number='1', manager_pn=values['manager_pn'],
                             review_year=2025, event_type='probation_review', required_scope='review_only',
                             period_start=values['period_start'], period_end=values['period_end'],
                             review_due_date=values['review_due_date'], outlook_due_date=values['outlook_due_date'],
                             reason=values['reason'])
        with self.db:
            self.db.execute("UPDATE document_obligations SET due_date='2020-01-31'")
        send_everything(self.db, self.cycle_id)
        outlook = RecordingOutlook()
        outlook.failures = {number: Crash() for number in range(1, 4)}
        batch_id = batches.start(self.db, self.cycle_id, mode='draft', sender_email=SENDER, request_key='k')
        with self.assertRaises(Crash):
            batches.step(self.db, batch_id, adapter=outlook)
        message = self.db.execute("SELECT m.id FROM hr_reminder_messages m JOIN hr_reminder_message_parts p "
                                  "ON p.message_id=m.id JOIN hr_resolved_obligations o ON o.id=p.obligation_id "
                                  "WHERE o.case_id=?", (self.case_id,)).fetchone()
        return batch_id, message

    def blockers(self):
        from webapp.services import additional_conversations, case_requirements, part_changes
        from webapp.services import part_responsibilities as parts
        from webapp.services import probation_requests
        part = parts.resolve(self.db, self.case_id, 'outlook')
        result = {
            'part_changes': part_changes.plan(self.db, self.case_id, kind='outlook', manager_pn='111117',
                                              form_org_source='employee', period_start=part['period_start'],
                                              period_end=part['period_end'],
                                              expected_revision=part['responsibility_revision'],
                                              reason='Wechsel geprüft')['blockers'],
            'case_requirements': case_requirements.plan(self.db, self.case_id, 'outlook', action='waive',
                                                        reason='Austritt', effective_date='2026-01-01')['blockers'],
            'additional_conversations': additional_conversations.plan(self.db, self.case_id, dict(
                manager_pn='111114', event_type='interim', required_scope='full', period_start='2025-01-01',
                period_end='2025-08-31', review_due_date='2026-01-20', outlook_due_date='2026-02-20',
                form_org_source='manager', disposition='replace', reason='Übertritt geprüft'))['blockers'],
        }
        result['probation_requests'] = probation_requests.plan(self.db, self.case_id, self.probation_values(),
                                                               self.paths)['blockers']
        return result

    def test_four_changes_wait_while_a_mail_is_unclear(self):
        from webapp.services.part_changes import REMINDER_MAIL_OPEN
        batch_id, message = self.interrupted()
        self.assertIsNotNone(message)
        self.assertEqual(batches.unsettled(self.db, parts_id := self.db.execute(
            "SELECT id FROM hr_resolved_obligations WHERE case_id=? AND document_kind='outlook'",
            (self.case_id,)).fetchone()[0])[0]['status'], 'processing')
        for name, blockers in self.blockers().items():
            with self.subTest(service=name):
                self.assertIn(REMINDER_MAIL_OPEN, blockers)
        batches.end(self.db, batch_id)
        batches.resolve_unclear(self.db, [message['id']], 'sent')
        self.assertEqual(batches.unsettled(self.db, parts_id), [])
        for name, blockers in self.blockers().items():
            with self.subTest(service=name):
                self.assertNotIn(REMINDER_MAIL_OPEN, blockers)


class PageTest(BatchFixture, unittest.TestCase):
    def test_three_entry_points_link_to_the_page(self):
        for url in (f'/durchlauf?cycle_id={self.cycle_id}', '/arbeit/dialogteile',
                    f'/arbeit/jahresabschluss/{self.cycle_id}'):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn(f'/arbeit/erinnern?cycle_id={self.cycle_id}' if 'dialogteile' not in url
                              else '/arbeit/erinnern', html)
                self.assertNotIn('Outlook-Entwürfe erstellen', html)
                self.assertNotIn('Erinnerung prüfen', html)
                self.assertNotIn('Erinnerungen vorbereiten', html)

    def test_pages_answer(self):
        for url in (PAGE, PAGE + '?cycle_id=' + str(self.cycle_id), PAGE + '?abstand=0'):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.get(PAGE + '?cycle_id=999').status_code, 404)

    def test_routes_need_the_page_token(self):
        for url in ('/start', '/weiter', '/beenden', '/klaeren', '/altbestand', '/vorschau'):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(PAGE + url, data={'cycle_id': self.cycle_id}).status_code, 400)
        self.assertEqual(self.mails.calls, [])

    def test_hr_test_installation_never_reaches_outlook(self):
        self.app.config['HR_REVIEW_SANDBOX'] = True
        response = self.client.post(PAGE + '/start', data={'csrf_token': self.csrf, 'cycle_id': self.cycle_id,
                                                           'mode': 'send', 'request_key': 'k'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.mails.calls, [])

    def test_pages_work_without_migration_020(self):
        with self.db:
            self.db.executescript('''DROP TABLE hr_reminder_message_parts; DROP TABLE hr_reminder_messages;
                DROP TABLE hr_reminder_batches;''')
        html = self.reminder_page()
        self.assertIn('Bitte die App einmal neu starten.', html)
        self.assertNotIn('Jetzt senden', html)
        response = self.client.post(PAGE + '/start', data={'csrf_token': self.csrf, 'cycle_id': self.cycle_id,
                                                           'mode': 'send', 'request_key': 'k'})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.client.get(f'/arbeit/dialogteile/{self.case_id}/review').status_code, 200)

    def test_texts_have_no_sharp_s(self):
        texts = [batches.DEFAULT_SUBJECT, batches.DEFAULT_BODY, batches.UNCLEAR_TEXT, *batches.EXCLUSIONS.values(),
                 *batches.ERROR_CODES.values(), *batches.PAUSE_CODES.values(), *batches.STOP_CODES.values(),
                 *(title for _key, title in batches.SECTIONS)]
        source = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('services/reminder_batches.py', 'reminder_batch_routes.py', 'templates/reminders/batch.html',
                     'migrations/020_reminder_batches.sql', 'templates/dialogs.html', 'templates/parts/index.html',
                     'templates/year_end/overview.html', 'services/part_changes.py'):
            texts.append((source / name).read_text(encoding='utf-8'))
        self.assertFalse([text[:80] for text in texts if 'ß' in text])


if __name__ == '__main__':
    unittest.main()
