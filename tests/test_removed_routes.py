"""Addresses no page, form, redirect or script used any more are gone and change nothing.

Synthetic data only (invented names, ``example.invalid``); no Outlook and no mail is used.
"""
import io
import re
import unittest
from datetime import date

from tests import test_person_file as file_fixtures
from tests.test_word_dispatch import FakeOutlook
from webapp.services import reminders

REMOVED_ENDPOINTS = ('main.prepare_reminder_drafts', 'main.mark_reminder_sent', 'main.preview_word_pdfs',
                     'main.upload_pdf_returns', 'main.upload_sap_import', 'year_end.reminder')
# Any form or link to one of the removed addresses on a page.
REMOVED_LINK = re.compile(r'/cycles/\d+/reminder-drafts|/reminders/\d+/sent-confirmed|/arbeit/jahresabschluss/\d+/erinnerung'
                          r'|/word-pdf-preview|/pdf-returns|"/imports"')


class RemovedRoutesTest(unittest.TestCase):
    setUp = file_fixtures.PersonFileTest.setUp
    tearDown = file_fixtures.PersonFileTest.tearDown
    person = file_fixtures.PersonFileTest.person

    def snapshot(self):
        """Every table and every stored or handed-off file."""
        tables = [r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        rows = {t: [tuple(r) for r in self.db.execute(f'SELECT * FROM "{t}" ORDER BY rowid')] for t in tables}
        files = sorted(str(p.relative_to(self.root)) for p in self.root.rglob('*') if p.is_file() and p.suffix != '.sqlite3'
                       and not p.name.startswith('db.sqlite3'))
        return rows, files

    def test_removed_addresses_answer_not_found_and_change_nothing(self):
        reminders.create_reminder_drafts(self.db, cycle_id=self.cycle_id, manager_pns=['111116'],
                                         sender_email='hr@example.invalid', adapter=FakeOutlook(), today=date(2027, 1, 1))
        reminder = self.db.execute('SELECT id FROM reminders ORDER BY id DESC LIMIT 1').fetchone()[0]
        pdf = b'%PDF-1.4\n%synthetisch\n'
        requests = (
            (f'/cycles/{self.cycle_id}/reminder-drafts', {'selection': 'all', 'manager_pn': '111116'}),
            (f'/reminders/{reminder}/sent-confirmed', {}),
            (f'/arbeit/jahresabschluss/{self.cycle_id}/erinnerung', {'review_token': 'x'}),
            ('/word-pdf-preview', {'word_pdf_files': (io.BytesIO(pdf), 'rueckblick.pdf')}),
            ('/pdf-returns', {'pdf_files': (io.BytesIO(pdf), 'rueckblick.pdf')}),
            ('/imports', {'sap_file': (io.BytesIO(b'PK synthetisch'), 'sap.xlsx')}),
        )
        before = self.snapshot()
        for path, data in requests:
            with self.subTest(path=path):
                response = self.client.post(path, data={'csrf_token': self.csrf, **data},
                                            content_type='multipart/form-data')
                self.assertIn(response.status_code, (404, 405))
                self.assertIn(self.client.get(path).status_code, (404, 405))
        self.assertEqual(self.snapshot(), before)
        for endpoint in REMOVED_ENDPOINTS:
            self.assertNotIn(endpoint, self.app.view_functions)

    def test_no_page_offers_a_removed_address(self):
        for path in ('/start', '/arbeit', '/durchlauf', f'/durchlauf?cycle_id={self.cycle_id}', '/dialoge',
                     f'/dialoge?cycle_id={self.cycle_id}', '/ruecklaeufe', '/ruecklaeufe?tab=mail', '/ruecklaeufe?tab=returns',
                     '/arbeit/dialogteile', f'/arbeit/dialogteile/{self.case_id}/review', f'/arbeit/erinnern?cycle_id={self.cycle_id}',
                     '/arbeit/jahresabschluss', f'/arbeit/jahresabschluss/{self.cycle_id}', '/stammdaten/abgleich',
                     '/stammdaten?history=yes', '/sap-export', '/einrichtung', '/hilfe', f'/mitarbeitende/{self.person()}'):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(REMOVED_LINK.search(response.get_data(as_text=True)))


if __name__ == '__main__':
    unittest.main()
