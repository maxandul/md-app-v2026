"""Requests for returns with outcome «Nachfordern»: one encrypted mail per manager.

Invented data only (synthetic SAP sample and generated PDFs). Outlook is
replaced by a stand-in that records which method was called; no COM is used.
"""
from datetime import date
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.test_return_clarifications import ClarifyFixture
from tests.test_return_decisions import PROBATION
from tests.test_return_rule_pages import PAGE
from tests.test_word_dispatch import FakeOutlook
from webapp.adapters.outlook import DraftResult, EncryptionVerificationError, OutlookUnavailableError
from webapp.services import reminders
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_requests as requests

CONFIRM = PAGE + '&nachfordern=1'
REQUESTED = PAGE + '&ausgang=requested'
SENDER = 'hr@example.invalid'
TODAY = date.today().strftime('%d.%m.%Y')


class Crash(BaseException):
    """Ends the process in the middle of an Outlook call (not caught like an error)."""


class RecordingOutlook:
    """Stand-in for the Outlook adapter: records method and message, fails on request."""

    def __init__(self):
        self.calls = []
        self.failures = {}
        self.verified = True

    def _call(self, method, message):
        self.calls.append({'method': method, **message})
        failure = self.failures.get(len(self.calls))
        if failure is not None:
            raise failure
        return DraftResult(entry_id=f'entry-{len(self.calls)}', encryption_flag_verified=self.verified)

    def create_encrypted_draft(self, **message):
        return self._call('draft', message)

    def send_encrypted(self, **message):
        return self._call('send', message)

    def recipients(self):
        return [call['recipient_email'] for call in self.calls]


class RequestFixture(ClarifyFixture):
    def setUp(self):
        ClarifyFixture.setUp(self)
        self.app.config['HR_MAILBOX_EMAIL'] = SENDER
        self.outlook = RecordingOutlook()
        self.app.extensions[requests.ADAPTER_EXTENSION] = self.outlook

    def missing(self, name, pn, manager, **values):
        """A digital review of ``pn`` without the overall rating (outcome «Nachfordern»)."""
        return self.stage(name, rating='', pn=pn, manager=manager, **values)

    def start(self, mode='send', **values):
        return self.post('/ruecklaeufe/regeln/nachfordern', mode=mode, **values).get_data(as_text=True)

    def state(self, import_id):
        return requests.request_state(self.db).get(import_id, {}).get('status')

    def messages(self):
        return [dict(row) for row in self.db.execute('SELECT * FROM hr_return_request_messages ORDER BY id')]


class BatchTest(RequestFixture, unittest.TestCase):
    def test_two_returns_of_one_manager_make_one_mail(self):
        first = self.missing('first', '111116', '111118')
        second = self.missing('second', '111117', '111118')
        html = self.page()
        self.assertIn('2 Nachforderungen an 1 Führungskraft vorbereiten', html)
        html = self.page(CONFIRM)
        self.assertIn('1 Mail mit 2 Unterlagen · Absender: ' + SENDER, html)
        self.assertIn('Rufname8 Nachname8 · 2 Unterlagen', html)
        self.assertIn('Rufname6 Nachname6 · Rückblick 2025: Gesamtbeurteilung fehlt', html)
        self.assertIn('Nachricht bearbeiten', html)
        self.assertIn('{greeting}, {liste}, {sender_email}', html)
        self.assertIn('Vorschau: Mail an Rufname8 Nachname8', html)
        self.assertIn(requests.DEFAULT_SUBJECT, html)
        self.assertIn('Jetzt senden', html)
        self.assertIn('Als Entwürfe in Outlook ablegen', html)
        self.assertIn('dispatch.js', html)
        self.assertEqual(self.outlook.calls, [])
        html = self.start('send')
        self.assertEqual(len(self.outlook.calls), 1)
        call = self.outlook.calls[0]
        self.assertEqual((call['method'], call['recipient_email'], call['sender_email'], call['attachments']),
                         ('send', 'person-111118@example.invalid', SENDER, []))
        self.assertEqual(call['subject'], requests.DEFAULT_SUBJECT)
        self.assertIn('<p>Hallo Rufname8</p>', call['body_html'])
        self.assertIn('<li>Rufname6 Nachname6 · Rückblick 2025: Gesamtbeurteilung fehlt</li>', call['body_html'])
        self.assertIn('<li>Rufname7 Nachname7 · Rückblick 2025: Gesamtbeurteilung fehlt</li>', call['body_html'])
        self.assertIn('erneut an ' + SENDER, call['body_html'])
        self.assertIn('Nachforderung beendet.', html)
        self.assertIn('1 Mail gesendet (2 Unterlagen).', html)
        self.assertEqual((self.state(first), self.state(second)), ('sent_confirmed', 'sent_confirmed'))
        self.assertEqual(self.status(first, second), ['pending', 'pending'])
        audit = [json.loads(row[0]) for row in self.db.execute(
            "SELECT details_json FROM audit_log WHERE action LIKE 'return_request%' ORDER BY id")]
        self.assertEqual(audit[0], {'mode': 'send', 'messages': 1, 'documents': 2, 'excluded': 0, 'edited': False})
        self.assertNotIn('Rufname', json.dumps(audit, ensure_ascii=False))

    def test_two_managers_get_two_drafts(self):
        first = self.missing('first', '111113', '111116')
        second = self.missing('second', '111115', '111117')
        self.assertIn('2 Nachforderungen an 2 Führungskräfte vorbereiten', self.page())
        html = self.start('draft')
        self.assertEqual([call['method'] for call in self.outlook.calls], ['draft', 'draft'])
        self.assertEqual(sorted(self.outlook.recipients()),
                         ['person-111116@example.invalid', 'person-111117@example.invalid'])
        self.assertIn('2 Entwürfe in Outlook abgelegt (2 Unterlagen).', html)
        self.assertEqual((self.state(first), self.state(second)), ('draft_created', 'draft_created'))
        html = self.page(REQUESTED)
        self.assertIn(f'Nachgefordert am {TODAY} (Entwurf in Outlook)', html)
        self.assertIn('Nochmals nachfordern lassen', html)
        self.assertEqual({row['outlook_entry_id'] for row in self.messages()}, {'entry-1', 'entry-2'})

    def test_edited_text_arrives_and_invalid_text_is_refused(self):
        self.missing('first', '111113', '111116')
        html = self.start('send', subject_template='Bitte ergänzen', body_template='Zusammen {sender_email}')
        self.assertIn('Im Text fehlt der Platzhalter {liste}', html)
        # The text HR wrote is shown again; nothing was created.
        self.assertIn('Zusammen {sender_email}', html)
        html = self.start('send', body_template='{greeting}\n\n{liste}\n\n{name}')
        self.assertIn('Ungültiger Platzhalter im Mailtext: {name}', html)
        self.assertIn('Der Platzhalter {liste} gehört in den Text, nicht in den Betreff.',
                      self.start('send', subject_template='Hallo {liste}'))
        self.assertIn('Ungültiger Platzhalter', self.start('send', body_template='{liste} {greeting.x}'))
        self.assertIn('Bitte «Jetzt senden»', self.start('immer'))
        self.assertEqual((self.outlook.calls, self.count('hr_return_request_batches')), ([], 0))
        response = self.client.post('/ruecklaeufe/regeln/nachfordern/vorschau', data={
            'csrf_token': self.csrf, 'subject_template': 'Betreff', 'body_template': 'ohne Liste'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('{liste}', response.get_json()['error'])
        response = self.client.post('/ruecklaeufe/regeln/nachfordern/vorschau', data={
            'csrf_token': self.csrf, 'subject_template': 'Fehlende Angaben, {greeting}',
            'body_template': 'Guten Tag\n\n{liste}\n\nDanke'})
        self.assertEqual(response.get_json()['subject'], 'Fehlende Angaben, Hallo Rufname6')
        self.start('send', subject_template='Fehlende Angaben, {greeting}',
                   body_template='Guten Tag\n\n{liste}\n\nAntwort bitte an {sender_email}')
        call = self.outlook.calls[0]
        self.assertEqual(call['subject'], 'Fehlende Angaben, Hallo Rufname6')
        self.assertEqual(call['body_html'], '<p>Guten Tag</p><ul><li>Rufname3 Nachname3 · Rückblick 2025: '
                                            'Gesamtbeurteilung fehlt</li></ul><p>Antwort bitte an ' + SENDER + '</p>')
        audit = self.db.execute("SELECT details_json FROM audit_log WHERE action='return_requests_started'").fetchone()
        self.assertTrue(json.loads(audit[0])['edited'])
        # The edited text is not kept: the next batch starts from the default again.
        self.missing('second', '111115', '111117')
        self.assertIn(requests.DEFAULT_SUBJECT, self.page(CONFIRM))

    def test_missing_address_and_unknown_manager_are_left_out(self):
        without_address = self.missing('first', '111113', '111116')
        sent = self.missing('second', '111115', '111117')
        unknown = self.scan('probation', ['Mitarbeitenden-Dialog (MD) - Rückblick auf die Probezeit',
                                          'Name: Rufname4 Nachname4 PN: 111114',
                                          'Wird das Arbeitsverhältnis weitergeführt? Bitte wählen'])
        self.assertTrue(self.entry(unknown).decision.creates_part)
        with self.db:
            self.db.execute("UPDATE employees SET email='' WHERE pn='111116'")
        html = self.page(CONFIRM)
        self.assertIn('1 Mail mit 1 Unterlage', html)
        self.assertIn('Nicht nachgefordert: 2', html)
        self.assertIn('Rufname3 Nachname3 · Rückblick 2025: Mailadresse der Führungskraft fehlt', html)
        self.assertIn('Rufname4 Nachname4 · Rückblick Probezeit: Führungskraft nicht bestimmbar', html)
        html = self.start('send')
        self.assertEqual(self.outlook.recipients(), ['person-111117@example.invalid'])
        self.assertIn('2 ausgeschlossen (Grund in der Liste).', html)
        self.assertEqual((self.state(without_address), self.state(sent), self.state(unknown)),
                         (None, 'sent_confirmed', None))
        # They stay in the list as exceptions «Nachfordern».
        self.assertEqual(overview.group_of(self.entry(without_address), requests.request_state(self.db)), 'request')
        rows = {row['import_id']: row for row in overview.overview(self.db)['rows']}
        self.assertEqual(rows[without_address]['hint'], 'Nicht nachgefordert: Mailadresse der Führungskraft fehlt')
        self.assertEqual(rows[unknown]['hint'], 'Nicht nachgefordert: Führungskraft nicht bestimmbar')
        self.assertIn('Nicht nachgefordert: Mailadresse der Führungskraft fehlt', self.page(PAGE))

    def test_new_part_goes_to_the_manager_on_the_digital_form(self):
        item = self.stage('probation', employment_continues='', **PROBATION)
        self.assertTrue(self.entry(item).decision.creates_part)
        self.start('send')
        self.assertEqual(self.outlook.recipients(), ['person-111118@example.invalid'])
        self.assertIn('Rufname4 Nachname4 · Rückblick Probezeit: Entscheid zur Weiterbeschäftigung fehlt',
                      self.outlook.calls[0]['body_html'])

    def test_other_manager_on_the_digital_form_gets_the_request(self):
        item = self.missing('other', '111113', '111117')
        decision = self.entry(item).decision
        self.assertEqual((decision.case_id, decision.notice), (self.case_id, 'manager_differs'))
        self.start('send')
        self.assertEqual(self.outlook.recipients(), ['person-111117@example.invalid'])

    def test_unrecognised_rating_is_named_in_the_list(self):
        self.stage('unknown', rating='Unbekannt')
        self.start('draft')
        self.assertIn('Rufname3 Nachname3 · Rückblick 2025: Gesamtbeurteilung nicht erkennbar',
                      self.outlook.calls[0]['body_html'])

    def test_requested_returns_leave_the_exceptions_and_are_not_asked_again(self):
        first = self.missing('first', '111113', '111116')
        self.start('send')
        html = self.page()
        self.assertIn('1 nachgefordert', html)
        self.assertNotIn('Nachforderung an', html)
        self.assertIn('Alle Ausnahmen <span>0</span>', html)
        self.assertIn('Nachgefordert <span>1</span>', html)
        self.assertNotIn(f'/word-pdf-imports/{first}?', html)
        html = self.page(REQUESTED)
        self.assertIn(f'Nachgefordert am {TODAY} (gesendet)', html)
        self.assertIn(f'/word-pdf-imports/{first}?', html)
        # A second batch asks only for what is new.
        second = self.missing('second', '111115', '111117')
        self.assertIn('1 Nachforderung an 1 Führungskraft vorbereiten', self.page())
        self.start('send')
        self.assertEqual(self.outlook.recipients(), ['person-111116@example.invalid', 'person-111117@example.invalid'])
        self.assertEqual(self.state(second), 'sent_confirmed')
        # Nothing left: no button, and a direct start is refused.
        self.assertIn('Es gibt nichts nachzufordern.', self.start('send'))
        self.assertEqual(len(self.outlook.calls), 2)

    def test_ask_again(self):
        item = self.missing('first', '111113', '111116')
        self.start('draft')
        html = self.post(f'/ruecklaeufe/regeln/nachfordern/{item}/freigeben', ausgang='requested').get_data(as_text=True)
        self.assertIn('Wird beim nächsten Versand der Nachforderungen wieder nachgefordert.', html)
        self.assertIsNone(self.state(item))
        self.assertIn('1 Nachforderung an 1 Führungskraft vorbereiten', self.page())
        self.start('send')
        self.assertEqual([call['method'] for call in self.outlook.calls], ['draft', 'send'])
        self.assertEqual(self.state(item), 'sent_confirmed')
        html = self.post('/ruecklaeufe/regeln/nachfordern/999/freigeben').get_data(as_text=True)
        self.assertIn('keine gültige Nachforderung', html)
        self.assertTrue(self.db.execute("SELECT 1 FROM audit_log WHERE action='return_request_released'").fetchone())

    def test_new_file_of_a_requested_return_counts_as_not_requested(self):
        item = self.missing('first', '111113', '111116')
        self.start('send')
        with self.db:
            self.db.execute("UPDATE hr_return_request_items SET sha256='other' WHERE import_id=?", (item,))
        self.assertIsNone(self.state(item))
        self.assertIn('1 Nachforderung an 1 Führungskraft vorbereiten', self.page())


class FailureTest(RequestFixture, unittest.TestCase):
    def three(self):
        return (self.missing('first', '111113', '111116'), self.missing('second', '111115', '111117'),
                self.missing('third', '111117', '111118'))

    def assert_nothing_requested(self, *ids):
        self.assertEqual([self.state(item) for item in ids], [None] * len(ids))

    def test_outlook_missing_stops_the_batch(self):
        ids = self.three()
        self.outlook.failures[1] = OutlookUnavailableError('Outlook fehlt')
        html = self.start('send')
        self.assertEqual(len(self.outlook.calls), 1)
        self.assertIn('1 fehlgeschlagen: Outlook nicht verfügbar.', html)
        self.assertIn('Outlook ist nicht verfügbar. Der Versand der Nachforderungen wurde angehalten.', html)
        self.assert_nothing_requested(*ids)
        self.assertEqual([(row['status'], row['error_code']) for row in self.messages()],
                         [('failed', 'outlook_unavailable')])
        self.assertIn('3 Nachforderungen an 3 Führungskräfte vorbereiten', self.page())

    def test_outlook_error_after_handing_over_is_unclear_not_failed(self):
        # The adapter wraps every COM error; it marks those after which the mail may exist.
        ids = self.three()
        failure = OutlookUnavailableError('Senden fehlgeschlagen')
        failure.outcome_uncertain = True
        self.outlook.failures[1] = failure
        with self.assertLogs('webapp.services.return_requests', 'ERROR'):
            html = self.start('send')
        self.assertEqual(len(self.outlook.calls), 1)
        self.assertIn('1 mit unklarem Ausgang; bitte in Outlook prüfen.', html)
        self.assertNotIn('fehlgeschlagen: Outlook nicht verfügbar', html)
        self.assertEqual([(row['status'], row['error_code']) for row in self.messages()], [('processing', '')])
        self.assertEqual(sorted(str(self.state(item)) for item in ids), ['None', 'None', 'processing'])
        # The next batch leaves that manager alone until HR has looked into Outlook.
        self.outlook.failures.clear()
        self.start('send')
        self.assertEqual(len(self.outlook.calls), 3)
        self.assertEqual(len(set(self.outlook.recipients())), 3)

    def test_unconfirmed_encryption_stops_the_batch(self):
        ids = self.three()
        self.outlook.failures[1] = EncryptionVerificationError('nicht verschlüsselt')
        html = self.start('draft')
        self.assertIn('Outlook hat die Verschlüsselung nicht bestätigt.', html)
        self.assert_nothing_requested(*ids)
        self.outlook.failures.clear()
        self.outlook.verified = False
        self.start('draft')
        self.assertEqual(len(self.outlook.calls), 2)
        self.assert_nothing_requested(*ids)
        self.assertEqual({row['error_code'] for row in self.messages()}, {'encryption_unverified'})

    def test_unexpected_outlook_error_is_unclear_and_stops_the_batch(self):
        ids = self.three()
        self.outlook.failures[2] = RuntimeError('COM-Fehler mit Namen Rufname7')
        with self.assertLogs('webapp.services.return_requests', 'ERROR') as logs:
            html = self.start('send')
        # Outlook may have sent the second mail before it failed: nobody gets a blind second one,
        # and the third manager is not tried against an Outlook that just failed.
        self.assertEqual(len(self.outlook.calls), 2)
        self.assertIn('1 Mail gesendet (1 Unterlage).', html)
        self.assertIn('1 mit unklarem Ausgang; bitte in Outlook prüfen.', html)
        self.assertIn('Outlook meldete einen unerwarteten Fehler.', html)
        self.assertEqual(sorted(str(self.state(item)) for item in ids), ['None', 'processing', 'sent_confirmed'])
        self.assertEqual([row['status'] for row in self.messages()], ['sent_confirmed', 'processing'])
        self.assertIsNone(requests.active(self.db))
        self.assertIn(requests.UNCLEAR_TEXT, self.page())
        # The next batch asks the manager not tried yet, and only that one.
        self.outlook.failures.clear()
        self.start('send')
        self.assertEqual(len(self.outlook.calls), 3)
        self.assertEqual(len(set(self.outlook.recipients())), 3)
        audit = self.db.execute('''SELECT details_json FROM audit_log WHERE action='return_request_message'
            AND details_json LIKE '%outlook_error%' ''').fetchone()
        self.assertIsNotNone(audit)
        self.assertNotIn('Rufname', ' '.join(logs.output) + audit[0])

    def test_sender_not_configured(self):
        self.missing('first', '111113', '111116')
        with patch('webapp.services.mail_dispatch.local_configuration', create=True), \
                patch('webapp.organisation.local_configuration', return_value={'hr_email': ''}):
            self.app.config['HR_MAILBOX_EMAIL'] = ''
            html = self.page(CONFIRM)
            self.assertIn('Bitte die HR-Absenderadresse lokal konfigurieren.', html)
            self.assertNotIn('Jetzt senden', html)
            html = self.start('send')
        self.assertIn('Bitte die HR-Absenderadresse lokal konfigurieren.', html)
        self.assertEqual((self.outlook.calls, self.count('hr_return_request_batches')), ([], 0))

    def test_interrupted_mail_is_unclear_until_hr_decides(self):
        first = self.missing('first', '111113', '111116')
        second = self.missing('second', '111115', '111117')
        self.outlook.failures[1] = Crash()
        batch_id = requests.start(self.db, mode='send', sender_email=SENDER)
        with self.assertRaises(Crash):
            requests.step(self.db, batch_id, adapter=self.outlook)
        self.assertEqual([row['status'] for row in self.messages()], ['processing'])
        unclear = next(item for item in (first, second) if self.state(item) == 'processing')
        other = second if unclear == first else first
        html = self.page()
        self.assertIn(requests.UNCLEAR_TEXT, html)
        self.assertIn('Wurde gesendet', html)
        # Going on asks the other manager only; the unclear one gets no second mail.
        self.outlook.failures.clear()
        requests.step(self.db, batch_id, adapter=self.outlook)
        self.assertEqual(len(self.outlook.calls), 2)
        self.assertEqual(self.state(other), 'sent_confirmed')
        self.assertIsNone(requests.active(self.db))
        self.assertEqual(requests.plan(self.db)['messages'], 0)
        message = self.messages()[0]['id']
        html = self.post(f'/ruecklaeufe/regeln/nachfordern/mail/{message}', outcome='sent',
                         import_id=unclear).get_data(as_text=True)
        self.assertIn('Als nachgefordert vermerkt.', html)
        self.assertEqual(self.state(unclear), 'sent_confirmed')
        html = self.post(f'/ruecklaeufe/regeln/nachfordern/mail/{message}', outcome='release').get_data(as_text=True)
        self.assertIn('nicht mehr offen', html)

    def test_interrupted_mail_can_be_asked_for_again(self):
        item = self.missing('first', '111113', '111116')
        self.outlook.failures[1] = Crash()
        batch_id = requests.start(self.db, mode='draft', sender_email=SENDER)
        with self.assertRaises(Crash):
            requests.step(self.db, batch_id, adapter=self.outlook)
        message = self.messages()[0]['id']
        self.post(f'/ruecklaeufe/regeln/nachfordern/mail/{message}', outcome='release', import_id=item)
        self.assertIsNone(self.state(item))
        self.assertEqual(self.messages()[0]['error_code'], 'released_by_hr')
        self.assertEqual(requests.plan(self.db)['messages'], 1)

    def test_interrupted_draft_hr_finds_in_outlook_counts_as_a_draft(self):
        item = self.missing('first', '111113', '111116')
        self.outlook.failures[1] = Crash()
        batch_id = requests.start(self.db, mode='draft', sender_email=SENDER)
        with self.assertRaises(Crash):
            requests.step(self.db, batch_id, adapter=self.outlook)
        html = self.page()
        self.assertIn('Entwurf ist vorhanden', html)
        self.assertNotIn('Wurde gesendet', html)
        self.post(f"/ruecklaeufe/regeln/nachfordern/mail/{self.messages()[0]['id']}", outcome='sent', import_id=item)
        self.assertEqual(self.state(item), 'draft_created')
        self.assertIn(f'Nachgefordert am {TODAY} (Entwurf in Outlook)', self.page(REQUESTED))

    def test_steps_send_each_mail_exactly_once(self):
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = 1
        ids = self.three()
        html = self.start('send')
        self.assertEqual(len(self.outlook.calls), 1)
        self.assertIn('data-auto-continue', html)
        self.assertIn('Nachforderungen werden erstellt', html)
        batch_id = requests.active(self.db)['id']
        for _ in range(3):
            html = self.post('/ruecklaeufe/regeln/nachfordern/weiter', batch_id=batch_id).get_data(as_text=True)
        self.assertEqual(sorted(self.outlook.recipients()), ['person-111116@example.invalid',
                                                             'person-111117@example.invalid',
                                                             'person-111118@example.invalid'])
        self.assertEqual([self.state(item) for item in ids], ['sent_confirmed'] * 3)
        html = self.post('/ruecklaeufe/regeln/nachfordern/weiter', batch_id=batch_id).get_data(as_text=True)
        self.assertIn('bereits beendet', html)
        self.assertEqual(len(self.outlook.calls), 3)

    def test_a_return_taken_over_in_between_drops_out(self):
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = 1
        first, second = self.missing('first', '111113', '111116'), self.missing('second', '111115', '111117')
        self.start('send')
        remaining = second if self.state(first) == 'sent_confirmed' else first
        with self.db:
            self.db.execute("UPDATE word_pdf_imports SET status='duplicate' WHERE id=?", (remaining,))
        self.post('/ruecklaeufe/regeln/nachfordern/weiter', batch_id=requests.get(self.db, 1)['id'])
        self.assertEqual(len(self.outlook.calls), 1)
        self.assertIsNone(requests.active(self.db))

    def test_second_window_does_not_send_at_the_same_time(self):
        from webapp.services.outlook_lock import package_lock
        self.missing('first', '111113', '111116')
        batch_id = requests.start(self.db, mode='send', sender_email=SENDER)
        # The reservation boundary all Outlook routes share (Word packages, reminders, goals).
        lock = Path(self.app.config['DATABASE']).with_suffix('.dispatch')
        with package_lock(lock):
            html = self.post('/ruecklaeufe/regeln/nachfordern/weiter', batch_id=batch_id).get_data(as_text=True)
        self.assertIn('Ein anderer Outlook-Vorgang läuft gerade.', html)
        self.assertEqual(self.outlook.calls, [])
        html = self.post('/ruecklaeufe/regeln/nachfordern/weiter', batch_id=batch_id).get_data(as_text=True)
        self.assertEqual(len(self.outlook.calls), 1)


class SupersededTest(RequestFixture, unittest.TestCase):
    def pair(self):
        missing = self.stage('missing', rating='')
        complete = self.stage('complete', marker='Ergänzt')
        return missing, complete

    def assert_settled(self, item):
        self.assertEqual(self.status(item), ['pending'])
        state = self.db.execute('SELECT dismissed,reason FROM workflow_pdf_state WHERE import_id=?', (item,)).fetchone()
        self.assertEqual(tuple(state), (1, decisions.SUPERSEDED_NOTE))
        self.assertEqual(self.record(item)['apply_code'], 'settled_superseded')
        self.assertTrue(self.db.execute("SELECT 1 FROM audit_log WHERE action='return_rules_superseded' AND object_id=?",
                                        (str(item),)).fetchone())
        self.assertNotIn(item, [entry.import_id for entry in decisions.resolved_decisions(self.db)])

    def test_both_open_the_incomplete_one_is_not_asked_for(self):
        missing, complete = self.pair()
        self.assertEqual((self.entry(missing).decision.reason, self.entry(complete).decision.reason),
                         ('rating_missing', 'accepted_rating'))
        current = requests.plan(self.db)
        self.assertEqual(current['messages'], 0)
        self.assertEqual([(row['import_id'], row['reason_text']) for row in current['excluded']],
                         [(missing, 'Vollständige Version liegt vor')])
        self.assertNotIn('vorbereiten', self.page())

    def test_batch_takeover_settles_the_incomplete_version(self):
        missing, complete = self.pair()
        self.post('/ruecklaeufe/regeln/uebernehmen')
        self.assertEqual(self.status(complete), ['imported'])
        self.assert_settled(missing)

    def test_mode_apply_settles_the_incomplete_version(self):
        decisions.set_mode(self.db, 'apply')
        self.use_ocr(None)
        missing, complete = self.pair()
        self.assertEqual(self.status(complete), ['imported'])
        self.assert_settled(missing)

    def test_clarified_takeover_settles_the_incomplete_version(self):
        missing = self.stage('missing', rating='')
        unknown = self.stage('unknown', rating='Unbekannt', marker='Ergänzt')
        self.clarify(unknown, 'answer', 'B')
        self.take_over()
        self.assertEqual(self.status(unknown), ['imported'])
        self.assert_settled(missing)

    def test_requested_incomplete_version_is_settled_as_well(self):
        missing = self.stage('missing', rating='')
        self.start('send')
        self.assertEqual(self.state(missing), 'sent_confirmed')
        complete = self.stage('complete', marker='Ergänzt')
        self.assertEqual(decisions.apply_accepted(self.db, complete).code, 'applied')
        self.assert_settled(missing)

    def test_incomplete_version_after_the_complete_one_stays_for_hr(self):
        complete = self.stage('complete', marker='Ergänzt')
        self.assertEqual(decisions.apply_accepted(self.db, complete).code, 'applied')
        missing = self.stage('missing', rating='')
        self.assertEqual(self.entry(missing).decision.reason, 'competing_version')
        self.assertEqual(self.status(missing), ['pending'])

    def test_failed_settling_keeps_the_takeover_and_offers_the_button(self):
        missing, complete = self.pair()
        with patch.object(decisions, '_close_superseded', side_effect=RuntimeError('Test')):
            self.assertEqual(decisions.apply_accepted(self.db, complete).code, 'applied')
        self.assertEqual(self.status(complete), ['imported'])
        self.assertEqual(self.entry(missing).decision.reason, 'superseded_incomplete')
        html = self.page()
        self.assertIn('Unvollständige Version; die vollständige ist übernommen', html)
        self.assertIn('1 unvollständige Version erledigen', html)
        html = self.post('/ruecklaeufe/regeln/erledigen').get_data(as_text=True)
        self.assertIn('1 als unvollständige Version erledigt.', html)
        self.assert_settled(missing)


class ReminderTest(RequestFixture, unittest.TestCase):
    def remind(self):
        return reminders._create_reminder_drafts(self.db, cycle_id=self.cycle_id, manager_pns=['111116'],
                                                 sender_email=SENDER, adapter=FakeOutlook())

    def test_requested_returns_do_not_pause_reminders_others_do(self):
        self.missing('first', '111113', '111116')
        with self.assertRaisesRegex(ValueError, 'Erinnerungen pausiert'):
            self.remind()
        self.start('draft')
        candidate = next(row for row in reminders.reminder_candidates(self.db, cycle_id=self.cycle_id,
                                                                     sender_email=SENDER)
                         if row['manager_pn'] == '111116')
        self.assertEqual((candidate['ready'], candidate['readiness_error']), (True, ''))
        self.assertEqual(self.remind()['created'], 1)
        self.stage('other', pn='111115', manager='111117')
        with self.assertRaisesRegex(ValueError, 'Erinnerungen pausiert'):
            reminders._create_reminder_drafts(self.db, cycle_id=self.cycle_id, manager_pns=['111117'],
                                              sender_email=SENDER, adapter=FakeOutlook())


class AccessTest(RequestFixture, unittest.TestCase):
    def routes(self, item):
        return [('/ruecklaeufe/regeln/nachfordern', {'mode': 'send'}),
                ('/ruecklaeufe/regeln/nachfordern/weiter', {'batch_id': '1'}),
                ('/ruecklaeufe/regeln/nachfordern/vorschau', {}),
                (f'/ruecklaeufe/regeln/nachfordern/{item}/freigeben', {}),
                ('/ruecklaeufe/regeln/nachfordern/mail/1', {'outcome': 'sent'})]

    def test_setting_off_hides_and_refuses_everything(self):
        item = self.missing('first', '111113', '111116')
        decisions.set_mode(self.db, 'off')
        self.assertNotIn('vorbereiten', self.page(CONFIRM))
        for url, data in self.routes(item):
            with self.subTest(url=url):
                response = self.client.post(url, data={**data, 'csrf_token': self.csrf})
                self.assertEqual(response.status_code, 409)
        self.assertEqual(requests.plan(self.db)['messages'], 0)
        self.assertEqual(self.outlook.calls, [])

    def test_routes_need_the_page_token(self):
        item = self.missing('first', '111113', '111116')
        for url, data in self.routes(item):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, data=data).status_code, 400)

    def test_pages_work_without_migration_018(self):
        item = self.missing('first', '111113', '111116')
        with self.db:
            self.db.executescript('''DROP TABLE hr_return_request_items; DROP TABLE hr_return_request_messages;
                DROP TABLE hr_return_request_batches;''')
        html = self.page(CONFIRM)
        self.assertIn('Ergebnis der Auswertung', html)
        self.assertNotIn('vorbereiten', html)
        self.assertNotIn('Nachgefordert', html)
        for url, data in self.routes(item):
            with self.subTest(url=url):
                response = self.client.post(url, data={**data, 'csrf_token': self.csrf})
                self.assertEqual(response.status_code, 409)
        self.assertEqual(requests.request_state(self.db), {})
        with self.assertRaisesRegex(ValueError, 'Erinnerungen pausiert'):
            reminders._create_reminder_drafts(self.db, cycle_id=self.cycle_id, manager_pns=['111116'],
                                              sender_email=SENDER, adapter=FakeOutlook())

    def test_hr_account_does_everything(self):
        self.app.config['AUTH_DISABLED'] = False
        with self.db:
            user = self.db.execute('''INSERT INTO app_users(email,password_hash,role,created_at,updated_at)
                VALUES ('hr@example.invalid','x','hr_admin','2026-01-01','2026-01-01')''').lastrowid
        with self.client.session_transaction() as session:
            session.update(user_id=user, session_version=1)
        item = self.missing('first', '111113', '111116')
        self.assertIn('Jetzt senden', self.page(CONFIRM))
        self.assertEqual(self.client.post('/ruecklaeufe/regeln/nachfordern/vorschau', data={
            'csrf_token': self.csrf}).status_code, 200)
        self.start('draft')
        self.assertEqual(self.state(item), 'draft_created')
        self.post(f'/ruecklaeufe/regeln/nachfordern/{item}/freigeben')
        self.assertIsNone(self.state(item))
        batch = self.db.execute('SELECT user_id FROM hr_return_request_batches').fetchone()
        self.assertEqual(batch[0], user)
        audit = self.db.execute("SELECT user_id FROM audit_log WHERE action='return_request_released'").fetchone()
        self.assertEqual(audit[0], user)

    def test_texts_have_no_sharp_s(self):
        texts = [requests.DEFAULT_SUBJECT, requests.DEFAULT_BODY, requests.UNCLEAR_TEXT,
                 *requests.MISSING_TEXTS.values(), *requests.EXCLUSIONS.values(), *requests.ERROR_CODES.values(),
                 *requests.STOP_CODES.values(), *requests.STATUS_TEXTS.values(),
                 *overview._request_texts(1, 1).values(), *overview._request_texts(3, 2).values(),
                 *overview._texts(1, 3, 1, 0, 0, 1).values(), *overview._texts(1, 1, 0, 0, 0, 1).values(),
                 decisions.SUPERSEDED_NOTE, *decisions.SETTLE_CODES.values()]
        source = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('services/return_requests.py', 'return_rule_routes.py', 'templates/intake/_return_rules.html',
                     'templates/intake/_return_rules_list.html', 'migrations/018_return_rule_requests.sql'):
            texts.append((source / name).read_text(encoding='utf-8'))
        self.assertFalse([text for text in texts if 'ß' in text])

    def test_default_text(self):
        group = {'first_name': 'Rufname8', 'salutation': 'Frau'}
        subject, body = requests.compose(group, [{'line': 'A · Rückblick 2025: Gesamtbeurteilung fehlt'}],
                                         sender_email=SENDER)
        self.assertEqual(subject, 'Mitarbeitenden-Dialog: Bitte Unterlagen vollständig nachreichen')
        self.assertTrue(body.startswith('<p>Liebe Rufname8</p>'))
        self.assertIn('<ul><li>A · Rückblick 2025: Gesamtbeurteilung fehlt</li></ul>', body)
        self.assertTrue(body.endswith('<p>Freundliche Grüsse<br>HR</p>'))
        self.assertEqual(requests.greeting({'first_name': 'Rufname7', 'salutation': 'Herr'}), 'Lieber Rufname7')
        self.assertEqual(requests.greeting({'first_name': '', 'salutation': 'Herr'}), 'Hallo')


if __name__ == '__main__':
    unittest.main()
