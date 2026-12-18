"""Main menu by task, the cycle page with five steps and the search in the header; synthetic data only."""
from pathlib import Path
import re
import unittest
from urllib.parse import parse_qs, urlsplit

from flask import url_for

from tests import test_goal_workflow as fixtures
from tests.test_dispatch_followup import AdditionFixture
from tests.test_reminder_batches import send_everything
from webapp import navigation
from webapp.services import today

ROOT = Path(__file__).resolve().parents[1] / 'webapp'
MENU = ['Heute', 'Durchlauf', 'Eingänge', 'Personen', 'Auswertung und Export']


def anchors(html):
    """``(visible text, href)`` of every link of a page."""
    found = []
    for attributes, inner in re.findall(r'<a\b([^>]*)>(.*?)</a>', html, re.S):
        href = re.search(r'href="([^"]*)"', attributes)
        if href:
            found.append((' '.join(re.sub(r'<[^>]+>', ' ', inner).split()), href.group(1).replace('&amp;', '&')))
    return found


class NavigationTest(unittest.TestCase):
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def page(self, path, **query):
        response = self.client.get(path, query_string=query or None)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def menu(self, html):
        nav = html[html.index('<nav class="workspace-nav"'):]
        return anchors(nav[:nav.index('</nav>')])

    def login(self, role):
        with self.db:
            user = self.db.execute('''INSERT INTO app_users(email,password_hash,role,created_at,updated_at)
                VALUES (?,'x',?,'2026-01-01','2026-01-01')''', (role + '@example.invalid', role)).lastrowid
        self.app.config['AUTH_DISABLED'] = False
        with self.client.session_transaction() as session:
            session.update(user_id=user, session_version=1)

    def steps(self, html):
        """Text and links of the five steps, by number."""
        parts = re.split(r'<section class="content-card" data-step="(\d)">', html)[1:]
        return {int(number): body[:body.index('</section>')] for number, body in zip(parts[::2], parts[1::2])}

    # -- menu ------------------------------------------------------------

    def test_menu_has_five_areas_help_and_setup(self):
        html = self.page('/start')
        self.assertEqual([text for text, _ in self.menu(html)], MENU + ['Hilfe', 'Einrichtung'])
        self.assertNotIn('In diesem Bereich', html)
        self.assertIn('href="/einrichtung"', html)
        self.login('hr_admin')
        html = self.page('/start')
        self.assertEqual([text for text, _ in self.menu(html)], MENU + ['Hilfe', 'Einrichtung'])
        self.assertIn('<a href="/auth/password-change">Passwort ändern</a>', html)
        self.assertEqual(self.client.get('/auth/password-change').status_code, 200)
        self.login('system_admin')
        self.assertEqual([text for text, _ in self.menu(self.page('/start'))], MENU + ['Hilfe', 'Einrichtung', 'Administration'])

    def test_changing_the_password_of_ones_own_accord_asks_for_the_current_one(self):
        from webapp.auth import hash_password, verify_password
        self.login('hr_admin')
        with self.db:
            self.db.execute('UPDATE app_users SET password_hash=?', (hash_password('bisher-geheim-123'),))
        stored = lambda: self.db.execute('SELECT password_hash FROM app_users').fetchone()[0]
        html = self.page('/auth/password-change')
        self.assertIn('<h1>Passwort ändern</h1>', html)
        self.assertIn('name="current"', html)
        new = dict(password='neu-und-lang-genug-1', confirmation='neu-und-lang-genug-1')
        for current in ('', 'falsch-falsch-falsch'):
            response = self.client.post('/auth/password-change', data=dict(new, current=current))
            self.assertIn('Das bisherige Passwort stimmt nicht.', response.get_data(as_text=True))
            self.assertTrue(verify_password('bisher-geheim-123', stored()))
        response = self.client.post('/auth/password-change', data=dict(new, current='bisher-geheim-123'))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(verify_password('neu-und-lang-genug-1', stored()))
        # A temporary password was just typed at sign-in: no second question.
        with self.db:
            self.db.execute('UPDATE app_users SET password_temporary=1')
        html = self.client.get('/auth/password-change').get_data(as_text=True)
        self.assertIn('Temporäres Passwort ersetzen', html)
        self.assertNotIn('name="current"', html)
        self.assertEqual(self.client.post('/auth/password-change', data=new).status_code, 302)
        self.assertEqual(self.db.execute('SELECT password_temporary FROM app_users').fetchone()[0], 0)

    def test_every_active_nav_of_the_code_has_its_area(self):
        used = set()
        for path in list(ROOT.rglob('*.py')) + list(ROOT.rglob('*.html')):
            for line in path.read_text(encoding='utf-8').splitlines():
                if 'active_nav' in line:
                    used.update(re.findall(r"active_nav\s*=\s*['\"](\w+)['\"]", line))
                    used.update(re.findall(r"active_nav=['\"]\w+['\"] if [^,]* else ['\"](\w+)['\"]", line))
        self.assertGreater(len(used), 15)
        self.assertEqual(sorted(used - set(navigation.NAV_AREAS)), [])
        expected = {
            'start': 'start', 'work': 'start',
            'dispatch': 'cycle', 'parts': 'cycle', 'dialogs': 'cycle', 'master_data': 'cycle', 'goal_work': 'cycle',
            'year_end': 'cycle', 'cycle': 'cycle', 'overview': 'cycle',
            'people': 'people',
            'returns': 'inbox', 'feedback': 'inbox',
            'data': 'data', 'analytics': 'data', 'sap_export': 'data', 'handoffs': 'data', 'clarifications': 'data',
            'help': None, 'administration': None,
        }
        self.assertEqual({key: navigation.area(key) for key in used}, {key: expected[key] for key in used})
        self.assertIsNone(navigation.area(None))
        self.assertIsNone(navigation.area('unbekannt'))
        # Pages of each area mark their menu item.
        for path, label in ((f'/arbeit/versandetappen/{self.cycle_id}', 'Durchlauf'), ('/arbeit/erinnern', 'Durchlauf'),
                            ('/stammdaten/abgleich', 'Durchlauf'),
                            ('/arbeit/dialogteile', 'Durchlauf'), ('/durchlauf', 'Durchlauf'),
                            ('/mitarbeitende?role=manager', 'Personen'), ('/mitarbeitende/111116', 'Personen'),
                            (f'/arbeit/jahresabschluss/{self.cycle_id}/feedback', 'Durchlauf'),
                            # Closing is the last step of the cycle; the file for SAP is an export.
                            (f'/abschluss-export/{self.cycle_id}/abschluss', 'Durchlauf'),
                            (f'/abschluss-export/{self.cycle_id}/sap', 'Auswertung und Export'),
                            ('/hr-klaerungen', 'Auswertung und Export'), ('/arbeit', 'Heute'), ('/hilfe', None)):
            with self.subTest(path=path):
                active = re.findall(r'<a href="[^"]*" class="is-active" aria-current="[^"]*">([^<]*)</a>', self.page(path))
                self.assertEqual(active, [label] if label else [])

    # -- cycle page ------------------------------------------------------

    def test_cycle_page_without_cycle_has_five_steps_with_state_and_action(self):
        steps = self.steps(self.page('/durchlauf', new='yes'))
        self.assertEqual(sorted(steps), [1, 2, 3, 4, 5])
        for number, title in ((1, 'Stammdaten'), (2, 'Gespräche planen'), (3, 'Versenden'), (4, 'Rückläufe'),
                              (5, 'SAP und Abschluss')):
            with self.subTest(step=number):
                body = steps[number]
                self.assertIn(f'<h2>{number}. {title}</h2>', body)
                self.assertRegex(body, r'<h2>[^<]*</h2>\s*<p>.+</p>')
                self.assertEqual(len(re.findall(r'class="button[" ]', body)), 1)
        self.assertIn('Durchlauf eröffnen</button>', steps[2])
        self.assertIn('href="/arbeit/versandetappen"', steps[3])
        self.assertIn('href="/sap-export"', steps[5])

    def test_cycle_page_before_and_after_the_dispatch(self):
        steps = self.steps(self.page('/durchlauf', cycle_id=self.cycle_id))
        self.assertIn('9 Gespräche · 15 Rückblicke und Ausblicke, davon 15 offen', steps[2])
        self.assertIn('<strong>Versand: 3 Führungskräfte, 15 Unterlagen bereit</strong>', steps[3])
        self.assertIn(f'href="/arbeit/versandetappen/{self.cycle_id}">Versand</a>', steps[3])
        self.assertIn('wir warten auf 0 Rückblicke und Ausblicke', steps[4])
        self.assertIn(f'href="/abschluss-export/{self.cycle_id}/sap">SAP-Datei</a>', steps[5])
        for number in range(1, 6):
            self.assertEqual(len(re.findall(r'class="button[" ]', steps[number])), 1)
        send_everything(self.db, self.cycle_id)
        steps = self.steps(self.page('/durchlauf', cycle_id=self.cycle_id))
        self.assertIn('Nichts bereit · versendet an 3 Führungskräfte', steps[3])
        # The numbers of «Heute»: waiting for 15, three managers to remind.
        shown = {item['key']: item['count'] for block in today.overview(self.db)['blocks'] for item in block['lines']}
        self.assertEqual((shown['parts'], shown[f'reminders:{self.cycle_id}']), (15, 3))
        self.assertIn('wir warten auf 15 Rückblicke und Ausblicke', steps[4])
        self.assertIn('>Führungskräfte erinnern</a> (3)', steps[4])
        html = self.page('/durchlauf', cycle_id=self.cycle_id)
        for removed in ('keine inhaltliche Prüfung', 'Laufenden Durchlauf bearbeiten', 'Gesprächsteil'):
            self.assertNotIn(removed, html)
        self.assertNotIn('ß', (ROOT / 'templates' / 'hr' / 'cycle_plan.html').read_text(encoding='utf-8'))

    # -- «Heute» -----------------------------------------------------------

    def test_today_lines_only_when_something_is_to_do(self):
        def lines():
            return {item['key']: item for block in today.overview(self.db)['blocks'] for item in block['lines']}
        self.assertNotIn('goal_dispatches', lines())
        self.assertNotIn('open:Ziele', lines())
        html = self.page('/start')
        self.assertNotIn('aktualisierten Rückblicken', html)
        self.assertNotIn('Vorjahreszielen', html)
        with self.db:
            self.db.execute('''INSERT INTO hr_goal_dispatches(manager_pn,recipient_email,subject,body_text,status,created_at,updated_at)
                VALUES ('111116','fk@example.invalid','Test','Test','prepared','2026-12-01','2026-12-01')''')
        source = fixtures.GoalWorkflowTest.stage(self)
        item = lines()['goal_dispatches']
        self.assertEqual((item['count'], item['text'], item['endpoint']),
                         (1, 'Mail mit aktualisierten Rückblicken versenden', 'goal_work.dispatches'))
        self.assertEqual(lines()['open:Ziele']['text'], 'Ausblick mit Vorjahreszielen bearbeiten')
        html = self.page('/start')
        self.assertIn('href="/arbeit/ziele/versand"><strong>1</strong> Mail mit aktualisierten Rückblicken versenden', html)
        self.assertIn('<strong>1</strong> Ausblick mit Vorjahreszielen bearbeiten', html)
        self.assertIn('<strong>1 Versand an eine Führungskraft</strong>', self.page('/arbeit/ziele/versand'))
        with self.db:
            self.db.execute("UPDATE hr_goal_dispatches SET status='sent_confirmed'")
        self.assertNotIn('goal_dispatches', lines())
        self.assertTrue(source)

    # -- search ----------------------------------------------------------

    def test_search_one_hit_opens_the_person_several_show_the_list(self):
        with self.assertNoLogs(level='DEBUG'):
            for query in ('Nachname3', 'nachname3 rufname3', 'Rufname3 Nachname3', 'ufname3', '111113', 'NACHNAME3'):
                with self.subTest(query=query):
                    response = self.client.get('/suche', query_string={'q': query})
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(urlsplit(response.location).path, '/mitarbeitende/111113')
            # A manager is a person too.
            self.assertEqual(urlsplit(self.client.get('/suche?q=111116').location).path, '/mitarbeitende/111116')
            several = self.page('/suche', q='Rufname')
            self.assertIn('8 Treffer', several)
            self.assertIn('value="Rufname"', several)
            self.assertIn('8 Treffer', self.page('/suche', q='1111'))
            self.assertIn('Keine Person gefunden.', self.page('/suche', q='11113'))  # the start of the number only
            none = self.page('/suche', q='Niemand')
            self.assertIn('0 Treffer', none)
            self.assertIn('Keine Person gefunden.', none)
            self.assertIn('0 Treffer', self.page('/suche', q='%'))
        self.assertEqual(urlsplit(self.client.get('/suche?q=+').location).path, '/mitarbeitende')
        html = self.page('/start')
        self.assertIn('<label for="person-search">Person suchen</label>', html)
        self.assertIn('placeholder="Name oder Personalnummer"', html)
        self.assertIn('action="/suche" method="get"', html)
        self.app.config['AUTH_DISABLED'] = False
        response = self.client.get('/suche?q=Nachname3')
        self.assertEqual(urlsplit(response.location).path, '/auth/login')
        self.assertNotIn('person-search', self.client.get('/auth/login').get_data(as_text=True))

    def test_one_list_of_people_with_the_filter_managers_only(self):
        def names(html):
            return re.findall(r'<a href="/mitarbeitende/(\d+)\?back=[^"#]*">', html)
        everyone = self.page('/mitarbeitende', state='all')
        self.assertNotIn('Alle Personen</a> |', everyone)
        self.assertIn('name="role" value="manager"', everyone)
        self.assertIn('<th>Team</th>', everyone)
        managers = self.page('/mitarbeitende', state='all', role='manager')
        self.assertIn('name="role" value="manager" checked', managers)
        self.assertEqual(sorted(names(managers)), ['111116', '111117', '111118'])
        self.assertLess(len(names(managers)), len(names(everyone)))
        # The team column counts the open parts of the team; empty for people without a team.
        self.assertRegex(managers, r'href="/mitarbeitende/111116\?back=[^"#]*#team">5 offen</a>')
        row = everyone[everyone.index('href="/mitarbeitende/111113?'):]
        self.assertRegex(row[:row.index('</tr>')], r'<td>2</td>\s*<td></td>$')
        # The search in the header uses the same list.
        self.assertEqual(names(self.page('/suche', q='Rufname', role='manager')), names(managers))

    def test_former_manager_pages_lead_to_the_list_and_the_file(self):
        response = self.client.get('/fuehrungskraefte', query_string={'q': 'Nachname', 'state': 'all', 'page': '2', 'other': 'x'})
        self.assertEqual(response.status_code, 302)
        location = urlsplit(response.location)
        self.assertEqual(location.path, '/mitarbeitende')
        self.assertEqual(parse_qs(location.query), {'role': ['manager'], 'q': ['Nachname'], 'state': ['all'], 'page': ['2']})
        response = self.client.get('/fuehrungskraefte/111116', query_string={'back': '/arbeit/feedback?page=2'})
        location = urlsplit(response.location)
        self.assertEqual((response.status_code, location.path, location.fragment), (302, '/mitarbeitende/111116', 'team'))
        self.assertEqual(parse_qs(location.query), {'back': ['/arbeit/feedback?page=2']})
        self.assertEqual(urlsplit(self.client.get('/fuehrungskraefte/111116').location).query, '')
        for path in (ROOT / 'templates').rglob('*.html'):
            self.assertNotIn("'hr.manager'", path.read_text(encoding='utf-8'), path.name)

    # -- reachability ----------------------------------------------------

    def test_former_menu_items_are_at_most_two_clicks_from_the_menu(self):
        menu_pages = [href for _, href in self.menu(self.page('/start'))][:5]
        reachable = {urlsplit(href).path for href in menu_pages}
        for href in menu_pages:
            reachable |= {urlsplit(link).path for _, link in anchors(self.page(href))}
        # «Führungskräfte» is the filter of the list of people (``hr.managers`` leads there).
        former = ('hr.work', 'goal_work.index', 'hr.cycle_plan', 'parts.index', 'hr.people', 'main.dialogs',
                  'main.returns_overview', 'year_end.feedback', 'dispatch_stages.entry', 'goal_work.dispatches', 'main.dispatch',
                  'sap_work.index', 'main.sap_exports', 'hr.handoffs', 'main.analytics', 'reminder_batches.index',
                  'main.hr_clarifications', 'export_work.close', 'main.setup_guide', 'main.help_page')
        with self.app.test_request_context():
            targets = {endpoint: url_for(endpoint, cycle_id=self.cycle_id) if endpoint == 'export_work.close' else url_for(endpoint)
                       for endpoint in former}
        for endpoint, path in targets.items():
            with self.subTest(endpoint=endpoint):
                # «Versand» of the current cycle is the page the entry leads to.
                self.assertTrue(path in reachable or any(p.startswith(path + '/') for p in reachable), path)
        # The data page links what moved there and nothing of the cycle.
        data = [text for text, _ in anchors(self.page('/daten'))]
        for label in ('SAP-Datei erstellen', 'Feedbacks', 'Ablage im Personaldossier', 'Auswertungen', 'HR-Klärungen'):
            self.assertIn(label, data)
        self.assertNotIn('/stammdaten/abgleich', self.page('/daten').split('<main', 1)[1])


if __name__ == '__main__':
    unittest.main()


class CyclePageVolumeTest(AdditionFixture, unittest.TestCase):
    """2'500 people (5'000 documents) after the first dispatch: the cycle page is not slower than «Heute»."""
    PEOPLE = 2500

    def test_volume(self):
        import time
        from tests.test_sap_rules import sap_row, workbook
        from webapp.services import cycles, sap_staging as sap
        managers = [str(720000 + index) for index in range(100)]
        rows = [sap_row(pn, managers[0] if pn != managers[0] else managers[1]) for pn in managers]
        rows += [sap_row(str(730000 + index), managers[index % 100]) for index in range(self.PEOPLE - 100)]
        path = self.root / 'volume-1.xlsx'
        path.write_bytes(workbook(rows))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        self.cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        self.db.commit()
        self.dispatch(self.cycle_id)
        seconds = {}
        for path in ('/start', f'/durchlauf?cycle_id={self.cycle_id}') * 2:  # the second round counts
            started = time.perf_counter()
            self.assertEqual(self.client.get(path).status_code, 200)
            seconds[path] = time.perf_counter() - started
        start, cycle = seconds.values()
        print(f'\nCycle page {self.PEOPLE} people: «Heute» {start:.2f}s, «Durchlauf» {cycle:.2f}s')
        self.assertLess(cycle, start * 1.5 + 1)
        self.people_and_files(managers[0], start)

    def people_and_files(self, manager, start):
        """The list of people and the file of a manager responsible for 246 parts stay as fast as «Heute»."""
        import time
        from webapp.services import hr_views
        team = hr_views.team(self.db, manager)
        self.assertGreaterEqual(team['total'], 150)
        statements = []
        self.db.set_trace_callback(statements.append)
        listed = hr_views.people(self.db, state='all', page_number=20, page_size=100)
        self.db.set_trace_callback(None)
        self.assertEqual((listed['total'], len(listed['rows'])), (self.PEOPLE, 100))
        self.assertLessEqual(len([s for s in statements if s.lstrip().upper().startswith(('SELECT', 'WITH'))]), 4)  # never per row
        seconds = {}
        pages = ('/mitarbeitende', '/mitarbeitende?state=all&page=50', '/mitarbeitende?role=manager', '/suche?q=7300',
                 f'/mitarbeitende/{manager}', f'/mitarbeitende/{manager}?team_page=5', f'/mitarbeitende/{manager}?verlauf=1')
        for path in pages * 2:  # the second round counts
            started = time.perf_counter()
            response = self.client.get(path)
            seconds[path] = time.perf_counter() - started
            self.assertEqual(response.status_code, 200, path)
            if path.endswith('team_page=5'):
                html = response.get_data(as_text=True)
                team_part = html[html.index('<h2 id="team">'):]
                self.assertIn(f'<p>{team["people"]} Personen · {team["open"]} offene Rückblicke und Ausblicke', team_part)
                self.assertIn(f'Seite 5 von {(team["total"] + 24) // 25}', team_part)
                self.assertIn(f'href="/mitarbeitende/{manager}?team_page=4#team">Zurück</a>', team_part)
                self.assertNotIn('Seite 5', html[:html.index('<h2 id="team">')])  # the own parts page on their own
        print('People list and file (2nd round): ' + ', '.join(f'{path} {value:.2f}s' for path, value in seconds.items()))
        for path, value in seconds.items():
            self.assertLess(value, start + 1, path)
