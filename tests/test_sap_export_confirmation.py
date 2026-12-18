"""Synthetic SAP file: one confirmation in numbers, named corrections, reasons for what stays out."""
import re
import unittest
from pathlib import Path
from unittest.mock import patch
from tests import test_sap_export_workflow as fixtures
from webapp.services import sap_export as sap, export_closure_views as views


class SapConfirmationTest(unittest.TestCase):
    setUp = fixtures.SapWorkflowTest.setUp
    tearDown = fixtures.SapWorkflowTest.tearDown
    token = fixtures.SapWorkflowTest.token
    export = fixtures.SapWorkflowTest.export
    document = fixtures.SapWorkflowTest.document
    decision = fixtures.SapWorkflowTest.decision
    batch = fixtures.SapWorkflowTest.batch

    def url(self):
        return f'/abschluss-export/{self.cycle_id}/sap'

    def other(self):
        return self.db.execute("SELECT case_id FROM dialog_cases WHERE cycle_id=? AND case_id<>? AND employee_pn<>'111113' ORDER BY case_id LIMIT 1",
                               (self.cycle_id,self.case_id)).fetchone()[0]

    def confirmation(self, text):
        return text[text.index('<h2>Bestätigen</h2>'):text.index('</section>',text.index('<h2>Bestätigen</h2>'))]

    def batches(self):
        return self.db.execute('SELECT COUNT(*) FROM sap_export_batches').fetchone()[0]

    def test_confirmation_states_counts_and_one_button(self):
        self.document();self.document(self.other(),rating='')
        plan=views.export_plan(self.db,self.cycle_id)
        out=plan['counts']['attention']+plan['counts']['waiting']
        self.assertEqual((len(plan['ready']),plan['counts']['attention']),(1,1));self.assertGreater(plan['counts']['waiting'],0)
        block=self.confirmation(self.client.get(self.url()).text)
        self.assertIn(f'<strong>1 Rückblick kommt in die Datei</strong>; {out} bleiben vorerst draussen.',block)
        self.assertEqual(block.count('<button'),1);self.assertNotIn('type="checkbox"',block)
        self.assertIn('SAP-Datei mit 1 Rückblick erstellen</button>',block)
        self.assertNotIn('Korrektur',block)

    def test_corrections_are_named_with_old_and_new_value_and_counted_in_the_button(self):
        self.document(rating='B');self.batch()
        self.document(rating='C')
        plan=views.export_plan(self.db,self.cycle_id)
        self.assertEqual(plan['corrections'],[{'case_id':self.case_id,'first_name':'Rufname3','last_name':'Nachname3',
            'changes':[{'label':'Gesamtbeurteilung','old':'B','new':'C'}]}])
        block=self.confirmation(self.client.get(self.url()).text)
        self.assertIn('1 Rückblick kommt in die Datei</strong>, davon 1 Korrektur von Beurteilungen, die schon in einer SAP-Datei sind',block)
        self.assertIn('<strong>Rufname3 Nachname3</strong>: Gesamtbeurteilung bisher B, neu C',block)
        self.assertIn('SAP-Datei mit 1 Rückblick erstellen, davon 1 Korrektur</button>',block)

    def test_changed_dialog_date_is_named_as_correction(self):
        self.document(dialog_date='2025-12-15');self.batch()
        self.document(dialog_date='2025-12-17')
        changes=views.export_plan(self.db,self.cycle_id)['corrections'][0]['changes']
        self.assertEqual(changes,[{'label':'Gesprächsdatum','old':'15.12.2025','new':'17.12.2025'}])

    def test_new_version_with_the_same_values_is_no_correction(self):
        self.document(rating='B');self.batch()
        # A new version of the review whose values for SAP are the same (another remark only).
        self.document(rating='B',remark='zweite Fassung')
        plan=views.export_plan(self.db,self.cycle_id)
        self.assertEqual((plan['corrections'],plan['ready']),([],[]))
        self.assertIn('Zurzeit ist kein Rückblick für eine neue SAP-Datei bereit.',self.client.get(self.url()).text)

    def test_unclear_cases_have_one_understandable_reason_and_link(self):
        self.document();other=self.other();self.document(other,rating='')
        plan=views.export_plan(self.db,self.cycle_id)
        row=next(r for r in plan['rows'] if r['case_id']==other)
        self.assertEqual(row['hint'],'Im Rückblick fehlt die Gesamtbeurteilung (A bis E).')
        self.assertEqual([(g['reason'],len(g['rows'])) for g in plan['attention_groups']],[(row['hint'],1)])
        text=self.client.get(self.url()).text
        out=text[text.index('<h2>Bleibt vorerst draussen</h2>'):]
        out=out[:out.index('</section>')]
        self.assertIn(row['hint'],out);self.assertRegex(out,f'/arbeit/dialogteile/{other}/review\\?back=[^"]*">Rückblick öffnen</a>')
        self.assertNotIn('PN ',out)
        self.assertIn('noch nicht zurück',out)
        self.db.execute('UPDATE dialog_events SET sap_leading=0 WHERE legacy_case_id=?',(other,));self.db.commit()
        text=self.client.get(self.url()).text
        self.assertIn('Es ist nicht festgelegt, welcher Rückblick für SAP zählt.',text);self.assertIn('Massgebenden Rückblick auswählen',text)

    def test_every_collector_message_maps_to_a_specific_reason(self):
        messages=['Das führende SAP-Ereignis ist nicht festgelegt.','Gesprächsereignis und Anstellung sind nicht eindeutig verknüpft.',
            'Eintrittsdatum fehlt; der SAP-Zeitraum kann nicht sicher geprüft werden.','Für 2025 liegt kein Zeitraum innerhalb der bekannten Anstellung vor.',
            'PN 1: Ans. fehlt oder ist nicht numerisch.','PN 1: Gesamtbeurteilung A bis E fehlt.',
            'Datum MAB fehlt; ursprünglicher Eingang oder erster Import ist nicht belegt.','Das belegte Ersatzdatum liegt in der Zukunft; Eingang prüfen.',
            'Gespeicherter Rückblick ist ungültig.']
        reasons=[views.hint(m)[0] for m in messages]
        self.assertEqual(len(set(reasons)),len(messages));self.assertNotIn(views.FALLBACK[0],reasons)
        for reason in reasons:self.assertNotRegex(reason,r'MAB|Ans\.|PN ')

    def test_waiting_case_appearing_or_leaving_keeps_the_confirmation(self):
        self.document();other=self.other()
        self.db.execute('UPDATE dialog_cases SET active=0 WHERE case_id=?',(other,));self.db.commit()
        token=self.token(self.client.get(self.url()))
        # A waiting case appears and another one leaves; the file content is unchanged.
        self.db.execute('UPDATE dialog_cases SET active=1 WHERE case_id=?',(other,))
        gone=self.db.execute("SELECT case_id FROM dialog_cases WHERE cycle_id=? AND case_id NOT IN (?,?) ORDER BY case_id LIMIT 1",(self.cycle_id,self.case_id,other)).fetchone()[0]
        self.db.execute("UPDATE dialog_cases SET status='kein_md' WHERE case_id=?",(gone,));self.db.commit()
        self.assertEqual(self.decision(other)['state'],'waiting');self.assertEqual(self.decision(gone)['state'],'excluded')
        response=self.export(token);self.assertEqual(response.status_code,302)
        self.assertEqual(self.db.execute('SELECT row_count FROM sap_export_batches').fetchone()[0],1)

    def test_changed_file_content_writes_nothing_and_shows_the_new_state(self):
        self.document();token=self.token(self.client.get(self.url()))
        self.document(self.other())
        response=self.export(token)
        self.assertEqual(response.status_code,200);self.assertIn('inzwischen',response.text)
        self.assertEqual(self.batches(),0);self.assertEqual(list((self.root/'exports').glob('*.xlsx')) if (self.root/'exports').exists() else [],[])
        self.assertIn('2 Rückblicke kommen in die Datei',response.text)
        second=self.export(self.token(response));self.assertEqual(second.status_code,302)
        self.assertEqual(self.db.execute('SELECT row_count FROM sap_export_batches').fetchone()[0],2)

    def test_fingerprint_follows_file_content_only(self):
        self.document(rating='B')
        first=views.export_plan(self.db,self.cycle_id)['fingerprint']
        self.assertEqual(first,sap.file_fingerprint(sap.inspect_sap_upload(self.db,self.cycle_id)))
        self.db.execute("UPDATE dialog_cases SET status='kein_md' WHERE case_id<>? AND cycle_id=?",(self.case_id,self.cycle_id));self.db.commit()
        self.assertEqual(views.export_plan(self.db,self.cycle_id)['fingerprint'],first)
        self.db.execute("UPDATE dialog_cases SET overall_rating_code='C' WHERE case_id=?",(self.case_id,));self.db.commit()
        self.assertNotEqual(views.export_plan(self.db,self.cycle_id)['fingerprint'],first)

    def test_new_correction_after_display_writes_nothing(self):
        self.document(rating='B');self.batch()
        self.document(self.other());token=self.token(self.client.get(self.url()))
        self.document(rating='C')
        response=self.export(token)
        self.assertEqual(response.status_code,200);self.assertIn('inzwischen',response.text);self.assertEqual(self.batches(),1)
        self.assertIn('davon 1 Korrektur</button>',response.text)

    def test_clicking_twice_returns_the_same_file(self):
        self.document(rating='B');self.batch();self.document(rating='C');self.document(self.other())
        token=self.token(self.client.get(self.url()))
        first=self.export(token);second=self.export(token)
        self.assertEqual(first.status_code,302);self.assertEqual(second.location,first.location)
        self.assertEqual(self.batches(),2)

    def test_decision_is_computed_once_per_creation_with_identical_rows(self):
        self.document(rating='B');self.batch();self.document(rating='C');self.document(self.other())
        expected=[(r.case_id,r.source_version,r.correction_of) for r in sap.collect_sap_upload_rows(self.db,self.cycle_id)]
        fingerprint=views.export_plan(self.db,self.cycle_id)['fingerprint']
        with patch.object(sap,'inspect_sap_upload',wraps=sap.inspect_sap_upload) as inspect:
            created=self.batch(expected_fingerprint=fingerprint,corrections_checked=True)
        self.assertEqual(inspect.call_count,1)
        stored=[tuple(r) for r in self.db.execute('SELECT case_id,source_version,correction_of FROM sap_export_rows WHERE batch_id=? ORDER BY id',(created['id'],))]
        self.assertEqual(stored,expected)

    def test_new_texts_use_ss(self):
        self.document(rating='B');self.batch();self.document(rating='C');self.document(self.other(),rating='')
        text=self.client.get(self.url()).text
        main=text[text.index('<main'):text.index('</main>')]
        self.assertNotIn('ß',main)
        sources=[Path(views.__file__),Path(views.__file__).parents[1]/'templates/export_work/preview.html',Path(views.__file__).parents[1]/'export_routes.py']
        for source in sources:self.assertNotIn('ß',source.read_text(),source.name)
        for value in [*views.LABELS.values(),*(h[1] for h in views.HINTS),views.FALLBACK[0]]:self.assertNotIn('ß',value)
        self.assertIsNone(re.search(r'name="(checked|corrections_checked)"',main))


if __name__ == '__main__':
    unittest.main()
