"""The shown state is true: part after a change of manager, file of a person, help, contrast.

A part the manager responsible today has not received says so and leads to «Versand»
(decided by «Versand» itself, ``dispatch_runs.plan``); once sent it waits for the manager.
The file names each part of the running cycle in plain words; the view «Alle» shows all rows.
The help asks for no check of clear intakes. Fields, side buttons and the focus ring reach 3:1.
Synthetic data only.
"""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_part_changes as change_fixtures
from tests import test_person_file as file_fixtures
from tests.test_reminder_batches import send_everything
from webapp.services import dispatch_runs, help_content, hr_views, part_responsibilities as parts, part_standing


def sent_to(db, cycle_id, manager, documents):
    """A regular package confirmed as sent to ``manager`` («Jetzt senden» on «Versand»), as ``send_everything`` records it."""
    moment = '2026-12-20T10:00:00+00:00'
    with db:
        package = db.execute('''INSERT INTO word_dispatch_packages(export_id,cycle_id,manager_pn,stored_path,sha256,
            source_fingerprint,manifest_json,created_at) VALUES (?,?,?,?,?,?,?,?)''',
                             (f'test-after-change-{manager}', cycle_id, manager, 'nicht-vorhanden.zip', '0' * 64, 'x',
                              json.dumps({'manager_pn': manager, 'documents': documents}), moment)).lastrowid
        db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,
            created_at,updated_at) VALUES (?,?,?,?,?,'sent_confirmed',?,?)''',
                   (package, 'hr@example.invalid', f'person-{manager}@example.invalid', 'Test', '', moment, moment))


def todo(html):
    match = re.search(r'<section class="todo" id="[^"]*".*?</section>', html, re.S)
    return match.group(0) if match else ''


class PartAfterChangeTest(unittest.TestCase):
    setUp = change_fixtures.PartChangeTest.setUp
    tearDown = change_fixtures.PartChangeTest.tearDown
    values = change_fixtures.PartChangeTest.values
    preview = change_fixtures.PartChangeTest.preview
    token = change_fixtures.PartChangeTest.token
    apply_preview = change_fixtures.PartChangeTest.apply_preview

    def change(self):
        """Everything sent to the earlier managers, then the outlook moved to another manager."""
        send_everything(self.db, self.cycle_id)
        response = self.apply_preview(self.token(self.preview()))
        self.assertEqual(response.status_code, 302)
        return response.location

    def page(self):
        response = self.client.get(f'/arbeit/dialogteile/{self.case_id}/outlook')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_after_the_change_the_part_waits_for_the_next_dispatch_with_a_link(self):
        location = self.change()
        html = self.client.get(location).get_data(as_text=True)
        manager = parts.resolve(self.db, self.case_id, 'outlook')['manager_name']
        versand = f'/arbeit/versandetappen/{self.cycle_id}'
        # The message after saving names the next step, with its link.
        self.assertIn(f'Gespeichert. Die Unterlagen für {manager} gehen mit dem nächsten Nachversand mit. '
                      f'<a href="{versand}">Zum Versand</a>', html)
        task = todo(html)
        self.assertIn(f'{manager} hat die Unterlagen noch nicht erhalten. Sie gehen mit dem nächsten Nachversand mit.', task)
        self.assertIn(f'<a class="button button--primary" href="{versand}">Zum Versand</a>', task)
        self.assertNotIn('Nichts zu tun.', html)
        self.assertIn('<span class="state-tag state-tag--open">Offen · Versand ausstehend</span>', html)
        # What was recorded stays under «Verlauf und Details», without a pointer to the file.
        history = html[html.index('<details class="fold" id="verlauf"'):]
        self.assertIn('<h3>Zuordnungsänderung dokumentiert</h3>', history)
        self.assertNotIn('Neue Unterlagen erstellst du', html)
        self.assertNotIn('ß', html)

    def test_the_page_says_what_versand_decides(self):
        self.change()
        part = parts.resolve(self.db, self.case_id, 'outlook')
        plan = dispatch_runs.plan(self.db, self.cycle_id)
        ready = [p['obligation_id'] for group in plan['groups'] for p in group['parts']]
        self.assertIn(part['obligation_id'], ready)
        self.assertEqual(part_standing.dispatch_state(self.db, part), {'held': '', 'reason': '', 'outside': False, 'after_first': True})
        # The review stayed with the earlier manager, who has it: nothing to dispatch there.
        review = parts.resolve(self.db, self.case_id, 'review')
        self.assertNotIn(review['obligation_id'], ready)
        self.assertIsNone(part_standing.dispatch_state(self.db, review))
        html = self.client.get(f'/arbeit/dialogteile/{self.case_id}/review').get_data(as_text=True)
        self.assertEqual(todo(html), '')
        self.assertIn('<strong>Nichts zu tun.</strong>', html)

    def test_a_held_part_names_the_reason_of_versand(self):
        self.change()
        with self.db:
            self.db.execute("UPDATE employees SET email='' WHERE pn='111114'")
        part = parts.resolve(self.db, self.case_id, 'outlook')
        held = [p for p in dispatch_runs.plan(self.db, self.cycle_id)['held'] if p['obligation_id'] == part['obligation_id']]
        self.assertEqual([p['reason'] for p in held], ['no_email'])
        html = self.page()
        # A missing mail address is corrected in SAP: no task in the app, and not «Nichts zu tun» either.
        self.assertEqual(todo(html), '')
        self.assertNotIn('<strong>Nichts zu tun.</strong>', html)
        self.assertIn('<strong class="important__label">Im SAP nachtragen:</strong>', html)
        self.assertEqual(part_standing.dispatch_state(self.db, part)['reason'], 'no_email')
        self.assertIn('Der Versand ist angehalten: Keine Mailadresse der Führungskraft. Nach der Korrektur im SAP', html)
        self.assertIn('<span class="state-tag state-tag--warning">Offen · Versand angehalten</span>', html)
        file = self.client.get('/mitarbeitende/111113').get_data(as_text=True)
        self.assertEqual(todo(file), '')
        self.assertNotIn('<strong>Nichts zu tun.</strong>', file)
        self.assertIn('<strong class="important__label">Im SAP nachtragen:</strong> Ausblick', file)

    def test_once_sent_to_the_new_manager_nothing_is_to_do(self):
        self.change()
        part = parts.resolve(self.db, self.case_id, 'outlook')
        sent_to(self.db, self.cycle_id, part['manager_pn'], [{'case_id': self.case_id, 'kind': 'outlook'}])
        html = self.page()
        manager = part['manager_name']
        self.assertEqual(todo(html), '')
        # The fixture's deadline is past: the part waits for the PDF and is reminded, no longer for the dispatch.
        self.assertRegex(html, f'<strong>Nichts zu tun.</strong> <span>(Gewartet wird auf das ausgefüllte PDF von|'
                               f'Das ausgefüllte PDF von) {manager}')
        self.assertNotIn('Versand ausstehend', html)

    def test_a_part_never_sent_waits_for_the_first_dispatch(self):
        html = self.page()  # nothing of the cycle was sent yet
        self.assertIn('hat die Unterlagen noch nicht erhalten. Sie gehen mit dem nächsten Versand mit.', todo(html))


class FileStandingTest(unittest.TestCase):
    setUp = file_fixtures.PersonFileTest.setUp
    tearDown = file_fixtures.PersonFileTest.tearDown
    page = file_fixtures.PersonFileTest.page
    person = file_fixtures.PersonFileTest.person
    section = file_fixtures.PersonFileTest.section
    imported = file_fixtures.PersonFileTest.imported
    current = file_fixtures.PersonFileTest.current
    publish = file_fixtures.PersonFileTest.publish

    def complete_review(self):
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='complete' WHERE document_kind='review' AND dialog_event_id="
                            "(SELECT id FROM dialog_events WHERE legacy_case_id=?)", (self.case_id,))

    def test_top_names_each_part_of_the_cycle_in_plain_words(self):
        send_everything(self.db, self.cycle_id)
        self.complete_review()
        html = self.page(f'/mitarbeitende/{self.person()}')
        top = html[html.index('<section class="page-top">'):html.index('id="zu-tun"')]
        self.assertIn('<div class="standing" aria-label="Stand im Durchlauf 2025/2026">', top)
        self.assertRegex(top, r'<strong>Durchlauf 2025/2026:</strong> Rückblick 2025: abgeschlossen · '
                              r'Ausblick 2026: offen bei Rufname6 Nachname6, (Frist|überfällig seit) \d\d\.\d\d\.\d{4}</p>')
        self.assertNotIn('Gewartet wird auf 1 offenen', html)
        self.assertIn('<span>Gewartet wird auf Rufname6 Nachname6.</span>', html)

    def test_a_document_that_came_in_is_named_with_its_date(self):
        send_everything(self.db, self.cycle_id)
        doc, _ = self.imported()
        received = self.db.execute('SELECT received_at FROM official_documents WHERE id=?', (doc,)).fetchone()[0]
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='complete',fulfilled_document_id=? WHERE document_kind='review' "
                            "AND dialog_event_id=(SELECT id FROM dialog_events WHERE legacy_case_id=?)", (doc, self.case_id))
        html = self.page(f'/mitarbeitende/{self.person()}')
        day = f'{received[8:10]}.{received[5:7]}.{received[:4]}'
        self.assertIn(f'Rückblick 2025: eingegangen am {day}, abgeschlossen · Ausblick 2026: offen bei', html)

    def test_parts_beyond_the_first_page_of_the_list_are_read(self):
        sizes = []

        def paged(db, **options):
            sizes.append(options['page_size'])
            return {'rows': [{'page': options['page_number']}], 'pages': 3}
        with patch.object(hr_views, 'parts', paged):
            rows = part_standing._all_parts(self.db, self.person())
        self.assertEqual([row['page'] for row in rows], [1, 2, 3])
        # A size the list does not know falls back to 25 rows without a word.
        self.assertTrue(all(size in (25, 50, 100) for size in sizes), sizes)

    def test_a_part_not_yet_sent_is_a_task_of_the_file(self):
        html = self.page(f'/mitarbeitende/{self.person()}')
        task = todo(html)
        self.assertIn('Ausblick 2026: Unterlagen noch nicht versandt', task)
        self.assertIn(f'href="/arbeit/versandetappen/{self.cycle_id}">Zum Versand</a>', task)
        self.assertIn('Unterlagen noch nicht versandt</p>', html[:html.index('id="zu-tun"')])  # also on top
        self.assertNotIn('Nichts zu tun.', html)

    def test_the_view_all_shows_every_row_and_the_default_folds_the_done_ones(self):
        send_everything(self.db, self.cycle_id)
        self.complete_review()
        pn = self.person()
        default = self.section(self.page(f'/mitarbeitende/{pn}'), 'rueckblicke')
        self.assertIn('<option value="" selected>Offene, Erledigte eingeklappt</option>', default)
        self.assertIn('<summary>1 erledigten anzeigen</summary>', default)
        everything = self.section(self.page(f'/mitarbeitende/{pn}', state='all'), 'rueckblicke')
        self.assertIn('<option value="all" selected>Alle</option>', everything)
        self.assertNotIn('erledigten anzeigen', everything)
        self.assertRegex(everything, r'<tr class="row--done"><td><strong>Rückblick 2025</strong>')
        self.assertRegex(everything, r'<tr><td><strong>Ausblick 2026</strong>')
        only_open = self.section(self.page(f'/mitarbeitende/{pn}', state='open'), 'rueckblicke')
        self.assertIn('<option value="open" selected>Nur offene</option>', only_open)
        self.assertNotIn('Rückblick 2025', only_open)


class HelpTest(unittest.TestCase):
    def text(self):
        return '\n'.join(title + '\n' + body for title, body in help_content.HR_SECTIONS)

    def test_help_leads_to_the_exceptions_only(self):
        text = self.text()
        self.assertNotIn('jeden Eingang öffnen', text)
        self.assertIn('Nur was unter «Zu prüfen» steht, braucht dich.', text)
        self.assertIn('Mit der Stufe «Automatik» übernimmt die App Eindeutiges selbst.', text)

    def test_help_names_controls_that_exist_and_the_dispatch_after_a_change(self):
        text = self.text()
        self.assertNotIn('Anderes Rückblickjahr', text)
        self.assertIn('«Neuen Durchlauf eröffnen»', text)
        self.assertIn('«Wurde gesendet bzw. Entwurf vorhanden»', text)
        self.assertIn('Die Unterlagen gehen danach mit dem nächsten Nachversand an die neue Führungskraft', text)
        self.assertNotIn('ß', text)


def luminance(hex_color):
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class ContrastTest(unittest.TestCase):
    css = (Path(__file__).resolve().parents[1] / 'webapp' / 'static' / 'app.css').read_text(encoding='utf-8')
    grounds = ('#ffffff', '#f5f7f8')  # white cards and the grey page of the workspace

    def variable(self, name):
        return re.search(rf'--{name}:\s*(#[0-9a-fA-F]{{6}})', self.css).group(1)

    def test_fields_and_side_buttons_reach_three_to_one(self):
        self.assertIn('border: 1px solid var(--field-border)', self.css)
        self.assertNotIn('solid var(--zh-black-40)', self.css)
        for ground in self.grounds:
            self.assertGreaterEqual(contrast(self.variable('field-border'), ground), 4.0)

    def test_focus_ring_reaches_three_to_one_and_stands_apart_from_blue_buttons(self):
        rule = re.search(r':focus-visible \{([^}]*)\}', self.css).group(1)
        self.assertIn('outline: 3px solid var(--zh-dark-blue)', rule)
        self.assertIn('outline-offset: 2px', rule)
        self.assertIn('box-shadow: 0 0 0 2px #fff', rule)  # a white gap against dark blue buttons
        for ground in self.grounds:
            self.assertGreaterEqual(contrast(self.variable('zh-dark-blue'), ground), 3)

    def test_no_text_below_13_px(self):
        sizes = [int(size) for size in re.findall(r'font-size:\s*(\d+)px', self.css)]
        self.assertGreaterEqual(min(sizes), 13)
        self.assertIn('.field-mark { margin-left: 4px; color: var(--zh-black-60); font-size: max(13px, .92em);', self.css)


if __name__ == '__main__':
    unittest.main()
