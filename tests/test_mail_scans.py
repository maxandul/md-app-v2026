"""Rücklauf package 1: filename boundary, scan reading and move-only retry."""
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from tests import test_return_automation as automation
from tests.e2_pdf_factory import form_pdf
from webapp.adapters.outlook import InboundAttachment, InboundMessage
from webapp.services import mail_intake, mail_scans
from webapp.services.mail_content import attachment_role, preview_text


class MailScansTest(TestCase):
    setUp = automation.ReturnAutomationTest.setUp
    tearDown = automation.ReturnAutomationTest.tearDown

    def message(self, entry='one', *, names=('Rueckblick.pdf',), body='Bitte Frist bis Freitag verlängern.'):
        pdf = form_pdf(self.root / 'mail-source.pdf').read_bytes()
        return InboundMessage(entry, '<' + entry + '>', 'eva@example.invalid', 'MD Rücklauf',
            datetime(2026, 12, 6, 12, tzinfo=timezone.utc),
            tuple(InboundAttachment(i, name, pdf) for i, name in enumerate(names, 1)), body_text=body)

    def scan(self, messages, move=None, errors=()):
        adapter = SimpleNamespace(read_messages=lambda **_: messages, read_errors=list(errors),
            move_message=move or (lambda **kw: 'moved-'+kw['entry_id']), forward_for_processing=Mock(return_value='notice'))
        return mail_intake.scan_outlook_inbox(self.db, mailbox_name='HR', target_folder='12 Mitarbeitenden-Dialog',
            inbox_dir=self.root/'inbox', pdf_dir=self.root/'pdf', handoff_dir=self.root/'handoff', adapter=adapter)

    def test_filename_roles_ignore_case_umlauts_and_separators_with_probation_first(self):
        for name in ('RÜCKBLICK.pdf', 'Rueckblick.pdf', 'RUECK-BLICK.pdf', 'AUSBLICK.pdf', 'Feedback.docx'):
            with self.subTest(name=name): self.assertEqual(attachment_role(name), 'regular')
        self.assertEqual(attachment_role('RUECKBLICK_Probe-Zeit.pdf'), 'probation')
        self.assertEqual(attachment_role('Mitarbeitenden-Dialog.pdf'), 'other')
        self.assertEqual(attachment_role('Scan.pdf'), 'other')

    def test_subject_body_and_valid_pdf_content_do_not_admit_neutral_attachment(self):
        with patch('webapp.services.mail_intake.inspect_pdf') as inspect:
            result = self.scan([self.message(names=('Scan.pdf',))])
        inspect.assert_not_called()
        self.assertEqual(result['ignored'], 1)
        for table in ('inbound_mail_messages', 'inbound_mail_attachments', 'hr_mail_texts', 'word_pdf_imports', 'official_documents'):
            self.assertEqual(self.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0], 0, table)
        self.assertEqual(mail_scans.overview(self.db)['scan_total'], 0)

    def test_scan_saves_text_and_original_location_without_creating_hr_work(self):
        text = 'Liebe Eva\n\nBitte die Frist verlängern. <script>alert(1)</script>\n\nFreundliche Grüsse\nLuca Winter'
        before = [tuple(r) for r in self.db.execute('SELECT id,due_date FROM document_obligations ORDER BY id')]
        result = self.scan([self.message(body=text)])
        self.assertEqual(result['moved'], 1)
        self.assertEqual(result['review'], 0)
        self.assertEqual(before, [tuple(r) for r in self.db.execute('SELECT id,due_date FROM document_obligations ORDER BY id')])
        item = mail_scans.overview(self.db)['scan_messages'][0]
        self.assertEqual(item['body_text'], text)
        self.assertEqual(item['preview_text'], 'Bitte die Frist verlängern. <script>alert(1)</script>')
        self.assertEqual(item['original_location'], '12 Mitarbeitenden-Dialog')
        self.assertIn('Angaben übernommen', item['attachments'][0]['progress'])
        page = self.client.get('/ruecklaeufe?tab=mail')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Mails dieses Durchgangs', page.text)
        self.assertIn('&lt;script&gt;', page.text)
        self.assertNotIn('<script>alert(1)</script>', page.text)
        self.assertIn('Stand der 1 Anhänge', page.text)

    def test_unreadable_body_shows_original_and_does_not_hold_up_attachment(self):
        message = replace(self.message(), body_text=None, body_read_error='Text nicht lesbar; Original in Outlook öffnen.')
        self.assertEqual(self.scan([message])['moved'], 1)
        self.assertIn('Text nicht lesbar', self.client.get('/ruecklaeufe?tab=mail').text)

    def test_foreign_pdf_is_not_parsed_even_when_its_content_is_a_valid_review(self):
        result = self.scan([self.message(names=('Rueckblick.pdf', 'Beilage.pdf'))])
        self.assertEqual(result['stored'], 1)
        self.assertEqual(result['review'], 0)
        self.assertEqual(result['moved'], 1)
        items = mail_scans.overview(self.db)['scan_messages'][0]['attachments']
        self.assertEqual(items[1]['stored_path'], '')
        self.assertIn('Fremdanlage', items[1]['progress'])

    def test_inline_logo_does_not_create_foreign_attachment_work(self):
        message = self.message()
        message = replace(message, attachments=message.attachments + (InboundAttachment(2, 'Logo.png', b'logo', is_inline=True),))
        self.assertEqual(self.scan([message])['moved'], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM inbound_mail_attachments').fetchone()[0], 1)

    def test_move_failure_retries_only_move_then_returned_original_is_left_alone(self):
        message = self.message()
        first = self.scan([message], move=Mock(side_effect=RuntimeError('Verschieben fehlgeschlagen')))
        self.assertEqual(first['moved'], 0)
        before = [tuple(r) for r in self.db.execute('SELECT * FROM official_documents')]
        second_move = Mock(return_value='new-entry')
        with patch('webapp.services.mail_intake.stage_pdf', side_effect=AssertionError('must not reimport')):
            self.assertEqual(self.scan([message], move=second_move)['moved'], 1)
        self.assertEqual(before, [tuple(r) for r in self.db.execute('SELECT * FROM official_documents')])
        second_move.assert_called_once()
        returned = replace(message, entry_id='returned-entry')
        third_move = Mock()
        self.assertEqual(self.scan([returned], move=third_move)['duplicates'], 1)
        third_move.assert_not_called()
        self.assertEqual(mail_scans.overview(self.db, scan_id=1)['scan_messages'][0]['original_location'], 'Posteingang')
        self.assertEqual(len(list((self.root/'handoff').glob('*.pdf'))), 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_mail_texts').fetchone()[0], 1)

    def test_interruption_keeps_text_attachment_and_receipt_for_next_scan(self):
        message = self.message()
        with patch('webapp.services.mail_intake._insert_attachment', side_effect=RuntimeError('Abbruch')):
            first = self.scan([message])
        self.assertEqual(first['failed'], 1)
        view = mail_scans.overview(self.db)
        self.assertEqual(view['scan_total'], 1)
        self.assertEqual(view['scan_messages'][0]['body_text'], message.body_text)
        self.assertEqual(self.scan([message])['moved'], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_pdf_imports').fetchone()[0], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM inbound_mail_attachments').fetchone()[0], 1)

    def test_outlook_failure_and_per_message_read_errors_remain_in_receipt(self):
        self.scan([], errors=['Mail konnte nicht entschlüsselt werden'])
        self.assertIn('nicht entschlüsselt', self.client.get('/ruecklaeufe?tab=mail').text)
        adapter = SimpleNamespace(read_messages=Mock(side_effect=RuntimeError('Outlook getrennt')))
        with self.assertRaisesRegex(RuntimeError, 'Outlook getrennt'):
            mail_intake.scan_outlook_inbox(self.db, mailbox_name='HR', target_folder='MD',
                inbox_dir=self.root/'inbox', pdf_dir=self.root/'pdf', handoff_dir=self.root/'handoff', adapter=adapter)
        self.assertEqual(mail_scans.overview(self.db)['scan']['error_message'], 'Outlook getrennt')

    def test_probation_is_attachment_specific_and_external_handoff_stays_visible(self):
        message = replace(self.message(), subject='Probezeit')
        self.assertEqual(self.scan([message])['moved'], 1)
        self.assertEqual(self.db.execute('SELECT contains_probation FROM inbound_mail_messages').fetchone()[0], 0)
        self.scan([self.message(entry='probation', names=('Rueckblick_Probe-Zeit.pdf',))])
        row = self.db.execute("SELECT * FROM inbound_mail_messages WHERE internet_message_id='<probation>'").fetchone()
        self.assertEqual(row['contains_probation'], 1)
        self.assertEqual(row['status'], 'moved')
        self.assertIn('Probezeitprozess', self.db.execute('SELECT body_text FROM hr_mail_forwards').fetchone()[0])

    def test_reading_list_handles_1001_messages_with_stable_pages(self):
        scan = mail_scans.start(self.db)
        with self.db:
            for i in range(1001):
                cursor = self.db.execute('''INSERT INTO inbound_mail_messages(outlook_entry_id,received_at,
                    sender_email,subject,status,created_at,updated_at) VALUES (?,'2026-12-06','test','Test','moved','now','now')''', (str(i),))
                self.db.execute('INSERT INTO hr_mail_scan_messages VALUES (?,?)', (scan, cursor.lastrowid))
        view = mail_scans.overview(self.db, page=41)
        self.assertEqual(view['scan_pages'], 41)
        self.assertEqual(view['scan_total'], 1001)
        self.assertEqual(len(view['scan_messages']), 1)
        self.assertEqual(self.client.get(f'/ruecklaeufe?tab=mail&mail_scan={scan}&mail_text_page=41').status_code, 200)
        for _ in range(51): mail_scans.start(self.db)
        self.assertEqual(len(mail_scans.overview(self.db)['scans']), 50)
        older = mail_scans.overview(self.db, before=3)
        self.assertEqual([r['id'] for r in older['scans']], [2, 1])
        self.assertEqual(self.client.get('/ruecklaeufe?tab=mail&mail_scan=9999').status_code, 400)


class MailPreviewTest(TestCase):
    def test_uncertain_boundaries_and_quoted_threads_stay_visible(self):
        for text in ('Hallo Eva, bitte bis Freitag warten.',
                     'Text\n\nFreundliche Grüsse\nBitte verlängere die Frist.',
                     'Text\n\nFreundliche Grüsse\nEva Sommer\n\nVon: Luca\nZusätzliche Frage'):
            with self.subTest(text=text): self.assertEqual(preview_text(text), text)
