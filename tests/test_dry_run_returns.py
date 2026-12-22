"""Dry run on an invented stock: read-only, complete, and free of personal data."""
from collections import Counter
import contextlib
import csv
import hashlib
import io
import json
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

from reportlab.pdfgen import canvas

from scripts import dry_run_returns as dry_run
from tests import test_goal_workflow as workflow_fixtures
from tests.e2_pdf_factory import form_pdf
from tests.test_return_rules import SCAN_HEADER, scan_pdf
from tests.test_word_feedback import feedback_pdf
from webapp.adapters import windows_ocr
from webapp.db import close_db
from webapp.services.word_pdf_imports import stage_pdf

FORBIDDEN_IN_SUMMARY = ('Rufname', 'Nachname', 'Testperson', 'Testführung', '1111', '.pdf', 'Rechnung',
                        'Rueckblick_', 'Ausblick_', 'Unterlagen_', 'NUR_LOKAL', 'Scan_', 'Feedback_', 'Briefkopf',
                        'Geburtsdatum')
KIND_LINE = 'Mitarbeitenden-Dialog (MD) - Rückblick'


class StandInWindowsError(OSError):
    winerror = -2147024891  # E_ACCESSDENIED


def failing_windows_call():
    raise StandInWindowsError('Zugriff verweigert für Rufname9 Nachname9')


class StandInOcr:
    """Answers like ``WindowsOcr`` with given text per file content; reads no image."""

    max_pages = 10

    def __init__(self, texts: dict[str, str], *, failing=(), available=True):
        self.texts = texts
        self.failing = set(failing)
        self.available = available
        self.read = []

    def availability(self):
        if not self.available:
            return windows_ocr.Availability(windows_ocr.NOT_WINDOWS)
        return windows_ocr.Availability(windows_ocr.AVAILABLE, language_tag='de-CH',
                                        installed_languages=('de-CH', 'en-US'), max_image_dimension=10000)

    def long_side(self):
        return 3508

    def self_test(self, checks, layout_checks=None):
        text = windows_ocr.self_test_text()
        page = windows_ocr.self_test_layout_page()
        return windows_ocr.SelfTestResult(True, 20, 20, {name: check(text) for name, check in checks.items()}, 0.4,
                                          layout_checks={name: check(page)
                                                         for name, check in (layout_checks or {}).items()})

    def read_pdf(self, path):
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        self.read.append(digest)
        if digest in self.failing:
            try:
                failing_windows_call()
            except OSError as error:
                page = windows_ocr.PageReading(0, seconds=0.1, error=error, stage='recognize')
                return windows_ocr.DocumentReading(1, (page,), 0.1)
        page = windows_ocr.PageReading(0, self.texts.get(digest, ''), 0.3)
        return windows_ocr.DocumentReading(2, (page,), 0.3)


def without_run_details(summary: str) -> str:
    """The summary without creation time and duration, which differ between runs."""
    return '\n'.join(line for line in summary.splitlines() if not line.startswith(('Erstellt am:', 'Laufzeit:')))


def snapshot(root: Path, *, skip: Path) -> dict[str, str]:
    files = {}
    for path in sorted(root.rglob('*')):
        if path.is_file() and skip not in path.parents:
            files[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


class DryRunReturnsTest(unittest.TestCase):
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def setUp(self):
        workflow_fixtures.GoalWorkflowTest.setUp(self)
        self.storage = self.root / 'data'
        self.output = self.root / 'trockenlauf'
        self.database = Path(self.app.config['DATABASE'])
        self.ids = {}
        self.stage('accepted', 'Rueckblick_Rufname3_Nachname3_111113.pdf')
        self.stage('outlook', 'Ausblick_Rufname3_Nachname3_111113.pdf', kind='outlook')
        self.stage('other_part', 'Rueckblick_Rufname2_Nachname2_111112.pdf', pn='111112', employee_name='Rufname2 Nachname2')
        self.stage('request', 'Rueckblick_Rufname5_Nachname5_111115.pdf', pn='111115', manager='111117', rating='')
        self.stage('conflict', 'Rueckblick_Rufname1_Nachname1_111111.pdf', employee_name='Rufname1 Nachname1')
        self.stage('stored_only', 'Rueckblick_Rufname6_Nachname6_111116.pdf', pn='111116', manager='111118')
        self.stage_file('scan', 'Scan_Rufname7_111117.pdf', scan_pdf(self.root / 'scan.pdf', []))
        invoice = self.root / 'invoice.pdf'
        page = canvas.Canvas(str(invoice))
        page.drawString(40, 800, 'Rechnung für Rufname8 Nachname8')
        page.save()
        self.stage_file('not_md', 'Rechnung_Rufname8_Nachname8.pdf', invoice)
        self.hr_import('accepted', '2025-111116-111113', {'document_kind': 'review', 'pn': '111113', 'rating': 'C'})
        self.hr_import('outlook', '2025-111116-111113', {'document_kind': 'outlook', 'pn': '111113'})
        self.hr_import('other_part', '2025-111117-111112', {'document_kind': 'review', 'pn': '111112', 'rating': 'B'})
        stored = Path(self.item('stored_only')['stored_path'])
        stored.unlink()
        broken = self.storage / 'word_pdf_imports' / 'broken.pdf'
        broken.write_bytes(b'%PDF-1.4 kein gueltiges Dokument')
        digest = hashlib.sha256(broken.read_bytes()).hexdigest()
        with self.db:
            self.db.execute("""INSERT INTO word_pdf_imports(original_filename,stored_path,sha256,parsed_json,created_at)
                VALUES ('Unterlagen_Rufname4_defekt.pdf',?,?,'{}','2026-01-20')""", (str(broken), digest))
            self.db.execute("""INSERT INTO word_pdf_imports(original_filename,stored_path,sha256,parsed_json,created_at)
                VALUES ('Unterlagen_Rufname4_fehlt.pdf',?,'missing-hash','{}','2026-01-20')""",
                            (str(self.storage / 'word_pdf_imports' / 'gone.pdf'),))
            self.db.execute("""INSERT INTO workflow_pdf_state(import_id,dismissed,reason,updated_at)
                VALUES (?,1,'Zurückgestellt','2026-01-21')""", (self.ids['conflict'],))

    def stage(self, key, filename, **values):
        path = form_pdf(self.root / (key + '.pdf'), **values)
        self.stage_file(key, filename, path)

    def stage_file(self, key, filename, path):
        self.ids[key] = stage_pdf(self.db, path, filename=filename, directory=self.storage / 'word_pdf_imports')[0]

    def item(self, key):
        return self.db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (self.ids[key],)).fetchone()

    def hr_import(self, key, case_id, data):
        with self.db:
            self.db.execute("""UPDATE word_pdf_imports SET status='imported',case_id=?,reviewed_json=?,
                reviewed_at='2026-01-20' WHERE id=?""", (case_id, json.dumps({'data': data}), self.ids[key]))

    def add_scan_and_feedback_cases(self):
        """Scans that fail for different reasons, and feedback HR has taken over."""
        self.stage_file('no_form', 'Scan_Briefkopf.pdf',
                        scan_pdf(self.root / 'no_form.pdf', ['Briefkopf ohne Formular', 'Freundliche Grüsse']))
        lines = [KIND_LINE, 'Mitarbeiterin Rufname3 Nachname3 PN: 111113']
        self.stage_file('name_missing', 'Scan_Nachname3_111113.pdf', scan_pdf(self.root / 'name_missing.pdf', lines))
        lines = [KIND_LINE, 'Name: Rufname2 Nachname2 Geburtsdatum: offen']
        self.stage_file('pn_missing', 'Scan_002.pdf', scan_pdf(self.root / 'pn_missing.pdf', lines))
        self.stage_file('textless_named', 'Scan_Nachname7_111117.pdf', scan_pdf(self.root / 'textless.pdf', [' ']))
        for key, text in (('feedback_same', 'Mehr Austausch'), ('feedback_other', 'Klare Prioritäten')):
            path = feedback_pdf(self.root / (key + '.pdf'), name='Testperson', pn='111116', text=text)
            self.stage_file(key, 'Feedback_an_Testführung_111116.pdf', path)
        cycle = self.db.execute('SELECT id FROM cycles').fetchone()[0]
        with self.db:
            for key, manager in (('feedback_same', '111116'), ('feedback_other', '111117')):
                self.db.execute("UPDATE word_pdf_imports SET status='imported',reviewed_json='{}' WHERE id=?",
                                (self.ids[key],))
                self.db.execute('INSERT INTO word_feedback_submissions(import_id,cycle_id,manager_pn) VALUES (?,?,?)',
                                (self.ids[key], cycle, manager))

    def close_app_database(self):
        close_db()

    def run_dry(self):
        return dry_run.run(self.database, self.storage, self.output, progress=lambda text: None)

    def test_every_return_gets_one_outcome_and_hr_decisions_are_compared(self):
        self.close_app_database()
        result = self.run_dry()
        outcomes = {entry.import_id: (entry.decision.outcome, entry.decision.reason) for entry in result.entries}
        self.assertEqual(len(outcomes), 10)
        self.assertEqual(outcomes[self.ids['accepted']], ('accepted', 'accepted_rating'))
        self.assertEqual(outcomes[self.ids['outlook']], ('accepted', 'accepted_outlook'))
        self.assertEqual(outcomes[self.ids['other_part']], ('accepted', 'accepted_rating'))
        self.assertEqual(outcomes[self.ids['request']], ('request', 'rating_missing'))
        self.assertEqual(outcomes[self.ids['conflict']], ('assign', 'identity_conflict'))
        self.assertEqual(outcomes[self.ids['stored_only']], ('accepted', 'accepted_rating'))
        self.assertEqual(outcomes[self.ids['scan']], ('scan_unreadable', 'scan_no_text'))
        self.assertEqual(outcomes[self.ids['not_md']], ('not_md', 'not_md_document'))
        self.assertEqual(sorted(reason for _, reason in outcomes.values() if _ == 'file_error'),
                         ['file_missing', 'file_unreadable'])
        broken = [entry for entry in result.entries if entry.decision.reason == 'file_unreadable']
        # Type and code location only; the exception message is never reported.
        self.assertRegex(broken[0].diagnosis, r'^\w+ in \w+\.py:\w+:\d+$')
        stored = [entry for entry in result.entries if entry.stored_analysis_used]
        self.assertEqual([entry.import_id for entry in stored], [self.ids['stored_only']])
        summary = result.summary_path.read_text(encoding='utf-8')
        self.assertIn('Trefferquote gegenüber Handentscheiden HR:         2 von 3', summary)
        self.assertIn('Anderer Gesprächsteil als HR (Fehlzuordnung):      1', summary)
        self.assertIn('Gesamtbeurteilung (Rückblick): verglichen 2, gleich 1, abweichend 1', summary)
        self.assertIn('  Formularlayout validiert: verglichen 2, gleich 1, abweichend 1', summary)
        self.assertIn('  Formularlayout nicht validiert: verglichen 0, gleich 0', summary)
        self.assertIn('  bei digitalen PDFs:                              4 von 7   57.1 %', summary)
        self.assertIn('Rückblick                  3       3       0', summary)
        rows = list(csv.reader(io.StringIO(result.details_path.read_text(encoding='utf-8-sig')), delimiter=';'))
        header = rows[1]
        values = {int(row[0]): dict(zip(header, row)) for row in rows[2:]}
        other_part = values[self.ids['other_part']]
        self.assertEqual((other_part['Beurteilung/Entscheid Trockenlauf'], other_part['Beurteilung/Entscheid HR']),
                         ('C', 'B'))
        self.assertIn('Original fehlt, gespeicherte Auswertung', summary)
        self.assertIn('Code-Stand:', summary)
        self.assertIn(f'     1  {broken[0].diagnosis}', summary)
        self.assertIn('Schemastand:     025_dispatch_follow_up_deadline', summary)
        self.assertRegex(result.summary_path.name, r'^Trockenlauf_Zusammenfassung_\d{8}_\d{6}\.txt$')
        self.assertRegex(result.details_path.name, r'^Trockenlauf_Details_NUR_LOKAL_\d{8}_\d{6}\.csv$')

    def test_summary_contains_no_names_numbers_or_file_names(self):
        self.add_scan_and_feedback_cases()
        filenames = [row[0] for row in self.db.execute('SELECT original_filename FROM word_pdf_imports')]
        self.close_app_database()
        result = self.run_dry()
        summary = result.summary_path.read_text(encoding='utf-8')
        # The new sections are present, so the check below covers them as well.
        for heading in ('bei Scans', 'Angenommen nach Formularlayout', 'Verglichene Feedback-Eingänge',
                        '10. Scans', 'gelockerten Regel', 'Hinweise im Dateinamen', '[scan_name_missing]'):
            self.assertIn(heading, summary)
        for forbidden in (*FORBIDDEN_IN_SUMMARY, *filenames, str(self.root), self.root.name):
            self.assertNotIn(forbidden, summary)
        raw = result.details_path.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
        details = raw.decode('utf-8-sig')
        self.assertTrue(details.startswith('NUR LOKAL'))
        self.assertIn('ID;Dateiname;Dokumentart;Ausgang;Grund;Grundcode;Untergrund;Untercode', details)
        self.assertIn('Beurteilung/Entscheid Trockenlauf;Beurteilung/Entscheid HR', details)
        for filename in filenames:
            self.assertIn(filename, details)

    def test_scans_are_broken_down_by_cause_text_amount_and_looser_rules(self):
        self.add_scan_and_feedback_cases()
        self.close_app_database()
        result = self.run_dry()
        by_id = {entry.import_id: entry for entry in result.entries}
        reasons = {key: (by_id[self.ids[key]].decision.reason, by_id[self.ids[key]].decision.detail)
                   for key in ('scan', 'no_form', 'name_missing', 'pn_missing', 'textless_named')}
        self.assertEqual(reasons, {
            'scan': ('scan_no_text', ''),
            'no_form': ('scan_no_form', ''),
            'name_missing': ('scan_identity_unreadable', 'scan_name_missing'),
            'pn_missing': ('scan_identity_unreadable', 'scan_pn_missing'),
            'textless_named': ('scan_no_text', ''),
        })
        # Rule (a) and (b) would find the person; the outcome stays unchanged.
        name_missing = by_id[self.ids['name_missing']].scan
        self.assertEqual((name_missing.ocr_candidate, name_missing.filename_candidate), ('111113', '111113'))
        self.assertTrue(name_missing.ocr_candidate_alone)
        pn_missing = by_id[self.ids['pn_missing']].scan
        self.assertEqual((pn_missing.ocr_candidate, pn_missing.filename_candidate), ('', ''))
        # File name hints of textless scans: number known, last name only in one of them.
        textless = by_id[self.ids['textless_named']].scan
        self.assertEqual((textless.text_length, textless.filename_number_known, textless.filename_name_matches),
                         (0, True, True))
        plain = by_id[self.ids['scan']].scan
        self.assertEqual((plain.filename_number_known, plain.filename_name_matches), (True, False))
        self.assertGreater(by_id[self.ids['no_form']].scan.text_length, 0)
        self.assertIsNone(by_id[self.ids['accepted']].scan)
        summary = result.summary_path.read_text(encoding='utf-8')
        self.assertIn('  bei Scans:                                       0 von 5    0.0 %', summary)
        self.assertIn('        davon    1  Kein gedruckter Name nach dem Formularmuster gefunden [scan_name_missing]',
                      summary)
        self.assertIn('0 Zeichen                  2       0       0       0       2', summary)
        self.assertIn('1–199 Zeichen              0       1       2       0       3', summary)
        self.assertIn('scan_name_missing                                  1     1     1       1      0', summary)
        self.assertIn('Total                                              2     1     1       1      0', summary)
        self.assertIn('Dateiname mit genau einer Personalnummer aus dem Bestand        2', summary)
        self.assertIn('  davon passender Familienname ebenfalls im Dateinamen          1', summary)

    def test_feedback_is_compared_with_hr_manager_and_cycle(self):
        self.add_scan_and_feedback_cases()
        self.close_app_database()
        result = self.run_dry()
        by_id = {entry.import_id: entry for entry in result.entries}
        self.assertEqual(dry_run.feedback_comparison(by_id[self.ids['feedback_same']]), 'same')
        self.assertEqual(dry_run.feedback_comparison(by_id[self.ids['feedback_other']]), 'other_manager')
        self.assertEqual(dry_run.feedback_comparison(by_id[self.ids['accepted']]), '')
        summary = result.summary_path.read_text(encoding='utf-8')
        self.assertIn('Verglichene Feedback-Eingänge                                   2', summary)
        self.assertIn('Trockenlauf: gleiche Führungskraft und gleicher Durchlauf       1   50.0 %', summary)
        self.assertIn('Trockenlauf: andere Führungskraft                               1   50.0 %', summary)
        self.assertIn('Feedback                   2       0       2', summary)
        details = result.details_path.read_text(encoding='utf-8-sig')
        self.assertIn('andere Führungskraft', details)

    def ocr_stand_in(self, *, available=True):
        """OCR texts for the scans of ``add_scan_and_feedback_cases``."""
        texts = {
            # Textless scan: complete form head with rating -> accepted.
            'scan': SCAN_HEADER + ['Der Gesamteindruck ist: Gut'],
            # Textless scan: number readable, printed name not in form pattern.
            'textless_named': [KIND_LINE, 'Mitarbeiterin Rufname3 Nachname3 PN: 111113'],
            # Scan whose person was unreadable: OCR finds an unknown number.
            'name_missing': [KIND_LINE, 'Name: Rufname3 Nachname3 PN: 999999'],
            # 'pn_missing' gets no text at all.
        }
        by_digest = {self.item(key)['sha256']: '\n'.join(lines) for key, lines in texts.items()}
        failing = [self.item('no_form')['sha256']]
        return StandInOcr(by_digest, failing=failing, available=available)

    def run_with_ocr(self, reader):
        return dry_run.run(self.database, self.storage, self.output, progress=lambda text: None, ocr=reader)

    def test_ocr_text_is_evaluated_like_a_scanner_text_layer(self):
        self.add_scan_and_feedback_cases()
        self.hr_import('scan', '2025-111116-111113', {'document_kind': 'review', 'pn': '111113', 'rating': 'C'})
        reader = self.ocr_stand_in()
        self.close_app_database()
        result = self.run_with_ocr(reader)
        by_id = {entry.import_id: entry for entry in result.entries}
        # Outcomes without OCR stay as they were.
        self.assertEqual(by_id[self.ids['scan']].decision.reason, 'scan_no_text')
        after = {key: by_id[self.ids[key]].ocr for key in ('scan', 'textless_named', 'no_form', 'name_missing',
                                                           'pn_missing')}
        self.assertEqual({key: (value.group, value.status) for key, value in after.items()}, {
            'scan': ('textless', 'read'),
            'textless_named': ('textless', 'read'),
            'no_form': ('textless', 'failed'),
            'name_missing': ('identity', 'read'),
            'pn_missing': ('identity', 'read'),
        })
        decisions = {key: (value.decision.outcome, value.decision.reason, value.decision.detail)
                     for key, value in after.items() if value.decision}
        self.assertEqual(decisions, {
            'scan': ('accepted', 'accepted_rating', ''),
            'textless_named': ('scan_unreadable', 'scan_identity_unreadable', 'scan_name_missing'),
            'name_missing': ('scan_unreadable', 'scan_identity_unreadable', 'scan_pn_unknown'),
            'pn_missing': ('scan_unreadable', 'scan_no_text', ''),
        })
        self.assertEqual((after['scan'].decision.source, after['scan'].decision.rating), ('scan_readable', 'C'))
        self.assertEqual(after['scan'].decision.case_id, '2025-111116-111113')
        self.assertIsNone(after['no_form'].decision)
        self.assertRegex(after['no_form'].diagnoses[0],
                         r'^Seite \[recognize\]: StandInWindowsError in \w+\.py:\w+:\d+ HRESULT 0x80070005$')
        # Only scans of the two groups are read; digital PDFs and other scans are not.
        self.assertEqual(len(reader.read), 5)
        self.assertIsNone(by_id[self.ids['accepted']].ocr)
        summary = result.summary_path.read_text(encoding='utf-8')
        section = summary[summary.index('11. Messung'):]
        self.assertIn('OCR verfügbar                      ja [available]', section)
        self.assertIn('OCR-Sprache                        de-CH', section)
        self.assertIn('Selbsttest                         bestanden (Wörter erkannt 20 von 20, 0.4 s)', section)
        self.assertIn('Dokumentart ja, Personalnummer ja, Name ja, Zeitraum ja, Beurteilung ja', section)
        self.assertIn('Scans in der Messung                                      3          2       5', section)
        self.assertIn('  technischer Abbruch (kein Text gelesen)                 1          0       1', section)
        self.assertIn('Seiten nicht gelesen (Obergrenze)                         2          2       4', section)
        self.assertIn('scan_no_text                       1       0       0       1       0       0       0       2',
                      section)
        self.assertIn('Angen. [accepted_rating]                                  1          0       1', section)
        self.assertIn('  davon [scan_pn_unknown]                                 0          1       1', section)
        self.assertIn('Durch OCR «Angenommen»                                    1          0       1', section)
        self.assertIn('Scans angenommen ohne OCR                             0 von 5    0.0 %', section)
        self.assertIn('Scans angenommen mit OCR                              1 von 5   20.0 %', section)
        self.assertIn('OCR wählt gleichen Gesprächsteil                      1  100.0 %', section)
        self.assertIn('Gesamtbeurteilung (Rückblick): verglichen 1, gleich 1, abweichend 0', section)
        # Rule (a) finds the person in the OCR text; the file name names someone else.
        self.assertIn('scan_name_missing                                  1     1     0       1      0', section)
        self.assertIn('     1  Seite [recognize]: StandInWindowsError in ', section)
        rows = list(csv.reader(io.StringIO(result.details_path.read_text(encoding='utf-8-sig')), delimiter=';'))
        values = {int(row[0]): dict(zip(rows[1], row)) for row in rows[2:]}
        scan_row = values[self.ids['scan']]
        self.assertEqual((scan_row['Ausgang'], scan_row['Ausgang nach OCR'], scan_row['Grundcode nach OCR'],
                          scan_row['Beurteilung/Entscheid nach OCR']),
                         ('Scan nicht lesbar', 'Angenommen', 'accepted_rating', 'C'))
        self.assertEqual(values[self.ids['textless_named']]['Untercode nach OCR'], 'scan_name_missing')
        self.assertEqual(values[self.ids['accepted']]['Ausgang nach OCR'], '')

    def test_ocr_section_contains_no_names_numbers_file_names_or_recognised_text(self):
        self.add_scan_and_feedback_cases()
        filenames = [row[0] for row in self.db.execute('SELECT original_filename FROM word_pdf_imports')]
        reader = self.ocr_stand_in()
        self.close_app_database()
        result = self.run_with_ocr(reader)
        summary = result.summary_path.read_text(encoding='utf-8')
        details = result.details_path.read_text(encoding='utf-8-sig')
        self.assertIn('11. Messung', summary)
        recognised = [*SCAN_HEADER, 'Gesamteindruck', 'Mitarbeiterin', '999999', 'Zugriff verweigert', 'Rufname9',
                      'Erika', 'Beispiel', '4711']
        # From section 12 on, fixed form terms such as «Gesamteindruck» are
        # labels and parts of the masked skeletons; everything else stays out.
        up_to_section_11 = summary.split('\n\n12. ', 1)[0]
        self.assertIn('Gesamteindruck', summary[len(up_to_section_11):])
        for forbidden in (*FORBIDDEN_IN_SUMMARY, *filenames, *recognised, str(self.root), self.root.name):
            if forbidden != 'Gesamteindruck':
                self.assertNotIn(forbidden, summary)
        self.assertNotIn('Gesamteindruck', up_to_section_11)
        # The local list names files, but never holds recognised text either.
        for text in recognised:
            self.assertNotIn(text, details)

    def test_without_ocr_option_the_summary_is_unchanged_and_with_it_only_extended(self):
        self.add_scan_and_feedback_cases()
        reader = self.ocr_stand_in()
        self.close_app_database()
        plain = self.run_dry()
        # A separate folder: both runs may fall into the same second (same file names).
        measured = dry_run.run(self.database, self.storage, self.root / 'trockenlauf_ocr',
                               progress=lambda text: None, ocr=reader)
        plain_summary = without_run_details(plain.summary_path.read_text(encoding='utf-8'))
        ocr_summary = without_run_details(measured.summary_path.read_text(encoding='utf-8'))
        self.assertNotIn('11. Messung', plain_summary)
        self.assertNotIn('OCR', plain.details_path.read_text(encoding='utf-8-sig').splitlines()[1])
        before, _section = ocr_summary.split('\n\n11. Messung', 1)
        self.assertEqual(before, plain_summary.removesuffix('\n\nEnde der Zusammenfassung.'))
        self.assertEqual([entry.decision for entry in measured.entries], [entry.decision for entry in plain.entries])

    def test_unavailable_ocr_is_reported_and_reads_nothing(self):
        self.add_scan_and_feedback_cases()
        reader = self.ocr_stand_in(available=False)
        self.close_app_database()
        before = snapshot(self.root, skip=self.output)
        result = self.run_with_ocr(reader)
        self.assertEqual(reader.read, [])
        self.assertEqual(snapshot(self.root, skip=self.output), before)
        summary = result.summary_path.read_text(encoding='utf-8')
        self.assertIn('OCR verfügbar                      nein [not_windows]', summary)
        self.assertIn('Selbsttest                         nicht ausgeführt', summary)
        self.assertIn('  nicht versucht: OCR nicht verfügbar                     3          2       5', summary)

    def test_ocr_measurement_stays_read_only(self):
        self.add_scan_and_feedback_cases()
        reader = self.ocr_stand_in()
        self.close_app_database()
        before = snapshot(self.root, skip=self.output)
        self.run_with_ocr(reader)
        self.assertEqual(snapshot(self.root, skip=self.output), before)
        self.assertEqual(len(list(self.output.iterdir())), 2)

    def test_repeated_technical_failures_end_the_measurement_early(self):
        self.add_scan_and_feedback_cases()
        reader = self.ocr_stand_in()
        reader.failing = {self.item(key)['sha256'] for key in self.ids}
        self.close_app_database()
        with mock.patch.object(dry_run, 'MAX_OCR_FAILURES_IN_ROW', 2):
            result = self.run_with_ocr(reader)
        self.assertEqual(len(reader.read), 2)
        states = Counter(entry.ocr.status for entry in result.entries if entry.ocr)
        self.assertEqual(states, Counter({'failed': 2, 'stopped': 3}))
        self.assertIn('ACHTUNG: Messung nach 2 technischen Abbrüchen in Folge beendet.',
                      result.summary_path.read_text(encoding='utf-8'))

    def test_command_line_ocr_option_uses_the_windows_adapter(self):
        self.close_app_database()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = dry_run.main(['--database', str(self.database), '--storage', str(self.storage),
                                 '--output', str(self.output), '--ocr'])
        self.assertEqual(code, 0, output.getvalue())
        self.assertIn('OCR-Messung: eingeschaltet', output.getvalue())
        summary = next(self.output.glob('Trockenlauf_Zusammenfassung_*.txt')).read_text(encoding='utf-8')
        # This test runs on Linux: the real adapter reports itself as not available.
        self.assertIn('OCR verfügbar                      nein [not_windows]', summary)

    def test_database_and_files_outside_the_output_folder_stay_unchanged(self):
        self.close_app_database()
        before = snapshot(self.root, skip=self.output)
        self.run_dry()
        self.assertEqual(snapshot(self.root, skip=self.output), before)
        self.assertEqual(len(list(self.output.iterdir())), 2)

    def test_dry_run_reads_while_the_app_holds_the_database_open(self):
        self.close_app_database()
        app_connection = sqlite3.connect(self.database)
        try:
            app_connection.execute('UPDATE cycles SET review_due_date=review_due_date')
            app_connection.commit()
            self.assertTrue(Path(str(self.database) + '-wal').exists())
            names = {path.name for path in self.root.rglob('*')}
            database_hash = hashlib.sha256(self.database.read_bytes()).hexdigest()
            result = self.run_dry()
            self.assertEqual(len(result.entries), 10)
            self.assertEqual(hashlib.sha256(self.database.read_bytes()).hexdigest(), database_hash)
            created = {path.name for path in self.root.rglob('*')} - names
            self.assertEqual(created, {self.output.name, result.summary_path.name, result.details_path.name})
            self.assertIn('App geöffnet', result.summary_path.read_text(encoding='utf-8'))
        finally:
            app_connection.close()

    def test_schema_mismatch_stops_without_output(self):
        with self.db:
            self.db.execute("DELETE FROM schema_migrations WHERE version='014_sap_export_versions'")
        self.close_app_database()
        before = snapshot(self.root, skip=self.output)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = dry_run.main(['--database', str(self.database), '--storage', str(self.storage),
                                 '--output', str(self.output)])
        self.assertEqual(code, 2)
        self.assertIn('ABBRUCH', output.getvalue())
        self.assertIn('014_sap_export_versions', output.getvalue())
        self.assertFalse(self.output.exists())
        self.assertEqual(snapshot(self.root, skip=self.output), before)

    def test_command_line_uses_the_instance_layout(self):
        self.close_app_database()
        instance = self.root / 'instance'
        instance.mkdir()
        self.database.rename(instance / 'md.sqlite3')
        self.storage.rename(instance / 'data')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = dry_run.main(['--instance', str(instance)])
        self.assertEqual(code, 0, output.getvalue())
        written = sorted(path.name for path in (instance / 'trockenlauf').iterdir())
        self.assertEqual(len(written), 2)
        self.assertIn('NUR_LOKAL', written[0])
