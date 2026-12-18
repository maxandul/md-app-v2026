"""Page rules for dispatch, reminders and prior-year goals (docs/SEITENREGELN.md).

What is open stands in «Zu tun»; what is done is folded with a count and stays
reachable; every POST answers with a message. Invented data only; Outlook is a
stand-in that records the calls.
"""
import re
import unittest

from tests import test_word_packages as word_fixtures
from tests.test_dispatch_runs import RunFixture
from tests import test_goal_workflow as goal_fixtures
from tests.test_reminder_batches import BatchFixture
from tests.test_word_dispatch import FakeOutlook
from webapp.services.person_corrections import act, person, prepare


def folded(html, anchor):
    """The fold with this anchor is present and closed."""
    match = re.search(r'<details class="fold" id="%s"( open)?>' % anchor, html)
    return bool(match) and not match.group(1)


class DispatchPageTest(RunFixture):
    def test_ready_stands_in_todo_and_sent_is_folded_with_a_count(self):
        html = self.page()
        self.assertIn('id="zu-tun"', html)
        self.assertIn('Bereit: 3 Führungskräfte, 15 Unterlagen', html)
        self.assertIn('data-busy=', html)
        self.assertNotIn('id="versandt"', html)
        self.assertNotIn('Nichts zu tun.', html)
        self.begin('send')
        html = self.page()
        self.assertIn('Nichts zu tun.', html)
        self.assertIn('Bereits versandt: 3 Mails', html)
        self.assertTrue(folded(html, 'versandt'))
        self.assertIn('Rufname6 Nachname6', html.split('id="versandt"')[1])


class ReminderPageTest(BatchFixture, unittest.TestCase):
    def test_no_stack_word_and_reminded_are_folded(self):
        html = self.reminder_page()
        self.assertNotIn('Stapel', html)
        self.assertIn('Erinnerungen an 3 Führungskräfte, 15 Unterlagen', html)
        self.assertNotIn('id="erinnert"', html)
        result = self.begin('send')
        self.assertNotIn('Stapel', result)
        html = self.reminder_page()
        self.assertNotIn('Stapel', html)
        self.assertIn('Nichts zu tun.', html)
        self.assertIn('Bereits erinnert: 3 Mails', html)
        self.assertTrue(folded(html, 'erinnert'))


class PersonCorrectionPageTest(unittest.TestCase):
    setUp = word_fixtures.WordPackagesTest.setUp
    tearDown = word_fixtures.WordPackagesTest.tearDown

    def prepare(self, kinds):
        return prepare(self.db, case=person(self.db, self.case_id, self.cycle_id), kinds=kinds,
                       template_paths=self.paths, output_dir=self.root / 'corrections')

    def test_done_items_folded_and_each_action_answers(self):
        one = self.prepare(['review'])
        two = self.prepare(['outlook'])
        act(self.db, correction_id=one, action='draft', template_paths=self.paths, sender_email='hr@example.invalid',
            subject='Korrektur', body='Hallo', adapter=FakeOutlook())
        client = self.app.test_client()
        response = client.post(f'/word-corrections/{one}/action', data={'action': 'sent_confirmed', 'checked': 'yes'},
                               follow_redirects=True)
        html = response.get_data(as_text=True)
        self.assertIn('Versand dieser Unterlagen bestätigt.', html)
        self.assertIn('Erledigte Unterlagen: 1', html)
        self.assertTrue(folded(html, 'erledigt'))
        todo, done = html.split('id="erledigt"')
        self.assertIn(f'id="correction-{two}"', todo)
        self.assertIn(f'id="correction-{one}"', done)
        # The file pages stay reachable from the folded entry.
        self.assertIn(f'/word-corrections/{one}/download', done)


class GoalDispatchPageTest(unittest.TestCase):
    setUp = goal_fixtures.GoalWorkflowTest.setUp
    tearDown = goal_fixtures.GoalWorkflowTest.tearDown
    stage = goal_fixtures.GoalWorkflowTest.stage
    confirm = goal_fixtures.GoalWorkflowTest.confirm
    generate = goal_fixtures.GoalWorkflowTest.generate
    ready = goal_fixtures.GoalWorkflowTest.ready
    act = goal_fixtures.GoalWorkflowTest.act

    def test_open_dispatch_listed_then_nothing_to_do_after_confirmation(self):
        _, _, _, group = self.ready()
        html = self.client.get('/arbeit/ziele/versand').get_data(as_text=True)
        self.assertIn('<strong>1 Versand an eine Führungskraft</strong>', html)
        self.assertNotIn('Nichts zu tun.', html)
        self.act(group, adapter=FakeOutlook())
        response = self.client.post(f'/arbeit/ziele/versand/{group}', data={
            'csrf_token': self.csrf, 'action': 'sent_confirmed', 'checked': 'yes',
            'reason': 'In Outlook als gesendet gesehen'}, follow_redirects=True)
        self.assertIn('Versand bestätigt.', response.get_data(as_text=True))
        html = self.client.get('/arbeit/ziele/versand').get_data(as_text=True)
        self.assertIn('Nichts zu tun.', html)
        self.assertIn('Kein Versand der Vorjahresziele ist offen.', html)
        everything = self.client.get('/arbeit/ziele/versand?state=all').get_data(as_text=True)
        self.assertIn('Versand bestätigt', everything)

    def test_goal_pages_use_the_new_words(self):
        self.ready()
        for url in ('/arbeit/ziele', '/arbeit/ziele/versand', '/arbeit/ziele/versand?state=all'):
            html = self.client.get(url).get_data(as_text=True)
            for old in ('Ausgangsausgabe', 'Versandgruppe', 'Stapel'):
                self.assertNotIn(old, html, url)


if __name__ == '__main__':
    unittest.main()
