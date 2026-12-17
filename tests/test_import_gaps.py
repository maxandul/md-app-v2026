"""Real synthetic PDFs: optional text uncertainty and bounded intake periods."""
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path
import unittest

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from tests import test_goal_workflow as fixtures
from tests.e2_pdf_factory import form_pdf
from webapp.adapters.outlook import InboundAttachment, InboundMessage
from webapp.services import analytics, return_review, sap_export, word_pdf_imports
from webapp.services.dialog_events import create_manual_event
from webapp.services.mail_intake import process_inbound_messages


class ImportGapTest(unittest.TestCase):
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def setUp(self):
        fixtures.GoalWorkflowTest.setUp(self)
        self.app.config['HR_RETURN_AUTOMATION'] = True

    def pdf(self, *, extra='', label='', replacement_font=False, **kwargs):
        path = form_pdf(self.root/'input.pdf', **kwargs)
        if extra or label:
            raw = io.BytesIO()
            c = canvas.Canvas(raw, pagesize=(595,842), invariant=1)
            font='Helvetica'
            if replacement_font:
                import reportlab
                from reportlab.pdfbase import pdfmetrics
                from reportlab.pdfbase.ttfonts import TTFont
                pdfmetrics.registerFont(TTFont('MDTestVera',str(Path(reportlab.__file__).parent/'fonts/Vera.ttf')))
                font='MDTestVera'
            if label:
                c.setFont('Helvetica',9);c.drawString(40,350,label)
            c.setFillColorRGB(.882,.965,1);c.rect(40,300,513,30,fill=1,stroke=0)
            c.setFillColorRGB(0,0,0);c.setFont(font,9);c.drawString(44,315,extra)
            c.save()
            writer = PdfWriter(clone_from=path)
            writer.pages[0].merge_page(PdfReader(raw).pages[0])
            writer.write(path)
        return path

    def stage(self, path):
        return word_pdf_imports.stage_pdf(self.db,path,filename='Rueckblick_falsche_Beschriftung_999999.pdf',
            directory=self.root/'queue',auto_handoff_dir=self.root/'handoff')[0]

    def item(self, incoming):
        return self.db.execute('SELECT * FROM word_pdf_imports WHERE id=?',(incoming,)).fetchone()

    def report(self):
        return analytics.analytics_data(self.db,cycle_id=self.cycle_id,minimum_group_size=1)

    def bounded_employment(self):
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='2025-03-15',exit_date='2025-09-30' WHERE person_number='111113'")

    def test_duplicate_optional_narrative_is_received_but_not_counted_as_zero(self):
        path = self.pdf(extra='Nicht sicher zugeordnete zweite Antwort',label='Gibt es allgemeine Bemerkungen?')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        item = self.item(self.stage(path))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        saved = json.loads(item['reviewed_json'])
        self.assertIn('narratives.general_comment',saved['unavailable_content'])
        self.assertNotIn('general_comment',saved['narratives'])
        section = json.loads(self.db.execute('SELECT data_json FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0])['review']
        self.assertNotIn('general_comment',section['word_counts'])
        self.assertEqual(self.report()['rating_group_size'],1)
        state = return_review.view(self.db,item['official_document_id'])
        self.assertTrue(state['complete']);self.assertEqual(state['sha256'],digest)
        self.assertIn('teilweise nicht zuverlässig',self.client.get('/arbeit/ruecklaeufe/'+str(item['official_document_id'])).text)

    def test_replacement_glyph_in_pdf_text_does_not_become_a_known_word_count(self):
        item=self.item(self.stage(self.pdf(extra='Unlesbares Wort \ufffd',replacement_font=True)))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        parsed=json.loads(item['parsed_json'])
        # Some PDF font maps decode the missing glyph as NUL, others as U+FFFD.
        self.assertRegex(parsed['text'],'[\ufffd\x00]')
        self.assertTrue(any('nicht vollständig lesbar' in w for w in parsed['content_warnings']))
        self.assertEqual(self.report()['word_statistics']['assessments']['missing'],1)

    def test_uncertain_continuation_preserves_rating_sap_and_unknown_competencies_across_channels(self):
        path = self.pdf(extra='Nicht eindeutig zugeordnete Fortsetzung')
        incoming = self.stage(path);item = self.item(incoming)
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        report = self.report()
        self.assertEqual(report['person_statistics']['review_competencies']['missing'],1)
        self.assertEqual(report['word_statistics']['assessments']['count'],0)
        self.assertEqual(report['word_statistics']['assessments']['missing'],1)
        self.assertEqual(report['rating_group_size'],1)
        self.assertEqual(next(r for r in sap_export.inspect_sap_upload(self.db,self.cycle_id) if r['case_id']==self.case_id)['state'],'ready')
        state = return_review.view(self.db,item['official_document_id'])
        target = Path(state['handoff']['destination']);target.unlink()
        mail = InboundMessage('gap-mail','<gap@example.invalid>','test@example.invalid','Rückblick',
            datetime.now(timezone.utc),(InboundAttachment(1,'Rueckblick.pdf',path.read_bytes()),))
        moved=[]
        process_inbound_messages(self.db,messages=[mail],inbox_dir=self.root/'inbox',pdf_dir=self.root/'mailpdf',
            handoff_dir=self.root/'handoff',target_folder='MD',move_message=lambda *a:moved.append(a))
        self.assertEqual(len(moved),1);self.assertFalse(target.exists())
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],1)
        self.assertEqual(self.stage(path),incoming)

    def test_uncertain_outlook_goals_are_not_a_zero_or_a_new_goal_source(self):
        item = self.item(self.stage(self.pdf(kind='outlook',extra='Unklare Fortsetzung')))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        report = self.report()
        for group in ('performance_goals','development_goals','development_competencies'):
            self.assertEqual(report['person_statistics'][group]['missing'],1)
        self.assertEqual(report['form_fields'][0]['performance_goal_count'],'')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_pdf_goal_versions').fetchone()[0],0)

    def test_unreadable_start_keeps_end_and_original_provenance_through_sap(self):
        self.bounded_employment()
        path = self.pdf(raw_period_start='unlesbar',period_end='2025-08-31')
        original = path.read_bytes();item = self.item(self.stage(path))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        saved = json.loads(item['reviewed_json'])
        self.assertEqual(saved['data']['period_start'],'2025-03-15')
        self.assertEqual(saved['data']['period_end'],'2025-08-31')
        self.assertEqual(saved['period_normalization']['period_start']['original'],'unlesbar')
        self.assertEqual(Path(item['stored_path']).read_bytes(),original)
        state = return_review.view(self.db,item['official_document_id'])
        self.assertTrue(state['complete'])
        self.assertIn('unlesbar',self.client.get('/arbeit/ruecklaeufe/'+str(item['official_document_id'])).text)
        row = next(r for r in sap_export.inspect_sap_upload(self.db,self.cycle_id) if r['case_id']==self.case_id)
        self.assertEqual(row['state'],'ready')
        self.assertEqual(row['evidence']['original_period_start'],'unlesbar')
        self.assertTrue(row['evidence']['period_normalized'])
        batch = sap_export.create_sap_upload_batch(self.db,cycle_id=self.cycle_id,
            template_path=Path(__file__).resolve().parents[1]/'templates/massenupload.xlsx',output_dir=self.root/'sap')
        self.assertEqual(batch['row_count'],1)
        exported = self.db.execute('SELECT * FROM sap_export_rows').fetchone()
        self.assertEqual((exported['assessment_period_start'],exported['assessment_period_end']),('2025-03-15','2025-08-31'))
        self.assertEqual(json.loads(exported['evidence_json'])['original_period_start'],'unlesbar')

    def test_valid_partial_period_survives_import_unchanged(self):
        self.bounded_employment()
        item = self.item(self.stage(self.pdf(period_start='2025-05-01',period_end='2025-08-31')))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        saved=json.loads(item['reviewed_json'])
        self.assertNotIn('period_normalization',saved)
        self.assertEqual((saved['data']['period_start'],saved['data']['period_end']),('2025-05-01','2025-08-31'))
        self.assertTrue(return_review.view(self.db,item['official_document_id'])['complete'])

    def test_full_year_is_clipped_to_entry_and_exit(self):
        self.bounded_employment()
        item = self.item(self.stage(self.pdf()))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        saved=json.loads(item['reviewed_json'])
        self.assertEqual((saved['data']['period_start'],saved['data']['period_end']),('2025-03-15','2025-09-30'))
        self.assertEqual(saved['period_normalization']['period_start']['original'],'2025-01-01')

    def test_invalid_start_and_missing_end_are_normalized_independently(self):
        self.bounded_employment()
        item = self.item(self.stage(self.pdf(raw_period_start='31.02.2025',raw_period_end='')))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        saved=json.loads(item['reviewed_json'])
        self.assertEqual((saved['data']['period_start'],saved['data']['period_end']),('2025-03-15','2025-09-30'))

    def test_reversed_dates_use_the_whole_bounded_period(self):
        self.bounded_employment()
        item = self.item(self.stage(self.pdf(period_start='2025-09-01',period_end='2025-05-01',raw_dialog_date='15.07.2025')))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        saved=json.loads(item['reviewed_json'])
        self.assertEqual((saved['data']['period_start'],saved['data']['period_end']),('2025-03-15','2025-09-30'))

    def test_normalized_rating_d_is_filed_and_still_needs_the_scan(self):
        item=self.item(self.stage(self.pdf(raw_period_start='unlesbar',rating='Genügend')))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        state=return_review.view(self.db,item['official_document_id'])
        self.assertEqual(state['mark'],'Scan erforderlich');self.assertFalse(state['complete'])
        self.assertEqual(len(list((self.root/'handoff').glob('*.pdf'))),1)
        self.assertEqual(next(r for r in sap_export.inspect_sap_upload(self.db,self.cycle_id) if r['case_id']==self.case_id)['state'],'ready')

    def test_multiple_matching_parts_remain_pending_without_changes(self):
        create_manual_event(self.db,employee_pn='111113',assignment_number='1',manager_pn='111116',
            event_type='interim',required_scope='review_only',review_year=2025,
            period_start='2025-01-01',period_end='2025-12-31',reason='Fiktiver zweiter Auftrag')
        item=self.item(self.stage(self.pdf(raw_period_start='unlesbar')))
        self.assertEqual(item['status'],'pending')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)
        self.assertIn('Mehrere Rückblicke oder Ausblicke',item['parsed_json'])

    def test_missing_year_or_rating_and_identity_conflicts_stay_pending(self):
        for values in ({'raw_period_start':'unlesbar','raw_period_end':'unlesbar'},
                       {'period_start':'2024-12-01','period_end':'2025-08-31'},
                       {'raw_period_start':'unlesbar','rating':''},
                       {'raw_period_start':'unlesbar','employee_name':'Ganz Andereperson'},
                       {'raw_period_start':'unlesbar','manager':'999999'}):
            with self.subTest(values=values):
                item=self.item(self.stage(self.pdf(**values)))
                self.assertEqual(item['status'],'pending',item['parsed_json'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def test_contradictory_protocol_text_is_not_an_optional_warning(self):
        item=self.item(self.stage(self.pdf(extra='Trotz Ja fehlt eine Bewilligung',
            label='Falls nicht vollständig und/oder aktuell, bitte präzisieren:')))
        self.assertEqual(item['status'],'pending',item['parsed_json'])
        self.assertIn('gleichzeitig',item['parsed_json'])

    def test_automation_disabled_keeps_the_fault_for_manual_review(self):
        self.app.config['HR_RETURN_AUTOMATION']=False
        item=self.item(self.stage(self.pdf(raw_period_start='unlesbar')))
        self.assertEqual(item['status'],'pending')
        self.assertEqual(json.loads(item['parsed_json'])['data']['period_start'],'')
        self.assertFalse(item['reviewed_json'])

    def test_missing_entry_date_is_not_used_to_rule_out_a_possible_assignment(self):
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='' WHERE person_number='111113'")
        item=self.item(self.stage(self.pdf(raw_period_start='unlesbar')))
        self.assertEqual(item['status'],'pending')
        self.assertIn('Eintrittsdatum',item['parsed_json'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def test_normalization_does_not_bypass_a_competing_pending_return(self):
        first=self.item(self.stage(self.pdf(raw_period_start='unlesbar',rating='')))
        self.assertEqual(first['status'],'pending')
        second=self.item(self.stage(self.pdf(period_start='2025-05-01',period_end='2025-08-31')))
        self.assertEqual(second['status'],'pending')
        self.assertIn('weiterer ungeklärter Rücklauf',second['parsed_json'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM official_documents').fetchone()[0],0)

    def test_duplicate_nonconducted_reason_remains_a_blocking_process_conflict(self):
        item=self.item(self.stage(self.pdf(extra='Widersprüchliche zweite Begründung',label='Falls nein, hier Begründung')))
        self.assertEqual(item['status'],'pending')
        self.assertIn('Begründung der Nichtdurchführung mehrfach',item['parsed_json'])

    def test_unrequested_return_normalizes_only_one_employment_without_new_other_duties(self):
        self.bounded_employment()
        # A different explicit year has no existing part, but a known reporting line.
        with self.db:
            self.db.execute("UPDATE employment_assignments SET entry_date='2024-03-15',exit_date='' WHERE person_number='111113'")
            self.db.execute("UPDATE manager_assignments SET valid_from='2024-01-01' WHERE employment_id IN (SELECT id FROM employment_assignments WHERE person_number='111113')")
        before=self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0]
        item=self.item(self.stage(self.pdf(year=2024,raw_period_start='unlesbar')))
        self.assertEqual(item['status'],'imported',item['parsed_json'])
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM dialog_cases').fetchone()[0],before+1)
        kinds=[r[0] for r in self.db.execute('SELECT o.document_kind FROM document_obligations o JOIN dialog_events e ON e.id=o.dialog_event_id WHERE e.legacy_case_id=? AND o.required=1',(item['case_id'],))]
        self.assertEqual(kinds,['review'])
