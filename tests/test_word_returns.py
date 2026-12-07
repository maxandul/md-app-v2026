"""Synthetic Word/PDF receipt sequences, reminders and HTTP assignment."""
import io
from datetime import date
from unittest import TestCase

from tests import test_mail_forwards as mail_fixtures
from tests.test_goal_import import word
from webapp.services import word_returns, part_queries, reminders, goal_review


class WordReturnsTest(TestCase):
    setUp = mail_fixtures.MailForwardsTest.setUp
    tearDown = mail_fixtures.MailForwardsTest.tearDown
    scan = mail_fixtures.MailForwardsTest.scan
    message = mail_fixtures.MailForwardsTest.message
    pdf = mail_fixtures.MailForwardsTest.pdf
    def review(self, name='Rueckblick.docx', **values):
        return word(self.root/name, review=True, **values)

    def obligation(self):
        return self.db.execute("SELECT * FROM hr_resolved_obligations WHERE case_id=? AND document_kind='review'", (self.case_id,)).fetchone()

    def stage_word(self, path):
        return word_returns.stage(self.db, path, filename=path.name, directory=self.root/'word')

    def test_word_first_pdf_later_and_repeat_in_other_channel(self):
        path = self.review()
        self.assertEqual(self.scan(self.message((path.name, path.read_bytes())))['moved'], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_goal_sources').fetchone()[0], 0)
        rows = part_queries.listing(self.db, state='word_only')['rows']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['case_id'], self.case_id)
        self.assertEqual(self.obligation()['status'], 'open')
        word_id = self.stage_word(path)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_word_returns').fetchone()[0], 1)
        self.scan(self.message(('Rueckblick.pdf', self.pdf()), entry='pdf'))
        self.assertEqual(part_queries.listing(self.db, state='word_only')['total'], 0)
        self.assertEqual(self.stage_word(path), word_id)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0], 1)
        self.assertEqual(len(list((self.root/'handoff').glob('*.pdf'))), 1)
        page = self.client.get('/arbeit/dialogteile/'+self.case_id+'/review')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Word als Ergänzung eingegangen', page.text)

    def test_pdf_first_word_and_joint_receipt_have_identical_final_state(self):
        for joint in (False, True):
            with self.subTest(joint=joint):
                if joint:
                    self.tearDown(); self.setUp()
                path = self.review()
                pdf = ('Rueckblick.pdf', self.pdf())
                if joint:
                    self.scan(self.message((path.name, path.read_bytes()), pdf))
                else:
                    self.scan(self.message(pdf))
                    self.scan(self.message((path.name, path.read_bytes()), entry='word'))
                self.assertEqual(part_queries.listing(self.db, state='word_only')['total'], 0)
                self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_goal_sources').fetchone()[0], 0)
                self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0], 1)
                self.assertEqual(len(list((self.root/'handoff').glob('*.pdf'))), 1)

    def test_personal_reminder_confirms_word_and_stops_pdf_request_after_receipt(self):
        self.stage_word(self.review())
        row = self.obligation()
        candidate = reminders.reminder_candidates(self.db, cycle_id=self.cycle_id, today=date(2027,1,1), obligation_ids=[row['id']])[0]
        self.assertIn('Word-Datei bereits eingegangen (Rueckblick.docx)', candidate['body_html'])
        self.assertIn('als PDF nachreichen', candidate['body_html'])
        self.scan(self.message(('Rueckblick.pdf', self.pdf(rating='Genügend'))))
        candidate = reminders.reminder_candidates(self.db, cycle_id=self.cycle_id, today=date(2027,1,1), obligation_ids=[row['id']])[0]
        self.assertIn('Hier fehlt nur der unterschriebene Scan', candidate['body_html'])
        self.assertNotIn('Diese Rückblicke fehlen noch', candidate['body_html'])
        self.assertNotIn('als PDF nachreichen', candidate['body_html'])

    def test_ambiguous_period_requires_explicit_assignment_with_csrf(self):
        word_id = self.stage_word(self.review(year=2024))
        row = self.db.execute('SELECT * FROM hr_word_returns WHERE id=?', (word_id,)).fetchone()
        self.assertIsNone(row['obligation_id'])
        page = self.client.get('/word-returns')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Zuordnung offen', page.text)
        values = dict(word_id=word_id, obligation_id=self.obligation()['id'], note='Jahr am Original geprüft')
        self.assertEqual(self.client.post('/word-returns', data=values).status_code, 400)
        self.client.post('/word-returns', data={**values, 'csrf_token':self.csrf})
        self.assertEqual(part_queries.listing(self.db, state='word_only')['total'], 1)
        with self.assertRaises(ValueError):
            word_returns.assign(self.db, word_id, self.obligation()['id'], 'Erneut zuordnen')

    def test_http_word_upload_is_never_a_goal_source(self):
        path = self.review()
        response = self.client.post('/word-pdf-imports', data={'csrf_token':self.csrf, 'word_pdf_files':(io.BytesIO(path.read_bytes()), path.name)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(part_queries.listing(self.db, state='word_only')['total'], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_goal_sources').fetchone()[0], 0)
        self.assertEqual(self.client.get('/word-returns/1/original').data, path.read_bytes())
        with self.assertRaisesRegex(ValueError, 'Word-Rückblicke'):
            goal_review.stage(self.db, path, filename=path.name, batch_id=self.group, origin_key='wrong')

    def test_historical_outlook_still_enters_goal_workflow(self):
        path = word(self.root/'Ausblick.docx')
        self.scan(self.message((path.name, path.read_bytes())))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_word_returns').fetchone()[0], 0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_goal_sources').fetchone()[0], 1)

    def test_real_tagged_review_uses_period_instead_of_goal_years(self):
        from tests.test_word_packages import synthetic_template
        from webapp.services.word_templates import render_word_form
        path = self.root/'Tagged.docx'
        synthetic_template(path, 'rb')
        path.write_bytes(render_word_form(path, kind='review', fields={'pn':'111113','datum_von':'01.01.2025','datum_bis':'31.12.2025'}))
        self.stage_word(path)
        self.assertEqual(part_queries.listing(self.db, state='word_only')['total'], 1)
