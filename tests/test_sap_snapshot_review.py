"""Snapshot differences and decisions on people missing from the export."""
import json
import unittest
from tests import test_sap_staging as fixtures
from webapp.services import sap_staging as sap, sap_actions as actions, sap_overview, sap_views, cycles


class SapSnapshotReviewTest(unittest.TestCase):
    setUp=fixtures.SapStagingTest.setUp
    tearDown=fixtures.SapStagingTest.tearDown
    frame=fixtures.SapStagingTest.frame
    preview=fixtures.SapStagingTest.preview
    row=fixtures.SapStagingTest.row
    sent=fixtures.SapStagingTest.sent
    take_over=fixtures.SapStagingTest.take_over

    def missing(self):
        frame=self.frame()
        return self.preview(frame[frame['ID_NO_ZERO'].astype(str)!='111113'])

    def deactivate(self,batch):
        """The group decision «left» for 111113 as the page posts it (``sap_actions.decide``)."""
        row=self.row(batch)
        return actions.decide(self.db,'missing',[actions.Entry(row['id'],row['revision'],'left')])

    def test_field_differences_visible_in_history_without_individual_navigation(self):
        frame=self.frame()
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','BsGrd']=80
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','Anredeschlüssel']='Frau'
        batch=self.preview(frame)
        page=self.client.get('/stammdaten/abgleich',query_string={'batch_id':batch})
        self.assertIn('100 % → 80 %',page.text)
        self.assertIn('leer → Frau',page.text)
        self.assertIn('Noch nicht übernommen',page.text)
        self.assertEqual(self.db.execute("SELECT employment_degree FROM employees WHERE pn='111113'").fetchone()[0],'100')

    def test_cosmetic_changes_are_taken_over_without_followup_and_keep_the_dialogs(self):
        self.sent()  # a cycle with a dispatch: nothing settles by following
        for key,value in [('OE Bez.','Abteilung umbenannt'),('BsGrd',80)]:
            with self.subTest(field=key):
                frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113',key]=value
                batch=self.preview(frame,key.replace(' ','_')+'.xlsx');row=self.row(batch)
                cases=[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')]
                self.assertIsNotNone(self.take_over(batch))
                self.assertEqual((self.row(batch)['data_status'],self.row(batch)['followup_status']),('applied','none'))
                self.assertEqual(cases,[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')])
                audit=json.loads(self.db.execute("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='auto_apply'",(row['id'],)).fetchone()[0])
                self.assertEqual((audit['followup'],audit['reasons']),('none',[]))

    def test_manager_date_and_disappearing_assignment_keep_a_followup_open(self):
        self.sent()  # a cycle with a dispatch: the follow-up does not settle by following
        for key,value in [('Dir. Vorgesetzter (PN)','111114'),('Austritt','2026-12-31')]:
            with self.subTest(field=key):
                frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113',key]=value
                batch=self.preview(frame,key.replace(' ','_')+'.xlsx')
                self.take_over(batch)
                self.assertEqual(self.row(batch)['followup_status'],'open')
        before={'person':{},'active':1,'employments':[{'assignment_number':'1'},{'assignment_number':'2'}]}
        after={'person':{},'active':1,'employments':[{'assignment_number':'1'}]}
        self.assertTrue(sap_views.structural_change(before,after))

    def test_absent_person_never_rendered_as_cleared_field_values(self):
        batch=self.missing()
        page=self.client.get('/stammdaten/abgleich',query_string={'batch_id':batch,'kind':'missing'})
        self.assertIn('Fehlt in der Datei. Austritt: nicht bekannt.',page.text)
        self.assertNotIn('→ leer',page.text)
        self.assertNotIn('/fehlende/auswahl',page.text)
        self.assertEqual(sap_views.comparison(json.loads(self.row(batch)['before_json']),{}),[])
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)

    def test_deactivation_is_explicit_and_preserves_dates_cases_and_obligations(self):
        self.sent()
        batch=self.missing();before=sap.snapshot(self.db,'111113')
        tables=('dialog_cases','dialog_events','document_obligations','official_documents','word_dispatch_packages')
        preserved={t:[tuple(r) for r in self.db.execute('SELECT * FROM '+t)] for t in tables}
        other=sap.snapshot(self.db,'111115')
        self.assertEqual(self.deactivate(batch).decided,1)
        after=sap.snapshot(self.db,'111113')
        self.assertEqual(after['active'],0)
        self.assertTrue(all(e['active']==0 for e in after['employments']))
        self.assertEqual([e['exit_date'] for e in after['employments']],[e['exit_date'] for e in before['employments']])
        for t in tables:self.assertEqual(preserved[t],[tuple(r) for r in self.db.execute('SELECT * FROM '+t)])
        self.assertEqual(sap.snapshot(self.db,'111115'),other)
        # The open parts stay; the exit and its open parts were decided in this one step (no second row).
        self.assertEqual(self.row(batch)['followup_status'],'none')
        record=self.db.execute("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='missing_left'",(self.row(batch)['id'],)).fetchone()[0]
        self.assertFalse(json.loads(record)['exit_date_inferred'])
        self.assertEqual(json.loads(record)['settled'],['exit_or_inactive'])
        from webapp.db import init_db
        init_db(self.db)
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],0)
        page=self.client.get('/stammdaten/abgleich',query_string={'batch_id':batch,'kind':'missing'})
        self.assertIn('Fehlt in der Datei; als ausgetreten vermerkt.',page.text)
        self.assertEqual(self.deactivate(batch).stale,1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_sap_decisions WHERE change_id=?",(self.row(batch)['id'],)).fetchone()[0],1)

    def test_deactivation_requires_current_snapshot(self):
        batch=self.missing()
        with self.db:self.db.execute("UPDATE employees SET salutation='frau' WHERE pn='111113'")
        result=self.deactivate(batch)
        self.assertEqual((result.decided,result.stale),(0,1))
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)
        self.assertEqual(self.row(batch)['data_status'],'pending')

    def test_changed_or_superseded_person_cannot_be_deactivated_as_missing(self):
        batch=self.missing()
        frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','OE Bez.']='Neue OE'
        self.preview(frame,'reappeared.xlsx')
        self.assertEqual(self.deactivate(batch).stale,1)
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)

    def test_absence_stays_resolved_in_later_snapshots_and_reappearance_can_reactivate(self):
        batch=self.missing();self.deactivate(batch)
        frame=self.frame();frame=frame[frame['ID_NO_ZERO'].astype(str)!='111113'].copy()
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111115','OE Bez.']='Andere Bezeichnung'
        later=self.preview(frame,'later.xlsx')
        self.assertEqual(self.row(later)['data_status'],'retained')
        self.assertFalse(any(r['person_number']=='111113' for g in sap_overview.overview(self.db)['groups'] for r in g['rows']))
        reappeared=self.preview(self.frame(),'returned.xlsx')
        self.assertEqual(self.row(reappeared)['category'],'changed')
        self.take_over(reappeared)
        self.assertEqual(self.row(reappeared)['data_status'],'applied')
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)

    def test_confirmed_absence_excluded_from_new_cycle_but_existing_case_remains(self):
        self.sent()
        batch=self.missing();self.deactivate(batch)
        imported=self.db.execute('SELECT MAX(id) FROM sap_imports').fetchone()[0]
        new=cycles.create_cycle(self.db,review_year=2027,sap_import_id=imported)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM dialog_cases WHERE cycle_id=? AND employee_pn='111113'",(new,)).fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT active FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],1)

    def test_manager_identifiers_and_all_permission_fields_are_compared(self):
        before={'person':{},'active':1,'employments':[{'assignment_number':'1','managers':['1'],'manager_names':['Gleicher Name'],
            'permissions':[{'permission':'alt','permission_for':'Verein'}]}]}
        after={'person':{},'active':1,'employments':[{'assignment_number':'1','managers':['2'],'manager_names':['Gleicher Name'],
            'permissions':[{'permission':'neu','permission_for':'Verein'}]}]}
        changed=[r for r in sap_views.comparison(before,after) if r['changed']]
        self.assertTrue(any('Führungskraft' in r['label'] for r in changed))
        self.assertTrue(any('Bewilligungen' in r['label'] for r in changed))


if __name__=='__main__':unittest.main()
