"""Lists show what is open, finished work is folded away, and every click says what happened.

Synthetic data only (invented names, ``example.invalid``); Outlook is replaced by a stand-in.
"""
import re
import unittest
from html import unescape

from tests import test_analytics_workflow as analytics_fixtures
from tests import test_export_closure_guidance as export_fixtures
from tests import test_mail_scans as mail_fixtures
from webapp.routes import _scan_summary
from webapp.services import analytics, mail_scans


def messages(page):
    return [unescape(m) for m in re.findall(r'<span class="message__text">(.*?)</span></div>', page, re.S)]


class HrClarificationListTest(unittest.TestCase):
    setUp = analytics_fixtures.AnalyticsWorkflowTest.setUp
    tearDown = analytics_fixtures.AnalyticsWorkflowTest.tearDown
    part = analytics_fixtures.AnalyticsWorkflowTest.part

    def save(self, status, note=''):
        revision = analytics.analytics_data(self.db, cycle_id=self.cycle_id)['followups'][0]['contact_updated']
        return self.client.post(f'/hr-followups/{self.case_id}/higher_manager', follow_redirects=True, data={
            'status': status, 'note': note, 'revision': revision, 'cycle_id': self.cycle_id})

    def open_part(self, page):
        return page.split('<h2>Offene Anliegen</h2>')[1].split('<details>')[0]

    def test_finished_request_leaves_the_open_list_and_stays_changeable_below(self):
        self.part(block={'higher_manager_requested': 'ja'})
        page = self.client.get(f'/hr-klaerungen?cycle_id={self.cycle_id}').text
        self.assertIn('1 offene Anliegen', page)
        self.assertIn('Rufname3 Nachname3', page)
        self.assertNotIn('erledigte anzeigen', page)
        self.assertNotIn('erledigtes anzeigen', page)

        response = self.save('kontaktiert', 'Termin vereinbart')
        self.assertIn('Gespeichert: Kontaktstatus von Rufname3 Nachname3 (Gespräch nächsthöhere Führungskraft) ist jetzt Kontaktiert.',
                      messages(response.text))
        self.assertIn('Rufname3 Nachname3', self.open_part(response.text))

        response = self.save('abgeschlossen', 'Gespräch geführt')
        self.assertIn('Erledigt: Gespräch nächsthöhere Führungskraft von Rufname3 Nachname3. '
                      'Das Anliegen steht jetzt unter den erledigten.', messages(response.text))
        self.assertIn('0 offene Anliegen', response.text)
        self.assertIn('Alle Anliegen dieser Auswahl sind erledigt.', response.text)
        self.assertNotIn('Rufname3 Nachname3', self.open_part(response.text))
        folded = response.text.split('<details>', 1)[1]
        self.assertIn('1 erledigtes anzeigen', folded)
        self.assertIn('Rufname3 Nachname3', folded)
        self.assertIn('value="Gespräch geführt"', folded)
        self.assertIn('<option value="abgeschlossen" selected>Erledigt</option>', folded)
        # Nothing is deleted: the finished request is also its own filtered list.
        done = self.client.get(f'/hr-klaerungen?cycle_id={self.cycle_id}&ansicht=erledigt').text
        self.assertIn('1 erledigte Anliegen', done)
        self.assertIn('Rufname3 Nachname3', done)

        response = self.save('offen')
        self.assertIn('Wieder offen: Gespräch nächsthöhere Führungskraft von Rufname3 Nachname3 steht wieder in der Liste '
                      'der offenen Anliegen.', messages(response.text))
        self.assertIn('Rufname3 Nachname3', self.open_part(response.text))

    def test_stale_save_says_what_did_not_happen(self):
        self.part(block={'higher_manager_requested': 'ja'})
        self.save('kontaktiert')
        response = self.client.post(f'/hr-followups/{self.case_id}/higher_manager', follow_redirects=True,
                                    data={'status': 'abgeschlossen', 'revision': '', 'cycle_id': self.cycle_id})
        self.assertIn('Nicht gespeichert: Der Kontaktstatus von Rufname3 Nachname3 wurde inzwischen geändert. '
                      'Lade die Seite neu und speichere nochmals.', messages(response.text))
        self.assertEqual(analytics.analytics_data(self.db, cycle_id=self.cycle_id)['followups'][0]['contact_status'], 'kontaktiert')


class MailFoldingTest(unittest.TestCase):
    setUp = mail_fixtures.MailScansTest.setUp
    tearDown = mail_fixtures.MailScansTest.tearDown
    message = mail_fixtures.MailScansTest.message
    scan = mail_fixtures.MailScansTest.scan

    def test_text_rule_keeps_requests_open_and_folds_plain_attachment_notes(self):
        for text in ('Bitte die Frist verlängern.', 'Kannst du mir den Ausblick nochmals senden?',
                     'Erster Absatz.\n\nZweiter Absatz mit mehr Inhalt.', ' '.join(['Wort'] * 31)):
            with self.subTest(text=text):
                self.assertTrue(mail_scans.text_needs_reading(text))
        for text in ('', 'Im Anhang der Rückblick von Mira Steiner.', 'Anbei der unterschriebene Ausblick.'):
            with self.subTest(text=text):
                self.assertFalse(mail_scans.text_needs_reading(text))

    def test_processed_mails_are_folded_and_mails_to_read_stay_open(self):
        result = self.scan([self.message('plain', body='Im Anhang der Rückblick.'),
                            self.message('request', body='Bitte die Frist bis Freitag verlängern.')])
        self.assertEqual(result['moved'], 2)
        view = mail_scans.overview(self.db)
        self.assertEqual((view['scan_open_total'], view['scan_processed_total']), (1, 1))
        self.assertEqual([m['needs_reading'] for m in view['scan_messages']], [True, False])
        page = self.client.get('/ruecklaeufe?tab=mail').text
        self.assertIn('1 Mail zum Lesen oder Entscheiden', page)
        opened, folded = page.split('id="verarbeitete-mails"', 1)
        self.assertIn('Bitte die Frist bis Freitag verlängern.', opened)
        self.assertIn('Bis hier gelesen', opened)
        self.assertNotIn('Im Anhang der Rückblick.', opened)
        self.assertIn('1 verarbeitete Mail anzeigen', folded)
        self.assertIn('Im Anhang der Rückblick.', folded)
        self.assertNotIn('Bis hier gelesen', folded)

    def test_scan_without_anything_to_decide_says_so_in_one_line(self):
        self.scan([self.message('one', body='Im Anhang der Rückblick.'), self.message('two', body='')])
        page = self.client.get('/ruecklaeufe?tab=mail').text
        self.assertIn('<strong>Nichts zu entscheiden.</strong> <span>2 Mails gelesen: 1 Dokument übernommen.</span>', page)
        self.assertIn('2 verarbeitete Mails anzeigen', page)
        self.assertNotIn('data-read-through=', page)
        # The list of e-mail requests says that nothing is open instead of «no mails read».
        self.assertIn('Keine E-Mail-Anliegen zu bearbeiten.', page)
        self.assertNotIn('Noch keine Outlook-Nachrichten eingelesen.', page)

    def test_finished_review_leaves_the_list_with_a_message(self):
        self.scan([self.message('review', body='Im Anhang der Rückblick.')])
        message_id = self.db.execute('SELECT id FROM inbound_mail_messages').fetchone()[0]
        self.db.execute("UPDATE inbound_mail_messages SET status='review_required',review_completed_at='' WHERE id=?", (message_id,))
        self.db.commit()
        page = self.client.get('/ruecklaeufe?tab=mail').text
        self.assertIn('name="review_note"', page)
        response = self.client.post(f'/mail-inbox/{message_id}/resolve', follow_redirects=True,
                                    data={'review_note': 'Telefonisch geklärt', 'csrf_token': self.csrf,
                                          'back': '/ruecklaeufe?tab=mail'})
        self.assertIn('Erledigt: Mail «MD Rücklauf» ist geprüft und steht nicht mehr unter «Zu bearbeiten».',
                      messages(response.text))
        page = self.client.get('/ruecklaeufe?tab=mail').text
        self.assertNotIn('name="review_note"', page)
        self.assertIn('Keine E-Mail-Anliegen zu bearbeiten.', page)
        everything = self.client.get('/ruecklaeufe?tab=mail&mail_status=').text
        self.assertIn('Prüfergebnis: Telefonisch geklärt', everything)

    def test_scan_summary_names_only_what_happened(self):
        base = dict(read=3, stored=3, moved=2, review=1, ignored=0, duplicates=0, feedback_bundles=0, failed=0, errors=[])
        self.assertEqual(_scan_summary(base), 'Postfach gelesen: 3 Mails. 2 Mails verarbeitet und in Outlook abgelegt. '
                                              '1 Mail braucht deinen Entscheid; sie steht unten offen.')
        self.assertEqual(_scan_summary(dict(base, read=0, moved=0, review=0)),
                         'Postfach gelesen: 0 Mails. Es lagen keine neuen MD-Mails im Posteingang.')


class SapFileMessageTest(unittest.TestCase):
    setUp = export_fixtures.ExportClosureTest.setUp
    tearDown = export_fixtures.ExportClosureTest.tearDown
    ready = export_fixtures.ExportClosureTest.ready
    token = export_fixtures.ExportClosureTest.token

    def test_created_sap_file_is_confirmed_with_its_purpose_and_count(self):
        self.ready()
        page = self.client.get(f'/abschluss-export/{self.cycle_id}/sap')
        self.assertIn('<h1>SAP-Datei erstellen</h1>', page.text)
        self.assertIn('Datei mit den Gesamtbeurteilungen für den Massenupload in SAP', page.text)
        response = self.client.post(f'/abschluss-export/{self.cycle_id}/sap', follow_redirects=True,
                                    data={'csrf_token': self.csrf, 'review_token': self.token(page), 'checked': 'yes'})
        self.assertIn('SAP-Datei erstellt: 1 Gesamtbeurteilung für den Massenupload in SAP. Lade sie jetzt herunter.',
                      messages(response.text))


if __name__ == '__main__':
    unittest.main()
