"""Übungsmodus für den Bedientest (``HR_PRACTICE``, Paket ``uebung``).

Erfundene Personen und synthetische Dokumente; Outlook ist in jedem Test durch eine
Falle ersetzt, die jeden COM-Zugriff festhält. Der Durchgang löst die acht Aufgaben
über die echten Routen wie ein Browser (``tests/test_end_to_end_walkthrough.py``).
"""
from __future__ import annotations

from datetime import date
import importlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

from flask import Flask

import run_uebung
from tests.test_date_format import iso_dates
from tests.test_end_to_end_walkthrough import WalkthroughBrowser
from tests.test_terms import replaced_terms
from uebung import bestand, dateien
from uebung.app import create_practice_app, new_directory
from webapp import create_app
from webapp.adapters import outlook
from webapp.db import get_db
from webapp.organisation import DEFAULTS

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 18)
BAND = 'ÜBUNG · erfundene Personen.'


class ComTrap:
    """Stellt ``win32com.client`` und ``pythoncom`` bereit und hält jeden Aufruf fest."""

    def __init__(self):
        self.calls = []

    def _record(self, name, *, fail=True):
        def call(*args, **kwargs):
            self.calls.append(name)
            if fail:
                raise RuntimeError(f'COM-Falle: {name} aufgerufen')
        return call

    def modules(self):
        client = types.ModuleType('win32com.client')
        client.Dispatch = self._record('win32com.client.Dispatch')
        package = types.ModuleType('win32com')
        package.client = client
        pythoncom = types.ModuleType('pythoncom')
        # Recorded without failing, so that the path reaches Dispatch as with a real Outlook.
        pythoncom.CoInitialize = self._record('pythoncom.CoInitialize', fail=False)
        pythoncom.CoUninitialize = self._record('pythoncom.CoUninitialize', fail=False)
        return {'win32com': package, 'win32com.client': client, 'pythoncom': pythoncom}

    def install(self, case: unittest.TestCase):
        active = patch.dict(sys.modules, self.modules())
        active.start()
        case.addCleanup(active.stop)
        return self


class PracticeFixture:
    """Ein frischer Übungsbestand je Test in einem temporären Ordner."""

    def build(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.trap = ComTrap().install(self)
        self.app = create_practice_app(self.root / 'uebung', today=TODAY, testing=True)
        self.outlook = self.app.config['OUTLOOK_STAND_IN']
        self.browser = WalkthroughBrowser(self.app.test_client())

    def query(self, sql, parameters=()):
        with self.app.app_context():
            return [dict(row) for row in get_db().execute(sql, parameters)]

    def scalar(self, sql, parameters=()):
        return self.query(sql, parameters)[0] if self.query(sql, parameters) else None

    def practice_mails(self):
        return [record for record in self.outlook.sent() if record['phase'] == 'uebung']


class BuildTest(PracticeFixture, unittest.TestCase):
    def setUp(self):
        self.build()

    def test_cycle_year_and_new_entry_fit_every_month_of_a_start(self):
        # From October the running year is reviewed, before that the year before.
        self.assertEqual([bestand.review_year(date(2027, month, 15)) for month in (1, 6, 9, 10, 12)],
                         [2026, 2026, 2026, 2027, 2027])
        # The new person entered within the review year, so that her documents are never held back.
        for month in range(1, 13):
            today = date(2027, month, 15)
            entry = date.fromisoformat(bestand.new_entry(today))
            self.assertEqual(entry.year, bestand.review_year(today), month)
            self.assertLess(entry, today, month)

    def test_stock_is_invented_and_in_the_middle_of_a_cycle(self):
        people = self.query('SELECT pn,email FROM employees ORDER BY pn')
        self.assertEqual(len(people), 25)
        self.assertTrue(all(row['pn'].startswith('900') for row in people))
        self.assertTrue(all(row['email'].endswith('@example.invalid') for row in people if row['email']))
        self.assertEqual([row['pn'] for row in people if not row['email']], [bestand.BEN.pn])
        cycle = self.query('SELECT * FROM cycles')[0]
        self.assertEqual((cycle['review_year'], cycle['review_due_date'], cycle['outlook_due_date']),
                         (2026, '2026-12-08', '2027-01-08'))
        # The main dispatch went to the four managers with an address, through the real dispatch run.
        earlier = [record for record in self.outlook.sent() if record['phase'] == 'bestand']
        self.assertEqual(sorted(record['empfaenger'] for record in earlier),
                         [person.address for person in (bestand.EVA, bestand.IDA, bestand.LUCA, bestand.NORA)])
        self.assertEqual(self.practice_mails(), [])
        self.assertEqual(len(self.query("SELECT id FROM hr_dispatch_runs WHERE finished_at<>''")), 1)
        # Part of the returns is taken over; ten mails wait in the practice inbox.
        complete = self.query("SELECT COUNT(*) AS n FROM document_obligations WHERE status='complete'")[0]['n']
        self.assertEqual(complete, len(bestand.EARLIER_RETURNS))
        waiting = [mail for mail in self.outlook.inbox_mails() if mail['ordner'] == 'Posteingang']
        self.assertEqual(len(waiting), 10)
        self.assertTrue((self.root / 'uebung' / bestand.NEW_SAP_FILE).is_file())
        self.assertEqual(self.trap.calls, [])

    def test_existing_directory_is_refused(self):
        existing = self.root / 'vorhanden'
        existing.mkdir()
        (existing / 'uebung.sqlite3').write_text('nicht anfassen', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            create_practice_app(existing, today=TODAY, testing=True)
        self.assertEqual((existing / 'uebung.sqlite3').read_text(encoding='utf-8'), 'nicht anfassen')
        self.assertEqual(sorted(path.name for path in existing.iterdir()), ['uebung.sqlite3'])
        # A new start always picks a new folder.
        first = new_directory(self.root)
        first.mkdir()
        self.assertNotEqual(new_directory(self.root, now=None), first)

    def test_no_production_setting_is_read(self):
        production = self.root / 'produktion'
        production.mkdir()
        organisation = production / 'organisation.json'
        organisation.write_text(json.dumps({'HR_MAILBOX_EMAIL': 'echt@produktion.invalid'}), encoding='utf-8')
        word = production / 'word_config.json'
        word.write_text('{', encoding='utf-8')
        environment = {'MD_ORG_CONFIG': str(organisation), 'MD_WORD_CONFIG': str(word),
                       'MD_HR_MAILBOX_EMAIL': 'echt@produktion.invalid', 'MD_SECRET_KEY': 'produktion',
                       'MD_DOSSIER_HANDOFF_ROOT': str(production / 'ausgang'), 'MD_OUTLOOK_MAILBOX': 'Echt'}
        reads = []
        real_open = Path.read_text

        def watched(path, *args, **kwargs):
            reads.append(Path(path).resolve())
            return real_open(path, *args, **kwargs)

        with patch.dict(os.environ, environment), patch.object(Path, 'read_text', watched):
            app = create_practice_app(self.root / 'zweite', today=TODAY, testing=True)
        self.assertFalse([path for path in reads if production in path.parents])
        directory = (self.root / 'zweite').resolve()
        self.assertEqual(app.config['HR_MAILBOX_EMAIL'], bestand.HR_MAILBOX)
        self.assertEqual(app.config['OUTLOOK_MAILBOX_NAME'], 'HR-Übungspostfach')
        self.assertNotEqual(app.config['SECRET_KEY'], 'produktion')
        for key in ('DATABASE', 'STORAGE_ROOT', 'BACKUP_ROOT', 'DOSSIER_HANDOFF_ROOT', 'WORD_CONFIG_PATH',
                    '_ORG_CONFIG_PATH'):
            self.assertIn(directory, Path(app.config[key]).resolve().parents, key)
        for path in app.config['WORD_TEMPLATE_PATHS'].values():
            self.assertIn(directory, Path(path).resolve().parents)
        self.assertEqual(app.config['_ORG_ENV_OVERRIDES'], [])
        self.assertFalse(app.config['WORD_CONFIG_ENV_OVERRIDE'])
        self.assertFalse((production / 'ausgang').exists())

    def test_band_on_every_page_and_practice_pages(self):
        for path in ('/start', '/durchlauf', '/ruecklaeufe', '/mitarbeitende', '/uebung'):
            page = self.browser.open(path)
            self.assertIn(BAND, self.browser.text(), path)
            self.assertIn('Mails werden nicht versendet, sondern nur im Übungs-Postausgang abgelegt.',
                          self.browser.text())
            self.assertIn('href="/uebung"', page.html)
        pages = {'/uebung': 'Übung für den Bedientest', '/uebung/aufgaben': 'Aufgabenblatt',
                 '/uebung/beobachtungsbogen': 'Beobachtungsbogen', '/uebung/postausgang': 'Übungs-Postausgang',
                 '/uebung/stand': 'Stand der Aufgaben'}
        for path, heading in pages.items():
            page = self.browser.open(path)
            self.assertIn(heading, page.headings, path)
            self.assertEqual(replaced_terms(page.html), [], path)
            self.assertEqual(iso_dates(page.html), [], path)
            self.assertNotIn('\u00df', self.browser.text(), path)
        text = self.browser.open('/uebung/aufgaben') and self.browser.text()
        self.assertIn('Von der SAP-Stelle hast du eine neue Liste mit den Personaldaten erhalten: die Datei '
                      'Personaldaten_neu.xlsx im Übungsordner. Bring die App auf den neuen Stand und erledige, was die '
                      'App danach von dir wissen will.', text)
        self.assertIn('Mira Steiner ruft an: «Ist mein Rückblick bei HR angekommen? Und wer führt meinen Ausblick?» '
                      'Notiere deine Antwort.', text)
        self.assertEqual(self.browser.page.html.count('uebung-page'), 8)
        index = self.browser.open('/uebung')
        self.assertIn(str((self.root / 'uebung' / bestand.NEW_SAP_FILE).resolve()), self.browser.text())
        download = self.app.test_client().get('/uebung/datei')
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.data, (self.root / 'uebung' / bestand.NEW_SAP_FILE).read_bytes())
        self.assertIn('/uebung/stand', index.html)
        # The normal app links to the practice page only, never to the state of the tasks.
        self.browser.open('/start')
        self.assertNotIn('/uebung/stand', self.browser.page.html)
        observation = self.browser.open('/uebung/beobachtungsbogen') and self.browser.text()
        for words in ('Testperson (Kürzel, kein Name)', 'ohne Hilfe', 'mit einem Hinweis', 'nicht gelöst',
                      'Wo gestockt oder falsch abgebogen?', 'Wörter, die nicht verstanden wurden', 'Zitat',
                      'Wie leicht war das?', 'Was war am schwierigsten?', 'Was hat dich überrascht?',
                      'Was hat gefehlt?'):
            self.assertIn(words, observation)

    def test_other_addresses_are_refused(self):
        client = self.app.test_client()
        for path in ('/uebung', '/start'):
            self.assertEqual(client.get(path, environ_base={'REMOTE_ADDR': '10.0.0.5'}).status_code, 403)
            self.assertEqual(client.get(path, environ_base={'REMOTE_ADDR': '127.0.0.1'}).status_code, 200)

    def test_session_cookie_does_not_replace_that_of_the_real_app(self):
        # Cookies are shared between ports of one host: the practice must not write the cookie «session».
        response = self.app.test_client().get('/start')
        names = [header.split('=', 1)[0] for header in response.headers.getlist('Set-Cookie')]
        self.assertEqual(names, ['md_uebung_session'])


class WatchedFolderTest(unittest.TestCase):
    """A synchronised or scanned folder locks a file just written for a moment (Windows: «Invalid argument»)."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        pause = patch.object(dateien, 'PAUSE', 0)
        pause.start()
        self.addCleanup(pause.stop)

    def test_a_write_refused_at_first_is_tried_again(self):
        target = self.root / 'datei.bin'
        real, calls = Path.write_bytes, []

        def refused_twice(path, content):
            calls.append(path.name)
            if len(calls) <= 2:
                raise OSError(22, 'Invalid argument')
            return real(path, content)

        with patch.object(Path, 'write_bytes', refused_twice):
            dateien.write_bytes(target, b'inhalt')
        self.assertEqual((calls, target.read_bytes()), (['datei.bin'] * 3, b'inhalt'))

    def test_a_write_refused_every_time_fails_with_the_error(self):
        with patch.object(Path, 'write_bytes', side_effect=OSError(22, 'Invalid argument')) as write:
            with self.assertRaises(OSError):
                dateien.write_bytes(self.root / 'datei.bin', b'inhalt')
        self.assertEqual(write.call_count, dateien.ATTEMPTS)

    def test_templates_are_written_once_and_never_opened_again_while_building(self):
        # Writing a template, reading it back and overwriting it failed on a workstation (third file).
        from uebung.dokumente import write_templates
        opened, real = [], io.open

        def watched(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)) and str(self.root) in str(file):
                opened.append(Path(file).name)
            return real(file, *args, **kwargs)

        with patch('io.open', watched):
            paths = write_templates(self.root / 'vorlagen')
        self.assertEqual(sorted(opened), ['outlook.docx', 'probation.docx', 'review.docx'])
        for kind, path in paths.items():
            with zipfile.ZipFile(path) as archive:
                self.assertIn('word/document.xml', archive.namelist(), kind)

    def test_stock_builds_although_every_file_is_refused_once(self):
        refused, real = set(), Path.write_bytes

        def refused_once(path, content):
            if path not in refused:
                refused.add(path)
                raise OSError(22, 'Invalid argument')
            return real(path, content)

        with patch.object(Path, 'write_bytes', refused_once):
            app = create_practice_app(self.root / 'uebung', today=TODAY, testing=True)
        self.assertTrue((self.root / 'uebung' / bestand.NEW_SAP_FILE).is_file())
        self.assertEqual(len(app.config['OUTLOOK_STAND_IN'].inbox_mails()), 18)


class WithoutPracticeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.trap = ComTrap().install(self)

    def app(self, **settings):
        with patch('webapp.organisation.load_organisation', return_value=dict(DEFAULTS)):
            return create_app({'TESTING': True, 'SECRET_KEY': 'test', 'AUTH_DISABLED': True, **settings},
                              instance_path=str(self.root / 'instance'))

    def test_practice_pages_do_not_exist_and_no_band(self):
        app = self.app()
        client = app.test_client()
        for path in ('/uebung', '/uebung/aufgaben', '/uebung/beobachtungsbogen', '/uebung/postausgang',
                     '/uebung/stand', '/uebung/datei'):
            self.assertEqual(client.get(path).status_code, 404, path)
        self.assertNotIn(BAND, client.get('/start').get_data(as_text=True))

    def test_adapters_reach_outlook_as_before(self):
        attachment = self.root / 'a.pdf'
        attachment.write_bytes(b'%PDF')
        mail = dict(sender_email='hr@example.invalid', recipient_email='fk@example.invalid', subject='Test',
                    body_html='<p>Test</p>', attachments=[attachment])
        with self.app().app_context():
            with self.assertRaises(outlook.OutlookUnavailableError):
                outlook.OutlookDraftAdapter().send_encrypted(**mail)
            with self.assertRaises(outlook.OutlookUnavailableError):
                outlook.OutlookInboxAdapter().read_messages(mailbox_name='HR')
        self.assertIn('win32com.client.Dispatch', self.trap.calls)
        self.assertEqual(self.trap.calls[0], 'pythoncom.CoInitialize')

    def test_practice_without_stand_in_stops_before_outlook(self):
        attachment = self.root / 'a.pdf'
        attachment.write_bytes(b'%PDF')
        mail = dict(sender_email='hr@example.invalid', recipient_email='fk@example.invalid', subject='Test',
                    body_html='<p>Test</p>', attachments=[attachment])
        message = 'kein Übungs-Postausgang hinterlegt'
        with self.app(HR_PRACTICE=True).app_context():
            for call in (lambda: outlook.OutlookDraftAdapter().send_encrypted(**mail),
                         lambda: outlook.OutlookDraftAdapter().create_encrypted_draft(**mail),
                         lambda: outlook.OutlookInboxAdapter().read_messages(mailbox_name='HR'),
                         lambda: outlook.OutlookInboxAdapter().move_message(mailbox_name='HR', entry_id='1',
                                                                            target_folder='MD')):
                with self.assertRaisesRegex(outlook.OutlookUnavailableError, message):
                    call()
            with self.assertRaisesRegex(outlook.ForwardNotSubmittedError, message):
                outlook.OutlookInboxAdapter().forward_for_processing(
                    mailbox_name='HR', entry_id='1', recipient_email='hr@example.invalid', subject='S',
                    body_text='T', attachment_indices=[1], attachment_manifest=[], token='x')
        # The switch in the environment alone blocks as well, even without an app.
        with patch.dict(os.environ, {'HR_PRACTICE': '1'}):
            with self.assertRaisesRegex(outlook.OutlookUnavailableError, message):
                outlook.OutlookDraftAdapter().send_encrypted(**mail)
        self.assertEqual(self.trap.calls, [])

    def test_practice_import_needs_no_pytest(self):
        fresh = [name for name in sys.modules
                 if name == 'run_uebung' or name.split('.')[0] in ('uebung', 'tests')]
        with patch.dict(sys.modules, {'pytest': None}):
            for name in fresh:
                del sys.modules[name]
            for name in ('uebung.app', 'uebung.dokumente', 'uebung.routes', 'run_uebung'):
                importlib.import_module(name)

    def test_launcher_builds_a_fresh_folder_only_for_this_device(self):
        batch = (ROOT / 'MD-Uebung.bat').read_bytes()
        batch.decode('ascii')
        self.assertIn(b'set "HR_PRACTICE=1"', batch)
        self.assertIn(b'run_uebung.py --port 5055', batch)
        trap = ComTrap().install(self)
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ), \
                patch.object(sys, 'argv', ['run_uebung.py', '--ordner', temporary, '--nur-aufbauen']):
            os.environ.pop('HR_PRACTICE', None)
            self.assertEqual(run_uebung.main(), 0)
            folders = list(Path(temporary).iterdir())
            self.assertEqual(len(folders), 1)
            self.assertTrue((folders[0] / 'uebung.sqlite3').exists())
            self.assertTrue((folders[0] / bestand.NEW_SAP_FILE).exists())
        self.assertEqual(trap.calls, [])
        from uebung.app import HOST, PORT
        self.assertEqual((HOST, PORT), ('127.0.0.1', 5055))


class StandInTest(unittest.TestCase):
    def test_stand_in_records_mail_and_answers_like_outlook(self):
        from uebung.outlook import PracticeOutlook
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        attachment = root / 'Unterlagen.zip'
        attachment.write_bytes(b'zip')
        stand_in = PracticeOutlook(root)
        app = Flask(__name__)
        app.config.update(HR_PRACTICE=True, OUTLOOK_STAND_IN=stand_in)
        with app.app_context():
            result = outlook.OutlookDraftAdapter().send_encrypted(
                sender_email='hr@example.invalid', recipient_email='fk@example.invalid', subject='Betreff',
                body_html='<p>Hallo</p><p>Text</p>', attachments=[attachment])
            draft = outlook.OutlookDraftAdapter().create_encrypted_draft(
                sender_email='hr@example.invalid', recipient_email='fk@example.invalid', subject='Entwurf',
                body_html='x', attachments=[])
        self.assertTrue(result.encryption_flag_verified)
        self.assertNotEqual(result.entry_id, draft.entry_id)
        records = stand_in.sent()
        self.assertEqual([(r['art'], r['empfaenger'], r['betreff'], r['anhaenge']) for r in records],
                         [('gesendet', 'fk@example.invalid', 'Betreff', ['Unterlagen.zip']),
                          ('Entwurf', 'fk@example.invalid', 'Entwurf', [])])
        self.assertEqual(records[0]['text'], 'Hallo\nText')


class WalkthroughTest(PracticeFixture, unittest.TestCase):
    """Alle acht Aufgaben über die echten Routen; danach Stand und Übungs-Postausgang."""

    def setUp(self):
        self.build()

    def stand(self):
        page = self.browser.open('/uebung/stand')
        return {int(number): state for number, state in
                re.findall(r'id="aufgabe-(\d)">.*?class="state-tag[^"]*">(erreicht|offen|mündlich)</span>', page.html, re.S)}

    def test_all_eight_tasks_through_the_real_pages(self):
        b = self.browser
        self.assertEqual(self.stand(), {1: 'offen', 2: 'offen', 3: 'offen', 4: 'offen', 5: 'offen',
                                        6: 'mündlich', 7: 'offen', 8: 'offen'})

        b.step = '1 Neue Personaldaten'
        b.open('/start')
        b.click('Durchlauf')
        b.click('Stammdaten-Abgleich')
        data = (self.root / 'uebung' / bestand.NEW_SAP_FILE).read_bytes()
        b.submit('Hochladen und Eindeutiges übernehmen', files={'sap_file': [(bestand.NEW_SAP_FILE, data)]})
        b.expect('Übernommen: 22 unverändert, 1 geändert, 1 neu.' in b.text(), 'new person and change taken over')
        b.expect('1 neue Person in den laufenden Durchlauf aufgenommen. Ihre Unterlagen stehen beim Versand bereit.'
                 in b.text(), 'the app takes up the new person and says so')
        b.expect('Marco Schmid' in b.text() and 'Elena Wyss' in b.text(), 'two decisions are shown')
        decided = 0
        while any('Entscheid übernehmen' in (button.text or '') for form in b.page.forms for button in form.buttons):
            b.submit('Entscheid übernehmen')
            decided += 1
            b.expect(decided < 6, 'the decisions must come to an end')
        b.expect(decided >= 2, f'at least two real decisions, found {decided}')
        self.assertEqual(self.scalar("SELECT manager_pn FROM reporting_lines WHERE employee_pn=? "
                                     "ORDER BY sap_import_id DESC LIMIT 1", (bestand.LEA.pn,))['manager_pn'],
                         bestand.EVA.pn)
        self.assertIsNotNone(self.scalar('SELECT pn FROM employees WHERE pn=?', (bestand.NINA.pn,)))
        b.click('Durchlauf')
        b.expect('Von der App aufgenommen' in b.text() and 'Nina Neu' in b.text(),
                 'the new person is listed as taken up by the app')
        b.expect('Alle 1 in den Durchlauf aufnehmen' not in b.text(), 'nothing is left to take up by hand')
        self.assertEqual(self.stand()[1], 'erreicht')

        b.step = '2 Unterlagen versenden'
        b.open('/durchlauf')
        b.click('Versand')
        b.expect('Ben Graf · 8 Unterlagen' in b.text(), 'Ben Graf is held without a mail address')
        b.expect('Keine Mailadresse der Führungskraft' in b.text(), 'the reason is shown')
        b.submit('Jetzt senden')
        b.expect(any('Versand beendet.' in message for message in b.page.messages), 'the dispatch must finish')
        self.assertEqual(self.stand()[2], 'erreicht')

        b.step = '3 Posteingang'
        b.click('Eingänge')
        # The tab never claims «0 offen» before the mailbox is read; it says when it was read last.
        with self.app.app_context():
            from webapp.services import intake_views
            from webapp.services.mail_schedule import schedule_state
            mail_tab = intake_views.tabs(get_db(), intake_views.counts(get_db()), schedule_state(get_db()))[2][2]
        b.expect(mail_tab.startswith('gelesen '), f'the mailbox tab tells when it was read: {mail_tab}')
        b.click('Postfach ' + mail_tab)
        b.submit('Postfach jetzt lesen')
        b.expect(any('Postfach gelesen: 10 Mails.' in message for message in b.page.messages),
                 'all ten mails are read')
        b.click('Dokumente prüfen 2 offen')
        b.expect('Personalnummer nicht im Bestand' in b.text(), 'the unknown personnel number is an exception')
        b.expect('Gesamtbeurteilung nicht ausgefüllt' in b.text(), 'the missing rating is to be asked for')
        # A mistyped number: the line proposes the one person with the name on the form.
        b.expect('Ist das Dokument von Alex Huber (Personalnummer 900005)?' in b.text(), 'the line proposes Alex Huber')
        b.submit('Ja, ist Alex Huber')
        # The page would take it over by itself after a few seconds; this browser has no JavaScript.
        b.expect('Geklärt: Rückblick' in b.text() and 'Alex Huber' in b.text(), 'the notice names the return')
        b.submit('Jetzt übernehmen')
        cases = [self.scalar("SELECT case_id FROM word_pdf_imports WHERE original_filename LIKE '%900055%'")['case_id']]
        b.expect(cases[0] and cases[0].endswith(bestand.ALEX.pn), f'the return lies with Alex Huber: {cases}')
        self.assertEqual(self.stand()[3], 'erreicht')
        alex = self.scalar("SELECT o.status FROM document_obligations o JOIN dialog_events e ON e.id=o.dialog_event_id "
                           "WHERE e.legacy_case_id=? AND o.document_kind='review'", (cases[0],))
        self.assertNotEqual(alex['status'], 'open')
        anna = self.scalar('''SELECT status FROM hr_resolved_obligations WHERE employee_pn=? AND document_kind='review'
            ''', (bestand.ANNA.pn,))
        self.assertEqual(anna['status'], 'scan_pending')

        b.step = '4 Unvollständiger Rückblick'
        b.open('/ruecklaeufe')
        b.click('1 Nachforderung an 1 Führungskraft vorbereiten')
        b.expect('Paul Kunz · Rückblick 2026: Gesamtbeurteilung fehlt' in b.text(), 'the request names Paul Kunz')
        b.submit('Jetzt senden')
        b.expect(any('Nachforderung beendet.' in message for message in b.page.messages), 'the request is sent')
        self.assertEqual(self.stand()[4], 'erreicht')

        b.step = '5 Frist abgelaufen'
        b.open('/durchlauf')
        b.expect('Führungskräfte erinnern (4)' in b.text(), 'four managers are due for a reminder')
        b.click('Führungskräfte erinnern')
        b.expect('4 Führungskräfte' in b.text(), 'four managers are reminded')
        b.submit('Jetzt senden')
        self.assertEqual(self.stand()[5], 'erreicht')

        b.step = '6 Auskunft am Telefon'
        page = b.open('/suche?q=Mira+Steiner')
        b.expect(page.path == f'/mitarbeitende/{bestand.MIRA.pn}', 'the search opens the file of Mira Steiner')
        text = b.text()
        b.expect('Ausblick 2027 01.01.2027 – 31.12.2027 Luca Winter Offen' in text, 'outlook open with Luca Winter')
        b.expect('Rückblick 2026 01.01.2026 – 31.12.2026 Luca Winter Abgeschlossen' in text, 'review received (folded under the finished ones)')
        answer = b.open('/uebung/stand') and b.text()
        b.expect('Ausblick: offen, zuständig Luca Winter' in answer, 'the state shows the right answer')

        b.step = '7 Neue Führungskraft'
        b.open(f'/mitarbeitende/{bestand.JONAS.pn}')
        link = re.search(r'href="([^"]*/outlook[^"]*)"[^>]*>Öffnen', b.page.html).group(1)
        b.open(link.replace('&amp;', '&'))
        # One hit leads straight to the preview; saving needs no tick box.
        b.submit('Führungskraft suchen', fill={'manager_query': 'Frei'})
        b.expect('Ausblick 2027 von Jonas Weber: zuständig neu Nora Frei statt Luca Winter.' in b.text(),
                 'the preview names the change in one sentence')
        b.submit('Nora Frei als zuständig speichern')
        b.open('/durchlauf')
        b.click('Versand')
        b.expect('Nora Frei · ' in b.text(), 'Nora Frei is ready for the dispatch')
        b.submit('Jetzt senden')
        self.assertEqual(self.stand()[7], 'erreicht')

        b.step = '8 Daten für SAP'
        b.open('/durchlauf')
        b.click('SAP-Datei')
        match = re.search(r'(\d+) Rückblicke kommen in die Datei ; (\d+) bleiben vorerst draussen', b.text())
        b.expect(match is not None, 'the page names how many are in and out')
        inside, outside = int(match.group(1)), int(match.group(2))
        b.expect(inside > 0 and outside > 0, f'some in ({inside}), some out ({outside})')
        b.submit(f'SAP-Datei mit {inside} Rückblicken erstellen')
        self.assertEqual(self.scalar('SELECT SUM(row_count) AS n FROM sap_export_batches')['n'], inside)

        self.assertEqual(self.stand(), {1: 'erreicht', 2: 'erreicht', 3: 'erreicht', 4: 'erreicht',
                                        5: 'erreicht', 6: 'mündlich', 7: 'erreicht', 8: 'erreicht'})
        mails = self.practice_mails()
        addresses = [record['empfaenger'] for record in mails]
        self.assertIn(bestand.EVA.address, addresses)
        self.assertNotIn('', addresses)
        requests = [record for record in mails if 'vollständig nachreichen' in record['betreff']]
        self.assertEqual([record['empfaenger'] for record in requests], [bestand.LUCA.address])
        self.assertIn('Paul Kunz', requests[0]['text'])
        reminders = [record for record in mails if 'Erinnerung' in record['betreff']]
        self.assertEqual(sorted(record['empfaenger'] for record in reminders),
                         sorted(person.address for person in (bestand.EVA, bestand.IDA, bestand.LUCA, bestand.NORA)))
        nora = [record for record in mails if record['empfaenger'] == bestand.NORA.address
                and any('Weber_Jonas' in name for name in record['anhaenge'])]
        self.assertEqual(len(nora), 1)
        self.assertTrue(all(record['empfaenger'].endswith('@example.invalid') for record in self.outlook.sent()))
        outbox = b.open('/uebung/postausgang') and b.text()
        self.assertIn('Erinnerung', outbox)
        self.assertIn(bestand.NORA.address, outbox)
        self.assertEqual(self.trap.calls, [], 'no COM call in the whole walkthrough')
