"""Filing in the dossier outbox at the end of an intake process, not per file.

Invented data only (synthetic SAP sample and generated PDFs). The takeover
leaves a document «pending»; ``return_decisions.file_pending`` files it once
the upload, the inbox scan or the run of the list is complete.
"""
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.e2_pdf_factory import form_pdf
from tests.test_return_clarifications import ClarifyFixture
from tests.test_return_rule_pages import OTHER, PAGE, PageFixture
from webapp.adapters.outlook import InboundAttachment, InboundMessage
from webapp.services import dossier_files
from webapp.services import mail_intake
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_runs as runs

UNFILED_ONE = '1 übernommenes Dokument ist noch nicht im Personaldossier-Ausgang.'


class FilingHelpers:
    @property
    def outbox(self):
        return Path(self.app.config['DOSSIER_HANDOFF_ROOT'])

    def filed(self):
        return sorted(path.name for path in self.outbox.glob('*.pdf'))

    def codes(self, *ids):
        return [self.record(i)['handoff_code'] for i in ids]

    def imported(self):
        return self.db.execute("SELECT COUNT(*) FROM word_pdf_imports WHERE status='imported'").fetchone()[0]

    def watch_copies(self):
        """Patch of ``publish_copy`` noting how many intakes were taken over at each copy."""
        real = dossier_files.publish_copy
        seen = []

        def copy(source, destination):
            seen.append(self.imported())
            return real(source, destination)

        return patch('webapp.services.dossier_files.publish_copy', side_effect=copy), seen


class FilingFixture(FilingHelpers, PageFixture):
    def setUp(self):
        PageFixture.setUp(self)
        self.use_ocr(None)

    def pdfs(self):
        return [form_pdf(self.root / 'review.pdf'), form_pdf(self.root / 'outlook.pdf', kind='outlook'),
                form_pdf(self.root / 'other.pdf', **OTHER)]

    def upload(self, *paths):
        files = [(io.BytesIO(path.read_bytes()), path.name) for path in paths]
        return self.client.post('/word-pdf-imports', data={'csrf_token': self.csrf, 'word_pdf_files': files},
                                follow_redirects=True)

    def interrupted_run(self):
        """A run of the list that took one intake over, then the window was closed."""
        decisions.set_mode(self.db, 'propose')
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = 1
        ids = self.accepted_three()
        self.post('/ruecklaeufe/regeln/uebernehmen')
        run = runs.active(self.db)
        stale = (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec='seconds')
        with self.db:
            self.db.execute('UPDATE hr_return_rule_runs SET updated_at=? WHERE id=?', (stale, run['id']))
        self.assertEqual(self.status(*ids), ['imported', 'pending', 'pending'])
        self.assertEqual(self.codes(ids[0]), ['pending'])
        self.assertEqual(self.filed(), [])
        return ids


class UploadTest(FilingFixture, unittest.TestCase):
    def test_upload_of_three_files_files_them_after_the_third_takeover(self):
        decisions.set_mode(self.db, 'apply')
        watch, seen = self.watch_copies()
        with watch:
            response = self.upload(*self.pdfs())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.imported(), 3)
        # Every copy comes after the last takeover of the request.
        self.assertEqual(seen, [3, 3, 3])
        self.assertEqual(len(self.filed()), 3)
        ids = [row[0] for row in self.db.execute('SELECT id FROM word_pdf_imports ORDER BY id')]
        self.assertEqual(self.codes(*ids), ['staged'] * 3)
        self.assertEqual(decisions.pending_count(self.db), 0)

    def test_mode_off_files_nothing_and_takes_nothing_over(self):
        watch, seen = self.watch_copies()
        with watch:
            self.upload(*self.pdfs())
        self.assertEqual((seen, self.imported(), self.filed()), ([], 0, []))
        self.assertEqual(self.count('hr_return_rule_outcomes'), 0)


class RunTest(FilingFixture, unittest.TestCase):
    def test_run_in_several_steps_files_after_the_last_takeover(self):
        decisions.set_mode(self.db, 'propose')
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = 1
        ids = self.accepted_three()
        watch, seen = self.watch_copies()
        with watch:
            self.post('/ruecklaeufe/regeln/uebernehmen')
            run_id = runs.active(self.db)['id']
            self.assertEqual((self.filed(), self.codes(ids[0])), ([], ['pending']))
            self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id)
            self.assertEqual((self.filed(), self.codes(*ids[:2])), ([], ['pending'] * 2))
            # The page shows no line for the documents of a run going on.
            self.assertNotIn('Jetzt ablegen', self.page())
            html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
        self.assertEqual(seen, [3, 3, 3])
        self.assertEqual(len(self.filed()), 3)
        self.assertEqual(self.codes(*ids), ['staged'] * 3)
        self.assertIn('Übernahme beendet.', html)
        self.assertIn('3 übernommen.', html)
        self.assertIn('3 im Personaldossier-Ausgang bereitgestellt.', html)
        self.assertNotIn('Jetzt ablegen', html)
        run = runs.get(self.db, run_id)
        self.assertEqual((run['phase'], run['stop_code'], run['handoffs']), ('done', '', {'staged': 3}))

    def test_run_that_stops_early_files_what_it_took_over_before(self):
        decisions.set_mode(self.db, 'propose')
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = 1
        ids = self.accepted_three()
        self.post('/ruecklaeufe/regeln/uebernehmen')
        run_id = runs.active(self.db)['id']
        self.assertEqual((self.filed(), self.codes(ids[0])), ([], ['pending']))
        # Switched off between two steps: nothing more is taken over, but the first document is filed.
        decisions.set_mode(self.db, 'off')
        self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id)
        run = runs.get(self.db, run_id)
        self.assertEqual((run['phase'], run['stop_code'], run['handoffs']), ('done', 'switched_off', {'staged': 1}))
        self.assertEqual((self.status(*ids), self.codes(ids[0])), (['imported', 'pending', 'pending'], ['staged']))
        self.assertEqual((len(self.filed()), decisions.pending_count(self.db)), (1, 0))

    def test_filing_of_a_run_goes_on_in_further_steps(self):
        decisions.set_mode(self.db, 'propose')
        ids = self.accepted_three()
        # No time left after the takeover: the filing follows in the next steps, one each.
        self.app.config['RETURN_RULES_TIME_BUDGET'] = 0
        self.post('/ruecklaeufe/regeln/uebernehmen')
        run_id = runs.active(self.db)['id']
        steps = 0
        while runs.active(self.db) and steps < 10:
            html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
            steps += 1
            if runs.active(self.db) and self.imported() == 3 and decisions.pending_count(self.db):
                self.assertIn('Die übernommenen Dokumente werden im Personaldossier-Ausgang abgelegt', html)
                self.assertIn('data-auto-continue', html)
        self.assertIsNone(runs.active(self.db))
        self.assertGreater(steps, 2)
        self.assertEqual(self.codes(*ids), ['staged'] * 3)
        self.assertEqual(runs.get(self.db, run_id)['handoffs'], {'staged': 3})



class ClarifiedRunTest(FilingHelpers, ClarifyFixture, unittest.TestCase):
    def test_clarified_takeover_files_at_the_end_of_its_run(self):
        item = self.stage('request', rating='Unbekannt', pn='111115', manager='111117')
        self.clarify(item, 'answer', 'B')
        watch, seen = self.watch_copies()
        with watch:
            html = self.take_over()
        self.assertEqual(seen, [1])
        self.assertEqual(self.codes(item), ['staged'])
        self.assertIn('1 im Personaldossier-Ausgang bereitgestellt.', html)


class InterruptedTest(FilingFixture, unittest.TestCase):
    def test_the_list_shows_the_documents_left_and_files_them_with_one_button(self):
        ids = self.interrupted_run()
        html = self.page()
        self.assertIn(UNFILED_ONE, html)
        self.assertEqual(html.count('Jetzt ablegen'), 1)
        self.assertIn('action="/ruecklaeufe/regeln/ablegen"', html)
        # The button needs the page token like the others.
        self.assertEqual(self.client.post('/ruecklaeufe/regeln/ablegen').status_code, 400)
        html = self.post('/ruecklaeufe/regeln/ablegen').get_data(as_text=True)
        self.assertIn('Ablage beendet. 1 im Personaldossier-Ausgang bereitgestellt.', html)
        self.assertNotIn('Jetzt ablegen', html)
        self.assertEqual((self.codes(ids[0]), len(self.filed())), (['staged'], 1))
        # Nothing twice.
        html = self.post('/ruecklaeufe/regeln/ablegen').get_data(as_text=True)
        self.assertIn('Es gab nichts abzulegen.', html)
        self.assertEqual(len(self.filed()), 1)

    def test_the_button_goes_on_in_steps(self):
        decisions.set_mode(self.db, 'apply')
        with patch.object(decisions, 'file_pending', return_value={'staged': 0, 'scan_required': 0,
                                                                   'handoff_failed': 0, 'remaining': 3,
                                                                   'interrupted': False, 'technical': False}):
            self.upload(*self.pdfs())
        self.assertEqual(decisions.pending_count(self.db), 3)
        self.app.config['RETURN_RULES_TIME_BUDGET'] = 0
        response = self.client.post('/ruecklaeufe/regeln/ablegen', data={'csrf_token': self.csrf})
        self.assertIn('weiter=ablegen', response.headers['Location'])
        html = self.page(PAGE + '&weiter=ablegen')
        self.assertIn('Weiter ablegen', html)
        self.assertIn('data-auto-continue', html)
        self.assertIn('2 übernommene Dokumente sind noch nicht im Personaldossier-Ausgang.', html)
        self.post('/ruecklaeufe/regeln/ablegen', **{'continue': '1'})
        html = self.post('/ruecklaeufe/regeln/ablegen', **{'continue': '1'}).get_data(as_text=True)
        self.assertIn('Ablage beendet. 3 im Personaldossier-Ausgang bereitgestellt.', html)
        self.assertEqual(len(self.filed()), 3)

    def test_the_next_upload_files_what_was_left(self):
        ids = self.interrupted_run()
        self.upload(form_pdf(self.root / 'late.pdf', pn='111114', manager='111118'))
        self.assertEqual((self.codes(ids[0]), len(self.filed())), (['staged'], 1))
        self.assertNotIn('Jetzt ablegen', self.page())

    def test_the_next_inbox_scan_files_what_was_left(self):
        ids = self.interrupted_run()
        adapter = SimpleNamespace(read_messages=lambda **_: [], read_errors=[],
                                  move_message=lambda **kw: 'moved', forward_for_processing=Mock(return_value='x'))
        mail_intake.scan_outlook_inbox(self.db, mailbox_name='HR', target_folder='MD', inbox_dir=self.root / 'inbox',
                                       pdf_dir=self.root / 'pdf', handoff_dir=self.outbox, adapter=adapter)
        self.assertEqual((self.codes(ids[0]), len(self.filed())), (['staged'], 1))


class InboxScanTest(FilingFixture, unittest.TestCase):
    def message(self, entry, path):
        return InboundMessage(entry, '<' + entry + '>', 'eva@example.invalid', 'MD Rücklauf',
                              datetime(2026, 12, 6, 12, tzinfo=timezone.utc),
                              (InboundAttachment(1, 'Rueckblick.pdf', path.read_bytes()),), body_text='')

    def test_scan_files_once_at_its_end(self):
        decisions.set_mode(self.db, 'apply')
        review, _outlook, other = self.pdfs()
        adapter = SimpleNamespace(read_messages=lambda **_: [self.message('one', review), self.message('two', other)],
                                  read_errors=[], move_message=lambda **kw: 'moved-' + kw['entry_id'],
                                  forward_for_processing=Mock(return_value='notice'))
        watch, seen = self.watch_copies()
        with watch:
            result = mail_intake.scan_outlook_inbox(
                self.db, mailbox_name='HR', target_folder='MD', inbox_dir=self.root / 'inbox',
                pdf_dir=self.root / 'pdf', handoff_dir=self.outbox, adapter=adapter)
        self.assertEqual(self.imported(), 2)
        self.assertEqual(seen, [2, 2])
        self.assertEqual(len(self.filed()), 2)
        self.assertFalse([error for error in result['errors'] if 'Personaldossier' in error])


class FilePendingTest(FilingFixture, unittest.TestCase):
    def setUp(self):
        FilingFixture.setUp(self)
        decisions.set_mode(self.db, 'apply')

    def test_unreachable_outbox_before_the_copy_stays_pending_and_is_filed_once_later(self):
        first, second = self.stage('review'), self.stage('other', **OTHER)
        self.assertEqual(self.codes(first, second), ['pending'] * 2)
        blocked = self.root / 'drive'
        blocked.write_text('kein Ordner')
        result = decisions.file_pending(self.db, blocked / 'handoff')
        self.assertEqual((result['interrupted'], result['remaining'], result['staged']), (True, 2, 0))
        self.assertEqual(self.codes(first, second), ['pending'] * 2)
        self.assertEqual(self.count('hr_return_handoffs'), 0)
        blocked.unlink()
        result = decisions.file_pending(self.db, blocked / 'handoff')
        self.assertEqual((result['interrupted'], result['remaining'], result['staged']), (False, 0, 2))
        again = decisions.file_pending(self.db, blocked / 'handoff')
        self.assertEqual((again['staged'], again['remaining']), (0, 0))
        self.assertEqual(len(list((blocked / 'handoff').glob('*.pdf'))), 2)
        self.assertEqual(self.codes(first, second), ['staged'] * 2)

    def test_busy_database_is_tried_again(self):
        import sqlite3
        item = self.stage('review')
        with patch('webapp.services.return_review.handoff', side_effect=sqlite3.OperationalError('locked')):
            self.assertTrue(decisions.file_pending(self.db, self.outbox)['interrupted'])
        self.assertEqual(self.codes(item), ['pending'])
        self.assertEqual(decisions.file_pending(self.db, self.outbox)['staged'], 1)

    def test_busy_outlook_lock_is_tried_again(self):
        # A mail batch in another window holds the shared lock for a moment: nothing fails for good.
        from webapp.services.outlook_lock import package_lock
        first, second = self.stage('review'), self.stage('other', **OTHER)
        with package_lock(Path(self.app.config['DATABASE']).with_suffix('.dispatch')):
            result = decisions.file_pending(self.db, self.outbox)
        self.assertEqual((result['interrupted'], result['technical'], result['remaining'], result['handoff_failed']),
                         (True, False, 2, 0))
        self.assertEqual((self.codes(first, second), self.filed()), (['pending'] * 2, []))
        self.assertEqual(self.count('hr_return_handoffs'), 0)
        self.assertEqual(decisions.file_pending(self.db, self.outbox)['staged'], 2)

    def test_unreadable_original_fails_alone_and_does_not_hold_up_the_others(self):
        from webapp.services import return_review
        first, second = self.stage('review'), self.stage('other', **OTHER)
        broken = self.db.execute('SELECT stored_path FROM official_documents WHERE id=?',
                                 (self.item(first)['official_document_id'],)).fetchone()[0]
        real = return_review.checked_file

        def unreadable(path, sha):
            if str(path) == str(broken):
                raise PermissionError('Zugriff verweigert')
            return real(path, sha)

        with patch('webapp.services.return_review.checked_file', side_effect=unreadable):
            result = decisions.file_pending(self.db, self.outbox)
            self.assertEqual((result['interrupted'], result['handoff_failed'], result['staged'], result['remaining']),
                             (False, 1, 1, 0))
            self.assertEqual(self.codes(first, second), ['handoff_failed', 'staged'])
            # Not tried again by itself: HR clarifies it on the page of the document.
            self.assertEqual(decisions.file_pending(self.db, self.outbox)['handoff_failed'], 0)
        self.assertEqual((len(self.filed()), self.count('hr_return_handoffs')), (1, 1))

    def test_unclear_handoff_is_never_repeated(self):
        item = self.stage('review')
        with patch('webapp.services.dossier_files.publish_copy', side_effect=OSError('Laufwerk weg')):
            result = decisions.file_pending(self.db, self.outbox)
        self.assertEqual((result['handoff_failed'], result['remaining'], result['interrupted']), (1, 0, False))
        self.assertEqual(self.codes(item), ['handoff_failed'])
        state = self.db.execute('SELECT status FROM hr_return_handoffs').fetchone()[0]
        self.assertEqual(state, 'uncertain')
        watch, seen = self.watch_copies()
        with watch:
            self.assertEqual(decisions.file_pending(self.db, self.outbox)['handoff_failed'], 0)
        self.assertEqual((seen, self.filed()), ([], []))

    def test_handoff_left_processing_by_a_crash_is_never_repeated(self):
        item = self.stage('review')
        real = dossier_files.publish_copy

        def crash(source, destination):
            raise KeyboardInterrupt

        with patch('webapp.services.dossier_files.publish_copy', side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):
                decisions.file_pending(self.db, self.outbox)
        self.assertEqual(self.db.execute('SELECT status FROM hr_return_handoffs').fetchone()[0], 'processing')
        self.assertEqual(self.codes(item), ['pending'])
        with patch('webapp.services.dossier_files.publish_copy', side_effect=real) as copy:
            result = decisions.file_pending(self.db, self.outbox)
        copy.assert_not_called()
        self.assertEqual((result['handoff_failed'], self.codes(item)), (1, ['handoff_failed']))

    def test_ratings_d_and_e_are_filed_like_the_others_and_carry_the_note(self):
        item = self.stage('review', rating='Ungenügend')
        self.assertEqual(self.codes(item), ['pending'])
        self.assertEqual(decisions.pending_count(self.db), 1)
        result = decisions.file_pending(self.db, self.outbox)
        self.assertEqual((result['staged'], result['scan_required'], result['remaining']), (1, 1, 0))
        self.assertEqual(self.codes(item), ['staged'])
        self.assertEqual(len(self.filed()), 1)
        self.assertNotIn('_HANDSCAN', self.filed()[0])
        self.assertIn('Davon trägt 1 den Vermerk «Scan erforderlich».', overview.filing_result(result))

    def test_without_outbox_nothing_is_pending(self):
        decisions.set_mode(self.db, 'propose')
        item = self.stage('review')
        result = decisions.apply_accepted(self.db, item, handoff_dir=None)
        self.assertEqual((result.code, result.handoff_code), ('applied', ''))
        self.assertEqual(self.codes(item), [''])
        self.assertEqual(decisions.file_pending(self.db, None)['staged'], 0)
        self.assertEqual(decisions.pending_count(self.db), 0)
        decisions.set_mode(self.db, 'apply')
        path = form_pdf(self.root / 'other.pdf', **OTHER)
        from webapp.services.word_pdf_imports import stage_pdf
        other = stage_pdf(self.db, path, filename='other.pdf', directory=self.root / 'incoming')[0]
        self.assertEqual((self.record(other)['apply_code'], self.codes(other)), ('applied', ['']))
        self.assertEqual(self.filed(), [])

    def test_staged_by_hand_meanwhile_counts_as_staged(self):
        from webapp.services import return_review
        item = self.stage('review')
        document = self.item(item)['official_document_id']
        state = return_review.view(self.db, document)
        return_review.handoff(self.db, document, directory=self.outbox, revision=state['revision'],
                              token=state['token'])
        result = decisions.file_pending(self.db, self.outbox)
        self.assertEqual((result['staged'], self.codes(item), len(self.filed())), (1, ['staged'], 1))

    def test_never_raises(self):
        self.stage('review')
        with patch.object(decisions, 'available', side_effect=RuntimeError('Test')):
            result = decisions.file_pending(self.db, self.outbox)
        self.assertEqual((result['interrupted'], result['technical']), (True, True))

    def test_new_texts_have_no_sharp_s(self):
        texts = [overview.unfiled_text(1), overview.unfiled_text(2), decisions.HANDOFF_CODES['pending'],
                 runs.STOP_CODES['outbox_unreachable'], overview.progress({'id': 1, 'phase': 'apply', 'processed': 3,
                                                                          'total': 3}, 3)['text'],
                 *overview.filing_result({'staged': 2, 'scan_required': 1, 'handoff_failed': 1,
                                          'interrupted': 1, 'technical': 1}), *overview.filing_result({})]
        root = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('routes.py', 'return_rule_routes.py', 'services/mail_intake.py'):
            source = (root / name).read_text(encoding='utf-8')
            texts += [line for line in source.splitlines() if 'Personaldossier-Ausgang' in line or 'ablegen' in line]
        self.assertTrue(texts)
        self.assertFalse([text for text in texts if 'ß' in text])


if __name__ == '__main__':
    unittest.main()
