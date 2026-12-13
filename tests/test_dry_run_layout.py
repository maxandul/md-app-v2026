"""Row text from word positions in the rules and in the dry run, on invented data.

The OCR stand-in delivers its lines column by column, as Windows-OCR did at
the workplace, and the words with their positions.
"""
import csv
import hashlib
import io
from pathlib import Path
import re
import unittest

from scripts import dry_run_layout as layouting
from scripts import dry_run_probe as probing
from scripts import dry_run_returns as dry_run
from tests import test_goal_workflow as workflow_fixtures
from tests.test_dry_run_probe import allowed_skeleton, image_pdf
from tests.test_dry_run_returns import FORBIDDEN_IN_SUMMARY, DryRunReturnsTest, StandInOcr
from tests.test_ocr_layout import columnwise_page, reading_of
from webapp.adapters import windows_ocr
from webapp.services import ocr_layout
from webapp.services import return_candidates as candidates_module
from webapp.services import return_rules as rules
from webapp.services.word_pdf_imports import analyse_pdf

TITLE = (0, 60, 'Mitarbeitenden-Dialog (MD) - Rückblick')
TEMPLATE = (12, 60, 'Rückblick 25MD Name_Vorname_Personalnummer')


def head(number, first, last, *, manager=('111118', 'Rufname8', 'Nachname8'), pn=True):
    """Form head in two columns: labels left, values far right."""
    cells = [(2, 60, 'Name:'), (2, 400, f'{first} {last}'), (2, 1300, 'PN:'),
             (3, 60, 'Name VG:'), (3, 400, f'{manager[1]} {manager[2]}'), (3, 1300, 'PN VG:'), (3, 1600, manager[0]),
             (4, 60, 'Rückblick auf:'), (4, 400, '01.01.2025 bis 31.12.2025'), (4, 1300, 'Gespräch vom:'),
             (4, 1600, '15.01.2026')]
    if pn:
        cells.append((2, 1600, number))
    return cells


def rated(*cells):
    return [(8, 60, 'Der Gesamteindruck ist:'), *cells]


class RowTextRulesTest(unittest.TestCase):
    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    filename = 'Rueckblick_2025_Nachname7_Rufname7_111117.pdf'

    def versions(self, cells):
        """Analysis of the delivered lines and of the row text, with the positions."""
        page = columnwise_page(cells)
        reading = reading_of(page)
        path = image_pdf(self.root / 'scan.pdf', 20)
        lines = analyse_pdf(self.db, path, filename=self.filename, recognised_text=reading.text)
        rows = analyse_pdf(self.db, path, filename=self.filename,
                           recognised_text=ocr_layout.document_row_text(reading))
        positions = candidates_module.positional_readings(ocr_layout.document_layouts(reading), reading.text)
        return lines, rows, positions

    def test_columnwise_lines_fail_and_row_text_with_r2_is_accepted(self):
        people = candidates_module.PersonDirectory(self.db)
        cells = [TITLE, *head('111117', 'Rufname7', 'Nachname7'), *rated((8, 1600, 'Gut')), TEMPLATE]
        lines, rows, positions = self.versions(cells)
        # As delivered: the person is not read, and with R2 the rating is not read.
        strict = rules.evaluate(self.db, lines)
        self.assertEqual((strict.reason, strict.detail), ('scan_identity_unreadable', 'scan_pn_missing'))
        self.assertEqual(candidates_module.evaluate_scan_with_r2(self.db, lines, self.filename, people).reason,
                         'scan_rating_unreadable')
        # Row by row: the patterns of today read person and rating again.
        self.assertEqual(rules.evaluate(self.db, rows).reason, 'accepted_rating')
        decision = candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people, positions=positions)
        self.assertEqual((decision.reason, decision.case_id, decision.rating, decision.source),
                         ('accepted_rating', '2025-111118-111117', 'C', 'scan_readable'))
        self.assertEqual((positions.rating_place, positions.rating, positions.template_type),
                         ('right_one', 'C', 'review'))

    def test_r2_and_the_rating_below_accept_a_scan_without_personnel_number(self):
        people = candidates_module.PersonDirectory(self.db)
        cells = [TITLE, *head('111117', 'Rufname7', 'Nachname7', pn=False),
                 *rated((9, 60, 'Bemerkung'), (9, 900, 'Genügend'))]
        lines, rows, positions = self.versions(cells)
        self.assertEqual(rules.evaluate(self.db, rows).detail, 'scan_pn_missing')
        self.assertEqual(positions.rating_place, 'below_one')
        # Without positions the rating below another word is not read.
        self.assertEqual(candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people).reason,
                         'scan_rating_unreadable')
        decision = candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people, positions=positions)
        self.assertEqual((decision.reason, decision.rating), ('accepted_rating', 'D'))

    def test_the_position_completes_a_strictly_read_person_but_never_contradicts_the_text(self):
        people = candidates_module.PersonDirectory(self.db)
        cells = [TITLE, *head('111117', 'Rufname7', 'Nachname7'), *rated((9, 60, 'Bemerkung'), (9, 900, 'Gut'))]
        _lines, rows, positions = self.versions(cells)
        self.assertEqual(rules.evaluate(self.db, rows).reason, 'scan_rating_unreadable')
        decision = candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people, positions=positions)
        self.assertEqual((decision.reason, decision.rating, decision.source),
                         ('accepted_rating', 'C', 'scan_readable'))
        # Text pattern and position read different values: not readable.
        contradicting = candidates_module.PositionalReadings(rating='A', rating_place='right_one')
        cells = [TITLE, *head('111117', 'Rufname7', 'Nachname7'), *rated((8, 1600, 'Gut'))]
        _lines, rows, _positions = self.versions(cells)
        data = dict(rows['data'])
        self.assertEqual(candidates_module.scan_answer(rows, data, contradicting)['value'], '')
        self.assertEqual(candidates_module.scan_answer(rows, data)['value'], 'C')

    def test_row_masking_keeps_yes_and_no_only_at_their_question(self):
        masker = probing.Masker(self.db)
        rows = ['Wird das Arbeitsverhältnis weitergeführt? Ja', 'Nein', 'Ja Nein',
                'Name: Rufname7 Nachname7 PN: 111117']
        self.assertEqual(masker.mask_rows(rows), ['Wird das Arbeitsverhältnis weitergeführt? Ja', 'Nein', 'w w',
                                                  'Name: w9{1} w9{1} PN: 9{6}'])
        # The masking of section 15 is unchanged: there «Ja»/«Nein» always stay.
        self.assertEqual(masker.mask_lines(['Ja Nein']), ['Ja Nein'])
        found = layouting.row_skeletons(masker, '\n'.join(rows + ['Rückblick 25MD Name_Vorname_Personalnummer']),
                                        ['head', 'decision', 'template'])
        self.assertEqual(found, {'head': ('Name: w9{1} w9{1} PN: 9{6}',),
                                 'decision': ('Wird das Arbeitsverhältnis weitergeführt? Ja ⏎ Nein',),
                                 'template': ('Rückblick 9{2}MD Name_w_Personalnummer',)})

    def test_an_unmarked_check_list_is_not_read_as_its_first_word(self):
        people = candidates_module.PersonDirectory(self.db)
        cells = [TITLE, *head('111117', 'Rufname7', 'Nachname7'),
                 *rated((9, 400, 'Vorzüglich Sehr gut Gut Genügend Ungenügend'))]
        _lines, rows, positions = self.versions(cells)
        # The strict pattern of today takes the first word after the label.
        strict = rules.evaluate(self.db, rows)
        self.assertEqual((strict.reason, strict.rating), ('accepted_rating', 'A'))
        self.assertEqual(positions.rating_place, 'all_five')
        decision = candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people, positions=positions)
        self.assertEqual((decision.reason, decision.rating, decision.source, decision.case_id),
                         ('scan_rating_unreadable', '', 'scan_unreadable', '2025-111118-111117'))
        # Without positions R2 keeps the strict outcome, as before.
        self.assertEqual(candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people), strict)

    def test_a_template_that_contradicts_the_title_stops_a_strictly_read_scan_too(self):
        people = candidates_module.PersonDirectory(self.db)
        other = (12, 60, 'Ausblick 26MD Name_Vorname_Personalnummer')
        cells = [TITLE, *head('111117', 'Rufname7', 'Nachname7'), *rated((8, 1600, 'Gut')), other]
        _lines, rows, positions = self.versions(cells)
        # Person, title and rating are read strictly; the template names another type.
        self.assertEqual(rules.evaluate(self.db, rows).reason, 'accepted_rating')
        self.assertEqual(positions.template_type, 'outlook')
        self.assertEqual(candidates_module.resolved_document_type(rows, self.filename,
                                                                  template_type=positions.template_type),
                         ('unknown', 'conflict'))
        decision = candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people, positions=positions)
        self.assertEqual((decision.outcome, decision.reason, decision.source),
                         (rules.SCAN_UNREADABLE, 'scan_no_form', 'scan_unreadable'))
        # Without positions the strict outcome stays, as before.
        self.assertEqual(candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people).reason,
                         'accepted_rating')

    def test_template_decides_the_document_type_when_the_title_is_unreadable(self):
        people = candidates_module.PersonDirectory(self.db)
        title = (0, 60, 'Mitarbeitenden—Dialog (MO) unleserlich')
        cells = [title, *head('111117', 'Rufname7', 'Nachname7', pn=False), *rated((8, 1600, 'Gut')), TEMPLATE]
        self.filename = 'Scan_0001_111117.pdf'
        _lines, rows, positions = self.versions(cells)
        self.assertEqual(rules.evaluate(self.db, rows).reason, 'scan_no_form')
        self.assertEqual(candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people).reason,
                         'scan_no_form')
        result = candidates_module.what_if(self.db, rows, '111117', self.filename, positions=positions)
        self.assertEqual((result.kind_source, result.decision.reason), ('template', 'accepted_rating'))
        decision = candidates_module.evaluate_scan_with_r2(self.db, rows, self.filename, people, positions=positions)
        self.assertEqual(decision.reason, 'accepted_rating')


class StandInLayoutOcr(StandInOcr):
    """Delivers given pages (lines column by column, words with positions) per file content."""

    def __init__(self, pages: dict[str, tuple], **values):
        super().__init__({}, **values)
        self.pages = pages

    def read_pdf(self, path):
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        if digest not in self.pages:
            return super().read_pdf(path)
        self.read.append(digest)
        return reading_of(*self.pages[digest])


class DryRunLayoutTest(unittest.TestCase):
    setUp = DryRunReturnsTest.setUp
    tearDown = DryRunReturnsTest.tearDown
    stage = DryRunReturnsTest.stage
    stage_file = DryRunReturnsTest.stage_file
    item = DryRunReturnsTest.item
    hr_import = DryRunReturnsTest.hr_import

    def add_layout_scans(self):
        probation = [TITLE, (1, 60, 'Rückblick auf die Probezeit'),
                     *head('111114', 'Rufname4', 'Nachname4', pn=True)[:3], (2, 1600, '111114'),
                     (8, 60, 'Wird das Arbeitsverhältnis weitergeführt?'), (8, 1600, 'Ja')]
        scans = {
            # Column-wise head and rating far right: read only row by row.
            'columns': ('Rueckblick_2025_Nachname7_Rufname7_111117.pdf',
                        [TITLE, *head('111117', 'Rufname7', 'Nachname7'), *rated((8, 1600, 'Gut')), TEMPLATE]),
            # Same part as the digital PDF of the stock (rating C).
            'pdf_pair': ('Rueckblick_2025_Nachname3_Rufname3_111113.pdf',
                         [TITLE, *head('111113', 'Rufname3', 'Nachname3', manager=('111116', 'Rufname6', 'Nachname6')),
                          *rated((8, 1600, 'Gut'))]),
            # No personnel number, rating in the row below another word.
            'below': ('Rueckblick_2025_Nachname5_Rufname5_111115.pdf',
                      [TITLE, *head('111115', 'Rufname5', 'Nachname5', pn=False),
                       *rated((9, 60, 'Bemerkung'), (9, 900, 'Sehr gut'))]),
            # All five rating words printed, none marked: a check list.
            'checklist': ('Rueckblick_2025_Nachname1_Rufname1_111111.pdf',
                          [TITLE, *head('111111', 'Rufname1', 'Nachname1'),
                           *rated((9, 400, 'Vorzüglich Sehr gut Gut Genügend Ungenügend'))]),
            'probation': ('Rueckblick_Probezeit_Nachname4_Rufname4_111114.pdf', probation),
        }
        pages = {}
        for shade, (key, (filename, cells)) in enumerate(scans.items(), 30):
            self.stage_file(key, filename, image_pdf(self.root / (key + '.pdf'), shade))
            pages[self.item(key)['sha256']] = (columnwise_page(cells),)
        # A scan read without word geometry: both versions stay the same.
        self.stage_file('plain', 'Scan_Nachname2_111112.pdf', image_pdf(self.root / 'plain.pdf', 60))
        plain = columnwise_page([TITLE, *head('111112', 'Rufname2', 'Nachname2')], words=False)
        pages[self.item('plain')['sha256']] = (plain,)
        self.hr_import('pdf_pair', '2025-111116-111113', {'document_kind': 'review', 'pn': '111113', 'rating': 'C'})
        self.hr_import('columns', '2025-111118-111117', {'document_kind': 'review', 'pn': '111117', 'rating': 'B'})
        return StandInLayoutOcr(pages)

    def run_with_ocr(self, reader):
        from webapp.db import close_db
        close_db()
        return dry_run.run(self.database, self.storage, self.output, progress=lambda text: None, ocr=reader)

    def test_row_text_is_measured_beside_the_delivered_lines(self):
        reader = self.add_layout_scans()
        filenames = [row[0] for row in self.db.execute('SELECT original_filename FROM word_pdf_imports')]
        result = self.run_with_ocr(reader)
        by_id = {entry.import_id: entry for entry in result.entries}
        entry = {key: by_id[self.ids[key]] for key in ('columns', 'pdf_pair', 'below', 'checklist', 'probation',
                                                       'plain')}
        # Each scan is read once; the two text versions come from the same reading.
        self.assertEqual(len(reader.read), len(set(reader.read)))
        probe = {key: value.ocr.layout for key, value in entry.items()}
        self.assertEqual(probe['columns'].geometry, ('words',))
        self.assertEqual(probe['plain'].geometry, ('missing',))
        self.assertEqual((probe['columns'].lines, probe['columns'].rows),
                         (layouting.Found(pn=False, name=False, title=True), layouting.Found(True, True, True)))

        def outcome(decision):
            return decision.reason

        # As delivered: strict fails on the person, R2 on the rating.
        self.assertEqual(entry['columns'].ocr.decision.detail, 'scan_pn_missing')
        self.assertEqual(outcome(entry['columns'].probe.with_r2), 'scan_rating_unreadable')
        # Row by row: accepted strictly and with R2.
        self.assertEqual((outcome(probe['columns'].strict), outcome(probe['columns'].with_r2)),
                         ('accepted_rating', 'accepted_rating'))
        self.assertEqual(outcome(entry['columns'].rows_r2), 'accepted_rating')
        self.assertEqual((outcome(probe['below'].strict), outcome(probe['below'].with_r2)),
                         ('scan_identity_unreadable', 'accepted_rating'))
        self.assertEqual(probe['below'].with_r2.rating, 'B')
        self.assertEqual(outcome(probe['probation'].strict), 'accepted_decision')
        self.assertEqual(probe['probation'].positions.decision_place, 'right_one')
        self.assertEqual((probe['checklist'].positions.rating_place, probe['checklist'].positions.ratings_on_page),
                         ('all_five', 5))
        self.assertEqual(probe['plain'].strict, entry['plain'].ocr.decision)
        # Rating by position against the digital PDF and against HR.
        self.assertEqual((probe['pdf_pair'].pdf_answer, probe['pdf_pair'].hr_answer), ('same', 'same'))
        self.assertEqual((probe['columns'].pdf_answer, probe['columns'].hr_answer), ('', 'differs'))

        summary = result.summary_path.read_text(encoding='utf-8')
        self.assertIn('  Zeilen nach Position (Testseite 2): Wortgeometrie vorhanden ja, '
                      'Kopf zeilenweise gelesen ja, Beurteilung rechts gelesen ja', summary)
        section = summary[summary.index('\n16. Zeilenweiser Text'):]
        self.assertLess(summary.index('\n15. Maskiertes'), summary.index('\n16. Zeilenweiser'))
        # Seven scans: the five above, the one without geometry and the textless scan of the stock.
        self.assertIn(f"{'  ohne OCR':<48} {0:6d} von 7    0.0 %", section)
        self.assertIn(f"{'  mit OCR, strenge Regeln':<48} {0:6d} von 7    0.0 %", section)
        self.assertIn(f"{'  mit OCR und R2':<48} {1:6d} von 7   14.3 %", section)
        self.assertIn(f"{'  mit OCR, R2 und zeilenweisem Text':<48} {4:6d} von 7   57.1 %", section)
        self.assertIn(f"{'  Wortgeometrie vorhanden [words]':<64} {5:6d}", section)
        self.assertIn(f"{'  Wortgeometrie fehlt (nicht geliefert) [missing]':<64} {2:6d}", section)
        self.assertIn(f"{'Personalnummer':<44}" + ''.join(f'{count:>9d}' for count in (1, 4, 0, 0, 1, 4)), section)
        self.assertIn(f"{'Name':<44}" + ''.join(f'{count:>9d}' for count in (0, 5, 0, 0, 0, 5)), section)
        strict_change, r2_change = section.split('mit R2 als Regel', 1)
        self.assertIn(f"{'  verbessert (vorher nicht angenommen, jetzt ja)':<66}{3:>11d}{0:>11d}{3:>11d}",
                      strict_change)
        self.assertIn(f"{'  verbessert (vorher nicht angenommen, jetzt ja)':<66}{3:>11d}{0:>11d}{3:>11d}", r2_change)
        self.assertIn(f"{'  verschlechtert (vorher angenommen, jetzt nicht)':<66}{0:>11d}{0:>11d}{0:>11d}", section)
        self.assertIn(f"{'Dateinamen-Vorgabe im Formular erkannt':<66}{1:>11d}{0:>11d}{1:>11d}", section)
        rating = summary[summary.index('\n17. Wo steht'):]
        self.assertIn(f"{'  «Der Gesamteindruck ist» gefunden':<66}{4:>11d}{0:>11d}{4:>11d}", rating)
        self.assertIn(f"{'    genau eines rechts in derselben Zeile':<66}{2:>11d}{0:>11d}{2:>11d}", rating)
        self.assertIn(f"{'    genau eines in der Zeile darunter':<66}{1:>11d}{0:>11d}{1:>11d}", rating)
        self.assertIn(f"{'    alle fünf Wörter auf der Seite (Hinweis auf Ankreuzliste)':<66}"
                      f"{1:>11d}{0:>11d}{1:>11d}", rating)
        # The unmarked check list is not read, although the text pattern finds its first word.
        self.assertEqual(entry['checklist'].ocr.layout.read['rating'], False)
        self.assertIn(f"{'    5 Wörter':<66}{1:>11d}{0:>11d}{1:>11d}", rating)
        self.assertIn('Gegen das PDF desselben Gesprächsteils: verglichen 1, gleich 1, abweichend 0', rating)
        self.assertIn('Gegen den Handentscheid von HR: verglichen 2, gleich 1, abweichend 1', rating)
        self.assertIn(f"{'    genau eines rechts in derselben Zeile':<66}{1:>11d}{0:>11d}{1:>11d}",
                      rating[rating.index('Entscheid der Probezeit'):])
        skeletons = summary[summary.index('\n18. Maskiertes'):]
        self.assertIn('     1  Der Gesamteindruck ist: ⏎ Vorzüglich Sehr gut Gut Genügend Ungenügend', skeletons)
        self.assertIn('  gelesen 3, nicht gelesen 1, davon ohne passende Zeile 0, verschiedene Gerüste 1', skeletons)
        self.assertIn('     1  Name: w9{1} w9{1} PN:', skeletons)
        # Every numbered line from section 15 on is an allowed skeleton.
        skeleton_lines = [line[8:] for line in summary[summary.index('15. Maskiertes'):].splitlines()
                          if re.match(r'^ {0,5}\d+  ', line)]
        self.assertTrue(skeleton_lines)
        for skeleton in skeleton_lines:
            self.assertTrue(allowed_skeleton(skeleton), skeleton)
        for forbidden in (*FORBIDDEN_IN_SUMMARY, *filenames, 'Rufname', 'Nachname', '111117', 'Bemerkung',
                          'Max Muster', 'Musterstadt', '4712', 'Name_Vorname', '25MD', str(self.root),
                          self.root.name):
            self.assertNotIn(forbidden, summary)

        details = result.details_path.read_text(encoding='utf-8-sig')
        rows_csv = list(csv.reader(io.StringIO(details), delimiter=';'))
        values = {int(row[0]): dict(zip(rows_csv[1], row)) for row in rows_csv[2:]}
        columns = values[self.ids['columns']]
        self.assertEqual((columns['Zeilenweise: Wortgeometrie'], columns['Zeilenweise streng: Grundcode'],
                          columns['Zeilenweise mit R2: Grundcode'], columns['Zeilenweise mit R2: Beurteilung/Entscheid'],
                          columns['Lage der Beurteilung'], columns['Zeilenweise: Dokumentart aus']),
                         ('words', 'accepted_rating', 'accepted_rating', 'C', 'right_one', 'text'))
        self.assertEqual(values[self.ids['accepted']]['Lage der Beurteilung'], '')
        for text in ('Gesamteindruck', 'Bemerkung', 'Vorzüglich', 'Musterstadt', '⏎', '9{', 'Name_Vorname'):
            self.assertNotIn(text, details)

    def test_without_word_geometry_both_versions_agree(self):
        DryRunReturnsTest.add_scan_and_feedback_cases(self)
        reader = DryRunReturnsTest.ocr_stand_in(self)
        result = self.run_with_ocr(reader)
        measured = [entry for entry in result.entries if entry.ocr is not None and entry.ocr.status == 'read']
        self.assertTrue(measured)
        for entry in measured:
            self.assertEqual(entry.ocr.layout.strict, entry.ocr.decision)
            self.assertEqual(entry.rows_r2, entry.probe.with_r2)
        summary = result.summary_path.read_text(encoding='utf-8')
        self.assertIn('  verschlechtert (vorher angenommen, jetzt nicht)', summary)
        self.assertNotIn('Erika', summary)


if __name__ == '__main__':
    unittest.main()
