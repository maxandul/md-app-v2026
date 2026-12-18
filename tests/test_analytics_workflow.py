"""Synthetic analytics acceptance: historical parts, valid populations and 1,105 cases."""
import hashlib
import json
import time
import unittest
from pathlib import Path
from tests import test_goal_workflow as fixtures
from webapp.services import analytics, part_responsibilities as parts
from webapp.services.text_metrics import word_count, goal_word_count


class AnalyticsWorkflowTest(unittest.TestCase):
    setUp=fixtures.GoalWorkflowTest.setUp
    tearDown=fixtures.GoalWorkflowTest.tearDown

    def part(self,kind='review',*,section=None,block=None,case=None):
        case=case or self.case_id
        c=self.db.execute('SELECT * FROM dialog_cases WHERE case_id=?',(case,)).fetchone()
        event=self.db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?',(case,)).fetchone()
        payload=json.loads(c['data_json'] or '{}')
        data=dict(conducted='ja',dialog_date='2025-12-15')
        data.update(section or {});payload[kind]=data
        form=dict(source='word_pdf',conducted=data['conducted'],dialog_date=data['dialog_date'],
            rating='C' if kind=='review' else '',period_start='2025-01-01' if kind=='review' else '2026-01-01',
            period_end='2025-12-31' if kind=='review' else '2026-12-31')
        form.update(block or {})
        raw=json.dumps([case,kind,data,form],ensure_ascii=False,sort_keys=True).encode();sha=hashlib.sha256(raw).hexdigest()
        path=self.root/(sha+'.pdf');path.write_bytes(raw)
        with self.db:
            self.db.execute('UPDATE official_documents SET is_current=0 WHERE case_id=? AND document_kind=?',(case,kind))
            obligation=self.db.execute('SELECT id FROM document_obligations WHERE dialog_event_id=? AND document_kind=?',(event['id'],kind)).fetchone()
            doc=self.db.execute('''INSERT INTO official_documents(case_id,dialog_event_id,document_obligation_id,cycle_id,employee_pn,manager_pn,
                document_kind,variant,original_filename,stored_path,sha256,received_at,data_block_json)
                VALUES (?,?,?,?,?,?,?,'digital','synthetic.pdf',?,?,?,?)''',
                (case,event['id'],obligation[0],c['cycle_id'],c['employee_pn'],c['manager_pn'],kind,str(path),sha,'2026-12-06',json.dumps(form))).lastrowid
            self.db.execute("UPDATE dialog_cases SET data_json=?,official_scope='full' WHERE case_id=?",(json.dumps(payload),case))
            if kind=='review':self.db.execute("UPDATE dialog_cases SET dialog_date=?,overall_rating_code=? WHERE case_id=?",(data['dialog_date'],form['rating'],case))
            self.db.execute("UPDATE document_obligations SET status='received' WHERE id=?",(obligation[0],))
        return doc

    def report(self,**kwargs):
        return analytics.analytics_data(self.db,cycle_id=self.cycle_id,minimum_group_size=1,**kwargs)

    def copy(self,table,source,**updates):
        values={k:v for k,v in dict(source).items() if k!='id'};values.update(updates)
        keys=list(values)
        return self.db.execute('INSERT INTO '+table+' ('+','.join(keys)+') VALUES ('+','.join('?' for _ in keys)+')',[values[k] for k in keys]).lastrowid

    def extra_case(self):
        c=self.db.execute('SELECT * FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()
        e=self.db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?',(self.case_id,)).fetchone()
        key='synthetic-other-case'
        self.copy('dialog_cases',c,case_id=key,data_json='{}',dialog_date='',overall_rating_code='')
        event=self.copy('dialog_events',e,event_id=key,legacy_case_id=key,sap_leading=0)
        for o in self.db.execute('SELECT * FROM document_obligations WHERE dialog_event_id=?',(e['id'],)).fetchall():
            self.copy('document_obligations',o,obligation_id=key+o['document_kind'],dialog_event_id=event,fulfilled_document_id=None,status='open')
        self.db.commit();return key

    def test_review_and_outlook_use_separate_historical_oes_and_filter_options(self):
        self.part(section={'competencies':[{'competency':'Kooperation','text':'Gemeinsam gut arbeiten'}]})
        self.part('outlook',section={'performance_goals':[],'development_goals':[]})
        for kind,unit in [('review','Alte Formular-OE'),('outlook','Neue Formular-OE')]:
            p=parts.resolve(self.db,self.case_id,kind)
            parts.assign(self.db,self.case_id,kind=kind,manager_pn=p['manager_pn'],form_org_source='employee',
                period_start=p['period_start'],period_end=p['period_end'],expected_revision=0,reason='Synthetischer Übertritt')
            self.db.execute('UPDATE hr_part_responsibilities SET form_org_unit=? WHERE obligation_id=?',(unit,p['obligation_id']));self.db.commit()
        old=self.report(org_unit='Alte Formular-OE');new=self.report(org_unit='Neue Formular-OE')
        self.assertEqual([r['dialog_part'] for r in old['timings']],['Rückblick'])
        self.assertEqual([r['dialog_part'] for r in new['timings']],['Ausblick'])
        self.assertEqual(old['rating_group_size'],1);self.assertEqual(new['rating_group_size'],0)
        self.assertEqual(old['same_day']['valid'],1);self.assertEqual(new['same_day']['valid'],0)
        self.assertIn('Alte Formular-OE',analytics.analysis_options(self.db)['org_units'])
        self.assertTrue(all(r['form_org_unit']=='Alte Formular-OE' for r in old['part_status']))

    def test_import_replacement_date_is_excluded_from_timings_and_pairs_not_ratings(self):
        doc=self.part(section={'dialog_date':'2026-12-07'})
        self.part('outlook',section={'dialog_date':'2026-12-07'})
        with self.db:
            imp=self.db.execute("INSERT INTO word_pdf_imports(original_filename,stored_path,sha256,parsed_json,reviewed_json,created_at) VALUES ('x.pdf','synthetic','replacement',?,?,?)",(json.dumps({'data':{'dialog_date':''}}),json.dumps({'filled_fields':{'dialog_date':{'origin':'current_date','value':'2026-12-07'}}}),'2026-12-06')).lastrowid
            block=json.loads(self.db.execute('SELECT data_block_json FROM official_documents WHERE id=?',(doc,)).fetchone()[0]);block['word_pdf_import_id']=imp
            self.db.execute('UPDATE official_documents SET data_block_json=? WHERE id=?',(json.dumps(block),doc))
        r=self.report();self.assertEqual([v['dialog_part'] for v in r['timings']],['Ausblick'])
        self.assertEqual(r['timing_missing']['review'],1);self.assertEqual(r['same_day']['valid'],0);self.assertEqual(r['rating_group_size'],1)
        self.assertEqual(next(v for v in r['form_fields'] if v['dialog_part']=='Rückblick')['dialog_date'],'')
        self.db.execute("UPDATE dialog_cases SET dialog_date='2025-12-16' WHERE case_id=?",(self.case_id,));self.db.commit()
        self.assertEqual(len(self.report()['timings']),2)

    def test_an_outlook_without_its_own_date_never_inherits_the_event_date(self):
        self.part();self.part('outlook',section={'dialog_date':''})
        self.db.execute("UPDATE dialog_events SET dialog_date='2025-12-15' WHERE legacy_case_id=?",(self.case_id,));self.db.commit()
        r=self.report();self.assertEqual(len(r['timings']),1);self.assertEqual(r['same_day']['valid'],0)

    def test_requested_ratio_uses_yes_no_and_counts_unknown_separately(self):
        self.part(block={'higher_manager_requested':'ja'})
        other=self.extra_case();self.part(case=other,block={'higher_manager_requested':'nein'})
        r=self.report()['higher_manager_requested'];self.assertEqual((r['yes'],r['valid'],r['percent']),(1,2,50))
        self.db.execute("UPDATE official_documents SET data_block_json=json_set(data_block_json,'$.higher_manager_requested','') WHERE case_id=?",(other,));self.db.commit()
        r=self.report()['higher_manager_requested'];self.assertEqual((r['valid'],r['missing'],r['percent']),(1,1,100))

    def test_privacy_uses_people_even_when_one_person_has_many_dialogues_or_texts(self):
        self.part(section={'competencies':[{'competency':'Test','text':'Worte'}]},block={'higher_manager_requested':'ja'})
        other=self.extra_case();self.part(case=other,section={'competencies':[{'competency':'Test','text':'Mehr Worte'}]},block={'higher_manager_requested':'ja'})
        self.part('outlook',section={'performance_goals':[{'title':'Ein Ziel'} for _ in range(8)],'development_goals':[]})
        r=analytics.analytics_data(self.db,cycle_id=self.cycle_id,minimum_group_size=2)
        self.assertTrue(r['ratings_suppressed']);self.assertTrue(r['higher_manager_requested']['suppressed'])
        self.assertTrue(r['word_statistics']['performance_goals']['suppressed'])
        self.assertEqual(r['word_statistics']['performance_goals']['people'],1)
        self.assertTrue(r['competencies_suppressed']);self.assertEqual(r['competencies'],[])
        name,raw=analytics.analytics_csv('summary',r);self.assertIn('unterdrückt',raw.decode('utf-8-sig'))

    def test_competency_frequency_deduplicates_person_and_keeps_known_zero(self):
        self.part(section={'competencies':[{'competency':'Kooperation','text':'Besprochen'}]})
        other=self.extra_case();self.part(case=other,section={'competencies':[{'competency':'Kooperation','text':'Erneut besprochen'}]})
        r=self.report();self.assertEqual(r['competencies'][0]['count'],1);self.assertEqual(r['competencies'][0]['denominator'],1)
        self.assertEqual(r['person_statistics']['review_competencies']['mean'],1)
        self.part('outlook',section={'performance_goals':[],'development_goals':[]})
        r=self.report();self.assertEqual(r['person_statistics']['performance_goals']['minimum'],0)

    def test_unknown_assignment_does_not_turn_person_goal_total_into_zero(self):
        self.part('outlook',section={'performance_goals':[],'development_goals':[]})
        other=self.extra_case();self.part('outlook',case=other,section={})
        r=self.report()['person_statistics']['performance_goals']
        self.assertEqual(r['count'],0);self.assertEqual(r['missing'],1);self.assertIsNone(r['mean'])

    def test_word_metrics_use_current_text_and_never_invent_words_from_characters(self):
        self.part(section={'competencies':[{'competency':'Kooperation','text':'Gut gemeinsam arbeiten.'}],
            'narratives':{'general_comment':'Zwei Wörter','manager_comment':''}})
        self.part('outlook',section={'performance_goals':[{'title':'Projekt abschliessen','criteria':'Bis Ende Juni','steps':'Gemeinsam prüfen','target_date':'2026-06-30'}],
            'development_goals':[{'competency':'Nicht mitzählen','title':'Feedback geben','steps':'Regelmässig üben'}]})
        r=self.report();self.assertEqual(r['word_statistics']['assessments']['mean'],3)
        self.assertEqual(r['word_statistics']['performance_goals']['mean'],7)
        self.assertEqual(r['word_statistics']['development_goals']['mean'],4)
        row=next(v for v in r['form_fields'] if v['dialog_part']=='Rückblick')
        self.assertEqual(row['word_counts'],{'general_comment':2,'manager_comment':0})
        _,raw=analytics.analytics_csv('form_fields',r);text=raw.decode('utf-8-sig');self.assertIn('Wörter:',text);self.assertNotIn('Zwei Wörter',text)
        self.part(section={'character_counts':{'general_comment':123}})
        r=self.report();self.assertEqual(next(v for v in r['form_fields'] if v['dialog_part']=='Rückblick')['word_counts'],{})
        self.assertEqual(r['word_statistics']['assessments']['missing'],1)

    def test_word_definition_handles_unicode_apostrophes_and_hyphens(self):
        self.assertEqual(word_count("Zürich\n  A&O-Psychologie l’équipe"),4)
        self.assertEqual(word_count(''),0);self.assertIsNone(word_count(None))
        self.assertIsNone(goal_word_count({'competency':'Nur Bezeichnung'}))

    def test_return_denominator_excludes_waiver_and_hr_waived_part_feedbacks(self):
        self.part(block={'conducted':'nein'},section={'conducted':'nein','dialog_date':''})
        self.part('outlook')
        # Limit the cohort to this exact case so open fixture cases cannot affect the denominator.
        self.db.execute('UPDATE dialog_cases SET active=0 WHERE case_id<>?',(self.case_id,));self.db.commit()
        r=self.report();self.assertEqual(r['return_totals']['expected'],1);self.assertEqual(r['return_totals']['received'],1)
        self.assertEqual(r['return_totals']['percent'],100);self.assertEqual(r['waiver_summary']['parts'],1)
        self.assertEqual(r['rating_group_size'],0)

    def test_probezeit_does_not_mix_into_regular_ratings_or_pair_statistics(self):
        self.part();self.part('outlook')
        self.db.execute("UPDATE dialog_events SET event_type='probation_review' WHERE legacy_case_id=?",(self.case_id,));self.db.commit()
        r=self.report();self.assertEqual(r['rating_group_size'],0);self.assertEqual(r['same_day']['valid'],0)

    def test_contact_work_is_separate_from_analysis_and_preserves_filters(self):
        self.part(block={'higher_manager_requested':'ja'})
        page=self.client.get(f'/auswertungen?cycle_id={self.cycle_id}')
        self.assertIn('HR-Klärungen und Kontaktaufnahme öffnen',page.text);self.assertNotIn('name="note"',page.text)
        page=self.client.get(f'/hr-klaerungen?cycle_id={self.cycle_id}')
        self.assertIn('name="note"',page.text);self.assertIn('Rufname3 Nachname3',page.text)
        response=self.client.post(f'/hr-followups/{self.case_id}/higher_manager',data={'status':'kontaktiert','note':'Synthetisch','revision':'','cycle_id':self.cycle_id,'page':2})
        self.assertIn('/hr-klaerungen?',response.location);self.assertIn('page=2',response.location)
        self.assertEqual(self.report()['followups'][0]['contact_status'],'kontaktiert')

    def test_large_cohort_preserves_counts_pages_filters_and_complete_exports(self):
        self.part(section={'competencies':[{'competency':'Kooperation','text':'Gemeinsam arbeiten'}]},block={'higher_manager_requested':'ja'})
        self.part('outlook',section={'performance_goals':[],'development_goals':[]})
        db=self.db
        source_case=dict(db.execute('SELECT * FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone())
        source_event=dict(db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?',(self.case_id,)).fetchone())
        source_employee=dict(db.execute("SELECT * FROM employees WHERE pn='111113'").fetchone())
        source_person=dict(db.execute("SELECT * FROM persons WHERE person_number='111113'").fetchone())
        source_employment=dict(db.execute('SELECT * FROM employment_assignments WHERE id=?',(source_event['employment_id'],)).fetchone())
        source_manager=dict(db.execute('SELECT * FROM manager_assignments WHERE id=?',(source_event['manager_assignment_id'],)).fetchone())
        obligations=[dict(r) for r in db.execute('SELECT * FROM document_obligations WHERE dialog_event_id=?',(source_event['id'],))]
        docs=[dict(r) for r in db.execute('SELECT * FROM official_documents WHERE case_id=? AND is_current=1',(self.case_id,))]
        db.execute('UPDATE dialog_cases SET active=0');db.commit()
        start=time.monotonic()
        for i in range(1105):
            pn=str(800000+i);case='synthetic-scale-'+pn
            self.copy('persons',source_person,person_number=pn,first_name='Scale',last_name=pn)
            self.copy('employees',source_employee,pn=pn,first_name='Scale',last_name=pn)
            employment=self.copy('employment_assignments',source_employment,person_number=pn,org_unit='Scale OE')
            manager=self.copy('manager_assignments',source_manager,employment_id=employment)
            self.copy('dialog_cases',source_case,case_id=case,employee_pn=pn,active=1)
            event=self.copy('dialog_events',source_event,event_id=case,legacy_case_id=case,employment_id=employment,manager_assignment_id=manager,sap_leading=1)
            for o in obligations:
                oid=self.copy('document_obligations',o,obligation_id=case+o['document_kind'],dialog_event_id=event,fulfilled_document_id=None)
                doc=next(d for d in docs if d['document_kind']==o['document_kind'])
                self.copy('official_documents',doc,case_id=case,dialog_event_id=event,document_obligation_id=oid,employee_pn=pn,sha256=case+o['document_kind'])
        db.commit()
        r=self.report(org_unit='Scale OE')
        self.assertEqual(r['rating_group_size'],1105);self.assertEqual(r['competencies'][0]['count'],1105)
        self.assertEqual(len(r['form_fields']),2210);self.assertEqual(r['same_day']['valid'],1105)
        self.assertEqual(r['return_totals']['received'],2210)
        _,csv=analytics.analytics_csv('form_fields',r);self.assertEqual(len(csv.decode('utf-8-sig').splitlines()),2211)
        page=self.client.get(f'/auswertungen?cycle_id={self.cycle_id}&org_unit=Scale+OE&form_page=2')
        self.assertEqual(page.status_code,200);self.assertIn('Seite 2 von 89',page.text)
        self.assertEqual(page.text.count('HR-Klärungen und Kontaktaufnahme öffnen'),1)
        self.assertIn('1105',page.text)
        contact=self.client.get(f'/hr-klaerungen?cycle_id={self.cycle_id}&org_unit=Scale+OE&page=2')
        self.assertIn('1105 offene Anliegen · Seite 2 von 45',contact.text);self.assertEqual(contact.text.count('name="note"'),25)
        people=self.client.get('/mitarbeitende?q=Scale&state=all&page=2');self.assertEqual(people.status_code,200)
        parts_page=self.client.get(f'/arbeit/dialogteile?cycle_id={self.cycle_id}&org_unit=Scale+OE&state=all&page=2')
        self.assertEqual(parts_page.status_code,200)
        year=self.client.get(f'/arbeit/jahresabschluss/{self.cycle_id}?org_unit=Scale+OE&page=2')
        self.assertEqual(year.status_code,200);self.assertIn('Scale OE',year.text)
        export=self.client.get(f'/abschluss-export/{self.cycle_id}/sap?page=2')
        self.assertEqual(export.status_code,200);self.assertIn('1105',export.text)
        intake=self.client.get('/ruecklaeufe?tab=returns&page=2');self.assertEqual(intake.status_code,200)
        self.assertEqual(self.client.get('/start').status_code,200)
        self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
        print(f'Synthetic scale acceptance: 1105 cases, {time.monotonic()-start:.2f}s including seeding and HTTP views')

    def test_known_empty_competency_fields_belong_in_the_frequency_population(self):
        self.part(section={'competencies':[{'competency':'Kooperation','text':'Besprochen'}]})
        other=self.db.execute("SELECT case_id FROM dialog_cases WHERE employee_pn='111115' LIMIT 1").fetchone()[0]
        self.part(case=other,section={'competencies':[]})
        r=self.report();row=r['competencies'][0]
        self.assertEqual((row['count'],row['denominator'],row['percent']),(1,2,50))
        self.assertEqual(r['person_statistics']['review_competencies']['mean'],0.5)

    def test_a_corrected_current_form_replaces_prior_texts_instead_of_adding_them(self):
        self.part(section={'competencies':[{'competency':'Kooperation','text':'Alt'}]})
        self.part(section={'competencies':[{'competency':'Selbstmanagement','text':'Das ist der neue Text'}]})
        r=self.report();self.assertEqual(r['rating_group_size'],1);self.assertEqual(len(r['timings']),1)
        self.assertEqual([v['competency'] for v in r['competencies']],['Selbstmanagement'])
        self.assertEqual(r['word_statistics']['assessments']['mean'],5)

    def test_two_waived_parts_count_one_case_and_leave_no_required_denominator(self):
        self.part(section={'conducted':'nein','dialog_date':''},block={'conducted':'nein'})
        self.part('outlook',section={'conducted':'nein','dialog_date':''},block={'conducted':'nein'})
        self.db.execute('UPDATE dialog_cases SET active=0 WHERE case_id<>?',(self.case_id,));self.db.commit()
        r=self.report();self.assertEqual(r['waiver_summary']['parts'],2);self.assertEqual(r['waiver_summary']['cases'],1)
        self.assertEqual(r['return_totals']['expected'],0);self.assertIsNone(r['return_totals']['percent'])

    def test_real_pdf_confirmation_persists_word_counts_without_changing_source_text(self):
        from tests import test_word_pdf_imports as pdf_fixtures
        x=pdf_fixtures.WordPdfImportsTest();x.setUp()
        try:
            item=x.stage();reviewed=x.reviewed(item)
            reviewed['narratives']={'general_comment':'Zwei Wörter','manager_comment':''}
            reviewed['assessments']={'Selbstmanagement':'Eine aktuelle Einschätzung'}
            x.confirm(item,reviewed)
            payload=json.loads(x.db.execute('SELECT data_json FROM dialog_cases WHERE case_id=?',(x.case,)).fetchone()[0])
            self.assertEqual(payload['review']['word_counts'],{'general_comment':2,'manager_comment':0})
            self.assertEqual(payload['review']['assessment_word_counts']['Selbstmanagement'],3)
            self.assertEqual(payload['review']['narratives']['general_comment'],'Zwei Wörter')
        finally:x.tearDown()

    def test_case_return_keeps_the_filtered_contact_page_and_rejects_external_targets(self):
        from html import escape
        from urllib.parse import urlencode
        self.part(block={'higher_manager_requested':'ja'})
        back=f'/hr-klaerungen?cycle_id={self.cycle_id}&org_unit=Test&page=2'
        pn=self.db.execute('SELECT employee_pn FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0]
        # The contact page opens the file of the person, which leads back to the filtered selection.
        self.assertIn(f'href="/mitarbeitende/{pn}?back=',self.client.get(f'/hr-klaerungen?cycle_id={self.cycle_id}').text)
        response=self.client.get(f'/cycles/{self.cycle_id}/cases/{self.case_id}?'+urlencode({'back':back}))
        self.assertEqual(response.status_code,302)
        self.assertTrue(response.location.startswith(f'/mitarbeitende/{pn}?back='))
        page=self.client.get(response.location)
        self.assertEqual(page.status_code,200);self.assertIn(f'<a class="breadcrumb__back" href="{escape(back)}">← Zurück</a>',page.text)
        for bad in ('https://example.invalid/hr-klaerungen','//example.invalid/hr-klaerungen'):
            html=self.client.get(f'/mitarbeitende/{pn}?'+urlencode({'back':bad})).text
            self.assertNotIn('example.invalid/hr-klaerungen',html)
