"""Rows from OCR word positions, reading by position and the file name template.

All words, names and numbers are invented. ``columnwise_page`` builds a page
the way Windows-OCR delivered it at the workplace: the lines come column by
column (labels first, values after), the words carry their positions.
"""
from dataclasses import replace
import math
import unittest

from webapp.adapters import windows_ocr
from webapp.services import ocr_layout
from webapp.services import return_candidates as candidates_module

ROW_HEIGHT = 60
WORD_HEIGHT = 30
CHAR_WIDTH = 18
PAGE_SIZE = (2480, 3508)


def columnwise_page(cells, *, index=0, angle=None, words=True):
    """A ``PageReading`` from ``(row, x, text)`` cells, lines in column order.

    ``angle`` turns the word positions clockwise around the page centre (as
    a skewed scan) and reports it as ``text_angle``. ``words=False`` leaves
    out the positions, as an OCR without word geometry would.
    """
    placed = []
    for row, x, text in cells:
        left = x
        for part in text.split():
            width = CHAR_WIDTH * len(part)
            placed.append((x, row, windows_ocr.OcrWord(part, left, 200 + row * ROW_HEIGHT, width, WORD_HEIGHT)))
            left += width + CHAR_WIDTH
    if angle:
        radians = math.radians(angle)
        cx, cy = PAGE_SIZE[0] / 2, PAGE_SIZE[1] / 2
        turned = []
        for x, row, word in placed:
            mx, my = word.x + word.width / 2 - cx, word.y + word.height / 2 - cy
            nx = mx * math.cos(radians) - my * math.sin(radians) + cx
            ny = mx * math.sin(radians) + my * math.cos(radians) + cy
            turned.append((x, row, windows_ocr.OcrWord(word.text, nx - word.width / 2, ny - word.height / 2,
                                                       word.width, word.height)))
        placed = turned
    placed.sort(key=lambda item: (item[0], item[1]))
    lines = [text for _row, _x, text in sorted(cells, key=lambda cell: (cell[1], cell[0]))]
    if not words:
        return windows_ocr.PageReading(index, '\n'.join(lines), 0.3, text_angle=angle)
    return windows_ocr.PageReading(index, '\n'.join(lines), 0.3, text_angle=angle,
                                   words=tuple(word for _x, _row, word in placed), width=PAGE_SIZE[0],
                                   height=PAGE_SIZE[1], geometry=windows_ocr.GEOMETRY_WORDS)


def reading_of(*pages):
    return windows_ocr.DocumentReading(len(pages), tuple(pages), 0.3 * len(pages))


# A two-column form head: labels at the left of each column, values far right.
HEAD = [
    (0, 60, 'Mitarbeitenden-Dialog (MD) - Rückblick'),
    (2, 60, 'Name:'), (2, 400, 'Rufname3 Nachname3'), (2, 1300, 'PN:'), (2, 1600, '111113'),
    (3, 60, 'Name VG:'), (3, 400, 'Rufname6 Nachname6'), (3, 1300, 'PN VG:'), (3, 1600, '111116'),
    (4, 60, 'Rückblick auf:'), (4, 400, '01.01.2025 bis 31.12.2025'), (4, 1300, 'Gespräch vom:'),
    (4, 1600, '15.01.2026'),
]
HEAD_ROWS = ['Mitarbeitenden-Dialog (MD) - Rückblick',
             'Name: Rufname3 Nachname3 PN: 111113',
             'Name VG: Rufname6 Nachname6 PN VG: 111116',
             'Rückblick auf: 01.01.2025 bis 31.12.2025 Gespräch vom: 15.01.2026']


class RowsTest(unittest.TestCase):
    def test_a_two_column_head_is_read_row_by_row(self):
        page = columnwise_page(HEAD)
        # As delivered, labels and values stand on separate lines.
        self.assertEqual(page.text.splitlines()[:5],
                         ['Mitarbeitenden-Dialog (MD) - Rückblick', 'Name:', 'Name VG:', 'Rückblick auf:',
                          'Rufname3 Nachname3'])
        layout = ocr_layout.layout_of(page)
        self.assertTrue(layout.has_geometry)
        self.assertEqual(layout.text.splitlines(), HEAD_ROWS)
        self.assertEqual(ocr_layout.document_row_text(reading_of(page)), '\n'.join(HEAD_ROWS))

    def test_a_skewed_page_is_turned_back_in_either_direction(self):
        for angle in (1.5, -1.5):
            with self.subTest(angle=angle):
                page = columnwise_page(HEAD, angle=angle)
                # Without turning back, the skew breaks the rows apart.
                plain = ocr_layout.page_layout(page.words)
                self.assertNotEqual(plain.text.splitlines(), HEAD_ROWS)
                self.assertEqual(ocr_layout.layout_of(page).text.splitlines(), HEAD_ROWS)
        # A small angle is left as it is.
        page = columnwise_page(HEAD, angle=0.2)
        self.assertEqual(ocr_layout.layout_of(page).text.splitlines(), HEAD_ROWS)
        # An angle reported for word boxes that are already straight does no harm.
        page = replace(columnwise_page(HEAD), text_angle=2.5)
        self.assertEqual(ocr_layout.layout_of(page).text.splitlines(), HEAD_ROWS)

    def test_words_of_different_height_and_slightly_offset_stay_in_one_row(self):
        words = [windows_ocr.OcrWord('Gross', 10, 100, 90, 44), windows_ocr.OcrWord('klein', 120, 112, 60, 22),
                 windows_ocr.OcrWord('tiefer', 200, 108, 60, 30), windows_ocr.OcrWord('Folgezeile', 10, 170, 150, 30)]
        self.assertEqual(ocr_layout.page_layout(words).text, 'Gross klein tiefer\nFolgezeile')

    def test_an_oversized_word_never_merges_rows(self):
        words = [windows_ocr.OcrWord('Unterschrift:', 10, 100, 200, 30),
                 windows_ocr.OcrWord('Datum:', 10, 160, 100, 30),
                 windows_ocr.OcrWord('Ort:', 10, 220, 60, 30),
                 # A signature spanning all three rows, centred on the middle one.
                 windows_ocr.OcrWord('Krakel', 400, 90, 300, 170)]
        layout = ocr_layout.page_layout(words)
        self.assertEqual(layout.text.splitlines(), ['Unterschrift:', 'Datum: Krakel', 'Ort:'])
        # Outside every row it stands alone.
        words[-1] = windows_ocr.OcrWord('Stempel', 400, 400, 300, 170)
        self.assertEqual(ocr_layout.page_layout(words).text.splitlines(),
                         ['Unterschrift:', 'Datum:', 'Ort:', 'Stempel'])

    def test_empty_page_and_missing_geometry_fall_back_to_the_delivered_lines(self):
        empty = windows_ocr.PageReading(0, '', 0.1, geometry=windows_ocr.GEOMETRY_NO_WORDS)
        self.assertEqual((ocr_layout.layout_of(empty).rows, ocr_layout.page_row_text(empty)), ((), ''))
        without = columnwise_page(HEAD, words=False)
        self.assertFalse(ocr_layout.layout_of(without).has_geometry)
        self.assertEqual(ocr_layout.page_row_text(without), without.text)
        # Mixed document: row text where positions exist, lines elsewhere; failed pages are left out.
        failed = windows_ocr.PageReading(2, '', 0.1, error=OSError('defekt'), stage='recognize')
        reading = reading_of(columnwise_page(HEAD), columnwise_page([(0, 60, 'Seite'), (0, 900, 'zwei')],
                                                                    index=1, words=False), failed)
        self.assertEqual(ocr_layout.document_row_text(reading), '\n'.join(HEAD_ROWS) + '\nSeite\nzwei')
        self.assertEqual(len(ocr_layout.document_layouts(reading)), 2)
        self.assertEqual(ocr_layout.page_layout([]), ocr_layout.PageLayout())


class LabelTest(unittest.TestCase):
    def test_labels_are_found_tolerantly_with_words_right_and_below(self):
        page = columnwise_page([(0, 60, 'Der Gesamteindruck ist:'), (0, 1600, 'Sehr gut'),
                                (1, 0, 'Links'), (1, 500, 'darunter'), (2, 60, 'Weiter')])
        layout = ocr_layout.layout_of(page)
        for label in ('Der Gesamteindruck ist', 'der gesamteindruck IST:', 'Der Gesamtelndruck ist'):
            with self.subTest(label=label):
                matches = ocr_layout.find_label(layout, label)
                self.assertEqual([(match.row, match.first, match.last) for match in matches], [(0, 0, 2)])
        match = ocr_layout.find_label(layout, 'Der Gesamteindruck ist')[0]
        self.assertEqual(ocr_layout.words_text(ocr_layout.right_of(layout, match)), 'Sehr gut')
        # Below: only from the start of the label to the right.
        self.assertEqual(ocr_layout.words_text(ocr_layout.below(layout, match)), 'darunter')
        # Short words must match exactly.
        self.assertEqual(ocr_layout.find_label(layout, 'Der Gesamteindruck ich'), [])
        last = ocr_layout.find_label(layout, 'Weiter')[0]
        self.assertEqual(ocr_layout.below(layout, last), ())


class PositionalReadingTest(unittest.TestCase):
    def readings(self, cells):
        return candidates_module.positional_readings([ocr_layout.layout_of(columnwise_page(cells))])

    def test_rating_places(self):
        label = (5, 60, 'Der Gesamteindruck ist:')
        cases = {
            'right_one': ([label, (5, 1600, 'Genügend')], 'D'),
            'below_one': ([label, (6, 60, 'Bemerkung'), (6, 900, 'Sehr gut')], 'B'),
            'near_several': ([label, (5, 1400, 'Gut'), (5, 1700, 'Sehr gut')], ''),
            'elsewhere_one': ([label, (9, 60, 'Vorzüglich')], ''),
            'elsewhere_several': ([label, (9, 60, 'Vorzüglich'), (10, 60, 'Gut')], ''),
            'all_five': ([label, (6, 400, 'Vorzüglich Sehr gut Gut Genügend Ungenügend')], ''),
            'none_on_page': ([label, (9, 60, 'Die Arbeit war gut')], ''),
        }
        for place, (cells, value) in cases.items():
            with self.subTest(place=place):
                found = self.readings(cells)
                self.assertEqual((found.rating_place, found.rating), (place, value))
        self.assertEqual(self.readings(cases['all_five'][0]).ratings_on_page, 5)
        self.assertEqual(self.readings(cases['elsewhere_several'][0]).ratings_on_page, 2)
        # Without the label nothing is read and no place is given.
        found = self.readings([(1, 60, 'Gut')])
        self.assertEqual((found.rating_place, found.rating), ('', ''))
        # Two labels with different values: not unique, and marked as ambiguous
        # so that the text pattern cannot fill the gap with one of them.
        second = (8, 60, 'Der Gesamtelndruck ist:')
        found = self.readings([label, (5, 1600, 'Gut'), second, (8, 1600, 'Genügend')])
        self.assertEqual((found.rating_place, found.rating), ('labels_differ', ''))
        self.assertEqual(candidates_module.combined_answer('review', 'C', found), '')
        # The same value twice, or a second label without a value, stays readable.
        found = self.readings([label, (5, 1600, 'Gut'), second, (8, 1600, 'Gut')])
        self.assertEqual((found.rating_place, found.rating), ('right_one', 'C'))
        found = self.readings([label, second, (8, 1600, 'Gut')])
        self.assertEqual((found.rating_place, found.rating), ('right_one', 'C'))
        # An ambiguous place at any label leaves the rating unread.
        found = self.readings([label, (5, 1600, 'Gut'), second, (8, 1400, 'Gut'), (8, 1700, 'Sehr gut')])
        self.assertEqual((found.rating_place, found.rating), ('near_several', ''))

    def test_a_list_of_options_that_starts_beside_the_label_is_not_a_value(self):
        label = (5, 60, 'Der Gesamteindruck ist:')
        options = ['Vorzüglich', 'Sehr gut', 'Gut', 'Genügend', 'Ungenügend']
        vertical = [label, *((5 + index, 900, option) for index, option in enumerate(options))]
        found = self.readings(vertical)
        self.assertEqual((found.rating_place, found.rating, found.ratings_on_page), ('all_five', '', 5))
        self.assertEqual(candidates_module.combined_answer('review', 'A', found), '')
        # Two options only: several near the label.
        found = self.readings([label, (5, 900, 'Gut'), (6, 900, 'Genügend')])
        self.assertEqual((found.rating_place, found.rating), ('near_several', ''))
        # The same word again in the row below does not make the value ambiguous.
        found = self.readings([label, (5, 900, 'Gut'), (6, 60, 'Die Arbeit war gut')])
        self.assertEqual((found.rating_place, found.rating), ('right_one', 'C'))
        # All five words elsewhere on the page (a legend) leave a single value at the label readable.
        legend = [(12 + index, 60, option) for index, option in enumerate(options)]
        found = self.readings([label, (5, 900, 'Gut'), (6, 60, 'Bemerkungen'), *legend])
        self.assertEqual((found.rating_place, found.rating, found.ratings_on_page), ('right_one', 'C', 5))

    def test_probation_decision_places(self):
        label = (3, 60, 'Wird das Arbeitsverhältnis weitergeführt?')
        cases = {
            'right_one': ([label, (3, 1600, 'Ja')], 'ja'),
            'below_one': ([label, (4, 900, 'Nein')], 'nein'),
            'both': ([label, (3, 1500, 'Ja'), (3, 1700, 'Nein')], ''),
            # «Ja» beside the question, «Nein» in the row below.
            'both ': ([label, (3, 1500, 'Ja'), (4, 1500, 'Nein')], ''),
            'none': ([label, (4, 60, '1. Bestätigung')], ''),
        }
        for place, (cells, value) in cases.items():
            with self.subTest(place=place):
                found = self.readings(cells)
                self.assertEqual((found.decision_place, found.decision), (place.strip(), value))
        second = (7, 60, 'Wird das Arbeitsverhältnis weitergeführt?')
        found = self.readings([label, (3, 1600, 'Ja'), second, (7, 1600, 'Nein')])
        self.assertEqual((found.decision_place, found.decision), ('labels_differ', ''))
        self.assertEqual(candidates_module.combined_answer('probation_review', 'ja', found), '')

    def test_template_type_from_the_file_name_template(self):
        texts = {
            'Rückblick 25MD Name_Vorname_Personalnummer': 'review',
            'Riickblick_Probezeit 25MD Name Vorname Personalnummer': 'probation_review',
            'Bitte speichern als Ausblick_26MD_Name_Vorname_Personalnummer': 'outlook',
            'Rückblick auf: 01.01.2025 Personalnummer:': '',
            'Rückblick zum Thema Personalnummer und weiteres': '',
        }
        for text, expected in texts.items():
            with self.subTest(text=text):
                self.assertEqual(candidates_module.template_document_type(text), expected)
        self.assertEqual(candidates_module.template_document_type(
            'Rückblick 25MD Name_Vorname_Personalnummer', 'Ausblick_26MD_Name_Vorname_Personalnummer'), '')
        # From the rows or from the delivered lines.
        found = candidates_module.positional_readings(
            [ocr_layout.layout_of(columnwise_page([(1, 60, 'Rückblick 25MD Name_Vorname_Personalnummer')]))])
        self.assertEqual(found.template_type, 'review')
        found = candidates_module.positional_readings([], 'Kopf\nAusblick_26MD_Name_Vorname_Personalnummer')
        self.assertEqual(found.template_type, 'outlook')

    def test_document_type_sources_and_contradictions(self):
        def parsed(text, kind=''):
            data = {'document_kind': kind, 'probation': 'nein'} if kind else {}
            return {'text': text, 'data': data}

        resolve = candidates_module.resolved_document_type
        title = 'Mitarbeitenden—Dialog (MD) — Ausblick'
        # Without a template argument: unchanged order (title, tolerant title, file name).
        self.assertEqual(resolve(parsed(title), 'Rueckblick_1.pdf'), ('outlook', 'title_tolerant'))
        self.assertEqual(resolve(parsed('', 'review'), 'Ausblick_1.pdf'), ('review', 'text'))
        self.assertEqual(resolve(parsed(''), 'Ausblick_1.pdf'), ('outlook', 'filename'))
        # With the template: title, then template, then file name.
        self.assertEqual(resolve(parsed(title), 'x.pdf', template_type='outlook'), ('outlook', 'title_tolerant'))
        self.assertEqual(resolve(parsed(''), 'Ausblick_1.pdf', template_type='review'), ('review', 'template'))
        self.assertEqual(resolve(parsed(''), 'Ausblick_1.pdf', template_type=''), ('outlook', 'filename'))
        self.assertEqual(resolve(parsed(''), 'x.pdf', template_type=''), ('unknown', 'none'))
        # Title and template differ: not determinable.
        self.assertEqual(resolve(parsed(title), 'Ausblick_1.pdf', template_type='review'), ('unknown', 'conflict'))
        self.assertEqual(resolve(parsed('', 'review'), 'x.pdf', template_type='outlook'), ('unknown', 'conflict'))


class AdapterGeometryTest(unittest.TestCase):
    def test_page_words_reads_the_projection_defensively(self):
        from types import SimpleNamespace as Namespace

        rect = Namespace(x=10.0, y=20.0, width=30.0, height=12.0)
        lines = [Namespace(text='Name: Wert', words=[Namespace(text='Name:', bounding_rect=rect),
                                                     Namespace(text='Wert', bounding_rect=rect)])]
        words, code = windows_ocr.page_words(lines)
        self.assertEqual(code, windows_ocr.GEOMETRY_WORDS)
        self.assertEqual(words[0], windows_ocr.OcrWord('Name:', 10.0, 20.0, 30.0, 12.0))
        self.assertEqual(windows_ocr.page_words([Namespace(text='ohne Wörter')]), ((), windows_ocr.GEOMETRY_MISSING))
        self.assertEqual(windows_ocr.page_words([Namespace(text='x', words=[Namespace(text='x')])]),
                         ((), windows_ocr.GEOMETRY_MISSING))
        broken = Namespace(text='x', words=[Namespace(text='x', bounding_rect=Namespace(x='kaputt'))])
        self.assertEqual(windows_ocr.page_words([broken]), ((), windows_ocr.GEOMETRY_FAILED))
        self.assertEqual(windows_ocr.page_words([]), ((), windows_ocr.GEOMETRY_NO_WORDS))


if __name__ == '__main__':
    unittest.main()
