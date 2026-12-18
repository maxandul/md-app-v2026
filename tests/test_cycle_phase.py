"""The app derives the phase of a cycle; closing and reopening stay deliberate steps. Synthetic data only."""
import re
import unittest
from urllib.parse import urlsplit

from tests import test_goal_workflow as fixtures
from tests.test_reminder_batches import send_everything
from webapp.services import cycles


class CyclePhaseTest(unittest.TestCase):
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def phase(self):
        cycle = self.db.execute('SELECT * FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()
        return cycles.cycle_phase(self.db, cycle)

    def stored(self):
        return self.db.execute('SELECT status FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()[0]

    def head(self):
        """The phase word in the head of the cycle page."""
        html = self.client.get(f'/durchlauf?cycle_id={self.cycle_id}').get_data(as_text=True)
        return re.search(r'<h1>[^<]*</h1><span class="state-tag state-tag--\w+" data-phase="(\w+)">([^<]*)</span>', html).groups()

    def step(self, number):
        html = self.client.get(f'/durchlauf?cycle_id={self.cycle_id}').get_data(as_text=True)
        body = html.split(f'<section class="content-card" data-step="{number}">')[1]
        return body[:body.index('</section>')]

    def return_one(self):
        """One review of the cycle came back (as a registered return marks it)."""
        with self.db:
            self.db.execute("""UPDATE document_obligations SET status='received' WHERE id=(
                SELECT o.id FROM document_obligations o JOIN dialog_events e ON e.id=o.dialog_event_id
                WHERE e.cycle_id=? AND o.document_kind='review' ORDER BY o.id LIMIT 1)""", (self.cycle_id,))

    def close(self):
        cycles.close_cycle(self.db, cycle_id=self.cycle_id, external_checked=True,
                           closure_reason='Restfälle werden nachbearbeitet', closure_owner='HR Test')

    def test_phase_follows_dispatch_and_returns_and_stays_closed(self):
        self.assertEqual(self.phase(), 'vorbereitung')
        self.assertEqual(self.head(), ('vorbereitung', 'Vorbereitung'))
        send_everything(self.db, self.cycle_id)
        self.assertEqual(self.phase(), 'versand')
        self.assertEqual(self.head(), ('versand', 'Versand'))
        self.return_one()
        self.assertEqual(self.phase(), 'ruecklauf')
        self.assertEqual(self.head(), ('ruecklauf', 'Rücklauf'))
        self.close()
        self.assertEqual(self.head(), ('abgeschlossen', 'Abgeschlossen'))
        # Further returns do not open a closed cycle.
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='complete' WHERE status='open'")
        self.assertEqual(self.phase(), 'abgeschlossen')
        cycles.reopen_cycle(self.db, cycle_id=self.cycle_id)
        self.assertEqual(self.phase(), 'ruecklauf')
        self.assertNotEqual(self.stored(), 'abgeschlossen')

    def test_an_open_value_written_by_hand_changes_nothing(self):
        for stored in ('versand', 'ruecklauf', 'vorbereitung'):
            with self.subTest(stored=stored):
                with self.db:
                    self.db.execute('UPDATE cycles SET status=? WHERE id=?', (stored, self.cycle_id))
                self.assertEqual(self.head(), ('vorbereitung', 'Vorbereitung'))
                self.assertIn('Vorbereitung', self.client.get('/sap-export', follow_redirects=True).get_data(as_text=True))
        send_everything(self.db, self.cycle_id)
        with self.db:
            self.db.execute("UPDATE cycles SET status='vorbereitung' WHERE id=?", (self.cycle_id,))
        self.assertEqual(self.head(), ('versand', 'Versand'))

    def test_closure_from_every_open_phase_with_the_existing_conditions(self):
        for prepare in (lambda: None, lambda: send_everything(self.db, self.cycle_id), self.return_one):
            prepare()
            before = self.phase()
            with self.subTest(phase=before):
                with self.assertRaisesRegex(ValueError, 'Abschlussprüfung'):
                    cycles.close_cycle(self.db, cycle_id=self.cycle_id)
                with self.assertRaisesRegex(ValueError, 'offene Aufgaben'):
                    cycles.close_cycle(self.db, cycle_id=self.cycle_id, external_checked=True)
                self.assertEqual(self.phase(), before)
                self.close()
                self.assertEqual(self.stored(), 'abgeschlossen')
                record = self.db.execute('SELECT * FROM workflow_cycle_closures WHERE cycle_id=?', (self.cycle_id,)).fetchone()
                self.assertEqual(record['owner'], 'HR Test')
                with self.assertRaisesRegex(ValueError, 'bereits abgeschlossen'):
                    self.close()
                cycles.reopen_cycle(self.db, cycle_id=self.cycle_id)
                self.assertEqual(self.phase(), before)
        with self.assertRaisesRegex(ValueError, 'nicht abgeschlossen'):
            cycles.reopen_cycle(self.db, cycle_id=self.cycle_id)

    def test_reviewed_closure_works_before_any_dispatch(self):
        page = self.client.get(f'/abschluss-export/{self.cycle_id}/abschluss')
        token = re.search('name="review_token" value="([^"]+)"', page.get_data(as_text=True)).group(1)
        form = {'csrf_token': self.csrf, 'review_token': token, 'closure_reason': 'Restfälle fachlich weiterverfolgen',
                'closure_owner': 'HR Test'}
        # Without the confirmation nothing is closed.
        self.client.post(f'/abschluss-export/{self.cycle_id}/abschluss', data=form)
        self.assertEqual(self.phase(), 'vorbereitung')
        response = self.client.post(f'/abschluss-export/{self.cycle_id}/abschluss', data={**form, 'external_checked': 'yes'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.phase(), 'abgeschlossen')
        self.assertIsNotNone(self.db.execute('SELECT 1 FROM workflow_cycle_closures WHERE cycle_id=?', (self.cycle_id,)).fetchone())

    def test_step_five_offers_closure_then_reopening(self):
        body = self.step(5)
        self.assertIn(f'href="/abschluss-export/{self.cycle_id}/abschluss">Durchlauf abschliessen</a>', body)
        self.assertNotIn('Wieder öffnen', body)
        self.assertEqual(len(re.findall(r'class="button[" ]', body)), 1)
        self.close()
        body = self.step(5)
        self.assertNotIn('Durchlauf abschliessen', body)
        self.assertIn('Restfälle: HR Test', body)
        self.assertIn('Wieder öffnen</button>', body)
        self.assertIn('data-confirm=', body)
        self.assertIn('>Nächsten Durchlauf vorbereiten</a>', body)
        self.assertEqual(len(re.findall(r'class="button[" ]', body)), 1)
        response = self.client.post(f'/durchlauf/{self.cycle_id}/wieder-oeffnen', data={'csrf_token': self.csrf})
        self.assertEqual(urlsplit(response.location).path, '/durchlauf')
        self.assertEqual(self.phase(), 'vorbereitung')
        action = self.db.execute("SELECT action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(action, 'cycle_reopened')
        # The closure record stays as evidence.
        self.assertIsNotNone(self.db.execute('SELECT 1 FROM workflow_cycle_closures WHERE cycle_id=?', (self.cycle_id,)).fetchone())
        # Without the token of the page nothing is reopened.
        self.close()
        self.assertEqual(self.client.post(f'/durchlauf/{self.cycle_id}/wieder-oeffnen').status_code, 400)
        self.assertEqual(self.stored(), 'abgeschlossen')

    def test_a_former_phase_switch_changes_nothing(self):
        for status in ('versand', 'ruecklauf', 'vorbereitung'):
            with self.subTest(status=status):
                response = self.client.post(f'/cycles/{self.cycle_id}/status', data={'status': status}, follow_redirects=True)
                self.assertIn('Die App führt die Phase des Durchlaufs selbst', response.get_data(as_text=True))
                self.assertEqual(self.stored(), 'vorbereitung')
        self.close()
        self.client.post(f'/cycles/{self.cycle_id}/status', data={'status': 'ruecklauf'})
        self.assertEqual(self.stored(), 'abgeschlossen')
        self.assertEqual(self.client.post('/cycles/999999/status', data={'status': 'versand'}).status_code, 404)

    def test_former_addresses_lead_to_the_cycle_page(self):
        for path, expected in ((f'/cycles/{self.cycle_id}', f'cycle_id={self.cycle_id}'),
                               ('/?view=cycles', ''), (f'/?view=cycles&cycle_id={self.cycle_id}', f'cycle_id={self.cycle_id}')):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(urlsplit(response.location).path, '/durchlauf')
                self.assertEqual(urlsplit(response.location).query, expected)
                self.assertEqual(self.client.get(path, follow_redirects=True).status_code, 200)
        self.assertEqual(urlsplit(self.client.get('/').location).path, '/start')
        self.assertEqual(self.client.get('/cycles/999999', follow_redirects=True).status_code, 404)

    def test_no_page_links_to_the_former_cycle_pages(self):
        self.close()
        former = re.compile(r'href="/cycles/\d+"|view=cycles|/cycles/\d+/status')
        for path in ('/start', '/arbeit', '/durchlauf', f'/durchlauf?cycle_id={self.cycle_id}', '/dialoge', '/sap-export',
                     f'/abschluss-export/{self.cycle_id}/abschluss', '/hilfe', '/daten'):
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(former.search(response.get_data(as_text=True)))


if __name__ == '__main__':
    unittest.main()
