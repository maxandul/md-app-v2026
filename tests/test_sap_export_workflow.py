"""Synthetic SAP acceptance: independent readiness, provenance and corrected versions."""
import hashlib
import json
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook
from tests import test_export_closure_guidance as fixtures
from webapp.services import sap_export as sap, export_closure_views as views
from webapp.migrations import migrate


class SapWorkflowTest(unittest.TestCase):
    setUp = fixtures.ExportClosureTest.setUp
    tearDown = fixtures.ExportClosureTest.tearDown
    token = fixtures.ExportClosureTest.token
    export = fixtures.ExportClosureTest.export

    def document(self, case=None, rating='D', **updates):
        case = case or self.case_id
        row = self.db.execute('SELECT * FROM dialog_cases WHERE case_id=?',(case,)).fetchone()
        data = dict(pn=row['employee_pn'], document_kind='review', conducted='ja', rating=rating,
                    period_start='2025-01-01', period_end='2025-12-31', dialog_date='2025-12-15')
        data.update(updates)
        raw = json.dumps(data,sort_keys=True).encode()
        source = self.root / (hashlib.sha256(raw).hexdigest()+'.pdf')
        source.write_bytes(raw)
        with self.db:
            self.db.execute("UPDATE official_documents SET is_current=0 WHERE case_id=? AND document_kind='review'",(case,))
            doc = self.db.execute('''INSERT INTO official_documents(case_id,cycle_id,employee_pn,manager_pn,
                document_kind,variant,original_filename,stored_path,sha256,received_at,data_block_json)
                VALUES (?,?,?,?,'review','digital','synthetic.pdf',?,?,?,?)''',
                (case,row['cycle_id'],row['employee_pn'],row['manager_pn'],str(source),hashlib.sha256(raw).hexdigest(),
                 '2026-12-06T10:00:00+01:00',json.dumps(data))).lastrowid
            self.db.execute("UPDATE dialog_cases SET status='in_bearbeitung',official_scope='full',data_json=?,overall_rating_code=?,dialog_date=?,period_start=?,period_end=? WHERE case_id=?",
                (json.dumps({'review':{'conducted':'ja'}}),rating,data['dialog_date'],data['period_start'],data['period_end'],case))
            self.db.execute('UPDATE dialog_events SET sap_leading=1 WHERE legacy_case_id=?',(case,))
        return doc

    def decision(self,case=None,**kwargs):
        return next(r for r in sap.inspect_sap_upload(self.db,self.cycle_id,**kwargs) if r['case_id']==(case or self.case_id))

    def batch(self,**kwargs):
        return sap.create_sap_upload_batch(self.db,cycle_id=self.cycle_id,
            template_path=Path(__file__).resolve().parents[1]/'templates/massenupload.xlsx',
            output_dir=self.root/'exports',**kwargs)

    def test_rating_d_is_ready_without_outlook_or_signature_and_does_not_close_them(self):
        self.document();before=[tuple(r) for r in self.db.execute('SELECT * FROM document_obligations')]
        self.assertEqual(self.decision()['state'],'ready')
        batch=self.batch();self.assertEqual(batch['row_count'],1)
        self.assertEqual(before,[tuple(r) for r in self.db.execute('SELECT * FROM document_obligations')])
        self.assertEqual(self.decision()['state'],'exported')
        self.assertEqual(self.db.execute('SELECT status FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],'in_bearbeitung')

    def test_one_unclear_row_does_not_block_other_ready_rows_or_http_export(self):
        self.document()
        other=self.db.execute("SELECT case_id FROM dialog_cases WHERE case_id<>? AND employee_pn<>? LIMIT 1",(self.case_id,'111113')).fetchone()[0]
        self.document(other,rating='')
        plan=views.export_plan(self.db,self.cycle_id)
        self.assertEqual(plan['counts']['ready'],1);self.assertEqual(plan['counts']['attention'],1)
        self.assertEqual(plan['error'],'')
        url=f'/abschluss-export/{self.cycle_id}/sap'
        page=self.client.get(url);self.assertIn('Gesamtbeurteilung',page.text)
        result=self.export(self.token(page));self.assertEqual(result.status_code,302)
        self.assertEqual(self.db.execute('SELECT row_count FROM sap_export_batches').fetchone()[0],1)

    def test_periods_are_clipped_preserved_filled_and_reversed_without_changing_original(self):
        self.document()
        self.db.execute("UPDATE employment_assignments SET entry_date='2025-03-15',exit_date='2025-09-30' WHERE id=(SELECT employment_id FROM dialog_events WHERE legacy_case_id=?)",(self.case_id,));self.db.commit()
        examples=[('2025-01-01','2025-12-31','2025-03-15','2025-09-30'),
                  ('2025-05-01','2025-08-31','2025-05-01','2025-08-31'),
                  ('unlesbar','2025-08-31','2025-03-15','2025-08-31'),
                  ('2025-08-31','2025-05-01','2025-03-15','2025-09-30'),
                  ('','','2025-03-15','2025-09-30'),
                  ('2026-05-01','2026-04-01','2025-03-15','2025-09-30')]
        for first,last,start,end in examples:
            with self.subTest(first=first,last=last):
                self.db.execute('UPDATE dialog_cases SET period_start=?,period_end=? WHERE case_id=?',(first,last,self.case_id));self.db.commit()
                row=self.decision()['export_row']
                self.assertEqual(str(row.assessment_period_start),start);self.assertEqual(str(row.assessment_period_end),end)
                # Empty case fields fall back to the preserved original PDF values, then clip.
                saved=self.db.execute('SELECT period_start,period_end FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()
                self.assertEqual(tuple(saved),(first,last))

    def test_no_overlap_and_missing_entry_are_named_per_row(self):
        self.document()
        for entry,expected in [('2026-01-01','kein Zeitraum'),('','Eintrittsdatum')]:
            self.db.execute('UPDATE employment_assignments SET entry_date=? WHERE id=(SELECT employment_id FROM dialog_events WHERE legacy_case_id=?)',(entry,self.case_id));self.db.commit()
            row=self.decision();self.assertEqual(row['state'],'attention');self.assertIn(expected,row['reason'])

    def test_assignment_dates_override_todays_person_dates(self):
        self.document()
        self.db.execute("UPDATE employees SET entry_date='2026-01-01' WHERE pn='111113'");self.db.commit()
        self.assertEqual(self.decision()['state'],'ready')

    def test_historical_blank_date_uses_document_receipt(self):
        self.document(dialog_date='')
        row=self.decision();self.assertEqual(row['export_row'].dialog_date,date(2026,12,6))
        self.assertEqual(row['evidence']['date_origin'],'received_at')
        self.assertEqual(self.db.execute('SELECT dialog_date FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],'')

    def test_historical_folder_import_keeps_first_import_and_marks_filled_current_date(self):
        doc=self.document(dialog_date='')
        with self.db:
            imp=self.db.execute("INSERT INTO word_pdf_imports(original_filename,stored_path,sha256,parsed_json,reviewed_json,created_at) VALUES ('x.pdf','synthetic','first-import',?,?,?)",
                (json.dumps({'data':{'dialog_date':''}}),json.dumps({'filled_fields':{'dialog_date':{'value':'2026-12-07','origin':'current_date'}}}),'2026-12-04T09:00:00')).lastrowid
            self.db.execute('UPDATE official_documents SET data_block_json=? WHERE id=?',(json.dumps({'word_pdf_import_id':imp,'dialog_date':'2026-12-07'}),doc))
            self.db.execute("UPDATE dialog_cases SET dialog_date='2026-12-07' WHERE case_id=?",(self.case_id,))
        row=self.decision();self.assertEqual(row['export_row'].dialog_date,date(2026,12,4))
        self.assertEqual(row['evidence']['date_origin'],'first_import')
        self.batch();self.assertEqual(self.decision(today=date(2027,1,9))['state'],'exported')

    def test_mail_receipt_precedes_later_folder_import(self):
        doc=self.document(dialog_date='');sha=self.db.execute('SELECT sha256 FROM official_documents WHERE id=?',(doc,)).fetchone()[0]
        with self.db:
            mail=self.db.execute("INSERT INTO inbound_mail_messages(outlook_entry_id,sender_email,subject,received_at,status,created_at,updated_at) VALUES ('sap-mail','test@example.invalid','Rückblick','2026-11-25T12:00:00','review_required','2026-12-06','2026-12-06')").lastrowid
            self.db.execute("INSERT INTO inbound_mail_attachments(mail_message_id,attachment_index,original_filename,sha256,file_kind,status,created_at) VALUES (?,1,'Rückblick.pdf',?,'md_pdf','stored','2026-12-06')",(mail,sha))
        self.assertEqual(self.decision()['export_row'].dialog_date,date(2026,11,25))
        self.assertEqual(self.decision()['evidence']['date_origin'],'received_at')

    def test_current_year_missing_date_uses_today_with_provenance(self):
        self.document(dialog_date='')
        row=self.decision(today=date(2025,12,20))
        self.assertEqual(row['export_row'].dialog_date,date(2025,12,20));self.assertEqual(row['evidence']['date_origin'],'current_date')

    def test_invalid_or_future_date_uses_receipt_while_valid_date_wins(self):
        for original,expected,origin in [('falsch',date(2026,12,6),'received_at'),('2099-01-01',date(2026,12,6),'received_at'),('2025-12-17',date(2025,12,17),'form')]:
            self.document(dialog_date=original)
            row=self.decision();self.assertEqual(row['export_row'].dialog_date,expected);self.assertEqual(row['evidence']['date_origin'],origin)

    def test_correction_is_explicit_and_each_version_exported_once_with_prior_link(self):
        self.document(rating='B');first=self.batch()
        self.document(rating='C')
        plan=views.export_plan(self.db,self.cycle_id);item=next(r for r in plan['rows'] if r['case_id']==self.case_id)
        self.assertTrue(item['correction']);self.assertEqual(item['exported_rating'],'B');self.assertEqual(item['export_row']['overall_rating'],'C')
        page=self.client.get(f'/abschluss-export/{self.cycle_id}/sap');token=self.token(page)
        self.assertIn('B → C',page.text)
        # The one confirmation names the correction; no second checkbox.
        self.assertIn('Gesamtbeurteilung bisher B, neu C',page.text);self.assertIn('davon 1 Korrektur</button>',page.text)
        self.assertNotIn('corrections_checked',page.text)
        response=self.export(token)
        self.assertEqual(response.status_code,302)
        rows=self.db.execute('SELECT * FROM sap_export_rows ORDER BY id').fetchall()
        self.assertEqual([r['overall_rating'] for r in rows],['B','C']);self.assertEqual(rows[1]['correction_of'],rows[0]['id'])
        self.assertEqual(self.decision()['state'],'exported')
        self.assertEqual(sap.get_sap_export_batch(self.db,first['id'])['id'],first['id'])

    def test_scan_does_not_reexport_an_unchanged_digital_assessment(self):
        self.document();self.batch()
        self.db.execute("UPDATE official_documents SET signature_checked=1,handoff_status='staged'");self.db.commit()
        self.assertEqual(self.decision()['state'],'exported')

    def test_changed_metadata_same_sap_values_is_not_another_correction(self):
        self.document();self.batch()
        self.db.execute("UPDATE official_documents SET sha256='new-layout-identical-data'");self.db.commit()
        self.assertEqual(self.decision()['state'],'exported')

    def test_two_years_same_employment_are_independently_leading(self):
        from webapp.services.cycles import create_cycle
        self.document()
        other_cycle=create_cycle(self.db,review_year=2026,sap_import_id=self.db.execute('SELECT MAX(id) FROM sap_imports').fetchone()[0])
        other=self.db.execute("SELECT case_id FROM dialog_cases WHERE cycle_id=? AND employee_pn='111113'",(other_cycle,)).fetchone()[0]
        self.document(other,period_start='2026-01-01',period_end='2026-12-31',dialog_date='2026-11-15')
        self.assertEqual(self.decision()['state'],'ready')
        self.assertEqual(next(r for r in sap.inspect_sap_upload(self.db,other_cycle) if r['case_id']==other)['state'],'ready')

    def test_excel_types_empty_columns_and_saved_evidence(self):
        self.document(dialog_date='');batch=self.batch();book=load_workbook(batch['path']);sheet=book.active
        for col in ('A','B','E'):self.assertIsInstance(sheet[f'{col}2'].value,int)
        for col in ('C','D','F','G','H'):self.assertEqual(sheet[f'{col}2'].number_format,'DD.MM.YYYY');self.assertTrue(sheet[f'{col}2'].is_date)
        self.assertEqual(sheet['I2'].value,'D');self.assertTrue(all(sheet.cell(2,i).value is None for i in range(10,15)))
        row=self.db.execute('SELECT * FROM sap_export_rows').fetchone();self.assertEqual(json.loads(row['evidence_json'])['date_origin'],'received_at')
        page=self.client.get(f"/abschluss-export/batch/{batch['id']}");self.assertIn('Ursprüngliches Eingangsdatum',page.text)
        book.close()

    def test_repeated_migration_preserves_export_rows_and_integrity(self):
        self.document();self.batch();before=[tuple(r) for r in self.db.execute('SELECT * FROM sap_export_rows')]
        migrate(self.db);self.assertEqual(before,[tuple(r) for r in self.db.execute('SELECT * FROM sap_export_rows')]);self.assertFalse(self.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_invalid_template_or_failed_database_write_produces_no_registered_export(self):
        self.document()
        with patch.object(sap,'write_sap_upload',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):self.batch()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM sap_export_batches').fetchone()[0],0)
        self.assertEqual(self.decision()['state'],'ready')

    def test_verzicht_probation_word_only_and_inactive_are_excluded(self):
        self.assertEqual(self.decision()['state'],'waiting')
        doc=self.document()
        for sql in ["UPDATE official_documents SET variant='administrative'", "UPDATE dialog_events SET event_type='probation_review' WHERE legacy_case_id=?", "UPDATE dialog_cases SET active=0 WHERE case_id=?"]:
            with self.subTest(sql=sql):
                self.db.execute(sql,(self.case_id,) if '?' in sql else ());self.db.commit()
                self.assertEqual(self.decision()['state'],'excluded')
                self.db.execute("UPDATE official_documents SET variant='digital'");self.db.commit()

    def test_database_failure_rolls_back_file_and_all_batch_rows(self):
        self.document()
        self.db.execute("CREATE TRIGGER fail_sap BEFORE INSERT ON sap_export_rows BEGIN SELECT RAISE(ABORT,'synthetic database failure'); END")
        self.db.commit()
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):self.batch()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM sap_export_batches').fetchone()[0],0)
        self.assertEqual(list((self.root/'exports').glob('*.xlsx')),[])
        self.db.execute('DROP TRIGGER fail_sap');self.db.commit()
        self.assertEqual(self.batch()['row_count'],1)

    def test_current_replacement_does_not_change_after_year_boundary(self):
        self.document(dialog_date='')
        inspect=sap.inspect_sap_upload
        with patch.object(sap,'inspect_sap_upload',side_effect=lambda db,cycle:inspect(db,cycle,today=date(2025,12,20))):
            self.batch()
        self.assertEqual(self.decision(today=date(2026,1,2))['state'],'exported')
        self.assertEqual(self.decision(today=date(2026,1,2))['evidence']['date_origin'],'current_date')

    def test_old_export_table_migration_preserves_batch_ids_and_supports_correction(self):
        self.document(rating='B');batch=self.batch()
        columns='id,batch_id,dialog_event_id,case_id,source_document_id,source_version,employee_pn,employment_assignment,assessment_type,it9075_start,it9075_end,dialog_date,assessment_period_start,assessment_period_end,overall_rating'
        schema=(Path(__file__).resolve().parents[1]/'webapp/schema.sql').read_text()
        table=schema[schema.index('CREATE TABLE IF NOT EXISTS sap_export_rows ('):schema.index('CREATE INDEX IF NOT EXISTS idx_sap_export_rows_batch')]
        table=table.replace('CREATE TABLE IF NOT EXISTS sap_export_rows (','CREATE TABLE old_sap_rows (')
        table=table.replace("    evidence_json TEXT NOT NULL DEFAULT '{}',\n",'').replace('    correction_of INTEGER REFERENCES sap_export_rows(id),\n','').replace('UNIQUE (dialog_event_id, source_version)','UNIQUE (dialog_event_id)')
        self.db.execute('PRAGMA foreign_keys=OFF')
        self.db.execute(table)
        self.db.execute(f'INSERT INTO old_sap_rows ({columns}) SELECT {columns} FROM sap_export_rows')
        self.db.execute('DROP TABLE sap_export_rows');self.db.execute('ALTER TABLE old_sap_rows RENAME TO sap_export_rows')
        self.db.execute("DELETE FROM schema_migrations WHERE version='014_sap_export_versions'");self.db.commit()
        self.db.execute('PRAGMA foreign_keys=ON')
        migrate(self.db)
        self.assertEqual(self.db.execute('SELECT batch_id FROM sap_export_rows').fetchone()[0],batch['id'])
        self.assertEqual(self.decision()['state'],'exported')
        self.document(rating='C');second=self.batch(corrections_checked=True)
        self.assertNotEqual(second['id'],batch['id'])
        self.assertFalse(self.db.execute('PRAGMA foreign_key_check').fetchall())

    def test_worklist_and_closure_use_the_export_readiness(self):
        from webapp.services import hr_views, hr_workflow
        self.document()
        query=hr_views.task_query(self.db)
        tasks=self.db.execute('SELECT * FROM ('+query+") WHERE target='sap_export'").fetchall()
        # A review ready for the file is no single task: «Heute» shows it under «Bereit».
        self.assertEqual(len(tasks),0)
        from webapp.services import today
        ready=next(b for b in today.overview(self.db)['blocks'] if b['key']=='ready')
        self.assertIn((1,'export_work.export'),[(l['count'],l['endpoint']) for l in ready['lines']])
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Für SAP bereite Rückblicke'],1)
        self.batch()
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Für SAP bereite Rückblicke'],0)
        self.document(rating='C')
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Für SAP bereite Rückblicke'],1)
