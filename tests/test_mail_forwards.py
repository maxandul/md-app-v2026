"""Synthetic end-to-end notice, document outcome and recovery scenarios."""
import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_return_automation as automation
from tests.e2_pdf_factory import form_pdf
from webapp.adapters.outlook import InboundAttachment, InboundMessage, ForwardNotSubmittedError
from webapp.services import mail_intake, mail_forwards, mail_scans, hr_workflow, intake_views


class MailForwardsTest(TestCase):
    setUp = automation.ReturnAutomationTest.setUp
    tearDown = automation.ReturnAutomationTest.tearDown

    def message(self, *files, entry='one'):
        return InboundMessage(entry, '<'+entry+'>', 'luca@example.invalid', 'Unterlagen',
            datetime(2026,12,6,12,tzinfo=timezone.utc),
            tuple(InboundAttachment(i,name,content) for i,(name,content) in enumerate(files,1)), 'Bitte die Frist verlängern.')

    def pdf(self, **values):
        return form_pdf(self.root/'source.pdf', **values).read_bytes()

    def probation_case(self):
        with self.db:
            self.db.execute("UPDATE dialog_events SET event_type='probation_review' WHERE legacy_case_id=?", (self.case_id,))
            self.db.execute("UPDATE dialog_cases SET period_start='2025-01-01',period_end='2025-12-31' WHERE case_id=?", (self.case_id,))

    def scan(self, message, *, forward=None, move=None):
        self.forward = forward if forward is not None else Mock(return_value='notice-entry')
        adapter = SimpleNamespace(read_messages=lambda **_: [message], read_errors=[],
            forward_for_processing=self.forward, move_message=move or Mock(return_value='moved'))
        return mail_intake.scan_outlook_inbox(self.db, mailbox_name='HR', recipient_email='hr@example.invalid',
            target_folder='12 Mitarbeitenden-Dialog', inbox_dir=self.root/'inbox', pdf_dir=self.root/'pdf',
            handoff_dir=self.root/'handoff', adapter=adapter)

    def test_regular_plus_foreign_only_forwards_foreign_once_and_moves_original(self):
        message = self.message(('Rueckblick.pdf',self.pdf()), ('Beilage.xlsx',b'foreign'))
        self.assertEqual(self.scan(message)['moved'],1)
        call = self.forward.call_args.kwargs
        self.assertEqual(call['attachment_indices'],[2])
        self.assertEqual(call['recipient_email'],'hr@example.invalid')
        self.assertIn('Beilage.xlsx',call['body_text'])
        self.assertIn('luca@example.invalid',call['body_text'])
        self.assertIn('2026-12-06T12:00:00',call['body_text'])
        self.assertEqual(len(list((self.root/'handoff').glob('*.pdf'))),1)
        again = Mock()
        self.scan(message,forward=again)
        again.assert_not_called()
        page = self.client.get('/ruecklaeufe?tab=mail&mail_scan=1')
        self.assertEqual(page.status_code,200)
        self.assertIn('An Outlook zum Versand übergeben',page.text)
        self.assertIn('Beilage.xlsx',page.text)

    def test_probation_yes_and_no_are_handed_off_before_notice(self):
        self.probation_case()
        for decision in ('Ja','Nein'):
            with self.subTest(decision=decision):
                # Independent document case for each subtest.
                if decision=='Nein':
                    self.tearDown();self.setUp();self.probation_case()
                message=self.message(('Rueckblick_Probezeit.pdf',self.pdf(probation=True,employment_continues=decision)))
                def send(**kwargs):
                    self.assertEqual(len(list((self.root/'handoff').glob('*.pdf'))),1)
                    self.assertIn('wurde im Personaldossier-Ausgang abgelegt',kwargs['body_text'])
                    return 'notice'
                self.assertEqual(self.scan(message,forward=send)['moved'],1)
                self.assertEqual(intake_views.counts(self.db)['pdf'],0)

    def test_mixed_probation_files_report_individual_results_in_one_notice(self):
        self.probation_case()
        message=self.message(('Rueckblick_Probezeit_Ja.pdf',self.pdf(probation=True)),
            ('Rueckblick_Probezeit_offen.pdf',self.pdf(probation=True,blank_optional=True)),
            ('Ausblick.pdf',self.pdf(kind='outlook',pn='999999')),
            ('Beilage.xlsx',b'foreign'))
        self.assertEqual(self.scan(message)['moved'],1)
        self.forward.assert_called_once()
        call=self.forward.call_args.kwargs
        self.assertEqual(call['attachment_indices'],[1,2,4])
        self.assertIn('wurde im Personaldossier-Ausgang abgelegt',call['body_text'])
        self.assertIn('Anstellungsentscheid fehlt',call['body_text'])
        self.assertIn('Ablage im Personaldossier in der MD-App',call['body_text'])
        self.assertEqual(len(hr_workflow.pending_pdfs(self.db)),2)
        self.assertEqual(intake_views.counts(self.db)['mail'],0)

    def test_identity_conflict_goes_entirely_to_mailbox_and_cannot_reopen(self):
        self.probation_case()
        other=self.db.execute("SELECT first_name,last_name FROM persons WHERE person_number<>'111113' AND first_name<>'' AND last_name<>'' LIMIT 1").fetchone()
        name=other['first_name']+' '+other['last_name']
        message=self.message(('Rueckblick_Probezeit.pdf',self.pdf(probation=True,employee_name=name,blank_optional=True)))
        self.assertEqual(self.scan(message)['moved'],1)
        notice=mail_forwards.get(self.db,1)
        self.assertIn(name,notice['body_text'])
        self.assertIn('111113',notice['body_text'])
        self.assertIn('Anstellungsentscheid fehlt',notice['body_text'])
        self.assertIn('nicht ins Personaldossier',notice['body_text'])
        self.assertEqual(intake_views.counts(self.db)['pdf'],0)
        self.assertEqual(len(hr_workflow.pending_pdfs(self.db)),0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_external_probation_imports').fetchone()[0],1)
        item=self.db.execute('SELECT * FROM word_pdf_imports').fetchone()
        page=self.client.get('/word-pdf-imports/'+str(item['id']))
        self.assertEqual(page.status_code,200)
        self.assertIn('Bearbeitung dieses Eingangs in der MD-App ist abgeschlossen',page.text)
        response=self.client.post('/word-pdf-imports/'+str(item['id']),data={'csrf_token':self.csrf,'action':'reopen'})
        self.assertEqual(response.status_code,409)
        from webapp.services.word_pdf_imports import stage_pdf
        path=self.root/'repeat.pdf';path.write_bytes(message.attachments[0].content)
        self.assertEqual(stage_pdf(self.db,path,filename='Probezeit.pdf',directory=self.root/'incoming')[0],item['id'])
        self.scan(message,forward=Mock(side_effect=AssertionError('must not resend')))
        self.assertEqual(intake_views.counts(self.db)['pdf'],0)

    def test_regular_identity_conflict_remains_in_app(self):
        other=self.db.execute("SELECT first_name,last_name FROM persons WHERE person_number<>'111113' AND first_name<>'' LIMIT 1").fetchone()
        message=self.message(('Rueckblick.pdf',self.pdf(employee_name=other['first_name']+' '+other['last_name'])))
        self.assertEqual(self.scan(message)['moved'],1)
        self.forward.assert_not_called()
        self.assertEqual(len(hr_workflow.pending_pdfs(self.db)),1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def test_failed_conflict_notice_stays_open_until_documented_manual_forward(self):
        self.probation_case()
        other=self.db.execute("SELECT first_name,last_name FROM persons WHERE person_number<>'111113' AND first_name<>'' LIMIT 1").fetchone()
        message=self.message(('Rueckblick_Probezeit.pdf',self.pdf(probation=True,employee_name=other['first_name']+' '+other['last_name'])))
        self.scan(message,forward=Mock(side_effect=ForwardNotSubmittedError('Outlook nicht verfügbar')))
        self.assertEqual(intake_views.counts(self.db)['pdf'],1)
        response=self.client.post('/mail-inbox/1/forward-outcome',data={'csrf_token':self.csrf,
            'checked':'yes','outcome':'submitted','note':'Originalformular und sämtliche Aufträge in Outlook manuell an HR weitergegeben.'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(intake_views.counts(self.db)['pdf'],0)
        page=self.client.get('/ruecklaeufe?tab=documents&pdf_status=external')
        self.assertEqual(page.status_code,200)
        self.assertIn('Zuordnung an Postfachbetreuung übergeben',page.text)
        self.assertNotIn('Prüfung wieder öffnen',page.text)
        blocked=Mock();self.assertEqual(self.scan(message,forward=blocked)['moved'],1);blocked.assert_not_called()

    def test_known_send_failure_retries_notice_without_reimporting_other_document(self):
        message=self.message(('Rueckblick.pdf',self.pdf()),('Beilage.xlsx',b'foreign'))
        move=Mock()
        result=self.scan(message,forward=Mock(side_effect=ForwardNotSubmittedError('Outlook nicht verfügbar')),move=move)
        self.assertEqual(result['moved'],0);move.assert_not_called()
        self.assertEqual(mail_forwards.get(self.db,1)['status'],'failed')
        with patch('webapp.services.mail_intake.stage_pdf',side_effect=AssertionError('must not reimport')):
            self.assertEqual(self.scan(message)['moved'],1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],1)
        self.assertEqual(len(list((self.root/'handoff').glob('*.pdf'))),1)

    def test_uncertain_send_requires_outlook_check_before_any_retry(self):
        message=self.message(('Rueckblick.pdf',self.pdf()),('Beilage.xlsx',b'foreign'))
        self.scan(message,forward=Mock(side_effect=RuntimeError('Send unterbrochen')))
        self.assertEqual(mail_forwards.get(self.db,1)['status'],'uncertain')
        blocked=Mock();self.assertEqual(self.scan(message,forward=blocked)['moved'],0);blocked.assert_not_called()
        page=self.client.get('/ruecklaeufe?tab=mail&mail_scan=1')
        self.assertIn('Versandausgang unklar',page.text)
        response=self.client.post('/mail-inbox/1/forward-outcome',data={'csrf_token':self.csrf,'checked':'yes','outcome':'submitted','note':'Gesendete Hinweismail in Outlook gefunden.'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(mail_forwards.get(self.db,1)['status'],'submitted')
        self.assertEqual(self.scan(message,forward=blocked)['moved'],1);blocked.assert_not_called()

    def test_uncertain_send_can_be_explicitly_released_after_confirmed_non_submission(self):
        message=self.message(('Rueckblick.pdf',self.pdf()),('Beilage.xlsx',b'foreign'))
        self.scan(message,forward=Mock(side_effect=RuntimeError('Send unterbrochen')))
        mail_forwards.reconcile(self.db,1,submitted=False,note='Outlook geprüft: nicht übergeben, Entwurf entfernt.')
        self.assertEqual(self.scan(message)['moved'],1)
        self.forward.assert_called_once()

    def test_notice_success_move_failure_only_retries_move(self):
        message=self.message(('Rueckblick.pdf',self.pdf()),('Beilage.xlsx',b'foreign'))
        self.scan(message,move=Mock(side_effect=RuntimeError('Verschieben fehlgeschlagen')))
        blocked=Mock();self.assertEqual(self.scan(message,forward=blocked)['moved'],1);blocked.assert_not_called()
        self.assertEqual(mail_forwards.get(self.db,1)['status'],'submitted')

    def test_interruption_after_outlook_submission_keeps_reservation_and_prevents_resend(self):
        message=self.message(('Rueckblick.pdf',self.pdf()),('Beilage.xlsx',b'foreign'))
        with patch('webapp.services.mail_forwards.finish_submission',side_effect=RuntimeError('Datenbankabschluss unterbrochen')):
            self.scan(message)
        self.forward.assert_called_once()
        self.assertEqual(mail_forwards.get(self.db,1)['status'],'processing')
        blocked=Mock();self.assertEqual(self.scan(message,forward=blocked)['moved'],0);blocked.assert_not_called()
        mail_forwards.reconcile(self.db,1,submitted=True,note='Hinweismail in Outlook gefunden.')
        self.assertEqual(self.scan(message,forward=blocked)['moved'],1);blocked.assert_not_called()

    def test_uncertain_rpa_is_reported_and_never_copied_twice(self):
        self.probation_case()
        message=self.message(('Rueckblick_Probezeit.pdf',self.pdf(probation=True)))
        with patch('webapp.services.dossier_files.publish_copy',side_effect=OSError('RPA-Ordner nicht erreichbar')):
            self.assertEqual(self.scan(message)['moved'],1)
        self.assertIn('konnte nicht bestätigt werden',self.forward.call_args.kwargs['body_text'])
        self.assertIn('RPA-Ordner nicht erreichbar',self.forward.call_args.kwargs['body_text'])
        self.scan(message)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_return_handoffs').fetchone()[0],1)

    def test_generated_notice_is_ignored(self):
        message=replace(self.message(('Probezeit.pdf',b'notice')),generated_notice=True)
        self.assertEqual(self.scan(message)['ignored'],1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM inbound_mail_messages').fetchone()[0],0)
