"""Fictional HR decisions, stale previews and the resulting documents."""
import json
import re
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from tests import test_goal_workflow as fixtures
from tests import test_sap_staging as sap_fixtures
from tests.test_word_dispatch import FakeOutlook
from tests.e2_pdf_factory import form_pdf
from webapp.services import case_requirements as work, part_responsibilities as parts
from webapp.services import word_pdf_imports as pdfs, word_dispatch, word_packages, person_corrections
from webapp.services import reminders, hr_views, hr_workflow, part_queries, return_review


class CaseRequirementsTest(unittest.TestCase):
    setUp=fixtures.GoalWorkflowTest.setUp
    tearDown=fixtures.GoalWorkflowTest.tearDown
    frame=sap_fixtures.SapStagingTest.frame
    preview=sap_fixtures.SapStagingTest.preview
    row=sap_fixtures.SapStagingTest.row
    changed=sap_fixtures.SapStagingTest.changed
    take_over=sap_fixtures.SapStagingTest.take_over

    def proposal(self,**changes):
        value=dict(action='waive',reason='Austritt nach Jahresversand; Folgejahr-Ausblick entfällt',effective_date=date.today().isoformat())
        value.update(changes);return value

    def decide(self,kind='outlook',key='case-decision',**updates):
        proposal=self.proposal(**updates)
        plan=work.plan(self.db,self.case_id,kind,**proposal)
        return work.apply(self.db,self.case_id,kind,**proposal,expected=plan['fingerprint'],request_key=key)

    def stage(self,**values):
        path=form_pdf(self.root/'return.pdf',**values)
        return pdfs.stage_pdf(self.db,path,filename='Rueckblick.pdf',directory=self.root/'inbox',auto_handoff_dir=self.root/'handoff')[0]

    def probation(self,end='2025-03-31',continues='Ja'):
        self.app.config['HR_RETURN_AUTOMATION']=True
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='2025-01-01',probation_end=? WHERE person_number='111113' AND assignment_number='1'",(end,))
        incoming=self.stage(probation=True,period_start='2025-01-01',period_end=end,employment_continues=continues)
        item=self.db.execute('SELECT * FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        return item['case_id']

    def probation_proposal(self,case_id,**updates):
        context=work.probation_context(self.db,case_id)
        value=dict(outcome='requested',reason='Restjahr-Ausblick mit Führungskraft vereinbart',manager_pn=context['source']['manager_pn'],period_start=context['option']['proposed_start'],period_end=context['option']['proposed_end'],due_date='2025-05-31',form_org_source='employee')
        value.update(updates);return value

    def probation_decision(self,case_id,key='probation-decision',**updates):
        value=self.probation_proposal(case_id,**updates)
        plan=work.probation_plan(self.db,case_id,**value)
        return work.decide_probation(self.db,case_id,**value,expected=plan['fingerprint'],request_key=key)

    def token(self,page):
        return re.search(r'name="decision_token" value="([^"]+)"',page.text)[1]

    def test_sent_package_is_preserved_and_only_outlook_waived(self):
        from tests import dispatch_packages
        dispatch_packages.prepare(self.db,self.cycle_id,manager_pns=['111116'],template_paths=self.paths,output_dir=self.root/'packages')
        package=word_dispatch.word_dispatch_candidates(self.db,cycle_id=self.cycle_id,template_paths=self.paths)[0]['id']
        word_dispatch.dispatch_word_packages(self.db,cycle_id=self.cycle_id,package_ids=[package],template_paths=self.paths,sender_email='hr@example.invalid',adapter=FakeOutlook(),delivery_mode='send')
        before=self.db.execute('SELECT sha256 FROM word_dispatch_packages WHERE id=?',(package,)).fetchone()[0]
        first=self.decide()
        self.assertEqual(self.decide(),first)
        self.assertEqual(parts.resolve(self.db,self.case_id,'outlook')['obligation_status'],'waived')
        self.assertTrue(parts.resolve(self.db,self.case_id,'review')['required'])
        self.assertEqual(self.db.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?',(package,)).fetchone()[0],'sent_confirmed')
        self.assertEqual(self.db.execute('SELECT sha256 FROM word_dispatch_packages WHERE id=?',(package,)).fetchone()[0],before)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_goal_events WHERE action='part_requirement_changed'").fetchone()[0],1)
        result=word_dispatch.source_snapshot(self.db,cycle_id=self.cycle_id,manager_pn='111116',template_paths=self.paths)
        changed=next(c for c in result['cases'] if c['case_id']==self.case_id)
        self.assertEqual([p['kind'] for p in changed['parts']],['review'])

    def test_waiver_disappears_from_reminders_and_is_visible_in_history(self):
        self.decide()
        part=parts.resolve(self.db,self.case_id,'outlook')
        groups=reminders.reminder_candidates(self.db,cycle_id=self.cycle_id,sender_email='hr@example.invalid')
        self.assertNotIn(part['obligation_id'],[i for g in groups for i in g['obligation_ids']])
        self.assertIn(part['obligation_id'],part_queries.selection_ids(self.db,state='waived'))
        self.assertNotIn(part['obligation_id'],part_queries.selection_ids(self.db,state='open'))
        page=self.client.get(f'/arbeit/dialogteile/{self.case_id}/outlook')
        self.assertIn('Dieser Teil ist entfallen',page.text)
        self.assertIn('Austritt nach Jahresversand',page.text)

    def test_review_return_does_not_reopen_waived_outlook(self):
        self.decide();self.app.config['HR_RETURN_AUTOMATION']=True
        incoming=self.stage()
        self.assertEqual(self.db.execute('SELECT status FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()[0],'imported')
        self.assertFalse(parts.resolve(self.db,self.case_id,'outlook')['required'])
        self.assertEqual(parts.resolve(self.db,self.case_id,'outlook')['obligation_status'],'waived')
        self.assertEqual(self.db.execute('SELECT status FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],'vollstaendig')

    def test_sap_import_preserves_individual_decision(self):
        self.decide()
        batch=self.changed(value='Neue OE nach Fallentscheid')
        self.assertIsNotNone(self.take_over(batch))
        self.assertEqual(self.row(batch)['data_status'],'applied')
        part=parts.resolve(self.db,self.case_id,'outlook')
        self.assertFalse(part['required'])
        self.assertEqual(work.override(self.db,part['obligation_id'])['mode'],'waived')
        self.assertEqual(parts.resolve(self.db,self.case_id,'review')['employee_org_unit'],'Neue OE nach Fallentscheid')

    def test_explicit_restore_preserves_history_and_other_part(self):
        self.decide();self.decide(action='restore',reason='HR verlangt den Ausblick nach neuer Absprache',key='restore')
        part=parts.resolve(self.db,self.case_id,'outlook')
        self.assertTrue(part['required']);self.assertEqual(part['obligation_status'],'open')
        self.assertEqual(parts.resolve(self.db,self.case_id,'review')['obligation_status'],'open')
        self.assertEqual(len(work.context(self.db,self.case_id,'outlook')['history']),2)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_person_corrections').fetchone()[0],0)

    def test_original_or_open_outlook_blocks_waiver(self):
        case=person_corrections.person(self.db,self.case_id,self.cycle_id)
        correction=person_corrections.prepare(self.db,case=case,kinds=['outlook'],template_paths=self.paths,output_dir=self.root/'outputs')
        row=self.db.execute('SELECT * FROM word_person_corrections WHERE id=?',(correction,)).fetchone()
        person_corrections.act(self.db,correction_id=correction,action='draft',template_paths=self.paths,sender_email='hr@example.invalid',subject=row['subject'],body=row['body_text'],adapter=FakeOutlook())
        self.assertTrue(work.plan(self.db,self.case_id,'outlook',**self.proposal())['blockers'])
        with self.assertRaisesRegex(ValueError,'Outlook'):
            self.decide()
        self.assertTrue(parts.resolve(self.db,self.case_id,'outlook')['required'])

    def test_stale_preview_and_missing_reason_cannot_mutate(self):
        old=work.plan(self.db,self.case_id,'outlook',**self.proposal())
        with self.db:self.db.execute("UPDATE document_obligations SET due_date='2027-02-28' WHERE id=?",(old['part']['obligation_id'],))
        with self.assertRaisesRegex(ValueError,'geändert'):
            work.apply(self.db,self.case_id,'outlook',**self.proposal(),expected=old['fingerprint'],request_key='stale')
        with self.assertRaisesRegex(ValueError,'begründen'):work.plan(self.db,self.case_id,'outlook',**self.proposal(reason=''))
        self.assertTrue(parts.resolve(self.db,self.case_id,'outlook')['required'])

    def test_new_return_to_waived_part_needs_explicit_reactivation(self):
        self.decide()
        incoming=self.stage(kind='outlook')
        reviewed=json.loads(self.db.execute('SELECT parsed_json FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()[0])
        with self.assertRaisesRegex(ValueError,'wieder aktivieren'):
            pdfs.confirm_import(self.db,incoming,reviewed=reviewed,assignment='1',case_id=self.case_id,historical=False,reason='Am Original geprüft')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)
        self.decide(action='restore',key='restore-for-arrival')
        document=pdfs.confirm_import(self.db,incoming,reviewed=reviewed,assignment='1',case_id=self.case_id,historical=False,reason='Nach Wiederaktivierung am Original geprüft')
        self.assertIsNotNone(document)

    def test_requirement_http_preview_csrf_and_session_ownership(self):
        url=f'/arbeit/fallentscheide/{self.case_id}/outlook/pflicht'
        self.assertEqual(self.client.post(url,data=self.proposal()).status_code,400)
        page=self.client.post(url,data={'csrf_token':self.csrf,'phase':'preview',**self.proposal()})
        self.assertIn('Fallentscheid speichern',page.text)
        token=self.token(page)
        other=self.app.test_client();other.get('/arbeit/ziele')
        with other.session_transaction() as s:csrf=s['goal_csrf']
        response=other.post(url,data={'csrf_token':csrf,'phase':'apply','checked':'yes','decision_token':token})
        self.assertIn('anderen Person',response.text)
        response=self.client.post(url,data={'csrf_token':self.csrf,'phase':'apply','checked':'yes','decision_token':token})
        self.assertEqual(response.status_code,302)
        self.assertFalse(parts.resolve(self.db,self.case_id,'outlook')['required'])
        self.assertEqual(self.client.get(url).status_code,200)

    def test_departure_suggestion_uses_current_employment_and_allows_keep(self):
        with self.db:self.db.execute("UPDATE employment_assignments SET exit_date='2026-03-31' WHERE person_number='111113'")
        self.assertTrue(work.early_exit(parts.resolve(self.db,self.case_id,'outlook')))
        url=f'/arbeit/fallentscheide/{self.case_id}/outlook/pflicht'
        page=self.client.get(url)
        self.assertIn('Ausblick fürs Folgejahr entfällt',page.text)
        self.assertTrue(parts.resolve(self.db,self.case_id,'outlook')['required'])
        with self.db:self.db.execute("UPDATE employment_assignments SET exit_date='2026-09-30' WHERE person_number='111113'")
        self.assertFalse(work.early_exit(parts.resolve(self.db,self.case_id,'outlook')))

    def test_probation_decision_has_task_but_no_outlook_duty_before_hr_decides(self):
        source=self.probation()
        self.assertEqual([p['kind'] for p in parts.case_parts(self.db,source)],['review'])
        tasks=hr_views.work(self.db,state='open',kind='Gesprächsteil')['rows']
        self.assertTrue(any(r['target']=='probation_outlook' for r in tasks))
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Offene Ausblickentscheide nach Probezeit'],1)
        self.assertIn('Nachforderung oder Wegfall entscheiden',self.client.get('/arbeit/fallentscheide').text)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_person_corrections').fetchone()[0],0)

    def test_probation_request_creates_only_restyear_outlook_and_can_prepare_one_attachment(self):
        source=self.probation();target=self.probation_decision(source)
        self.assertEqual(self.probation_decision(source),target)
        new=parts.resolve(self.db,target,'outlook')
        self.assertEqual(new['event_type'],'probation_outlook')
        self.assertEqual((new['period_start'],new['period_end']),('2025-04-01','2025-12-31'))
        self.assertEqual([p['kind'] for p in parts.case_parts(self.db,target)],['outlook'])
        self.assertEqual(parts.resolve(self.db,self.case_id,'outlook')['period_end'],'2026-12-31')
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Offene Ausblickentscheide nach Probezeit'],0)
        case=person_corrections.person(self.db,target,new['cycle_id'])
        correction=person_corrections.prepare(self.db,case=case,kinds=['outlook'],template_paths=self.paths,output_dir=self.root/'outputs')
        row=self.db.execute('SELECT * FROM word_person_corrections WHERE id=?',(correction,)).fetchone()
        manifest=json.loads(row['manifest_json'])
        self.assertEqual(len(manifest['documents']),1)
        self.assertTrue(manifest['documents'][0]['filename'].startswith('Ausblick_2025_'))
        self.assertIn('Ausblick fürs Restjahr',row['subject']);self.assertNotIn('Ans.',row['body_text'])
        adapter=FakeOutlook()
        person_corrections.act(self.db,correction_id=correction,action='draft',template_paths=self.paths,sender_email='hr@example.invalid',subject=row['subject'],body=row['body_text'],adapter=adapter)
        self.assertEqual(len(adapter.calls),1)
        self.assertEqual(len(adapter.calls[0]['attachments']),1)
        self.assertEqual(self.db.execute('SELECT status FROM word_person_corrections WHERE id=?',(correction,)).fetchone()[0],'draft_created')

    def test_waive_restyear_creates_no_duty_and_can_be_reconsidered(self):
        source=self.probation();before=self.db.execute('SELECT COUNT(*) FROM document_obligations').fetchone()[0]
        target=self.probation_decision(source,outcome='waived',manager_pn='',period_start='',period_end='',due_date='',form_org_source='')
        self.assertIsNone(target)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM document_obligations').fetchone()[0],before)
        self.assertEqual(hr_workflow.closure_summary(self.db,self.cycle_id)['Offene Ausblickentscheide nach Probezeit'],0)
        self.assertIsNotNone(self.probation_decision(source,key='reconsider'))
        self.assertEqual(len(work.probation_context(self.db,source)['history']),2)

    def test_probation_boundary_and_negative_employment_do_not_propose_restyear(self):
        source=self.probation(end='2025-06-30')
        with self.assertRaises(ValueError):work.probation_context(self.db,source)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_outlook_options').fetchone()[0],0)

    def test_negative_employment_has_no_restyear_decision(self):
        source=self.probation(continues='Nein')
        with self.assertRaises(ValueError):work.probation_context(self.db,source)

    def test_probation_http_preview_and_complete_path_preserve_source(self):
        source=self.probation();url=f'/arbeit/fallentscheide/{source}/probezeit-ausblick'
        self.assertIn('Ausblick nachfordern',self.client.get(url).text)
        page=self.client.post(url,data={'csrf_token':self.csrf,'phase':'preview',**self.probation_proposal(source)})
        token=self.token(page)
        response=self.client.post(url,data={'csrf_token':self.csrf,'phase':'apply','checked':'yes','decision_token':token})
        self.assertEqual(response.status_code,302)
        page=self.client.get(url)
        self.assertIn('href="/mitarbeitende/111113#rueckblicke">Zur Akte: Ausblick fürs Restjahr erstellen</a>',page.text)
        self.assertIn('Probezeitrückblick und Nachweise öffnen',page.text)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents WHERE case_id=?',(source,)).fetchone()[0],1)

    def test_restyear_return_uses_actual_year_in_handoff_filename(self):
        source=self.probation();target=self.probation_decision(source)
        incoming=self.stage(kind='outlook',year=2025,period_start='2025-04-01',period_end='2025-12-31')
        item=self.db.execute('SELECT * FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        self.assertEqual(item['case_id'],target)
        state=return_review.view(self.db,item['official_document_id'])
        self.assertTrue(Path(state['handoff']['destination']).name.startswith('Ausblick_2025_'))

    def test_probation_stale_source_and_transaction_failure_leave_no_new_duty(self):
        source=self.probation();proposal=self.probation_proposal(source)
        old=work.probation_plan(self.db,source,**proposal)
        with self.db:self.db.execute("UPDATE employment_assignments SET exit_date='2025-11-30' WHERE person_number='111113'")
        with self.assertRaises(ValueError):work.decide_probation(self.db,source,**proposal,expected=old['fingerprint'],request_key='stale')
        with self.db:self.db.execute("UPDATE employment_assignments SET exit_date='' WHERE person_number='111113'")
        before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        with patch('webapp.services.dialog_events._create_manual_event',side_effect=ValueError('Synthetischer Fehler')):
            with self.assertRaises(ValueError):self.probation_decision(source)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_outlook_decisions').fetchone()[0],0)

    def test_existing_overlapping_outlook_prevents_second_order(self):
        from webapp.services.dialog_events import create_manual_event
        source=self.probation()
        target=create_manual_event(self.db,employee_pn='111113',assignment_number='1',manager_pn='111116',event_type='probation_outlook',required_scope='outlook_only',review_year=2025,period_start='2025-05-01',period_end='2025-12-31',reason='Bereits individuell festgelegter Restjahr-Ausblick')
        context=work.probation_context(self.db,source)
        self.assertEqual(context['option']['existing_case_id'],target)
        self.assertNotIn(source,[r['case_id'] for r in self.db.execute('SELECT case_id FROM hr_probation_outlook_options WHERE decision IS NULL AND existing_case_id IS NULL')])
        with self.assertRaisesRegex(ValueError,'besteht bereits'):self.probation_decision(source)

    def test_known_outlook_arriving_after_preview_requires_review_first(self):
        source=self.probation();proposal=self.probation_proposal(source)
        old=work.probation_plan(self.db,source,**proposal)
        incoming=self.stage(kind='outlook',year=2025,period_start='2025-04-01',period_end='2025-12-31')
        self.assertEqual(self.db.execute('SELECT status FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()[0],'pending')
        with self.assertRaisesRegex(ValueError,'geändert'):
            work.decide_probation(self.db,source,**proposal,expected=old['fingerprint'],request_key='arrival')
        self.assertTrue(work.probation_plan(self.db,source,**proposal)['blockers'])

    def test_received_outlook_cannot_be_discarded_as_unneeded(self):
        self.app.config['HR_RETURN_AUTOMATION']=True
        incoming=self.stage(kind='outlook')
        self.assertEqual(self.db.execute('SELECT status FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()[0],'imported')
        with self.assertRaisesRegex(ValueError,'Rücklauf'):self.decide()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],1)

    def test_probation_crossing_year_uses_target_cycle_for_delivery_link(self):
        from webapp.services.dialog_events import create_manual_event
        self.decide()
        with self.db:self.db.execute("UPDATE employment_assignments SET entry_date='2025-01-01',probation_end='2026-03-31' WHERE person_number='111113'")
        source=create_manual_event(self.db,employee_pn='111113',assignment_number='1',manager_pn='111116',event_type='probation_review',required_scope='review_only',review_year=2025,period_start='2025-01-01',period_end='2026-03-31',reason='Fiktive jahrübergreifende Probezeit',cycle_id=self.cycle_id)
        self.app.config['HR_RETURN_AUTOMATION']=True
        self.stage(probation=True,period_start='2025-01-01',period_end='2026-03-31')
        target=self.probation_decision(source,due_date='2026-05-31')
        part=parts.resolve(self.db,target,'outlook')
        self.assertNotEqual(part['cycle_id'],self.cycle_id)
        page=self.client.get(f'/arbeit/fallentscheide/{source}/probezeit-ausblick')
        self.assertIn('href="/mitarbeitende/111113#rueckblicke"',page.text);self.assertNotIn('word-correction',page.text)
        # The action of the file recreates the outlook in the cycle of the target year.
        self.assertIn(f'/cycles/{part["cycle_id"]}/cases/{target}/word-correction?kind=outlook',self.client.get('/mitarbeitende/111113').text)
