"""SAP observation/application separation and continuous dialogue regression cases."""
import io
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import pandas as pd
from tests import test_goal_workflow as fixtures
from tests import test_word_packages as old_fixtures
from tests import test_word_pdf_imports as pdf_fixtures
from webapp.db import init_db
from webapp.services import sap_staging as sap,part_responsibilities as parts,dialog_events,cycles,word_packages,word_dispatch
from webapp.services import sap_actions as actions
from webapp.services import word_pdf_imports as pdfs
from webapp.services.cockpit import cockpit_overview


class SapStagingTest(unittest.TestCase):
    setUp=fixtures.GoalWorkflowTest.setUp
    tearDown=fixtures.GoalWorkflowTest.tearDown

    def frame(self):return pd.read_excel(self.root/'sap.xlsx',dtype=object)

    def preview(self,frame,name='changed.xlsx'):
        path=self.root/name;frame.to_excel(path,index=False)
        return sap.stage(self.db,path,original_filename=name)

    def row(self,batch,pn='111113'):
        return self.db.execute('SELECT * FROM hr_sap_changes WHERE batch_id=? AND person_number=?',(batch,pn)).fetchone()

    def changed(self,*,field='OE Bez.',value='Neue OE',name='changed.xlsx'):
        frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113',field]=value
        return self.preview(frame,name)

    def take_over(self,batch,*,confirmed=False):
        """The takeover of the upload (``apply_clear``); returns the import id, or None when nothing was written."""
        return sap.apply_clear(self.db,batch,confirmed=confirmed).import_id

    def sent(self):
        """A sent package of another case: the cycle no longer follows the master data by itself (``cycle_follow``)."""
        other=self.db.execute('SELECT case_id,manager_pn FROM dialog_cases WHERE cycle_id=? AND case_id<>? ORDER BY id LIMIT 1',(self.cycle_id,self.case_id)).fetchone()
        with self.db:
            package=self.db.execute('''INSERT INTO word_dispatch_packages(export_id,cycle_id,manager_pn,stored_path,sha256,source_fingerprint,manifest_json,created_at)
                VALUES (?,?,?,?,?,?,?,?)''',('test-sent',self.cycle_id,other['manager_pn'],'nicht-vorhanden.zip','0'*64,'x',
                json.dumps({'manager_pn':other['manager_pn'],'documents':[{'case_id':other['case_id'],'kind':'review'}]}),'2026-11-01T10:00:00+00:00')).lastrowid
            self.db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,created_at,updated_at)
                VALUES (?,?,?,?,?,'sent_confirmed',?,?)''',(package,'hr@example.invalid','fk@example.invalid','Test','','2026-11-01T10:00:00+00:00','2026-11-01T10:00:00+00:00'))

    def manual(self,**updates):
        values=dict(employee_pn='111113',assignment_number='1',manager_pn='111116',event_type='interim',required_scope='review_only',
            review_year=2025,period_start='2025-03-01',period_end='2025-08-31',reason='Separates unterjähriges Gespräch bestätigt',cycle_id=self.cycle_id)
        values.update(updates)
        return dialog_events.create_manual_event(self.db,**values)

    def test_preview_does_not_mutate_live_data_and_duplicate_is_idempotent(self):
        tables=('employees','persons','employment_assignments','dialog_cases','dialog_events','document_obligations','sap_imports','reporting_lines')
        before={t:[tuple(r) for r in self.db.execute('SELECT * FROM '+t)] for t in tables}
        batch=self.changed()
        for t in tables:self.assertEqual(before[t],[tuple(r) for r in self.db.execute('SELECT * FROM '+t)])
        self.assertEqual(self.row(batch)['category'],'changed')
        self.assertEqual(sap.stage(self.db,self.root/'changed.xlsx',original_filename='renamed.xlsx'),batch)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_sap_batches').fetchone()[0],1)

    def test_missing_columns_rejected_before_preview_without_mutating_master_data(self):
        before=sap.snapshot(self.db,'111113')
        frame=self.frame().drop(columns=['ID_NO_ZERO','Ans.'])
        path=self.root/'incomplete.xlsx';frame.to_excel(path,index=False)
        response=self.client.post('/stammdaten/abgleich/upload',data={
            'csrf_token':self.csrf,'sap_file':(io.BytesIO(path.read_bytes()),path.name)},follow_redirects=True)
        self.assertEqual(response.status_code,200)
        self.assertIn('Pflichtspalten: ID_NO_ZERO, Ans.',response.text)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_sap_batches').fetchone()[0],0)
        self.assertEqual(sap.snapshot(self.db,'111113'),before)

    def test_column_aliases_and_empty_salutation_values_are_allowed(self):
        frame=self.frame().rename(columns={'Anredeschlüssel':'Anrede','Ans.':'Anstellung',
            'Dir. Vorgesetzter (PN)':'Dir. Vorgesetzter.1','BsGrd':'Beschäftigungsgrad'})
        batch=self.preview(frame)
        self.assertIsNotNone(batch)

    def test_old_incomplete_preview_requires_refresh_and_keeps_existing_salutation(self):
        with self.db:self.db.execute("UPDATE employees SET salutation='frau' WHERE pn='111113'")
        before=sap.snapshot(self.db,'111113')
        # One real change, so that the takeover writes and checks the source at all.
        incomplete=self.frame().drop(columns=['Anredeschlüssel'])
        incomplete.loc[incomplete['ID_NO_ZERO'].astype(str)=='111113','OE Bez.']='Neue OE'
        path=self.root/'old-incomplete.xlsx';incomplete.to_excel(path,index=False)
        batch=sap.stage(self.db,path,original_filename=path.name)
        # Emulate the saved state of an old preview that lacked column metadata.
        summary=json.loads(self.db.execute('SELECT summary_json FROM hr_sap_batches WHERE id=?',(batch,)).fetchone()[0])
        summary.pop('column_policy');summary.pop('missing_columns')
        with self.db:self.db.execute('UPDATE hr_sap_batches SET summary_json=? WHERE id=?',(json.dumps(summary),batch))
        with self.assertRaisesRegex(ValueError,'erneut hochladen'):self.take_over(batch)
        self.assertEqual(sap.snapshot(self.db,'111113'),before)
        self.assertEqual(sap.stage(self.db,path,original_filename=path.name),batch)
        row=self.row(batch)
        self.assertEqual(json.loads(row['after_json'])['person']['salutation'],'frau')
        # The missing column waits for the one confirmation of the file.
        result=sap.apply_clear(self.db,batch)
        self.assertEqual((result.outcome,result.stop),('stopped',('missing_columns',)))
        self.assertEqual(sap.snapshot(self.db,'111113'),before)
        self.take_over(batch,confirmed=True)
        after=sap.snapshot(self.db,'111113')
        self.assertEqual(after['person'],before['person'])
        self.assertEqual(after['employments'][0]['org_unit'],'Neue OE')

    def test_empty_salutation_changes_only_people_with_existing_value(self):
        with self.db:self.db.execute("UPDATE employees SET salutation='frau' WHERE pn='111113'")
        frame=self.frame();frame['Anredeschlüssel']=None
        batch=self.preview(frame)
        self.assertEqual(self.row(batch)['category'],'changed')
        self.assertEqual(self.row(batch,'111115')['category'],'unchanged')

    def test_partial_application_preserves_missing_people_cases_and_history(self):
        self.sent()
        # A new OE and a new entry date: the date is a structural change, so a follow-up opens (``sap_rules``).
        frame=self.frame();frame=frame[frame['ID_NO_ZERO'].astype(str)=='111113'].copy();frame['OE Bez.']='Neue OE';frame['Eintritt']='2020-05-04'
        cases=[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')]
        active=[tuple(r) for r in self.db.execute("SELECT pn,active FROM employees WHERE pn<>'111113'")]
        old=parts.resolve(self.db,self.case_id)
        # Everyone else is missing from the file: the takeover waits for the one confirmation.
        batch=self.preview(frame);self.assertIsNone(self.take_over(batch))
        imported=self.take_over(batch,confirmed=True)
        self.assertIsNotNone(imported);self.assertEqual(self.db.execute("SELECT org_unit FROM employees WHERE pn='111113'").fetchone()[0],'Neue OE')
        self.assertEqual(cases,[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')])
        self.assertEqual(active,[tuple(r) for r in self.db.execute("SELECT pn,active FROM employees WHERE pn<>'111113'")])
        self.assertEqual(parts.resolve(self.db,self.case_id)['form_org_unit'],old['form_org_unit'])
        self.assertEqual(self.db.execute('SELECT origin FROM hr_part_responsibilities WHERE obligation_id=?',(old['obligation_id'],)).fetchone()[0],'preserved')
        self.assertEqual(cycles.synchronize_cycle_with_import(self.db,cycle_id=self.cycle_id,sap_import_id=imported)['deactivated'],0)
        self.assertEqual(self.row(batch)['followup_status'],'open')
        init_db(self.db)
        self.assertEqual(cases,[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')])
        self.assertIn('kein vollständiger',self.db.execute('SELECT warnings_json FROM sap_imports WHERE id=?',(imported,)).fetchone()[0].lower())

    def test_takeover_lets_a_cycle_without_dispatch_follow(self):
        old=self.db.execute('SELECT manager_pn FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0]
        batch=self.changed(field='Dir. Vorgesetzter (PN)',value='111114');self.take_over(batch)
        self.assertNotEqual(old,'111114')
        self.assertEqual(self.db.execute('SELECT active FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],0)
        active=self.db.execute("SELECT manager_pn FROM dialog_cases WHERE employee_pn='111113' AND active=1 AND cycle_id=?",(self.cycle_id,)).fetchall()
        self.assertEqual([r[0] for r in active],['111114'])
        self.assertEqual({r['manager_pn'] for r in self.db.execute("SELECT manager_pn FROM hr_resolved_obligations WHERE employee_pn='111113' AND active=1")},{'111114'})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM audit_log WHERE action='cycle_followed'").fetchone()[0],1)

    def test_manual_responsibility_survives_sap_manager_change_without_false_dates(self):
        parts.assign(self.db,self.case_id,kind='review',manager_pn='111114',form_org_source='manager',period_start='2025-01-01',period_end='2025-08-31',expected_revision=0,reason='Bisherige Führungskraft bleibt für Rückblick zuständig')
        original=dict(self.db.execute('SELECT * FROM hr_part_responsibilities').fetchone())
        batch=self.changed(field='Dir. Vorgesetzter (PN)',value='111114');imported=self.take_over(batch)
        self.assertEqual(original,dict(self.db.execute('SELECT * FROM hr_part_responsibilities WHERE obligation_id=?',(original['obligation_id'],)).fetchone()))
        dates=self.db.execute('SELECT valid_from,valid_to FROM manager_assignments WHERE sap_import_id=?',(imported,)).fetchall()
        self.assertTrue(dates);self.assertTrue(all(tuple(r)==('','') for r in dates))
        self.assertEqual(parts.resolve(self.db,self.case_id,'outlook')['manager_pn'],'111116')

    def test_conflicting_manager_and_dates_cannot_be_applied_but_other_people_can(self):
        frame=self.frame();copy=frame[frame['ID_NO_ZERO'].astype(str)=='111113'].copy();copy['Dir. Vorgesetzter (PN)']='111114'
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111115','OE Bez.']='Neue OE'
        frame=pd.concat([frame,copy],ignore_index=True);batch=self.preview(frame)
        self.assertEqual(self.row(batch)['category'],'conflict')
        before=self.db.execute("SELECT * FROM employees WHERE pn='111113'").fetchone()
        self.assertIsNotNone(self.take_over(batch))
        self.assertEqual(self.row(batch)['data_status'],'pending')
        self.assertEqual(self.row(batch,'111115')['data_status'],'applied')
        self.assertEqual(self.db.execute("SELECT org_unit FROM employees WHERE pn='111115'").fetchone()[0],'Neue OE')
        self.assertEqual(tuple(before),tuple(self.db.execute("SELECT * FROM employees WHERE pn='111113'").fetchone()))
        next_batch=self.changed(field='Eintritt',value='kein Datum',name='invalid.xlsx')
        self.assertEqual(self.row(next_batch)['category'],'conflict')

    def test_missing_assignment_is_retained_during_other_changes(self):
        frame=self.frame();copy=frame[frame['ID_NO_ZERO'].astype(str)=='111113'].copy();copy['Ans.']='2';copy['OE Bez.']='Zweite OE'
        batch=self.preview(pd.concat([frame,copy],ignore_index=True));self.take_over(batch)
        second=self.changed(name='second.xlsx');self.take_over(second)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM employment_assignments WHERE person_number='111113'").fetchone()[0],2)
        self.assertEqual(sap.snapshot(self.db,'111113')['employments'][1]['org_unit'],'Zweite OE')

    def test_unformatted_numeric_dates_require_clarification(self):
        before=sap.snapshot(self.db,'111113')
        for index,value in enumerate((45292,45292.5,True)):
            with self.subTest(value=value):
                batch=self.changed(field='Eintritt',value=value,name=f'numeric-date-{index}.xlsx')
                self.assertEqual(self.row(batch)['category'],'conflict')
                self.assertIn('Ungültiges Datum: Eintritt',self.row(batch)['issues_json'])
                self.take_over(batch)
                self.assertEqual(self.row(batch)['data_status'],'pending')
                self.assertEqual(sap.snapshot(self.db,'111113'),before)
        batch=self.changed(field='Eintritt',value=pd.Timestamp('2025-03-01'),name='calendar-date.xlsx')
        self.assertEqual(self.row(batch)['category'],'changed')
        self.take_over(batch)
        self.assertEqual(sap.snapshot(self.db,'111113')['employments'][0]['entry_date'],'2025-03-01')

    def test_stale_comparison_is_compared_afresh_and_audits_prior_basis(self):
        self.sent()  # a cycle with a dispatch: the follow-up does not settle by following
        batch=self.changed();row=self.row(batch)
        with self.db:self.db.execute("UPDATE employees SET email='changed@example.invalid' WHERE pn='111113'")
        current=sap.snapshot(self.db,'111113')
        result=sap.apply_clear(self.db,batch)
        self.assertEqual((result.outcome,result.recompared),('applied',1))
        decisions=self.db.execute('SELECT action,details_json FROM hr_sap_decisions WHERE change_id=? ORDER BY id',(row['id'],)).fetchall()
        self.assertEqual([d['action'] for d in decisions],['auto_recompare','auto_apply'])
        audit=json.loads(decisions[0]['details_json'])
        self.assertEqual((audit['before'],audit['current']),(json.loads(row['before_json']),current))
        self.assertEqual(json.loads(decisions[1]['details_json'])['before'],current)

    def test_transaction_failure_keeps_all_selected_people_unmodified(self):
        batch=self.changed();before=sap.snapshot(self.db,'111113')
        with patch('webapp.services.sap_staging.write_person',side_effect=OSError('Test: nicht gespeichert')):
            with self.assertRaises(OSError):self.take_over(batch)
        self.assertEqual(sap.snapshot(self.db,'111113'),before)
        self.assertEqual(self.row(batch)['data_status'],'pending')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_part_responsibilities').fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM sap_imports').fetchone()[0],1)

    def test_repeated_application_and_unchanged_manual_difference_create_no_duplicate_work(self):
        self.sent()  # a cycle with a dispatch: the follow-up does not settle by following
        # A manager change opens a follow-up (``sap_rules``); a new OE alone would not.
        batch=self.changed(field='Dir. Vorgesetzter (PN)',value='111114');self.take_over(batch)
        self.assertEqual(self.row(batch)['followup_status'],'open')
        count=self.db.execute('SELECT COUNT(*) FROM sap_imports').fetchone()[0]
        self.assertIsNone(self.take_over(batch));self.assertEqual(self.db.execute('SELECT COUNT(*) FROM sap_imports').fetchone()[0],count)
        frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','Dir. Vorgesetzter (PN)']='111114';frame['Unverwendete Exportnotiz']='anderer Dateicontainer'
        next_batch=self.preview(frame,'repeated.xlsx')
        self.assertEqual(next_batch,batch)
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111115','OE Bez.']='Weitere Änderung'
        next_batch=self.preview(frame,'other-person.xlsx')
        self.assertEqual(self.row(next_batch)['category'],'unchanged')
        self.take_over(next_batch)
        self.assertEqual(self.row(next_batch)['data_status'],'applied')
        # The still-open earlier consequence remains visible; unchanged input
        # must neither duplicate nor silently close that work.
        self.assertEqual(self.row(batch)['followup_status'],'open')
        self.assertIsNone(self.row(batch)['superseded_by'])

    def test_missing_person_retention_is_audited_and_not_an_exit(self):
        frame=self.frame();frame=frame[frame['ID_NO_ZERO'].astype(str)!='111113'];batch=self.preview(frame);row=self.row(batch)
        self.assertEqual(row['category'],'missing')
        result=actions.decide(self.db,'missing',[actions.Entry(row['id'],row['revision'],'stay')])
        self.assertEqual(result.decided,1)
        self.assertEqual(self.db.execute("SELECT active FROM employees WHERE pn='111113'").fetchone()[0],1)
        self.assertEqual(self.row(batch)['data_status'],'retained')
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_sap_decisions WHERE change_id=? AND action='missing_stay'",(row['id'],)).fetchone()[0],1)

    def test_manual_dialog_after_closed_campaign_is_operational_and_repeat_safe(self):
        with self.db:self.db.execute("UPDATE cycles SET status='abgeschlossen' WHERE id=?",(self.cycle_id,))
        previous=[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')]
        event=self.manual();self.assertEqual(self.manual(),event)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],len(previous)+1)
        self.assertEqual(self.db.execute('SELECT status FROM cycles WHERE id=?',(self.cycle_id,)).fetchone()[0],'abgeschlossen')
        for row in previous:self.assertEqual(row,tuple(self.db.execute('SELECT * FROM dialog_cases WHERE id=?',(row[0],)).fetchone()))
        path,manifest=word_packages.create_word_package(self.db,cycle_id=self.cycle_id,manager_pn='111116',case_id=event,template_paths=self.paths,output_dir=self.root/'manual-output')
        self.assertEqual(manifest['documents'][0]['period_start'],'2025-03-01')
        with ZipFile(path) as archive:self.assertTrue(archive.testzip() is None)
        self.assertEqual(self.db.execute('SELECT sap_leading FROM dialog_events WHERE event_id=?',(event,)).fetchone()[0],0)
        path=pdf_fixtures.sample_pdf(self.root/'return.pdf',kind='review',year=2025)
        incoming=pdfs.stage_pdf(self.db,path,filename=path.name,directory=self.root/'intake')[0]
        reviewed=pdf_fixtures.WordPdfImportsTest.reviewed(self,incoming)
        reviewed.pop('scope')  # The existing manual event supplies its scope.
        doc=pdfs.confirm_import(self.db,incoming,reviewed=reviewed,assignment='1',case_id=event,historical=False,reason='Unterjährigen Rücklauf am Original und Zeitraum geprüft')
        self.assertEqual(self.db.execute('SELECT case_id FROM official_documents WHERE id=?',(doc,)).fetchone()[0],event)

    def test_manual_event_without_cycle_creates_only_requested_case(self):
        count=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        event=self.manual(cycle_id=None,review_year=2027,period_start='2027-01-01',period_end='2027-06-30')
        row=self.db.execute('SELECT cycle_id,legacy_case_id FROM dialog_events WHERE event_id=?',(event,)).fetchone()
        self.assertIsNotNone(row['cycle_id']);self.assertEqual(row['legacy_case_id'],event)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],count+1)
        self.assertEqual(self.db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_multiple_conversations_have_distinct_word_filenames(self):
        self.manual();self.manual(period_start='2025-09-01',period_end='2025-12-31')
        path,manifest=word_packages.create_word_package(self.db,cycle_id=self.cycle_id,manager_pn='111116',template_paths=self.paths,output_dir=self.root/'combined')
        names=[d['filename'] for d in manifest['documents']]
        self.assertEqual(len(names),len(set(names)))
        with ZipFile(path) as archive:self.assertEqual(len(archive.namelist()),len(set(archive.namelist())))

    def test_routes_protect_mutations_show_preview_and_keep_filters(self):
        self.assertEqual(self.client.get('/stammdaten').status_code,302)
        data=(self.root/'sap.xlsx').read_bytes()
        self.assertEqual(self.client.post('/stammdaten/abgleich/upload',data={'sap_file':(io.BytesIO(data),'sap.xlsx')}).status_code,400)
        response=self.client.post('/stammdaten/abgleich/upload',data={'csrf_token':self.csrf,'sap_file':(io.BytesIO(data),'sap.xlsx')},follow_redirects=True)
        # The upload takes over what is clear; this export holds no new or changed row.
        self.assertEqual(response.status_code,200);self.assertIn('es wurde nichts übernommen',response.text)
        batch=self.changed();row=self.row(batch)
        response=self.client.get(f"/stammdaten/abgleich/person/{row['id']}?back=/stammdaten/abgleich?kind=changed%26q=111113")
        self.assertEqual(response.status_code,200);self.assertIn('kind=changed&amp;q=111113',response.text)
        self.assertTrue(any(t['target']=='sap_preview' for t in cockpit_overview(self.db)['tasks']))
        self.assertEqual(self.client.post(f"/stammdaten/abgleich/{batch}/bestaetigen").status_code,400)
        response=self.client.post(f"/stammdaten/abgleich/{batch}/bestaetigen",data={'csrf_token':self.csrf},follow_redirects=True)
        self.assertEqual(response.status_code,200);self.assertIn('Datei übernommen',response.text)
        self.assertEqual(self.row(batch)['data_status'],'applied')

    def test_legacy_import_service_cannot_bypass_preview(self):
        from webapp.services.sap_import import import_sap_workbook
        with self.assertRaisesRegex(ValueError,'Vorschau'):import_sap_workbook(self.db,self.root/'sap.xlsx',original_filename='sap.xlsx',stored_filename='sap.xlsx')

    def test_original_change_blocks_application(self):
        batch=self.changed();(self.root/'changed.xlsx').write_bytes(b'changed after preview')
        with self.assertRaisesRegex(ValueError,'Originaldatei fehlt oder wurde verändert'):self.take_over(batch)
        self.assertEqual(self.row(batch)['data_status'],'pending')

    def test_exact_reupload_restores_missing_original_without_duplicate(self):
        batch=self.changed();source=self.root/'changed.xlsx';contents=source.read_bytes();source.unlink()
        restored=self.root/'restored.xlsx';restored.write_bytes(contents)
        self.assertEqual(sap.stage(self.db,restored,original_filename='restored.xlsx'),batch)
        self.assertEqual(self.db.execute('SELECT stored_path FROM hr_sap_batches WHERE id=?',(batch,)).fetchone()[0],str(restored.resolve()))
        self.assertIsNotNone(self.take_over(batch))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM audit_log WHERE action='sap_original_restored'").fetchone()[0],1)

    def test_conflicting_org_units_are_not_silently_reduced_to_first_row(self):
        frame=self.frame();copy=frame[frame['ID_NO_ZERO'].astype(str)=='111113'].copy();copy['OE Bez.']='Widersprechende OE'
        batch=self.preview(pd.concat([frame,copy],ignore_index=True))
        self.assertEqual(self.row(batch)['category'],'conflict')
        before=sap.snapshot(self.db,'111113')
        self.take_over(batch)
        self.assertEqual(self.row(batch)['data_status'],'pending')
        self.assertEqual(sap.snapshot(self.db,'111113'),before)

    def test_years_and_manual_submission_are_visible_without_reopening(self):
        with self.db:self.db.execute("UPDATE cycles SET status='abgeschlossen' WHERE id=?",(self.cycle_id,))
        response=self.client.get('/dialoge')
        self.assertEqual(response.status_code,200);self.assertIn('Alle Durchläufe',response.text)
        self.assertIn('csrf_token',response.text)
        # The former list of imported files is part of the comparison.
        self.assertTrue(self.client.get('/stammdaten?history=yes').location.endswith('/stammdaten/abgleich'))
        self.assertEqual(self.client.get('/stammdaten?history=yes',follow_redirects=True).status_code,200)
        self.assertEqual(self.client.post('/dialog-events',data={}).status_code,400)

    def test_new_migration_preserves_case_references_and_foreign_keys(self):
        import webapp.migrations as migrations
        old=old_fixtures.WordPackagesTest();old.setUp()
        try:
            directory=Path(migrations.__file__).with_suffix('')
            with patch.object(migrations.Path,'glob',return_value=sorted(directory.glob('00[123]*.sql'))):migrations.migrate(old.db)
            incoming=pdfs.stage_pdf(old.db,pdf_fixtures.sample_pdf(old.root/'old.pdf',kind='review',year=2025),filename='old.pdf',directory=old.root/'intake')[0]
            reviewed=pdf_fixtures.WordPdfImportsTest.reviewed(old,incoming)
            doc=pdfs.confirm_import(old.db,incoming,reviewed=reviewed,assignment='1',case_id=old.case_id,historical=False,reason='Bestehender Rücklauf vor Migration geprüft')
            tables=('dialog_cases','dialog_events','document_obligations','official_documents','word_pdf_imports')
            before={t:[tuple(r) for r in old.db.execute('SELECT * FROM '+t)] for t in tables}
            with old.db:old.db.execute("UPDATE sqlite_sequence SET seq=10000 WHERE name='dialog_cases'")
            migrations.migrate(old.db);init_db(old.db)
            for table,rows in before.items():self.assertEqual(rows,[tuple(r) for r in old.db.execute('SELECT * FROM '+table)])
            self.assertEqual(old.db.execute('PRAGMA foreign_keys').fetchone()[0],1)
            self.assertEqual(old.db.execute('PRAGMA foreign_key_check').fetchall(),[])
            self.assertEqual(old.db.execute("SELECT seq FROM sqlite_sequence WHERE name='dialog_cases'").fetchone()[0],10000)
            self.assertIsNotNone(old.db.execute('SELECT * FROM official_documents WHERE id=?',(doc,)).fetchone())
        finally:old.tearDown()


if __name__=='__main__':unittest.main()
