"""Dispatch stages with fictitious people and an isolated Outlook adapter."""
import json
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile
import unittest
from tests import test_goal_workflow as fixtures
from tests.test_word_dispatch import FakeOutlook
from webapp.services import dispatch_stages as stages, word_dispatch as dispatch, part_responsibilities as parts
from webapp.services.dispatch_views import listing


class DispatchStagesTest(unittest.TestCase):
    setUp=fixtures.GoalWorkflowTest.setUp
    tearDown=fixtures.GoalWorkflowTest.tearDown

    def setup_units(self):
        for p in stages.inventory(self.db,self.cycle_id):
            self.db.execute('''INSERT INTO hr_part_responsibilities
                (obligation_id,manager_pn,form_org_source,form_org_unit,period_start,period_end,revision,reason,updated_at)
                VALUES (?,?,'employee',?,?,?,1,'Fiktiver Bereich','2026-12-07')
                ON CONFLICT(obligation_id) DO UPDATE SET form_org_unit=excluded.form_org_unit''',
                (p['obligation_id'],p['manager_pn'],'A' if p['case_id']==self.case_id else 'B',p['period_start'],p['period_end']))
        self.db.commit()

    def plan(self,**kw):
        return stages.plan(self.db,self.cycle_id,template_paths=self.paths,**kw)

    def prepare(self,value):
        return stages.prepare(self.db,self.cycle_id,expected=value['fingerprint'],
            template_paths=self.paths,output_dir=self.root/'stages',
            **{k:value[k] for k in ('org_units','manager_pns','exclude_managers')})

    def candidates(self):
        return dispatch.word_dispatch_candidates(self.db,cycle_id=self.cycle_id,template_paths=self.paths)

    def send(self,ids,adapter=None,**kw):
        return dispatch.dispatch_word_packages(self.db,cycle_id=self.cycle_id,package_ids=ids,template_paths=self.paths,
            sender_email='hr@example.invalid',adapter=adapter or FakeOutlook(),**kw)

    def test_shared_manager_only_receives_selected_parts_then_remaining(self):
        self.setup_units()
        a=self.plan(org_units=['A']);self.assertEqual(len(a['groups']),1)
        _,ids_a=self.prepare(a);saved=self.candidates()[0]
        manifest=json.loads(saved['manifest_json'])
        self.assertEqual({d['case_id'] for d in manifest['documents']},{self.case_id})
        fake=FakeOutlook();self.send(ids_a,fake,delivery_mode='send')
        self.assertEqual(len(fake.calls),1)
        self.assertTrue(all(d['responsibility']['form_org_unit']=='A' for d in manifest['documents']))
        b=self.plan(org_units=['B']);self.assertTrue(b['groups'])
        _,ids_b=self.prepare(b)
        self.assertEqual(self.db.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?',(ids_a[0],)).fetchone()[0],'sent_confirmed')
        self.send(ids_b,FakeOutlook())
        self.assertEqual(len(self.candidates()),len(ids_a)+len(ids_b))
        self.assertFalse(self.plan(org_units=['A','B'])['groups'])
        for id in ids_a+ids_b:
            page=self.client.get(f'/versand/pakete/{id}')
            self.assertEqual(page.status_code,200)
        self.assertTrue(Path(saved['stored_path']).is_file())

    def test_overlap_union_and_exclude(self):
        self.setup_units()
        all_parts=[p for p in stages.inventory(self.db,self.cycle_id) if p['manager_pn']=='111116']
        v=self.plan(org_units=['A','A'],manager_pns=['111116','111116'])
        self.assertEqual(len(v['groups']),1)
        self.assertEqual(len(v['groups'][0]['parts']),len(all_parts))
        _,ids=self.prepare(v)
        docs=json.loads(self.db.execute('SELECT manifest_json FROM word_dispatch_packages WHERE id=?',(ids[0],)).fetchone()[0])['documents']
        self.assertEqual(len(docs),len({(d['case_id'],d['kind']) for d in docs}))
        self.assertFalse(self.plan(org_units=['A'],exclude_managers=['111116'])['groups'])

    def test_preview_replay_and_changed_state_are_rejected(self):
        self.setup_units();v=self.plan(org_units=['A']);self.prepare(v)
        with self.assertRaisesRegex(ValueError,'geändert'):self.prepare(v)
        self.assertEqual(len(self.candidates()),1)
        v=self.plan(org_units=['B'])
        self.db.execute("UPDATE employees SET first_name='Neu' WHERE pn='111116'");self.db.commit()
        with self.assertRaisesRegex(ValueError,'geändert'):self.prepare(v)

    def test_pending_stage_survives_new_stage_and_retry(self):
        self.setup_units();_,a=self.prepare(self.plan(org_units=['A']));self.send(a)
        _,b=self.prepare(self.plan(org_units=['B']))
        first=next(c for c in self.candidates() if c['id']==a[0])
        self.assertEqual(first['delivery_status'],'draft_created')
        with self.assertRaises(ValueError):self.send(a)
        dispatch.confirm_word_draft_sent(self.db,a[0])
        self.send(b)
        self.assertEqual(len(listing(self.db,state='open')['rows']),len(b))

    def test_failed_delivery_stays_reserved_until_cancelled(self):
        self.setup_units();_,ids=self.prepare(self.plan(org_units=['A']))
        self.send(ids,FakeOutlook(fail=True))
        self.assertFalse(self.plan(org_units=['A'])['groups'])
        with self.assertRaisesRegex(ValueError,'Wiederholung'):self.send(ids)
        dispatch.discard_word_draft(self.db,ids[0])
        self.assertTrue(self.plan(org_units=['A'])['groups'])

    def test_discard_only_one_stage_and_restore_availability(self):
        self.setup_units();_,a=self.prepare(self.plan(org_units=['A']));_,b=self.prepare(self.plan(org_units=['B']))
        dispatch.discard_word_package(self.db,a[0])
        self.assertTrue(self.plan(org_units=['A'])['groups'])
        self.assertFalse(self.plan(org_units=['B'])['groups'])
        self.assertEqual({c['id'] for c in self.candidates()},set(b))

    def test_other_area_change_does_not_invalidate_selected_stage(self):
        self.setup_units();_,ids=self.prepare(self.plan(org_units=['A']))
        other=next(p for p in stages.inventory(self.db,self.cycle_id) if p['form_org_unit']=='B')
        self.db.execute("UPDATE hr_part_responsibilities SET period_start='2026-02-01' WHERE obligation_id=?",(other['obligation_id'],));self.db.commit()
        self.assertTrue(next(c for c in self.candidates() if c['id']==ids[0])['ready'])
        self.send(ids)

    def test_selected_part_change_or_tamper_blocks_outlook(self):
        self.setup_units();_,ids=self.prepare(self.plan(org_units=['A']));fake=FakeOutlook()
        self.db.execute("UPDATE hr_part_responsibilities SET form_org_unit='C' WHERE obligation_id=?",(parts.resolve(self.db,self.case_id)['obligation_id'],));self.db.commit()
        with self.assertRaises(ValueError):self.send(ids,fake)
        self.assertFalse(fake.calls)

    def test_render_failure_rolls_back_whole_stage(self):
        v=self.plan(manager_pns=['111116','111117'])
        from webapp.services.word_packages import create_word_package
        n=0
        def fail(*args,**kw):
            nonlocal n
            n+=1
            if n==2:raise ValueError('synthetischer Fehler')
            return create_word_package(*args,**kw)
        with patch.object(stages,'create_word_package',side_effect=fail):
            with self.assertRaisesRegex(ValueError,'synthetischer'):self.prepare(v)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_dispatch_packages').fetchone()[0],0)
        self.assertEqual(list((self.root/'stages').iterdir()),[])

    def test_http_csrf_session_binding_preview_and_commit(self):
        self.setup_units();url=f'/arbeit/versandetappen/{self.cycle_id}'
        self.assertEqual(self.client.get(url).status_code,200)
        self.assertEqual(self.client.post(url,data={'org_unit':'A'}).status_code,400)
        response=self.client.post(url,data={'org_unit':'A','csrf_token':self.csrf})
        self.assertIn('Vorschau: 1 Empfänger',response.text)
        import re
        token=re.search(r'name="stage_token" value="([^"]+)"',response.text)[1]
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM word_dispatch_packages').fetchone()[0],0)
        response=self.client.post(url,data={'action':'prepare','stage_token':token,'csrf_token':self.csrf})
        self.assertEqual(response.status_code,302)
        self.assertIn('word_batch=',response.location)
        page=self.client.get(response.location)
        self.assertEqual(page.status_code,200)
        self.assertIn('Unterlagen dieser Etappe',page.text)
        self.client.post(url,data={'action':'prepare','stage_token':token,'csrf_token':self.csrf})
        self.assertEqual(len(self.candidates()),1)

    def test_empty_selection_and_unknown_cycle(self):
        with self.assertRaises(ValueError):self.plan()
        with self.assertRaises(ValueError):stages.inventory(self.db,99999)

    def test_legacy_generation_cannot_replace_stage(self):
        self.setup_units();self.prepare(self.plan(org_units=['A']))
        with self.assertRaisesRegex(ValueError,'Versandetappen'):
            dispatch.prepare_word_batch(self.db,cycle_id=self.cycle_id,manager_pns=['111116'],template_paths=self.paths,output_dir=self.root/'legacy')

    def test_same_case_parts_can_be_in_different_stages(self):
        self.setup_units()
        part=parts.resolve(self.db,self.case_id,'outlook')
        self.db.execute("UPDATE hr_part_responsibilities SET form_org_unit='B' WHERE obligation_id=?",(part['obligation_id'],));self.db.commit()
        _,a=self.prepare(self.plan(org_units=['A']))
        manifest=json.loads(next(c for c in self.candidates() if c['id']==a[0])['manifest_json'])
        self.assertEqual([d['kind'] for d in manifest['documents']],['review'])
        self.db.execute("UPDATE hr_part_responsibilities SET period_start='2026-02-01' WHERE obligation_id=?",(part['obligation_id'],));self.db.commit()
        self.assertTrue(next(c for c in self.candidates() if c['id']==a[0])['ready'])
        self.send(a)
        _,b=self.prepare(self.plan(org_units=['B']))
        self.send(b)

    def test_mail_preview_uses_exact_package_after_a_later_stage(self):
        self.app.config['HR_MAILBOX_EMAIL']='hr@example.invalid'
        self.setup_units();_,a=self.prepare(self.plan(org_units=['A']));self.prepare(self.plan(org_units=['B']))
        item=next(c for c in self.candidates() if c['id']==a[0])
        manifest=json.loads(item['manifest_json'])
        data=dict(preview_word_package_id=a[0],subject_template='',body_template=dispatch.DEFAULT_WORD_BODY)
        response=self.client.post(f'/cycles/{self.cycle_id}/word-mail-preview',data=data)
        self.assertEqual(response.status_code,200)
        fake=FakeOutlook();self.send(a,fake,body_template=dispatch.DEFAULT_WORD_BODY)
        self.assertEqual(response.json['body_html'],fake.calls[0]['body_html'])
        for doc in manifest['documents']:self.assertIn(doc['filename'],response.json['body_html'])
        self.assertEqual(self.client.post(f'/cycles/{self.cycle_id}/word-mail-preview',data={'preview_word_package_id':99999}).status_code,400)

    def test_signature_cannot_be_used_in_another_session(self):
        self.setup_units();url=f'/arbeit/versandetappen/{self.cycle_id}'
        response=self.client.post(url,data={'org_unit':'A','csrf_token':self.csrf})
        import re
        token=re.search(r'name="stage_token" value="([^"]+)"',response.text)[1]
        other=self.app.test_client();other.get(url)
        with other.session_transaction() as session:csrf=session['goal_csrf']
        response=other.post(url,data={'csrf_token':csrf,'action':'prepare','stage_token':token})
        self.assertIn('anderen Sitzung',response.text)
        self.assertFalse(self.candidates())
        self.assertEqual(other.get('/arbeit/versandetappen/99999').status_code,404)

    def test_received_parts_and_parent_units(self):
        self.setup_units()
        self.db.execute("UPDATE hr_part_responsibilities SET form_org_unit='A/Unterbereich' WHERE obligation_id=?",(parts.resolve(self.db,self.case_id)['obligation_id'],))
        self.db.execute("UPDATE document_obligations SET status='complete' WHERE id=?",(parts.resolve(self.db,self.case_id,'outlook')['obligation_id'],));self.db.commit()
        value=self.plan(org_units=['A'])
        self.assertEqual(len(value['groups'][0]['parts']),1)
        self.assertEqual(len(value['excluded']),1)
        self.assertEqual(value['groups'][0]['parts'][0]['form_org_unit'],'A/Unterbereich')
