"""The return rules on the pages: setting, overview, batch actions in steps.

Invented data only (synthetic SAP sample and generated PDFs).
"""
from contextlib import ExitStack
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_goal_workflow as workflow_fixtures
from tests.test_return_decisions import Fixture
from tests.test_return_rules import resaved
from webapp.services import return_decisions as decisions
from webapp.services import return_overview as overview
from webapp.services import return_runs as runs
from webapp.services.outlook_lock import package_lock

PAGE = '/ruecklaeufe?tab=documents'
OTHER = dict(pn='111115', manager='111117')


class PageFixture(Fixture):
    setUp = workflow_fixtures.GoalWorkflowTest.setUp
    tearDown = workflow_fixtures.GoalWorkflowTest.tearDown

    def page(self, url=PAGE):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def post(self, url, **data):
        data.setdefault('csrf_token', self.csrf)
        return self.client.post(url, data=data, follow_redirects=True)

    def backups(self):
        return sorted(Path(self.app.config['BACKUP_ROOT']).glob('MD_Backup_*.zip'))

    def status(self, *ids):
        return [self.item(i)['status'] for i in ids]

    def letter(self, name='letter'):
        from reportlab.pdfgen import canvas
        path = self.root / (name + '.pdf')
        page = canvas.Canvas(str(path))
        page.drawString(40, 800, 'Rechnung Nr. 4711 für Büromaterial')
        page.save()
        return self.stage_file(path, name + '.pdf')

    def accepted_three(self):
        return (self.stage('review'), self.stage('outlook', kind='outlook'), self.stage('other', **OTHER))


class SettingTest(PageFixture, unittest.TestCase):
    def test_off_leaves_the_intake_page_as_before(self):
        self.stage('review')
        html = self.page()
        self.assertNotIn('Ergebnis der Auswertung', html)
        self.assertNotIn('return_rules.js', html)
        self.assertIn('Person / erkannte Zuordnung', html)
        self.assertIn('Zuordnung und Original prüfen', html)

    def test_setup_shows_the_three_steps_and_saves_the_choice(self):
        html = self.page('/einrichtung')
        self.assertIn('Rückläufe automatisch auswerten', html)
        for label, text in overview.MODE_TEXTS.values():
            self.assertIn(label, html)
            self.assertIn(text, html)
        self.assertIn('Texterkennung für Scans', html)
        self.assertIn('INSTALL_MD.bat erneut ausführen', html)
        html = self.post('/ruecklaeufe/regeln/stufe', mode='propose').get_data(as_text=True)
        self.assertIn('«Vorschlag» gespeichert', html)
        self.assertEqual(decisions.mode(self.db), 'propose')
        audit = self.db.execute("SELECT details_json FROM audit_log WHERE action='return_rules_mode_changed'").fetchone()
        self.assertEqual(json.loads(audit[0]), {'mode': 'propose', 'previous': 'off'})
        html = self.post('/ruecklaeufe/regeln/stufe', mode='immer').get_data(as_text=True)
        self.assertIn('Unbekannte Einstellung', html)
        self.assertEqual(decisions.mode(self.db), 'propose')

    def test_setting_needs_the_page_token(self):
        response = self.client.post('/ruecklaeufe/regeln/stufe', data={'mode': 'apply'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(decisions.mode(self.db), 'off')

    def test_every_hr_account_changes_the_setting(self):
        self.app.config['AUTH_DISABLED'] = False
        ids = {}
        with self.db:
            for role in ('hr_admin', 'system_admin'):
                ids[role] = self.db.execute('''INSERT INTO app_users(email,password_hash,role,created_at,updated_at)
                    VALUES (?,'x',?,'2026-01-01','2026-01-01')''', (role + '@example.invalid', role)).lastrowid
        for role, value in (('hr_admin', 'apply'), ('system_admin', 'propose')):
            with self.subTest(role=role):
                with self.client.session_transaction() as session:
                    session.update(user_id=ids[role], session_version=1)
                html = self.page('/einrichtung')
                self.assertIn('name="mode"', html)
                self.assertNotIn('Ändern kann die Systemadministration', html)
                self.post('/ruecklaeufe/regeln/stufe', mode=value)
                self.assertEqual(decisions.mode(self.db), value)
                user = self.db.execute("""SELECT user_id FROM audit_log WHERE action='return_rules_mode_changed'
                    ORDER BY id DESC""").fetchone()
                self.assertEqual(user[0], ids[role])
        # Without a login nothing changes.
        with self.client.session_transaction() as session:
            session.clear()
            session['goal_csrf'] = self.csrf
        response = self.client.post('/ruecklaeufe/regeln/stufe', data={'mode': 'off', 'csrf_token': self.csrf})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(decisions.mode(self.db), 'propose')

    def test_switching_on_with_older_intakes_points_to_the_evaluation(self):
        self.stage('review')
        html = self.post('/ruecklaeufe/regeln/stufe', mode='propose').get_data(as_text=True)
        notice = overview.unevaluated_notice(1)
        self.assertIn('1 offener Eingang ist noch nicht ausgewertet', notice)
        self.assertIn('1 offener Eingang ist noch nicht ausgewertet', html)
        self.assertIn('Zu den Eingängen', self.page('/einrichtung'))

    def test_pages_work_without_migration_015(self):
        self.stage('review')
        with self.db:
            self.db.executescript('''DROP TABLE hr_return_rule_runs; DROP TABLE hr_return_rule_settings;
                DROP TABLE hr_return_rule_outcomes;''')
        html = self.page()
        self.assertNotIn('Ergebnis der Auswertung', html)
        self.assertIn('Person / erkannte Zuordnung', html)
        self.assertIn('Die Datenbank kennt diese Einstellung noch nicht', self.page('/einrichtung'))
        self.assertEqual(self.post('/ruecklaeufe/regeln/auswerten').status_code, 409)


class OverviewTest(PageFixture, unittest.TestCase):
    def test_counts_exceptions_and_accepted_on_request(self):
        decisions.set_mode(self.db, 'propose')
        review = self.stage('review')
        request = self.stage('request', rating='', **OTHER)
        copy = self.stage_file(resaved(self.root / 'review.pdf', self.root / 'copy.pdf'), 'Kopie.pdf')
        letter = self.letter()
        html = self.page()
        self.assertIn('Ergebnis der Auswertung', html)
        self.assertIn('1 eindeutig · 1 nachfordern · 1 Dublette · 1 kein MD-Dokument', html)
        self.assertIn('Den eindeutigen Rücklauf übernehmen', html)
        self.assertIn('1 Dublette', html)
        self.assertIn('Dubletten und Dokumente ohne MD-Formular erledigen', html)
        self.assertNotIn('noch nicht ausgewertet', html)
        # Only exceptions by default, each with reason and a way to the existing check.
        self.assertNotIn('Person / erkannte Zuordnung', html)
        for import_id in (request, copy, letter):
            self.assertIn(f'/word-pdf-imports/{import_id}?', html)
        self.assertNotIn(f'/word-pdf-imports/{review}?', html)
        self.assertIn('Gesamtbeurteilung nicht ausgefüllt', html)
        self.assertIn('Inhaltlich identisch mit einem anderen Eingang', html)
        self.assertIn('Personalnummer 111115', html)
        self.assertIn('1 eindeutigen anzeigen', html)
        html = self.page(PAGE + '&ausgang=accepted')
        self.assertIn(f'/word-pdf-imports/{review}?', html)
        self.assertIn('Eindeutig zugeordnet, Gesamtbeurteilung vorhanden', html)
        html = self.page(PAGE + '&ausgang=request')
        self.assertIn(f'/word-pdf-imports/{request}?', html)
        self.assertNotIn(f'/word-pdf-imports/{copy}?', html)
        self.assertEqual(self.client.get(PAGE + '&ausgang=unbekannt').status_code, 400)
        # A search still shows the existing table with the history.
        self.assertIn('Person / erkannte Zuordnung', self.page(PAGE + '&pdf_status=all'))

    def test_intake_taken_over_by_hand_leaves_the_overview(self):
        decisions.set_mode(self.db, 'propose')
        review = self.stage('review')
        self.assertEqual(decisions.apply_accepted(self.db, review).code, 'applied')
        html = self.page()
        self.assertIn('Keine offenen Eingänge.', html)
        self.assertIn('Keine Ausnahmen.', html)

    def test_failed_takeover_becomes_an_exception_with_its_reason(self):
        decisions.set_mode(self.db, 'propose')
        review = self.stage('review')
        with self.db:
            self.db.execute("UPDATE word_pdf_imports SET reviewed_json='{\"data\":{}}' WHERE id=?", (review,))
        self.assertEqual(decisions.apply_accepted(self.db, review).code, 'draft')
        html = self.page()
        self.assertIn('1 Übernahme nicht möglich', html)
        self.assertIn('Prüfung wurde von Hand begonnen; bitte dort abschliessen', html)
        self.assertNotIn('eindeutigen übernehmen', html)

    def test_count_text_and_numbers(self):
        self.assertEqual(overview.number(2130), "2'130")
        self.assertEqual(overview.count_text({'accepted': 214, 'request': 0, 'duplicate': 4, 'not_md': 1}),
                         "214 eindeutig · 4 Dubletten · 1 kein MD-Dokument")
        texts = overview._texts(2130, 5, 4, 0)
        self.assertEqual(texts['apply'], "Alle 2'130 eindeutigen übernehmen")
        self.assertEqual(texts['confirm'], "2'130 Rückläufe werden übernommen. Vorher wird eine Datensicherung erstellt.")

    def test_texts_have_no_sharp_s(self):
        from webapp.services import return_rules as rules
        texts = [*decisions.APPLY_CODES.values(), *decisions.HANDOFF_CODES.values(), *decisions.SETTLE_CODES.values(),
                 *runs.STOP_CODES.values(), *(text for pair in overview.MODE_TEXTS.values() for text in pair),
                 *(text for labels in overview.GROUPS.values() for text in labels),
                 *(text for _outcome, text in rules.REASONS.values())]
        root = Path(__file__).resolve().parents[1] / 'webapp' / 'templates'
        for name in ('intake/_return_rules.html', 'intake/_return_rules_list.html', '_return_rules_setup.html'):
            texts.append((root / name).read_text(encoding='utf-8'))
        self.assertFalse([text for text in texts if 'ß' in text])


class BatchTest(PageFixture, unittest.TestCase):
    def setUp(self):
        PageFixture.setUp(self)
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = 1

    def run_id(self):
        return runs.active(self.db)['id']

    def test_takeover_in_several_steps_makes_exactly_one_backup(self):
        decisions.set_mode(self.db, 'propose')
        ids = self.accepted_three()
        html = self.page(PAGE + '&bestaetigen=1')
        self.assertIn('3 Rückläufe werden übernommen. Vorher wird eine Datensicherung erstellt.', html)
        self.assertEqual(self.status(*ids), ['pending'] * 3)
        html = self.post('/ruecklaeufe/regeln/uebernehmen').get_data(as_text=True)
        self.assertIn('1 von 3 bearbeitet', html)
        self.assertIn('data-auto-continue', html)
        self.assertIn('return_rules.js', html)
        self.assertEqual(len(self.backups()), 1)
        run_id = self.run_id()
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
        self.assertIn('2 von 3 bearbeitet', html)
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
        self.assertEqual(self.status(*ids), ['imported'] * 3)
        self.assertEqual(len(self.backups()), 1)
        self.assertIn('Übernahme beendet.', html)
        self.assertIn('3 übernommen.', html)
        self.assertIn('Datensicherung: ' + self.backups()[0].name, html)
        self.assertNotIn('data-auto-continue', html)
        # The result is shown once; a finished run cannot be continued.
        self.assertNotIn('Übernahme beendet.', self.page())
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
        self.assertIn('bereits beendet', html)
        run = runs.get(self.db, run_id)
        self.assertEqual((run['phase'], run['counts'], run['backup']), ('done', {'applied': 3}, self.backups()[0].name))

    def test_switching_off_stops_a_run_between_its_steps(self):
        decisions.set_mode(self.db, 'propose')
        ids = self.accepted_three()
        self.post('/ruecklaeufe/regeln/uebernehmen')
        run_id = self.run_id()
        decisions.set_mode(self.db, 'off')
        self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id)
        self.assertEqual(self.status(*ids), ['imported', 'pending', 'pending'])
        self.assertIsNone(runs.active(self.db))
        run = runs.get(self.db, run_id)
        self.assertEqual((run['stop_code'], run['counts']), ('switched_off', {'applied': 1}))
        self.assertIn('ausgeschaltet', overview.run_result(run)['lines'][-1])

    def test_step_interrupted_by_a_new_intake_keeps_its_results_and_backup(self):
        decisions.set_mode(self.db, 'propose')
        self.app.config['RETURN_RULES_BATCH_LIMIT'] = None
        ids = self.accepted_three()
        real = decisions.apply_accepted
        calls = []

        def interrupted(db, import_id, **values):
            # As if another upload committed an intake after the first takeover of this step.
            calls.append(import_id)
            if len(calls) == 1:
                return real(db, import_id, **values)
            return decisions.ApplyResult(import_id, 'others_unevaluated')

        with patch('webapp.services.return_decisions.apply_accepted', side_effect=interrupted):
            self.post('/ruecklaeufe/regeln/uebernehmen')
        run = runs.active(self.db)
        self.assertEqual((run['phase'], run['applied'], run['backup']), ('evaluate', 1, self.backups()[0].name))
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run['id']).get_data(as_text=True)
        self.assertEqual(self.status(*ids), ['imported'] * 3)
        self.assertEqual(len(self.backups()), 1)
        self.assertIn('3 übernommen.', html)
        self.assertIn('Datensicherung: ' + self.backups()[0].name, html)

    def test_nothing_is_taken_over_without_a_backup(self):
        decisions.set_mode(self.db, 'propose')
        ids = self.accepted_three()
        with patch('webapp.services.operations.create_system_backup', side_effect=OSError('Test')):
            html = self.post('/ruecklaeufe/regeln/uebernehmen').get_data(as_text=True)
        self.assertEqual(self.status(*ids), ['pending'] * 3)
        self.assertIn('Die Datensicherung konnte nicht erstellt werden. Es wurde nichts übernommen.', html)
        self.assertIsNone(runs.active(self.db))

    def test_a_missing_backup_stops_the_following_steps(self):
        decisions.set_mode(self.db, 'propose')
        ids = self.accepted_three()
        self.post('/ruecklaeufe/regeln/uebernehmen')
        self.backups()[0].unlink()
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=self.run_id()).get_data(as_text=True)
        self.assertIn('Die Datensicherung dieses Laufs fehlt.', html)
        self.assertEqual(self.status(*ids), ['imported', 'pending', 'pending'])

    def test_an_idle_run_expires_and_a_new_start_makes_a_new_backup(self):
        decisions.set_mode(self.db, 'propose')
        ids = self.accepted_three()
        self.post('/ruecklaeufe/regeln/uebernehmen')
        run_id = self.run_id()
        old = (datetime.now().astimezone() - timedelta(minutes=31)).isoformat(timespec='seconds')
        with self.db:
            self.db.execute('UPDATE hr_return_rule_runs SET updated_at=? WHERE id=?', (old, run_id))
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
        self.assertIn('bereits beendet', html)
        self.assertEqual(runs.get(self.db, run_id)['stop_code'], 'expired')
        self.assertEqual(self.status(*ids), ['imported', 'pending', 'pending'])
        self.post('/ruecklaeufe/regeln/uebernehmen')
        self.assertEqual(len(self.backups()), 2)
        # A run id the server did not give (or an older one) does nothing.
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
        self.assertIn('bereits beendet', html)
        self.assertEqual(self.status(*ids), ['imported', 'imported', 'pending'])

    def test_second_window_does_not_run_at_the_same_time(self):
        decisions.set_mode(self.db, 'propose')
        ids = self.accepted_three()
        with ExitStack() as stack:
            stack.enter_context(package_lock(Path(self.app.config['DATABASE']).with_suffix('.return-rules')))
            html = self.post('/ruecklaeufe/regeln/uebernehmen').get_data(as_text=True)
        self.assertIn('läuft gerade in einem anderen Fenster', html)
        self.assertEqual(self.status(*ids), ['pending'] * 3)
        self.assertEqual(self.backups(), [])

    def test_a_takeover_already_made_is_not_made_or_overwritten_again(self):
        decisions.set_mode(self.db, 'propose')
        review = self.stage('review')
        self.assertEqual(decisions.apply_accepted(self.db, review).code, 'applied')
        documents = self.count('official_documents')
        self.assertEqual(decisions.apply_accepted(self.db, review).code, 'not_pending')
        # The loser of a race records its refusal; the recorded takeover stays.
        decisions._record_result(self.db, review, 'precondition_failed')
        record = self.record(review)
        self.assertEqual((record['applied'], record['apply_code']), (1, 'applied'))
        self.assertEqual(self.count('official_documents'), documents)

    def test_takeover_evaluates_older_intakes_first(self):
        ids = self.accepted_three()
        decisions.set_mode(self.db, 'propose')
        self.assertEqual(decisions.unevaluated_count(self.db), 3)
        self.assertIn('3 Eingänge noch nicht ausgewertet.', self.page())
        self.post('/ruecklaeufe/regeln/uebernehmen')
        self.assertEqual((decisions.unevaluated_count(self.db), self.backups()), (2, []))
        self.assertIn('Eingänge werden ausgewertet', self.page())
        run_id = self.run_id()
        self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id)
        self.assertEqual(self.status(*ids), ['pending'] * 3)
        self.assertEqual(self.backups(), [])
        # The last evaluation step goes on with the first takeover.
        html = self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id).get_data(as_text=True)
        self.assertEqual(self.status(*ids), ['imported', 'pending', 'pending'])
        self.assertIn('1 von 3 bearbeitet', html)
        self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id)
        self.post('/ruecklaeufe/regeln/uebernehmen/weiter', run_id=run_id)
        self.assertEqual(self.status(*ids), ['imported'] * 3)
        self.assertEqual(len(self.backups()), 1)

    def test_evaluation_in_steps(self):
        self.accepted_three()
        decisions.set_mode(self.db, 'propose')
        response = self.client.post('/ruecklaeufe/regeln/auswerten', data={'csrf_token': self.csrf})
        self.assertIn('weiter=auswerten', response.headers['Location'])
        html = self.page(PAGE + '&weiter=auswerten')
        self.assertIn('2 Eingänge noch nicht ausgewertet.', html)
        self.assertIn('Weiter auswerten', html)
        self.assertIn('data-auto-continue', html)
        self.post('/ruecklaeufe/regeln/auswerten')
        html = self.post('/ruecklaeufe/regeln/auswerten').get_data(as_text=True)
        self.assertIn('Alle offenen Eingänge sind ausgewertet.', html)
        self.assertEqual(decisions.unevaluated_count(self.db), 0)
        self.assertIn('3 eindeutig', html)

    def test_duplicates_and_documents_without_form_are_settled_in_steps(self):
        decisions.set_mode(self.db, 'propose')
        first = self.stage('review')
        copy = self.stage_file(resaved(self.root / 'review.pdf', self.root / 'copy.pdf'), 'Kopie.pdf')
        letter = self.letter()
        response = self.client.post('/ruecklaeufe/regeln/erledigen', data={'csrf_token': self.csrf})
        self.assertIn('weiter=erledigen', response.headers['Location'])
        html = self.page(PAGE + '&weiter=erledigen')
        self.assertIn('name="continue" value="1"', html)
        html = self.post('/ruecklaeufe/regeln/erledigen', **{'continue': '1'}).get_data(as_text=True)
        self.assertIn('Erledigen beendet.', html)
        self.assertIn('1 als Dublette erledigt.', html)
        self.assertIn('1 als «kein MD-Dokument» erledigt.', html)
        self.assertEqual(self.status(first, copy), ['pending', 'duplicate'])
        state = self.db.execute('SELECT dismissed FROM workflow_pdf_state WHERE import_id=?', (letter,)).fetchone()
        self.assertEqual(state[0], 1)
        self.assertNotIn('ohne MD-Formular erledigen', html)


class UnevaluatedTest(PageFixture, unittest.TestCase):
    """Fail closed: nothing is taken over while open intakes are not evaluated."""

    def test_older_unevaluated_intake_blocks_a_takeover_until_evaluated(self):
        older = self.stage('older', rating='Ungenügend')
        decisions.set_mode(self.db, 'apply')
        self.use_ocr(None)
        with patch.object(decisions, 'evaluate_pending', return_value={'evaluated': 0, 'remaining': 1, 'failed': 0}):
            newer = self.stage('newer', rating='Gut')
        self.assertEqual(self.record(newer)['apply_code'], 'others_unevaluated')
        self.assertEqual(self.status(older, newer), ['pending', 'pending'])
        self.assertEqual(self.count('official_documents'), 0)
        decisions.evaluate_pending(self.db)
        self.assertEqual(self.resolved(newer).reason, 'competing_version')
        self.assertEqual(decisions.apply_accepted(self.db, newer).code, 'not_accepted')
        self.assertEqual(decisions.apply_accepted(self.db, older).code, 'applied')

    def test_intake_in_mode_apply_evaluates_a_small_rest_itself(self):
        older = self.stage('older', rating='Ungenügend')
        decisions.set_mode(self.db, 'apply')
        self.use_ocr(None)
        newer = self.stage('newer', rating='Gut')
        self.assertEqual(decisions.unevaluated_count(self.db), 0)
        self.assertEqual(self.resolved(newer).reason, 'competing_version')
        self.assertEqual(self.status(older, newer), ['pending', 'pending'])

    def test_batch_takes_nothing_over_with_an_unevaluated_rest(self):
        decisions.set_mode(self.db, 'propose')
        review = self.stage('review')
        decisions.set_mode(self.db, 'off')
        self.stage('outlook', kind='outlook')
        backups = []
        batch = decisions.apply_all_accepted(self.db, backup=lambda db: backups.append(1) or 'x.zip')
        self.assertEqual((batch.counts, backups), ({'others_unevaluated': 1}, []))
        self.assertEqual(self.status(review), ['pending'])

    def test_older_rules_version_counts_as_not_evaluated(self):
        decisions.set_mode(self.db, 'propose')
        review = self.stage('review')
        outlook = self.stage('outlook', kind='outlook')
        self.assertEqual(decisions.unevaluated_count(self.db), 0)
        with self.db:
            self.db.execute("UPDATE hr_return_rule_outcomes SET rules_version='2000-01-01.1' WHERE import_id=?",
                            (review,))
        self.assertEqual(decisions.unevaluated_count(self.db), 1)
        self.assertEqual(decisions.unevaluated_count(self.db, exclude=review), 0)
        self.assertEqual(decisions.apply_accepted(self.db, outlook).code, 'others_unevaluated')
        self.assertEqual(self.status(outlook), ['pending'])
        self.assertIn('1 Eingang noch nicht ausgewertet.', self.page())


if __name__ == '__main__':
    unittest.main()
