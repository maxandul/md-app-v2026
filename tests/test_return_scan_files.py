"""PDF and scan of one document as two separate handoffs; «Scan erforderlich» instead of a signature check.

Invented data only (synthetic SAP sample and generated PDFs). A document is
filed at the end of the intake process (``return_decisions.file_pending``):
the PDF while there is no scan, else the scan, each file at most once.
"""
from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.e2_pdf_factory import form_pdf
from tests.test_return_filing import FilingFixture, UNFILED_ONE
from tests.test_return_rule_pages import OTHER, PAGE
from tests.test_word_pdf_imports import sample_pdf
from webapp.services import intake_views
from webapp.services import reminders
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_review as returns

SCAN_SECTION = 'Hier fehlt nur der unterschriebene Scan'
LATE = dict(pn='111114', manager='111118')


class ScanFixture(FilingFixture):
    def setUp(self):
        FilingFixture.setUp(self)
        decisions.set_mode(self.db, 'apply')

    def document(self, import_id):
        return self.item(import_id)['official_document_id']

    def state(self, import_id):
        return returns.view(self.db, self.document(import_id))

    def attach(self, import_id, marker='scan'):
        """Assign a scan by hand on the page of the document (the only HR step)."""
        state = self.state(import_id)
        path = sample_pdf(self.root / (marker + '.pdf'), marker=marker)
        returns.attach_evidence(self.db, state['id'], path=path, filename=path.name, directory=self.root / 'evidence',
                                revision=state['revision'], token=state['token'])

    def end_of_intake(self):
        return decisions.file_pending(self.db, self.outbox)

    def obligation(self, import_id):
        state = self.state(import_id)
        return self.db.execute('''SELECT o.* FROM document_obligations o JOIN dialog_events e ON e.id=o.dialog_event_id
            WHERE e.legacy_case_id=? AND o.document_kind=?''', (state['case_id'], state['document_kind'])).fetchone()

    def reminder(self, import_id):
        """Reminder of the overdue parts of the cycle once the deadline is long over."""
        state = self.state(import_id)
        with self.db:
            self.db.execute('UPDATE document_obligations SET due_date=? WHERE id=?',
                            ('2026-01-31', self.obligation(import_id)['id']))
        candidates = reminders.reminder_candidates(self.db, cycle_id=state['cycle_id'], today=date(2030, 1, 1))
        return ' '.join(c['body_html'] for c in candidates)


class NegativeRatingTest(ScanFixture, unittest.TestCase):
    def test_pdf_only_is_filed_marked_and_reminded_after_the_deadline(self):
        item = self.stage('review', rating='Ungenügend')
        self.assertEqual(self.codes(item), ['pending'])
        result = self.end_of_intake()
        self.assertEqual((result['staged'], result['scan_required']), (1, 1))
        self.assertEqual(len(self.filed()), 1)
        self.assertNotIn('_HANDSCAN', self.filed()[0])
        state = self.state(item)
        self.assertEqual((state['mark'], state['due_file'], state['complete']), ('Scan erforderlich', '', False))
        self.assertEqual(self.obligation(item)['status'], 'scan_pending')
        self.assertIn(SCAN_SECTION, self.reminder(item))
        # Nothing more to file until a scan arrives.
        self.assertEqual(self.end_of_intake()['staged'], 0)

    def test_scan_attached_later_is_filed_in_addition_without_further_hr_step(self):
        item = self.stage('review', rating='Ungenügend')
        self.end_of_intake()
        pdf = self.filed()
        self.attach(item)
        self.assertEqual(decisions.pending_count(self.db, by_hand=False), 1)
        result = self.end_of_intake()
        self.assertEqual((result['staged'], result['scan_required']), (1, 0))
        files = self.filed()
        self.assertEqual(len(files), 2)
        self.assertEqual([name for name in files if '_HANDSCAN' in name], [name for name in files if name not in pdf])
        state = self.state(item)
        self.assertEqual((state['mark'], state['due_file'], state['complete'], state['external_open']),
                         ('', '', True, False))
        self.assertEqual(sorted(state['handoffs']), ['document', 'scan'])
        self.assertEqual(self.obligation(item)['status'], 'complete')
        self.assertNotIn(SCAN_SECTION, self.reminder(item))
        # Each file once.
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(self.filed()), 2)
        self.assertEqual(self.count('hr_return_handoffs'), 2)

    def test_scan_filed_before_the_handoff_rows_existed_is_never_replaced_by_another(self):
        item = self.stage('review', rating='Ungenügend')
        self.end_of_intake()
        self.attach(item)
        state = self.state(item)
        # Old data: the scan went to the robot as a document of its own (before migration 005).
        other = self.state(self.stage('outlook', kind='outlook'))['id']
        with self.db:
            self.db.execute("UPDATE official_documents SET handoff_status='staged' WHERE id=?", (other,))
            self.db.execute('UPDATE hr_return_evidence SET legacy_document_id=? WHERE id=?',
                            (other, state['evidence_id']))
        state = self.state(item)
        self.assertEqual((state['scan_staged'], state['due_file'], state['handoffs'].get('scan')), (True, '', None))
        files = self.filed()
        with self.assertRaisesRegex(ValueError, 'bereits ein Scan'):
            self.attach(item, marker='another')
        self.assertEqual(self.state(item)['evidence_id'], state['evidence_id'])
        self.end_of_intake()
        self.assertEqual(self.filed(), files)

    def test_scan_as_data_source_is_filed_alone_without_note(self):
        from tests.test_return_review import ReturnReviewTest
        self.case_id = self.db.execute("SELECT case_id FROM dialog_cases WHERE employee_pn='111113'").fetchone()[0]
        doc, _ = ReturnReviewTest.imported(self, rating='E', source_role='scan')
        state = returns.view(self.db, doc)
        self.assertEqual((state['mark'], state['due_file']), ('', 'scan'))
        state = returns.handoff(self.db, doc, directory=self.outbox, revision=state['revision'], token=state['token'])
        self.assertTrue(state['complete'])
        self.assertEqual(list(state['handoffs']), ['scan'])
        self.assertEqual(len(self.filed()), 1)
        self.assertIn('_HANDSCAN', self.filed()[0])

    def test_rating_changed_after_filing_marks_without_external_clarification(self):
        outlook = self.stage('outlook', kind='outlook')
        self.end_of_intake()
        self.assertTrue(self.state(outlook)['complete'])
        self.stage('review', rating='Genügend')
        self.end_of_intake()
        state = self.state(outlook)
        self.assertEqual((state['mark'], state['external_open'], state['complete'], state['due_file']),
                         ('Scan erforderlich', False, False, ''))
        self.assertEqual(len(self.filed()), 2)
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(self.filed()), 2)


class PositiveRatingTest(ScanFixture, unittest.TestCase):
    def test_scan_after_the_pdf_is_filed_in_addition_without_external_clarification(self):
        item = self.stage('review')
        self.end_of_intake()
        self.assertTrue(self.state(item)['complete'])
        self.attach(item)
        state = self.state(item)
        self.assertEqual((state['due_file'], state['external_open'], state['complete']), ('scan', False, False))
        self.end_of_intake()
        state = self.state(item)
        self.assertTrue(state['complete'])
        self.assertEqual(len(self.filed()), 2)
        self.assertFalse(self.db.execute("SELECT 1 FROM hr_return_reviews WHERE external_followup<>''").fetchone())

    def test_scan_as_data_source_never_files_a_pdf(self):
        from tests.test_return_review import ReturnReviewTest
        self.case_id = self.db.execute("SELECT case_id FROM dialog_cases WHERE employee_pn='111113'").fetchone()[0]
        doc, _ = ReturnReviewTest.imported(self, rating='B', source_role='scan')
        state = returns.view(self.db, doc)
        returns.handoff(self.db, doc, directory=self.outbox, revision=state['revision'], token=state['token'])
        state = returns.view(self.db, doc)
        self.assertEqual((state['due_file'], state['complete'], list(state['handoffs'])), ('', True, ['scan']))
        self.assertEqual(returns.handoff(self.db, doc, directory=self.outbox, revision=state['revision'],
                                         token=state['token'])['handoffs'], state['handoffs'])
        self.assertEqual(len(self.filed()), 1)
        self.assertIn('_HANDSCAN', self.filed()[0])


class UnclearFileTest(ScanFixture, unittest.TestCase):
    def test_unclear_pdf_is_never_repeated_and_the_scan_is_independent(self):
        item = self.stage('review', rating='Genügend')
        with patch('webapp.services.dossier_files.publish_copy', side_effect=OSError('Laufwerk weg')):
            self.assertEqual(self.end_of_intake()['handoff_failed'], 1)
        self.assertEqual(self.state(item)['handoffs']['document']['status'], 'uncertain')
        self.attach(item)
        result = self.end_of_intake()
        self.assertEqual(result['staged'], 1)
        state = self.state(item)
        self.assertEqual((state['handoffs']['document']['status'], state['handoffs']['scan']['status']),
                         ('uncertain', 'staged'))
        self.assertTrue(state['handoff_unclear'])
        self.assertFalse(state['complete'])
        # The outcome still names the failure while the PDF is unclear.
        self.assertEqual(self.codes(item), ['handoff_failed'])
        self.assertEqual(self.filed(), [name for name in self.filed() if '_HANDSCAN' in name])
        returns.clarify_failed_handoff(self.db, state['id'], revision=state['revision'], token=state['token'],
                                       reason='Ablage geprüft: PDF nicht übergeben', not_delivered=True,
                                       file_role='document')
        state = self.state(item)
        # With a scan present the PDF is never due again.
        self.assertEqual((state['handoffs']['document']['status'], state['due_file'], state['complete']),
                         ('failed', '', True))
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(self.filed()), 1)

    def test_unclear_scan_leaves_the_filed_pdf_and_is_clarified_alone(self):
        item = self.stage('review', rating='Genügend')
        self.end_of_intake()
        self.attach(item)
        with patch('webapp.services.dossier_files.publish_copy', side_effect=OSError('Laufwerk weg')):
            self.assertEqual(self.end_of_intake()['handoff_failed'], 1)
        state = self.state(item)
        self.assertEqual((state['handoffs']['document']['status'], state['handoffs']['scan']['status']),
                         ('staged', 'uncertain'))
        self.assertEqual(self.end_of_intake()['staged'], 0)
        with self.assertRaisesRegex(ValueError, 'unklaren Ausgang'):
            returns.handoff(self.db, state['id'], directory=self.outbox, revision=state['revision'],
                            token=state['token'])
        with self.assertRaisesRegex(ValueError, 'Keine unklare'):
            returns.clarify_failed_handoff(self.db, state['id'], revision=state['revision'], token=state['token'],
                                           reason='', not_delivered=True, file_role='document')
        returns.clarify_failed_handoff(self.db, state['id'], revision=state['revision'], token=state['token'],
                                       reason='Scan nicht übergeben', not_delivered=True)
        state = self.state(item)
        self.assertEqual(state['due_file'], 'scan')
        # Not repeated by the end of an intake; the button on the page files it again.
        self.assertEqual(self.end_of_intake()['staged'], 0)
        state = returns.handoff(self.db, state['id'], directory=self.outbox, revision=state['revision'],
                                token=state['token'])
        self.assertTrue(state['complete'])
        self.assertEqual(len(self.filed()), 2)


class FailingFileTest(ScanFixture, unittest.TestCase):
    def test_file_that_keeps_failing_never_keeps_the_page_or_a_run_going(self):
        item, other = self.stage('review'), self.stage('other', **OTHER)
        self.end_of_intake()
        self.attach(item)
        Path(self.state(item)['evidence']['stored_path']).unlink()
        # The scan stays due (nothing was copied, nothing is unclear), but its original is gone.
        first = self.end_of_intake()
        self.assertEqual((first['staged'], first['handoff_failed'], first['remaining']), (0, 1, 1))
        html = self.post('/ruecklaeufe/regeln/ablegen').get_data(as_text=True)
        self.assertIn('Ablage beendet.', html)
        self.assertIn('1 Bereitstellung fehlgeschlagen', html)
        self.assertNotIn('Weiter ablegen', html)
        self.assertNotIn('data-auto-continue', html)
        self.assertIn(UNFILED_ONE, html)
        # A run that has nothing else to do ends instead of trying the same file for ever.
        from webapp.services import return_runs as runs
        run_id = runs.start(self.db, user_id=None)
        for _ in range(5):
            if not runs.active(self.db):
                break
            runs.step(self.db, run_id, handoff_dir=self.outbox)
        self.assertIsNone(runs.active(self.db))
        self.assertEqual(runs.get(self.db, run_id)['stop_code'], 'no_progress')
        self.assertEqual((len(self.filed()), self.state(other)['complete']), (2, True))


class StageOffTest(ScanFixture, unittest.TestCase):
    def test_line_and_button_stay_visible_when_switched_off(self):
        item = self.stage('review')
        self.assertEqual(self.codes(item), ['pending'])
        decisions.set_mode(self.db, 'off')
        html = self.page()
        self.assertIn('1 übernommenes Dokument ist noch nicht im Personaldossier-Ausgang.', html)
        self.assertIn('action="/ruecklaeufe/regeln/ablegen"', html)
        self.assertNotIn('Ergebnis der Auswertung', html)
        html = self.post('/ruecklaeufe/regeln/ablegen').get_data(as_text=True)
        self.assertIn('Ablage beendet. 1 im Personaldossier-Ausgang bereitgestellt.', html)
        self.assertNotIn('Jetzt ablegen', html)
        self.assertNotIn('noch nicht im Personaldossier-Ausgang', html)
        self.assertEqual((self.codes(item), len(self.filed())), (['staged'], 1))

    def test_switched_off_without_anything_pending_shows_nothing(self):
        decisions.set_mode(self.db, 'off')
        html = self.page()
        self.assertNotIn('Jetzt ablegen', html)
        self.assertNotIn('Personaldossier-Ausgang', html)


class MigrationTest(ScanFixture, unittest.TestCase):
    """State before migration 019 (one handoff per document, signature check) and after it."""

    OLD_HANDOFFS = """CREATE TABLE old_handoffs (
        document_id INTEGER PRIMARY KEY REFERENCES official_documents(id),
        evidence_id INTEGER REFERENCES hr_return_evidence(id), source_sha256 TEXT NOT NULL,
        destination TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('processing','failed','uncertain','staged')),
        error_message TEXT NOT NULL DEFAULT '', started_at TEXT NOT NULL, completed_at TEXT NOT NULL DEFAULT '')"""

    def rewind(self):
        """Bring the tables to the form of migration 018; the rows stay as the old code left them."""
        root = Path(__file__).resolve().parents[1] / 'webapp' / 'migrations'
        old_view = (root / '010_return_waivers.sql').read_text(encoding='utf-8').split(';')[1]
        with self.db:
            self.db.execute('DROP VIEW hr_return_status')
            self.db.execute(self.OLD_HANDOFFS)
            self.db.execute("""INSERT INTO old_handoffs SELECT document_id,evidence_id,source_sha256,destination,status,
                error_message,started_at,completed_at FROM hr_return_handoffs""")
            self.db.execute('DROP TABLE hr_return_handoffs')
            self.db.execute('ALTER TABLE old_handoffs RENAME TO hr_return_handoffs')
            self.db.execute('DROP TABLE hr_return_filing_backlog')
            self.db.execute(old_view)
            self.db.execute("DELETE FROM schema_migrations WHERE version='019_return_file_handoffs'")

    def test_rows_of_the_old_handoff_are_kept_and_the_backlog_can_wait_for_the_button(self):
        from webapp.migrations import migrate
        held = self.stage('review', rating='Ungenügend')                 # D/E, held back for the signature check
        staged = self.stage('other', **OTHER)                            # C, PDF handed over
        unclear = self.stage('outlook', kind='outlook')                  # same case as «held», handoff unclear
        scanned = self.stage('late', rating='Genügend', **LATE)          # D, scan evidence handed over
        with self.db:
            self.db.execute("UPDATE hr_return_rule_outcomes SET handoff_code='signature_required' WHERE import_id IN (?,?)",
                            (held, scanned))
        self.attach(scanned)
        for import_id in (staged, scanned):
            state = self.state(import_id)
            returns.handoff(self.db, state['id'], directory=self.outbox, revision=state['revision'],
                            token=state['token'])
        with patch('webapp.services.dossier_files.publish_copy', side_effect=OSError('Laufwerk weg')):
            state = self.state(unclear)
            with self.assertRaises(OSError):
                returns.handoff(self.db, state['id'], directory=self.outbox, revision=state['revision'],
                                token=state['token'])
        with self.db:
            self.db.execute("UPDATE hr_return_rule_outcomes SET handoff_code='staged' WHERE import_id IN (?,?)",
                            (staged, scanned))
            self.db.execute("UPDATE hr_return_rule_outcomes SET handoff_code='handoff_failed' WHERE import_id=?",
                            (unclear,))
            for import_id, value in ((held, 'requested'), (staged, 'missing_scan'), (unclear, 'pending'),
                                     (scanned, 'confirmed')):
                self.db.execute('UPDATE hr_return_reviews SET signature_status=? WHERE document_id=?',
                                (value, self.document(import_id)))
        self.rewind()
        before = {row['document_id']: dict(row) for row in self.db.execute('SELECT * FROM hr_return_handoffs')}
        self.assertIsNotNone(before[self.document(scanned)]['evidence_id'])
        old = {row['document_id']: dict(row) for row in self.db.execute('SELECT * FROM hr_return_status')}
        self.assertFalse(old[self.document(held)]['signature_ready'])
        files = self.filed()
        self.assertEqual(len(files), 2)

        migrate(self.db)
        roles = {(row['document_id'], row['file_role']): dict(row) for row in self.db.execute('SELECT * FROM hr_return_handoffs')}
        self.assertEqual(sorted(roles), sorted([(self.document(staged), 'document'), (self.document(unclear), 'document'),
                                                (self.document(scanned), 'scan')]))
        for (document_id, _role), row in roles.items():
            self.assertEqual({k: v for k, v in row.items() if k != 'file_role'}, before[document_id])
        self.assertEqual([r[0] for r in self.db.execute('SELECT document_id FROM hr_return_filing_backlog')],
                         [self.document(held)])

        def status():
            return {row['document_id']: dict(row) for row in self.db.execute('SELECT * FROM hr_return_status')}

        now = status()
        self.assertEqual((now[self.document(held)]['due_file'], now[self.document(held)]['scan_missing']), ('document', 1))
        self.assertEqual((now[self.document(staged)]['complete'], now[self.document(staged)]['due_file']), (1, ''))
        self.assertEqual((now[self.document(scanned)]['complete'], now[self.document(scanned)]['due_file']), (1, ''))
        self.assertEqual((now[self.document(unclear)]['handoff_unclear'], now[self.document(unclear)]['due_file'],
                          now[self.document(unclear)]['scan_missing']), (1, '', 1))
        # The old signature status is not read any more: every value gives the same status.
        for value in ('missing_scan', 'pending', 'missing', 'requested', 'confirmed', 'legacy_confirmed'):
            with self.db:
                self.db.execute('UPDATE hr_return_reviews SET signature_status=?', (value,))
            self.assertEqual(status(), now)
        # Switched off: not filed at the end of an intake process, but counted in the line of the list.
        with patch.object(decisions, 'FILE_BACKLOG_AUTOMATICALLY', False):
            self.assertEqual(decisions.pending_count(self.db, by_hand=False), 0)
            self.assertEqual(decisions.file_pending(self.db, self.outbox)['staged'], 0)
            self.assertEqual(self.filed(), files)
            self.assertEqual(decisions.pending_count(self.db), 1)
            self.assertEqual(self.codes(held), ['signature_required'])
            self.assertIn('früher wegen D oder E zurückgehalten', decisions.HANDOFF_CODES[self.codes(held)[0]])
            html = self.page()
            self.assertIn('1 übernommenes Dokument ist noch nicht im Personaldossier-Ausgang.', html)
            html = self.post('/ruecklaeufe/regeln/ablegen').get_data(as_text=True)
            self.assertIn('Ablage beendet. 1 im Personaldossier-Ausgang bereitgestellt. '
                          'Davon trägt 1 den Vermerk «Scan erforderlich».', html)
            self.assertEqual(self.codes(held), ['staged'])
            self.assertEqual(len(self.filed()), 3)
            self.assertNotIn('_HANDSCAN', sorted(set(self.filed()) - set(files))[0])
            # Nothing twice, the unclear handoff is not repeated.
            self.assertEqual(decisions.pending_count(self.db), 0)
            self.assertIn('Es gab nichts abzulegen.', self.post('/ruecklaeufe/regeln/ablegen').get_data(as_text=True))
            self.assertEqual(len(self.filed()), 3)
            self.assertEqual(self.state(unclear)['handoffs']['document']['status'], 'uncertain')

    def test_backlog_is_filed_at_the_end_of_the_next_intake_process(self):
        held = self.stage('review', rating='Ungenügend')
        with self.db:
            self.db.execute("UPDATE hr_return_rule_outcomes SET handoff_code='signature_required' WHERE import_id=?",
                            (held,))
        self.rewind()
        from webapp.migrations import migrate
        migrate(self.db)
        with patch.object(decisions, 'FILE_BACKLOG_AUTOMATICALLY', False):
            self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertTrue(decisions.FILE_BACKLOG_AUTOMATICALLY)
        result = self.end_of_intake()
        self.assertEqual((result['staged'], result['scan_required']), (1, 1))
        self.assertEqual(self.codes(held), ['staged'])
        self.assertNotIn('_HANDSCAN', self.filed()[0])
        # Once: nothing more at the next one.
        self.assertEqual(self.end_of_intake()['staged'], 0)
        self.assertEqual(len(self.filed()), 1)


class PagesTest(ScanFixture, unittest.TestCase):
    def test_counters_show_scan_required_instead_of_a_signature_check(self):
        item = self.stage('review', rating='Ungenügend')
        self.end_of_intake()
        state = self.state(item)
        cycle = state['cycle_id']
        pages = {
            'cockpit': ('/?view=cycles&cycle_id=%d' % cycle, 'Scan erforderlich'),
            'cycle': ('/cycles/%d' % cycle, '1 × Scan erforderlich'),
            'year_end': ('/arbeit/jahresabschluss/%d' % cycle, '1 × Scan erforderlich'),
            'analytics': ('/auswertungen?cycle_id=%d' % cycle, 'Scan erforderlich: 1'),
            'detail': ('/arbeit/ruecklaeufe/%d' % state['id'], 'Scan erforderlich'),
            'work': ('/arbeit?kind=R%C3%BCcklauf&state=waiting', 'Scan erforderlich'),
        }
        for name, (url, text) in pages.items():
            with self.subTest(page=name):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn(text, response.get_data(as_text=True))
                self.assertNotIn('Unterschriftenprüfung', response.get_data(as_text=True))

    def test_document_that_only_waits_for_the_scan_is_no_open_work_in_the_intake_tab(self):
        item = self.stage('review', rating='Ungenügend')
        self.end_of_intake()
        document = self.state(item)['id']
        self.assertEqual(self.state(item)['due_file'], '')
        self.assertEqual(intake_views.counts(self.db)['returns'], 0)
        self.assertEqual(intake_views.returns(self.db)['rows'], [])
        self.assertEqual([row['id'] for row in intake_views.returns(self.db, state='waiting')['rows']], [document])
        self.assertEqual([row['id'] for row in intake_views.returns(self.db, state='all')['rows']], [document])
        page = self.client.get('/ruecklaeufe?tab=returns&state=waiting').get_data(as_text=True)
        self.assertIn('/arbeit/ruecklaeufe/%d' % document, page)
        self.assertNotIn('/arbeit/ruecklaeufe/%d' % document,
                         self.client.get('/ruecklaeufe?tab=returns').get_data(as_text=True))


class TextTest(unittest.TestCase):
    def test_run_summary_names_the_documents_with_the_note_only_when_there_are_some(self):
        run = {'counts': {'applied': 3}, 'applied': 3, 'handoffs': {'staged': 3, 'scan_required': 2},
               'stop_code': '', 'backup': ''}
        self.assertEqual(overview.run_result(run)['lines'],
                         ['3 übernommen.', '3 im Personaldossier-Ausgang bereitgestellt.',
                          'Davon tragen 2 den Vermerk «Scan erforderlich».'])
        run['handoffs'] = {'staged': 3}
        self.assertNotIn('Vermerk', ' '.join(overview.run_result(run)['lines']))

    def test_new_texts_have_no_sharp_s(self):
        texts = [returns.SCAN_REQUIRED, *returns.FILE_LABELS.values(), *returns.ACTION_LABELS.values(),
                 decisions.HANDOFF_CODES['signature_required'], *overview.scan_required_text(1),
                 *overview.scan_required_text(3)]
        root = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('migrations/019_return_file_handoffs.sql', 'templates/returns/detail.html',
                     'services/return_review.py', 'return_routes.py', 'services/help_content.py',
                     'templates/word_pdf_review.html', 'templates/intake/index.html', 'templates/dashboard.html',
                     'templates/cycle.html', 'templates/analytics.html', 'templates/year_end/overview.html'):
            texts.append((root / name).read_text(encoding='utf-8'))
        self.assertFalse([text[:80] for text in texts if 'ß' in text])


if __name__ == '__main__':
    unittest.main()
