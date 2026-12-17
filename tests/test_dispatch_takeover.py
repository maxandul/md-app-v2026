"""«Versand» takes over the open regular packages of the earlier dispatch page.

Invented data only; Outlook is a stand-in that records its calls. Packages of the
earlier page are made as that page made them (``dispatch_stages.prepare``) and
their Outlook state is written as its routes left it.
"""
import json

from tests.test_dispatch_runs import MANAGERS, RunFixture
from tests import test_goal_workflow as goal_fixtures
from webapp.services import dispatch_runs as runs
from webapp.services import dispatch_stages as stages


class TakeoverTest(RunFixture):
    def earlier(self, manager='111116', status=None, **manifest):
        """A package of the earlier page for ``manager``; ``status``: its mail, None for none."""
        preview = stages.plan(self.db, self.cycle_id, manager_pns=[manager], template_paths=self.paths)
        _batch, ids = stages.prepare(self.db, self.cycle_id, expected=preview['fingerprint'], manager_pns=[manager],
                                     template_paths=self.paths, output_dir=self.root / 'word_dispatch')
        package = ids[0]
        with self.db:
            if manifest:
                row = self.db.execute('SELECT manifest_json FROM word_dispatch_packages WHERE id=?', (package,)).fetchone()
                self.db.execute('UPDATE word_dispatch_packages SET manifest_json=? WHERE id=?',
                                (json.dumps({**json.loads(row[0]), **manifest}), package))
            if status:
                self.db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,
                    body_html,status,created_at,updated_at) VALUES (?,?,?,'Betreff','<p>Text</p>',?,'2026-12-01','2026-12-01')''',
                                (package, 'hr@example.invalid', MANAGERS[0], status))
        return package

    def status(self, package):
        row = self.db.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?', (package,)).fetchone()
        return row[0] if row else None

    def test_prepared_package_holds_nothing_and_is_discarded_by_the_run(self):
        package = self.earlier()
        html = self.page()
        self.assertIn('Bereit: 3 Führungskräfte, 15 Unterlagen', html)
        self.assertNotIn('bisherigen Versandseite', html)
        self.begin('send')
        # Each manager gets one mail; the earlier package never reaches Outlook.
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS)
        self.assertEqual(len(self.mails.calls), 3)
        self.assertIsNone(self.status(package))
        self.assertTrue(self.db.execute('SELECT discarded_at FROM word_dispatch_packages WHERE id=?',
                                        (package,)).fetchone()[0])
        self.assertEqual(set(self.covered().values()), {'sent_confirmed'})
        audit = json.loads(self.db.execute("SELECT details_json FROM audit_log WHERE action='dispatch_run_started'")
                           .fetchone()[0])
        self.assertEqual(audit['discarded'], 1)
        # The task list no longer counts it as a dispatch to go on with.
        self.assertEqual(self.plan()['messages'], 0)

    def test_prepared_package_is_no_task_to_go_on_with(self):
        from webapp.services import hr_views
        self.earlier()
        rows = hr_views.work(self.db, state='open', kind='Versand', template_paths=self.paths)['rows']
        self.assertFalse([row for row in rows if row['target'] == 'dispatch'])

    def test_draft_of_the_earlier_page_is_confirmed_with_the_others(self):
        package = self.earlier(status='draft_created')
        html = self.page()
        self.assertIn('Entwürfe in Outlook: 1', html)
        self.assertIn('Rufname6 Nachname6 · 5 Unterlagen', html)
        self.assertIn('Bereit: 2 Führungskräfte, 10 Unterlagen', html)
        # Never a second mail to the manager whose draft is open.
        self.begin('send')
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS[1:])
        html = self.post('/entwuerfe', outcome='sent', package_id=str(package)).get_data(as_text=True)
        self.assertIn('1 Entwurf als versendet vermerkt.', html)
        self.assertEqual(self.status(package), 'sent_confirmed')
        self.assertEqual(self.plan()['messages'], 0)
        self.assertNotIn('Entwürfe in Outlook', html)

    def test_discarded_draft_of_the_earlier_page_is_ready_again(self):
        package = self.earlier(status='draft_created')
        self.post('/entwuerfe', outcome='discarded', package_id=str(package))
        self.assertEqual(self.status(package), 'cancelled')
        self.assertIn('Bereit: 3 Führungskräfte, 15 Unterlagen', self.page())

    def test_interrupted_and_failed_mails_are_looked_up_in_outlook(self):
        interrupted = self.earlier('111116', status='processing')
        failed = self.earlier('111117', status='failed')
        html = self.page()
        self.assertIn('In Outlook nachsehen: 2', html)
        self.assertIn(f'name="package_id" value="{interrupted}"', html)
        self.assertIn(f'name="package_id" value="{failed}"', html)
        # Until HR says what happened, neither manager gets anything.
        self.assertIn('Bereit: 1 Führungskraft, 5 Unterlagen', html)
        html = self.post('/klaeren', outcome='sent', package_id=str(interrupted)).get_data(as_text=True)
        self.assertIn('1 als gesendet vermerkt.', html)
        self.assertEqual(self.status(interrupted), 'sent_confirmed')
        html = self.post('/klaeren', outcome='not_sent', package_id=str(failed)).get_data(as_text=True)
        self.assertEqual(self.status(failed), 'cancelled')
        self.assertIn('Bereit: 2 Führungskräfte, 10 Unterlagen', html)
        self.assertNotIn('In Outlook nachsehen', html)
        self.begin('send')
        self.assertEqual(sorted(self.mails.recipients()), MANAGERS[1:])

    def test_probation_requests_and_repeated_deliveries_keep_their_page(self):
        probation = self.earlier('111116', status='draft_created', probation_request={'request_id': 1})
        repeated = self.earlier('111117', status='processing', redelivery={'source_package_id': 1})
        prepared = self.earlier('111118', redelivery={'source_package_id': 1})
        html = self.page()
        self.assertNotIn('Entwürfe in Outlook', html)
        self.assertNotIn('In Outlook nachsehen', html)
        self.assertEqual(runs.prepared_packages(self.db, self.cycle_id), [])
        with self.assertRaisesRegex(ValueError, 'nicht mehr offen'):
            runs.resolve_unclear(self.db, [], 'not_sent', package_ids=[repeated])
        with self.assertRaisesRegex(ValueError, 'keine offenen Entwürfe'):
            runs.settle_drafts(self.db, self.cycle_id, [probation], 'sent')
        self.assertEqual((self.status(probation), self.status(repeated)), ('draft_created', 'processing'))
        self.assertIn('Zurzeit ist nichts bereit zum Versand.', html)
        self.assertFalse(self.db.execute('SELECT discarded_at FROM word_dispatch_packages WHERE id=?',
                                         (prepared,)).fetchone()[0])


class OnePathTest(RunFixture):
    """The manual paths of the earlier dispatch page are gone; no page links to them."""

    REMOVED = ('view=regular', 'word-packages/batch', 'word-mail', '/changes', 'confirm-sent', 'discard-draft',
               'resolve-interrupted', 'discard"', '/word-package"', 'Änderungen seit dieser Ausgabe')

    def test_earlier_routes_are_gone(self):
        package = self.earlier_package()
        cycle = self.cycle_id
        gone = [('post', f'/cycles/{cycle}/managers/111116/word-package'),
                ('get', f'/cycles/{cycle}/managers/111116/word-package'),
                ('post', f'/cycles/{cycle}/word-packages/batch'),
                ('get', '/word-packages/batch/1'),
                ('post', f'/cycles/{cycle}/word-mail-preview'),
                ('post', f'/cycles/{cycle}/word-mail')]
        gone += [(method, f'/word-packages/{package}/{action}')
                 for action in ('changes', 'discard', 'confirm-sent', 'discard-draft', 'resolve-interrupted')
                 for method in ('get', 'post')]
        for method, path in gone:
            with self.subTest(path=path, method=method):
                response = getattr(self.client, method)(path, data={'csrf_token': self.csrf} if method == 'post' else None)
                self.assertEqual(response.status_code, 404)
        # Composing a stage on «Versand» is gone too; the page itself only shows.
        self.assertEqual(self.client.post(self.url, data={'csrf_token': self.csrf}).status_code, 405)
        self.assertEqual(self.mails.calls, [])
        self.assertEqual(self.count('word_mail_deliveries'), 0)
        # The stored package stays downloadable.
        self.assertEqual(self.client.get(f'/word-packages/{package}/download').status_code, 200)

    def test_old_bookmarks_lead_to_dispatch_and_overview_stays(self):
        for query in ('', '?view=regular', f'?cycle_id={self.cycle_id}', f'?view=regular&cycle_id={self.cycle_id}'):
            with self.subTest(query=query):
                response = self.client.get('/versand' + query)
                self.assertEqual(response.status_code, 302)
                self.assertIn('/arbeit/versandetappen', response.location)
        self.assertEqual(self.client.get('/versand?view=overview').status_code, 200)

    def test_regular_package_page_leads_to_dispatch(self):
        package = self.earlier_package()
        for method in ('get', 'post'):
            response = getattr(self.client, method)(f'/versand/pakete/{package}',
                                                    data={'csrf_token': self.csrf, 'action': 'draft', 'checked': 'yes'}
                                                    if method == 'post' else None)
            self.assertEqual(response.status_code, 302)
            self.assertIn('/arbeit/versandetappen', response.location)
        self.assertEqual(self.count('word_mail_deliveries'), 0)

    def test_no_page_links_to_a_removed_path(self):
        self.earlier_package()
        case = self.db.execute('SELECT case_id FROM dialog_cases WHERE cycle_id=? ORDER BY case_id LIMIT 1',
                               (self.cycle_id,)).fetchone()[0]
        pages = ['/start', '/arbeit', '/arbeit?kind=Versand', self.url, '/arbeit/versandetappen',
                 '/versand?view=overview', '/versand?view=overview&state=all', f'/cycles/{self.cycle_id}',
                 f'/cycles/{self.cycle_id}/managers/111116', f'/cycles/{self.cycle_id}/cases/{case}/word-correction',
                 '/word-returns', '/hilfe']
        for path in pages:
            with self.subTest(path=path):
                response = self.client.get(path, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                for removed in self.REMOVED:
                    self.assertNotIn(removed, html)
                self.assertNotIn('ß', html)

    def test_missing_templates_are_explained_on_dispatch(self):
        self.app.config['WORD_TEMPLATE_PATHS'] = {kind: self.root / 'fehlt' / f'{kind}.docx' for kind in self.paths}
        html = self.page()
        self.assertIn('Word-Vorlagen einrichten', html)
        self.app.config['WORD_TEMPLATE_PATHS'] = self.paths
        self.assertNotIn('Word-Vorlagen einrichten', self.page())

    def earlier_package(self):
        return TakeoverTest.earlier(self)


class SandboxTest(RunFixture):
    """HR test environment: every remaining path to Outlook is closed, the adapter included."""
    stage = goal_fixtures.GoalWorkflowTest.stage
    confirm = goal_fixtures.GoalWorkflowTest.confirm
    generate = goal_fixtures.GoalWorkflowTest.generate
    ready = goal_fixtures.GoalWorkflowTest.ready

    def test_adapter_refuses_every_message(self):
        from webapp.adapters.outlook import OutlookDraftAdapter, OutlookUnavailableError
        self.app.config['HR_REVIEW_SANDBOX'] = True
        attachment = self.root / 'anhang.txt'
        attachment.write_text('Test', encoding='utf-8')
        with self.app.app_context():
            for method in ('create_encrypted_draft', 'send_encrypted'):
                with self.subTest(method=method), self.assertRaisesRegex(OutlookUnavailableError, 'HR-Test'):
                    getattr(OutlookDraftAdapter(), method)(sender_email='hr@example.invalid',
                                                           recipient_email='fk@example.invalid', subject='Test',
                                                           body_html='<p>Test</p>', attachments=[attachment])

    def test_person_correction_and_goal_dispatch_drafts_are_refused(self):
        from unittest.mock import patch
        case = self.db.execute('SELECT case_id FROM dialog_cases WHERE cycle_id=? ORDER BY case_id LIMIT 1',
                               (self.cycle_id,)).fetchone()[0]
        self.client.post(f'/cycles/{self.cycle_id}/cases/{case}/word-correction',
                         data={'csrf_token': self.csrf, 'kind': ['review']})
        correction = self.db.execute('SELECT id FROM word_person_corrections WHERE case_id=?', (case,)).fetchone()
        self.assertIsNotNone(correction)
        _source, _rev, _output, group = self.ready()
        self.app.config['HR_REVIEW_SANDBOX'] = True
        with patch('webapp.services.person_corrections.OutlookDraftAdapter') as corrections, \
                patch('webapp.services.goal_delivery.OutlookDraftAdapter') as goals:
            self.assertEqual(self.client.post(f'/word-corrections/{correction[0]}/action',
                                              data={'csrf_token': self.csrf, 'action': 'draft'}).status_code, 403)
            self.assertEqual(self.client.post(f'/arbeit/ziele/versand/{group}',
                                              data={'csrf_token': self.csrf, 'action': 'draft',
                                                    'checked': 'yes'}).status_code, 403)
            corrections.assert_not_called()
            goals.assert_not_called()
        self.assertEqual(self.mails.calls, [])
