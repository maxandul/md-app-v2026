"""One page for feedbacks per cycle and one way to bundle them.

Synthetic data only (invented names and personnel numbers); no Outlook and no mail is used.
"""
import re
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
from tests import test_feedback_workflow as fixtures


class FeedbackPageTest(unittest.TestCase):
    setUp = fixtures.FeedbackWorkflowTest.setUp
    tearDown = fixtures.FeedbackWorkflowTest.tearDown
    incoming = fixtures.FeedbackWorkflowTest.incoming
    confirm = fixtures.FeedbackWorkflowTest.confirm
    add = fixtures.FeedbackWorkflowTest.add
    jobs = fixtures.FeedbackWorkflowTest.jobs

    def other_cycle(self, review_year, status):
        sap = self.db.execute('SELECT sap_import_id FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()[0]
        with self.db:
            return self.db.execute("INSERT INTO cycles(review_year,outlook_year,sap_import_id,status,created_at) VALUES (?,?,?,?,'2026-12-01')",
                                   (review_year, review_year + 1, sap, status)).lastrowid

    def page(self, cycle_id):
        return f'/arbeit/jahresabschluss/{cycle_id}/feedback'

    def test_former_addresses_lead_to_the_feedback_page_of_the_cycle(self):
        year = self.db.execute('SELECT review_year FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()[0]
        older = self.other_cycle(year - 5, 'abgeschlossen')
        for path in ('/arbeit/feedback', '/arbeit/feedback?manager=111116&page=2', '/arbeit/jahresabschluss'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual((response.status_code, urlsplit(response.location).path), (302, self.page(self.cycle_id)))
        response = self.client.get('/arbeit/feedback', query_string={'year': year - 5})
        self.assertEqual(urlsplit(response.location).path, self.page(older))
        # Without any cycle both lead to the cycle page.
        with patch('webapp.year_end_routes.default_cycle', return_value=None):
            for path in ('/arbeit/feedback', '/arbeit/jahresabschluss', '/arbeit/jahresabschluss/feedback'):
                with self.subTest(path=path):
                    self.assertEqual(urlsplit(self.client.get(path).location).path, '/durchlauf')

    def test_choice_of_the_cycle_defaults_to_the_newest_open_cycle(self):
        year = self.db.execute('SELECT review_year FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()[0]
        newer = self.other_cycle(year + 3, 'abgeschlossen')
        page = self.client.get('/arbeit/jahresabschluss/feedback')
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'<strong aria-current="page">{year}/{year + 1}</strong>', page.text)
        self.assertIn(f'href="{self.page(newer)}">{year + 3}/{year + 4}</a>', page.text)
        # Every form of the page names its cycle, also when opened without one.
        actions = re.findall(r'<form method="post" action="([^"]+)"', page.text)
        self.assertTrue(actions)
        self.assertEqual(set(actions), {self.page(self.cycle_id)})
        with self.db:
            self.db.execute("UPDATE cycles SET status='abgeschlossen' WHERE id=?", (self.cycle_id,))
        page = self.client.get('/arbeit/jahresabschluss/feedback')
        self.assertIn(f'<strong aria-current="page">{year + 3}/{year + 4}</strong>', page.text)
        self.assertIn(f'href="{self.page(self.cycle_id)}">{year}/{year + 1}</a>', page.text)

    def test_detail_of_a_manager_has_no_bundling_form_and_leads_to_the_preview(self):
        self.add()
        detail = f'/feedback-collections/{self.cycle_id}/111116'
        page = self.client.get(detail)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('<form', page.text.split('<main', 1)[-1].split('</main>', 1)[0])
        self.assertNotIn('Sammel-PDF erstellen', page.text)
        self.assertIn('Feedback.pdf', page.text)
        link = re.search(r'<a class="button button--primary" href="([^"]+)">Bündeln</a>', page.text)[1].replace('&amp;', '&')
        target = urlsplit(link)
        self.assertEqual(target.path, self.page(self.cycle_id))
        self.assertEqual(parse_qs(target.query), {'mode': ['individual'], 'manager_pn': ['111116']})
        # The former second way answers no more and changes nothing.
        response = self.client.post(detail, data={'csrf_token': self.csrf, 'checked': 'yes', 'import_id': '1'})
        self.assertEqual(response.status_code, 405)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM feedback_bundles').fetchone()[0], 0)
        # The one way: preview on the feedback page, then confirm.
        preview = self.client.get(link)
        self.assertIn('Vorschau · 1 Führungskräfte', preview.text)
        token = re.search(r'name="review_token" value="([^"]+)"', preview.text)[1]
        response = self.client.post(self.page(self.cycle_id), data={'csrf_token': self.csrf, 'action': 'apply', 'checked': 'yes',
                                                                    'review_token': token})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.jobs()), 1)
        self.assertIn('Gespeicherte Bündel', self.client.get(detail).text)

    def test_feedback_page_offers_one_way_to_bundle(self):
        self.add()
        page = self.client.get(self.page(self.cycle_id)).text
        # A manager's row leads to the preview; there is no second form per manager.
        self.assertNotIn('name="mode" value="individual"', page)
        self.assertIn(f'href="{self.page(self.cycle_id)}?mode=individual&amp;manager_pn=111116">Bündeln</a>', page)
        self.assertIn(f'href="/feedback-collections/{self.cycle_id}/111116"', page)
        self.assertEqual(page.count('button--primary'), 1)

    def test_pages_link_the_feedback_page_directly(self):
        self.add()
        pages = ('/durchlauf', f'/durchlauf?cycle_id={self.cycle_id}', f'/abschluss-export/{self.cycle_id}/abschluss',
                 f'/arbeit/jahresabschluss/{self.cycle_id}', '/daten', '/ruecklaeufe', '/mitarbeitende/111116',
                 f'/feedback-collections/{self.cycle_id}/111116', '/arbeit?kind=Feedback')
        for path in pages:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, path)
                html = response.get_data(as_text=True)
                self.assertNotIn('href="/arbeit/feedback', html)
                self.assertNotIn('href="/arbeit/jahresabschluss"', html)
        cycle_page = self.client.get(f'/durchlauf?cycle_id={self.cycle_id}').text
        for href in (f'/arbeit/jahresabschluss/{self.cycle_id}"', f'{self.page(self.cycle_id)}"', f'/abschluss-export/{self.cycle_id}/abschluss"'):
            self.assertIn('href="' + href, cycle_page)
        # An incomplete collection waits for more feedbacks; its task stays under «Warten auf Rückmeldung».
        task = self.client.get('/arbeit?kind=Feedback&state=waiting').text
        self.assertIn(f'href="{self.page(self.cycle_id)}?mode=individual&amp;manager_pn=111116"', task)


if __name__ == '__main__':
    unittest.main()
