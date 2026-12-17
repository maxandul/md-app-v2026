"""«Ereignisse» shows what needs a decision; the deadlines of a whole cycle are on the cycle page.

Synthetic data only (invented names, ``example.invalid``); no Outlook and no mail is used.
"""
import re
import unittest
from urllib.parse import parse_qs, urlsplit

from tests import test_goal_workflow as fixtures
from tests.test_navigation import anchors
from webapp.services.dialog_events import create_manual_event, set_leading_sap_event


class EventsPageTest(unittest.TestCase):
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def page(self, path, **query):
        response = self.client.get(path, query_string=query or None)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def step(self, number):
        html = self.page('/durchlauf', cycle_id=self.cycle_id)
        body = html.split(f'<section class="content-card" data-step="{number}">', 1)[1]
        return body[:body.index('</section>')]

    def events(self, html):
        """Person numbers of the rows of the list, in order."""
        return re.findall(r'<span class="muted">PN (\d+) · Ans\.', html)

    def orphan(self):
        """An event of former data without a cycle (a new manual event always gets one): it waits for a cycle."""
        event = create_manual_event(self.db, employee_pn='111113', assignment_number='1', manager_pn='111116',
                                    event_type='interim', required_scope='review_only', review_year=2025,
                                    period_start='2025-03-01', period_end='2025-08-31', reason='Synthetischer Testfall')
        with self.db:
            self.db.execute('UPDATE dialog_events SET cycle_id=NULL,legacy_case_id=NULL WHERE event_id=?', (event,))
        return self.db.execute('SELECT id FROM dialog_events WHERE event_id=?', (event,)).fetchone()[0]

    # -- deadlines on the cycle page --------------------------------------

    def test_cycle_page_changes_each_deadline_of_the_cycle_and_logs_it(self):
        step = self.step(2)
        fristen = step[step.index('<details id="fristen">'):]
        self.assertIn('<summary>Fristen ändern</summary>', fristen)
        self.assertEqual(fristen.count(f'action="/cycles/{self.cycle_id}/deadlines"'), 2)
        self.assertIn('name="new_due_date" type="date" value="2026-01-31"', fristen)
        self.assertIn('name="new_due_date" type="date" value="2026-02-28"', fristen)
        self.assertIn('Begründung (freiwillig)', fristen)
        open_reviews = self.db.execute("""SELECT COUNT(*) FROM document_obligations o JOIN dialog_events de ON de.id=o.dialog_event_id
            WHERE de.cycle_id=? AND o.document_kind='review' AND o.required=1 AND o.status NOT IN ('complete','waived')""",
                                       (self.cycle_id,)).fetchone()[0]
        here = f'/durchlauf?cycle_id={self.cycle_id}'
        # The reason may stay empty; the change is logged with the old deadline.
        response = self.client.post(f'/cycles/{self.cycle_id}/deadlines', headers={'Referer': here}, data={
            'csrf_token': self.csrf, 'document_kind': 'review', 'new_due_date': '2026-02-15', 'reason': ''})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith(here))
        changes = self.db.execute("SELECT scope,document_kind,old_due_date,new_due_date,reason FROM deadline_changes").fetchall()
        self.assertEqual(len(changes), open_reviews)
        self.assertEqual({tuple(row) for row in changes}, {('cycle', 'review', '2026-01-31', '2026-02-15', '')})
        cycle = self.db.execute('SELECT review_due_date,outlook_due_date FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()
        self.assertEqual(tuple(cycle), ('2026-02-15', '2026-02-28'))
        audit = self.db.execute("SELECT object_id FROM audit_log WHERE action='deadlines_extended'").fetchall()
        self.assertEqual([row[0] for row in audit], [str(self.cycle_id)])
        # Without a calling page the answer is the section on the cycle page.
        response = self.client.post(f'/cycles/{self.cycle_id}/deadlines', data={
            'csrf_token': self.csrf, 'document_kind': 'outlook', 'new_due_date': '2026-03-15', 'reason': 'Ferienzeit'})
        location = urlsplit(response.location)
        self.assertEqual((location.path, parse_qs(location.query), location.fragment),
                         ('/durchlauf', {'cycle_id': [str(self.cycle_id)]}, 'fristen'))
        self.assertEqual(self.db.execute("SELECT DISTINCT reason FROM deadline_changes WHERE document_kind='outlook'").fetchall()[0][0],
                         'Ferienzeit')
        step = self.step(2)
        self.assertIn('Frist Rückblick 15.02.2026, Ausblick 15.03.2026', step)

    # -- the page «Ereignisse» ----------------------------------------------

    def test_event_page_shows_only_decisions_unless_all_is_chosen(self):
        orphan = self.orphan()
        html = self.page('/dialoge')
        self.assertIn('<h1>Ereignisse</h1>', html)
        self.assertIn('<h2 id="events-title">Zu entscheiden</h2>', html)
        # Without a cycle: assign it; several reviews of one employment and year without a choice: choose for SAP.
        self.assertIn(f'action="/dialog-events/{orphan}/attach"', html)
        decided = sorted(set(self.events(html)))
        self.assertEqual(decided, ['111111', '111112', '111113'])
        self.assertEqual(html.count('Diesen Rückblick für SAP auswählen'), 4)
        # 111113 has one review in the cycle, already chosen for SAP: no decision.
        cycle_rows = self.events(self.page('/dialoge', cycle_id=self.cycle_id))
        self.assertNotIn('111114', cycle_rows)
        everything = self.events(self.page('/dialoge', show='all'))
        self.assertGreater(len(everything), len(self.events(html)))
        self.assertIn('111114', everything)
        # Once one review is chosen, the person needs no decision any more.
        first = self.db.execute("""SELECT de.id FROM dialog_events de JOIN employment_assignments ea ON ea.id=de.employment_id
            WHERE ea.person_number='111111' ORDER BY de.id LIMIT 1""").fetchone()[0]
        set_leading_sap_event(self.db, first)
        self.assertNotIn('111111', self.events(self.page('/dialoge')))
        self.assertIn('111111', self.events(self.page('/dialoge', show='all')))
        # A search shows every event of the person, decided or not.
        self.assertIn('111111', self.events(self.page('/dialoge', q='111111')))
        # Only events without a cycle; without a cycle of its year, the page says to open one first.
        self.assertEqual(self.events(self.page('/dialoge', unassigned='yes')), ['111113'])
        with self.db:
            self.db.execute('UPDATE dialog_events SET review_year=2024 WHERE id=?', (orphan,))
        html = self.page('/dialoge', unassigned='yes')
        self.assertNotIn(f'action="/dialog-events/{orphan}/attach"', html)
        self.assertIn('href="/durchlauf?new=yes&amp;year=2024">Zuerst Durchlauf 2024 anlegen</a>', html)

    def test_single_review_without_a_choice_for_sap_needs_a_decision(self):
        """The SAP file holds such a review back, so it is not hidden behind «Alle»."""
        with self.db:
            # 111115 has one review in the cycle; without a choice it waits for HR.
            self.db.execute("""UPDATE dialog_events SET sap_leading=0 WHERE employment_id IN
                (SELECT id FROM employment_assignments WHERE person_number='111115')""")
        self.assertIn('111115', self.events(self.page('/dialoge')))
        event = self.db.execute("""SELECT de.id FROM dialog_events de JOIN employment_assignments ea ON ea.id=de.employment_id
            WHERE ea.person_number='111115'""").fetchone()[0]
        set_leading_sap_event(self.db, event)
        self.assertNotIn('111115', self.events(self.page('/dialoge')))
        # A probation review never goes to SAP: no decision, also without any choice.
        with self.db:
            self.db.execute("UPDATE dialog_events SET sap_leading=0,event_type='probation_review',required_scope='review_only' WHERE id=?", (event,))
        self.assertNotIn('111115', self.events(self.page('/dialoge')))

    def test_event_page_offers_neither_opening_a_cycle_nor_its_deadlines(self):
        html = self.page('/dialoge', cycle_id=self.cycle_id, show='all')
        for removed in ('Durchlauf eröffnen', 'name="sap_import_id"', 'action="/cycles"', '/deadlines',
                        'Friststeuerung', 'Durchläufe</h2>', 'processes-title', '/arbeit/erinnern'):
            self.assertNotIn(removed, html)
        self.assertNotIn('main.add_cycle', self.app.view_functions)
        self.assertIn(self.client.post('/cycles', data={'csrf_token': self.csrf, 'review_year': 2026}).status_code, (404, 405))
        # Capturing an event stays; it opens when asked for.
        self.assertRegex(html, r'<details class="legacy-box" id="manual-event">')
        self.assertRegex(self.page('/dialoge', erfassen='yes'), r'<details class="legacy-box" id="manual-event" open>')

    def test_links_to_the_event_page_lead_to_the_right_place(self):
        self.orphan()
        step = dict((text, href) for text, href in anchors(self.step(2)))
        self.assertEqual(urlsplit(step['Ereignisse']).path, '/dialoge')
        capture = urlsplit(step['Unterjähriges Gespräch erfassen'])
        self.assertEqual((capture.path, capture.fragment), ('/dialoge', 'manual-event'))
        self.assertIn(' open>', self.page(capture.path + '?' + capture.query))
        # The deadlines and the opening of a cycle are no longer reached through the event page.
        pages = ['/start', '/arbeit', '/durchlauf', f'/durchlauf?cycle_id={self.cycle_id}', '/arbeit/dialogteile',
                 '/arbeit/dialogteile?state=all', '/arbeit/uebergaben', '/mitarbeitende/111111', '/mitarbeitende/111113',
                 f'/abschluss-export/{self.cycle_id}/abschluss', f'/abschluss-export/{self.cycle_id}/sap', '/hilfe']
        found = []
        for path in pages:
            for text, href in anchors(self.page(path)):
                if urlsplit(href).path == '/dialoge':
                    found.append((path, text, href))
                    self.assertNotRegex(text, 'Frist|eröffnen|Durchläufe|Erinnerung', (path, text))
        self.assertTrue(found)
        for path, text, href in found:
            with self.subTest(page=path, link=text):
                target = urlsplit(href)
                html = self.page(target.path + ('?' + target.query if target.query else ''))
                self.assertIn('<h1>Ereignisse</h1>', html)
                if target.fragment:
                    self.assertIn(f'id="{target.fragment}"', html)
        # The page of the handoffs leads to the cycle, the help names where the deadline of a cycle is changed.
        handoffs = dict(anchors(self.page('/arbeit/uebergaben')))
        self.assertEqual(urlsplit(handoffs['Durchlauf']).path, '/durchlauf')
        self.assertIn('Durchlauf → «Fristen ändern»', self.page('/hilfe'))


if __name__ == '__main__':
    unittest.main()
