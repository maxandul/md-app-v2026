"""Fictional return paths through upload/mail, decisions and handoff."""
import io
import json
import unittest
from unittest.mock import patch
from pathlib import Path
from pypdf import PdfReader, PdfWriter
from tests import test_goal_workflow as fixtures
from tests.e2_pdf_factory import form_pdf
from webapp.services import return_review, word_pdf_imports as pdfs
from webapp.services.part_responsibilities import assign, resolve


class ReturnAssignmentTest(unittest.TestCase):
    tearDown=fixtures.GoalWorkflowTest.tearDown

    def setUp(self):
        fixtures.GoalWorkflowTest.setUp(self)
        self.app.config['HR_RETURN_AUTOMATION']=True

    def stage(self, filename='Rueckblick.pdf', **values):
        path=form_pdf(self.root/'return.pdf',**values)
        return pdfs.stage_pdf(self.db,path,filename=filename,directory=self.root/'inbox',auto_handoff_dir=self.root/'handoff')[0]

    def item(self, incoming):
        return self.db.execute('SELECT * FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()

    def test_multiple_assignments_with_one_matching_part_import_once(self):
        with self.db:
            self.db.execute("INSERT INTO employment_assignments(person_number,assignment_number,last_import_id,updated_at) SELECT person_number,'2',last_import_id,updated_at FROM employment_assignments WHERE person_number='111113' AND assignment_number='1'")
        incoming=self.stage()
        self.assertEqual(self.item(incoming)['status'],'imported')
        self.assertEqual(self.item(incoming)['case_id'],self.case_id)
        path=self.root/'return.pdf'
        response=self.client.post('/word-pdf-imports',data={'csrf_token':self.csrf,'word_pdf_files':(io.BytesIO(path.read_bytes()),'Andere_Beschriftung.pdf')})
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],1)

    def test_intranet_review_creates_only_received_part_without_dispatch(self):
        before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        incoming=self.stage(year=2024)
        item=self.item(incoming)
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before+1)
        event=self.db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?',(item['case_id'],)).fetchone()
        self.assertEqual(event['required_scope'],'review_only')
        self.assertEqual(event['source'],'rule')
        self.assertEqual(event['sap_leading'],1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM document_obligations WHERE dialog_event_id=?',(event['id'],)).fetchone()[0],1)
        self.assertEqual(self.db.execute('SELECT active FROM manager_assignments WHERE id=?',(event['manager_assignment_id'],)).fetchone()[0],0)
        state=return_review.view(self.db,item['official_document_id'])
        self.assertTrue(state['locally_staged'])
        self.assertEqual(self.stage(year=2024),incoming)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before+1)

    def test_intranet_probation_does_not_replace_annual_review(self):
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='2025-01-01',probation_end='2025-12-31' WHERE person_number='111113' AND assignment_number='1'")
        incoming=self.stage(probation=True)
        item=self.item(incoming)
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        self.assertNotEqual(item['case_id'],self.case_id)
        self.assertEqual(resolve(self.db,self.case_id,'review')['obligation_status'],'open')
        self.assertEqual(resolve(self.db,item['case_id'],'review')['event_type'],'probation_review')

    def test_ambiguous_intranet_employment_creates_nothing(self):
        with self.db:
            self.db.execute("INSERT INTO employment_assignments(person_number,assignment_number,last_import_id,updated_at) SELECT person_number,'2',last_import_id,updated_at FROM employment_assignments WHERE person_number='111113' AND assignment_number='1'")
            employment=self.db.execute("SELECT id FROM employment_assignments WHERE person_number='111113' AND assignment_number='2'").fetchone()[0]
            self.db.execute("INSERT INTO manager_assignments(employment_id,manager_person_number,source,active,created_at,updated_at) VALUES (?,'111116','manual',1,'test','test')",(employment,))
        before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        incoming=self.stage(year=2024)
        self.assertEqual(self.item(incoming)['status'],'pending')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before)

    def test_failed_new_form_validation_rolls_back_new_case(self):
        before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        with patch('webapp.services.word_pdf_imports._validate',side_effect=ValueError('Synthetischer Widerspruch')):
            incoming=self.stage(year=2024)
        self.assertEqual(self.item(incoming)['status'],'pending')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before)

    def test_intranet_negative_review_is_filed_with_the_note_scan_required(self):
        incoming=self.stage(year=2024,rating='Genügend')
        item=self.item(incoming)
        self.assertEqual(item['status'],'imported')
        state=return_review.view(self.db,item['official_document_id'])
        self.assertTrue(state['scan_required']);self.assertEqual(state['mark'],'Scan erforderlich')
        self.assertTrue(state['locally_staged']);self.assertFalse(state['complete'])
        self.assertNotIn('_HANDSCAN',state['handoff']['destination'])

    def test_explicit_waiver_is_received_and_handed_off_without_outlook_change(self):
        incoming=self.stage(conducted='Nein',blank_optional=True,rating='')
        item=self.item(incoming)
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        state=return_review.view(self.db,item['official_document_id'])
        self.assertEqual(state['variant'],'administrative')
        self.assertTrue(state['complete'])
        self.assertFalse(state['scan_required']);self.assertFalse(state['scan_missing'])
        self.assertTrue(Path(state['handoff']['destination']).name.endswith('_111113.pdf'))
        self.assertEqual(resolve(self.db,self.case_id,'outlook')['obligation_status'],'open')
        case=self.db.execute('SELECT * FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()
        self.assertEqual(case['overall_rating_code'],'')
        self.assertEqual(case['dialog_date'],'')
        self.assertIn('Verzicht – nicht durchgeführt',self.client.get('/arbeit/ruecklaeufe/'+str(state['id'])).text)
        self.assertEqual(self.stage(conducted='Nein',blank_optional=True,rating=''),incoming)

    def test_waiver_handoff_failure_keeps_decision_and_can_be_recovered(self):
        with patch('webapp.services.dossier_files.publish_copy',side_effect=OSError('Testfehler')):
            incoming=self.stage(conducted='Nein',blank_optional=True,rating='')
        item=self.item(incoming)
        self.assertEqual(item['status'],'imported')
        state=return_review.view(self.db,item['official_document_id'])
        self.assertEqual(state['handoff']['status'],'uncertain')
        self.assertEqual(resolve(self.db,self.case_id,'review')['obligation_status'],'complete')
        self.assertFalse(state['complete'])

    def test_name_pn_contradiction_stays_pending_with_comparison(self):
        other=self.db.execute("SELECT first_name,last_name FROM persons WHERE person_number<>'111113' ORDER BY person_number LIMIT 1").fetchone()
        incoming=self.stage(employee_name=' '.join(other))
        item=self.item(incoming)
        self.assertEqual(item['status'],'pending')
        page=self.client.get(f'/word-pdf-imports/{incoming}')
        self.assertIn('Formularidentität vergleichen',page.text)
        reviewed=json.loads(item['parsed_json'])
        with self.assertRaisesRegex(ValueError,'begründen'):
            pdfs.confirm_import(self.db,incoming,reviewed=reviewed,assignment='1',case_id=self.case_id,historical=False,reason='')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def test_missing_pn_uses_unique_form_name_without_filename_identity(self):
        name=self.db.execute("SELECT first_name,last_name FROM persons WHERE person_number='111113'").fetchone()
        incoming=self.stage(pn='',employee_name=' '.join(name))
        item=self.item(incoming)
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        self.assertEqual(json.loads(item['reviewed_json'])['identity_basis']['origin'],'unique_form_name')

    def test_previous_manager_needs_explicit_acceptance_or_continue_waiting(self):
        part=resolve(self.db,self.case_id,'outlook')
        manager=self.db.execute("SELECT pn FROM employees WHERE pn NOT IN ('111113','111116') LIMIT 1").fetchone()[0]
        assign(self.db,self.case_id,kind='outlook',manager_pn=manager,form_org_source='employee',period_start=part['period_start'],period_end=part['period_end'],expected_revision=0,reason='Synthetischer Übertritt')
        incoming=self.stage(kind='outlook')
        item=self.item(incoming)
        self.assertEqual(item['status'],'pending')
        self.assertIn('HR entscheidet',json.loads(item['parsed_json'])['automation']['reasons'][0])
        reviewed=json.loads(item['parsed_json'])
        with self.assertRaisesRegex(ValueError,'begründen'):
            pdfs.confirm_import(self.db,incoming,reviewed=reviewed,assignment='1',case_id=self.case_id,historical=False,reason='')
        self.db.rollback()
        response=self.client.post(f'/word-pdf-imports/{incoming}',data={'csrf_token':self.csrf,'revision':'0','action':'expect_current','checked':'yes','case_id':self.case_id,'reason':'Aktuelle Vereinbarung von neuer Führungskraft nötig'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(resolve(self.db,self.case_id,'outlook')['obligation_status'],'open')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)
        self.assertEqual(self.item(incoming)['case_id'],self.case_id)
        casepage=self.client.get(f'/arbeit/dialogteile/{self.case_id}/outlook')
        self.assertIn('Eingereichtes Dokument nicht übernommen',casepage.text)
        self.assertIn('Aktuelle Vereinbarung von neuer Führungskraft nötig',casepage.text)
        self.assertEqual(self.db.execute('SELECT dismissed FROM workflow_pdf_state WHERE import_id=?',(incoming,)).fetchone()[0],1)

    def test_mail_repeats_intranet_upload_without_second_case_or_copy(self):
        from datetime import datetime, timezone
        from webapp.adapters.outlook import InboundMessage, InboundAttachment
        from webapp.services.mail_intake import process_inbound_messages
        incoming=self.stage(year=2024)
        before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        message=InboundMessage('new-entry','<new-entry@example.invalid>','test@example.invalid','MD',datetime.now(timezone.utc),(InboundAttachment(1,'Rueckblick_Intranet.pdf',(self.root/'return.pdf').read_bytes()),))
        moved=[]
        process_inbound_messages(self.db,messages=[message],inbox_dir=self.root/'mail',pdf_dir=self.root/'pdfs',handoff_dir=self.root/'handoff',target_folder='MD',move_message=lambda *args:moved.append(args))
        self.assertEqual(len(moved),1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_return_handoffs').fetchone()[0],1)
        self.assertEqual(self.item(incoming)['status'],'imported')

    def test_two_matching_parts_stay_pending(self):
        from webapp.services.dialog_events import create_manual_event
        create_manual_event(self.db,employee_pn='111113',assignment_number='1',manager_pn='111116',event_type='interim',required_scope='review_only',review_year=2025,period_start='2025-01-01',period_end='2025-12-31',reason='Zweiter synthetischer Auftrag')
        incoming=self.stage()
        self.assertEqual(self.item(incoming)['status'],'pending')
        self.assertIn('Mehrere Rückblicke oder Ausblicke',json.loads(self.item(incoming)['parsed_json'])['automation']['reasons'][0])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def test_previous_manager_can_be_accepted_with_documented_reason(self):
        part=resolve(self.db,self.case_id,'outlook')
        manager=self.db.execute("SELECT pn FROM employees WHERE pn NOT IN ('111113','111116') LIMIT 1").fetchone()[0]
        assign(self.db,self.case_id,kind='outlook',manager_pn=manager,form_org_source='employee',period_start=part['period_start'],period_end=part['period_end'],expected_revision=0,reason='Synthetischer Übertritt')
        incoming=self.stage(kind='outlook')
        reviewed=json.loads(self.item(incoming)['parsed_json'])
        document=pdfs.confirm_import(self.db,incoming,reviewed=reviewed,assignment='1',case_id=self.case_id,historical=False,reason='HR übernimmt die Vereinbarung der früheren Führungskraft')
        state=return_review.view(self.db,document)
        self.assertEqual(state['manager_pn'],'111116')
        self.assertEqual(state['part']['manager_pn'],manager)
        self.assertNotEqual(state['part']['obligation_status'],'open')
        self.assertFalse(state['locally_staged'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],1)

    def test_missing_rating_or_contradictory_waiver_creates_no_document(self):
        for values in ({'rating':''},{'conducted':'Nein','rating':'Gut'}):
            incoming=self.stage(**values)
            self.assertEqual(self.item(incoming)['status'],'pending')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def combined(self, *, same_person):
        paths=[form_pdf(self.root/'first.pdf'),form_pdf(self.root/'second.pdf',kind='outlook',pn='111113' if same_person else '111112')]
        writer=PdfWriter()
        for path in paths:
            for page in PdfReader(path).pages:writer.add_page(page)
        combined=self.root/'combined.pdf';writer.write(combined)
        return combined

    def test_multi_person_pdf_cannot_import_or_attach_but_next_file_runs(self):
        path=self.combined(same_person=False)
        incoming=pdfs.stage_pdf(self.db,path,filename='Rueckblick_Sammelscan.pdf',directory=self.root/'inbox',auto_handoff_dir=self.root/'handoff')[0]
        item=self.item(incoming)
        self.assertEqual(item['status'],'pending')
        self.assertTrue(json.loads(item['parsed_json'])['multiple_people'])
        self.assertIn('Sammelscan manuell trennen',self.client.get(f'/word-pdf-imports/{incoming}').text)
        valid=self.stage(rating='Genügend')
        target=return_review.view(self.db,self.item(valid)['official_document_id'])
        with self.assertRaisesRegex(ValueError,'Sammelscan'):
            return_review.attach_evidence(self.db,target['id'],path=path,filename='Scan.pdf',directory=self.root/'evidence',revision=target['revision'],token=target['token'])
        self.assertEqual(self.item(valid)['status'],'imported')

    def test_common_pdf_is_shared_with_separate_signature_decisions(self):
        review=self.stage(rating='Genügend')
        outlook=self.stage(kind='outlook')
        doc1=self.item(review)['official_document_id'];doc2=self.item(outlook)['official_document_id']
        path=self.combined(same_person=True)
        incoming=pdfs.stage_pdf(self.db,path,filename='Rueckblick_Ausblick_Scan.pdf',directory=self.root/'inbox')[0]
        self.assertFalse(json.loads(self.item(incoming)['parsed_json']).get('multiple_people'))
        self.assertIn('Diesem Rücklauf als Scan zuordnen',self.client.get(f'/word-pdf-imports/{incoming}').text)
        first=return_review.view(self.db,doc1)
        return_review.attach_evidence(self.db,doc1,path=path,filename='Scan.pdf',directory=self.root/'evidence',revision=first['revision'],token=first['token'],import_id=incoming)
        page=self.client.get(f'/arbeit/ruecklaeufe/{doc1}')
        self.assertIn('Gemeinsamen Scan auch dem Ausblick zuordnen',page.text)
        second=return_review.view(self.db,doc2)
        self.assertEqual(self.client.post(f'/arbeit/ruecklaeufe/{doc2}',data={'action':'share','shared_from':doc1}).status_code,400)
        with self.assertRaisesRegex(ValueError,'gemeinsamer Scan'):
            return_review.attach_evidence(self.db,doc1,path=path,filename='scan.pdf',directory=self.root/'evidence',revision=return_review.view(self.db,doc1)['revision'],token=return_review.view(self.db,doc1)['token'],shared_from=doc1)
        response=self.client.post(f'/arbeit/ruecklaeufe/{doc2}',data={'csrf_token':self.csrf,'action':'share','shared_from':doc1,'both_parts':'yes','revision':second['revision'],'token':second['token']})
        self.assertEqual(response.status_code,302)
        first=return_review.view(self.db,doc1);second=return_review.view(self.db,doc2)
        self.assertEqual(first['evidence']['sha256'],second['evidence']['sha256'])
        self.assertEqual((first['due_file'],second['due_file']),('scan','scan'))
        return_review.handoff(self.db,doc1,directory=self.root/'handoff',revision=first['revision'],token=first['token'])
        self.assertEqual(return_review.view(self.db,doc1)['due_file'],'')
        self.assertEqual(return_review.view(self.db,doc2)['due_file'],'scan')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],2)
        first=return_review.view(self.db,doc1)
        self.assertEqual(pdfs.stage_pdf(self.db,path,filename='Nochmals.pdf',directory=self.root/'inbox')[0],incoming)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM hr_return_evidence').fetchone()[0],2)
