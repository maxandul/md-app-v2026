"""Text structure, candidate rules and what-if measurement on invented data."""
import csv
import io
from pathlib import Path
import re
import unittest

from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from scripts import dry_run_probe as probing
from scripts import dry_run_returns as dry_run
from tests import test_goal_workflow as workflow_fixtures
from tests.test_dry_run_returns import FORBIDDEN_IN_SUMMARY, DryRunReturnsTest, StandInOcr
from webapp.services import return_candidates as candidates_module
from webapp.services.word_pdf_imports import analyse_pdf

ROOT = Path(__file__).resolve().parents[1]
# Files the form terms of the masking are taken from.
TERM_SOURCES = ('webapp/services/word_pdf.py', 'webapp/services/word_feedback.py',
                'webapp/services/return_rules.py', 'webapp/services/return_identity.py',
                'webapp/services/legacy_forms.py', 'tests/e2_pdf_factory.py', 'tests/test_word_feedback.py')
SKELETON_TOKEN = re.compile(r'9\{\d+\}|[^\W\d_]+~?|[^\w\s]|_')
SPECIAL_MARKS = {probing.MASKED_WORD, probing.LINE_BREAK, probing.NO_NEXT_LINE, probing.ELLIPSIS}


def image_pdf(path: Path, shade: int) -> Path:
    """An image-only scan without any text layer; the shade keeps files distinct."""
    page = canvas.Canvas(str(path), pagesize=(595, 842))
    page.drawImage(ImageReader(Image.new('RGB', (50, 50), (shade, shade, shade))), 0, 0, 595, 842)
    page.save()
    return path


def allowed_skeleton(skeleton: str) -> bool:
    """Only form terms, w, 9{n}, punctuation and the fixed marks."""
    terms = {term.casefold() for term in (*probing.FORM_TERMS, *probing.RATING_TERMS)}
    for token in SKELETON_TOKEN.findall(skeleton):
        if token.startswith('9{') or token in SPECIAL_MARKS:
            continue
        if token[0].isalpha():
            if token.rstrip('~').casefold() not in terms:
                return False
        elif token.isalnum():
            return False
    return not re.search(r'\d(?!\d*\})', skeleton.replace('9{', '{'))


class MaskingTest(unittest.TestCase):
    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def masker(self):
        return probing.Masker(self.db)

    def test_form_terms_are_taken_from_the_form_patterns(self):
        sources = ' '.join((ROOT / name).read_text(encoding='utf-8') for name in TERM_SOURCES).casefold()
        for term in (*probing.FORM_TERMS, *probing.RATING_TERMS):
            with self.subTest(term=term):
                self.assertRegex(sources, r'(?<!\w)' + re.escape(term.casefold()) + r'(?!\w)')

    def test_words_numbers_and_punctuation_are_masked(self):
        masker = self.masker()
        self.assertEqual(masker.mask_line('Name: Rufname3 Nachname3 PN: 111113', False), 'Name: w9{1} w9{1} PN: 9{6}')
        self.assertEqual(masker.mask_line('Mitarbeitenden—Dialog (MD) – Rückblick', False),
                         'Mitarbeitenden—Dialog (MD) – Rückblick')
        # An OCR error in a longer term is shown as the term with «~».
        self.assertEqual(masker.mask_line('Mitarbeitenden-Dialog (MD) - Riickblick', False),
                         'Mitarbeitenden-Dialog (MD) - Rückblick~')
        self.assertEqual(masker.mask_line('Rechnung Nr 4711 vom 01.02.2026', False), 'w w 9{4} vom 9{2}.9{2}.9{4}')

    def test_names_of_the_stock_are_masked_even_when_they_are_form_terms(self):
        with self.db:
            self.db.execute("UPDATE persons SET first_name='Gesamteindruck', last_name='Gut' WHERE person_number='111114'")
        masker = self.masker()
        masked = masker.mask_lines(['Der Gesamteindruck ist:', 'Gut', 'Feedback Gut'])
        self.assertEqual(masked, ['Der w ist:', 'w', 'Feedback w'])

    def test_rating_words_stay_only_next_to_gesamteindruck(self):
        masked = self.masker().mask_lines(['Sehr gut gemacht', '1.3. Gesamteindruck', 'Der Gesamteindruck ist:',
                                           'Sehr gut', 'Gut so'])
        self.assertEqual(masked, ['w w w', '9{1}.9{1}. Gesamteindruck', 'Der Gesamteindruck ist:', 'Sehr gut', 'w w'])

    def test_skeletons_keep_line_breaks_and_hold_no_content(self):
        text = '\n'.join(['Kanton Zürich 1/5', 'Mitarbeitenden-Dialog (MD) — Rückblick', 'Name:', 'PN:',
                          'Rufname3 Nachname3', '1 1 1 1 1 3', 'Der Gesamteindruck ist:', 'Gut'])
        found = probing.skeletons(self.masker(), text, ['pn', 'name', 'title', 'rating'])
        self.assertEqual(found['pn'], ('PN: ⏎ w9{1} w9{1}',))
        self.assertEqual(found['name'], ('Name: ⏎ PN:',))
        self.assertEqual(found['title'], ('Kanton Zürich 9{1}/9{1} ⏎ Mitarbeitenden-Dialog (MD) — Rückblick ⏎ '
                                          'Name: ⏎ PN:',))
        self.assertEqual(found['rating'], ('Der Gesamteindruck ist: ⏎ Gut',))
        for skeleton in (skeleton for group in found.values() for skeleton in group):
            self.assertTrue(allowed_skeleton(skeleton), skeleton)
            for forbidden in ('Rufname', 'Nachname', '111113', '3'):
                self.assertNotIn(forbidden, skeleton.replace('9{', '').replace('}', ''))


class CandidateRulesTest(unittest.TestCase):
    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def test_rules_r1_to_r4(self):
        people = candidates_module.PersonDirectory(self.db)
        filename = 'Rueckblick_2025_Nachname3_Rufname3_111113.pdf'
        # Label and value on separate lines, first name far from the last name.
        text = 'Name:\nPN:\nNachname3\nPN VG:\n111113\n111116\nWeitere Angaben\nRufname3'
        found = candidates_module.candidates(people, text, filename)
        self.assertEqual((found.r1, found.r2, found.r3, found.r4_exact), ('111113', '111113', '', '111113'))
        self.assertTrue(found.r1_number_exact)
        # Number split by OCR and with confused characters: only tolerant.
        text = 'Rufname3 Nachname3\nPN: 1l1 113'
        found = candidates_module.candidates(people, text, filename)
        self.assertEqual((found.r3, found.r4_exact, found.r4_tolerant), ('111113', '', '111113'))
        self.assertTrue(found.r1_number_tolerant)
        self.assertFalse(found.r1_number_exact)
        # Two numbers in the file name: R1 is not unique; R4 names someone else.
        found = candidates_module.candidates(people, 'Nachname2 111112', 'Scan_111113_111112.pdf')
        self.assertEqual((found.r1, found.r4_exact), ('', '111112'))
        # Ordinary words never become numbers.
        self.assertEqual(people.tolerant_numbers('Bis Sie Oslo'), [])

    def test_r2_is_ready_as_a_rule_for_scans(self):
        from tests.test_return_rules import scan_pdf
        from webapp.services import return_rules as rules
        people = candidates_module.PersonDirectory(self.db)
        path = scan_pdf(self.root / 'scan.pdf', [])
        filename = 'Rueckblick_2025_Nachname3_Rufname3_111113.pdf'
        text = 'Mitarbeitenden-Dialog (MD) - Rückblick\nName:\nPN:\nRufname3 Nachname3\nDer Gesamteindruck ist: Gut'
        parsed = analyse_pdf(self.db, path, filename=filename, recognised_text=text)
        self.assertEqual(rules.evaluate(self.db, parsed).detail, 'scan_pn_missing')
        decision = candidates_module.evaluate_scan_with_r2(self.db, parsed, filename, people)
        self.assertEqual((decision.reason, decision.case_id, decision.rating),
                         ('accepted_rating', '2025-111116-111113', 'C'))
        # Without the first name in the text R2 does not apply; the strict outcome stays.
        parsed = analyse_pdf(self.db, path, filename=filename, recognised_text=text.replace('Rufname3 ', ''))
        found = candidates_module.candidates(people, parsed['text'], filename)
        self.assertEqual((found.r1, found.r2, found.r2_failure), ('111113', '', 'first_name_missing'))
        decision = candidates_module.evaluate_scan_with_r2(self.db, parsed, filename, people)
        self.assertEqual(decision.detail, 'scan_pn_missing')
        # A strict decision other than an unread person or form is never replaced.
        parsed = analyse_pdf(self.db, path, filename=filename,
                             recognised_text='Mitarbeitenden-Dialog (MD) - Rückblick\nName: Rufname1 Nachname1 PN: 111113')
        self.assertEqual(candidates_module.evaluate_scan_with_r2(self.db, parsed, filename, people).reason,
                         'identity_conflict')

    def test_document_type_from_file_name_and_tolerant_title(self):
        self.assertEqual(candidates_module.filename_document_type('Rückblick_2026_Nachname_Rufname_1.pdf'), 'review')
        self.assertEqual(candidates_module.filename_document_type('Rueckblick_Probezeit_1.pdf'), 'probation_review')
        self.assertEqual(candidates_module.filename_document_type('Ausblick_2027_Nachname_1.pdf'), 'outlook')
        self.assertEqual(candidates_module.filename_document_type('Scan_0001.pdf'), '')
        self.assertEqual(candidates_module.tolerant_title_type('Mitarbeitenden—Dialog (MO) — Riickblick'), 'review')
        self.assertEqual(candidates_module.tolerant_title_type('Mitarbeitenden-Dialog\n(MD)\n-\nAusblick'), 'outlook')
        self.assertEqual(candidates_module.tolerant_title_type(
            'Mitarbeitenden Dialog MD Rückblick auf die Probezeit'), 'probation_review')
        self.assertEqual(candidates_module.tolerant_title_type('Dialog MD Rückblick und Dialog MD Ausblick'), '')

    def test_what_if_continues_with_the_given_person(self):
        from tests.test_return_rules import scan_pdf
        path = scan_pdf(self.root / 'scan.pdf', [])
        text = 'Mitarbeitenden-Dialog (MD) — Rückblick\nName:\nRufname3 Nachname3\nDer Gesamteindruck ist:\nGut'
        parsed = analyse_pdf(self.db, path, filename='Scan.pdf', recognised_text=text)
        result = candidates_module.what_if(self.db, parsed, '111113', 'Scan.pdf')
        self.assertEqual(result.kind_source, 'title_tolerant')
        self.assertEqual((result.decision.reason, result.decision.case_id, result.decision.rating),
                         ('accepted_rating', '2025-111116-111113', 'C'))
        reading = candidates_module.rating_reading(text)
        self.assertEqual((reading.heading, reading.values, reading.strict_match), (True, 1, True))


class DryRunProbeTest(unittest.TestCase):
    """The dry run with an OCR stand-in that reads tables cell by cell."""

    setUp = DryRunReturnsTest.setUp
    tearDown = DryRunReturnsTest.tearDown
    stage = DryRunReturnsTest.stage
    stage_file = DryRunReturnsTest.stage_file
    item = DryRunReturnsTest.item
    hr_import = DryRunReturnsTest.hr_import

    def add_ocr_scans(self):
        texts = {
            # Title with long dashes, labels and values on separate lines.
            'dashes': ('Rueckblick_2025_Nachname3_Rufname3_111113.pdf', [
                'Kanton Zürich 1/5', 'Mitarbeitenden-Dialog (MD) — Rückblick', 'Name:', 'PN:',
                'Rufname3 Nachname3', '111113', 'Der Gesamteindruck ist:', 'Gut']),
            # Labels first, values after: the employee number follows «PN VG:».
            'columns': ('Rueckblick_2025_Nachname2_Rufname2_111112.pdf', [
                'Mitarbeitenden-Dialog (MD) - Rückblick', 'Name:', 'Rufname2 Nachname2', 'PN:', 'PN VG:',
                '111112', '111116', 'Gesamteindruck', 'Der Gesamteindruck ist:']),
            # Two feedback scans for the same manager with different content.
            'feedback_one': ('Scan_Feedback_an_Nachname6_Rufname6_111116.pdf', [
                'Mitarbeitenden-Dialog (MD) - Feedback', 'Mehr Austausch']),
            'feedback_two': ('Scan_Feedback_an_Nachname6_Rufname6_111116.pdf', [
                'Mitarbeitenden-Dialog (MD) - Feedback', 'Klare Prioritäten']),
        }
        by_digest = {}
        for shade, (key, (filename, lines)) in enumerate(texts.items(), 10):
            self.stage_file(key, filename, image_pdf(self.root / (key + '.pdf'), shade))
            by_digest[self.item(key)['sha256']] = '\n'.join(lines)
        self.hr_import('dashes', '2025-111116-111113', {'document_kind': 'review', 'pn': '111113', 'rating': 'C'})
        return StandInOcr(by_digest)

    def run_with_ocr(self, reader):
        from webapp.db import close_db
        close_db()
        return dry_run.run(self.database, self.storage, self.output, progress=lambda text: None, ocr=reader)

    def test_structure_candidates_and_what_if_are_measured(self):
        reader = self.add_ocr_scans()
        filenames = [row[0] for row in self.db.execute('SELECT original_filename FROM word_pdf_imports')]
        result = self.run_with_ocr(reader)
        by_id = {entry.import_id: entry for entry in result.entries}
        after = {key: by_id[self.ids[key]].ocr.decision for key in ('dashes', 'columns', 'feedback_one',
                                                                     'feedback_two')}
        # Strict rules: unchanged and still strict.
        self.assertEqual(after['dashes'].reason, 'scan_no_form')
        self.assertEqual((after['columns'].reason, after['columns'].detail),
                         ('scan_identity_unreadable', 'scan_pn_missing'))
        # Different feedback scans for one manager are no duplicates.
        self.assertEqual((after['feedback_one'].reason, after['feedback_two'].reason),
                         ('accepted_feedback', 'accepted_feedback'))
        rows = {key: by_id[self.ids[key]].probe for key in ('dashes', 'columns')}
        self.assertEqual(rows['dashes'].probe.candidates.by_rule(), {
            'R1': '111113', 'R2': '111113', 'R3': '111113', 'R4_exact': '111113', 'R4_tolerant': '111113'})
        self.assertEqual((rows['dashes'].what_if.reason, rows['dashes'].probe.kind_source),
                         ('accepted_rating', 'title_tolerant'))
        self.assertEqual((rows['dashes'].hr_part, rows['dashes'].hr_answer), ('same', 'same'))
        self.assertEqual(rows['columns'].what_if.reason, 'multiple_parts')
        self.assertIsNone(by_id[self.ids['feedback_one']].probe.probe.what_if)
        self.assertEqual(by_id[self.ids['feedback_one']].probe.probe.status, 'feedback')

        summary = result.summary_path.read_text(encoding='utf-8')
        section = summary[summary.index('\n12. Kandidatenregeln'):]
        self.assertIn('R2           eindeutig                                        2          0       2', section)
        self.assertIn('R3           eindeutig                                        2          0       2', section)
        self.assertIn('  Dokumentart aus: toleranter Titelabgleich im Text           1          0       1', section)
        self.assertIn('  davon neu angenommen                            1', section)
        self.assertIn('Angenommen heute (strenge Regeln, mit OCR)                    2   40.0 %', section)
        self.assertIn('Angenommen mit R2 als Regel                                   3   60.0 %', section)
        self.assertIn('    bestehender Gesprächsteil                                 1', section)
        self.assertIn('    mit Gesamtbeurteilung                                     1', section)
        self.assertIn('     1  Zuord. [multiple_parts]', section)
        self.assertIn(f"{'wählt gleichen Gesprächsteil':<44} {1:6d}  100.0 %", section)
        self.assertIn('Beurteilung bzw. Entscheid: verglichen 1, gleich 1, abweichend 0, nicht gelesen 0', section)
        self.assertIn('  Dokumentart mit tolerantem Titelabgleich                    1          0       1', section)
        self.assertIn('    genau ein Beurteilungswort (gleiche/Folgezeile)           1          0       1', section)
        self.assertIn('    kein Beurteilungswort                                     1          0       1', section)
        # The skeletons show the separated labels and values.
        self.assertIn('     1  PN: ⏎ PN VG:', section)
        self.assertIn('     1  PN VG: ⏎ 9{6}', section)
        self.assertIn('Kanton Zürich 9{1}/9{1} ⏎ Mitarbeitenden-Dialog (MD) — Rückblick ⏎ Name: ⏎ PN:', section)
        self.assertIn('     1  Gesamteindruck ⏎ Der Gesamteindruck ist:', section)
        skeleton_lines = [line[8:] for line in section[section.index('15. Maskiertes'):].splitlines()
                          if re.match(r'^ {0,5}\d+  ', line)]
        self.assertTrue(skeleton_lines)
        for skeleton in skeleton_lines:
            self.assertTrue(allowed_skeleton(skeleton), skeleton)
        for forbidden in (*FORBIDDEN_IN_SUMMARY, *filenames, 'Rufname', 'Nachname', '111113', 'Austausch',
                          str(self.root), self.root.name):
            self.assertNotIn(forbidden, summary)

        details = result.details_path.read_text(encoding='utf-8-sig')
        rows_csv = list(csv.reader(io.StringIO(details), delimiter=';'))
        values = {int(row[0]): dict(zip(rows_csv[1], row)) for row in rows_csv[2:]}
        dashes = values[self.ids['dashes']]
        self.assertEqual((dashes['R2 eindeutig'], dashes['R4 tolerant eindeutig'], dashes['Mit R2 als Regel: Ausgang'],
                          dashes['Mit R2 als Regel: Grundcode'], dashes['R2: Dokumentart aus']),
                         ('ja', 'ja', 'Angenommen', 'accepted_rating', 'toleranter Titelabgleich im Text'))
        self.assertEqual(values[self.ids['accepted']]['R1 eindeutig'], '')
        # No recognised text and no skeleton in the local list.
        for text in ('Gesamteindruck', 'Kanton', 'Austausch', '⏎', '9{'):
            self.assertNotIn(text, details)

    def test_without_ocr_there_are_no_new_sections_or_columns(self):
        from webapp.db import close_db
        close_db()
        result = dry_run.run(self.database, self.storage, self.output, progress=lambda text: None)
        summary = result.summary_path.read_text(encoding='utf-8')
        self.assertNotIn('12. Kandidatenregeln', summary)
        self.assertNotIn('R1 eindeutig', result.details_path.read_text(encoding='utf-8-sig'))
        self.assertTrue(all(entry.probe is None for entry in result.entries))
