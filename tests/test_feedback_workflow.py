"""Feedback release with synthetic originals and a local robot test folder."""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch
from pypdf import PdfReader
from tests import test_goal_workflow as fixtures
from tests.test_word_feedback import feedback_pdf
from tests.e2_pdf_factory import form_pdf
from webapp.services import feedback_workflow as flow,word_feedback,word_pdf_imports as pdfs,year_end,case_requirements,part_responsibilities as parts


class FeedbackWorkflowTest(unittest.TestCase):
    setUp=fixtures.GoalWorkflowTest.setUp
    tearDown=fixtures.GoalWorkflowTest.tearDown

    def incoming(self,name='Person Eins',pn='111116',filename='Feedback.pdf'):
        path=feedback_pdf(self.root/'input.pdf',name=name,pn=pn)
        return pdfs.stage_pdf(self.db,path,filename=filename,directory=self.root/'queue')[0]

    def confirm(self,id,pn='111116'):
        word_feedback.confirm_feedback(self.db,id,cycle_id=self.cycle_id,manager_pn=pn,fields={},handoff_dir=self.root/'robot',archive_dir=self.root/'archive')
        self.db.commit()

    def add(self,name='Person Eins',pn='111116',filename='Feedback.pdf'):
        id=self.incoming(name,pn,filename);self.confirm(id,pn);return id

    def collection(self,pn='111116'):
        return next(g for g in flow.collections(self.db,self.cycle_id) if g['manager_pn']==pn)

    def prepare(self,mode='individual',pn='111116',key='action',reason='Durchlauf für Feedbacks freigegeben'):
        p=flow.plan(self.db,self.cycle_id,mode=mode,manager_pn=pn,reason=reason)
        return flow.prepare(self.db,self.cycle_id,mode=mode,manager_pn=pn,reason=reason,expected=p['fingerprint'],request_key=key,handoff_dir=self.root/'robot',archive_dir=self.root/'archive')

    def jobs(self):return self.db.execute('SELECT * FROM hr_feedback_handoffs ORDER BY bundle_id').fetchall()

    def expect_eight(self,pn):
        template=dict(self.db.execute('SELECT * FROM dialog_cases WHERE cycle_id=? AND manager_pn=? LIMIT 1',(self.cycle_id,pn)).fetchone());template.pop('id')
        current=self.collection(pn)['expected']
        for n in range(current,8):
            num=str(880000+int(pn[-1])*100+n)
            emp=dict(self.db.execute('SELECT * FROM employees WHERE pn=?',(template['employee_pn'],)).fetchone());emp.update(pn=num,first_name='Fiktiv',last_name=str(n))
            self.db.execute(f"INSERT INTO employees({','.join(emp)}) VALUES ({','.join('?' for _ in emp)})",tuple(emp.values()))
            row={**template,'case_id':'synthetic-'+num,'employee_pn':num}
            self.db.execute(f"INSERT INTO dialog_cases({','.join(row)}) VALUES ({','.join('?' for _ in row)})",tuple(row.values()))
            sap=self.db.execute('SELECT sap_import_id FROM cycles WHERE id=?',(self.cycle_id,)).fetchone()[0]
            self.db.execute('INSERT INTO reporting_lines(sap_import_id,employee_pn,employment_assignment,manager_pn) VALUES (?,?,?,?)',(sap,num,template['employment_assignment'],pn))
        self.db.commit()

    def test_eight_of_eight_but_not_five_of_eight_is_bulk_released(self):
        self.expect_eight('111116');self.expect_eight('111117')
        for i in range(8):self.add('Person '+str(i),'111116')
        for i in range(5):self.add('Andere '+str(i),'111117')
        before=self.db.total_changes;p=flow.plan(self.db,self.cycle_id,mode='complete')
        self.assertEqual([g['manager_pn'] for g in p['groups']],['111116']);self.assertEqual(self.db.total_changes,before)
        a=self.prepare(mode='complete');self.assertEqual(len(self.jobs()),1)
        self.assertEqual(self.collection('111116')['bundled'],8);self.assertEqual(self.collection('111117')['count'],5)
        flow.resume(self.db,a);self.assertEqual(self.jobs()[0]['status'],'staged')
        b=self.db.execute('SELECT * FROM feedback_bundles').fetchone();self.assertEqual(len(PdfReader(b['stored_path']).pages),9)

    def test_partial_individual_then_sixth_only_bundles_the_new_original(self):
        self.expect_eight('111116')
        for i in range(5):self.add('Person '+str(i))
        a=self.prepare();flow.resume(self.db,a)
        late=self.add('Person Sechs')
        self.assertEqual((self.collection()['total'],self.collection()['bundled'],self.collection()['count']),(6,5,1))
        self.assertIsNone(self.db.execute('SELECT bundle_id FROM word_feedback_submissions WHERE import_id=?',(late,)).fetchone()[0])
        b=self.prepare(key='next');flow.resume(self.db,b)
        bundles=self.db.execute('SELECT * FROM feedback_bundles ORDER BY id').fetchall()
        self.assertEqual([r['submission_count'] for r in bundles],[5,1]);self.assertTrue(all(r['filename'].endswith('_111116.pdf') for r in bundles))
        self.assertIn('Nachtrag_02',bundles[1]['filename'])
        flow.resume(self.db,a);flow.resume(self.db,b);self.assertEqual(len(list((self.root/'robot').glob('*.pdf'))),2)

    def test_names_are_only_an_estimate_missing_names_are_accepted(self):
        first=self.add('Gleicher Name')
        id=self.incoming('Gleicher Name',filename='Zweite_Fassung.pdf')
        if id==first:
            path=feedback_pdf(self.root/'different.pdf',name='Gleicher Name',text='Andere Antwort')
            id=pdfs.stage_pdf(self.db,path,filename='Zweite_Fassung.pdf',directory=self.root/'queue')[0]
        self.confirm(id)
        self.add('',filename='Unbeschriftet.pdf')
        g=self.collection();self.assertEqual(g['total'],3);self.assertEqual(g['respondents'],2)
        original=Path(self.db.execute('SELECT stored_path FROM word_pdf_imports WHERE id=?',(first,)).fetchone()[0])
        self.assertEqual(pdfs.stage_pdf(self.db,original,filename='Anderer_Name_Feedback.pdf',directory=self.root/'queue'),(first,True))
        a=self.prepare();flow.resume(self.db,a);self.assertEqual(self.collection()['bundled'],3)

    def test_close_all_then_late_feedbacks_are_individual_unchanged_pdfs(self):
        self.add('Erster');a=self.prepare(mode='close');flow.resume(self.db,a)
        self.assertEqual(self.db.execute('SELECT status FROM hr_feedback_closures').fetchone()[0],'closed')
        one=self.add('Nachsendung Eins');two=self.add('Nachsendung Zwei','111117')
        jobs=self.jobs();self.assertEqual([j['kind'] for j in jobs],['bundle','single','single'])
        for id in [one,two]:
            r=self.db.execute('''SELECT h.bundle_id,h.target_path,w.stored_path FROM hr_feedback_handoffs h JOIN word_feedback_submissions s ON s.bundle_id=h.bundle_id JOIN word_pdf_imports w ON w.id=s.import_id WHERE s.import_id=?''',(id,)).fetchone()
            flow.publish(self.db,r['bundle_id']);self.assertEqual(Path(r['target_path']).read_bytes(),Path(r['stored_path']).read_bytes())
            self.assertRegex(Path(r['target_path']).name,r'_\d+\.pdf$')
        source=self.db.execute('SELECT stored_path FROM word_pdf_imports WHERE id=?',(one,)).fetchone()[0]
        self.assertEqual(pdfs.stage_pdf(self.db,Path(source),filename='Renamed_Feedback.pdf',directory=self.root/'queue'),(one,True))
        self.assertEqual(len(self.jobs()),3)

    def test_empty_global_close_also_applies_to_manager_without_previous_feedback(self):
        a=self.prepare(mode='close');flow.resume(self.db,a)
        id=self.add('Erstes spätes Feedback','111118')
        self.assertEqual(self.jobs()[0]['kind'],'single');self.assertIsNotNone(self.db.execute('SELECT bundle_id FROM word_feedback_submissions WHERE import_id=?',(id,)).fetchone()[0])

    def test_batch_resume_does_not_recopy_already_consumed_file(self):
        self.add('A');self.add('B','111117');a=self.prepare(mode='close')
        original=flow.os.link;calls=0
        def partial(src,target):
            nonlocal calls
            calls+=1
            if calls==2:raise OSError('Roboterordner vorübergehend gesperrt')
            original(src,target)
        with patch.object(flow.os,'link',side_effect=partial):flow.resume(self.db,a)
        self.assertEqual([j['status'] for j in self.jobs()],['staged','failed'])
        Path(self.jobs()[0]['target_path']).unlink()
        flow.resume(self.db,a)
        self.assertFalse(Path(self.jobs()[0]['target_path']).exists())
        self.assertEqual([j['status'] for j in self.jobs()],['staged','staged'])
        self.assertEqual(self.db.execute('SELECT status FROM hr_feedback_closures').fetchone()[0],'closed')

    def test_crash_after_publish_requires_external_check_before_retry(self):
        self.add();a=self.prepare();job=self.jobs()[0];original=flow.os.link
        def crash(src,target):original(src,target);raise KeyboardInterrupt('Synthetischer Prozessabbruch')
        with patch.object(flow.os,'link',side_effect=crash),self.assertRaises(KeyboardInterrupt):flow.publish(self.db,job['bundle_id'])
        self.assertEqual(self.jobs()[0]['status'],'processing')
        Path(job['target_path']).unlink()  # Simulate the robot already consuming it.
        with self.assertRaisesRegex(ValueError,'unklar'):flow.publish(self.db,job['bundle_id'])
        flow.resolve(self.db,job['bundle_id'],outcome='staged',reason='Roboterprotokoll belegt Übernahme',checked=True)
        flow.resume(self.db,a);self.assertFalse(Path(job['target_path']).exists())
        self.assertEqual(self.jobs()[0]['status'],'staged')

    def test_target_collision_is_not_overwritten_and_manual_retry_requires_absence(self):
        self.add();a=self.prepare();job=self.jobs()[0];target=Path(job['target_path']);target.parent.mkdir();target.write_bytes(b'andere Datei')
        flow.resume(self.db,a);self.assertEqual(target.read_bytes(),b'andere Datei');self.assertEqual(self.jobs()[0]['status'],'uncertain')
        with self.assertRaises(ValueError):flow.resolve(self.db,job['bundle_id'],outcome='retry',reason='prüfen',checked=True)
        target.unlink();flow.resume(self.db,a);self.assertFalse(target.exists())
        flow.resolve(self.db,job['bundle_id'],outcome='retry',reason='Keine Übergabe im Roboterprotokoll; fremde Datei geklärt',checked=True)
        flow.resume(self.db,a);self.assertEqual(self.jobs()[0]['status'],'staged')

    def test_template_stale_collection_replay_and_no_reclose(self):
        self.add();p=flow.plan(self.db,self.cycle_id,mode='close',reason='Abschluss')
        self.add('Neue Person')
        with self.assertRaisesRegex(ValueError,'geändert'):
            flow.prepare(self.db,self.cycle_id,mode='close',reason='Abschluss',expected=p['fingerprint'],request_key='stale',handoff_dir=self.root/'robot',archive_dir=self.root/'archive')
        self.assertIsNone(self.db.execute('SELECT * FROM hr_feedback_closures').fetchone())
        p=flow.plan(self.db,self.cycle_id,mode='close',reason='Abschluss')
        kw=dict(mode='close',reason='Abschluss',expected=p['fingerprint'],request_key='once',handoff_dir=self.root/'robot',archive_dir=self.root/'archive')
        a=flow.prepare(self.db,self.cycle_id,**kw);self.assertEqual(flow.prepare(self.db,self.cycle_id,**kw),a)
        with self.assertRaises(ValueError):flow.plan(self.db,self.cycle_id,mode='close',reason='Anderer Abschluss')
        self.assertEqual(len(self.jobs()),1)

    def test_corrupt_archive_does_not_publish_and_archive_survives_robot_removal(self):
        self.add();a=self.prepare();j=self.jobs()[0]
        archive=Path(self.db.execute('SELECT stored_path FROM word_feedback_bundle_archives WHERE bundle_id=?',(j['bundle_id'],)).fetchone()[0]);original=archive.read_bytes();archive.write_bytes(b'bad')
        flow.resume(self.db,a);self.assertEqual(self.jobs()[0]['status'],'failed');self.assertFalse(Path(j['target_path']).exists())
        archive.write_bytes(original);flow.resume(self.db,a);Path(j['target_path']).unlink()
        self.assertEqual(self.client.get(f"/feedback-bundles/{j['bundle_id']}/download").data,original)

    def test_http_csrf_session_bound_preview_and_idempotent_apply(self):
        self.add();url=f'/arbeit/jahresabschluss/{self.cycle_id}/feedback'
        before=self.db.total_changes;self.assertEqual(self.client.get(url).status_code,200);self.assertEqual(self.db.total_changes,before)
        self.assertEqual(self.client.post(url,data={'mode':'complete'}).status_code,400)
        response=self.client.post(url,data={'csrf_token':self.csrf,'mode':'individual','manager_pn':'111116'})
        token=re.search(r'name="review_token" value="([^"]+)"',response.text)[1]
        other=self.app.test_client();other.get(url)
        with other.session_transaction() as s:csrf=s['goal_csrf']
        denied=other.post(url,data={'csrf_token':csrf,'action':'apply','checked':'yes','review_token':token});self.assertIn('anderen Sitzung',denied.text)
        response=self.client.post(url,data={'csrf_token':self.csrf,'action':'apply','checked':'yes','review_token':token})
        self.assertEqual(response.status_code,302);self.assertIn('Feedbackübergaben',self.client.get(response.location).text)
        self.client.post(url,data={'csrf_token':self.csrf,'action':'apply','checked':'yes','review_token':token});self.assertEqual(len(self.jobs()),1)

    def test_waiver_oe_filter_keeps_other_part_and_its_reminder(self):
        self.app.config['HR_RETURN_AUTOMATION']=True
        path=form_pdf(self.root/'waiver.pdf',conducted='Nein',rating='',blank_optional=True)
        pdfs.stage_pdf(self.db,path,filename='Rueckblick.pdf',directory=self.root/'queue',auto_handoff_dir=self.root/'robot')
        for kind,unit in [('review','A'),('outlook','B')]:
            p=parts.resolve(self.db,self.case_id,kind)
            with self.db:self.db.execute('''INSERT INTO hr_part_responsibilities(obligation_id,manager_pn,form_org_source,form_org_unit,period_start,period_end,revision,reason,updated_at)
                VALUES (?,?,'employee',?,?,?,1,'OE fachlich geprüft','2026-12-07')''',(p['obligation_id'],p['manager_pn'],unit,p['period_start'],p['period_end']))
        value=year_end.listing(self.db,self.cycle_id,org_unit='A',state='waiver')
        self.assertEqual(value['total'],1);self.assertEqual(len(value['rows'][0]['parts']),2)
        self.assertEqual(value['counts']['waived'],1);self.assertEqual(value['counts']['expected'],0)
        page=self.client.get(f'/arbeit/jahresabschluss/{self.cycle_id}?org_unit=A&state=waiver')
        self.assertEqual(page.status_code,200);self.assertIn('Verzicht – nicht durchgeführt',page.text);self.assertIn('PDF ausstehend',page.text);self.assertIn('Erinnerung prüfen',page.text)
        self.assertIn('Weiterer Teil ausserhalb des OE-Filters',page.text)

    def test_explicit_requirement_waiver_is_not_a_submitted_conversation_waiver(self):
        proposal=dict(action='waive',reason='Ausblick entfällt',effective_date='2026-12-07')
        p=case_requirements.plan(self.db,self.case_id,'outlook',**proposal)
        case_requirements.apply(self.db,self.case_id,'outlook',**proposal,expected=p['fingerprint'],request_key='waive')
        result=year_end.listing(self.db,self.cycle_id,state='waiver')
        self.assertEqual(result['total'],0)
        all_cases=year_end.listing(self.db,self.cycle_id)
        self.assertTrue(all_cases['counts']['open']>0)

    def test_late_http_confirmation_queues_and_publishes_after_release(self):
        a=self.prepare(mode='close');flow.resume(self.db,a)
        id=self.incoming('Spätes Feedback')
        url=f'/feedback-imports/{id}'
        response=self.client.post(url,data={'csrf_token':self.csrf,'revision':'0','cycle_id':self.cycle_id,'manager_pn':'111116','checked':'yes'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.jobs()[0]['status'],'staged');self.assertEqual(self.jobs()[0]['kind'],'single')
        self.client.post(url,data={'csrf_token':self.csrf,'revision':'0','cycle_id':self.cycle_id,'manager_pn':'111116','checked':'yes'})
        self.assertEqual(len(self.jobs()),1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def test_pending_handoff_is_visible_to_year_end_worklist_and_ledger(self):
        from webapp.services import hr_workflow,hr_views,export_closure_views
        self.add();a=self.prepare()
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Offene Feedbackübergaben'],1)
        rows=hr_views.handoffs(self.db,state='open')['rows'];self.assertTrue(any(r['target']=='feedback_bundle' and r['complete']==0 for r in rows))
        self.assertIn('Feedbackübergabe fortsetzen',self.client.get('/arbeit?kind=Feedback').text)
        before=export_closure_views.closure_plan(self.db,self.cycle_id)['fingerprint']
        flow.resume(self.db,a)
        self.assertNotEqual(export_closure_views.closure_plan(self.db,self.cycle_id)['fingerprint'],before)
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Offene Feedbackübergaben'],0)

    def test_unassigned_feedback_does_not_block_other_collections_or_stale_individual_preview(self):
        self.add();p=flow.plan(self.db,self.cycle_id,mode='individual',manager_pn='111116')
        self.incoming('Unklar','999999')
        self.add('Andere Sammlung','111117')
        action=flow.prepare(self.db,self.cycle_id,mode='individual',manager_pn='111116',expected=p['fingerprint'],request_key='independent',handoff_dir=self.root/'robot',archive_dir=self.root/'archive')
        flow.resume(self.db,action);self.assertEqual(self.collection()['bundled'],1);self.assertEqual(self.collection('111117')['count'],1)
        page=self.client.get(f'/arbeit/jahresabschluss/{self.cycle_id}/feedback')
        self.assertIn('1 ungeprüfte Feedbacks',page.text)

    def test_changed_original_prevents_release_without_half_closure_or_external_copy(self):
        id=self.add();p=flow.plan(self.db,self.cycle_id,mode='close',reason='Abschluss')
        path=Path(self.db.execute('SELECT stored_path FROM word_pdf_imports WHERE id=?',(id,)).fetchone()[0]);path.write_bytes(b'changed')
        with self.assertRaises(ValueError):flow.prepare(self.db,self.cycle_id,mode='close',reason='Abschluss',expected=p['fingerprint'],request_key='bad',handoff_dir=self.root/'robot',archive_dir=self.root/'archive')
        self.assertEqual(len(self.jobs()),0);self.assertIsNone(self.db.execute('SELECT * FROM hr_feedback_closures').fetchone())
        self.assertFalse(list((self.root/'robot').glob('*.pdf')))

    def test_new_arrival_during_closing_gets_own_job_without_finishing_old_jobs(self):
        self.add('Vor Freigabe');a=self.prepare(mode='close')
        late=self.add('Nach Freigabe');j=self.jobs()[-1]
        self.assertEqual(j['kind'],'single');flow.publish(self.db,j['bundle_id'])
        self.assertEqual(self.db.execute('SELECT status FROM hr_feedback_closures').fetchone()[0],'closing')
        flow.resume(self.db,a);self.assertEqual(self.db.execute('SELECT status FROM hr_feedback_closures').fetchone()[0],'closed')
        self.assertEqual(len(self.jobs()),2)

    def test_resume_and_manual_resolution_remain_session_and_lock_protected(self):
        from webapp.services.outlook_lock import package_lock
        self.add();a=self.prepare();j=self.jobs()[0]
        self.assertEqual(self.client.post(f'/arbeit/jahresabschluss/feedback-vorgaenge/{a}',data={}).status_code,400)
        with self.db:self.db.execute("UPDATE hr_feedback_handoffs SET status='processing'")
        archive=Path(self.db.execute('SELECT stored_path FROM word_feedback_bundle_archives WHERE bundle_id=?',(j['bundle_id'],)).fetchone()[0])
        with package_lock(archive),self.assertRaises(ValueError):flow.resolve(self.db,j['bundle_id'],outcome='retry',reason='Kein Versand',checked=True)
        self.assertEqual(self.jobs()[0]['status'],'processing')

    def test_paginated_oe_view_previews_reminders_for_all_filtered_pages(self):
        from webapp.services.dialog_events import _create_manual_event
        ids=[]
        for n in range(30):
            end=f'2025-02-{n+1:02}' if n<28 else f'2025-03-{n-27:02}'
            case=_create_manual_event(self.db,employee_pn='111113',assignment_number='1',manager_pn='111116',event_type='interim',required_scope='review_only',review_year=2025,period_start='2025-01-01',period_end=end,reason='Fiktiver weiterer Gesprächsteil',cycle_id=self.cycle_id)
            p=parts.resolve(self.db,case,'review');ids.append(p['obligation_id'])
            self.db.execute('''INSERT INTO hr_part_responsibilities(obligation_id,manager_pn,form_org_source,form_org_unit,period_start,period_end,revision,reason,updated_at)
                VALUES (?,?,'employee','PaginationOE',?,?,1,'Fiktive OE','2026-12-07')''',(p['obligation_id'],p['manager_pn'],p['period_start'],p['period_end']))
            self.db.execute('UPDATE manager_assignments SET active=0 WHERE id=(SELECT manager_assignment_id FROM dialog_events WHERE legacy_case_id=?)',(case,));self.db.commit()
        value=year_end.listing(self.db,self.cycle_id,org_unit='PaginationOE',page=2)
        self.assertEqual(value['total'],30);self.assertEqual(len(value['rows']),5);self.assertEqual(set(value['open_ids']),set(ids))
        url=f'/arbeit/jahresabschluss/{self.cycle_id}?org_unit=PaginationOE&page=2'
        page=self.client.get(url);self.assertEqual(page.status_code,200);self.assertIn('alle 30 gefilterten',page.text)
        self.assertIn('org_unit=PaginationOE',page.text)
        token=re.search(r'name="review_token" value="([^"]+)"',page.text)[1]
        response=self.client.post(f'/arbeit/jahresabschluss/{self.cycle_id}/erinnerung',data={'csrf_token':self.csrf,'review_token':token})
        self.assertEqual(response.status_code,302)
        self.assertIn('/aktionen/',response.location)
        self.assertEqual(self.client.get(response.location).status_code,200)

    def test_selected_reminders_allow_future_deadlines_and_ignore_unrelated_feedback(self):
        from webapp.services import part_actions
        from tests.test_word_dispatch import FakeOutlook
        self.app.config['HR_MAILBOX_EMAIL']='hr@example.invalid'
        self.incoming('Noch nicht zugeordnetes Feedback')
        p=parts.resolve(self.db,self.case_id,'outlook')
        with self.db:self.db.execute("UPDATE document_obligations SET due_date='2099-12-31' WHERE id=?",(p['obligation_id'],))
        plan=part_actions.plan(self.db,ids=[p['obligation_id']],action='reminder',sender_email='hr@example.invalid')
        self.assertEqual(plan['eligible'],[p['obligation_id']]);self.assertNotIn('überfällig',plan['groups'][0]['body_html'])
        self.assertIn('2099-12-31',plan['groups'][0]['body_html'])

    def test_selected_reminder_still_blocks_a_pending_matching_return(self):
        from webapp.services import part_actions
        p=parts.resolve(self.db,self.case_id,'review')
        path=form_pdf(self.root/'pending.pdf',rating='')
        pdfs.stage_pdf(self.db,path,filename='Rueckblick.pdf',directory=self.root/'queue')
        plan=part_actions.plan(self.db,ids=[p['obligation_id']],action='reminder',sender_email='hr@example.invalid')
        self.assertEqual(plan['eligible'],[])
        self.assertIn('PDF-Eingang',plan['groups'][0]['readiness_error'])
