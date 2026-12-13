"""New return rules on invented data: one outcome per document, nothing written."""
import re
import sqlite3
import unittest
from pathlib import Path

from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from tests import test_goal_workflow as workflow_fixtures
from tests.e2_pdf_factory import form_pdf
from webapp.services import return_rules as rules
from webapp.services.cycles import create_cycle
from webapp.services.word_pdf_imports import analyse_pdf


def scan_pdf(path: Path, lines: list[str]) -> Path:
    """A page image with an OCR-like text layer on top."""
    page = canvas.Canvas(str(path), pagesize=(595, 842))
    page.drawImage(ImageReader(Image.new('RGB', (50, 50), 'white')), 0, 0, 595, 842)
    for index, line in enumerate(lines):
        page.drawString(40, 800 - index * 20, line)
    page.save()
    return path


def resaved(source: Path, target: Path) -> Path:
    """Same content in different bytes, like a second export of the same form."""
    writer = PdfWriter()
    for page in PdfReader(source).pages:
        writer.add_page(page)
    writer.add_metadata({'/Producer': 'Erneuter Export'})
    with target.open('wb') as stream:
        writer.write(stream)
    return target


SCAN_HEADER = ['Mitarbeitenden-Dialog (MD) - Rückblick', 'Name: Rufname3 Nachname3 PN: 111113',
               'Rückblick auf: 01.01.2025 bis 31.12.2025 Gespräch vom: 15.01.2026']


class ReturnRulesTest(unittest.TestCase):
    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def parsed(self, name='synthetic.pdf', *, filename=None, **values):
        path = form_pdf(self.root / name, **values)
        return analyse_pdf(self.db, path, filename=filename or name)

    def decide(self, name='synthetic.pdf', **values):
        return rules.evaluate(self.db, self.parsed(name, **values))

    def scan(self, name, lines, filename=None):
        path = scan_pdf(self.root / name, lines)
        return analyse_pdf(self.db, path, filename=filename or name)

    def assertOutcome(self, decision, outcome, reason):
        self.assertEqual((decision.outcome, decision.reason), (outcome, reason))

    def test_clear_review_is_accepted_with_validated_layout(self):
        decision = self.decide()
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_rating')
        self.assertEqual((decision.case_id, decision.rating, decision.source), ('2025-111116-111113', 'C', 'digital'))
        self.assertTrue(decision.layout_validated)
        self.assertEqual(decision.outcome_text, 'Angenommen')

    def test_ratings_d_and_e_are_accepted(self):
        for text, code in (('Genügend', 'D'), ('Ungenügend', 'E')):
            with self.subTest(rating=text):
                decision = self.decide(rating=text)
                self.assertOutcome(decision, rules.ACCEPTED, 'accepted_rating')
                self.assertEqual(decision.rating, code)

    def test_missing_rating_is_requested(self):
        decision = self.decide(rating='')
        self.assertOutcome(decision, rules.REQUEST, 'rating_missing')
        self.assertEqual(decision.case_id, '2025-111116-111113')
        self.assertOutcome(self.decide(rating='Unbekannt'), rules.REQUEST, 'rating_not_recognized')

    def test_explicit_waiver_is_accepted(self):
        decision = self.decide(conducted='Nein', rating='', no_reason='Längere Abwesenheit')
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_not_conducted')
        self.assertOutcome(self.decide(conducted='Nein', rating='Gut'), rules.ASSIGN, 'not_conducted_contradiction')

    def test_period_and_conversation_date_faults_never_stop_a_return(self):
        variants = (
            {'raw_period_start': '', 'raw_period_end': ''},
            {'raw_period_start': '99.99.2025', 'raw_period_end': '31.12.2025'},
            {'raw_period_start': '31.12.2025', 'raw_period_end': '01.01.2025'},
            {'raw_period_start': '01.01.2024', 'raw_period_end': '31.12.2025'},
            {'raw_dialog_date': ''},
            {'raw_dialog_date': '31.02.2026'},
            {'raw_dialog_date': '15.01.2019'},
        )
        for values in variants:
            with self.subTest(values=values):
                decision = self.decide(**values)
                self.assertOutcome(decision, rules.ACCEPTED, 'accepted_rating')
                self.assertEqual(decision.case_id, '2025-111116-111113')

    def test_unlabelled_optional_content_does_not_stop_a_return(self):
        self.assertOutcome(self.decide(blank_optional=True), rules.ACCEPTED, 'accepted_rating')

    def test_name_and_number_of_different_people_need_assignment(self):
        decision = self.decide(employee_name='Rufname1 Nachname1')
        self.assertOutcome(decision, rules.ASSIGN, 'identity_conflict')
        self.assertEqual(decision.case_id, '')

    def test_unknown_person_or_other_manager_need_assignment(self):
        self.assertOutcome(self.decide(pn='999999'), rules.ASSIGN, 'person_unknown')
        self.assertOutcome(self.decide(manager='999999'), rules.ASSIGN, 'manager_mismatch')

    def test_several_open_parts_need_assignment(self):
        import_id = self.db.execute('SELECT sap_import_id FROM cycles').fetchone()[0]
        create_cycle(self.db, review_year=2024, sap_import_id=import_id)
        # The year keeps a readable form unique; an unreadable year does not.
        self.assertOutcome(self.decide(), rules.ACCEPTED, 'accepted_rating')
        decision = self.decide(raw_period_start='', raw_period_end='')
        self.assertOutcome(decision, rules.ASSIGN, 'multiple_parts')

    def test_wrong_filename_does_not_stop_a_clear_form(self):
        decision = self.decide(filename='Rückblick_Rufname1_Nachname1_111111.pdf')
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_rating')
        self.assertEqual(decision.case_id, '2025-111116-111113')

    def test_number_only_in_filename_needs_the_printed_name(self):
        decision = self.decide(pn='', filename='Rückblick_Person_111113.pdf')
        self.assertOutcome(decision, rules.ASSIGN, 'pn_filename_only')
        decision = self.decide(pn='', employee_name='Rufname3 Nachname3', filename='Rückblick_Person_111113.pdf')
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_rating')
        self.assertOutcome(self.decide(pn=''), rules.ASSIGN, 'pn_missing')

    def test_outlook_only_needs_the_assignment(self):
        decision = self.decide(kind='outlook', blank_optional=True)
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_outlook')
        self.assertEqual(decision.document_type, 'outlook')

    def test_probation_decision_present_or_missing(self):
        values = dict(probation=True, pn='111114', manager='111118', period_start='2025-09-01', period_end='2025-11-30')
        decision = self.decide(**values)
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
        self.assertEqual((decision.document_type, decision.employment_decision), ('probation_review', 'ja'))
        self.assertTrue(decision.creates_part)
        self.assertOutcome(self.decide(employment_continues='', **values), rules.REQUEST, 'decision_missing')
        self.assertOutcome(self.decide(probation=True), rules.ASSIGN, 'no_matching_part')

    def test_readable_scan_is_accepted_and_unreadable_scan_is_reported(self):
        decision = rules.evaluate(self.db, self.scan('scan.pdf', SCAN_HEADER + ['Der Gesamteindruck ist: Sehr gut']))
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_rating')
        self.assertEqual((decision.source, decision.rating), ('scan_readable', 'B'))
        decision = rules.evaluate(self.db, self.scan('empty.pdf', []))
        self.assertOutcome(decision, rules.SCAN_UNREADABLE, 'scan_no_text')
        decision = rules.evaluate(self.db, self.scan('rating.pdf', SCAN_HEADER))
        self.assertOutcome(decision, rules.SCAN_UNREADABLE, 'scan_rating_unreadable')
        self.assertEqual(decision.case_id, '2025-111116-111113')

    def test_scan_number_without_matching_name_is_not_trusted(self):
        lines = ['Mitarbeitenden-Dialog (MD) - Rückblick', 'Name: PN: OE: PN VG: 111116', '111113']
        decision = rules.evaluate(self.db, self.scan('order.pdf', lines))
        self.assertOutcome(decision, rules.SCAN_UNREADABLE, 'scan_identity_unreadable')
        lines = ['Mitarbeitenden-Dialog (MD) - Rückblick', 'Name: Rufname1 Nachname1 PN: 111113']
        decision = rules.evaluate(self.db, self.scan('other.pdf', lines))
        self.assertOutcome(decision, rules.ASSIGN, 'identity_conflict')

    def test_pdf_supplies_the_rating_of_an_unreadable_scan(self):
        scan = rules.evaluate(self.db, self.scan('scan.pdf', SCAN_HEADER))
        digital = self.decide()
        resolved, pairs = rules.resolve_batch([scan, digital])
        self.assertEqual(pairs, 1)
        self.assertOutcome(resolved[0], rules.ACCEPTED, 'accepted_rating_from_pdf')
        self.assertOutcome(resolved[1], rules.ACCEPTED, 'accepted_rating')

    def test_differing_ratings_of_pdf_and_scan_are_a_contradiction(self):
        scan = rules.evaluate(self.db, self.scan('scan.pdf', SCAN_HEADER + ['Der Gesamteindruck ist: Genügend']))
        resolved, pairs = rules.resolve_batch([self.decide(), scan])
        self.assertEqual(pairs, 1)
        self.assertEqual({d.reason for d in resolved}, {'rating_conflict'})
        self.assertEqual({d.outcome for d in resolved}, {rules.ASSIGN})

    def test_duplicates_competing_versions_and_completed_requests(self):
        first = form_pdf(self.root / 'first.pdf')
        copy = resaved(first, self.root / 'copy.pdf')
        self.assertNotEqual(first.read_bytes(), copy.read_bytes())
        decisions = [rules.evaluate(self.db, analyse_pdf(self.db, path, filename=path.name)) for path in (first, copy)]
        decisions.append(self.decide('other.pdf', marker='Korrigierter Inhalt'))
        resolved, _ = rules.resolve_batch(decisions)
        self.assertEqual([d.reason for d in resolved], ['accepted_rating', 'duplicate_content', 'competing_version'])
        resolved, _ = rules.resolve_batch([self.decide('missing.pdf', rating=''), self.decide('done.pdf', marker='Ergänzt')])
        self.assertEqual([d.outcome for d in resolved], [rules.REQUEST, rules.ACCEPTED])
        same_file = rules.evaluate(self.db, analyse_pdf(self.db, first, filename=first.name), sha256='same-file')
        existing = [rules.ExistingDocument('other-part', 'review', 'digital', 'C', 'same-file')]
        resolved, _ = rules.resolve_batch([same_file], existing)
        self.assertOutcome(resolved[0], rules.DUPLICATE, 'duplicate_file')

    def test_other_documents_are_not_md(self):
        path = self.root / 'invoice.pdf'
        page = canvas.Canvas(str(path))
        page.drawString(40, 800, 'Rechnung Nr. 4711 für Büromaterial')
        page.save()
        decision = rules.evaluate(self.db, analyse_pdf(self.db, path, filename=path.name))
        self.assertOutcome(decision, rules.NOT_MD, 'not_md_document')

    def test_rules_work_on_a_read_only_connection(self):
        self.db.commit()
        database = Path(self.app.config['DATABASE'])
        read_only = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
        read_only.row_factory = sqlite3.Row
        try:
            samples = [self.parsed(), self.parsed('p.pdf', probation=True, pn='111114', manager='111118',
                                                  period_start='2025-09-01', period_end='2025-11-30'),
                       self.parsed('c.pdf', employee_name='Rufname1 Nachname1'), self.parsed('o.pdf', kind='outlook')]
            outcomes = [rules.evaluate(read_only, parsed).outcome for parsed in samples]
        finally:
            read_only.close()
        self.assertEqual(outcomes, [rules.ACCEPTED, rules.ACCEPTED, rules.ASSIGN, rules.ACCEPTED])

    def test_reason_texts_are_fixed_and_carry_no_data(self):
        self.assertEqual(set(rules.REASONS), {code for code in rules.REASONS})
        for code, (outcome, text) in rules.REASONS.items():
            self.assertIn(outcome, rules.OUTCOMES)
            self.assertRegex(code, r'^[a-z_]+$')
            self.assertIsNone(re.search(r'\d', text), code)
