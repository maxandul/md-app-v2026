"""Release rehearsal: restore durable receipts without replaying consumed output."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from flask import g

from tests import test_goal_workflow as fixtures
from tests import test_sap_export_workflow as sap_fixtures
from tests.test_word_feedback import feedback_pdf
from webapp.db import connect_database
from webapp.migrations import migrate
from webapp.services import case_requirements, feedback_workflow, mail_scans
from webapp.services import sap_export, word_feedback, word_pdf_imports
from webapp.services.operations import create_system_backup, restore_system_backup


class ReleaseRecoveryTest(unittest.TestCase):
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def test_restore_keeps_mail_decisions_feedback_and_sap_without_external_replay(self):
        storage = Path(self.app.config['STORAGE_ROOT'])
        handoff = Path(self.app.config['DOSSIER_HANDOFF_ROOT'])
        storage.mkdir(exist_ok=True)
        handoff.mkdir(exist_ok=True)

        scan = mail_scans.start(self.db)
        with self.db:
            message = self.db.execute("""INSERT INTO inbound_mail_messages
                (outlook_entry_id,received_at,status,created_at,updated_at)
                VALUES ('synthetic-recovery','2026-12-08','moved','2026-12-08','2026-12-08')""").lastrowid
        mail_scans.record(self.db, message, SimpleNamespace(
            body_text='Fiktiver Mailtext', body_read_error=''), scan)
        mail_scans.finish(self.db, scan, {'moved': 1})
        plan = case_requirements.plan(self.db, self.case_id, 'outlook', action='waive',
            reason='Fiktiver Fallentscheid', effective_date='2026-12-08')
        case_requirements.apply(self.db, self.case_id, 'outlook', action='waive',
            reason=plan['reason'], effective_date=plan['effective_date'],
            expected=plan['fingerprint'], request_key='synthetic-recovery')

        incoming = word_pdf_imports.stage_pdf(self.db,
            feedback_pdf(storage/'Feedback.pdf', name='Fiktive Person', pn='111116'),
            filename='Feedback.pdf', directory=storage/'queue')[0]
        word_feedback.confirm_feedback(self.db, incoming, cycle_id=self.cycle_id,
            manager_pn='111116', fields={}, handoff_dir=handoff, archive_dir=storage/'archive')
        self.db.commit()
        plan = feedback_workflow.plan(self.db, self.cycle_id, mode='individual', manager_pn='111116')
        action = feedback_workflow.prepare(self.db, self.cycle_id, mode='individual',
            manager_pn='111116', expected=plan['fingerprint'], request_key='synthetic-feedback',
            handoff_dir=handoff, archive_dir=storage/'archive')
        self.assertTrue(all(s == 'staged' for s in feedback_workflow.resume(self.db, action).values()))
        target = Path(self.db.execute('SELECT target_path FROM hr_feedback_handoffs').fetchone()[0])
        self.assertTrue(target.is_file())
        target.unlink()  # The synthetic robot has already consumed this file.

        doc = sap_fixtures.SapWorkflowTest.document(self, rating='B')
        old_path = Path(self.db.execute('SELECT stored_path FROM official_documents WHERE id=?', (doc,)).fetchone()[0])
        original = storage/'review.pdf'
        old_path.rename(original)
        with self.db:
            self.db.execute('UPDATE official_documents SET stored_path=? WHERE id=?', (str(original), doc))
        batch = sap_export.create_sap_upload_batch(self.db, cycle_id=self.cycle_id,
            template_path=Path(__file__).resolve().parents[1]/'templates/massenupload.xlsx',
            output_dir=storage/'sap')
        self.assertEqual(batch['row_count'], 1)
        tables = [r[0] for r in self.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        snapshot = {t: [tuple(r) for r in self.db.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
                    for t in tables}
        files = {p: p.read_bytes() for p in storage.rglob('*') if p.is_file()}
        backup = create_system_backup(self.db, database_path=Path(self.app.config['DATABASE']),
            storage_root=storage, dossier_root=handoff, backup_root=Path(self.app.config['BACKUP_ROOT']))
        original.write_bytes(b'changed after backup')
        self.db.execute('DELETE FROM hr_mail_scan_messages')
        self.db.commit()
        self.db.close()
        restore_system_backup(backup['path'], database_path=Path(self.app.config['DATABASE']),
            storage_root=storage, dossier_root=handoff)
        self.db = g.db = connect_database(self.app.config['DATABASE'])
        migrate(self.db)
        for table, rows in snapshot.items():
            with self.subTest(table=table):
                self.assertEqual(rows, [tuple(r) for r in self.db.execute(f'SELECT * FROM "{table}" ORDER BY rowid')])
        for path, content in files.items():
            self.assertEqual(content, path.read_bytes(), str(path))
        self.assertEqual(self.db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
        self.assertFalse(self.db.execute('PRAGMA foreign_key_check').fetchall())
        self.assertEqual(len(snapshot['schema_migrations']), 14)
        self.assertTrue(all(s == 'staged' for s in feedback_workflow.resume(self.db, action).values()))
        self.assertFalse(target.exists())
        row = next(r for r in sap_export.inspect_sap_upload(self.db, self.cycle_id) if r['case_id'] == self.case_id)
        self.assertEqual(row['state'], 'exported')
        self.assertEqual(json.loads(self.db.execute('SELECT result_json FROM hr_mail_scans WHERE id=?', (scan,)).fetchone()[0]), {'moved': 1})
