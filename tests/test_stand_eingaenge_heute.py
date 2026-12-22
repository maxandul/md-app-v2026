"""Eingänge and «Heute» show the state as it is: a number counts only what HR does in the app.

What waits for a manager or can only be settled in SAP is named apart, with the right word.
Invented data only (synthetic samples, ``example.invalid``); Outlook is replaced by stand-ins.
"""
from datetime import date
from pathlib import Path
import re
import unittest
from html import unescape

from tests import test_mail_scans as mail_fixtures
from tests.test_dispatch_runs import RunFixture
from tests.test_return_requests import RequestFixture
from webapp.services import intake_views, mail_scans, planning_views, today
from webapp.services import hr_views as views

ROOT = Path(__file__).resolve().parents[1] / 'webapp'


def tab_strip(html):
    return html.split('aria-label="Eingangsaufgaben">', 1)[1].split('</nav>', 1)[0]


def flashes(html):
    return [unescape(m) for m in re.findall(r'<span class="message__text">(.*?)</span></div>', html, re.S)]


def shown(db):
    return {block['key']: {item['key']: item for item in block['lines']} for block in today.overview(db)['blocks']}


class RequestedAndClarifiedTest(RequestFixture, unittest.TestCase):
    """1.3 and 1.10: the tab counts what the list lets HR settle; hints name the button on the page."""

    def test_requested_return_waits_and_is_counted_nowhere_as_open(self):
        self.missing('first', '111113', '111116')
        html = self.page()
        self.assertIn('Dokumente prüfen <span>1 offen</span>', tab_strip(html))
        self.assertIn('Alle Ausnahmen <span>1</span>', html)
        self.start('send')
        counts = intake_views.counts(self.db)
        self.assertEqual((counts['pdf'], counts['pdf_requested']), (0, 1))
        html = self.page()
        self.assertIn('Dokumente prüfen <span>1 nachgefordert</span>', tab_strip(html))
        self.assertNotIn(' offen</span>', tab_strip(html).replace('nichts offen', ''))
        self.assertIn('Alle Ausnahmen <span>0</span>', html)
        self.assertIn('Keine Ausnahmen. 1 Rücklauf ist nachgefordert und wartet auf die Führungskraft', html)
        lines = shown(self.db)
        self.assertNotIn('exceptions', lines['decide'])
        self.assertEqual(lines['waiting']['requested']['count'], 1)

    def test_hint_names_the_button_only_once_it_is_there(self):
        item = self.stage('named', pn='', manager='111118', filename='Rückblick_2025_Nachname7_111117.pdf')
        html = self.page()
        self.assertIn('Wo eine Frage steht, genügt deine eine Antwort. Ist der Eingang damit geklärt, wird er nach '
                      '8 Sekunden übernommen; bis dahin kannst du die Antwort zurücknehmen.</p>', html)
        self.assertNotIn('geklärte übernehmen', html)
        self.assertNotIn('geklärten Rücklauf', html)
        html = self.post(f'/ruecklaeufe/regeln/klaeren/{item}', field='person_number', value='111117',
                         csrf_token=self.csrf).get_data(as_text=True)
        # No message on top: the notice beside the list says what was clarified (test_weniger_eingaenge).
        self.assertEqual(flashes(html), [])
        self.assertIn('Geklärt: Rückblick', html.split('id="ausnahmen"', 1)[1])
        html = self.page()
        self.assertIn('Geklärte übernimmst du mit <a href="#ergebnis">«Den geklärten Rücklauf übernehmen»</a> oben auf der Seite.',
                      html.split('id="ausnahmen"', 1)[1])
        # The button the hint names stands once on the page, as the main button of «Ergebnis der Auswertung».
        self.assertEqual(html.count('>Den geklärten Rücklauf übernehmen</button>'), 1)
        self.assertIn('name="auswahl" value="geklaert"', html.split('id="ergebnis"', 1)[1].split('id="ausnahmen"', 1)[0])

    def test_review_page_names_no_button(self):
        text = (ROOT / 'templates' / 'word_pdf_review.html').read_text(encoding='utf-8')
        self.assertNotIn('«geklärte übernehmen»', text)
        self.assertNotIn('«geklärte übernehmen»', (ROOT / 'templates' / 'intake' / '_return_rules_list.html')
                         .read_text(encoding='utf-8'))


class MailboxTabTest(unittest.TestCase):
    """1.3: the app cannot know unread mails before reading; the tab tells when it read, never «0 offen»."""

    def test_read_hint(self):
        today_ = date(2026, 12, 20)
        self.assertEqual(intake_views.read_hint('', automatic=False, today=today_), 'noch nie gelesen')
        self.assertEqual(intake_views.read_hint('2026-12-20T09:15:00+01:00', automatic=False, today=today_),
                         'gelesen 09:15')
        self.assertEqual(intake_views.read_hint('2026-12-18T09:15:00+01:00', automatic=True, today=today_),
                         'Automatik · gelesen 18.12.2026')

    def test_tabs_name_what_waits_with_its_own_word(self):
        counts = dict(pdf=0, pdf_requested=2, returns=0, returns_waiting=1, mail=3, words=0)
        self.assertEqual([hint for _key, _label, hint in intake_views.tabs(None, counts, {})],
                         ['2 nachgefordert', '1 wartet auf Scan', '3 Anliegen offen'])
        counts.update(pdf=4, returns=2)
        self.assertEqual([hint for _key, _label, hint in intake_views.tabs(None, counts, {})][:2], ['4 offen', '2 offen'])


class ScanResultTest(unittest.TestCase):
    """1.2: the result of a pass says what became of its documents and what HR does now."""
    setUp = mail_fixtures.MailScansTest.setUp
    tearDown = mail_fixtures.MailScansTest.tearDown
    message = mail_fixtures.MailScansTest.message
    scan = mail_fixtures.MailScansTest.scan

    def test_text_adds_up_and_names_what_needs_hr(self):
        value = {'total': 10, 'taken': 8, 'settled': 0, 'requested': 0, 'need_total': 2,
                 'need': [('nachfordern', 1), ('zuordnen', 1)]}
        self.assertEqual(mail_scans.documents_text(value),
                         '8 Dokumente übernommen, 2 brauchen dich (1 nachfordern, 1 zuordnen)')
        value.update(taken=9, need_total=0, need=[], requested=1)
        self.assertEqual(mail_scans.documents_text(value),
                         '9 Dokumente übernommen, 1 nachgefordert, wartet auf die Führungskraft')
        value.update(taken=0, requested=0, need_total=1, need=[('am Original prüfen', 1)], total=1)
        self.assertEqual(mail_scans.documents_text(value), '1 Dokument braucht dich (1 am Original prüfen)')
        self.assertEqual(mail_scans.documents_text({'total': 0}), '')

    def test_pass_with_a_document_to_check_is_not_green_and_links_to_the_check(self):
        self.scan([self.message('one', body='Im Anhang der Rückblick.')])
        scan_id = mail_scans.latest_id(self.db)
        value = mail_scans.documents(self.db, scan_id)
        self.assertEqual(value['total'], value['taken'] + value['settled'] + value['requested'] + value['need_total'])
        with self.db:
            self.db.execute("UPDATE word_pdf_imports SET status='pending'")
        value = mail_scans.documents(self.db, scan_id)
        self.assertEqual((value['need_total'], value['taken']), (1, 0))
        page = self.client.get('/ruecklaeufe?tab=mail').get_data(as_text=True)
        block = page.split('id="scan-texte"', 1)[1].split('</section>', 1)[0]
        self.assertNotIn('todo--none', block)
        self.assertNotIn('Nichts zu', block)
        self.assertIn('1 Mail gelesen:</strong> 1 Dokument braucht dich', block)
        self.assertIn('/ruecklaeufe?tab=documents&amp;cycle_id=#ausnahmen">Jetzt prüfen</a>', block)

    def test_flash_after_reading_names_the_documents(self):
        from webapp.routes import _scan_summary
        result = {'read': 2, 'moved': 2, 'review': 0, 'ignored': 0, 'duplicates': 0, 'feedback_bundles': 0, 'failed': 0}
        self.assertEqual(_scan_summary(result, '1 Dokument übernommen, 1 braucht dich (1 zuordnen)'),
                         'Postfach gelesen: 2 Mails. 2 Mails verarbeitet und in Outlook abgelegt. '
                         'Aus den Anhängen: 1 Dokument übernommen, 1 braucht dich (1 zuordnen).')


class TodayAndCycleTest(RunFixture):
    """1.4 and 1.3: «Zu entscheiden» holds only decisions in the app; Heute and Durchlauf add up."""

    def test_missing_address_is_a_note_for_sap_not_a_decision(self):
        with self.db:
            self.db.execute("UPDATE employees SET email='' WHERE pn='111117'")
        lines = shown(self.db)
        self.assertNotIn('dispatch_held', lines['decide'])
        note = lines['outside']['dispatch_held:no_email']
        self.assertEqual((note['prefix'], note['count']), ('Im SAP nachtragen:', 5))
        self.assertEqual(views.work(self.db, kind='Versand', state='open')['total'], 1)  # only «bereit»
        html = self.client.get('/start').get_data(as_text=True)
        self.assertIn('<strong>Im SAP nachtragen:</strong>', html)
        self.assertIn('#angehalten-no_email', html)
        decide = html.split('data-today="decide"', 1)[1].split('</section>', 1)[0]
        self.assertNotIn('angehalten', decide)
        self.assertIn('Nichts zu entscheiden.', decide)
        self.assertNotIn('Links:', html)

    def test_open_parts_of_the_cycle_add_up_with_today(self):
        facts = views.task_facts(self.db)
        counts = planning_views.cycle_progress(self.db, self.cycle_id, facts)
        self.assertEqual(counts['open_parts'],
                         counts['sent'] + counts['not_sent'] + counts['received'] + counts['other_open'])
        waiting = views.task_counts(self.db, facts=facts).get(('Gesprächsteil', 'waiting'), {}).get('count', 0)
        self.assertEqual(counts['sent'], waiting)
        html = self.client.get(f'/durchlauf?cycle_id={self.cycle_id}').get_data(as_text=True)
        self.assertIn(f"davon {counts['open_parts']} offen: {counts['not_sent']} noch nicht versandt", html)


class FeedbackTest(unittest.TestCase):
    def test_incomplete_collection_waits_and_a_complete_one_is_to_decide(self):
        from webapp.services import feedback_workflow

        class Db:
            """Without the table of closed collections; the collections come from the stand-in below."""
            def execute(self, sql, args=()):
                return type('R', (), {'fetchone': lambda self: None})()

            def create_function(self, name, n, function):
                self.function = function
        db = Db()
        original = feedback_workflow.collections
        feedback_workflow.collections = lambda _db, cycle_id: [
            {'manager_pn': '1', 'complete': False}, {'manager_pn': '2', 'complete': True}]
        try:
            views.feedback_function(db, {})
            self.assertEqual((db.function(7, '1'), db.function(7, '2'), db.function(7, '3')),
                             ('waiting', 'open', 'open'))
        finally:
            feedback_workflow.collections = original


if __name__ == '__main__':
    unittest.main()
