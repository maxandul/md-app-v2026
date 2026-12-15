"""PDF and scan of the same part without HR: the PDF is the document, the scan its evidence.

Invented data only (synthetic SAP sample and generated PDFs). Cases A to F of
``docs/STAND_UND_PLAN.md`` (3.0, table «PDF und Scan desselben Rückblicks»):

* A: PDF and scan both open: the PDF is taken over, the scan attached, only the scan filed.
* B: scan after the PDF taken over: the scan is attached (and filed in addition).
* C: PDF after the scan taken over: the PDF is closed without handover, the document stays.
* D: different ratings: exception for HR, nothing happens.
* E: another scan or another PDF beside the document: by hand as before.
* F: unreadable scan alone: HR; the PDF arriving later makes it case A.
"""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.e2_pdf_factory import form_pdf
from tests.test_return_rule_pages import PAGE
from tests.test_return_rules import SCAN_HEADER, scan_pdf
from tests.test_return_scan_files import ScanFixture
from webapp.services import return_clarifications as clarifications
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_review as returns
from webapp.services import return_rules as rules
from webapp.services.outlook_lock import LockBusyError
from webapp.services.word_pdf_imports import stage_pdf

SCAN_NAME = 'Scan_Nachname3_111113.pdf'
READABLE = SCAN_HEADER + ['Der Gesamteindruck ist: Gut']


class Crash(BaseException):
    """The process ends between two steps (not caught like an ordinary error)."""


class PairFixture(ScanFixture):
    def scan(self, name='scan', lines=READABLE):
        return self.stage_file(scan_pdf(self.root / (name + '.pdf'), lines), SCAN_NAME)

    def handed(self, import_id):
        """Roles of the files handed over for the document of an intake."""
        return sorted(row[0] for row in self.db.execute('SELECT file_role FROM hr_return_handoffs WHERE document_id=?',
                                                        (self.document(import_id),)))

    def open_ids(self):
        return [entry.import_id for entry in decisions.resolved_decisions(self.db)]

    def audit(self, action):
        return [json.loads(row[0]) for row in self.db.execute(
            'SELECT details_json FROM audit_log WHERE action=? ORDER BY id', (action,))]

    def evidence(self, import_id):
        return self.db.execute('SELECT COUNT(*) FROM hr_return_evidence WHERE document_id=?',
                               (self.document(import_id),)).fetchone()[0]

    def assert_attached(self, pdf, scan):
        self.assertEqual((self.item(pdf)['status'], self.item(scan)['status']), ('imported', 'imported'))
        self.assertEqual(self.item(scan)['official_document_id'], self.document(pdf))
        self.assertEqual(self.record(scan)['apply_code'], 'settled_scan_attached')
        state = self.state(pdf)
        self.assertEqual((state['source_role'], self.evidence(pdf)), ('digital', 1))
        self.assertEqual(state['evidence']['sha256'], self.item(scan)['sha256'])
        self.assertNotIn(scan, self.open_ids())
        self.assertEqual(self.audit('return_rules_scan_attached')[-1]['document_id'], self.document(pdf))


class CaseATest(PairFixture, unittest.TestCase):
    def test_both_open_the_pdf_is_the_document_and_only_the_scan_is_filed(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan()
        self.assertEqual({entry.decision.outcome for entry in decisions.resolved_decisions(self.db)}, {rules.ACCEPTED})
        result = decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(result.counts, {'applied': 1, 'settled_scan_attached': 1})
        self.assert_attached(pdf, scan)
        self.assertEqual(self.audit('return_rules_applied')[-1]['pair_scan'], scan)
        self.end_of_intake()
        self.assertEqual(len(self.filed()), 1)
        self.assertIn('_HANDSCAN', self.filed()[0])
        self.assertEqual((self.handed(pdf), self.codes(pdf)), (['scan'], ['staged']))
        self.assertTrue(self.state(pdf)['complete'])
        # Nothing twice.
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(self.filed()), 1)
        self.assertEqual(decisions.apply_accepted(self.db, scan).code, 'not_pending')
        self.assertEqual(self.evidence(pdf), 1)

    def test_pdf_without_rating_takes_it_from_the_readable_scan(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review', rating=''), self.scan()
        self.assertEqual(self.resolved(pdf).reason, 'accepted_rating_from_scan')
        # The scan comes first here: it takes over the PDF, the PDF attaches it.
        result = decisions.apply_accepted(self.db, scan)
        self.assertEqual((result.code, [value.code for value in result.companions]),
                         ('settled_scan_attached', ['applied']))
        self.assert_attached(pdf, scan)
        rating = self.db.execute('SELECT overall_rating_code FROM dialog_cases WHERE case_id=?',
                                 (self.state(pdf)['case_id'],)).fetchone()[0]
        self.assertEqual(rating, 'C')

    def test_scan_with_nothing_selected_beside_the_pdf_with_rating(self):
        decisions.set_mode(self.db, 'propose')
        scan = self.scan(lines=SCAN_HEADER + ['Der Gesamteindruck ist: Bitte wählen.'])
        self.assertEqual(self.resolved(scan).outcome, rules.REQUEST)
        pdf = self.stage('review')
        self.assertEqual(self.resolved(scan).reason, 'accepted_rating_from_pdf')
        decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assert_attached(pdf, scan)

    def test_proposal_is_shown_and_taken_over_with_the_existing_button(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan()
        html = self.page(PAGE)
        data = overview.overview(self.db, group=rules.ACCEPTED)
        hints = {row['import_id']: row['hint'] for row in data['rows']}
        self.assertEqual(hints, {pdf: decisions.PAIR_HINTS[(decisions.PAIR_BOTH_OPEN, 'digital')],
                                 scan: decisions.PAIR_HINTS[(decisions.PAIR_BOTH_OPEN, 'scan')]})
        self.assertIn('Alle 2 eindeutigen übernehmen', html)
        self.assertEqual(self.count('official_documents'), 0)
        html = self.post('/ruecklaeufe/regeln/uebernehmen').get_data(as_text=True)
        self.assertIn('1 übernommen.', html)
        self.assertIn('1 Scan als Nachweis an das PDF desselben Gesprächs angehängt.', html)
        self.assertNotIn('nicht übernommen', html)
        self.assert_attached(pdf, scan)
        self.assertEqual(len(self.filed()), 1)
        self.assertIn('_HANDSCAN', self.filed()[0])

    def test_pdf_with_waiver_and_scan_with_rating_stay_with_hr(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review', rating='', conducted='Nein'), self.scan()
        self.assertEqual(self.resolved(pdf).reason, 'accepted_not_conducted')
        result = decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(result.counts, {'pair_not_automatic': 2})
        self.assertEqual(self.status(pdf, scan), ['pending', 'pending'])
        self.assertEqual(self.count('official_documents'), 0)

    def test_two_scans_beside_one_pdf_stay_with_hr(self):
        decisions.set_mode(self.db, 'propose')
        pdf, first = self.stage('review'), self.scan()
        second = self.scan('second', READABLE + ['Bemerkung: zweites Exemplar'])
        self.assertEqual(self.resolved(second).reason, 'competing_version')
        self.assertEqual(decisions.apply_accepted(self.db, pdf).code, 'pair_not_automatic')
        self.assertEqual(decisions.apply_accepted(self.db, first).code, 'pair_not_automatic')
        self.assertEqual(self.status(pdf, first, second), ['pending'] * 3)


class CaseBTest(PairFixture, unittest.TestCase):
    def test_scan_after_the_filed_pdf_is_attached_and_follows_in_addition(self):
        pdf = self.stage('review')
        self.end_of_intake()
        files = self.filed()
        self.assertEqual(len(files), 1)
        scan = self.scan()
        self.assert_attached(pdf, scan)
        self.end_of_intake()
        self.assertEqual(len(self.filed()), 2)
        self.assertIn('_HANDSCAN', sorted(set(self.filed()) - set(files))[0])
        self.assertEqual(self.handed(pdf), ['document', 'scan'])
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(self.filed()), 2)

    def test_unreadable_scan_after_the_pdf_is_attached(self):
        pdf = self.stage('review')
        scan = self.scan(lines=SCAN_HEADER)
        self.assertEqual(self.record(scan)['reason'], 'scan_rating_unreadable')
        self.assert_attached(pdf, scan)
        self.assertEqual(self.audit('return_rules_scan_attached')[-1]['reason'], 'accepted_rating_from_pdf')

    def test_scan_with_other_rating_is_a_contradiction(self):
        # Case D beside a document taken over.
        pdf = self.stage('review')
        scan = self.scan(lines=SCAN_HEADER + ['Der Gesamteindruck ist: Genügend'])
        self.assertEqual(self.resolved(scan).reason, 'rating_conflict')
        self.assertEqual((self.item(scan)['status'], self.evidence(pdf)), ('pending', 0))
        self.end_of_intake()
        self.assertEqual(self.handed(pdf), ['document'])

    def test_propose_shows_the_step_and_the_button_takes_it(self):
        decisions.set_mode(self.db, 'propose')
        pdf = self.stage('review')
        decisions.apply_accepted(self.db, pdf)
        scan = self.scan()
        self.assertEqual(self.item(scan)['status'], 'pending')
        data = overview.overview(self.db, group=rules.ACCEPTED)
        self.assertEqual([(row['import_id'], row['hint']) for row in data['rows']],
                         [(scan, decisions.PAIR_HINTS[(decisions.PAIR_SCAN_TO_DOCUMENT, 'scan')])])
        result = decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(result.counts, {'settled_scan_attached': 1})
        self.assert_attached(pdf, scan)


class CaseCTest(PairFixture, unittest.TestCase):
    def snapshot(self, case_id):
        case = self.db.execute('SELECT data_json,overall_rating_code,dialog_date FROM dialog_cases WHERE case_id=?',
                               (case_id,)).fetchone()
        return tuple(case), self.count('official_documents'), self.count('hr_return_evidence')

    def test_pdf_after_the_scan_taken_over_is_closed_and_never_filed(self):
        scan = self.scan()
        self.assertEqual(self.state(scan)['source_role'], 'scan')
        self.end_of_intake()
        self.assertEqual(len(self.filed()), 1)
        before = self.snapshot(self.state(scan)['case_id'])
        pdf = self.stage('review')
        record = self.record(pdf)
        self.assertEqual((record['apply_code'], record['applied_document_id']),
                         ('settled_pdf_beside_scan', self.document(scan)))
        state = self.db.execute('SELECT dismissed,reason FROM workflow_pdf_state WHERE import_id=?', (pdf,)).fetchone()
        self.assertEqual(tuple(state), (1, decisions.PDF_BESIDE_SCAN_NOTE))
        self.assertIsNone(self.item(pdf)['official_document_id'])
        self.assertNotIn(pdf, self.open_ids())
        self.assertEqual(self.snapshot(self.state(scan)['case_id']), before)
        self.assertEqual(self.audit('return_rules_pdf_beside_scan')[-1]['document_id'], self.document(scan))
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(self.filed()), 1)
        self.assertEqual(self.handed(scan), ['scan'])

    def test_pdf_without_rating_beside_the_scan_is_closed_too(self):
        scan = self.scan()
        pdf = self.stage('review', rating='')
        self.assertEqual(self.record(pdf)['apply_code'], 'settled_pdf_beside_scan')
        self.assertEqual(self.state(scan)['source_role'], 'scan')

    def test_pdf_with_other_rating_is_a_contradiction(self):
        scan = self.scan()
        pdf = self.stage('review', rating='Genügend')
        self.assertEqual(self.resolved(pdf).reason, 'rating_conflict')
        self.assertEqual(self.item(pdf)['status'], 'pending')
        self.assertIn(pdf, self.open_ids())
        self.assertEqual(self.audit('return_rules_pdf_beside_scan'), [])


class CaseDTest(PairFixture, unittest.TestCase):
    def test_both_open_with_different_ratings_stay_with_hr(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan(lines=SCAN_HEADER + ['Der Gesamteindruck ist: Genügend'])
        self.assertEqual({self.resolved(pdf).reason, self.resolved(scan).reason}, {'rating_conflict'})
        result = decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(result.counts, {})
        self.assertEqual(self.status(pdf, scan), ['pending', 'pending'])
        self.assertEqual((self.count('official_documents'), self.count('hr_return_evidence')), (0, 0))
        self.assertEqual(self.end_of_intake()['staged'], 0)


class CaseETest(PairFixture, unittest.TestCase):
    def test_another_scan_beside_an_attached_scan_stays_by_hand(self):
        pdf, first = self.stage('review'), self.scan()
        self.assert_attached(pdf, first)
        second = self.scan('second', READABLE + ['Bemerkung: zweites Exemplar'])
        self.assertEqual(self.record(second)['apply_code'], 'existing_version')
        self.assertEqual((self.item(second)['status'], self.evidence(pdf)), ('pending', 1))
        # The identical scan file is still a duplicate of the intake.
        again = stage_pdf(self.db, self.root / 'scan.pdf', filename=SCAN_NAME, directory=self.root / 'incoming',
                          auto_handoff_dir=self.root / 'handoff')
        self.assertEqual(again, (first, True))

    def test_another_scan_beside_a_scan_document_and_another_pdf_stay_by_hand(self):
        scan = self.scan()
        other = self.scan('other', READABLE + ['Bemerkung: zweites Exemplar'])
        self.assertEqual(self.resolved(other).reason, 'competing_version')
        pdf = self.stage('review')
        later = self.stage('later', marker='Andere Fassung')
        self.assertEqual(self.item(pdf)['status'], 'pending')
        self.assertNotEqual(self.record(pdf)['apply_code'], 'settled_pdf_beside_scan')
        self.assertEqual(self.status(other, later), ['pending', 'pending'])
        self.assertEqual(self.state(scan)['source_role'], 'scan')

    def test_second_pdf_beside_a_digital_document_stays_by_hand(self):
        pdf = self.stage('review')
        later = self.stage('later', marker='Andere Fassung')
        self.assertEqual(self.resolved(later).reason, 'competing_version')
        self.assertEqual(self.item(later)['status'], 'pending')
        self.assertEqual(self.document(pdf), self.state(pdf)['id'])


class CaseFTest(PairFixture, unittest.TestCase):
    def test_unreadable_scan_waits_and_the_pdf_arriving_later_makes_it_case_a(self):
        scan = self.scan(lines=SCAN_HEADER)
        self.assertEqual((self.record(scan)['outcome'], self.item(scan)['status']), ('scan_unreadable', 'pending'))
        self.assertEqual(self.end_of_intake()['staged'], 0)
        pdf = self.stage('review')
        self.assert_attached(pdf, scan)
        self.end_of_intake()
        self.assertEqual(len(self.filed()), 1)
        self.assertIn('_HANDSCAN', self.filed()[0])

    def test_after_hr_gave_the_rating_the_pair_stays_with_hr(self):
        decisions.set_mode(self.db, 'propose')
        scan = self.scan(lines=SCAN_HEADER)
        entry = next(entry for entry in decisions.resolved_decisions(self.db) if entry.import_id == scan)
        options = clarifications.options_for(self.db, entry)
        clarifications.store(self.db, scan, options['field'], 'C')
        decisions.set_mode(self.db, 'apply')
        pdf = self.stage('review')
        self.assertEqual(self.record(pdf)['apply_code'], 'pair_not_automatic')
        self.assertEqual(self.status(pdf, scan), ['pending', 'pending'])

    def test_after_hr_began_the_check_the_pair_stays_with_hr(self):
        scan = self.scan(lines=SCAN_HEADER)
        with self.db:
            self.db.execute("UPDATE word_pdf_imports SET reviewed_json='{\"_draft\":{}}' WHERE id=?", (scan,))
        pdf = self.stage('review')
        self.assertEqual(self.record(pdf)['apply_code'], 'pair_not_automatic')
        self.assertEqual(self.status(pdf, scan), ['pending', 'pending'])


class StageTest(PairFixture, unittest.TestCase):
    def test_off_does_nothing(self):
        decisions.set_mode(self.db, 'off')
        pdf, scan = self.stage('review'), self.scan()
        self.assertEqual(self.count('hr_return_rule_outcomes'), 0)
        self.assertEqual(self.status(pdf, scan), ['pending', 'pending'])
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(self.filed(), [])

    def test_off_does_not_complete_an_interrupted_pair(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan()
        with patch('webapp.services.return_review.attach_evidence', side_effect=Crash):
            with self.assertRaises(Crash):
                decisions.apply_accepted(self.db, pdf)
        decisions.set_mode(self.db, 'off')
        self.assertEqual(decisions.complete_interrupted_pairs(self.db), 0)
        self.assertEqual(self.item(scan)['status'], 'pending')


class OutboxTest(PairFixture, unittest.TestCase):
    def assert_only_the_scan_filed(self):
        files = list(self.outbox.glob('*.pdf'))
        self.assertEqual(len(files), 1)
        self.assertIn('_HANDSCAN', files[0].name)
        self.assertEqual(self.count('hr_return_handoffs'), 1)
        self.assertEqual(self.imported(), 2)
        # A further intake process files nothing more.
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(list(self.outbox.glob('*.pdf'))), 1)

    def test_upload_of_pdf_then_scan_files_only_the_scan(self):
        self.upload(form_pdf(self.root / 'Rueckblick_111113.pdf'), scan_pdf(self.root / SCAN_NAME, SCAN_HEADER))
        self.assert_only_the_scan_filed()

    def test_upload_of_unreadable_scan_then_pdf_files_only_the_scan(self):
        self.upload(scan_pdf(self.root / SCAN_NAME, SCAN_HEADER), form_pdf(self.root / 'Rueckblick_111113.pdf'))
        self.assert_only_the_scan_filed()

    def test_readable_scan_first_then_pdf_in_one_intake_files_only_the_scan(self):
        # Each file is decided on arrival: the readable scan becomes the document (C for the PDF).
        self.upload(scan_pdf(self.root / SCAN_NAME, READABLE), form_pdf(self.root / 'Rueckblick_111113.pdf'))
        files = list(self.outbox.glob('*.pdf'))
        self.assertEqual(len(files), 1)
        self.assertIn('_HANDSCAN', files[0].name)
        self.assertEqual(self.count('hr_return_handoffs'), 1)


class RepeatTest(PairFixture, unittest.TestCase):
    def test_interruption_between_pdf_and_scan_is_completed_before_anything_is_filed(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan()
        with patch('webapp.services.return_review.attach_evidence', side_effect=Crash):
            with self.assertRaises(Crash):
                decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(self.status(pdf, scan), ['imported', 'pending'])
        self.assertEqual(self.evidence(pdf), 0)
        # The end of the next intake process attaches the scan first and files only it.
        result = self.end_of_intake()
        self.assertEqual(result['staged'], 1)
        self.assert_attached(pdf, scan)
        self.assertEqual(len(self.filed()), 1)
        self.assertIn('_HANDSCAN', self.filed()[0])
        self.assertEqual(self.handed(pdf), ['scan'])
        # Again: no second evidence, no second file, nothing open.
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(decisions.apply_all_accepted(self.db, handoff_dir=self.outbox,
                                                      backup=lambda db: 'Sicherung').counts, {})
        self.assertEqual((self.evidence(pdf), len(self.filed()), self.open_ids()), (1, 1, []))

    def test_busy_lock_defers_the_scan_and_the_end_of_the_intake_attaches_it(self):
        pdf = self.stage('review')
        with patch('webapp.services.return_review.attach_evidence', side_effect=LockBusyError('belegt')):
            scan = self.scan()
        self.assertEqual((self.item(scan)['status'], self.record(scan)['apply_code']), ('pending', 'scan_attach_deferred'))
        self.assertTrue(decisions.ready_for_takeover(
            next(entry for entry in decisions.resolved_decisions(self.db) if entry.import_id == scan)))
        self.assertEqual(self.end_of_intake()['staged'], 1)
        self.assert_attached(pdf, scan)
        self.assertEqual((len(self.filed()), self.handed(pdf)), (1, ['scan']))

    def test_attaching_the_same_scan_again_is_refused_quietly(self):
        pdf, scan = self.stage('review'), self.scan()
        self.assert_attached(pdf, scan)
        self.assertEqual(decisions.apply_accepted(self.db, scan).code, 'not_pending')
        self.assertEqual(decisions.complete_interrupted_pairs(self.db), 0)
        self.assertEqual(self.evidence(pdf), 1)


class TextTest(unittest.TestCase):
    def test_codes_have_german_texts_without_sharp_s(self):
        texts = [decisions.SETTLE_CODES[code] for code in decisions.PAIR_CODES]
        texts += [decisions.APPLY_CODES['scan_attach_deferred'], decisions.PDF_BESIDE_SCAN_NOTE,
                  *decisions.PAIR_HINTS.values()]
        texts += overview.pair_lines({'settled_scan_attached': 1, 'settled_pdf_beside_scan': 2})
        self.assertTrue(all(texts))
        self.assertFalse([text for text in texts if 'ß' in text])
        self.assertEqual(overview.run_result({'counts': {'applied': 1, 'settled_scan_attached': 1,
                                                         'settled_pdf_beside_scan': 2},
                                              'applied': 1, 'handoffs': {}, 'stop_code': '', 'backup': ''})['lines'],
                         ['1 übernommen.', '1 Scan als Nachweis an das PDF desselben Gesprächs angehängt.',
                          '2 PDF zu bereits übernommenen Scans erledigt; nicht übergeben.'])
        source = (Path(__file__).resolve().parents[1] / 'webapp' / 'services' / 'return_decisions.py').read_text(
            encoding='utf-8')
        self.assertNotIn('ß', source)


if __name__ == '__main__':
    unittest.main()


class EdgeTest(PairFixture, unittest.TestCase):
    """Cases beside the table: an interruption with an unreadable scan, a scan sent twice,
    a scan to a document taken over outside the rules."""

    def test_interruption_with_an_unreadable_scan_never_files_the_pdf_alone(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan(lines=SCAN_HEADER)
        with patch('webapp.services.return_review.attach_evidence', side_effect=Crash):
            with self.assertRaises(Crash):
                decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(self.status(pdf, scan), ['imported', 'pending'])
        self.end_of_intake()
        self.assert_attached(pdf, scan)
        self.assertEqual((len(self.filed()), self.handed(pdf)), (1, ['scan']))

    def test_the_same_scan_sent_again_after_it_was_attached_changes_nothing(self):
        pdf, scan = self.stage('review'), self.scan()
        self.assert_attached(pdf, scan)
        self.end_of_intake()
        again = self.stage_file(Path(self.item(scan)['stored_path']), 'Nochmals_' + SCAN_NAME)
        # The intake recognises the same file: no second intake, nothing new for HR.
        self.assertEqual((again, self.open_ids()), (scan, []))
        self.end_of_intake()
        self.assertEqual((self.evidence(pdf), len(self.filed()), self.handed(pdf)), (1, 1, ['scan']))

    def test_scan_attached_to_a_document_never_handed_over_is_filed_at_the_end_of_the_intake(self):
        pdf = self.stage('review')
        # As after a takeover by hand: the document is there, the rules have nothing pending for it.
        with self.db:
            self.db.execute("UPDATE hr_return_rule_outcomes SET handoff_code='' WHERE import_id=?", (pdf,))
        self.assertEqual(self.end_of_intake()['staged'], 0)
        scan = self.scan()
        self.assert_attached(pdf, scan)
        self.assertEqual(self.end_of_intake()['staged'], 1)
        self.assertEqual((len(self.filed()), self.handed(pdf)), (1, ['scan']))
        self.assertTrue(self.state(pdf)['complete'])

    def test_scan_that_cannot_be_attached_for_a_busy_lock_never_keeps_a_run_going(self):
        from webapp.services import return_runs as runs
        decisions.set_mode(self.db, 'propose')
        pdf = self.stage('review')
        decisions.apply_accepted(self.db, pdf)
        scan = self.scan()
        with patch('webapp.services.return_review.attach_evidence', side_effect=LockBusyError('belegt')):
            run_id = runs.start(self.db, user_id=None)
            for _ in range(12):
                if not runs.active(self.db):
                    break
                runs.step(self.db, run_id, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertIsNone(runs.active(self.db))
        self.assertEqual(runs.get(self.db, run_id)['stop_code'], 'no_progress')
        self.assertEqual((self.item(scan)['status'], self.evidence(pdf)), ('pending', 0))
        # Once the lock is free, the end of the next intake process attaches and files the scan.
        self.end_of_intake()
        self.assert_attached(pdf, scan)
        self.assertEqual(self.handed(pdf), ['scan'])

    def test_pdf_waits_while_its_scan_could_not_be_attached_and_is_still_open(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan()
        with patch('webapp.services.return_review.attach_evidence', side_effect=ValueError('Original fehlt')):
            decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
            self.assertEqual((self.status(pdf, scan), self.record(scan)['apply_code']),
                             (['imported', 'pending'], 'precondition_failed'))
            # Not the PDF alone at the end of the intake process; the line with the button counts it.
            result = self.end_of_intake()
        self.assertEqual((result['staged'], result['remaining'], self.filed()), (0, 0, []))
        self.assertEqual((decisions.pending_count(self.db, by_hand=False), decisions.pending_count(self.db)), (0, 1))
        self.assertEqual(self.end_of_intake()['staged'], 0)
        # HR attaches the scan on the page of the document: only the scan goes out.
        state = self.state(pdf)
        returns.attach_evidence(self.db, state['id'], path=Path(self.item(scan)['stored_path']),
                                filename=SCAN_NAME, directory=self.root / 'evidence', revision=state['revision'],
                                token=state['token'], import_id=scan)
        self.assertEqual(self.end_of_intake()['staged'], 1)
        self.assertEqual((len(self.filed()), self.handed(pdf)), (1, ['scan']))

    def test_pdf_held_for_its_scan_goes_out_with_the_button_or_once_the_scan_is_put_aside(self):
        from webapp.services.hr_workflow import advance_pdf
        decisions.set_mode(self.db, 'propose')
        first, first_scan = self.stage('review'), self.scan()
        with patch('webapp.services.return_review.attach_evidence', side_effect=ValueError('Original fehlt')):
            decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(self.end_of_intake()['staged'], 0)
        with self.db:
            advance_pdf(self.db, first_scan, dismissed=1, reason='Scan unbrauchbar')
        self.assertEqual(self.end_of_intake()['staged'], 1)
        self.assertEqual(self.handed(first), ['document'])

    def test_button_files_the_pdf_held_for_its_scan(self):
        decisions.set_mode(self.db, 'propose')
        pdf, scan = self.stage('review'), self.scan()
        with patch('webapp.services.return_review.attach_evidence', side_effect=ValueError('Original fehlt')):
            decisions.apply_all_accepted(self.db, handoff_dir=self.outbox, backup=lambda db: 'Sicherung')
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(decisions.file_pending(self.db, self.outbox, by_hand=True)['staged'], 1)
        self.assertEqual((self.handed(pdf), self.item(scan)['status']), (['document'], 'pending'))
