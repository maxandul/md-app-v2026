"""Pages of persons, analysis and export, and closure follow the page rules (docs/SEITENREGELN.md).

«Zu tun» or exactly one line «Nichts zu tun.», finished work folded with its count, a message after every click.
Synthetic data only (invented names, ``example.invalid``); no Outlook and no mail is used.
"""
import re
import unittest

from tests import test_analytics_workflow as analytics_fixtures
from tests import test_click_feedback as click
from tests import test_export_closure_guidance as export_fixtures
from tests import test_feedback_workflow as feedback_fixtures
from tests import test_person_file as file_fixtures
from tests import test_return_review as return_fixtures
from webapp.services import analytics


def todo(html):
    """The block «Zu tun», or '' when the page has nothing to do."""
    match = re.search(r'<section class="todo" id="[^"]*".*?</section>', html, re.S)
    return match.group(0) if match else ''


class PersonFilePageTest(unittest.TestCase):
    setUp = file_fixtures.PersonFileTest.setUp
    tearDown = file_fixtures.PersonFileTest.tearDown
    page = file_fixtures.PersonFileTest.page
    person = file_fixtures.PersonFileTest.person
    section = file_fixtures.PersonFileTest.section
    imported = return_fixtures.ReturnReviewTest.imported
    current = return_fixtures.ReturnReviewTest.current
    publish = return_fixtures.ReturnReviewTest.publish

    def test_waiting_for_the_manager_is_nothing_to_do_and_finished_parts_are_folded(self):
        file_fixtures.send_everything(self.db, self.cycle_id)  # the manager has both parts: nothing left to dispatch
        pn = self.person()
        html = self.page(f'/mitarbeitende/{pn}')
        self.assertEqual(todo(html), '')
        self.assertEqual(html.count('<strong>Nichts zu tun.</strong>'), 1)
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='complete' WHERE document_kind='review' AND dialog_event_id="
                            "(SELECT id FROM dialog_events WHERE legacy_case_id=?)", (self.case_id,))
        parts = self.section(self.page(f'/mitarbeitende/{pn}'), 'rueckblicke')
        shown, folded = parts.split('<details class="more-info" id="erledigte">')
        self.assertIn('<strong>Ausblick 2026</strong>', shown)
        self.assertNotIn('<strong>Rückblick 2025</strong>', shown)
        self.assertIn('<summary>1 erledigten anzeigen</summary>', folded)
        self.assertIn('<strong>Rückblick 2025</strong>', folded)
        html = self.page(f'/mitarbeitende/{pn}')
        self.assertIn('Rückblick 2025: abgeschlossen · Ausblick 2026: offen bei Rufname6 Nachname6', html)
        self.assertIn('<strong>Nichts zu tun.</strong> <span>Gewartet wird auf Rufname6 Nachname6.</span>', html)

    def test_open_return_is_the_task_of_the_file(self):
        pn = self.person()
        doc, _ = self.imported()
        task = todo(self.page(f'/mitarbeitende/{pn}'))
        self.assertIn('<h2 class="todo__label" id="zu-tun-titel">Zu tun</h2>', task)
        self.assertIn(f'/arbeit/ruecklaeufe/{doc}?back=/mitarbeitende/{pn}">Eingang öffnen</a>', task)

    def test_state_tag_names_exit_and_probation(self):
        pn = self.person()
        with self.db:
            self.db.execute("UPDATE employment_assignments SET probation_end='2999-12-31' WHERE person_number=?", (pn,))
        self.assertIn('state-tag--open">In Probezeit bis 31.12.2999</span>', self.page(f'/mitarbeitende/{pn}'))
        with self.db:
            self.db.execute("UPDATE employment_assignments SET active=0,exit_date='2026-12-31' WHERE person_number=?", (pn,))
        self.assertIn('state-tag--muted">Ausgetreten am 31.12.2026</span>', self.page(f'/mitarbeitende/{pn}'))

    def test_rare_actions_and_history_are_folded(self):
        pn = self.person()
        html = self.page(f'/mitarbeitende/{pn}')
        self.assertRegex(html, r'<details class="fold" id="weitere-aktionen">')
        self.assertRegex(html, r'<details class="fold" id="verlauf">')
        # Asked for, the history comes back open.
        self.assertRegex(self.page(f'/mitarbeitende/{pn}', verlauf=1), r'<details class="fold" id="verlauf" open>')

    def test_list_of_people_has_the_search_first_and_short_rows(self):
        html = self.page('/mitarbeitende', state='all')
        main = html.split('<main', 1)[1]
        self.assertLess(main.index('name="q"'), main.index('<table'))
        self.assertNotIn('Zuordnungsdetails', main)
        self.assertIn('Treffer', main)


class DataHubPageTest(unittest.TestCase):
    setUp = file_fixtures.PersonFileTest.setUp
    tearDown = file_fixtures.PersonFileTest.tearDown
    page = file_fixtures.PersonFileTest.page
    ready = export_fixtures.ExportClosureTest.ready

    def test_every_entry_says_what_it_is_for_and_counts_what_is_ready(self):
        html = self.page('/daten')
        self.assertIn('Datei mit den Gesamtbeurteilungen für den Massenupload in SAP.', html)
        self.assertEqual(len(re.findall(r'<li><div class="record-list__main"><a href="[^"]+"><strong>', html)), 5)
        self.assertNotIn('Rückblick bereit', html)
        self.ready()
        self.assertIn('state-tag--open">1 Rückblick bereit (Durchlauf 2025)</span>', self.page('/daten'))


class SapFilePageTest(unittest.TestCase):
    setUp = export_fixtures.ExportClosureTest.setUp
    tearDown = export_fixtures.ExportClosureTest.tearDown
    ready = export_fixtures.ExportClosureTest.ready
    token = export_fixtures.ExportClosureTest.token
    export = export_fixtures.ExportClosureTest.export

    def test_words_of_the_sap_file_replace_export_words(self):
        self.ready()
        first = self.export(self.token(self.client.get(f'/abschluss-export/{self.cycle_id}/sap')))
        pages = [self.client.get(f'/abschluss-export/{self.cycle_id}/sap').text, self.client.get(first.location).text,
                 self.client.get(f'/abschluss-export/{self.cycle_id}/abschluss').text]
        for html in pages:
            main = html.split('<main', 1)[1]
            for word in ('Exportumfang', 'Exportverlauf', 'Exportzeile', 'Exportnachweis', 'exportiert'):
                self.assertNotIn(word, main)
        self.assertIn('Schon in einer SAP-Datei', pages[0])
        self.assertIn('Erstellte SAP-Dateien · 1', pages[0])
        self.assertIn('Diese SAP-Datei herunterladen', todo(pages[1]))
        with self.assertRaisesRegex(ValueError, 'noch in keiner SAP-Datei'):
            from webapp.services import sap_export
            sap_export.collect_sap_upload_rows(self.db, self.cycle_id)

    def test_closure_refresh_says_what_happened_and_folds_clear_check_points(self):
        token = self.token(self.client.get(f'/abschluss-export/{self.cycle_id}/abschluss'))
        response = self.client.post(f'/abschluss-export/{self.cycle_id}/abschluss',
                                    data={'csrf_token': self.csrf, 'review_token': token, 'action': 'refresh'})
        self.assertIn('Prüfstand aktualisiert. Die Zahlen unten zeigen den jetzigen Stand.', click.messages(response.text))
        self.assertIn('Abschluss dokumentieren', todo(response.text))
        self.assertRegex(response.text, r'<summary>\d+ Prüfpunkte? ohne Offenes anzeigen</summary>')
        self.close = export_fixtures.ExportClosureTest.close.__get__(self)
        done = self.client.get(self.close(self.token(response)).location).text
        self.assertEqual(todo(done), '')
        self.assertIn('<strong>Nichts zu tun.</strong> <span>Der Durchlauf ist abgeschlossen.', done)


class ClarificationWordTest(unittest.TestCase):
    setUp = analytics_fixtures.AnalyticsWorkflowTest.setUp
    tearDown = analytics_fixtures.AnalyticsWorkflowTest.tearDown
    part = analytics_fixtures.AnalyticsWorkflowTest.part
    save = click.HrClarificationListTest.save

    def test_finished_is_called_erledigt_everywhere_and_stored_as_before(self):
        self.part(block={'higher_manager_requested': 'ja'})
        page = self.client.get(f'/hr-klaerungen?cycle_id={self.cycle_id}').text
        self.assertIn('<option value="abgeschlossen" >Erledigt</option>', page)
        self.assertNotIn('>Abgeschlossen</option>', page)
        response = self.save('abgeschlossen')
        self.assertTrue(click.messages(response.text)[0].startswith('Erledigt: '))
        self.assertNotIn('abgeschlossen', click.messages(response.text)[0])
        self.assertEqual(analytics.analytics_data(self.db, cycle_id=self.cycle_id)['followups'][0]['contact_status'], 'abgeschlossen')

    def test_analysis_shows_key_figures_first_and_explanations_folded(self):
        self.part(block={'higher_manager_requested': 'ja'})
        main = self.client.get(f'/auswertungen?cycle_id={self.cycle_id}').text.split('<main', 1)[1]
        self.assertLess(main.index('id="kennzahlen"'), main.index('<table'))
        self.assertIn('<dt>Pflichtdokumente eingegangen</dt>', main)
        self.assertGreaterEqual(main.count('<summary>Mehr dazu</summary>'), 3)
        self.assertNotIn('button--primary', main)


class FeedbackPagesTest(unittest.TestCase):
    setUp = feedback_fixtures.FeedbackWorkflowTest.setUp
    tearDown = feedback_fixtures.FeedbackWorkflowTest.tearDown
    incoming = feedback_fixtures.FeedbackWorkflowTest.incoming
    confirm = feedback_fixtures.FeedbackWorkflowTest.confirm
    add = feedback_fixtures.FeedbackWorkflowTest.add

    def url(self):
        return f'/arbeit/jahresabschluss/{self.cycle_id}/feedback'

    def test_nothing_new_is_one_line_new_feedbacks_are_the_task(self):
        html = self.client.get(self.url()).text
        self.assertEqual(todo(html), '')
        self.assertIn('<strong>Nichts zu tun.</strong> <span>Gewartet wird auf neue Feedbacks.</span>', html)
        self.add()
        html = self.client.get(self.url()).text
        self.assertIn('Alle vollständigen Feedbacks bündeln', todo(html))
        # Managers without new feedbacks are folded with their count.
        self.assertRegex(html, r'<summary>\d+ ohne neue Feedbacks anzeigen</summary>')

    def test_preview_and_bundling_say_what_happened(self):
        self.add()
        preview = self.client.post(self.url(), data={'csrf_token': self.csrf, 'mode': 'individual', 'manager_pn': '111116'})
        self.assertIn('Vorschau erstellt. Prüfe den Umfang und bestätige unten.', click.messages(preview.text))
        token = re.search(r'name="review_token" value="([^"]+)"', preview.text)[1]
        response = self.client.post(self.url(), data={'csrf_token': self.csrf, 'action': 'apply', 'checked': 'yes', 'review_token': token},
                                    follow_redirects=True)
        self.assertIn('Feedbacks gebündelt. Der Stand der Ablage je Führungskraft steht unten.', click.messages(response.text))
        self.assertIn('<h1>Ablage der Feedbacks</h1>', response.text)

    def test_year_end_overview_has_the_reminder_as_task_or_nothing_to_do(self):
        html = self.client.get(f'/arbeit/jahresabschluss/{self.cycle_id}').text
        task = todo(html)
        if task:
            self.assertIn('Führungskräfte mit überfälligen Unterlagen erinnern', task)
        else:
            self.assertIn('<strong>Nichts zu tun.</strong>', html)
        self.assertIn('<dt>Scan erforderlich</dt>', html)


if __name__ == '__main__':
    unittest.main()
