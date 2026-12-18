"""The page «Einrichtung»: sender, folders and templates are set in the app, not in files.

Invented data only (example.invalid addresses, synthetic Word templates).
"""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from tests.test_word_packages import synthetic_template
from webapp import create_app
from webapp.db import get_db
from webapp.organisation import ENVIRONMENT
from webapp.services import setup_settings
from webapp.services.word_templates import W

KEY_NAMES = ('organisation.json', 'word_config', 'HR_MAILBOX_EMAIL', 'OUTLOOK_MAILBOX_NAME', 'OUTLOOK_TARGET_FOLDER',
             'DOSSIER_HANDOFF_ROOT', 'PUBLIC_BASE_URL', 'SPECIAL_CASES_URL', 'MD_WORD_CONFIG', 'MD_ORG_CONFIG')
SENDER = '/einrichtung/sender'
FOLDERS = '/einrichtung/folders'


def feedback_template(path):
    controls = ''.join(f'<w:sdt><w:sdtPr><w:tag w:val="{tag}"/></w:sdtPr><w:sdtContent><w:p><w:r><w:t> </w:t></w:r></w:p>'
                       f'</w:sdtContent></w:sdt>' for tag in ('fb_name_vg', 'fb_pn_vg'))
    with ZipFile(path, 'w') as archive:
        archive.writestr('word/document.xml', f'<w:document xmlns:w="{W}"><w:body>{controls}</w:body></w:document>')


class SetupFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.instance = self.root / 'instance'
        self.org_file = self.instance / 'organisation.json'
        self.word_file = self.instance / 'word_config.json'
        self.instance.mkdir()
        self.environment = {'MD_ORG_CONFIG': str(self.org_file)}
        self.templates = {}
        for kind, prefix in (('review', 'rb'), ('outlook', 'ab'), ('probation', 'pz')):
            self.templates[kind] = self.root / 'quelle' / f'{kind}.docx'
            self.templates[kind].parent.mkdir(exist_ok=True)
            synthetic_template(self.templates[kind], prefix)
        self.templates['feedback'] = self.root / 'quelle' / 'feedback.docx'
        feedback_template(self.templates['feedback'])
        self.start()

    def tearDown(self):
        self.context.pop()
        self.tmp.cleanup()

    def start(self, **environment):
        """A fresh app as after a restart, reading the same files."""
        if getattr(self, 'context', None):
            self.context.pop()
        variables = {name: '' for name in [*ENVIRONMENT.values(), 'MD_ROBOT_INPUT_ROOT', 'MD_WORD_CONFIG']}
        with patch.dict(os.environ, {**self.environment, **environment}):
            for name, value in variables.items():
                if name not in environment:
                    os.environ.pop(name, None)
            self.app = create_app({'TESTING': True, 'SECRET_KEY': 'test',
                                   'DATABASE': str(self.root / 'md.sqlite3'), 'STORAGE_ROOT': str(self.root / 'data'),
                                   'BACKUP_ROOT': str(self.root / 'backups')}, instance_path=str(self.instance))
        self.context = self.app.app_context()
        self.context.push()
        self.db = get_db()
        self.users = {}
        for role in ('system_admin', 'hr_admin'):
            self.db.execute('''INSERT OR IGNORE INTO app_users(email,password_hash,role,created_at,updated_at)
                VALUES (?,'x',?,'2026-01-01','2026-01-01')''', (role + '@example.invalid', role))
            self.users[role] = self.db.execute('SELECT id FROM app_users WHERE role=?', (role,)).fetchone()[0]
        self.db.commit()
        self.client = self.app.test_client()
        self.login('system_admin')

    def login(self, role):
        with self.client.session_transaction() as session:
            session.update(user_id=self.users[role], session_version=1)
        self.page()
        with self.client.session_transaction() as session:
            self.csrf = session['goal_csrf']

    def page(self):
        response = self.client.get('/einrichtung')
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def post(self, url, **data):
        data.setdefault('csrf_token', self.csrf)
        return self.client.post(url, data=data, follow_redirects=True)

    def upload(self, kind, content, filename=None):
        return self.client.post(f'/einrichtung/vorlagen/{kind}', follow_redirects=True, content_type='multipart/form-data',
                                data={'csrf_token': self.csrf, 'template': (io.BytesIO(content), filename or f'{kind}.docx')})

    def stored(self, path=None):
        path = path or self.org_file
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def sender(self, **values):
        data = {'sender_email': 'hr@example.invalid', 'mailbox': 'HR Test', 'done_folder': 'Erledigt'}
        data.update(values)
        return self.post(SENDER, **data)


class AdminSavesTest(SetupFixture):
    def test_sender_and_folder_apply_at_once_and_after_a_restart(self):
        self.org_file.write_text(json.dumps({'SPECIAL_CASES_URL': 'https://wiki.example.invalid/spezial'}), encoding='utf-8')
        self.start()
        html = self.sender().get_data(as_text=True)
        self.assertIn('Absender und Outlook gespeichert.', html)
        stored = self.stored()
        self.assertEqual(stored['HR_MAILBOX_EMAIL'], 'hr@example.invalid')
        self.assertEqual(stored['OUTLOOK_MAILBOX_NAME'], 'HR Test')
        self.assertEqual(stored['OUTLOOK_TARGET_FOLDER'], 'Erledigt')
        self.assertEqual(stored['SPECIAL_CASES_URL'], 'https://wiki.example.invalid/spezial')
        self.assertEqual(self.app.config['HR_MAILBOX_EMAIL'], 'hr@example.invalid')
        from webapp.organisation import local_configuration
        from webapp.services.hr_workflow import setup_checks
        with self.app.test_request_context():
            self.assertEqual(local_configuration()['hr_email'], 'hr@example.invalid')
        checks = {name: ready for name, ready, _ in setup_checks(self.app.config, self.db)}
        self.assertTrue(checks['Absenderadresse von HR'])
        self.assertTrue(checks['Postfach in Outlook'])

        handoff = self.root / 'netz' / 'dossier'
        html = self.post(FOLDERS, handoff_folder=str(handoff), app_address='http://md.example.invalid:5050').get_data(as_text=True)
        self.assertIn('Ordner und Adresse gespeichert.', html)
        self.assertNotIn('nicht erreichbar', html)
        self.assertTrue(handoff.is_dir())
        self.assertEqual(self.app.config['DOSSIER_HANDOFF_ROOT'], str(handoff))
        self.assertEqual(self.app.config['PUBLIC_BASE_URL'], 'http://md.example.invalid:5050')
        self.assertEqual(self.stored()['DOSSIER_HANDOFF_ROOT'], str(handoff))

        self.post(SENDER, sender_email='hr@example.invalid', mailbox='HR Test', done_folder='')
        self.assertEqual(self.app.config['OUTLOOK_TARGET_FOLDER'], 'Mitarbeitenden-Dialog')
        self.start()
        for key, value in (('HR_MAILBOX_EMAIL', 'hr@example.invalid'), ('OUTLOOK_MAILBOX_NAME', 'HR Test'),
                           ('OUTLOOK_TARGET_FOLDER', 'Mitarbeitenden-Dialog'), ('DOSSIER_HANDOFF_ROOT', str(handoff)),
                           ('PUBLIC_BASE_URL', 'http://md.example.invalid:5050')):
            self.assertEqual(self.app.config[key], value, key)

    def test_empty_folder_means_the_apps_own_folder(self):
        self.post(FOLDERS, handoff_folder=str(self.root / 'eigen'), app_address='')
        html = self.post(FOLDERS, handoff_folder='', app_address='').get_data(as_text=True)
        default = str(self.root / 'data' / 'dossier_ready')
        self.assertEqual(self.app.config['DOSSIER_HANDOFF_ROOT'], default)
        self.assertEqual(self.stored()['DOSSIER_HANDOFF_ROOT'], '')
        self.assertIn(default, html)

    def test_unreachable_folder_is_saved_with_a_warning(self):
        real = Path.mkdir

        def unreachable(path, *args, **kwargs):
            if 'Dossier' in str(path):
                raise OSError('Netzlaufwerk fehlt')
            return real(path, *args, **kwargs)
        with patch.object(Path, 'mkdir', unreachable):
            html = self.post(FOLDERS, handoff_folder='Z:\\HR\\Dossier', app_address='').get_data(as_text=True)
        self.assertIn('Ordner und Adresse gespeichert.', html)
        self.assertIn('Der Personaldossier-Ausgang ist im Moment nicht erreichbar', html)
        self.assertEqual(self.app.config['DOSSIER_HANDOFF_ROOT'], 'Z:\\HR\\Dossier')
        self.assertTrue(self.app.config['DOSSIER_HANDOFF_STARTUP_ERROR'])
        self.assertEqual(self.stored()['DOSSIER_HANDOFF_ROOT'], 'Z:\\HR\\Dossier')
        self.post(FOLDERS, handoff_folder='', app_address='')
        self.assertEqual(self.app.config['DOSSIER_HANDOFF_STARTUP_ERROR'], '')

    def test_saves_from_several_threads_leave_a_whole_file(self):
        def save(index):
            with self.app.app_context():
                changes = {'OUTLOOK_MAILBOX_NAME': f'HR Test {index}'}
                setup_settings.save_section(self.app.config, 'sender', changes)
        threads = [threading.Thread(target=save, args=(i,)) for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(self.stored()['OUTLOOK_MAILBOX_NAME'].startswith('HR Test '))
        self.assertEqual([p.name for p in self.instance.glob('.md-*')], [])


class HrAccountTest(SetupFixture):
    def test_reads_values_but_cannot_change_them(self):
        self.sender()
        self.upload('review', self.templates['review'].read_bytes())
        self.login('hr_admin')
        html = self.page()
        self.assertIn('hr@example.invalid', html)
        self.assertIn('HR Test', html)
        self.assertIn('Ändern kann das Administrationskonto.', html)
        for form in ('name="sender_email"', 'name="handoff_folder"', 'name="template"', 'action="/einrichtung/'):
            self.assertNotIn(form, html)
        self.assertIn('name="mode"', html)
        org_before, word_before = self.org_file.read_bytes(), self.word_file.read_bytes()
        config_before = {key: self.app.config[key] for key in ('HR_MAILBOX_EMAIL', 'DOSSIER_HANDOFF_ROOT', 'WORD_TEMPLATE_PATHS')}
        responses = [self.client.post(SENDER, data={'csrf_token': self.csrf, 'sender_email': 'other@example.invalid'}),
                     self.client.post(FOLDERS, data={'csrf_token': self.csrf, 'handoff_folder': str(self.root / 'x')}),
                     self.client.post('/einrichtung/vorlagen/outlook', content_type='multipart/form-data',
                                      data={'csrf_token': self.csrf,
                                            'template': (io.BytesIO(self.templates['outlook'].read_bytes()), 'a.docx')}),
                     self.client.post('/einrichtung/vorlagen/feedback/mitgeliefert', data={'csrf_token': self.csrf})]
        self.assertEqual([r.status_code for r in responses], [403] * 4)
        self.assertEqual(self.org_file.read_bytes(), org_before)
        self.assertEqual(self.word_file.read_bytes(), word_before)
        self.assertEqual({key: self.app.config[key] for key in config_before}, config_before)
        self.post('/ruecklaeufe/regeln/stufe', mode='propose')
        from webapp.services import return_decisions
        self.assertEqual(return_decisions.mode(self.db), 'propose')

    def test_admin_post_needs_the_page_token(self):
        response = self.client.post(SENDER, data={'sender_email': 'other@example.invalid'})
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.stored())


class InvalidInputTest(SetupFixture):
    def test_nothing_is_written_and_the_message_names_no_key(self):
        self.sender()
        before = self.org_file.read_bytes()
        cases = [(SENDER, {'sender_email': 'hr.example.invalid', 'mailbox': 'HR Test'}, 'Absenderadresse von HR'),
                 (FOLDERS, {'handoff_folder': 'dossier/ablage', 'app_address': ''}, 'Personaldossier-Ausgang'),
                 (FOLDERS, {'handoff_folder': '', 'app_address': 'https://user:geheim@md.example.invalid'}, 'Adresse der App'),
                 (SENDER, {'sender_email': 'hr@example.invalid', 'mailbox': 'HR\nTest'}, 'Postfach in Outlook')]
        for url, data, label in cases:
            with self.subTest(data=data):
                html = self.post(url, **data).get_data(as_text=True)
                self.assertIn(label + ':', html)
                for name in KEY_NAMES:
                    self.assertNotIn(name, html)
                self.assertEqual(self.org_file.read_bytes(), before)
        self.assertEqual(self.app.config['HR_MAILBOX_EMAIL'], 'hr@example.invalid')
        self.assertEqual(self.app.config['DOSSIER_HANDOFF_ROOT'], str(self.root / 'data' / 'dossier_ready'))


class EnvironmentTest(SetupFixture):
    def test_value_given_by_operations_is_locked(self):
        self.start(MD_HR_MAILBOX_EMAIL='betrieb@example.invalid')
        html = self.page()
        # Shown as text with its reason, not as a field; the other fields stay changeable.
        self.assertIn('betrieb@example.invalid <span class="detail-text">· Vom Betrieb vorgegeben.</span>', html)
        self.assertNotIn('name="sender_email"', html)
        self.assertIn('name="mailbox"', html)
        self.sender(sender_email='other@example.invalid', mailbox='HR Test')
        self.assertNotIn('HR_MAILBOX_EMAIL', self.stored())
        self.assertEqual(self.stored()['OUTLOOK_MAILBOX_NAME'], 'HR Test')
        self.assertEqual(self.app.config['HR_MAILBOX_EMAIL'], 'betrieb@example.invalid')

    def test_file_value_is_not_overwritten_when_operations_decide(self):
        self.org_file.write_text(json.dumps({'DOSSIER_HANDOFF_ROOT': str(self.root / 'datei')}), encoding='utf-8')
        self.start(MD_ROBOT_INPUT_ROOT=str(self.root / 'robot'))
        self.post(FOLDERS, handoff_folder=str(self.root / 'anders'), app_address='')
        self.assertEqual(self.stored()['DOSSIER_HANDOFF_ROOT'], str(self.root / 'datei'))
        self.assertEqual(self.app.config['DOSSIER_HANDOFF_ROOT'], str(self.root / 'robot'))

    def test_given_location_of_the_template_list_is_explained(self):
        listed = self.root / 'betrieb' / 'vorlagen.json'
        self.start(MD_WORD_CONFIG=str(listed))
        self.assertIn('Wo die Liste der Vorlagen liegt, ist vom Betrieb vorgegeben', self.page())
        self.upload('review', self.templates['review'].read_bytes())
        self.assertEqual(self.app.config['WORD_TEMPLATE_PATHS']['review'], str(self.instance / 'vorlagen' / 'review.docx'))
        self.assertTrue(listed.is_file())


class TemplateTest(SetupFixture):
    def state(self):
        return (self.word_file.read_bytes() if self.word_file.exists() else None,
                {p.name: p.read_bytes() for p in (self.instance / 'vorlagen').glob('*')} if (self.instance / 'vorlagen').exists() else {},
                dict(self.app.config['WORD_TEMPLATE_PATHS']))

    def test_valid_upload_is_stored_under_a_fixed_name_and_used_at_once(self):
        raw = self.templates['review'].read_bytes()
        html = self.upload('review', raw, 'Meine Vorlage 2026.docx').get_data(as_text=True)
        self.assertIn('Vorlage «Rückblick» hinterlegt.', html)
        target = self.instance / 'vorlagen' / 'review.docx'
        self.assertEqual(target.read_bytes(), raw)
        self.assertEqual(self.app.config['WORD_TEMPLATE_PATHS']['review'], str(target))
        self.assertEqual(self.stored(self.word_file), {'templates': {'review': 'vorlagen/review.docx'}})
        self.assertIn('Hinterlegt, Stand', html)
        self.assertNotIn('Meine Vorlage', html)
        self.start()
        self.assertEqual(self.app.config['WORD_TEMPLATE_PATHS']['review'], str(target))

    def test_refused_files_change_nothing(self):
        self.upload('review', self.templates['review'].read_bytes())
        before = self.state()
        not_word = io.BytesIO()
        with ZipFile(not_word, 'w') as archive:
            archive.writestr('content.xml', '<x/>')
        cases = [('review.pdf', self.templates['review'].read_bytes(), 'Endung .docx'),
                 ('review.docx', b'kein Word', 'kein Word-Dokument'),
                 ('review.docx', not_word.getvalue(), 'kein Word-Dokument'),
                 ('../review.docx', self.templates['review'].read_bytes(), 'Endung .docx'),
                 ('..\\..\\review.docx', self.templates['review'].read_bytes(), 'Endung .docx'),
                 ('review.docx', self.templates['outlook'].read_bytes(), 'passt nicht als Vorlage «Rückblick»')]
        for filename, content, message in cases:
            with self.subTest(filename=filename, message=message):
                html = self.upload('review', content, filename).get_data(as_text=True)
                self.assertIn(message, html)
                self.assertEqual(self.state(), before)
        with patch.object(setup_settings, 'MAX_TEMPLATE_BYTES', 100):
            html = self.upload('review', self.templates['review'].read_bytes()).get_data(as_text=True)
        self.assertIn('zu gross', html)
        self.assertEqual(self.state(), before)
        self.assertFalse((self.instance / 'review.docx').exists())
        self.assertFalse((self.root / 'review.docx').exists())

    def test_optional_template_goes_back_to_the_shipped_one(self):
        self.assertIn('Mitgelieferte Vorlage', self.page())
        self.upload('feedback', self.templates['feedback'].read_bytes())
        own = self.instance / 'vorlagen' / 'feedback.docx'
        self.assertEqual(self.app.config['WORD_TEMPLATE_PATHS']['feedback'], str(own))
        self.assertIn('Mitgelieferte Vorlage verwenden', self.page())
        html = self.post('/einrichtung/vorlagen/feedback/mitgeliefert').get_data(as_text=True)
        self.assertIn('gilt wieder die mitgelieferte Vorlage', html)
        self.assertNotIn('feedback', self.app.config['WORD_TEMPLATE_PATHS'])
        self.assertEqual(self.stored(self.word_file), {'templates': {}})
        self.assertFalse(own.exists())
        self.assertNotIn('Mitgelieferte Vorlage verwenden', html)
        self.assertEqual(self.post('/einrichtung/vorlagen/review/mitgeliefert').status_code, 404)

    def test_damaged_list_is_kept_as_copy_and_valid_entries_stay(self):
        self.word_file.write_text(json.dumps({'templates': {'outlook': str(self.templates['outlook']), 'unbekannt': 'x.docx'},
                                              'hinweis': 'bleibt'}), encoding='utf-8')
        self.start()
        self.assertTrue(self.app.config['WORD_CONFIG_ERROR'])
        self.assertIn('Die Liste der Vorlagen ist beschädigt', self.page())
        self.upload('review', self.templates['review'].read_bytes())
        self.assertEqual(self.stored(self.word_file), {'templates': {'outlook': str(self.templates['outlook']),
                                                                     'review': 'vorlagen/review.docx'}, 'hinweis': 'bleibt'})
        copies = list(self.instance.glob('word_config.kopie-*.json'))
        self.assertEqual(len(copies), 1)
        self.assertIn('unbekannt', copies[0].read_text(encoding='utf-8'))
        self.assertEqual(self.app.config['WORD_CONFIG_ERROR'], '')
        self.assertEqual(set(self.app.config['WORD_TEMPLATE_PATHS']), {'outlook', 'review'})
        self.assertNotIn('beschädigt', self.page())

    def test_new_template_makes_a_prepared_basis_outdated(self):
        from webapp.services.word_dispatch import _hash
        self.upload('review', self.templates['review'].read_bytes())
        before = _hash(self.app.config['WORD_TEMPLATE_PATHS']['review'])
        changed = self.root / 'quelle' / 'review2.docx'
        synthetic_template(changed, 'rb')
        with ZipFile(changed, 'a') as archive:
            archive.writestr('word/extra.xml', '<neu/>')
        self.upload('review', changed.read_bytes())
        self.assertNotEqual(_hash(self.app.config['WORD_TEMPLATE_PATHS']['review']), before)
        self.assertIn('noch nicht versendete Unterlagen als veraltet', self.page())


class WriteFailureTest(SetupFixture):
    def test_failed_write_keeps_config_and_says_what_to_do(self):
        self.sender()
        before = self.org_file.read_bytes()
        with patch('webapp.services.setup_settings.os.replace', side_effect=PermissionError('read-only')), \
                self.assertLogs('webapp.services.setup_settings', 'WARNING') as logs:
            html = self.sender(sender_email='neu@example.invalid').get_data(as_text=True)
            upload = self.upload('review', self.templates['review'].read_bytes()).get_data(as_text=True)
        self.assertIn(setup_settings.WRITE_FAILED, html)
        self.assertIn(setup_settings.WRITE_FAILED, upload)
        self.assertEqual(self.org_file.read_bytes(), before)
        self.assertEqual(self.app.config['HR_MAILBOX_EMAIL'], 'hr@example.invalid')
        self.assertNotIn('review', self.app.config['WORD_TEMPLATE_PATHS'])
        self.assertFalse(self.word_file.exists())
        self.assertFalse((self.instance / 'vorlagen' / 'review.docx').exists())
        self.assertEqual(list(self.instance.rglob('.md-*')), [])
        for line in logs.output:
            self.assertNotIn(str(self.root), line)
            self.assertNotIn('example.invalid', line)
            self.assertNotIn('.json', line)

    def test_template_replace_failure_restores_the_list(self):
        self.upload('review', self.templates['review'].read_bytes())
        before = self.word_file.read_bytes()
        real = os.replace

        def fail_for_templates(source, target):
            if str(target).endswith('.docx'):
                raise PermissionError('in use')
            return real(source, target)
        with patch('webapp.services.setup_settings.os.replace', side_effect=fail_for_templates), self.assertLogs(
                'webapp.services.setup_settings', 'WARNING'):
            html = self.upload('outlook', self.templates['outlook'].read_bytes()).get_data(as_text=True)
        self.assertIn(setup_settings.WRITE_FAILED, html)
        self.assertEqual(self.word_file.read_bytes(), before)
        self.assertNotIn('outlook', self.app.config['WORD_TEMPLATE_PATHS'])


class AuditTest(SetupFixture):
    def test_audit_names_section_and_account_only(self):
        with self.assertNoLogs(level='INFO'):
            self.sender()
            self.post(FOLDERS, handoff_folder=str(self.root / 'netz'), app_address='')
            self.upload('review', self.templates['review'].read_bytes(), 'Vorlage Muster.docx')
        rows = self.db.execute("SELECT user_id,object_type,object_id,details_json FROM audit_log WHERE action='setup_changed' ORDER BY id").fetchall()
        self.assertEqual([(r['object_type'], r['object_id']) for r in rows],
                         [('setup', 'sender'), ('setup', 'folders'), ('setup', 'templates')])
        self.assertEqual({r['user_id'] for r in rows}, {self.users['system_admin']})
        details = ' '.join(r['details_json'] for r in rows)
        for value in ('example.invalid', 'HR Test', str(self.root), 'Muster', '.docx', 'netz'):
            self.assertNotIn(value, details)


class PageTest(SetupFixture):
    def stand(self, html):
        # The head of the page with «Zu tun» or «Nichts zu tun», up to «Alle Voraussetzungen anzeigen».
        return html[html.index('id="stand"'):html.index('Alle Voraussetzungen anzeigen', html.index('id="stand"'))]

    def test_only_missing_points_are_listed(self):
        self.post(SENDER, sender_email='hr@example.invalid', mailbox='')
        stand = self.stand(self.page())
        self.assertIn('Postfach in Outlook', stand)
        self.assertIn('Vorlage Rückblick', stand)
        self.assertNotIn('Absenderadresse von HR', stand)
        self.assertNotIn('Vorbereitung', stand)
        self.assertNotIn('Alles eingerichtet.', stand)

    def test_complete_setup_says_so_and_names_no_file_or_key(self):
        self.db.execute('''INSERT INTO sap_imports(original_filename,stored_filename,sha256,imported_at,row_count,
            employee_count,reporting_line_count) VALUES ('sap.xlsx','sap.xlsx','0','2026-12-01',1,1,0)''')
        self.db.commit()
        Path(self.app.config['BACKUP_ROOT'], 'MD_Backup_test.zip').write_bytes(b'zip')
        self.sender()
        for kind in ('review', 'outlook', 'probation'):
            self.upload(kind, self.templates[kind].read_bytes())
        html = self.page()
        self.assertIn('Alles eingerichtet.', self.stand(html))
        self.assertIn('Alle Voraussetzungen anzeigen', html)
        for name in KEY_NAMES:
            self.assertNotIn(name, html)
        self.assertNotIn('ß', html)
        for anchor in ('id="absender"', 'id="ordner"', 'id="vorlagen"', 'id="ruecklaeufe-regeln"'):
            self.assertIn(anchor, html)

    def test_other_pages_point_to_the_setup_page(self):
        for url in ('/administration', '/ruecklaeufe'):
            with self.subTest(url=url):
                html = self.client.get(url, follow_redirects=True).get_data(as_text=True)
                for name in KEY_NAMES:
                    self.assertNotIn(name, html)


if __name__ == '__main__':
    unittest.main()
