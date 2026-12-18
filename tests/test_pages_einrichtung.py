"""Einrichtung, Administration, Hilfe, Anmeldung, Fehlerseite: what is to do, what is folded, the messages.

Synthetic data only (``example.invalid``); no Outlook and no mail is used.
"""
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_setup_settings import FOLDERS, SENDER, SetupFixture


def fold_open(html, fold_id):
    """Whether the folded part or action with this id is open."""
    tag = re.search(r'<details[^>]*id="%s"[^>]*>' % re.escape(fold_id), html)
    assert tag, fold_id
    return ' open' in tag.group(0)


class SetupPageTest(SetupFixture):
    def complete(self):
        self.db.execute('''INSERT INTO sap_imports(original_filename,stored_filename,sha256,imported_at,row_count,
            employee_count,reporting_line_count) VALUES ('sap.xlsx','sap.xlsx','0','2026-12-01',1,1,0)''')
        self.db.commit()
        Path(self.app.config['BACKUP_ROOT']).mkdir(parents=True, exist_ok=True)
        Path(self.app.config['BACKUP_ROOT'], 'MD_Backup_test.zip').write_bytes(b'zip')
        self.sender()
        for kind in ('review', 'outlook', 'probation'):
            self.upload(kind, self.templates[kind].read_bytes())

    def test_missing_points_are_to_do_and_their_forms_are_open(self):
        html = self.page()
        self.assertIn('<h2 class="todo__label" id="zu-tun-titel">Zu tun</h2>', html)
        self.assertNotIn('Nichts zu tun.', html)
        self.assertIn('<a href="#absender"><strong>Absenderadresse von HR</strong></a>', html)
        self.assertIn('Punkte fehlen', html)
        self.assertTrue(fold_open(html, 'absender-aendern'))
        self.assertTrue(fold_open(html, 'vorlagen-aendern'))

    def test_complete_setup_has_nothing_to_do_and_folded_forms(self):
        self.complete()
        html = self.page()
        self.assertIn('<strong>Nichts zu tun.</strong> <span>Alles eingerichtet.</span>', html)
        self.assertNotIn('todo__label', html)
        self.assertIn('Alles eingerichtet</span>', html)
        for fold_id in ('absender-aendern', 'ordner-aendern', 'vorlagen-aendern', 'stufe-aendern', 'erstpruefung'):
            self.assertFalse(fold_open(html, fold_id), fold_id)
        # The forms are still there, folded.
        for name in ('name="sender_email"', 'name="handoff_folder"', 'name="template"', 'name="mode"'):
            self.assertIn(name, html)

    def test_refused_change_comes_back_with_the_forms_open(self):
        self.complete()
        html = self.post(SENDER, sender_email='kein-mail', mailbox='HR Test').get_data(as_text=True)
        self.assertIn('message--error', html)
        self.assertTrue(fold_open(html, 'absender-aendern'))
        self.assertTrue(fold_open(html, 'ordner-aendern'))

    def test_hr_account_sees_values_and_who_changes_them(self):
        self.login('hr_admin')
        html = self.page()
        self.assertIn('Das erledigt das Administrationskonto.', html)
        self.assertIn('Absender, Ordner und Vorlagen ändert das Administrationskonto.', html)
        self.assertIn('Diese Einstellung kann jedes HR-Konto ändern.', html)
        self.assertNotIn('disabled', html)
        for fold_id in ('absender-aendern', 'ordner-aendern', 'vorlagen-aendern'):
            self.assertNotIn(f'id="{fold_id}"', html)

    def test_saving_says_what_happened(self):
        html = self.post(FOLDERS, handoff_folder='', app_address='').get_data(as_text=True)
        self.assertIn('Ordner und Adresse gespeichert.', html)
        self.assertIn('Standardordner der App', html)


class AdministrationPageTest(SetupFixture):
    def backups(self, count):
        root = Path(self.app.config['BACKUP_ROOT'])
        root.mkdir(parents=True, exist_ok=True)
        for index in range(count):
            (root / f'MD_Backup_2026120{index}.zip').write_bytes(b'zip')

    def page_of(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_first_backup_is_to_do(self):
        html = self.page_of('/administration')
        self.assertIn('Erste Datensicherung erstellen', html)
        self.assertIn('Noch keine Sicherung', html)
        self.assertNotIn('Nichts zu tun.', html)
        self.assertEqual(html.count('data-busy="off"'), 1)

    def test_with_backups_nothing_to_do_and_older_ones_folded(self):
        self.backups(5)
        html = self.page_of('/administration')
        self.assertIn('Nichts zu tun.', html)
        self.assertIn('Letzte Sicherung', html)
        self.assertIn('<summary>2 ältere anzeigen</summary>', html)
        # One create form and five downloads, all without the waiting notice.
        self.assertEqual(html.count('data-busy="off"'), 6)
        self.assertFalse(fold_open(html, 'weitere-aktionen'))
        self.assertIn('data-busy="Die Sicherung wird geprüft und wiederhergestellt.', html)

    def test_refused_restore_opens_its_form(self):
        response = self.client.post('/administration/restore', data={'confirmation': 'nein'}, follow_redirects=True)
        html = response.get_data(as_text=True)
        self.assertIn('Bitte wähle eine MD-Backup-ZIP-Datei aus.', html)
        self.assertTrue(fold_open(html, 'weitere-aktionen'))
        self.assertTrue(fold_open(html, 'wiederherstellen'))

    def test_accounts_show_roles_in_hr_words_and_fold_inactive_ones(self):
        self.db.execute('''INSERT INTO app_users(email,password_hash,role,active,created_at,updated_at)
            VALUES ('alt@example.invalid','x','hr_admin',0,'2026-01-01','2026-01-01')''')
        self.db.commit()
        html = self.page_of('/auth/users')
        self.assertIn('Administrationskonto', html)
        self.assertIn('HR-Konto', html)
        self.assertNotIn('>hr_admin<', html)
        self.assertIn('<summary>1 inaktive anzeigen</summary>', html)
        self.assertIn('(Pflicht)', html)


class SignInTest(SetupFixture):
    def test_sign_in_says_so_and_a_refusal_keeps_the_address(self):
        from webapp.auth import hash_password
        self.db.execute("UPDATE app_users SET password_hash=?,password_temporary=0 WHERE role='hr_admin'",
                        (hash_password('lang-genug-geheim-1'),))
        self.db.commit()
        client = self.app.test_client()
        refused = client.post('/auth/login', data={'email': 'hr_admin@example.invalid', 'password': 'falsch'})
        html = refused.get_data(as_text=True)
        self.assertIn('E-Mail-Adresse oder Passwort ist falsch.', html)
        self.assertIn('value="hr_admin@example.invalid"', html)
        signed_in = client.post('/auth/login', data={'email': 'hr_admin@example.invalid', 'password': 'lang-genug-geheim-1'},
                                follow_redirects=True)
        self.assertIn('Angemeldet als hr_admin@example.invalid.', signed_in.get_data(as_text=True))


class ErrorPageTest(SetupFixture):
    def test_error_page_says_what_happened_and_hides_technical_details(self):
        with patch('webapp.routes.workflow.setup_checks', side_effect=PermissionError('geheimer/pfad')), \
                self.assertLogs(level='ERROR'):
            response = self.client.get('/einrichtung')
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 503)
        self.assertIn('<h1>Das hat nicht geklappt</h1>', html)
        self.assertIn('Systemadministration', html)
        self.assertIn('<summary>Details für die Betreuung</summary>', html)
        self.assertNotIn('geheimer', html)
        self.assertNotIn('PermissionError', html)


class HelpPageTest(SetupFixture):
    def test_help_in_steps_with_background_folded(self):
        self.app.config['HR_GOAL_WORKFLOW'] = True
        html = self.client.get('/hilfe').get_data(as_text=True)
        self.assertIn('<span class="fold__title">Unterlagen versenden</span>', html)
        self.assertIn('<li>«Jetzt senden» klicken', html)
        self.assertIn('<summary>Mehr dazu</summary>', html)
        self.assertNotIn('Mehr dazu: ', html)
        self.assertNotIn('ß', html)

    def test_help_without_hr_workflow_stays_readable(self):
        self.app.config['HR_GOAL_WORKFLOW'] = False
        html = self.client.get('/hilfe').get_data(as_text=True)
        self.assertIn('Starten, anmelden und einrichten', html)
        self.assertIn('<p>Starte MD-Web.bat', html)


if __name__ == '__main__':
    unittest.main()
