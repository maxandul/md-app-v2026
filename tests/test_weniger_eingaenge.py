"""Paket 2, intake: an answer that clears an intake takes it over after a short wait (2.1),
«Neu auswerten» is folded away (2.5), the hourly reading of the mailbox is on by default (2.6).

Invented data only (synthetic SAP sample, generated PDFs); Outlook is replaced by stand-ins.
"""
import os
import re
import time
import unittest
from html import unescape

from tests.test_practice_mode import PracticeFixture
from tests.test_return_clarifications import CLARIFIED, ClarifyFixture
from tests.test_return_rule_pages import OTHER, PAGE, PageFixture
from webapp import migrations
from webapp.return_rule_routes import TAKEOVER_SESSION_KEY
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_runs as runs
from webapp.services.mail_schedule import schedule_state


def between(html, start, end):
    return html.split(start, 1)[1].split(end, 1)[0]


def flashes(html):
    return [unescape(m) for m in re.findall(r'<span class="message__text">(.*?)</span></div>', html, re.S)]


def notice(html):
    return between(html, 'id="uebernahme"', '</div></div>') if 'id="uebernahme"' in html else ''


class TakeoverAfterAnswerTest(ClarifyFixture, unittest.TestCase):
    """2.1: one answer, then the page takes the clarified intake over by itself; «Zurücknehmen» undoes it."""

    def answer(self, item, field='answer', value='B'):
        return self.client.post(f'/ruecklaeufe/regeln/klaeren/{item}',
                                data={'field': field, 'value': value, 'csrf_token': self.csrf})

    def test_answer_that_clears_the_intake_counts_down_once(self):
        item = self.stage('request', rating='Unbekannt')
        response = self.answer(item)
        self.assertTrue(response.headers['Location'].endswith('#uebernahme'))
        with self.client.session_transaction() as session:
            self.assertEqual(session[TAKEOVER_SESSION_KEY], item)
        html = self.page(response.headers['Location'])
        box = notice(html)
        self.assertIn(f'data-takeover-seconds="{overview.TAKEOVER_DELAY_SECONDS}"', html)
        self.assertIn('<p class="takeover-notice__title" role="status"><strong>Geklärt: Rückblick', box)
        self.assertIn('Rufname3 Nachname3.</strong>', box)
        # The sentence without JavaScript; the script replaces it with the count.
        self.assertIn('Übernommen wird mit «Jetzt übernehmen».', box)
        self.assertIn('data-takeover-countdown="Wird in {sekunden} übernommen."', html)
        self.assertIn('action="/ruecklaeufe/regeln/uebernehmen"', box)
        self.assertIn('name="auswahl" value="geklaert"', box)
        self.assertIn('class="button button--primary">Jetzt übernehmen</button>', box)
        self.assertIn(f'action="/ruecklaeufe/regeln/klaeren/{item}/zuruecknehmen"', box)
        self.assertIn('class="button button--quiet">Zurücknehmen</button>', box)
        self.assertIn('takeover_timer.js', html)
        self.assertEqual(flashes(html), [])
        # While the notice counts, the main button of «Ergebnis der Auswertung» is not there twice.
        self.assertNotIn('Den geklärten Rücklauf übernehmen', html)
        self.assertEqual(self.item(item)['status'], 'pending')

        # Opened again (or reloaded): no count, the one main button that takes over at once.
        html = self.page()
        self.assertNotIn('id="uebernahme"', html)
        self.assertNotIn('takeover_timer.js', html)
        result = between(html, 'id="ergebnis"', '</section>')
        self.assertIn('class="button button--primary">Den geklärten Rücklauf übernehmen</button>', result)
        self.assertNotIn('bestaetigen=geklaert', html)
        self.assertIn('Geklärte übernimmst du mit <a href="#ergebnis">«Den geklärten Rücklauf übernehmen»</a>', html)
        # The clarified intake still counts as open until it is taken over.
        self.assertIn('Dokumente prüfen <span>1 offen</span>', html)

    def test_main_button_takes_over_without_a_page_in_between(self):
        item = self.stage('request', rating='Unbekannt')
        self.answer(item)
        self.page()
        html = self.post('/ruecklaeufe/regeln/uebernehmen', auswahl='geklaert').get_data(as_text=True)
        self.assertIn('Übernahme beendet.', html)
        self.assertIn('1 übernommen.', html)
        self.assertEqual(len(self.backups()), 1)
        self.assert_taken_over_by_hr(item, ['rating'], case_id=self.case_id)
        self.assertNotIn('id="uebernahme"', html)
        # A link of the old confirmation leads to the page, nothing more.
        self.assertNotIn('Ja, geklärte übernehmen', self.page(PAGE + '&bestaetigen=geklaert'))

    def takeover(self):
        return self.post('/ruecklaeufe/regeln/uebernehmen', auswahl='geklaert').get_data(as_text=True)

    def age_backups(self, minutes):
        """Make the backups on disk look ``minutes`` old."""
        stamp = time.time() - minutes * 60
        for path in self.backups():
            os.utime(path, (stamp, stamp))

    def test_takeovers_shortly_after_each_other_share_one_backup(self):
        first, second = self.stage('request', rating='Unbekannt'), self.stage('request2', rating='Unbekannt', **OTHER)
        self.answer(first)
        self.assertIn('1 übernommen.', self.takeover())
        self.assertEqual(len(self.backups()), 1)
        self.answer(second)
        html = self.takeover()
        self.assertIn('1 übernommen.', html)
        # The second small run names the backup it shares.
        self.assertEqual(len(self.backups()), 1)
        self.assertIn('Datensicherung: ' + self.backups()[0].name, html)
        self.assertEqual(self.status(first, second), ['imported', 'imported'])

    def test_an_older_backup_is_not_shared(self):
        first, second = self.stage('request', rating='Unbekannt'), self.stage('request2', rating='Unbekannt', **OTHER)
        self.answer(first)
        self.takeover()
        self.age_backups(runs.BACKUP_REUSE.total_seconds() / 60 + 1)
        self.answer(second)
        self.assertIn('1 übernommen.', self.takeover())
        self.assertEqual(len(self.backups()), 2)

    def test_a_backup_that_is_gone_is_not_shared(self):
        first, second = self.stage('request', rating='Unbekannt'), self.stage('request2', rating='Unbekannt', **OTHER)
        self.answer(first)
        self.takeover()
        self.backups()[0].unlink()
        self.answer(second)
        self.assertIn('1 übernommen.', self.takeover())
        self.assertEqual(len(self.backups()), 1)

    def test_a_run_of_the_clear_intakes_always_makes_its_own_backup(self):
        item = self.stage('request', rating='Unbekannt')
        self.answer(item)
        self.takeover()
        self.stage('review2', **OTHER)
        self.assertIn('1 übernommen.', self.post('/ruecklaeufe/regeln/uebernehmen').get_data(as_text=True))
        self.assertEqual(len(self.backups()), 2)

    def test_take_back_removes_the_answer_and_the_count(self):
        item = self.stage('request', rating='Unbekannt')
        html = self.page(self.answer(item).headers['Location'])
        self.assertIn('id="uebernahme"', html)
        html = self.post(f'/ruecklaeufe/regeln/klaeren/{item}/zuruecknehmen', ausgang='exceptions', rpage='1') \
            .get_data(as_text=True)
        self.assertIn('Angaben zurückgenommen. Die Frage steht wieder in der Zeile des Eingangs.', flashes(html))
        self.assertNotIn('id="uebernahme"', html)
        self.assertIn('Gesamtbeurteilung am Original ablesen:', html)
        self.assertEqual(self.group_of(item), 'request')
        with self.client.session_transaction() as session:
            self.assertNotIn(TAKEOVER_SESSION_KEY, session)

    def test_answer_that_leaves_a_question_starts_no_count(self):
        item = self.scan('blank', ['Ein Blatt ohne Kopfzeile', 'Der Gesamteindruck ist: Gut'])
        response = self.answer(item, 'document_type', 'review')
        self.assertIn(f'#eingang-{item}', response.headers['Location'])
        html = self.page(response.headers['Location'])
        self.assertIn('Vorgemerkt. Bitte die nächste Frage in derselben Zeile beantworten.', flashes(html))
        self.assertNotIn('id="uebernahme"', html)
        self.assertNotIn('takeover_timer.js', html)
        # The second answer clears it: now the page counts down.
        html = self.page(self.answer(item, 'person_number', '111113').headers['Location'])
        self.assertIn('id="uebernahme"', html)

    def test_more_answers_are_taken_over_together(self):
        first = self.stage('request', rating='Unbekannt')
        second = self.stage('request', rating='Unbekannt', pn='111115', manager='111117')
        self.answer(first)
        html = self.page(self.answer(second).headers['Location'])
        self.assertIn('Die 2 geklärten Rückläufe werden mit «Jetzt übernehmen» übernommen.', notice(html))
        self.assertIn('data-takeover-countdown="Die 2 geklärten Rückläufe werden in {sekunden} übernommen."', html)
        self.post('/ruecklaeufe/regeln/uebernehmen', auswahl='geklaert')
        self.assertEqual(self.status(first, second), ['imported', 'imported'])

    def test_answer_during_a_run_counts_nothing_and_names_the_button(self):
        item = self.stage('request', rating='Unbekannt')
        from webapp.services import return_runs
        return_runs.start(self.db, selection='plain')
        html = self.page(self.answer(item).headers['Location'])
        self.assertNotIn('id="uebernahme"', html)
        self.assertIn('Eine Übernahme läuft gerade; danach übernimmst du ihn mit «Den geklärten Rücklauf übernehmen» '
                      'oben auf der Seite.', ' '.join(flashes(html)))

    def test_answer_on_the_page_of_the_intake_leads_to_the_count(self):
        item = self.stage('request', rating='Unbekannt')
        html = self.page(f'/word-pdf-imports/{item}')
        self.assertIn('Ist der Eingang damit geklärt, wird er dort nach wenigen Sekunden übernommen', html)
        self.assertNotIn('gesammelt', html)
        self.assertIn('id="uebernahme"', self.page(self.answer(item).headers['Location']))

    def test_notice_is_shown_only_in_the_list_it_belongs_to(self):
        item = self.stage('request', rating='Unbekannt')
        self.answer(item)
        # The value is used once, even when another view of the intake page comes first.
        self.page(CLARIFIED)
        self.assertNotIn('id="uebernahme"', self.page())

    def test_texts_have_no_sharp_s(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('static/takeover_timer.js', 'templates/intake/_return_rules_list.html',
                     'templates/intake/_return_rules.html', 'templates/intake/index.html',
                     'migrations/023_mail_schedule_on.sql', 'services/return_overview.py'):
            with self.subTest(name=name):
                self.assertNotIn('ß', (root / name).read_text(encoding='utf-8'))


class RefreshFoldedTest(ClarifyFixture, unittest.TestCase):
    """2.5: «Neu auswerten» is a folded action; an unfinished refresh of the app is a step on top."""

    def test_button_is_folded_below_the_list(self):
        self.stage('request', rating='Unbekannt')
        html = self.page()
        self.assertNotIn('Neu auswerten', between(html, 'id="ergebnis"', '</section>'))
        fold = between(html, '<details class="fold" id="weitere-aktionen">', '</div></details></div></details>')
        self.assertIn('Weitere Aktionen', fold)
        self.assertIn('Nur nötig, wenn sich Stammdaten geändert haben und eine Zeile noch den alten Stand zeigt.', fold)
        self.assertIn('action="/ruecklaeufe/regeln/neu-auswerten"', fold)
        self.assertIn('class="button button--quiet">Neu auswerten</button>', fold)
        self.assertLess(html.index('id="ausnahmen"'), html.index('id="weitere-aktionen"'))
        self.assertIn('Alle offenen Eingänge sind neu ausgewertet.',
                      flashes(self.post('/ruecklaeufe/regeln/neu-auswerten').get_data(as_text=True)))

    def test_unfinished_refresh_is_a_step_with_its_button(self):
        self.stage('request', rating='Unbekannt')
        decisions.request_refresh(self.db)
        self.assertTrue(decisions.refresh_pending(self.db))
        html = self.page()
        result = between(html, 'id="ergebnis"', '</section>')
        self.assertIn('Noch nicht alle offenen Eingänge sind neu ausgewertet', result)
        self.assertIn('>Neu auswerten</button>', result)
        self.assertNotIn('id="weitere-aktionen"', html)
        html = self.page(PAGE + '&weiter=neu-auswerten')
        result = between(html, 'id="ergebnis"', '</section>')
        self.assertIn('Weiter neu auswerten', result)
        self.assertIn('data-auto-continue', result)


class MailScheduleDefaultTest(PageFixture, unittest.TestCase):
    """2.6: on for a new database; once on for an existing one unless HR has used the switch."""

    def enabled(self):
        return self.db.execute('SELECT enabled FROM mail_scan_schedule WHERE id=1').fetchone()[0]

    def as_before_migration(self, enabled=0):
        with self.db:
            self.db.execute('UPDATE mail_scan_schedule SET enabled=? WHERE id=1', (enabled,))
            self.db.execute("DELETE FROM schema_migrations WHERE version='023_mail_schedule_on'")

    def test_new_database_reads_by_itself(self):
        self.assertEqual(self.enabled(), 1)
        block = between(self.page('/ruecklaeufe?tab=mail'), 'id="postfach-stand"', '</section>')
        self.assertIn('Automatik ein', block)
        self.assertIn('Werktags stündlich von 07:30 bis 17:30', block)
        self.assertIn('Automatik ausschalten', block)

    def test_existing_database_is_switched_on_once(self):
        self.as_before_migration()
        migrations.migrate(self.db)
        self.assertEqual(self.enabled(), 1)
        # Idempotent: the ledger runs it once; HR switching off afterwards stays.
        with self.db:
            self.db.execute('UPDATE mail_scan_schedule SET enabled=0 WHERE id=1')
        migrations.migrate(self.db)
        self.assertEqual(self.enabled(), 0)

    def test_choice_of_hr_stays(self):
        self.app.config['OUTLOOK_MAILBOX_NAME'] = 'HR'
        html = self.post('/mail-inbox/schedule', enabled='0').get_data(as_text=True)
        self.assertIn('Automatik ausgeschaltet: Das Postfach wird nur noch gelesen, wenn du «Postfach jetzt lesen» '
                      'wählst. Neue Rückläufe kommen erst dann in die App.', flashes(html))
        block = between(html, 'id="postfach-stand"', '</section>')
        self.assertIn('Aus: Das Postfach wird nur gelesen, wenn du «Postfach jetzt lesen» wählst', block)
        self.as_before_migration(enabled=0)
        migrations.migrate(self.db)
        self.assertEqual(self.enabled(), 0)

    def test_failed_reading_says_what_to_do(self):
        with self.db:
            self.db.execute("""UPDATE mail_scan_schedule SET last_started='2026-12-21T09:30:00+01:00',
                last_finished='2026-12-21T09:30:05+01:00', last_error='Outlook nicht erreichbar', last_result=''""")
        self.assertTrue(schedule_state(self.db)['read_failed'])
        html = self.page('/ruecklaeufe?tab=mail')
        block = between(html, 'id="postfach-stand"', '</section>')
        self.assertIn('Postfach nicht gelesen:', block)
        self.assertIn('Starte das klassische Outlook unter demselben Windows-Benutzer wie die App und wähle dann '
                      '«Postfach jetzt lesen».', block)
        self.assertIn('Meldung: Outlook nicht erreichbar', block)
        # Seen from every tab of the page.
        self.assertIn('Postfach <span>Lesen fehlgeschlagen</span>', self.page())
        # And on «Heute», where HR starts: one line to decide, without a number, leading to the mailbox.
        today = unescape(between(self.page('/start'), 'data-today="decide"', '</section>'))
        self.assertIn('href="/ruecklaeufe?tab=mail#postfach-stand">Postfach nicht gelesen: <strong></strong> '
                      'Starte Outlook und wähle «Postfach jetzt lesen»</a>', today)
        # Errors of single mails of a finished reading are not a failed reading.
        with self.db:
            self.db.execute("UPDATE mail_scan_schedule SET last_result='{}'")
        html = self.page('/ruecklaeufe?tab=mail')
        self.assertNotIn('Postfach nicht gelesen', html)
        self.assertIn('Beim letzten Lesen:', html)
        self.assertNotIn('Lesen fehlgeschlagen', html)
        self.assertNotIn('Postfach nicht gelesen', self.page('/start'))


class PracticeScheduleTest(PracticeFixture, unittest.TestCase):
    """2.6: the practice reads the mailbox only with «Postfach jetzt lesen»."""

    def test_practice_stock_keeps_the_schedule_off(self):
        self.build()
        with self.app.app_context():
            from webapp.db import get_db
            self.assertEqual(schedule_state(get_db())['enabled'], 0)
        html = self.app.test_client().get('/ruecklaeufe?tab=mail').get_data(as_text=True)
        self.assertIn('Automatik aus', between(html, 'id="postfach-stand"', '</section>'))


if __name__ == '__main__':
    unittest.main()
