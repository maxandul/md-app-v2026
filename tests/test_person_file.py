"""The file of a person: reviews and outlooks, team, returns and history; synthetic data only."""
import json
import re
import time
import unittest
from urllib.parse import parse_qs, urlsplit

from tests import test_goal_workflow as fixtures
from tests import test_part_consumers as part_fixtures
from tests import test_return_review as return_fixtures
from tests import test_word_feedback as feedback_fixtures
from tests.test_navigation import anchors
from tests.test_reminder_batches import send_everything
from webapp.services import intake_views, person_history, word_feedback


class PersonFileTest(unittest.TestCase):
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown
    imported = return_fixtures.ReturnReviewTest.imported
    current = return_fixtures.ReturnReviewTest.current
    publish = return_fixtures.ReturnReviewTest.publish
    assign = part_fixtures.PartConsumersTest.assign
    stage = fixtures.GoalWorkflowTest.stage
    confirm = fixtures.GoalWorkflowTest.confirm
    generate = fixtures.GoalWorkflowTest.generate
    ready = fixtures.GoalWorkflowTest.ready
    act = fixtures.GoalWorkflowTest.act

    def page(self, path, **query):
        response = self.client.get(path, query_string=query or None)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    def person(self):
        return self.db.execute('SELECT employee_pn FROM dialog_cases WHERE case_id=?', (self.case_id,)).fetchone()[0]

    def section(self, html, anchor):
        """An open block (``<h2 id>`` up to its end) or a folded part («Weitere Aktionen», «Verlauf und Details»)."""
        marker = f'<h2 id="{anchor}">'
        if marker in html:
            start = html.index(marker)
            return html[start:html.index('</section>', start)]
        start = html.index(f'<details class="fold" id="{anchor}"')
        end = html.find('<details class="fold"', start + 1)
        return html[start:end if end > 0 else html.index('</main>', start)]

    def user(self, email='hr-konto@example.invalid'):
        with self.db:
            return self.db.execute('''INSERT INTO app_users(email,password_hash,role,created_at,updated_at)
                VALUES (?,'x','hr_admin','2026-01-01','2026-01-01')''', (email,)).lastrowid

    # -- sections ----------------------------------------------------------

    def test_person_without_team_shows_head_parts_and_no_team(self):
        send_everything(self.db, self.cycle_id)  # the manager has both parts: nothing left to dispatch
        pn = self.person()
        html = self.page(f'/mitarbeitende/{pn}')
        name = self.db.execute('SELECT first_name||" "||last_name FROM persons WHERE person_number=?', (pn,)).fetchone()[0]
        self.assertIn(f'<h1>{name}</h1>', html)
        top = html[html.index('<section class="page-top">'):html.index('id="zu-tun"')]
        self.assertIn('<span class="state-tag state-tag--done">Aktiv</span>', top)
        self.assertIn(f'<dt>Personalnummer</dt><dd>{pn}</dd>', top)
        self.assertIn('<dt>Vorgesetzt</dt><dd><a href="/mitarbeitende/111116">', top)
        self.assertNotIn('id="team"', html)
        self.assertNotIn('id="eingaenge"', html)
        # Both parts wait for the manager: nothing to do for HR, one line with who is awaited; the state of each part on top.
        self.assertIn('<strong>Nichts zu tun.</strong> <span>Gewartet wird auf Rufname6 Nachname6.</span>', html)
        self.assertRegex(top, r'Rückblick 2025: offen bei Rufname6 Nachname6, (Frist|überfällig seit) \d\d\.\d\d\.\d{4} · '
                              r'Ausblick 2026: offen bei Rufname6 Nachname6')
        self.assertNotIn('class="todo" id="zu-tun"', html)
        parts = self.section(html, 'rueckblicke')
        self.assertIn('<th>Rückblick oder Ausblick</th><th>Zuständig</th><th>Stand</th><th>Aktion</th>', parts)
        self.assertEqual(parts.count('>Öffnen</a>'), 2)
        self.assertNotIn('>Dokumente</a>', parts)  # nothing has come in yet
        self.assertNotIn('erledigte anzeigen', parts)
        self.assertRegex(parts, r'(?s)<strong>Ausblick 2026</strong>.*<strong>Rückblick 2025</strong>')  # newest first
        self.assertRegex(parts, r'<span class="detail-text">\d\d\.\d\d\.\d{4} – \d\d\.\d\d\.\d{4}</span>')
        self.assertNotIn('Unterlagen neu erstellen', parts)  # a rare action, folded
        actions = self.section(html, 'weitere-aktionen')
        self.assertEqual(actions.count('>Unterlagen neu erstellen</a>'), 2)
        self.assertLessEqual(actions.count('<a '), 4)
        for removed in ('Gesprächsteil', 'Formular-OE', 'Gesprächsauftrag', 'ß'):
            self.assertNotIn(removed, html.split('<main', 1)[1])
        history = self.section(html, 'verlauf')
        self.assertNotIn(' open>', history[:history.index('</summary>')])  # folded until asked for
        self.assertIn(f'href="/mitarbeitende/{pn}?verlauf=1#verlauf">Verlauf anzeigen</a>', history)
        self.assertNotIn('· ', ''.join(re.findall(r'<li>[^<]*', history)))  # no history entries yet

    def test_row_links_lead_back_to_the_file(self):
        pn = self.person()
        html = self.page(f'/mitarbeitende/{pn}', state='all', back='/mitarbeitende?q=Nachname')
        self.assertIn('<a class="breadcrumb__back" href="/mitarbeitende?q=Nachname">← Zurück</a>', html)
        links = [href for text, href in anchors(self.section(html, 'rueckblicke') + self.section(html, 'weitere-aktionen'))
                 if text in ('Öffnen', 'Rückblick Probezeit erfassen', 'Zusätzliches Gespräch erfassen',
                             'Probezeit-Unterlagen auf Anfrage', 'Unterlagen neu erstellen')]
        self.assertGreaterEqual(len(links), 4)
        for href in links:
            with self.subTest(href=href):
                self.assertEqual(parse_qs(urlsplit(href).query)['back'], [f'/mitarbeitende/{pn}?state=all'])
        opened = self.page(links[0])
        self.assertIn(f'href="/mitarbeitende/{pn}?state=all"', opened)
        # The manager of a part leads to the manager's file.
        self.assertIn('<a href="/mitarbeitende/111116">', self.section(html, 'rueckblicke'))

    def test_manager_file_has_the_team_with_numbers(self):
        html = self.page('/mitarbeitende/111116')
        team = self.section(html, 'team')
        people = self.db.execute("SELECT COUNT(DISTINCT employee_pn) FROM hr_resolved_obligations WHERE manager_pn='111116'").fetchone()[0]
        self.assertIn(f'<p>{people} Personen · 5 offene Rückblicke und Ausblicke</p>', team)
        self.assertEqual(team.count('>Öffnen</a>'), 5)
        self.assertIn('href="/mitarbeitende/111113">', team)
        # A part opened from the team leads back to the team.
        self.assertIn('back=/mitarbeitende/111116%23team">Öffnen</a>', team)
        self.assertNotIn('>Feedbacks</a>', team)
        item = feedback_fixtures.WordFeedbackTest.stage(self)
        word_feedback.confirm_feedback(self.db, item, cycle_id=self.cycle_id, manager_pn='111116', fields={'keep': 'Mehr Austausch'})
        self.db.commit()
        team = self.section(self.page('/mitarbeitende/111116'), 'team')
        self.assertIn(f'href="/feedback-collections/{self.cycle_id}/111116">Feedbacks</a>', team)
        # A part reassigned to someone else counts for the new manager.
        self.assign('outlook')
        self.assertIn('id="team"', self.page('/mitarbeitende/111114'))
        self.assertIn('4 offene Rückblicke und Ausblicke', self.page('/mitarbeitende/111116'))
        # Links to managers lead to the file at the team.
        self.assertIn('href="/mitarbeitende/111116#team"', self.page(f'/feedback-collections/{self.cycle_id}/111116'))

    def test_returns_are_filtered_by_the_exact_personnel_number(self):
        pn = self.person()
        doc, _ = self.imported()
        prefix = pn[:-1]
        with self.db:
            # A person whose number is the start of the other one.
            for table, key in (('persons', 'person_number'), ('employees', 'pn')):
                row = dict(self.db.execute(f'SELECT * FROM {table} WHERE {key}=?', (pn,)).fetchone())
                row.pop('id', None)
                row.update({key: prefix, 'first_name': 'Kurz', 'last_name': 'Nummer'})
                self.db.execute(f'INSERT INTO {table} ({",".join(row)}) VALUES ({",".join("?" for _ in row)})', list(row.values()))
        self.assertEqual(intake_views.returns(self.db, q=prefix, state='all')['total'], 1)  # the search is a LIKE
        self.assertEqual(intake_views.returns(self.db, person=prefix, state='all')['total'], 0)
        self.assertEqual([r['id'] for r in intake_views.returns(self.db, person=pn, state='all')['rows']], [doc])
        self.assertNotIn('id="eingaenge"', self.page(f'/mitarbeitende/{prefix}'))
        html = self.page(f'/mitarbeitende/{pn}')
        # The open return is the task of the file; the list of returns is folded under «Verlauf und Details».
        todo = html[html.index('class="todo" id="zu-tun"'):html.index('id="rueckblicke"')]
        self.assertIn('Rückblick vom ', todo)
        self.assertIn(f'href="/arbeit/ruecklaeufe/{doc}?back=/mitarbeitende/{pn}">Eingang öffnen</a>', todo)
        details = self.section(html, 'verlauf')
        returns = details[details.index('<h3 id="eingaenge">'):]
        self.assertIn('<th>Datum</th><th>Art</th><th>Stand</th>', returns)
        self.assertRegex(returns, r'<td>\d\d\.\d\d\.\d{4}</td><td>Rückblick</td><td>[^<]+</td>')
        self.assertIn(f'href="/arbeit/ruecklaeufe/{doc}?back=/mitarbeitende/{pn}">Öffnen</a>', returns)

    # -- history -----------------------------------------------------------

    def test_history_only_on_request_with_several_sources(self):
        pn = self.person()
        account = self.user()
        send_everything(self.db, self.cycle_id)
        self.assign('outlook')
        doc, _ = self.imported(rating='A')
        self.publish(doc)
        obligation = self.db.execute("SELECT id,due_date FROM hr_resolved_obligations WHERE case_id=? AND document_kind='review'", (self.case_id,)).fetchone()
        with self.db:
            self.db.execute('''INSERT INTO deadline_changes(cycle_id,obligation_id,manager_pn,scope,document_kind,old_due_date,new_due_date,reason,user_id,created_at)
                VALUES (?,?,'111116','case','review','2026-01-31','2026-02-28','Ferien der Führungskraft',?,'2026-01-20T09:00:00+01:00')''',
                (self.cycle_id, obligation['id'], account))
            self.db.execute('''INSERT INTO case_corrections(case_id,user_id,field_name,old_value,new_value,reason,created_at)
                VALUES (?,?,'dialog_date','','2026-01-15','Am Original abgelesen','2026-01-21T10:00:00+01:00')''', (self.case_id, account))
            self.db.execute('''INSERT INTO hr_goal_events(case_id,action,details_json,user_id,created_at)
                VALUES (?,'kuenftige_art','{"geheim": "Rohwert"}',NULL,'2026-01-22T10:00:00+00:00')''', (self.case_id,))
        before = self.page(f'/mitarbeitende/{pn}')
        self.assertNotIn('Frist für den', before)
        html = self.page(f'/mitarbeitende/{pn}', verlauf=1)
        history = self.section(html, 'verlauf')
        texts = re.findall(r'<li>(\d\d\.\d\d\.\d{4}) · ([^<]*)', history)
        sentences = [text.strip() for _, text in texts]
        manager = self.db.execute("SELECT first_name||' '||last_name FROM employees WHERE pn='111114'").fetchone()[0]
        for expected in (f'Zuständigkeit für den Ausblick 2026 geändert, neu zuständig: {manager}.',
                         'Frist für den Rückblick 2025 von 31.01.2026 auf 28.02.2026 geändert.',
                         'Begründete Korrektur: Gesprächsdatum von «leer» auf «15.01.2026».',
                         'Rückblick 2025: Angaben übernommen.',
                         'Rückblick 2025: Für die Ablage im Personaldossier bereitgestellt.',
                         'Änderung am Gespräch erfasst.'):
            self.assertIn(expected, sentences)
        self.assertTrue(any(s.startswith('Unterlagen für den Rückblick 2025 versendet an ') for s in sentences), sentences)
        self.assertIn('(hr-konto@example.invalid)', history)
        for raw in ('kuenftige_art', 'geheim', 'Rohwert', '{', 'responsibility_changed', 'Ferien der Führungskraft'):
            self.assertNotIn(raw, history)
        stamps = [tuple(reversed(day.split('.'))) for day, _ in texts]
        self.assertEqual(stamps, sorted(stamps, reverse=True))  # newest first
        self.assertNotIn('>Ältere</a>', history)

    def test_history_shows_the_confirmed_delivery_of_an_updated_review(self):
        pn = self.person()
        _, _, _, group = self.ready()
        self.act(group, adapter=fixtures.FakeOutlook())
        sentence = 'Rückblick 2025 mit Vorjahreszielen versendet an '
        self.assertNotIn(sentence, self.page(f'/mitarbeitende/{pn}', verlauf=1))  # a draft in Outlook is not sent
        self.act(group, action='sent_confirmed')
        manager = self.db.execute('''SELECT e.first_name||' '||e.last_name FROM hr_goal_dispatches d
            JOIN employees e ON e.pn=d.manager_pn WHERE d.id=?''', (group,)).fetchone()[0]
        history = self.section(self.page(f'/mitarbeitende/{pn}', verlauf=1), 'verlauf')
        self.assertEqual(history.count(sentence + manager + '.'), 1)
        other = self.db.execute('SELECT pn FROM employees WHERE pn NOT IN (?,?) ORDER BY pn', (pn, '111116')).fetchone()[0]
        self.assertNotIn(sentence, self.page(f'/mitarbeitende/{other}', verlauf=1))

    def test_history_pages_by_fifty(self):
        with self.db:
            self.db.executemany('''INSERT INTO hr_goal_events(case_id,action,details_json,created_at) VALUES (?,'part_requirement_changed',?,?)''',
                [(self.case_id, json.dumps({'kind': 'outlook', 'action': 'waive'}), f'2025-{1 + n // 28:02}-{1 + n % 28:02}T08:00:00+00:00') for n in range(60)])
        first = person_history.entries(self.db, self.person(), page=1)
        second = person_history.entries(self.db, self.person(), page=2)
        self.assertEqual((len(first['rows']), first['more'], len(second['rows']), second['more']), (50, True, 10, False))
        self.assertEqual(first['rows'][0]['text'], 'Ausblick 2026 entfällt.')
        html = self.page(f'/mitarbeitende/{self.person()}', verlauf=1)
        self.assertIn(f'href="/mitarbeitende/{self.person()}?verlauf=2#verlauf">Ältere</a>', html)


class PersonFileVolumeTest(unittest.TestCase):
    """A person with ten years of history next to 1'000 other cases with 20'000 history entries."""
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def test_ten_years_of_history_stay_fast(self):
        def clone(table, row, **values):
            record = dict(row); record.pop('id', None); record.update(values)
            return self.db.execute(f'INSERT INTO {table} ({",".join(record)}) VALUES ({",".join("?" for _ in record)})', list(record.values())).lastrowid
        case = self.db.execute('SELECT * FROM dialog_cases WHERE case_id=?', (self.case_id,)).fetchone()
        event = self.db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?', (self.case_id,)).fetchone()
        obligations = self.db.execute('SELECT * FROM document_obligations WHERE dialog_event_id=?', (event['id'],)).fetchall()
        cycle = self.db.execute('SELECT * FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()
        pn = case['employee_pn']
        person = self.db.execute('SELECT * FROM persons WHERE person_number=?', (pn,)).fetchone()
        employee = self.db.execute('SELECT * FROM employees WHERE pn=?', (pn,)).fetchone()
        assignment = self.db.execute("SELECT * FROM employment_assignments WHERE person_number=? AND assignment_number='1'", (pn,)).fetchone()
        others = [f'7{n:05}' for n in range(100)]
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='2010-01-01' WHERE id=?", (assignment['id'],))
            self.db.execute("UPDATE employees SET entry_date='2010-01-01' WHERE pn=?", (pn,))
            employment = {pn: assignment['id']}
            for owner in others:
                clone('persons', person, person_number=owner, last_name='Andere ' + owner)
                clone('employees', employee, pn=owner, last_name='Andere ' + owner)
                employment[owner] = clone('employment_assignments', assignment, person_number=owner)
            for year in range(2014, 2024):
                cycle_id = clone('cycles', cycle, review_year=year, outlook_year=year + 1)
                for owner in [pn] + others:
                    case_id = clone('dialog_cases', case, case_id=f'history-{year}-x', cycle_id=cycle_id, employee_pn=owner)
                    case_id = f'history-{year}-{case_id}'
                    self.db.execute("UPDATE dialog_cases SET case_id=? WHERE case_id=?", (case_id, f'history-{year}-x'))
                    event_id = clone('dialog_events', event, event_id=case_id, legacy_case_id=case_id, cycle_id=cycle_id,
                                     review_year=year, employment_id=employment[owner])
                    ids = [clone('document_obligations', o, obligation_id=case_id + '-' + o['document_kind'], dialog_event_id=event_id) for o in obligations]
                    for n in range(10):
                        stamp = f'{year + 1}-01-{1 + n:02}T08:00:00+00:00'
                        self.db.execute('''INSERT INTO hr_goal_events(case_id,action,details_json,created_at)
                            VALUES (?,'part_requirement_changed','{"kind":"review","action":"waive"}',?)''', (case_id, stamp))
                        self.db.execute('''INSERT INTO deadline_changes(cycle_id,obligation_id,manager_pn,scope,document_kind,old_due_date,new_due_date,reason,created_at)
                            VALUES (?,?,'111116','cycle','review','2026-01-31','2026-02-28','Synthetisch',?)''', (cycle_id, ids[0], stamp))
        path = f'/mitarbeitende/{pn}'
        for _ in range(2):  # the second round counts
            started = time.perf_counter()
            response = self.client.get(path, query_string={'verlauf': 1})
            seconds = time.perf_counter() - started
            self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertEqual(len(re.findall(r'<li>\d\d\.\d\d\.\d{4} · ', self_section(html))), 50)
        self.assertIn('>Ältere</a>', html)
        self.assertEqual(len(re.findall(r'<td><strong>(?:Rückblick|Ausblick) \d{4}</strong>', html)), 22)  # eleven years, two parts each, on one page of 25
        print(f'\nFile of a person with ten years of history (20\'000 foreign entries): {seconds:.2f}s')
        self.assertLess(seconds, 2)


def self_section(html):
    return html[html.index('<details class="fold" id="verlauf"'):]


if __name__ == '__main__':
    unittest.main()
