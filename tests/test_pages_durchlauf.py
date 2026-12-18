"""Page rules on «Heute», the cycle page, the master data comparison and planning conversations.

Each test checks a state of a rebuilt page: «Zu tun» against «Nichts zu tun», folded parts,
the message after a click. Synthetic data only (invented names, ``example.invalid``).
"""
import re
import unittest
from urllib.parse import parse_qs, urlsplit

from tests import test_goal_workflow as goals
from tests import test_part_actions as part_actions
from tests.test_sap_overview import SapGroupsFixture
from tests.test_sap_rules import EMPLOYEES, sap_row, stock_rows


def messages(html):
    return re.findall(r'class="message message--(\w+)"', html)


class MasterDataPageTest(SapGroupsFixture, unittest.TestCase):
    def test_nothing_to_decide_is_one_line_and_the_order_follows_the_rules(self):
        self.upload(stock_rows())
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('<h1>Stammdaten-Abgleich</h1>', page)
        self.assertIn('<title>Stammdaten-Abgleich', page)
        self.assertIn('<p class="todo todo--none" id="zu-entscheiden"><strong>Nichts zu entscheiden.</strong>', page)
        self.assertIn('state-tag--done">Nichts zu entscheiden</span>', page)
        order = [page.index(text) for text in ('id="zu-entscheiden"', 'Ergebnis der letzten Datei',
                                               'Neue Datei hochladen', 'id="verlauf"')]
        self.assertEqual(order, sorted(order))
        # The long explanation of the upload stands behind «Mehr dazu»; the history is folded.
        upload = page[page.index('Neue Datei hochladen'):page.index('id="verlauf"')]
        self.assertLess(upload.index('<summary>Mehr dazu</summary>'), upload.index('Ein Austrittsdatum wird nie abgeleitet'))
        self.assertRegex(page, r'<details class="fold" id="verlauf"><summary>')
        for old in ('SAP-Daten ', 'SAP-Abgleich', 'Der Export ist'):
            self.assertNotIn(old, page)

    def test_a_decision_shows_in_the_block_to_do_and_in_the_tag(self):
        self.with_cycle()
        self.upload(stock_rows() + [sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Andere OE'})])
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('<section class="todo" id="zu-entscheiden"', page)
        self.assertIn('>Zu entscheiden</h2>', page)
        self.assertIn('state-tag--warning">1 zu entscheiden</span>', page)
        self.assertIn('id="gruppe-conflict"', page)
        self.assertNotIn('todo--none', page)

    def test_person_page_is_named_after_the_comparison_and_folds_its_history(self):
        self.with_cycle()
        self.upload(stock_rows() + [sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Andere OE'})])
        row = self.row_of('conflict', EMPLOYEES[4])
        page = self.client.get(f"/stammdaten/abgleich/person/{row['change_id']}").text
        self.assertIn('<a href="/stammdaten/abgleich">Stammdaten-Abgleich</a><span class="breadcrumb__sep" aria-hidden="true">/</span>'
                      '<span aria-current="page">Änderung</span>', page)
        self.assertIn('<details class="fold" id="verlauf">', page)
        self.assertNotIn('<details class="fold" id="verlauf" open>', page)


class PlanningPagesTest(unittest.TestCase):
    setUp = goals.GoalWorkflowTest.setUp
    tearDown = goals.GoalWorkflowTest.tearDown

    def test_today_folds_the_single_tasks_below_the_three_blocks(self):
        page = self.client.get('/start').text
        self.assertIn('<h1>Heute</h1>', page)
        self.assertRegex(page, r'<details class="fold" id="aufgaben"><summary>')
        self.assertLess(page.index('data-today="decide"'), page.index('id="aufgaben"'))
        self.assertRegex(page, r'class="state-tag state-tag--(warning|done)">')

    def test_cycle_page_shows_the_phase_as_state_tag(self):
        page = self.client.get('/durchlauf', query_string={'cycle_id': self.cycle_id}).text
        self.assertRegex(page, r'<h1>Durchlauf \d{4}/\d{4}</h1><span class="state-tag state-tag--\w+" data-phase="\w+">')

    def test_failed_manual_event_comes_back_with_the_form_open(self):
        response = self.client.post('/dialog-events', data={'csrf_token': self.csrf, 'review_year': 'kein Jahr'})
        location = urlsplit(response.location)
        self.assertEqual((location.path, location.fragment), ('/dialoge', 'manual-event'))
        self.assertEqual(parse_qs(location.query)['erfassen'], ['yes'])
        page = self.client.get(response.location).text
        self.assertIn('<details class="fold" id="manual-event" open>', page)
        self.assertEqual(messages(page), ['error'])


class SelectionMessageTest(unittest.TestCase):
    setUp = part_actions.PartActionsTest.setUp
    tearDown = part_actions.PartActionsTest.tearDown
    filters = part_actions.PartActionsTest.filters
    assign = part_actions.PartActionsTest.assign

    def test_each_selection_click_ends_with_a_message(self):
        path = '/arbeit/dialogteile/auswahl'
        response = self.client.post(path, data={**self.filters(), 'csrf_token': self.csrf, 'mode': 'all'})
        page = self.client.get(response.location).text
        self.assertEqual(messages(page), ['success'])
        self.assertIn('Alle 2 gefilterten Rückblicke und Ausblicke ausgewählt.', page)
        key = parse_qs(urlsplit(response.location).query)['selection'][0]
        revision = re.search(r'name="revision" value="(\d+)"', page)[1]
        response = self.client.post(path, data={**self.filters(), 'csrf_token': self.csrf, 'mode': 'clear', 'selection': key, 'revision': revision})
        self.assertIn('Gesamte Auswahl aufgehoben.', self.client.get(response.location).text)

    def test_overview_has_one_filter_line_and_folds_further_filters(self):
        page = self.client.get('/arbeit/dialogteile').text
        self.assertIn('<details class="more-info parts-filter__more">', page)
        self.assertIn('<details class="more-info parts-filter__more" open>',
                      self.client.get('/arbeit/dialogteile', query_string={'due': 'overdue'}).text)


if __name__ == '__main__':
    unittest.main()
