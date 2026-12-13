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
        # A unique part is taken whoever submitted; the decision notes the other manager.
        decision = self.decide(manager='999999')
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_rating')
        self.assertEqual((decision.case_id, decision.notice), ('2025-111116-111113', 'manager_differs'))
        self.assertEqual(self.decide('own.pdf').notice, '')
        # With a further employment in question, the manager must decide and fits none.
        with self.db:
            self.db.execute("""INSERT INTO employment_assignments(person_number,assignment_number,last_import_id,updated_at)
                SELECT person_number,'2',last_import_id,updated_at FROM employment_assignments
                WHERE person_number='111113' AND assignment_number='1'""")
        self.assertOutcome(self.decide('second.pdf', manager='999999'), rules.ASSIGN, 'manager_mismatch')
        self.assertOutcome(self.decide('own_second.pdf'), rules.ACCEPTED, 'accepted_rating')

    def test_outlook_year_is_minor_when_one_outlook_part_is_open(self):
        decision = self.decide('outlook.pdf', kind='outlook', year=2031)
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_outlook')
        self.assertEqual(decision.case_id, '2025-111116-111113')
        import_id = self.db.execute('SELECT sap_import_id FROM cycles').fetchone()[0]
        create_cycle(self.db, review_year=2024, sap_import_id=import_id)
        decision = self.decide('two.pdf', kind='outlook', year=2031)
        self.assertOutcome(decision, rules.ASSIGN, 'multiple_parts')
        self.assertOutcome(self.decide('own_year.pdf', kind='outlook'), rules.ACCEPTED, 'accepted_outlook')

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

    def test_scan_without_text_layer_and_scan_without_form_are_told_apart(self):
        decision = rules.evaluate(self.db, self.scan('empty.pdf', []))
        self.assertOutcome(decision, rules.SCAN_UNREADABLE, 'scan_no_text')
        decision = rules.evaluate(self.db, self.scan('letter.pdf', ['Sehr geehrte Damen und Herren', 'Freundliche Grüsse']))
        self.assertOutcome(decision, rules.SCAN_UNREADABLE, 'scan_no_form')
        self.assertEqual(decision.detail, '')

    def test_unreadable_scan_identity_names_the_missing_piece(self):
        kind_line = 'Mitarbeitenden-Dialog (MD) - Rückblick'
        cases = {
            'scan_pn_missing': [kind_line, 'Name: Rufname3 Nachname3 Geburtsdatum: offen'],
            'scan_pn_unknown': [kind_line, 'Name: Rufname3 Nachname3 PN: 999999'],
            'scan_name_missing': [kind_line, 'Mitarbeiterin Rufname3 Nachname3 PN: 111113'],
            'scan_names_multiple': [kind_line, 'Name: Rufname3 Nachname3 PN: 111113',
                                    'Name: Rufname3 Nachnam3 PN: 111113'],
            'scan_name_mismatch': [kind_line, 'Name: Rufname3 Andersname PN: 111113'],
        }
        for index, (detail, lines) in enumerate(cases.items()):
            with self.subTest(detail=detail):
                decision = rules.evaluate(self.db, self.scan(f'identity{index}.pdf', lines))
                self.assertOutcome(decision, rules.SCAN_UNREADABLE, 'scan_identity_unreadable')
                self.assertEqual(decision.detail, detail)
                self.assertTrue(decision.detail_text)
        # The strictness is unchanged: a name of another known person is a conflict.
        lines = [kind_line, 'Name: Rufname1 Nachname1 PN: 111113']
        self.assertOutcome(rules.evaluate(self.db, self.scan('other.pdf', lines)), rules.ASSIGN, 'identity_conflict')

    def probation_across_new_year(self):
        with self.db:
            self.db.execute("""UPDATE employment_assignments SET entry_date='2025-11-01', probation_end='2026-01-31'
                WHERE person_number='111114'""")
        return dict(probation=True, pn='111114', manager='111118', period_start='2025-11-01', period_end='2026-01-31')

    def test_probation_review_across_the_turn_of_the_year_is_assigned(self):
        values = self.probation_across_new_year()
        decision = self.decide(**values)
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
        self.assertTrue(decision.creates_part)
        # The period on the form plays no part any more: one day off is fine.
        decision = self.decide('off.pdf', **{**values, 'period_end': '2026-01-30'})
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
        self.assertTrue(decision.creates_part)

    def test_probation_review_across_the_turn_of_the_year_stays_unique(self):
        values = self.probation_across_new_year()
        employment = self.db.execute("SELECT * FROM employment_assignments WHERE person_number='111114'").fetchone()
        line = self.db.execute('SELECT * FROM manager_assignments WHERE employment_id=? AND active=1',
                               (employment['id'],)).fetchone()
        with self.db:
            cursor = self.db.execute("""INSERT INTO employment_assignments(person_number,assignment_number,entry_date,
                probation_end,last_import_id,updated_at) VALUES ('111114','2','2025-11-01','2026-01-31',?,'2026-01-01')""",
                                     (employment['last_import_id'],))
            self.db.execute("""INSERT INTO manager_assignments(employment_id,manager_person_number,source,valid_from,
                created_at,updated_at) VALUES (?,?,'manual',?,'2026-01-01','2026-01-01')""",
                            (cursor.lastrowid, line['manager_person_number'], line['valid_from']))
        decision = self.decide(**values)
        self.assertOutcome(decision, rules.ASSIGN, 'no_matching_part')
        self.assertEqual(decision.detail, 'part_employments_multiple')

    def test_no_matching_part_names_the_cause(self):
        self.assertEqual(self.decide(probation=True).detail, 'part_no_employment')
        decision = self.decide('years.pdf', pn='111114', manager='111118',
                               raw_period_start='01.01.2023', raw_period_end='31.12.2024')
        self.assertEqual((decision.reason, decision.detail), ('no_matching_part', 'part_years_multiple'))
        # No open outlook part in any year: no new part for an outlook.
        with self.db:
            self.db.execute("""UPDATE document_obligations SET required=0 WHERE document_kind='outlook' AND dialog_event_id IN
                (SELECT id FROM dialog_events WHERE legacy_case_id='2025-111116-111113')""")
        decision = self.decide('outlook.pdf', kind='outlook', year=2031)
        self.assertEqual((decision.reason, decision.detail), ('no_matching_part', 'part_outlook'))

    def test_accepted_feedback_carries_manager_and_cycle_internally(self):
        from tests.test_word_feedback import feedback_pdf
        path = feedback_pdf(self.root / 'feedback.pdf', name='Testperson', pn='111116')
        decision = rules.evaluate(self.db, analyse_pdf(self.db, path, filename='Feedback.pdf'))
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_feedback')
        cycle = self.db.execute('SELECT id FROM cycles').fetchone()[0]
        self.assertEqual((decision.feedback_manager_pn, decision.feedback_cycle_id), ('111116', cycle))

    def feedback_scan(self, name: str, recognised_text: str):
        """An image-only feedback scan whose text comes from an OCR stand-in."""
        path = scan_pdf(self.root / name, [])
        filename = 'Scan_Feedback_an_Nachname6_Rufname6_111116.pdf'
        parsed = analyse_pdf(self.db, path, filename=filename, recognised_text=recognised_text)
        return rules.evaluate(self.db, parsed, sha256=name)

    def test_different_feedback_scans_for_one_manager_are_no_duplicates(self):
        # Without readable fields the content fingerprint of a feedback held
        # only manager and year: every further scan for the same manager
        # counted as a duplicate.
        first = self.feedback_scan('first.pdf', 'Mitarbeitenden-Dialog (MD) - Feedback\nMehr Austausch')
        second = self.feedback_scan('second.pdf', 'Mitarbeitenden-Dialog (MD) - Feedback\nKlare Prioritäten')
        third = self.feedback_scan('third.pdf', 'Feedback\nPersonalnummer Vorgesetzte/r:\n111116\nRuhig bleiben')
        resolved, _ = rules.resolve_batch([first, second, third])
        self.assertEqual([d.reason for d in resolved], ['accepted_feedback'] * 3)

    def test_feedback_with_equal_answers_is_a_duplicate_only_as_the_same_file(self):
        from tests.test_word_feedback import feedback_pdf
        decisions = []
        for name in ('Rufname1 Nachname1', 'Rufname2 Nachname2'):
            path = feedback_pdf(self.root / (name + '.pdf'), name=name, pn='111116', text='Mehr Austausch')
            parsed = analyse_pdf(self.db, path, filename='Feedback.pdf')
            decisions.append(rules.evaluate(self.db, parsed, sha256=name))
        self.assertEqual(decisions[0].fingerprint, decisions[1].fingerprint)
        resolved, _ = rules.resolve_batch(decisions)
        self.assertEqual([d.reason for d in resolved], ['accepted_feedback'] * 2)
        resolved, _ = rules.resolve_batch([decisions[0], decisions[0]])
        self.assertEqual([d.reason for d in resolved], ['accepted_feedback', 'duplicate_file'])
        self.assertEqual(resolved[1].outcome, rules.DUPLICATE)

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

    def test_probation_review_ignores_the_period_on_the_form(self):
        nonsense = dict(probation=True, pn='111114', manager='111118')
        cases = {
            'missing.pdf': dict(raw_period_start='', raw_period_end=''),
            'wrong_year.pdf': dict(period_start='2019-01-01', period_end='2019-12-31'),
            'reversed.pdf': dict(period_start='2025-11-30', period_end='2025-09-01'),
            'text.pdf': dict(raw_period_start='irgendwann', raw_period_end='später'),
        }
        for name, period in cases.items():
            with self.subTest(period=name):
                decision = self.decide(name, **nonsense, **period)
                self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
                self.assertTrue(decision.creates_part)
        # Without a manager on the form: unique, as the person has one employment in question.
        decision = self.decide('nomanager.pdf', probation=True, pn='111114', blank_optional=True,
                               period_start='2019-01-01', period_end='2019-12-31')
        self.assertOutcome(decision, rules.REQUEST, 'decision_missing')
        self.assertTrue(decision.creates_part)
        # A manager who fits no employment of the person is a contradiction.
        decision = self.decide('other_manager.pdf', probation=True, pn='111114', manager='111116',
                               period_start='2025-09-01', period_end='2025-11-30')
        self.assertEqual((decision.outcome, decision.reason, decision.detail),
                         (rules.ASSIGN, 'no_matching_part', 'part_no_employment'))

    def add_second_probation_employment(self, manager: str) -> None:
        employment = self.db.execute("SELECT * FROM employment_assignments WHERE person_number='111114'").fetchone()
        with self.db:
            cursor = self.db.execute("""INSERT INTO employment_assignments(person_number,assignment_number,entry_date,
                probation_end,last_import_id,updated_at) VALUES ('111114','2','2025-10-01','2026-03-31',?,'2026-01-01')""",
                                     (employment['last_import_id'],))
            self.db.execute("""INSERT INTO manager_assignments(employment_id,manager_person_number,source,valid_from,
                created_at,updated_at) VALUES (?,?,'manual','2025-10-01','2026-01-01','2026-01-01')""",
                            (cursor.lastrowid, manager))

    def test_with_two_employments_the_manager_decides(self):
        self.add_second_probation_employment('111117')
        for manager in ('111118', '111117'):
            with self.subTest(manager=manager):
                decision = self.decide(f'{manager}.pdf', probation=True, pn='111114', manager=manager,
                                       period_start='2019-01-01', period_end='2019-12-31')
                self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
                self.assertTrue(decision.creates_part)
        decision = self.decide('nomanager.pdf', probation=True, pn='111114', blank_optional=True)
        self.assertEqual((decision.reason, decision.detail), ('no_matching_part', 'part_employments_multiple'))
        decision = self.decide('third.pdf', probation=True, pn='111114', manager='111116')
        self.assertEqual((decision.reason, decision.detail), ('no_matching_part', 'part_no_employment'))

    def probation_employment(self, **changes):
        with self.db:
            for column, value in changes.items():
                self.db.execute(f"UPDATE employment_assignments SET {column}=? WHERE person_number='111114'", (value,))
        return self.db.execute("SELECT * FROM employment_assignments WHERE person_number='111114'").fetchone()

    def test_new_probation_part_ends_at_the_exit_during_probation(self):
        from webapp.services.dialog_events import _create_manual_event
        stock = self.probation_employment()
        self.assertEqual(rules.probation_period(stock), (stock['entry_date'], stock['probation_end']))
        self.assertEqual(rules.probation_period(self.probation_employment(exit_date='2026-06-30')),
                         (stock['entry_date'], stock['probation_end']))
        left = self.probation_employment(exit_date='2025-10-15')
        self.assertEqual(rules.probation_period(left), (stock['entry_date'], '2025-10-15'))
        decision = self.decide(probation=True, pn='111114', manager='111118', employment_continues='nein',
                               period_start='2025-09-01', period_end='2025-11-30')
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
        self.assertEqual(decision.employment_decision, 'nein')
        self.assertTrue(decision.creates_part)
        # The writing path rejects the stored end of probation, but takes the period of the rule.
        event = dict(employee_pn='111114', assignment_number=left['assignment_number'], manager_pn='111118',
                     event_type='probation_review', required_scope='review_only', review_year=2025,
                     reason='Test', commit=False)
        with self.assertRaisesRegex(ValueError, 'nach dem Austritt'):
            _create_manual_event(self.db, period_start=left['entry_date'], period_end=left['probation_end'], **event)
        start, end = rules.probation_period(left)
        self.assertTrue(_create_manual_event(self.db, period_start=start, period_end=end, **event))

    def test_probation_manager_must_have_led_before_the_exit(self):
        employment = self.probation_employment(exit_date='2025-10-15')
        with self.db:
            self.db.execute("""INSERT INTO manager_assignments(employment_id,manager_person_number,source,valid_from,
                created_at,updated_at) VALUES (?,'111117','manual','2025-11-01','2026-01-01','2026-01-01')""",
                            (employment['id'],))
        decision = self.decide(probation=True, pn='111114', manager='111117')
        self.assertEqual((decision.outcome, decision.reason, decision.detail),
                         (rules.ASSIGN, 'no_matching_part', 'part_no_employment'))

    def test_probation_exit_before_entry_is_a_contradiction(self):
        self.probation_employment(exit_date='2025-08-15')
        decision = self.decide(probation=True, pn='111114', blank_optional=True)
        self.assertEqual((decision.outcome, decision.reason, decision.detail),
                         (rules.ASSIGN, 'no_matching_part', 'part_period_reversed'))

    def test_existing_probation_part_is_found_despite_a_wrong_year(self):
        from webapp.services.return_assignment import create_received_part
        with self.db:
            part = create_received_part(self.db, {'document_kind': 'review', 'probation': 'ja', 'pn': '111114',
                                                  'manager_pn': '111118', 'period_start': '2025-09-01',
                                                  'period_end': '2025-11-30'})
        case_id = part['case_id'] if isinstance(part, dict) else part
        for name, period in (('right.pdf', dict(period_start='2025-09-01', period_end='2025-11-30')),
                             ('wrong.pdf', dict(period_start='2023-01-01', period_end='2023-12-31'))):
            with self.subTest(period=name):
                decision = self.decide(name, probation=True, pn='111114', manager='111118', **period)
                self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
                self.assertFalse(decision.creates_part)
                self.assertEqual(decision.case_id, case_id)
        # One employment in question: the part is taken although another manager submitted.
        decision = self.decide('mismatch.pdf', probation=True, pn='111114', manager='111117',
                               period_start='2023-01-01', period_end='2023-12-31')
        self.assertOutcome(decision, rules.ACCEPTED, 'accepted_decision')
        self.assertEqual((decision.case_id, decision.notice), (case_id, 'manager_differs'))
        # With two employments the manager determines the employment and fits none.
        self.add_second_probation_employment('111117')
        decision = self.decide('two.pdf', probation=True, pn='111114', manager='111116',
                               period_start='2023-01-01', period_end='2023-12-31')
        self.assertOutcome(decision, rules.ASSIGN, 'manager_mismatch')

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
        for code, (reason, text) in rules.DETAILS.items():
            self.assertIn(reason, rules.REASONS)
            self.assertRegex(code, r'^[a-z_]+$')
            self.assertIsNone(re.search(r'\d', text), code)
        with self.assertRaises(ValueError):
            rules.decide('no_matching_part', detail='scan_pn_missing')
