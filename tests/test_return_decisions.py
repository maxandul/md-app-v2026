"""Return rules in the live intake, on invented data: decide, store, take over.

The OCR is replaced by stand-ins (``StandInOcr``/``StandInLayoutOcr``); no
Windows interface is touched.
"""
import hashlib
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from scripts import dry_run_returns as dry_run
from tests import test_goal_workflow as workflow_fixtures
from tests.e2_pdf_factory import form_pdf
from tests.test_dry_run_layout import StandInLayoutOcr, TITLE, head, rated
from tests.test_dry_run_probe import image_pdf
from tests.test_dry_run_returns import StandInOcr
from tests.test_ocr_layout import columnwise_page
from tests.test_return_rules import SCAN_HEADER, resaved, scan_pdf
from webapp.services import return_candidates as candidates_module
from webapp.services import return_decisions as decisions
from webapp.services import return_review
from webapp.services import return_rules as rules
from webapp.services.word_pdf_imports import analyse_pdf, stage_pdf

COLUMNS_FILENAME = 'Rueckblick_2025_Nachname7_Rufname7_111117.pdf'
COLUMNS_CELLS = [TITLE, *head('111117', 'Rufname7', 'Nachname7'), *rated((8, 1600, 'Gut'))]
PROBATION = dict(probation=True, pn='111114', manager='111118', period_start='2025-09-01', period_end='2025-11-30')


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Fixture:
    """Helpers shared by the tests of this module (one fresh database each)."""

    def stage(self, name, *, filename=None, **values):
        path = form_pdf(self.root / (name + '.pdf'), **values)
        return self.stage_file(path, filename or name + '.pdf')

    def stage_file(self, path, filename):
        return stage_pdf(self.db, path, filename=filename, directory=self.root / 'incoming',
                         auto_handoff_dir=self.root / 'handoff')[0]

    def stage_columns_scan(self, cells=COLUMNS_CELLS, filename=COLUMNS_FILENAME, shade=30):
        """An image-only scan whose OCR delivers the lines column by column."""
        path = image_pdf(self.root / f'scan{shade}.pdf', shade)
        reader = self.app.extensions.get(decisions.OCR_EXTENSION)
        if isinstance(reader, StandInLayoutOcr):
            reader.pages[digest(path)] = (columnwise_page(cells),)
        return self.stage_file(path, filename)

    def file(self):
        """End of the intake process: file what was taken over (``file_pending``)."""
        return decisions.file_pending(self.db, self.root / 'handoff')

    def use_ocr(self, reader):
        self.app.extensions[decisions.OCR_EXTENSION] = reader
        return reader

    def item(self, import_id):
        return self.db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (import_id,)).fetchone()

    def record(self, import_id):
        row = self.db.execute('SELECT * FROM hr_return_rule_outcomes WHERE import_id=?', (import_id,)).fetchone()
        return dict(row) if row else None

    def resolved(self, import_id):
        return next(entry.decision for entry in decisions.resolved_decisions(self.db) if entry.import_id == import_id)

    def count(self, table):
        return self.db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]

    def snapshot(self, case_id, kind='review'):
        """What a takeover changes: case, rating, document variant, intake and part status."""
        case = self.db.execute('''SELECT dialog_date,period_start,period_end,overall_rating_code,official_scope,status
            FROM dialog_cases WHERE case_id=?''', (case_id,)).fetchone()
        document = self.db.execute('''SELECT document_kind,variant,scan_required,signature_checked,is_current
            FROM official_documents WHERE case_id=? AND document_kind=?''', (case_id, kind)).fetchone()
        intake = self.db.execute('SELECT status,case_id FROM word_pdf_imports WHERE official_document_id IS NOT NULL').fetchone()
        review = self.db.execute('''SELECT r.source_role,r.signature_status FROM hr_return_reviews r
            JOIN official_documents d ON d.id=r.document_id WHERE d.case_id=?''', (case_id,)).fetchone()
        part = self.db.execute('''SELECT o.status,o.required FROM document_obligations o
            JOIN dialog_events e ON e.id=o.dialog_event_id WHERE e.legacy_case_id=? AND o.document_kind=?''',
                               (case_id, kind)).fetchone()
        section = json.loads(self.db.execute('SELECT data_json FROM dialog_cases WHERE case_id=?',
                                             (case_id,)).fetchone()[0]).get(kind, {})
        return {'case': tuple(case), 'document': tuple(document), 'intake': tuple(intake), 'review': tuple(review),
                'part': tuple(part),
                'section': {key: section.get(key) for key in ('conducted', 'period_start', 'period_end', 'dialog_date')}}


class ReturnDecisionsTest(Fixture, unittest.TestCase):
    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def apply_mode(self, reader=None):
        decisions.set_mode(self.db, 'apply')
        self.use_ocr(reader)

    # --- Setting -------------------------------------------------------------------

    def test_default_is_off_and_the_intake_stays_as_before(self):
        self.assertEqual(decisions.mode(self.db), 'off')
        item = self.stage('review')
        self.assertEqual(self.count('hr_return_rule_outcomes'), 0)
        self.assertEqual(self.item(item)['status'], 'pending')
        self.assertEqual(self.count('official_documents'), 0)

    def test_setting_is_audited_and_checked(self):
        decisions.set_mode(self.db, 'propose', user_id=None)
        self.assertEqual(decisions.mode(self.db), 'propose')
        audit = self.db.execute("""SELECT details_json FROM audit_log WHERE action='return_rules_mode_changed'
            ORDER BY id DESC""").fetchone()
        self.assertEqual(json.loads(audit[0]), {'mode': 'propose', 'previous': 'off'})
        with self.assertRaises(ValueError):
            decisions.set_mode(self.db, 'immer')
        self.assertEqual(decisions.mode(self.db), 'propose')

    def test_propose_stores_the_decision_without_taking_over(self):
        decisions.set_mode(self.db, 'propose')
        item = self.stage('review')
        record = self.record(item)
        self.assertEqual((record['outcome'], record['reason'], record['text_source'], record['applied']),
                         ('accepted', 'accepted_rating', 'layer', 0))
        self.assertEqual((record['rules_version'], record['person_number']), (decisions.RULES_VERSION, '111113'))
        self.assertEqual(self.item(item)['status'], 'pending')
        self.assertEqual(self.count('official_documents'), 0)

    def test_new_mode_apply_replaces_the_older_automation(self):
        self.app.config['HR_RETURN_AUTOMATION'] = True
        self.apply_mode()
        with patch('webapp.services.return_automation.process_new') as older:
            item = self.stage('review')
        older.assert_not_called()
        self.assertEqual(self.record(item)['apply_code'], 'applied')
        decisions.set_mode(self.db, 'off')
        with patch('webapp.services.return_automation.process_new') as older:
            self.stage('outlook', kind='outlook')
        older.assert_called_once()

    # --- One outcome each ----------------------------------------------------------------

    def test_digital_review_is_taken_over_and_handed_off(self):
        self.apply_mode()
        item = self.stage('review')
        self.assertEqual(self.record(item)['handoff_code'], 'pending')
        self.file()
        record = self.record(item)
        self.assertEqual((record['apply_code'], record['handoff_code'], record['applied']), ('applied', 'staged', 1))
        state = return_review.view(self.db, self.item(item)['official_document_id'])
        self.assertEqual((state['validation_origin'], state['source_role']), ('automatic', 'digital'))
        self.assertTrue(state['complete'])
        # The history names the rules as the basis, not a validated form profile.
        basis = [entry['reason'] for entry in state['history'] if entry['action'] == 'data_automated']
        self.assertEqual(basis, ['Rücklaufregeln: eindeutige Zuordnung, Beurteilung oder Entscheid gelesen'])
        case = self.db.execute('SELECT overall_rating_code FROM dialog_cases WHERE case_id=?', (self.case_id,)).fetchone()
        self.assertEqual(case[0], 'C')
        reviewed = json.loads(self.item(item)['reviewed_json'])
        self.assertEqual(reviewed['_rules']['reason'], 'accepted_rating')
        self.assertTrue(self.db.execute("SELECT 1 FROM audit_log WHERE action='return_rules_applied'").fetchone())

    def test_ratings_d_and_e_are_taken_over_and_filed_at_the_end_like_the_others(self):
        self.apply_mode()
        item = self.stage('review', rating='Ungenügend')
        record = self.record(item)
        self.assertEqual((record['apply_code'], record['handoff_code'], record['rating']),
                         ('applied', 'pending', 'E'))
        self.assertFalse(list((self.root / 'handoff').glob('**/*.pdf')))
        result = decisions.file_pending(self.db, self.root / 'handoff')
        self.assertEqual((result['staged'], result['scan_required']), (1, 1))
        self.assertEqual(self.record(item)['handoff_code'], 'staged')

    def test_not_conducted_is_taken_over_as_administrative_document(self):
        self.apply_mode()
        # Assessments filled in although not conducted: refused by the takeover as by hand.
        filled = self.stage('filled', conducted='Nein', rating='', no_reason='Längere Abwesenheit')
        self.assertEqual((self.record(filled)['reason'], self.record(filled)['apply_code']),
                         ('accepted_not_conducted', 'precondition_failed'))
        self.assertEqual(self.item(filled)['status'], 'pending')
        with self.db:
            self.db.execute("UPDATE workflow_pdf_state SET dismissed=1 WHERE import_id=?", (filled,))
            self.db.execute("INSERT OR IGNORE INTO workflow_pdf_state(import_id,revision,dismissed,reason,updated_at) "
                            "VALUES (?,1,1,'Test','2026-01-01')", (filled,))
        item = self.stage('review', conducted='Nein', rating='', blank_optional=True)
        self.assertEqual((self.record(item)['reason'], self.record(item)['apply_code']),
                         ('accepted_not_conducted', 'applied'))
        variant = self.db.execute('SELECT variant FROM official_documents').fetchone()[0]
        self.assertEqual(variant, 'administrative')
        case = self.db.execute('SELECT dialog_date,overall_rating_code FROM dialog_cases WHERE case_id=?',
                               (self.case_id,)).fetchone()
        self.assertEqual(tuple(case), ('', ''))

    def test_outlook_is_taken_over(self):
        self.apply_mode()
        item = self.stage('outlook', kind='outlook')
        self.assertEqual((self.record(item)['reason'], self.record(item)['apply_code']), ('accepted_outlook', 'applied'))
        self.assertEqual(self.item(item)['status'], 'imported')

    def test_feedback_is_taken_over(self):
        from tests.test_word_feedback import feedback_pdf
        self.apply_mode()
        item = self.stage_file(feedback_pdf(self.root / 'feedback.pdf', name='Testperson', pn='111116'), 'Feedback.pdf')
        record = self.record(item)
        self.assertEqual((record['reason'], record['apply_code']), ('accepted_feedback', 'applied'))
        self.assertEqual(self.item(item)['status'], 'imported')
        submission = self.db.execute('SELECT cycle_id,manager_pn FROM word_feedback_submissions').fetchone()
        self.assertEqual(tuple(submission), (self.cycle_id, '111116'))

    def test_probation_review_creates_its_part_with_the_period_of_the_stock(self):
        self.apply_mode()
        item = self.stage('probation', **PROBATION)
        record = self.record(item)
        self.assertEqual((record['reason'], record['creates_part'], record['apply_code']),
                         ('accepted_decision', 1, 'applied'))
        employment = self.db.execute("SELECT * FROM employment_assignments WHERE person_number='111114'").fetchone()
        event = self.db.execute("""SELECT e.period_start,e.period_end,e.event_type,e.source FROM dialog_events e
            JOIN employment_assignments a ON a.id=e.employment_id
            WHERE a.person_number='111114' AND e.event_type='probation_review'""").fetchone()
        self.assertEqual(tuple(event), (*rules.probation_period(employment), 'probation_review', 'rule'))

    def test_probation_review_with_exit_during_probation_ends_at_the_exit(self):
        with self.db:
            self.db.execute("UPDATE employment_assignments SET exit_date='2025-10-15' WHERE person_number='111114'")
        self.apply_mode()
        item = self.stage('probation', employment_continues='Nein', **PROBATION)
        record = self.record(item)
        self.assertEqual((record['employment_decision'], record['apply_code']), ('nein', 'applied'))
        event = self.db.execute("""SELECT e.period_end FROM dialog_events e
            JOIN employment_assignments a ON a.id=e.employment_id
            WHERE a.person_number='111114' AND e.event_type='probation_review'""").fetchone()
        self.assertEqual(event[0], '2025-10-15')

    def test_request_and_assign_are_stored_and_stay_open(self):
        self.apply_mode()
        request = self.stage('request', rating='')
        assign = self.stage('assign', pn='111111', employee_name='Rufname3 Nachname3')
        self.assertEqual((self.record(request)['outcome'], self.record(request)['reason']), ('request', 'rating_missing'))
        self.assertEqual(self.record(assign)['outcome'], 'assign')
        for item in (request, assign):
            self.assertEqual(self.item(item)['status'], 'pending')
            self.assertFalse(self.record(item)['apply_code'])
            self.assertEqual(decisions.apply_accepted(self.db, item).code, 'not_accepted')
        self.assertEqual(self.count('official_documents'), 0)

    def test_other_manager_is_taken_over_with_a_fixed_reason(self):
        self.apply_mode()
        item = self.stage('review', manager='111118')
        record = self.record(item)
        self.assertEqual((record['reason'], record['notice'], record['apply_code']),
                         ('accepted_rating', 'manager_differs', 'applied'))
        self.assertEqual(self.item(item)['review_note'], decisions.MANAGER_DIFFERS_REASON)
        self.assertNotIn('ß', decisions.MANAGER_DIFFERS_REASON)

    def test_outlook_of_another_year_is_taken_over(self):
        self.apply_mode()
        item = self.stage('outlook', kind='outlook', year=2031)
        self.assertEqual((self.record(item)['case_id'], self.record(item)['apply_code']), (self.case_id, 'applied'))

    def test_columnwise_ocr_scan_is_read_by_rows_and_taken_over(self):
        self.apply_mode(StandInLayoutOcr({}))
        item = self.stage_columns_scan()
        record = self.record(item)
        self.assertEqual((record['reason'], record['text_source'], record['ocr_code'], record['rating']),
                         ('accepted_rating', 'ocr_rows', 'read', 'C'))
        self.assertEqual(record['apply_code'], 'applied')
        self.assertEqual(json.loads(record['ocr_facts_json'])['geometry'], ['words'])
        document = self.item(item)['official_document_id']
        state = return_review.view(self.db, document)
        self.assertEqual((state['source_role'], state['validation_origin']), ('scan', 'automatic'))
        reviewed = json.loads(self.item(item)['reviewed_json'])
        self.assertEqual(reviewed['unavailable_content'], list(decisions.CONTENT_GROUPS))
        self.assertEqual(reviewed['data']['manager_pn'], '111118')
        # Read once; the stored analysis of the intake itself is unchanged.
        self.assertEqual(len(self.app.extensions[decisions.OCR_EXTENSION].read), 1)
        self.assertNotIn('ocr_candidates', json.loads(self.item(item)['parsed_json']).get('data', {}))

    def test_scan_with_placeholder_is_requested_not_unreadable(self):
        decisions.set_mode(self.db, 'propose')
        layer = self.stage_file(scan_pdf(self.root / 'layer.pdf', SCAN_HEADER + ['Der Gesamteindruck ist: Bitte wählen']),
                                'Scan.pdf')
        self.assertEqual((self.record(layer)['outcome'], self.record(layer)['reason']), ('request', 'rating_missing'))
        self.use_ocr(StandInLayoutOcr({}))
        cells = [TITLE, *head('111117', 'Rufname7', 'Nachname7'), *rated((8, 1600, 'Bitte wählen'))]
        ocr = self.stage_columns_scan(cells, shade=31)
        self.assertEqual((self.record(ocr)['reason'], self.record(ocr)['text_source']), ('rating_missing', 'ocr_rows'))
        probation = ['Mitarbeitenden-Dialog (MD) - Rückblick auf die Probezeit', 'Name: Rufname4 Nachname4 PN: 111114',
                     'Wird das Arbeitsverhältnis weitergeführt? Bitte wählen']
        item = self.stage_file(scan_pdf(self.root / 'probation.pdf', probation), 'Probezeit.pdf')
        self.assertEqual(self.record(item)['reason'], 'decision_missing')

    def test_r5_names_the_person_before_r2(self):
        decisions.set_mode(self.db, 'propose')
        kind = 'Mitarbeitenden-Dialog (MD) - Rückblick'
        lines = [kind, 'Name: Rufname7 Nachname7 111117', 'Rückblick auf: 01.01.2025 bis 31.12.2025',
                 'Der Gesamteindruck ist: Gut']
        item = self.stage_file(scan_pdf(self.root / 'r5.pdf', lines), 'Scan.pdf')
        record = self.record(item)
        self.assertEqual((record['reason'], record['case_id'], record['person_number']),
                         ('accepted_rating', '2025-111118-111117', '111117'))
        # R5 and R2 name different people: not unique.
        lines = [kind, 'Name: Nachname7 111117', 'Rufname3 Nachname3', 'Der Gesamteindruck ist: Gut']
        item = self.stage_file(scan_pdf(self.root / 'differ.pdf', lines), 'Scan_Nachname3_111113.pdf')
        self.assertEqual(self.record(item)['reason'], 'scan_identity_unreadable')
        people = candidates_module.PersonDirectory(self.db)
        text = '\n'.join(lines)
        self.assertEqual(candidates_module.head_line_person(people, text), '111117')
        self.assertEqual(candidates_module.candidates(people, text, 'Scan_Nachname3_111113.pdf').r2, '111113')
        self.assertEqual(candidates_module.scan_person(people, text, 'Scan_Nachname3_111113.pdf'), '')
        # «Name VG:» is no head line of the person.
        self.assertEqual(candidates_module.head_line_person(people, 'Name VG: Nachname8 111118'), '')

    def test_duplicates_and_documents_without_form_are_settled(self):
        decisions.set_mode(self.db, 'propose')
        first = self.stage('review')
        copy = self.stage_file(resaved(self.root / 'review.pdf', self.root / 'copy.pdf'), 'Kopie.pdf')
        self.assertEqual(self.resolved(copy).reason, 'duplicate_content')
        self.assertEqual(decisions.settle(self.db, first).code, 'not_settleable')
        self.assertEqual(decisions.settle(self.db, copy).code, 'settled_duplicate')
        self.assertEqual((self.item(copy)['status'], self.item(copy)['duplicate_of']), ('duplicate', first))
        self.assertEqual(decisions.apply_accepted(self.db, first).code, 'applied')
        letter = self.root / 'letter.pdf'
        from reportlab.pdfgen import canvas
        page = canvas.Canvas(str(letter))
        page.drawString(40, 800, 'Rechnung Nr. 4711 für Büromaterial')
        page.save()
        other = self.stage_file(letter, 'Rechnung.pdf')
        self.assertEqual(self.record(other)['outcome'], 'not_md')
        self.assertEqual(decisions.settle(self.db, other).code, 'settled_not_md')
        reviewed = json.loads(self.item(other)['reviewed_json'])
        self.assertEqual(reviewed['_intake']['classification'], 'not_md')
        state = self.db.execute('SELECT dismissed FROM workflow_pdf_state WHERE import_id=?', (other,)).fetchone()
        self.assertEqual(state[0], 1)

    def test_copy_sent_again_after_the_takeover_is_a_duplicate(self):
        decisions.set_mode(self.db, 'propose')
        first = self.stage('review')
        self.assertEqual(decisions.apply_accepted(self.db, first).code, 'applied')
        copy = self.stage_file(resaved(self.root / 'review.pdf', self.root / 'copy.pdf'), 'Kopie.pdf')
        self.assertEqual(self.resolved(copy).reason, 'duplicate_content')
        # Another version of the same part is still a competing version.
        other = self.stage('later', marker='Andere Fassung')
        self.assertEqual(self.resolved(other).reason, 'competing_version')
        self.assertEqual(decisions.settle(self.db, other).code, 'not_settleable')
        self.assertEqual(decisions.settle(self.db, copy).code, 'settled_duplicate')
        self.assertEqual((self.item(copy)['status'], self.item(copy)['duplicate_of']), ('duplicate', first))
        self.assertEqual(self.count('official_documents'), 1)

    # --- Not taken over automatically in this version --------------------------------------

    def test_existing_version_draft_and_pdf_scan_pair_are_not_automatic(self):
        decisions.set_mode(self.db, 'propose')
        draft = self.stage('draft')
        with self.db:
            self.db.execute("UPDATE word_pdf_imports SET reviewed_json='{\"_draft\":{}}' WHERE id=?", (draft,))
        self.assertEqual(decisions.apply_accepted(self.db, draft).code, 'draft')
        self.assertEqual(self.item(draft)['status'], 'pending')
        with self.db:
            self.db.execute("UPDATE word_pdf_imports SET reviewed_json='' WHERE id=?", (draft,))
        self.assertEqual(decisions.apply_accepted(self.db, draft).code, 'applied')
        # A further digital version is competing, a readable scan of the same part after the PDF is a pair.
        later = self.stage('later', marker='Andere Fassung')
        self.assertEqual(self.resolved(later).reason, 'competing_version')
        lines = SCAN_HEADER + ['Der Gesamteindruck ist: Gut']
        scan = self.stage_file(scan_pdf(self.root / 'pair.pdf', lines), 'Scan_Nachname3_111113.pdf')
        self.assertEqual(self.record(scan)['reason'], 'accepted_rating')
        self.assertEqual(decisions.apply_accepted(self.db, scan).code, 'existing_version')
        self.assertEqual(self.count('official_documents'), 1)

    def test_scan_without_readable_rating_beside_the_pdf_is_a_pair(self):
        decisions.set_mode(self.db, 'propose')
        pdf = self.stage('review')
        scan = self.stage_file(scan_pdf(self.root / 'pair.pdf', SCAN_HEADER), 'Scan_Nachname3_111113.pdf')
        self.assertEqual(self.resolved(scan).reason, 'accepted_rating_from_pdf')
        # The PDF is the document, the scan is attached to it as evidence (tests/test_return_pairs.py).
        result = decisions.apply_accepted(self.db, scan)
        self.assertEqual((result.code, [value.code for value in result.companions]),
                         ('settled_scan_attached', ['applied']))
        self.assertEqual(self.record(scan)['apply_code'], 'settled_scan_attached')
        self.assertEqual(self.record(pdf)['apply_code'], 'applied')
        self.assertEqual(decisions.apply_accepted(self.db, pdf).code, 'not_pending')

    # --- Errors ---------------------------------------------------------------------------

    def test_precondition_failing_inside_the_takeover_rolls_back_the_new_part(self):
        decisions.set_mode(self.db, 'propose')
        item = self.stage('probation', **PROBATION)
        events = self.count('dialog_events')
        with patch('webapp.services.word_pdf_imports.inspect_pdf', side_effect=ValueError('Test')):
            result = decisions.apply_accepted(self.db, item)
        self.assertEqual(result.code, 'precondition_failed')
        self.assertEqual(self.count('dialog_events'), events)
        self.assertEqual(self.count('official_documents'), 0)
        self.assertEqual(self.item(item)['status'], 'pending')
        self.assertEqual(self.record(item)['apply_code'], 'precondition_failed')
        self.assertEqual(decisions.apply_accepted(self.db, item).code, 'applied')

    def test_technical_error_and_changed_original_never_raise(self):
        decisions.set_mode(self.db, 'propose')
        item = self.stage('review')
        with patch('webapp.services.word_pdf_imports.confirm_import', side_effect=RuntimeError('Test')):
            self.assertEqual(decisions.apply_accepted(self.db, item).code, 'technical_error')
        Path(self.item(item)['stored_path']).write_bytes(b'%PDF-1.4 anders')
        self.assertEqual(decisions.apply_accepted(self.db, item).code, 'precondition_failed')
        self.assertEqual(self.item(item)['status'], 'pending')
        self.assertEqual(self.count('official_documents'), 0)

    def test_handoff_failure_keeps_the_takeover(self):
        self.apply_mode()
        item = self.stage('review')
        with patch('webapp.services.return_review.handoff', side_effect=ValueError('Test')):
            self.file()
        record = self.record(item)
        self.assertEqual((record['apply_code'], record['handoff_code']), ('applied', 'handoff_failed'))
        self.assertEqual(self.item(item)['status'], 'imported')

    def test_without_ocr_or_with_a_failing_ocr_the_strict_decision_stays(self):
        decisions.set_mode(self.db, 'propose')
        self.use_ocr(None)
        first = self.stage_columns_scan()
        self.assertEqual((self.record(first)['reason'], self.record(first)['ocr_code']), ('scan_no_text', 'unavailable'))
        self.use_ocr(StandInOcr({}, available=False))
        second = self.stage_columns_scan(shade=32)
        self.assertEqual(self.record(second)['ocr_code'], 'unavailable')

        class Raising(StandInOcr):
            def read_pdf(self, path):
                raise RuntimeError('Test')

        self.use_ocr(Raising({}))
        third = self.stage_columns_scan(shade=33)
        self.assertEqual((self.record(third)['reason'], self.record(third)['ocr_code']), ('scan_no_text', 'read_failed'))
        self.use_ocr(StandInOcr({}, failing=()))
        Path(self.item(third)['stored_path']).write_bytes(b'anders')
        evaluation = decisions.evaluate_import(self.db, self.item(third), ocr=StandInOcr({}))
        self.assertEqual(evaluation.ocr_code, 'file_changed')

    def test_stage_pdf_never_fails_because_of_the_rules(self):
        self.apply_mode()
        with patch('webapp.services.return_decisions.evaluate_import', side_effect=RuntimeError('Test')):
            item = self.stage('review')
        self.assertEqual(self.item(item)['status'], 'pending')
        with patch('webapp.services.return_decisions.store_evaluation', side_effect=sqlite3.OperationalError('Test')):
            second = self.stage('second', kind='outlook')
        self.assertEqual(self.item(second)['status'], 'pending')
        self.assertIsNone(self.record(second))
        # The connection is usable afterwards.
        self.assertEqual(self.record(self.stage('third', rating='Sehr gut'))['outcome'], 'accepted')

    def test_evaluation_error_of_a_stored_analysis_is_a_code(self):
        decisions.set_mode(self.db, 'propose')
        item = self.stage('review')
        with self.db:
            self.db.execute("UPDATE word_pdf_imports SET parsed_json='kaputt' WHERE id=?", (item,))
        evaluation = decisions.evaluate_import(self.db, self.item(item))
        self.assertEqual((evaluation.decision.reason, evaluation.error_code),
                         ('evaluation_error', 'stored_analysis_invalid'))

    # --- Batch ----------------------------------------------------------------------------

    def test_evaluate_pending_and_apply_all_with_backup(self):
        first = self.stage('review')
        second = self.stage('outlook', kind='outlook')
        third = self.stage('request', rating='')
        self.assertEqual(self.count('hr_return_rule_outcomes'), 0)
        result = decisions.evaluate_pending(self.db, limit=2)
        self.assertEqual((result['evaluated'], result['remaining']), (2, 1))
        self.assertEqual(decisions.evaluate_pending(self.db)['remaining'], 0)
        backups = []
        batch = decisions.apply_all_accepted(self.db, backup=lambda db: backups.append(1) or 'sicherung.zip')
        self.assertEqual(batch.counts, {'applied': 2})
        self.assertEqual((backups, batch.backup), ([1], 'sicherung.zip'))
        self.assertEqual([self.item(i)['status'] for i in (first, second, third)], ['imported', 'imported', 'pending'])
        self.assertEqual(decisions.apply_all_accepted(self.db, backup=lambda db: backups.append(1)).counts, {})
        self.assertEqual(backups, [1])

    def test_apply_all_uses_the_app_backup_and_stops_when_it_fails(self):
        decisions.set_mode(self.db, 'propose')
        item = self.stage('review')
        with patch('webapp.services.operations.create_system_backup', side_effect=OSError('Test')):
            batch = decisions.apply_all_accepted(self.db)
        self.assertEqual((batch.counts, batch.backup), ({'backup_failed': 1}, 'failed'))
        self.assertEqual(self.item(item)['status'], 'pending')
        # Without an app (no way to make a backup) nothing is taken over either.
        with patch('flask.has_app_context', return_value=False):
            batch = decisions.apply_all_accepted(self.db)
        self.assertEqual((batch.counts, batch.backup), ({'backup_failed': 1}, 'failed'))
        self.assertEqual(self.item(item)['status'], 'pending')
        batch = decisions.apply_all_accepted(self.db)
        self.assertEqual(batch.counts, {'applied': 1})
        self.assertTrue(batch.backup.endswith('.zip') or batch.backup)

    def test_changed_rules_outcome_is_stored_again_before_a_takeover(self):
        decisions.set_mode(self.db, 'propose')
        item = self.stage('review')
        with self.db:
            self.db.execute("UPDATE hr_return_rule_outcomes SET rating='B' WHERE import_id=?", (item,))
        self.assertEqual(decisions.apply_accepted(self.db, item).code, 'decision_changed')
        self.assertEqual(self.record(item)['rating'], 'C')
        self.assertEqual(decisions.apply_accepted(self.db, item).code, 'applied')


class SameAsManualTest(Fixture, unittest.TestCase):
    """A takeover by the rules gives the same data as HR taking the same PDF over by hand."""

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

    def manual(self, env, item, data, *, scope, source_role, case_id):
        employment = env.db.execute("""SELECT id FROM employment_assignments WHERE person_number=?
            AND assignment_number='1'""", (data['pn'],)).fetchone()[0]
        values = {**data, 'scope': scope, 'source_role': source_role, 'case_id': case_id, 'assignment': '1',
                  'employment_id': str(employment), 'action': 'confirm', 'checked': 'yes', 'revision': '0',
                  'csrf_token': env.csrf}
        response = env.client.post(f'/word-pdf-imports/{item}', data=values)
        env.assertion = response.status_code
        return env.snapshot(case_id)

    def test_digital_review(self):
        auto = self.fresh()
        decisions.set_mode(auto.db, 'propose')
        item = auto.stage('review', blank_optional=True, rating='Gut')
        self.assertEqual(decisions.apply_accepted(auto.db, item).code, 'applied')
        automatic = auto.snapshot(auto.case_id)
        workflow_fixtures.GoalWorkflowTest.tearDown(self.envs.pop())

        hand = self.fresh()
        item = hand.stage('review', blank_optional=True, rating='Gut')
        data = {'document_kind': 'review', 'pn': '111113', 'period_start': '2025-01-01', 'period_end': '2025-12-31',
                'dialog_date': '', 'conducted': '', 'rating': 'C', 'probation': 'nein'}
        manual = self.manual(hand, item, data, scope='full', source_role='digital', case_id=hand.case_id)
        for key in ('document', 'intake', 'part', 'section'):
            self.assertEqual(automatic[key], manual[key], key)
        # The conversation date the form left empty is today in both.
        self.assertEqual(automatic['case'], manual['case'])
        self.assertEqual(automatic['review'][0], manual['review'][0])

    def test_ocr_scan(self):
        auto = self.fresh()
        decisions.set_mode(auto.db, 'propose')
        auto.use_ocr(StandInLayoutOcr({}))
        cells = [TITLE, *head('111113', 'Rufname3', 'Nachname3', manager=('111116', 'Rufname6', 'Nachname6')),
                 *rated((8, 1600, 'Gut'))]
        item = auto.stage_columns_scan(cells, 'Rueckblick_2025_Nachname3_Rufname3_111113.pdf')
        self.assertEqual(auto.record(item)['reason'], 'accepted_rating')
        self.assertEqual(decisions.apply_accepted(auto.db, item).code, 'applied')
        automatic = auto.snapshot(auto.case_id)
        workflow_fixtures.GoalWorkflowTest.tearDown(self.envs.pop())

        hand = self.fresh()
        item = hand.stage_columns_scan(cells, 'Rueckblick_2025_Nachname3_Rufname3_111113.pdf')
        data = {'document_kind': 'review', 'pn': '111113', 'manager_pn': '111116', 'period_start': '2025-01-01',
                'period_end': '2025-12-31', 'dialog_date': '2026-01-15', 'conducted': '', 'rating': 'C',
                'probation': 'nein'}
        manual = self.manual(hand, item, data, scope='full', source_role='scan', case_id=hand.case_id)
        self.maxDiff = None
        self.assertEqual(automatic, manual)


class DryRunEqualityTest(Fixture, unittest.TestCase):
    """The live decisions equal the final decisions of the dry run on the same intake."""

    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def test_same_decisions_as_the_dry_run(self):
        from tests.test_word_feedback import feedback_pdf
        decisions.set_mode(self.db, 'propose')
        reader = self.use_ocr(StandInLayoutOcr({}))
        ids = {'digital': self.stage('review'),
               'outlook': self.stage('outlook', kind='outlook'),
               'probation': self.stage('probation', **PROBATION),
               'request': self.stage('request', pn='111115', manager='111117', rating=''),
               'feedback': self.stage_file(feedback_pdf(self.root / 'feedback.pdf', name='Testperson', pn='111116'),
                                           'Feedback.pdf'),
               'columns': self.stage_columns_scan(),
               'placeholder': self.stage_columns_scan(
                   [TITLE, *head('111115', 'Rufname5', 'Nachname5', manager=('111117', 'Rufname7', 'Nachname7')),
                    *rated((8, 1600, 'Bitte wählen'))], 'Rueckblick_2025_Nachname5_Rufname5_111115.pdf', shade=34)}
        live = {entry.import_id: entry.decision for entry in decisions.resolved_decisions(self.db)}
        self.assertEqual(live[ids['columns']].reason, 'accepted_rating')
        from webapp.db import close_db
        close_db()
        result = dry_run.run(Path(self.app.config['DATABASE']), self.root / 'data', self.root / 'trockenlauf',
                             progress=lambda text: None, ocr=StandInLayoutOcr(dict(reader.pages)))
        from webapp.db import get_db
        self.db = get_db()
        final = {entry.import_id: entry.rows_r2 for entry in result.entries}
        for key, import_id in ids.items():
            with self.subTest(key=key):
                self.assertEqual(live[import_id], final[import_id])
        self.assertEqual(live[ids['placeholder']].reason, 'rating_missing')
        summary = result.summary_path.read_text(encoding='utf-8')
        section = summary[summary.index('\n16. Zeilenweiser Text'):summary.index('\n17. Wo steht')]
        # Both image scans carry a head line «Name: … PN: …» of the person named by the file.
        self.assertIn(f"{'R5 eindeutig':<66}{2:>11d}{0:>11d}{2:>11d}", section)
        self.assertIn(f"{'  davon R2 nicht eindeutig':<66}{0:>11d}{0:>11d}{0:>11d}", section)
        self.assertIn(f"{'R5 und R2 eindeutig, aber verschiedene Personen (nicht eindeutig)':<66}"
                      f"{0:>11d}{0:>11d}{0:>11d}", section)
        rating = summary[summary.index('\n17. Wo steht'):]
        label = '    ' + candidates_module.RATING_PLACES['placeholder']
        self.assertIn(f"{label:<66}{1:>11d}{0:>11d}{1:>11d}", rating)


class MigrationTest(unittest.TestCase):
    def test_fresh_database_and_database_at_014_give_the_same_schema(self):
        import tempfile
        from webapp import create_app
        from webapp.db import get_db
        from webapp.migrations import migrate

        def schema(connection):
            return sorted(tuple(row) for row in connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"))

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            results = []
            for name, before in (('fresh', None), ('old', '015_return_rule_outcomes')):
                app = create_app({'TESTING': True, 'AUTH_DISABLED': True, 'SECRET_KEY': 'test',
                                  'DATABASE': str(root / f'{name}.sqlite3'), 'STORAGE_ROOT': str(root / name)})
                with app.app_context():
                    db = get_db()
                    migrate(db)
                    if before:
                        # Back to the state of 014, then migrate again.
                        db.executescript("""DROP TABLE hr_return_rule_settings; DROP TABLE hr_return_rule_outcomes;
                            DELETE FROM schema_migrations WHERE version='015_return_rule_outcomes';""")
                        self.assertEqual(decisions.mode(db), 'off')
                        migrate(db)
                    results.append(schema(db))
                    self.assertEqual(db.execute('SELECT mode FROM hr_return_rule_settings').fetchall()[0][0], 'off')
                    migrate(db)
                    self.assertEqual(schema(db), results[-1])
            self.assertEqual(results[0], results[1])
            self.assertTrue(any(row[1] == 'hr_return_rule_outcomes' for row in results[0]))


if __name__ == '__main__':
    unittest.main()
