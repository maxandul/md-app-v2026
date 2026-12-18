"""One page each for the SAP export and for the master data; the former addresses lead there."""
import json
import re
import unittest
from urllib.parse import urlsplit, parse_qs
from tests import test_sap_export_workflow as export_fixtures
from tests import test_sap_staging as staging_fixtures
from tests.test_navigation import anchors


class SapExportPageTest(unittest.TestCase):
    setUp = export_fixtures.SapWorkflowTest.setUp
    tearDown = export_fixtures.SapWorkflowTest.tearDown
    document = export_fixtures.SapWorkflowTest.document
    batch = export_fixtures.SapWorkflowTest.batch

    def cycle(self, year, status='vorbereitung'):
        with self.db:
            return self.db.execute('''INSERT INTO cycles(review_year,outlook_year,status,sap_import_id,created_at)
                SELECT ?,?,?,sap_import_id,created_at FROM cycles WHERE id=?''', (year, year + 1, status, self.cycle_id)).lastrowid

    def opened(self, **args):
        response = self.client.get('/sap-export', query_string=args)
        self.assertEqual(response.status_code, 302)
        return urlsplit(response.location).path

    def test_the_address_opens_the_latest_open_cycle_else_the_latest(self):
        self.assertEqual(self.opened(), f'/abschluss-export/{self.cycle_id}/sap')
        closed = self.cycle(2026, 'abgeschlossen')
        # The newer cycle is closed: the open one stays the default.
        self.assertEqual(self.opened(), f'/abschluss-export/{self.cycle_id}/sap')
        self.assertEqual(self.opened(cycle_id=closed), f'/abschluss-export/{closed}/sap')
        with self.db:
            self.db.execute("UPDATE cycles SET status='abgeschlossen' WHERE id=?", (self.cycle_id,))
        self.assertEqual(self.opened(), f'/abschluss-export/{closed}/sap')
        # An unknown cycle falls back to the default.
        self.assertEqual(self.opened(cycle_id=999999), f'/abschluss-export/{closed}/sap')

    def test_one_page_with_the_choice_of_cycle_the_confirmation_and_the_files(self):
        other = self.cycle(2024, 'abgeschlossen')
        self.document()
        created = self.batch()
        self.document(self.db.execute("SELECT case_id FROM dialog_cases WHERE cycle_id=? AND case_id<>? AND employee_pn<>'111113' LIMIT 1",
                                      (self.cycle_id, self.case_id)).fetchone()[0])
        text = self.client.get('/sap-export', follow_redirects=True).text
        main = text[text.index('<main'):text.index('</main>')]
        self.assertIn('<h1>SAP-Datei erstellen</h1>', main)
        self.assertIn('Erstellen und Herunterladen bestätigen keine Verarbeitung in SAP.', main)
        # The choice of the cycle on top, the current one selected, sent to the one address.
        choice = re.search(r'<form method="get" action="/sap-export"[^>]*>.*?</form>', main, re.S).group(0)
        self.assertIn(f'<option value="{self.cycle_id}" selected>2025/2026', choice)
        self.assertIn(f'<option value="{other}">2024/2025', choice)
        self.assertLess(main.index('name="cycle_id"'), main.index('<h2>Bestätigen</h2>'))
        # What comes into the next file and the one confirmation.
        self.assertIn('SAP-Datei mit 1 Rückblick erstellen</button>', main)
        # Below, the files already made, folded, each opens its page.
        files = main[main.index('<details class="content-card" id="sap-dateien">'):]
        self.assertLess(main.index('<h2>Bestätigen</h2>'), main.index('id="sap-dateien"'))
        self.assertIn('Erstellte SAP-Dateien · 1', files)
        self.assertIn(f'<a href="/abschluss-export/batch/{created["id"]}">{created["filename"]}</a>', files)
        # The former table of all cycles is gone.
        self.assertNotIn('Abgeschlossene Gespräche', main)
        self.assertNotIn('Schutz vor Doppelverarbeitung', main)

    def test_a_file_still_has_its_page_and_leads_back(self):
        self.document()
        created = self.batch()
        page = self.client.get(f'/abschluss-export/batch/{created["id"]}')
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'href="/abschluss-export/{self.cycle_id}/sap"', page.text)

    def test_without_a_cycle_the_page_says_so(self):
        self.db.commit();self.db.execute('PRAGMA foreign_keys=OFF')
        with self.db:
            for table in ('sap_export_rows', 'sap_export_batches'):
                self.db.execute('DELETE FROM ' + table)
            self.db.execute('DELETE FROM cycles')
        response = self.client.get('/sap-export')
        self.assertEqual(response.status_code, 200)
        self.assertIn('<h1>SAP-Datei erstellen</h1>', response.text)
        self.assertIn('Noch kein Durchlauf vorhanden.', response.text)
        self.assertIn('Noch keine SAP-Datei erstellt.', response.text)

    def test_menu_pages_lead_to_the_one_page(self):
        for path in ('/daten', '/durchlauf', f'/durchlauf?cycle_id={self.cycle_id}'):
            with self.subTest(path=path):
                links = [urlsplit(href).path for _, href in anchors(self.client.get(path).text)]
                self.assertTrue({'/sap-export', f'/abschluss-export/{self.cycle_id}/sap'} & set(links), path)


class MasterDataPageTest(unittest.TestCase):
    setUp = staging_fixtures.SapStagingTest.setUp
    tearDown = staging_fixtures.SapStagingTest.tearDown
    frame = staging_fixtures.SapStagingTest.frame
    preview = staging_fixtures.SapStagingTest.preview
    changed = staging_fixtures.SapStagingTest.changed
    take_over = staging_fixtures.SapStagingTest.take_over

    def earlier_import(self):
        return self.db.execute('SELECT sap_import_id FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()[0]

    def finding(self, import_id, severity='blocking', status='open'):
        with self.db:
            self.db.execute('''INSERT INTO sap_import_issues(sap_import_id,issue_type,severity,person_number,employment_assignment,
                row_numbers_json,details_json,status,created_at) VALUES (?,?,?,?,?,?,?,?,?)''',
                (import_id, 'conflicting_duplicate', severity, '111113', '1', json.dumps([4, 5]), '{}', status, '2026-11-01T10:00:00+00:00'))

    def test_master_data_is_only_the_comparison(self):
        for path in ('/stammdaten', '/stammdaten?history=yes'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(urlsplit(response.location).path, '/stammdaten/abgleich')
        page = self.client.get('/stammdaten/abgleich').text
        self.assertNotIn('Bisherige Importhistorie', page)
        self.assertNotIn('href="/stammdaten?', page)
        self.assertNotIn('Importierte Datenstände', page)

    def test_earlier_files_and_their_findings_are_shown_folded_in_the_comparison(self):
        earlier = self.earlier_import()
        self.finding(earlier)
        self.finding(earlier, severity='warning', status='resolved')
        page = self.client.get('/stammdaten/abgleich').text
        section = page[page.index('<details class="content-card" id="dateien">'):]
        section = section[:section.index('</details>\n', section.index(f'id="import-{earlier}"')) + 10]
        self.assertIn('Verlauf der Dateien · 1', section)
        self.assertIn(f'<a href="#import-{earlier}">1 offener Widerspruch</a>', section)
        self.assertIn('<td>Vor Verarbeitung klären</td><td>Widersprüchliche Datensätze</td><td>111113</td><td>1</td><td>4, 5</td><td>Offen</td>', section)
        self.assertIn('<td>Prüfhinweis</td>', section)
        self.assertIn('<td>Geklärt</td>', section)
        self.assertNotIn(f'id="import-{earlier}" open', section)
        # The former checklist leads there, opened.
        response = self.client.get(f'/imports/{earlier}')
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response.location)
        self.assertEqual((target.path, parse_qs(target.query), target.fragment),
                         ('/stammdaten/abgleich', {'import_id': [str(earlier)]}, f'import-{earlier}'))
        opened = self.client.get(response.location).text
        self.assertIn('id="dateien" open', opened)
        self.assertIn(f'id="import-{earlier}" open', opened)
        self.assertEqual(self.client.get('/imports/999999').status_code, 404)

    def test_a_file_of_the_comparison_is_not_listed_twice(self):
        batch = self.changed()
        written = self.take_over(batch)
        self.assertIsNotNone(written)
        page = self.client.get('/stammdaten/abgleich').text
        files = page[page.index('<details class="content-card" id="dateien">'):]
        self.assertNotIn('Automatische Übernahme', files)
        response = self.client.get(f'/imports/{written}')
        target = urlsplit(response.location)
        self.assertEqual((target.path, parse_qs(target.query), target.fragment),
                         ('/stammdaten/abgleich', {'batch_id': [str(batch)]}, 'verlauf'))

    def test_without_earlier_files_the_section_is_absent(self):
        self.db.commit();self.db.execute('PRAGMA foreign_keys=OFF')
        with self.db:
            self.db.execute('DELETE FROM sap_import_issues')
            self.db.execute('DELETE FROM sap_imports')
        self.assertNotIn('Verlauf der Dateien', self.client.get('/stammdaten/abgleich').text)

    def test_no_page_links_to_the_former_master_data_pages(self):
        self.finding(self.earlier_import())
        former = re.compile(r'href="/stammdaten(\?[^"]*)?"|href="/imports/\d+')
        for path in ('/start', '/durchlauf', f'/durchlauf?cycle_id={self.cycle_id}', '/dialoge', '/einrichtung', '/hilfe',
                     '/stammdaten/abgleich', '/arbeit', '/arbeit/ziele', '/daten'):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(former.search(response.text))

    def test_goal_sources_stay_reachable_from_the_goals(self):
        links = [href for _, href in anchors(self.client.get('/arbeit/ziele').text)]
        self.assertIn('/zielquellen', links)
        # Reading in old outlooks is the upload of the goals page; the former address leads there.
        self.assertIn('id="upload"', self.client.get('/arbeit/ziele').text)
        self.assertTrue(self.client.get('/alte-ziele').location.endswith('/arbeit/ziele#upload'))


if __name__ == '__main__':
    unittest.main()
