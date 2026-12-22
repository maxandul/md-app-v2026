"""Readable intake pages (docs/SEITENREGELN.md): «Zu tun» against «Nichts zu tun», folded parts, messages."""
import unittest

from tests.test_return_clarifications import ClarifyFixture
from tests.test_return_rule_pages import OTHER, PageFixture
from webapp.services import return_decisions as decisions


def between(html, start, end):
    return html.split(start, 1)[1].split(end, 1)[0]


class AcceptedIntakeTest(PageFixture, unittest.TestCase):
    """«Alle Angaben» of an intake already taken over: only what still applies is offered."""

    def test_accepted_outlook_can_still_be_used_for_the_goals_of_the_next_review(self):
        decisions.set_mode(self.db, 'propose')
        review, outlook = self.stage('review'), self.stage('outlook', kind='outlook')
        for item in (review, outlook):
            decisions.apply_accepted(self.db, item)
        self.assertNotIn('pending', self.status(review, outlook))
        rare = between(self.page(f'/word-pdf-imports/{outlook}'), 'id="weitere-aktionen"', 'id="details"')
        self.assertIn('Diesen Ausblick als Vorjahresziele bearbeiten', rare)
        self.assertNotIn('Kein MD-Dokument', rare)
        # A review has no goals for a next review: no rare action is left once it is taken over.
        html = self.page(f'/word-pdf-imports/{review}')
        self.assertNotIn('id="weitere-aktionen"', html)
        self.assertNotIn('Vorjahresziele bearbeiten', html)


class AllFactsPageTest(ClarifyFixture, unittest.TestCase):
    """«Alle Angaben» of an intake: why it was held and the one decision come first."""

    def test_question_of_the_list_stands_on_top_and_the_full_check_is_folded(self):
        item = self.stage('named', pn='', manager='111118', filename='Rückblick_2025_Nachname7_111117.pdf')
        html = self.page(f'/word-pdf-imports/{item}')
        todo = between(html, 'id="zu-tun"', '</section>')
        self.assertIn('Angehalten:', todo)
        self.assertIn('Ist das Dokument von Rufname7 Nachname7?', todo)
        self.assertIn('Ja, ist Rufname7 Nachname7', todo)
        self.assertIn('Angehalten · Zuordnen', html)
        # Checking everything by hand stays reachable, folded behind the decision.
        self.assertIn('<details class="fold" id="selbst-pruefen">', html)
        self.assertIn('Geprüfte Angaben übernehmen', between(html, 'id="selbst-pruefen"', 'id="weitere-aktionen"'))
        self.assertIn('<details class="fold" id="alle-angaben">', html)
        # Rare actions are folded, all of them still there.
        rare = between(html, 'id="weitere-aktionen"', 'id="details"')
        for text in ('Kein MD-Dokument – ausschliessen', 'value="dismiss"', 'Als Feedback prüfen'):
            self.assertIn(text, rare)
        # The answer given here is taken like in the list: it clears the intake and takes it over at once.
        response = self.post(f'/ruecklaeufe/regeln/klaeren/{item}', field='person_number', value='111117')
        self.assertIn('Übernommen: Rückblick', response.get_data(as_text=True))
        self.assertEqual(self.item(item)['status'], 'imported')

    def test_intake_to_request_leads_to_the_batch_and_waits_after_it(self):
        item = self.stage('request', rating='', **OTHER)
        html = self.page(f'/word-pdf-imports/{item}')
        todo = between(html, 'id="zu-tun"', '</section>')
        self.assertIn('Gesamtbeurteilung nicht ausgefüllt', todo)
        self.assertIn('Nachforderung vorbereiten', todo)
        self.assertIn('nachfordern=1', todo)

    def test_without_rules_the_check_is_the_open_block(self):
        decisions.set_mode(self.db, 'off')
        item = self.stage('review')
        html = self.page(f'/word-pdf-imports/{item}')
        self.assertIn('Am Original prüfen und übernehmen', html)
        self.assertNotIn('id="selbst-pruefen"', html)
        self.assertIn('id="pruefen"', html)
        self.assertIn('Prüfung offen', html)

    def test_excluded_intake_has_nothing_to_do_and_can_be_reopened(self):
        decisions.set_mode(self.db, 'off')
        item = self.stage('review')
        response = self.post(f'/word-pdf-imports/{item}', revision='0', action='not_md')
        html = response.get_data(as_text=True)
        self.assertIn('Als kein MD-Dokument ausgeschlossen', html)
        self.assertIn('<strong>Nichts zu tun.</strong>', html)
        self.assertIn('Ausschluss aufheben und erneut prüfen', between(html, 'id="weitere-aktionen"', 'id="details"'))


class IntakeTabsTest(PageFixture, unittest.TestCase):
    def test_mailbox_block_shows_state_one_main_button_and_no_scan_word(self):
        html = self.page('/ruecklaeufe?tab=mail')
        block = between(html, 'id="postfach-stand"', '</section>')
        # On by default (migration 023); see test_weniger_eingaenge for the state «aus».
        self.assertIn('Automatik ein', block)
        self.assertIn('Zuletzt gelesen', block)
        self.assertIn('Noch nie', block)
        self.assertEqual(block.count('button--primary'), 1)
        self.assertIn('Postfach jetzt lesen', block)
        self.assertIn('Automatik ausschalten', block)
        self.assertIn('Mehr dazu', block)
        for word in ('Scanlauf', 'Scanstart', 'dieses Scans', 'Postfachprüfung ist'):
            self.assertNotIn(word, html)
        self.assertIn('Das Postfach wurde noch nie gelesen.', html)

    def test_switching_the_schedule_says_what_happens(self):
        self.app.config['OUTLOOK_MAILBOX_NAME'] = 'HR'
        html = self.post('/mail-inbox/schedule', enabled='1').get_data(as_text=True)
        self.assertIn('Automatik eingeschaltet', html)
        self.assertIn('Automatik ein', between(html, 'id="postfach-stand"', '</section>'))
        html = self.post('/mail-inbox/schedule', enabled='0').get_data(as_text=True)
        self.assertIn('Automatik ausgeschaltet', html)
        self.app.config['OUTLOOK_MAILBOX_NAME'] = ''
        html = self.post('/mail-inbox/schedule', enabled='1').get_data(as_text=True)
        self.assertIn('Automatik nicht eingeschaltet', html)

    def test_result_block_has_one_main_button_and_upload_and_search_below(self):
        decisions.set_mode(self.db, 'propose')
        self.stage('review')
        self.stage('request', rating='', **OTHER)
        html = self.page()
        result = between(html, 'id="ergebnis"', '</section>')
        self.assertEqual(result.count('button--primary'), 1)
        self.assertIn('Den eindeutigen Rücklauf übernehmen', result)
        # «Neu auswerten» is folded below the list (Paket 2, 2.5).
        self.assertNotIn('Neu auswerten', result)
        self.assertIn('button button--quiet', result)
        self.assertIn('Neu auswerten', between(html, 'id="weitere-aktionen"', '</details></div></details>'))
        # Upload folded below the list, search after it.
        self.assertLess(html.index('id="ausnahmen"'), html.index('id="upload"'))
        self.assertIn('<details class="fold" id="upload">', html)
        self.assertLess(html.index('id="upload"'), html.index('name="pdf_q"'))

    def test_empty_list_of_mail_matters_is_one_line(self):
        html = self.page('/ruecklaeufe?tab=mail')
        self.assertIn('Noch keine Outlook-Nachrichten eingelesen.', html)
        self.assertNotIn('id="mail-search"', html)


if __name__ == '__main__':
    unittest.main()
