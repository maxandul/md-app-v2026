"""Snapshot differences and explicitly selected absence decisions."""
import json
import unittest
from tests import test_sap_staging as fixtures
from webapp.services import sap_staging as sap, sap_views, cycles


class SapSnapshotReviewTest(unittest.TestCase):
    setUp=fixtures.SapStagingTest.setUp
    tearDown=fixtures.SapStagingTest.tearDown
    frame=fixtures.SapStagingTest.frame
    preview=fixtures.SapStagingTest.preview
    row=fixtures.SapStagingTest.row
    sent=fixtures.SapStagingTest.sent

    def missing(self):
        frame=self.frame()
        return self.preview(frame[frame['ID_NO_ZERO'].astype(str)!='111113'])

    def deactivate(self,batch,**updates):
        row=self.row(batch)
        values=dict(selection={row['id']:row['revision']},contexts={row['id']:sap.context_token(self.db,'111113')},
                    checked=True,reason='Exportumfang geprüft; Person gehört nicht mehr zum aktuellen Bestand')
        values.update(updates)
        return sap.deactivate_missing(self.db,**values)

    def test_field_differences_visible_in_list_and_bulk_review_without_individual_navigation(self):
        frame=self.frame()
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','BsGrd']=80
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','Anredeschlüssel']='Frau'
        batch=self.preview(frame);row=self.row(batch)
        page=self.client.get('/stammdaten/abgleich',query_string={'batch_id':batch})
        self.assertIn('100 % → 80 %',page.text)
        self.assertIn('leer → Frau',page.text)
        selected=self.client.post('/stammdaten/abgleich/auswahl',data={'csrf_token':self.csrf,'selected':f"{row['id']}:{row['revision']}"})
        self.assertIn('100 % → 80 %',selected.text)
        self.assertIn('name="keep_dialogs"',selected.text)
        self.assertEqual(self.db.execute("SELECT employment_degree FROM employees WHERE pn='111113'").fetchone()[0],'100')

    def test_cosmetic_changes_can_close_followup_in_one_explicit_batch_confirmation(self):
        frame=self.frame()
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','OE Bez.']='Abteilung umbenannt'
        batch=self.preview(frame);row=self.row(batch)
        cases=[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')]
        self.client.post('/stammdaten/abgleich/uebernehmen',data={'csrf_token':self.csrf,
            'selected':f"{row['id']}:{row['revision']}",'checked':'yes','keep_dialogs':'yes',
            'review_context_'+str(row['id']):sap.context_token(self.db,'111113')})
        self.assertEqual(self.row(batch)['followup_status'],'done')
        self.assertEqual(cases,[tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases')])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM hr_sap_decisions WHERE change_id=? AND action='followup_done'",(row['id'],)).fetchone()[0],1)

    def test_without_batch_confirmation_cosmetic_followup_remains_open(self):
        self.sent()  # a cycle with a dispatch: the follow-up does not settle by following
        frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','BsGrd']=80
        batch=self.preview(frame);row=self.row(batch)
        sap.apply(self.db,{row['id']:row['revision']},reason='Daten geprüft')
        self.assertEqual(self.row(batch)['followup_status'],'open')

    def test_cosmetic_batch_confirmation_requires_current_conversation_review(self):
        frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','BsGrd']=80
        batch=self.preview(frame);row=self.row(batch)
        with self.assertRaisesRegex(ValueError,'Gesprächsstand'):
            sap.apply(self.db,{row['id']:row['revision']},reason='Geprüft',keep_dialogs=True)
        self.assertEqual(self.row(batch)['data_status'],'pending')

    def test_manager_date_and_disappearing_assignment_cannot_be_bulk_closed(self):
        self.sent()  # a cycle with a dispatch: the follow-up does not settle by following
        for key,value in [('Dir. Vorgesetzter (PN)','111114'),('Austritt','2026-12-31')]:
            with self.subTest(field=key):
                frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113',key]=value
                batch=self.preview(frame,key.replace(' ','_')+'.xlsx');row=self.row(batch)
                sap.apply(self.db,{row['id']:row['revision']},reason='Daten geprüft',keep_dialogs=True)
                self.assertEqual(self.row(batch)['followup_status'],'open')
        before={'person':{},'active':1,'employments':[{'assignment_number':'1'},{'assignment_number':'2'}]}
        after={'person':{},'active':1,'employments':[{'assignment_number':'1'}]}
        self.assertTrue(sap_views.structural_change(before,after))

    def test_absent_person_never_rendered_as_cleared_field_values(self):
        batch=self.missing()
        page=self.client.get('/stammdaten/abgleich',query_string={'batch_id':batch,'state':'missing'})
        self.assertIn('Austritt: nicht bekannt',page.text)
        self.assertIn('Bisherige Daten bleiben erhalten',page.text)
        self.assertIn('/fehlende/auswahl',page.text)
        self.assertEqual(sap_views.comparison(json.loads(self.row(batch)['before_json']),{}),[])
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)

    def test_deactivation_is_explicit_and_preserves_dates_cases_and_obligations(self):
        self.sent()
        batch=self.missing();before=sap.snapshot(self.db,'111113')
        tables=('dialog_cases','dialog_events','document_obligations','official_documents','word_dispatch_packages')
        preserved={t:[tuple(r) for r in self.db.execute('SELECT * FROM '+t)] for t in tables}
        other=sap.snapshot(self.db,'111115')
        self.assertEqual(self.deactivate(batch),1)
        after=sap.snapshot(self.db,'111113')
        self.assertEqual(after['active'],0)
        self.assertTrue(all(e['active']==0 for e in after['employments']))
        self.assertEqual([e['exit_date'] for e in after['employments']],[e['exit_date'] for e in before['employments']])
        for t in tables:self.assertEqual(preserved[t],[tuple(r) for r in self.db.execute('SELECT * FROM '+t)])
        self.assertEqual(sap.snapshot(self.db,'111115'),other)
        self.assertEqual(self.row(batch)['followup_status'],'open')
        record=self.db.execute("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='deactivate_missing'",(self.row(batch)['id'],)).fetchone()[0]
        self.assertFalse(json.loads(record)['exit_date_inferred'])
        from webapp.db import init_db
        init_db(self.db)
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],0)
        page=self.client.get('/stammdaten/abgleich',query_string={'batch_id':batch,'state':'missing'})
        self.assertIn('Nicht mehr im aktuellen Bestand bestätigt',page.text)
        with self.assertRaises(ValueError):self.deactivate(batch)

    def test_deactivation_requires_confirmation_current_snapshot_and_context(self):
        batch=self.missing();row=self.row(batch)
        with self.assertRaisesRegex(ValueError,'bestätigen'):self.deactivate(batch,checked=False)
        with self.assertRaisesRegex(ValueError,'inzwischen geändert'):self.deactivate(batch,contexts={row['id']:'stale'})
        with self.db:self.db.execute("UPDATE employees SET salutation='frau' WHERE pn='111113'")
        with self.assertRaisesRegex(ValueError,'inzwischen geändert'):self.deactivate(batch)
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)

    def test_changed_or_superseded_person_cannot_be_deactivated_as_missing(self):
        batch=self.missing()
        frame=self.frame();frame.loc[frame['ID_NO_ZERO'].astype(str)=='111113','OE Bez.']='Neue OE'
        self.preview(frame,'reappeared.xlsx')
        with self.assertRaisesRegex(ValueError,'nicht fehlende'):self.deactivate(batch)
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)

    def test_deactivation_rolls_back_all_selected_people_on_one_invalid_row(self):
        frame=self.frame();frame=frame[~frame['ID_NO_ZERO'].astype(str).isin(['111113','111115'])]
        batch=self.preview(frame);first=self.row(batch);second=self.row(batch,'111115')
        with self.assertRaises(ValueError):sap.deactivate_missing(self.db,
            {first['id']:first['revision'],second['id']:second['revision']},
            contexts={first['id']:sap.context_token(self.db,'111113'),second['id']:'stale'},checked=True,reason='Geprüft')
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)
        self.assertEqual(sap.snapshot(self.db,'111115')['active'],1)

    def test_absence_stays_resolved_in_later_snapshots_and_reappearance_can_reactivate(self):
        batch=self.missing();self.deactivate(batch)
        frame=self.frame();frame=frame[frame['ID_NO_ZERO'].astype(str)!='111113'].copy()
        frame.loc[frame['ID_NO_ZERO'].astype(str)=='111115','OE Bez.']='Andere Bezeichnung'
        later=self.preview(frame,'later.xlsx')
        self.assertEqual(self.row(later)['data_status'],'retained')
        self.assertFalse(any(r['person_number']=='111113' for r in sap.changes(self.db,later,state='open')['rows']))
        reappeared=self.preview(self.frame(),'returned.xlsx');row=self.row(reappeared)
        sap.apply(self.db,{row['id']:row['revision']},reason='Person wieder im aktuellen Export')
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)

    def test_confirmed_absence_excluded_from_new_cycle_but_existing_case_remains(self):
        self.sent()
        batch=self.missing();self.deactivate(batch)
        imported=self.db.execute('SELECT MAX(id) FROM sap_imports').fetchone()[0]
        new=cycles.create_cycle(self.db,review_year=2027,sap_import_id=imported)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM dialog_cases WHERE cycle_id=? AND employee_pn='111113'",(new,)).fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT active FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],1)

    def test_missing_routes_require_csrf_and_confirmation_and_show_exact_selection(self):
        batch=self.missing();row=self.row(batch)
        values={'selected':f"{row['id']}:{row['revision']}",'batch_id':batch,'state':'missing'}
        self.assertEqual(self.client.post('/stammdaten/abgleich/fehlende/auswahl',data=values).status_code,400)
        page=self.client.post('/stammdaten/abgleich/fehlende/auswahl',data={**values,'csrf_token':self.csrf})
        self.assertIn('1 fehlende Person(en)',page.text)
        self.assertIn('Es wird kein Austrittsdatum gesetzt',page.text)
        self.assertIn('context_'+str(row['id']),page.text)
        context=sap.context_token(self.db,'111113')
        values.update(csrf_token=self.csrf,reason='Exportumfang geprüft',**{'context_'+str(row['id']):context})
        self.client.post('/stammdaten/abgleich/fehlende/bestaetigen',data=values)
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],1)
        self.client.post('/stammdaten/abgleich/fehlende/bestaetigen',data={**values,'checked':'yes'})
        self.assertEqual(sap.snapshot(self.db,'111113')['active'],0)

    def test_manager_identifiers_and_all_permission_fields_are_compared(self):
        before={'person':{},'active':1,'employments':[{'assignment_number':'1','managers':['1'],'manager_names':['Gleicher Name'],
            'permissions':[{'permission':'alt','permission_for':'Verein'}]}]}
        after={'person':{},'active':1,'employments':[{'assignment_number':'1','managers':['2'],'manager_names':['Gleicher Name'],
            'permissions':[{'permission':'neu','permission_for':'Verein'}]}]}
        changed=[r for r in sap_views.comparison(before,after) if r['changed']]
        self.assertTrue(any('Führungskraft' in r['label'] for r in changed))
        self.assertTrue(any('Bewilligungen' in r['label'] for r in changed))


if __name__=='__main__':unittest.main()
