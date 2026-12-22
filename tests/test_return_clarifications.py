"""Exceptions of the return rules answered in their line: note, «Geklärt», batch takeover.

Invented data only (synthetic SAP sample and generated PDFs). Each case of the
list goes from the line to the takeover and is checked like a takeover by hand:
``validation_origin`` «manual», the fixed note, the basis in the history.
"""
from html import unescape
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from tests import test_goal_workflow as workflow_fixtures
from tests.test_return_decisions import Fixture, PROBATION
from tests.test_return_rule_pages import PAGE, PageFixture
from tests.test_return_rules import scan_pdf
from webapp.services import return_clarifications as clarifications
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_review
from webapp.services import return_rules as rules

CLARIFIED = PAGE + '&ausgang=clarified'
SCAN_TITLE = 'Mitarbeitenden-Dialog (MD) - Rückblick'
SCAN_PERIOD = 'Rückblick auf: 01.01.2025 bis 31.12.2025 Gespräch vom: 15.01.2026'


def textless_scan(path: Path, colour: str) -> Path:
    """A page image without any text layer (nothing for the text recognition to read)."""
    page = canvas.Canvas(str(path), pagesize=(595, 842))
    page.drawImage(ImageReader(Image.new('RGB', (50, 50), colour)), 0, 0, 595, 842)
    page.save()
    return path


class ClarifyFixture(PageFixture):
    def setUp(self):
        PageFixture.setUp(self)
        decisions.set_mode(self.db, 'propose')

    def clarify(self, import_id, field, value, **extra):
        """An answer that is noted and not taken over: another window holds the lock of the batch actions.

        These tests look at the state between the answer and the takeover. That an answer
        takes the cleared intake over at once is checked in ``test_weniger_eingaenge``.
        """
        with patch('webapp.return_rule_routes.package_lock', side_effect=ValueError('busy')):
            return self.post(f'/ruecklaeufe/regeln/klaeren/{import_id}', field=field, value=value,
                             **extra).get_data(as_text=True)

    def take_over(self):
        return self.post('/ruecklaeufe/regeln/uebernehmen', auswahl='geklaert').get_data(as_text=True)

    def scan(self, name, lines, filename=None):
        return self.stage_file(scan_pdf(self.root / (name + '.pdf'), lines), filename or name + '.pdf')

    def entry(self, import_id):
        return next(entry for entry in decisions.resolved_decisions(self.db) if entry.import_id == import_id)

    def group_of(self, import_id):
        return overview.group_of(self.entry(import_id))

    def options(self, import_id):
        return clarifications.options_for(self.db, self.entry(import_id))

    def case(self, case_id):
        return self.db.execute('SELECT * FROM dialog_cases WHERE case_id=?', (case_id,)).fetchone()

    def assert_taken_over_by_hr(self, import_id, codes, *, case_id=None):
        """Taken over like by hand: manual origin, fixed note, basis naming what HR gave."""
        item = self.item(import_id)
        self.assertEqual(item['status'], 'imported')
        if case_id:
            self.assertEqual(item['case_id'], case_id)
        state = return_review.view(self.db, item['official_document_id'])
        self.assertEqual(state['validation_origin'], 'manual')
        basis = [entry['reason'] for entry in state['history'] if entry['action'] in ('data_validated', 'data_automated')]
        self.assertEqual(basis, [return_review.given_basis(codes)])
        self.assertNotIn('vollständig am Original geprüft', basis[0])
        self.assertTrue(item['review_note'].startswith(clarifications.note(codes)), item['review_note'])
        reviewed = json.loads(item['reviewed_json'])
        self.assertEqual(reviewed['_rules']['clarified'], codes)
        self.assertEqual(self.record(import_id)['apply_code'], 'applied')
        audit = self.db.execute("""SELECT details_json FROM audit_log WHERE action='return_rules_applied'
            AND object_id=?""", (str(import_id),)).fetchone()
        self.assertEqual(json.loads(audit[0])['clarified'], codes)
        return state


class CasesTest(ClarifyFixture, unittest.TestCase):
    """One test per case of the list, from the line to the takeover."""

    def test_rating_read_on_the_original(self):
        item = self.stage('request', rating='Unbekannt')
        html = self.page()
        self.assertIn('Gesamtbeurteilung am Original ablesen:', html)
        for label in ('A · Vorzüglich', 'B · Sehr gut', 'C · Gut', 'D · Genügend', 'E · Ungenügend'):
            self.assertIn(label, html)
        self.assertIn('role="group" aria-label="Gesamtbeurteilung"', html)
        self.assertIn(f'/word-pdf-imports/{item}/original" target="_blank"', html)
        self.assertIn('Alle Angaben', html)
        html = self.clarify(item, 'answer', 'B')
        self.assertIn('Vorgemerkt. Der Eingang ist jetzt geklärt und steht unter «Geklärt». In einem anderen Fenster '
                      'läuft gerade eine Auswertung oder Übernahme. Danach übernimmst du ihn mit «Den geklärten '
                      'Rücklauf übernehmen» oben auf der Seite.', unescape(html))
        self.assertIn('1 geklärt', html)
        self.assertNotIn('Gesamtbeurteilung am Original ablesen:', html)
        self.assertEqual(self.group_of(item), overview.CLARIFIED)
        html = self.page(CLARIFIED)
        self.assertIn('Vorgemerkt: Gesamtbeurteilung B · Sehr gut', html)
        self.assertIn('Zurücknehmen', html)
        self.assertIn('Durch Angaben von HR eindeutig', html)
        self.assertIn('Den geklärten Rücklauf übernehmen', html)
        self.assertEqual(self.item(item)['status'], 'pending')
        html = self.take_over()
        self.assertIn('Übernahme beendet.', html)
        self.assertIn('1 übernommen.', html)
        self.assertEqual(len(self.backups()), 1)
        self.assert_taken_over_by_hr(item, ['rating'], case_id=self.case_id)
        self.assertEqual(self.case(self.case_id)['overall_rating_code'], 'B')

    def test_rating_of_an_unreadable_scan(self):
        item = self.scan('scan', [SCAN_TITLE, 'Name: Rufname5 Nachname5 PN: 111115', SCAN_PERIOD])
        self.assertEqual(self.entry(item).decision.reason, 'scan_rating_unreadable')
        self.assertEqual(self.options(item)['kind'], 'rating')
        self.clarify(item, 'answer', 'D')
        self.take_over()
        state = self.assert_taken_over_by_hr(item, ['rating'], case_id='2025-111117-111115')
        self.assertEqual(state['source_role'], 'scan')
        self.assertEqual(self.case('2025-111117-111115')['overall_rating_code'], 'D')
        self.assertTrue(state['scan_required'])
        self.assertFalse(state['scan_missing'])

    def test_decision_of_a_probation_review(self):
        # A scan: the decision is read on the original (a digital form with an empty field only allows a request).
        item = self.scan('probation', ['Mitarbeitenden-Dialog (MD) - Rückblick auf die Probezeit',
                                       'Name: Rufname4 Nachname4 PN: 111114',
                                       'Wird das Arbeitsverhältnis weitergeführt? Bitte wählen'])
        decision = self.entry(item).decision
        self.assertEqual((decision.reason, decision.source), ('decision_missing', 'scan_readable'))
        html = self.page()
        self.assertIn('Wird das Arbeitsverhältnis weitergeführt? Am Original ablesen:', html)
        self.assertIn('aria-label="Weiterbeschäftigung"', html)
        self.clarify(item, 'answer', 'nein')
        self.assertEqual(self.entry(item).decision.employment_decision, 'nein')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['decision'])
        reviewed = json.loads(self.item(item)['reviewed_json'])
        self.assertEqual(reviewed['data']['employment_continues'], 'nein')
        employment = self.db.execute("SELECT * FROM employment_assignments WHERE person_number='111114'").fetchone()
        event = self.db.execute("""SELECT e.period_start,e.period_end FROM dialog_events e
            JOIN employment_assignments a ON a.id=e.employment_id
            WHERE a.person_number='111114' AND e.event_type='probation_review'""").fetchone()
        self.assertEqual(tuple(event), rules.probation_period(employment))

    def test_empty_field_of_a_digital_form_asks_nothing(self):
        rating = self.stage('request', rating='')
        decision = self.stage('probation', employment_continues='', **PROBATION)
        unknown = self.stage('unknown_rating', rating='Unbekannt', pn='111115', manager='111117')
        self.assertEqual(self.entry(rating).decision.reason, 'rating_missing')
        self.assertEqual(self.entry(decision).decision.reason, 'decision_missing')
        for item in (rating, decision):
            with self.subTest(item=item):
                self.assertEqual(self.options(item)['kind'], '')
                for value in ('B', 'ja'):
                    self.assertIn('Diese Angabe passt nicht zur offenen Frage.', self.clarify(item, 'answer', value))
        self.assertEqual(self.count('hr_return_rule_clarifications'), 0)
        # A value that is there but not recognised is still read on the original.
        self.assertEqual(self.options(unknown)['kind'], 'rating')
        html = self.page()
        self.assertEqual(html.count('Gesamtbeurteilung am Original ablesen:'), 1)
        self.assertNotIn('Wird das Arbeitsverhältnis weitergeführt? Am Original ablesen:', html)

    def test_contradiction_conducted_or_not(self):
        conducted = self.stage('conducted', conducted='Nein', pn='111115', manager='111117')
        waived = self.stage('waived', conducted='Nein', blank_optional=True, pn='111117', manager='111118')
        for item in (conducted, waived):
            self.assertEqual(self.entry(item).decision.reason, 'not_conducted_contradiction')
        html = self.page()
        self.assertIn('Wurde das Gespräch durchgeführt?', html)
        self.assertIn('Gespräch wurde durchgeführt', html)
        self.assertIn('Nicht durchgeführt', html)
        self.clarify(conducted, 'conducted', 'ja')
        self.clarify(waived, 'conducted', 'nein')
        self.assertEqual(self.entry(conducted).decision.reason, 'accepted_rating')
        self.assertEqual(self.entry(waived).decision.reason, 'accepted_not_conducted')
        self.take_over()
        self.assert_taken_over_by_hr(conducted, ['conducted'], case_id='2025-111117-111115')
        case = self.case('2025-111117-111115')
        self.assertEqual(case['overall_rating_code'], 'C')
        self.assertEqual(json.loads(case['data_json'])['review']['conducted'], '')
        self.assert_taken_over_by_hr(waived, ['not_conducted'], case_id='2025-111118-111117')
        variant = self.db.execute("SELECT variant FROM official_documents WHERE case_id='2025-111118-111117'").fetchone()
        self.assertEqual(variant[0], 'administrative')
        self.assertEqual(self.case('2025-111118-111117')['overall_rating_code'], '')

    def test_person_only_in_the_file_name(self):
        item = self.stage('named', pn='', manager='111118', filename='Rückblick_2025_Nachname7_111117.pdf')
        self.assertEqual(self.entry(item).decision.reason, 'pn_filename_only')
        html = self.page()
        self.assertIn('Ist das Dokument von Rufname7 Nachname7?', html)
        self.assertIn('Ja, ist Rufname7 Nachname7', html)
        self.assertIn(f'suche={item}', html)
        self.assertIn('Andere Person', html)
        self.clarify(item, 'person_number', '111117')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['person'], case_id='2025-111118-111117')

    def test_person_searched_by_name(self):
        item = self.stage('unnamed', pn='', manager='111117', employee_name='Niemand Bekannt')
        self.assertEqual(self.entry(item).decision.reason, 'pn_missing')
        html = self.page()
        self.assertIn('Von wem ist das Dokument?', html)
        self.assertIn('name="suche"', html)
        html = self.page(PAGE + f'&suche={item}&q=Nachname5')
        self.assertIn('Rufname5 Nachname5 · Personalnummer 111115', html)
        self.assertIn('aria-label="Gefundene Personen"', html)
        self.assertIn('Keine Person gefunden.', self.page(PAGE + f'&suche={item}&q=Gibtsnicht'))
        self.clarify(item, 'person_number', '111115')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['person'], case_id='2025-111117-111115')

    def test_person_of_a_scan_that_cannot_be_read(self):
        item = self.scan('scan', [SCAN_TITLE, 'Name: Wer Auch PN: 999998', SCAN_PERIOD, 'Der Gesamteindruck ist: Gut'])
        decision = self.entry(item).decision
        self.assertEqual((decision.reason, decision.detail), ('scan_identity_unreadable', 'scan_pn_unknown'))
        self.assertEqual(self.options(item)['kind'], 'person')
        self.clarify(item, 'person_number', '111113')
        self.assertEqual(self.entry(item).decision.reason, 'accepted_rating')
        self.take_over()
        state = self.assert_taken_over_by_hr(item, ['person'], case_id=self.case_id)
        self.assertEqual(state['source_role'], 'scan')
        self.assertEqual(self.case(self.case_id)['overall_rating_code'], 'C')

    def test_two_persons_in_question(self):
        item = self.stage('conflict', pn='111111', employee_name='Rufname3 Nachname3')
        self.assertEqual(self.entry(item).decision.reason, 'identity_conflict')
        html = self.page()
        self.assertIn('Welche Person ist gemeint?', html)
        self.assertIn('Rufname1 Nachname1 · Personalnummer 111111', html)
        self.assertIn('Rufname3 Nachname3 · Personalnummer 111113', html)
        self.clarify(item, 'person_number', '111113')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['person'], case_id=self.case_id)

    def test_scan_without_recognised_form(self):
        item = self.scan('noform', ['Name: Rufname7 Nachname7 PN: 111117', 'Der Gesamteindruck ist: Sehr gut'])
        self.assertEqual(self.entry(item).decision.reason, 'scan_no_form')
        html = self.page()
        self.assertIn('Ist das ein MD-Dokument?', html)
        self.assertIn('Kein MD-Dokument', html)
        self.assertIn('Doch MD-Dokument:', html)
        for label in ('Rückblick', 'Rückblick Probezeit', 'Ausblick'):
            self.assertIn(f'value="{dict((v, k) for k, v in clarifications.DOCUMENT_CHOICES)[label]}">{label}<', html)
        self.clarify(item, 'document_type', 'review')
        self.assertEqual(self.entry(item).decision.reason, 'accepted_rating')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['document_type'], case_id='2025-111118-111117')
        self.assertEqual(self.case('2025-111118-111117')['overall_rating_code'], 'B')

    def test_scan_without_form_and_person_asks_one_after_the_other(self):
        item = self.scan('blank', ['Ein Blatt ohne Kopfzeile', 'Der Gesamteindruck ist: Gut'])
        self.assertEqual(self.entry(item).decision.reason, 'scan_no_form')
        self.clarify(item, 'document_type', 'review')
        decision = self.entry(item).decision
        self.assertEqual((decision.reason, decision.document_type), ('scan_identity_unreadable', 'review'))
        self.assertEqual(self.options(item)['kind'], 'person')
        self.assertIn('Vorgemerkt: Dokumentart: Rückblick', self.page())
        self.clarify(item, 'person_number', '111113')
        self.assertEqual(self.entry(item).decision.reason, 'accepted_rating')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['document_type', 'person'], case_id=self.case_id)

    def test_two_scans_without_text_are_not_the_same_content(self):
        # Two different sheets nobody could read, assigned by HR to the same conversation.
        items = [self.stage_file(textless_scan(self.root / f'{name}.pdf', colour), f'{name}.pdf')
                 for name, colour in (('eins', 'white'), ('zwei', 'lightgrey'))]
        for item in items:
            self.assertEqual(self.entry(item).decision.reason, 'scan_no_text')
            self.assertEqual(self.entry(item).decision.fingerprint, '')
            self.clarify(item, 'document_type', 'review')
            self.clarify(item, 'person_number', '111113')
        for item in items:
            # Neither is a copy of the other: each line still asks for the rating.
            self.assertEqual(self.entry(item).decision.reason, 'scan_rating_unreadable')
            self.assertEqual(self.options(item)['kind'], 'rating')
        self.clarify(items[0], 'answer', 'B')
        self.assertEqual(self.entry(items[0]).decision.reason, 'accepted_rating')
        self.assertEqual(self.entry(items[1]).decision.reason, 'competing_version')

    def test_not_an_md_document_is_closed_in_its_line(self):
        scan = self.scan('blank', ['Ein Blatt ohne Kopfzeile'])
        letter = self.letter()
        self.assertEqual(self.entry(letter).decision.reason, 'not_md_document')
        options = self.options(letter)
        self.assertEqual((options['settle'], options['choices']), ('not_md', []))
        html = self.post(f'/ruecklaeufe/regeln/erledigen/{scan}', kind='not_md').get_data(as_text=True)
        self.assertIn('Als «kein MD-Dokument» erledigt.', html)
        state = self.db.execute('SELECT dismissed,reason FROM workflow_pdf_state WHERE import_id=?', (scan,)).fetchone()
        self.assertEqual(tuple(state), (1, decisions.NOT_MD_BY_HR))
        self.assertEqual(json.loads(self.item(scan)['reviewed_json'])['_intake']['classification'], 'not_md')
        # Only where the rules found no form; a readable review is not closed this way.
        review = self.stage('review')
        html = self.post(f'/ruecklaeufe/regeln/erledigen/{review}', kind='not_md').get_data(as_text=True)
        self.assertIn('Nicht erledigt', html)
        self.assertEqual(self.status(review), ['pending'])

    def test_several_parts_and_other_manager(self):
        other = self.stage('other', pn='111111', manager='111118', marker='Andere Führung')
        self.assertEqual(self.entry(other).decision.reason, 'manager_mismatch')
        html = self.page()
        self.assertIn('Zu welchem Gespräch gehört das Dokument?', html)
        self.assertIn('2025 · Führungskraft Rufname6 Nachname6 · Anstellung 2', html)
        self.assertIn('2025 · Führungskraft Rufname7 Nachname7 · Anstellung 2', html)
        self.clarify(other, 'case_id', '2025-111117-111111')
        self.take_over()
        self.assert_taken_over_by_hr(other, ['part'], case_id='2025-111117-111111')
        self.assertTrue(self.item(other)['review_note'].endswith(decisions.MANAGER_DIFFERS_NOTE))

    def test_several_parts_without_manager(self):
        item = self.stage('several', pn='111111', blank_optional=True)
        self.assertEqual(self.entry(item).decision.reason, 'multiple_parts')
        self.assertEqual({choice['value'] for choice in self.options(item)['choices']},
                         {'2025-111116-111111', '2025-111117-111111'})
        self.clarify(item, 'case_id', '2025-111116-111111')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['part'], case_id='2025-111116-111111')

    def test_employment_chosen_for_a_new_part(self):
        import_id = self.db.execute("SELECT last_import_id FROM persons WHERE person_number='111114'").fetchone()[0]
        with self.db:
            employment = self.db.execute('''INSERT INTO employment_assignments(person_number,assignment_number,org_unit,
                entry_date,probation_end,last_import_id,updated_at) VALUES ('111114','5','abt2','2025-09-01','2025-11-30',?,
                '2026-01-01')''', (import_id,)).lastrowid
            self.db.execute('''INSERT INTO manager_assignments(employment_id,manager_person_number,source,sap_import_id,
                valid_from,created_at,updated_at) VALUES (?,'111118','sap',?,'2025-09-01','2026-01-01','2026-01-01')''',
                            (employment, import_id))
        item = self.stage('probation', **PROBATION)
        decision = self.entry(item).decision
        self.assertEqual((decision.reason, decision.detail), ('no_matching_part', 'part_employments_multiple'))
        html = self.page()
        self.assertIn('Zu welcher Anstellung gehört das Dokument?', html)
        self.assertIn('Anstellung 5', html)
        self.clarify(item, 'assignment', '5')
        decision = self.entry(item).decision
        self.assertEqual((decision.reason, decision.creates_part), ('accepted_decision', True))
        self.take_over()
        self.assert_taken_over_by_hr(item, ['assignment'])
        event = self.db.execute("""SELECT a.assignment_number FROM dialog_events e
            JOIN employment_assignments a ON a.id=e.employment_id
            WHERE a.person_number='111114' AND e.event_type='probation_review'""").fetchall()
        self.assertEqual([row[0] for row in event], ['5'])

    def test_duplicate_is_closed_in_its_line(self):
        from tests.test_return_rules import resaved
        first = self.stage('review')
        copy = self.stage_file(resaved(self.root / 'review.pdf', self.root / 'copy.pdf'), 'Kopie.pdf')
        self.assertEqual(self.options(copy)['settle'], 'duplicate')
        self.assertIn('Als Dublette erledigen', self.page())
        html = self.post(f'/ruecklaeufe/regeln/erledigen/{copy}', kind='duplicate', ausgang='duplicate').get_data(
            as_text=True)
        self.assertIn('Als Dublette erledigt.', html)
        self.assertEqual(self.status(first, copy), ['pending', 'duplicate'])
        self.assertEqual(self.item(copy)['duplicate_of'], first)
        self.assertIn('von HR in der Prüfliste bestätigt', self.item(copy)['review_note'])

    def test_unknown_number_without_a_known_name_offers_the_search_and_the_next_import(self):
        item = self.stage('unknown', pn='999999', manager='111116')
        self.assertEqual(self.entry(item).decision.reason, 'person_unknown')
        options = self.options(item)
        self.assertEqual((options['kind'], options['choices'], options['search']), ('person', [], True))
        html = self.page()
        self.assertIn('Von wem ist das Dokument?', html)
        self.assertIn('name="suche"', html)
        self.assertIn('Ist die Person neu, wird nach dem nächsten Stammdaten-Import neu ausgewertet.', html)

    def test_mistyped_number_with_the_name_of_one_person_is_confirmed_in_the_line(self):
        item = self.stage('typo', pn='999999', manager='111117', employee_name='Rufname5 Nachname5')
        self.assertEqual(self.entry(item).decision.reason, 'person_unknown')
        html = self.page()
        self.assertIn('Ist das Dokument von Rufname5 Nachname5 (Personalnummer 111115)?', html)
        self.assertIn('Ja, ist Rufname5 Nachname5', html)
        self.assertIn('Andere Person', html)
        self.assertIn('Ist die Person neu, wird nach dem nächsten Stammdaten-Import neu ausgewertet.', html)
        self.clarify(item, 'person_number', '111115')
        self.take_over()
        self.assert_taken_over_by_hr(item, ['person'], case_id='2025-111117-111115')

    def test_mistyped_number_with_a_name_two_people_share_proposes_nobody(self):
        with self.db:
            self.db.execute("UPDATE persons SET first_name='Rufname5',last_name='Nachname5' WHERE person_number='111114'")
        item = self.stage('shared', pn='999999', manager='111117', employee_name='Rufname5 Nachname5')
        options = self.options(item)
        self.assertEqual((options['kind'], options['choices'], options['search']), ('person', [], True))

    def test_other_master_data_reasons_point_to_the_next_import(self):
        decision = rules.decide('entry_date_missing', document_type='review')
        entry = decisions.ResolvedEntry(1, decision, decision, {'apply_code': ''})
        options = clarifications.options_for(self.db, entry)
        self.assertEqual((options['kind'], options['note'], options['search']),
                         ('master_data', 'Nach dem nächsten Stammdaten-Import wird neu ausgewertet.', False))


class RulesAndTakeoverTest(ClarifyFixture, unittest.TestCase):
    def test_take_back(self):
        item = self.stage('request', rating='Unbekannt')
        self.clarify(item, 'answer', 'A')
        self.assertEqual(self.group_of(item), overview.CLARIFIED)
        html = self.post(f'/ruecklaeufe/regeln/klaeren/{item}/zuruecknehmen', ausgang='clarified').get_data(as_text=True)
        self.assertIn('Angaben zurückgenommen.', html)
        self.assertEqual(self.entry(item).decision.reason, 'rating_not_recognized')
        self.assertFalse(self.entry(item).clarified)
        self.assertIn('Gesamtbeurteilung am Original ablesen:', self.page())
        self.assertTrue(self.db.execute("SELECT 1 FROM audit_log WHERE action='return_rules_clarification_cleared'"
                                        ).fetchone())

    def test_invalid_values_are_refused(self):
        rating = self.stage('request', rating='Unbekannt')
        unnamed = self.stage('unnamed', pn='', manager='111117', employee_name='Niemand Bekannt', marker='x')
        parts = self.stage('several', pn='111111', blank_optional=True)
        refused = [(rating, 'answer', 'F'), (rating, 'answer', 'ja'), (rating, 'person_number', '111113'),
                   (rating, 'case_id', self.case_id), (unnamed, 'person_number', '999999'),
                   (unnamed, 'answer', 'B'), (parts, 'case_id', self.case_id), (parts, 'unbekannt', 'x'),
                   (parts, 'case_id', '')]
        for import_id, field, value in refused:
            with self.subTest(field=field, value=value):
                html = self.clarify(import_id, field, value)
                self.assertIn('Diese Angabe passt nicht zur offenen Frage.', html)
        self.assertEqual(self.count('hr_return_rule_clarifications'), 0)
        # Without the page token nothing is noted; with the setting off neither.
        response = self.client.post(f'/ruecklaeufe/regeln/klaeren/{rating}', data={'field': 'answer', 'value': 'B'})
        self.assertEqual(response.status_code, 400)
        decisions.set_mode(self.db, 'off')
        response = self.client.post(f'/ruecklaeufe/regeln/klaeren/{rating}',
                                    data={'field': 'answer', 'value': 'B', 'csrf_token': self.csrf})
        self.assertEqual(response.status_code, 409)
        with self.assertRaises(ValueError):
            clarifications.store(self.db, rating, 'answer', 'B')
        self.assertEqual(self.count('hr_return_rule_clarifications'), 0)

    def test_stale_clarification_is_ignored_shown_and_removed(self):
        item = self.stage('request', rating='Unbekannt')
        self.clarify(item, 'answer', 'C')
        with self.db:
            self.db.execute("UPDATE hr_return_rule_clarifications SET rules_version='2000-01-01.1'")
        entry = self.entry(item)
        self.assertEqual((entry.clarified, entry.decision.reason), (False, 'rating_not_recognized'))
        self.assertEqual(clarifications.stale_ids(self.db), {item})
        self.assertIn('Die vorgemerkte Angabe gilt nicht mehr', self.page())
        self.assertEqual(decisions.apply_all_accepted(self.db, backup=lambda db: 'x.zip', selection='clarified').counts,
                         {})
        decisions.refresh_open(self.db)
        self.assertEqual(self.count('hr_return_rule_clarifications'), 0)
        self.assertNotIn('Die vorgemerkte Angabe gilt nicht mehr', self.page())
        # A new answer replaces a stale one.
        self.clarify(item, 'answer', 'C')
        self.assertTrue(self.entry(item).clarified)

    def test_clarified_intake_still_meets_the_rules_between_returns(self):
        first = self.stage('review')
        unnamed = self.stage('unnamed', pn='', manager='111116', employee_name='Niemand Bekannt', marker='Andere Fassung')
        self.assertEqual(self.entry(unnamed).decision.reason, 'pn_missing')
        self.clarify(unnamed, 'person_number', '111113')
        entry = self.entry(unnamed)
        self.assertEqual((entry.clarified, entry.raw.reason, entry.decision.reason),
                         (True, 'accepted_rating', 'competing_version'))
        self.assertEqual(self.group_of(unnamed), rules.ASSIGN)
        self.assertEqual(self.options(unnamed)['kind'], '')
        self.assertIn('Vorgemerkt: Person: Rufname3 Nachname3', self.page())
        result = decisions.apply_all_accepted(self.db, backup=lambda db: 'x.zip', selection='clarified')
        self.assertEqual(result.counts, {})
        self.assertEqual(decisions.apply_accepted(self.db, first).code, 'applied')
        self.assertEqual(self.status(unnamed), ['pending'])

    def test_clarified_intake_turns_another_one_into_a_competing_version(self):
        request = self.stage('request', rating='Unbekannt')
        later = self.stage('later', marker='Andere Fassung')
        self.assertEqual(self.entry(later).decision.reason, 'accepted_rating')
        self.clarify(request, 'answer', 'B')
        self.assertEqual(self.entry(later).decision.reason, 'competing_version')
        self.assertEqual(self.group_of(request), overview.CLARIFIED)

    def test_mode_apply_takes_over_clarified_intakes_only_with_the_button(self):
        decisions.set_mode(self.db, 'apply')
        self.use_ocr(None)
        request = self.stage('request', rating='Unbekannt')
        self.clarify(request, 'answer', 'B')
        other = self.stage('other', pn='111115', manager='111117')
        self.assertEqual(self.status(request, other), ['pending', 'imported'])
        self.assertEqual(decisions.apply_accepted(self.db, request).code, 'clarified_pending')
        self.assertEqual(decisions.apply_accepted(self.db, other).code, 'not_pending')
        # «Alle eindeutigen» leaves it as well; its own button takes it over.
        self.post('/ruecklaeufe/regeln/uebernehmen')
        self.assertEqual(self.status(request), ['pending'])
        self.take_over()
        self.assert_taken_over_by_hr(request, ['rating'])
        self.assertEqual(self.record(other)['apply_code'], 'applied')
        state = return_review.view(self.db, self.item(other)['official_document_id'])
        self.assertEqual(state['validation_origin'], 'automatic')

    def test_clarified_decision_is_computed_again_before_the_takeover(self):
        item = self.stage('request', rating='Unbekannt')
        self.clarify(item, 'answer', 'B')
        stored = json.loads(self.db.execute('SELECT decision_json FROM hr_return_rule_clarifications').fetchone()[0])
        with self.db:
            self.db.execute('UPDATE hr_return_rule_clarifications SET decision_json=?',
                            (json.dumps({**stored, 'rating': 'A'}),))
        self.assertEqual(decisions.apply_accepted(self.db, item, clarified=True).code, 'decision_changed')
        self.assertEqual(self.entry(item).decision.rating, 'B')
        self.assertEqual(decisions.apply_accepted(self.db, item, clarified=True).code, 'applied')
        self.assertEqual(self.case(self.case_id)['overall_rating_code'], 'B')

    def test_takeover_is_by_the_person_who_clarified(self):
        self.app.config['AUTH_DISABLED'] = False
        with self.db:
            user = self.db.execute('''INSERT INTO app_users(email,password_hash,role,created_at,updated_at)
                VALUES ('hr@example.invalid','x','hr_admin','2026-01-01','2026-01-01')''').lastrowid
        with self.client.session_transaction() as session:
            session.update(user_id=user, session_version=1)
        item = self.stage('request', rating='Unbekannt')
        self.clarify(item, 'answer', 'E')
        self.assertEqual(self.db.execute('SELECT user_id FROM hr_return_rule_clarifications').fetchone()[0], user)
        audit = self.db.execute("SELECT user_id,details_json FROM audit_log WHERE action='return_rules_clarified'"
                                ).fetchone()
        self.assertEqual((audit[0], json.loads(audit[1])['field']), (user, 'answer'))
        self.take_over()
        state = self.assert_taken_over_by_hr(item, ['rating'])
        self.assertEqual(state['validated_by'], user)
        self.assertEqual(self.item(item)['reviewed_by'], user)

    def test_counts_and_buttons(self):
        self.stage('review')
        request = self.stage('request', rating='Unbekannt', pn='111115', manager='111117')
        self.clarify(request, 'answer', 'C')
        html = self.page()
        self.assertIn('1 eindeutig · 1 geklärt', html)
        self.assertIn('Den eindeutigen Rücklauf übernehmen', html)
        self.assertIn('Den geklärten Rücklauf übernehmen', html)
        self.assertIn('1 geklärten anzeigen', html)
        texts = overview._texts(3, 0, 0, 0, 12)
        self.assertEqual((texts['apply_clarified'], texts['show_clarified']),
                         ('12 geklärte übernehmen', '12 geklärte anzeigen'))
        self.assertEqual(overview.count_text({'accepted': 2, 'clarified': 3}), '2 eindeutig · 3 geklärt')

    def test_texts_have_no_sharp_s(self):
        options = []
        for reason in ('rating_missing', 'decision_missing', 'not_conducted_contradiction', 'person_unknown'):
            document_type = 'probation_review' if reason == 'decision_missing' else 'review'
            decision = rules.decide(reason, document_type=document_type, case_id='x')
            entry = decisions.ResolvedEntry(1, decision, decision, {'apply_code': ''})
            options.append(clarifications.options_for(self.db, entry))
        texts = [json.dumps(options, ensure_ascii=False), clarifications.MASTER_DATA_TEXT, clarifications.UNFIT,
                 *return_review.GIVEN_BY_HR.values(), clarifications.note(list(return_review.GIVEN_BY_HR)),
                 decisions.NOT_MD_BY_HR, decisions.MANAGER_DIFFERS_NOTE, *overview._texts(1, 1, 1, 1, 1).values(),
                 *overview._texts(2, 2, 1, 2, 2).values()]
        source = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('return_rule_routes.py', 'services/return_clarifications.py', 'templates/intake/_return_rules_list.html'):
            texts.append((source / name).read_text(encoding='utf-8'))
        self.assertFalse([text for text in texts if 'ß' in text])


class RefreshTest(ClarifyFixture, unittest.TestCase):
    def add_person(self):
        import_id = self.db.execute("SELECT last_import_id FROM persons WHERE person_number='111113'").fetchone()[0]
        with self.db:
            self.db.execute('''INSERT INTO persons(person_number,first_name,last_name,last_import_id,updated_at)
                VALUES ('999999','Rufname9','Nachname9',?,'2026-01-01')''', (import_id,))
            self.db.execute('''INSERT INTO employees(pn,first_name,last_name,org_unit,active,last_import_id,updated_at)
                VALUES ('999999','Rufname9','Nachname9','abt1',1,?,'2026-01-01')''', (import_id,))
            employment = self.db.execute('''INSERT INTO employment_assignments(person_number,assignment_number,org_unit,
                entry_date,last_import_id,updated_at) VALUES ('999999','1','abt1','2020-01-01',?,'2026-01-01')''',
                                         (import_id,)).lastrowid
            self.db.execute('''INSERT INTO manager_assignments(employment_id,manager_person_number,source,sap_import_id,
                valid_from,created_at,updated_at) VALUES (?,'111116','sap',?,'2020-01-01','2026-01-01','2026-01-01')''',
                            (employment, import_id))

    def test_new_person_in_the_stock_makes_the_intake_clear(self):
        item = self.stage('unknown', pn='999999', manager='111116')
        self.assertEqual(self.entry(item).decision.reason, 'person_unknown')
        self.add_person()
        # Stored decisions do not change by themselves.
        self.assertEqual(self.entry(item).decision.reason, 'person_unknown')
        decisions.after_master_data_change(self.db)
        decision = self.entry(item).decision
        self.assertEqual((decision.reason, decision.creates_part), ('accepted_rating', True))
        self.assertEqual(self.group_of(item), rules.ACCEPTED)
        self.assertFalse(decisions.refresh_pending(self.db))
        self.assertEqual(decisions.apply_accepted(self.db, item).code, 'applied')

    def test_refresh_in_steps_from_the_page_keeps_clarifications(self):
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = 1
        unknown = self.stage('unknown', pn='999999', manager='111116')
        request = self.stage('request', rating='Unbekannt', pn='111115', manager='111117')
        self.clarify(request, 'answer', 'B')
        self.add_person()
        with patch.object(decisions, 'refresh_open', return_value={'refreshed': 0, 'changed': 0, 'remaining': True,
                                                                   'failed': 0}):
            decisions.after_master_data_change(self.db)
        self.assertTrue(decisions.refresh_pending(self.db))
        html = self.page()
        self.assertIn('Noch nicht alle offenen Eingänge sind neu ausgewertet', html)
        response = self.client.post('/ruecklaeufe/regeln/neu-auswerten', data={'csrf_token': self.csrf})
        self.assertIn('weiter=neu-auswerten', response.headers['Location'])
        html = self.page(PAGE + '&weiter=neu-auswerten')
        self.assertIn('Weiter neu auswerten', html)
        self.assertIn('data-auto-continue', html)
        html = self.post('/ruecklaeufe/regeln/neu-auswerten').get_data(as_text=True)
        self.assertIn('Alle offenen Eingänge sind neu ausgewertet.', html)
        self.assertFalse(decisions.refresh_pending(self.db))
        self.assertEqual(self.entry(unknown).decision.reason, 'accepted_rating')
        self.assertEqual(self.group_of(request), overview.CLARIFIED)

    def test_master_data_import_decides_the_open_returns_again(self):
        import pandas as pd
        frame = pd.read_excel(self.root / 'sap.xlsx', dtype=object)
        frame.loc[frame['ID_NO_ZERO'].astype(str) == '111113', 'OE Bez.'] = 'Neue OE'
        path = self.root / 'changed.xlsx'
        frame.to_excel(path, index=False)
        with patch('webapp.services.return_decisions.after_master_data_change',
                   side_effect=RuntimeError('Test')) as hook:
            response = self.client.post('/stammdaten/abgleich/upload', follow_redirects=True, data={
                'csrf_token': self.csrf, 'sap_file': (io.BytesIO(path.read_bytes()), 'changed.xlsx')})
        hook.assert_called_once()
        self.assertIn('Datei übernommen', response.get_data(as_text=True))
        self.assertEqual(self.db.execute("""SELECT c.data_status FROM hr_sap_changes c JOIN hr_sap_batches b ON b.id=c.batch_id
            WHERE b.original_filename='changed.xlsx' AND c.person_number='111113'""").fetchone()[0], 'applied')

    def test_master_data_import_never_fails_because_of_the_refresh(self):
        with patch.object(decisions, 'refresh_open', side_effect=RuntimeError('Test')):
            decisions.after_master_data_change(self.db)
        from webapp import sap_routes
        with patch('webapp.services.return_decisions.after_master_data_change', side_effect=RuntimeError('Test')):
            sap_routes.refresh_return_rules()


class WithoutMigrationTest(ClarifyFixture, unittest.TestCase):
    def test_pages_work_without_migration_017(self):
        item = self.stage('request', rating='Unbekannt')
        with self.db:
            self.db.executescript('''DROP TABLE hr_return_rule_clarifications; DROP TABLE hr_return_rule_run_selections;
                DROP TABLE hr_return_rule_refresh;''')
        html = self.page()
        self.assertIn('Ergebnis der Auswertung', html)
        self.assertNotIn('Gesamtbeurteilung am Original ablesen:', html)
        self.assertNotIn('Neu auswerten', html)
        self.assertEqual(self.client.post(f'/ruecklaeufe/regeln/klaeren/{item}', data={
            'field': 'answer', 'value': 'B', 'csrf_token': self.csrf}).status_code, 409)
        self.assertEqual(self.client.post('/ruecklaeufe/regeln/uebernehmen', data={
            'auswahl': 'geklaert', 'csrf_token': self.csrf}).status_code, 409)
        decisions.after_master_data_change(self.db)
        self.stage('review', pn='111115', manager='111117')
        self.post('/ruecklaeufe/regeln/uebernehmen')
        self.assertEqual(self.count('official_documents'), 1)


class SameAsManualTest(Fixture, unittest.TestCase):
    """A clarified takeover gives the same data as HR taking the same PDF over by hand."""

    def setUp(self):
        self.envs = []

    def tearDown(self):
        while self.envs:
            workflow_fixtures.GoalWorkflowTest.tearDown(self.envs.pop())

    def fresh(self):
        env = Fixture()
        workflow_fixtures.GoalWorkflowTest.setUp(env)
        self.envs.append(env)
        return env

    def test_rating_given_by_hr(self):
        auto = self.fresh()
        decisions.set_mode(auto.db, 'propose')
        item = auto.stage('review', blank_optional=True, rating='Unbekannt')
        clarifications.store(auto.db, item, 'answer', 'B')
        result = decisions.apply_all_accepted(auto.db, backup=lambda db: 'x.zip', selection='clarified')
        self.assertEqual(result.counts, {'applied': 1})
        clarified = auto.snapshot(auto.case_id)
        workflow_fixtures.GoalWorkflowTest.tearDown(self.envs.pop())

        hand = self.fresh()
        item = hand.stage('review', blank_optional=True, rating='Unbekannt')
        employment = hand.db.execute("""SELECT id FROM employment_assignments WHERE person_number='111113'""").fetchone()[0]
        data = {'document_kind': 'review', 'pn': '111113', 'period_start': '2025-01-01', 'period_end': '2025-12-31',
                'dialog_date': '', 'conducted': '', 'rating': 'B', 'probation': 'nein'}
        values = {**data, 'scope': 'full', 'source_role': 'digital', 'case_id': hand.case_id, 'assignment': '1',
                  'employment_id': str(employment), 'action': 'confirm', 'checked': 'yes', 'revision': '0',
                  'csrf_token': hand.csrf}
        hand.client.post(f'/word-pdf-imports/{item}', data=values)
        manual = hand.snapshot(hand.case_id)
        self.maxDiff = None
        self.assertEqual(clarified, manual)


if __name__ == '__main__':
    unittest.main()
