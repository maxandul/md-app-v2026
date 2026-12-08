"""A manager's explicit request through the reviewed documents and PDF return."""
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch
from tests import test_goal_workflow as fixtures
from tests.test_word_dispatch import FakeOutlook
from tests.e2_pdf_factory import form_pdf
from webapp.services import probation_requests as work,part_responsibilities as parts,word_dispatch,case_requirements,word_pdf_imports
from webapp.services.dialog_events import _create_manual_event,sync_cycle_events


class ProbationRequestsTest(unittest.TestCase):
    tearDown=fixtures.GoalWorkflowTest.tearDown

    def setUp(self):
        fixtures.GoalWorkflowTest.setUp(self)
        self.app.config['HR_MAILBOX_EMAIL']='hr@example.invalid'
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='2025-01-01',probation_end='2025-03-31' WHERE person_number='111113' AND assignment_number='1'")

    def values(self,**updates):
        p=work.defaults(work.context(self.db,self.case_id))
        p.update(request_date='2025-03-20',review_due_date='2025-04-15',outlook_due_date='2025-05-31',reason='Führungskraft hat Probezeitunterlagen angefragt; Restjahr geprüft')
        p.update(updates);return p

    def plan(self,**updates):return work.plan(self.db,self.case_id,self.values(**updates),self.paths)

    def apply(self,key='request-1',**updates):
        p=self.plan(**updates)
        return work.apply(self.db,self.case_id,p['proposal'],expected=p['fingerprint'],request_key=key,template_paths=self.paths,output_dir=self.root/'requests')

    def record(self,id):return self.db.execute('SELECT * FROM hr_probation_requests WHERE id=?',(id,)).fetchone()

    def output(self,id):return self.db.execute('SELECT * FROM word_dispatch_packages WHERE id=?',(self.record(id)['package_id'],)).fetchone()

    def make_existing(self,kind='probation_review',**updates):
        p=self.values(**updates);outlook=kind=='probation_outlook'
        return _create_manual_event(self.db,employee_pn='111113',assignment_number='1',manager_pn=p['manager_pn'],review_year=2025,
            event_type=kind,required_scope='outlook_only' if outlook else 'review_only',period_start=p['outlook_start'] if outlook else p['period_start'],period_end=p['outlook_end'] if outlook else p['period_end'],
            review_due_date=p['review_due_date'],outlook_due_date=p['outlook_due_date'],reason=p['reason'])

    def send(self,id,fake=None):
        row=self.output(id)
        return word_dispatch.dispatch_word_packages(self.db,cycle_id=row['cycle_id'],package_ids=[row['id']],template_paths=self.paths,sender_email='hr@example.invalid',adapter=fake or FakeOutlook())

    def test_read_and_preview_never_create_cases_or_files(self):
        before=self.db.total_changes
        value=self.plan();self.assertFalse(value['blockers'])
        page=self.client.get(f'/arbeit/probezeitanfragen/{self.case_id}')
        self.assertEqual(page.status_code,200);self.assertIn('Probezeitunterlagen auf Anfrage',page.text)
        self.assertEqual(self.db.total_changes,before)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_requests').fetchone()[0],0)

    def test_combined_request_keeps_annual_and_sends_one_precise_mail(self):
        annual=parts.case_parts(self.db,self.case_id)
        id=self.apply();record=self.record(id);output=self.output(id);manifest=json.loads(output['manifest_json'])
        self.assertEqual(parts.case_parts(self.db,self.case_id),annual)
        self.assertEqual({d['kind'] for d in manifest['documents']},{'probation','outlook'})
        self.assertEqual(len(manifest['documents']),2)
        self.assertEqual(parts.resolve(self.db,record['outlook_case_id'],'outlook')['period_start'],'2025-04-01')
        fake=FakeOutlook();self.send(id,fake)
        self.assertEqual(len(fake.calls),1)
        self.assertEqual(fake.calls[0]['subject'],'Probezeitunterlagen – Rufname3 Nachname3')
        self.assertIn('15.04.2025',fake.calls[0]['body_html']);self.assertIn('31.05.2025',fake.calls[0]['body_html'])
        self.assertEqual(len(fake.calls[0]['attachments']),4)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_mail_deliveries').fetchone()[0],1)
        with self.assertRaises(ValueError):self.send(id,fake)
        word_dispatch.confirm_word_draft_sent(self.db,output['id'])
        self.assertEqual(len(fake.calls),1)

    def test_request_without_restyear_creates_only_probation_review(self):
        id=self.apply(include_outlook='no');r=self.record(id)
        self.assertIsNone(r['outlook_case_id'])
        self.assertEqual([d['kind'] for d in json.loads(self.output(id)['manifest_json'])['documents']],['probation'])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM dialog_events WHERE event_type='probation_outlook'").fetchone()[0],0)

    def test_boundaries_and_explicit_exception_are_visible(self):
        for end,expected in [('2025-06-29','yes'),('2025-06-30','no'),('2025-07-01','no'),('2025-12-31','no')]:
            with self.db:self.db.execute("UPDATE employment_assignments SET probation_end=? WHERE person_number='111113' AND assignment_number='1'",(end,))
            self.assertEqual(work.defaults(work.context(self.db,self.case_id))['include_outlook'],expected)
        p=self.plan(period_end='2025-07-01',outlook_start='2025-07-02',include_outlook='yes',review_due_date='2025-07-15')
        self.assertFalse(p['blockers'])

    def test_unknown_probation_date_requires_hr_input(self):
        with self.db:self.db.execute("UPDATE employment_assignments SET probation_end='' WHERE person_number='111113' AND assignment_number='1'")
        with self.assertRaises(ValueError):self.plan()
        self.assertFalse(self.plan(period_end='2025-03-31')['blockers'])

    def test_invalid_dates_scope_reason_and_manager_are_rejected(self):
        for updates in [dict(period_start='2024-01-01'),dict(period_end='2024-12-31'),dict(request_date='2100-01-01'),dict(review_due_date='2025-01-01'),dict(outlook_start='2025-03-31'),dict(outlook_end='2026-01-01'),dict(outlook_due_date=''),dict(reason=''),dict(manager_pn='missing'),dict(include_outlook=''),dict(form_org_source='bad')]:
            with self.subTest(updates=updates),self.assertRaises(ValueError):self.plan(**updates)

    def test_exit_limits_restyear(self):
        with self.db:self.db.execute("UPDATE employment_assignments SET exit_date='2025-09-30' WHERE person_number='111113' AND assignment_number='1'")
        self.assertEqual(self.values()['outlook_end'],'2025-09-30')
        with self.assertRaises(ValueError):self.plan(outlook_end='2025-12-31')
        self.assertFalse(self.plan()['blockers'])
        self.apply()

    def test_existing_unprepared_probation_is_reused(self):
        existing=self.make_existing()
        id=self.apply();r=self.record(id)
        self.assertEqual(r['review_case_id'],existing)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM dialog_events WHERE event_type='probation_review'").fetchone()[0],1)

    def test_existing_matching_outlook_is_reused_and_different_one_blocks(self):
        existing=self.make_existing('probation_outlook')
        value=self.plan();self.assertEqual(value['reuse']['outlook'],existing)
        self.assertTrue(self.plan(outlook_start='2025-04-02')['blockers'])
        self.assertEqual(self.record(self.apply())['outlook_case_id'],existing)

    def test_existing_prepared_probation_blocks_second_dispatch(self):
        case=self.make_existing()
        from webapp.services import person_corrections
        c=person_corrections.person(self.db,case,self.cycle_id)
        person_corrections.prepare(self.db,case=c,kinds=['probation'],template_paths=self.paths,output_dir=self.root/'existing')
        self.assertTrue(self.plan()['blockers'])
        with self.assertRaisesRegex(ValueError,'bereits erstellt'):self.apply()

    def test_request_replay_and_alternate_source_do_not_duplicate(self):
        plan=self.plan();first=self.apply()
        second=work.apply(self.db,self.case_id,plan['proposal'],expected=plan['fingerprint'],request_key='request-1',template_paths=self.paths,output_dir=self.root/'requests')
        self.assertEqual(first,second)
        self.assertTrue(self.plan()['blockers'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_requests').fetchone()[0],1)

    def test_template_and_concurrent_event_changes_expire_preview(self):
        plan=self.plan()
        self.make_existing('probation_outlook')
        with self.assertRaisesRegex(ValueError,'geändert'):
            work.apply(self.db,self.case_id,plan['proposal'],expected=plan['fingerprint'],request_key='stale',template_paths=self.paths,output_dir=self.root/'requests')
        plan=self.plan();Path(self.paths['probation']).write_bytes(b'template changed')
        with self.assertRaisesRegex(ValueError,'geändert'):
            work.apply(self.db,self.case_id,plan['proposal'],expected=plan['fingerprint'],request_key='stale-template',template_paths=self.paths,output_dir=self.root/'requests')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_requests').fetchone()[0],0)

    def test_failed_second_render_rolls_back_cases_packages_and_request(self):
        before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        from webapp.services import word_packages
        render=word_packages.render_word_form;n=0
        def fail(*args,**kw):
            nonlocal n
            n+=1
            if n==2:raise ValueError('Fiktiver Formularfehler')
            return render(*args,**kw)
        with patch.object(word_packages,'render_word_form',side_effect=fail):
            with self.assertRaisesRegex(ValueError,'Formularfehler'):self.apply()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_dispatch_packages').fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_requests').fetchone()[0],0)
        self.assertEqual(list((self.root/'requests').iterdir()),[])

    def test_cross_year_probation_uses_actual_end_year(self):
        with self.db:self.db.execute("UPDATE employment_assignments SET entry_date='2024-11-01',probation_end='2025-02-28' WHERE person_number='111113' AND assignment_number='1'")
        id=self.apply(period_end='2025-02-28',outlook_start='2025-03-01');manifest=json.loads(self.output(id)['manifest_json'])
        review=next(d for d in manifest['documents'] if d['kind']=='probation')
        self.assertEqual(review['period_start'],'2024-11-01');self.assertIn('2025_',review['filename'])
        for d in manifest['documents']:self.assertIn('_2025_',d['filename'])

    def test_probation_in_later_year_creates_its_own_cycle(self):
        with self.db:self.db.execute("UPDATE employment_assignments SET entry_date='2026-01-01',probation_end='2026-03-31' WHERE person_number='111113' AND assignment_number='1'")
        id=self.apply(request_date='2026-03-20',review_due_date='2026-04-15',outlook_due_date='2026-05-31')
        self.assertNotEqual(self.output(id)['cycle_id'],self.cycle_id)
        self.assertEqual({d['period_end'][:4] for d in json.loads(self.output(id)['manifest_json'])['documents']},{'2026'})

    def test_pdf_returns_fulfil_existing_requests_and_do_not_create_followup(self):
        id=self.apply();record=self.record(id);self.app.config['HR_RETURN_AUTOMATION']=True
        path=form_pdf(self.root/'probation.pdf',probation=True,period_start='2025-01-01',period_end='2025-03-31',employment_continues='Ja')
        incoming=word_pdf_imports.stage_pdf(self.db,path,filename='Rueckblick_Probezeit.pdf',directory=self.root/'inbox',auto_handoff_dir=self.root/'handoff')[0]
        item=self.db.execute('SELECT * FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()
        self.assertEqual(item['status'],'imported',item['parsed_json']);self.assertEqual(item['case_id'],record['review_case_id'])
        option=case_requirements.probation_context(self.db,record['review_case_id'])
        self.assertEqual(option['option']['existing_case_id'],record['outlook_case_id'])
        self.assertTrue(case_requirements.probation_plan(self.db,record['review_case_id'],outcome='requested',reason='bereits mitgegeben',manager_pn='111116',period_start='2025-04-01',period_end='2025-12-31',due_date='2025-05-31',form_org_source='employee')['blockers'])

    def test_sap_resync_and_manual_manager_do_not_change_reporting_line(self):
        before=[tuple(r) for r in self.db.execute('SELECT id,active FROM manager_assignments ORDER BY id')]
        id=self.apply(manager_pn='111114',form_org_source='manager');r=self.record(id)
        for case,kind in [(r['review_case_id'],'review'),(r['outlook_case_id'],'outlook')]:
            self.assertEqual(parts.resolve(self.db,case,kind)['manager_pn'],'111114')
        sync_cycle_events(self.db,self.cycle_id)
        self.assertEqual([tuple(row) for row in self.db.execute('SELECT id,active FROM manager_assignments WHERE id<=? ORDER BY id',(before[-1][0],))],before)
        self.assertEqual(parts.resolve(self.db,self.case_id,'review')['manager_pn'],'111116')

    def test_http_preview_apply_csrf_replay_and_session_binding(self):
        url=f'/arbeit/probezeitanfragen/{self.case_id}'
        self.assertEqual(self.client.post(url,data=self.values()).status_code,400)
        preview=self.client.post(url,data={'csrf_token':self.csrf,**self.values()})
        token=re.search(r'name="request_token" value="([^"]+)"',preview.text)[1]
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_requests').fetchone()[0],0)
        other=self.app.test_client();other.get(url)
        with other.session_transaction() as s:csrf=s['goal_csrf']
        denied=other.post(url,data={'csrf_token':csrf,'action':'apply','request_token':token,'checked':'yes'})
        self.assertIn('anderen Sitzung',denied.text)
        response=self.client.post(url,data={'csrf_token':self.csrf,'action':'apply','request_token':token,'checked':'yes'})
        self.assertEqual(response.status_code,302)
        self.assertIn('gemeinsame Mail zustellen',self.client.get(response.location).text)
        again=self.client.post(url,data={'csrf_token':self.csrf,'action':'apply','request_token':token,'checked':'yes'})
        self.assertEqual(again.location,response.location)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_probation_requests').fetchone()[0],1)

    def test_prior_outlook_waiver_does_not_create_a_new_followup_task(self):
        id=self.apply(include_outlook='no');record=self.record(id);self.app.config['HR_RETURN_AUTOMATION']=True
        path=form_pdf(self.root/'probation.pdf',probation=True,period_start='2025-01-01',period_end='2025-03-31',employment_continues='Ja')
        incoming=word_pdf_imports.stage_pdf(self.db,path,filename='Rueckblick_Probezeit.pdf',directory=self.root/'inbox',auto_handoff_dir=self.root/'handoff')[0]
        self.assertEqual(self.db.execute('SELECT status FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()[0],'imported')
        option=case_requirements.probation_context(self.db,record['review_case_id'])
        self.assertEqual(option['option']['decision'],'waived')
        # A later explicit HR request is still possible after the return.
        plan=case_requirements.probation_plan(self.db,record['review_case_id'],outcome='requested',reason='Nach Gespräch neu vereinbart',manager_pn='111116',period_start='2025-04-01',period_end='2025-12-31',due_date='2025-05-31',form_org_source='employee')
        self.assertFalse(plan['blockers'])

    def test_transfer_changes_only_outlook_and_prepares_one_new_recipient(self):
        from webapp.services import person_corrections
        old=parts.resolve(self.db,self.case_id,'review')
        current=parts.resolve(self.db,self.case_id,'outlook')
        parts.assign(self.db,self.case_id,kind='outlook',manager_pn='111114',form_org_source='manager',period_start=current['period_start'],period_end=current['period_end'],expected_revision=current['responsibility_revision'],reason='Übertritt per 01.09.2025 mit beiden Führungskräften geklärt')
        self.assertEqual(parts.resolve(self.db,self.case_id,'review'),old)
        case=person_corrections.person(self.db,self.case_id,self.cycle_id)
        ids,errors=person_corrections.prepare_groups(self.db,case=case,kinds=['outlook'],template_paths=self.paths,output_dir=self.root/'transfer')
        self.assertFalse(errors);self.assertEqual(len(ids),1)
        row=self.db.execute('SELECT * FROM word_person_corrections WHERE id=?',(ids[0],)).fetchone()
        fake=FakeOutlook()
        person_corrections.act(self.db,correction_id=ids[0],action='draft',template_paths=self.paths,sender_email='hr@example.invalid',subject=row['subject'],body=row['body_text'],adapter=fake)
        self.assertEqual(len(fake.calls),1);self.assertEqual(len(fake.calls[0]['attachments']),1)
        self.assertEqual(fake.calls[0]['recipient_email'],parts.resolve(self.db,self.case_id,'outlook')['recipient_email'])
        self.assertEqual(parts.resolve(self.db,self.case_id,'review'),old)

    def test_cancelled_request_can_be_prepared_again_without_new_cases(self):
        id=self.apply();old=self.record(id)['package_id'];before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        word_dispatch.discard_word_package(self.db,old)
        plan=work.reprepare_plan(self.db,id,self.paths);self.assertFalse(plan['blockers'])
        new=work.reprepare(self.db,id,expected=plan['fingerprint'],request_key='renew',template_paths=self.paths,output_dir=self.root/'renewed')
        self.assertNotEqual(new,old)
        self.assertEqual(self.record(id)['package_id'],new)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before)
        self.assertEqual(work.reprepare(self.db,id,expected=plan['fingerprint'],request_key='renew',template_paths=self.paths,output_dir=self.root/'renewed'),new)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_goal_events WHERE action='probation_request_reprepared'").fetchone()[0],1)

    def test_reprepare_requires_cancelled_old_package_and_unchanged_plan(self):
        id=self.apply();old=self.record(id)['package_id']
        self.assertTrue(work.reprepare_plan(self.db,id,self.paths)['blockers'])
        self.send(id);word_dispatch.discard_word_draft(self.db,old)
        plan=work.reprepare_plan(self.db,id,self.paths);self.assertFalse(plan['blockers'])
        review=parts.resolve(self.db,self.record(id)['review_case_id'],'review')
        with self.db:self.db.execute("UPDATE document_obligations SET due_date='2025-04-20' WHERE id=?",(review['obligation_id'],))
        with self.assertRaisesRegex(ValueError,'geändert'):
            work.reprepare(self.db,id,expected=plan['fingerprint'],request_key='renew',template_paths=self.paths,output_dir=self.root/'renewed')
        page=self.client.get(f'/arbeit/probezeitanfragen/vorgaenge/{id}')
        self.assertIn('Verworfene Zustellung erneut vorbereiten',page.text)
        token=re.search(r'name="request_token" value="([^"]+)"',page.text)[1]
        response=self.client.post(f'/arbeit/probezeitanfragen/vorgaenge/{id}',data={'csrf_token':self.csrf,'request_token':token,'checked':'yes'})
        self.assertEqual(response.status_code,302)
        self.assertNotEqual(self.record(id)['package_id'],old)

    def test_real_sap_manager_change_preserves_request_and_known_transfer(self):
        from tests import test_sap_staging as sap_fixtures
        from webapp.services import sap_staging
        id=self.apply(manager_pn='111114',form_org_source='manager');record=dict(self.record(id))
        before=[parts.resolve(self.db,record['review_case_id'],'review'),parts.resolve(self.db,record['outlook_case_id'],'outlook')]
        frame=sap_fixtures.SapStagingTest.frame(self)
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','Dir. Vorgesetzter (PN)']='111114'
        batch=sap_fixtures.SapStagingTest.preview(self,frame)
        row=sap_fixtures.SapStagingTest.row(self,batch)
        imported=sap_staging.apply(self.db,{row['id']:row['revision']},reason='Neuen SAP-Stand für fiktiven Übertritt geprüft')
        for p in before:
            current=parts.resolve(self.db,p['case_id'],p['kind'])
            for key in ('manager_pn','form_org_unit','period_start','period_end','responsibility_revision'):
                self.assertEqual(current[key],p[key])
        self.assertEqual(dict(self.record(id)),record)
        self.assertTrue(all(tuple(r)==('','') for r in self.db.execute('SELECT valid_from,valid_to FROM manager_assignments WHERE sap_import_id=?',(imported,))))
        self.assertEqual(parts.resolve(self.db,self.case_id,'outlook')['manager_pn'],'111116')

    def test_first_half_exit_guides_hr_without_waiving_anything_on_read(self):
        with self.db:self.db.execute("UPDATE employment_assignments SET exit_date='2026-03-31' WHERE person_number='111113' AND assignment_number='1'")
        before=parts.case_parts(self.db,self.case_id)
        page=self.client.get(f'/arbeit/dialogteile/{self.case_id}/outlook')
        self.assertIn('Ausblick fürs Folgejahr entfällt',page.text)
        self.assertIn('SAP-Stichtag liefert kein Übertrittsdatum',page.text)
        self.assertEqual(parts.case_parts(self.db,self.case_id),before)
