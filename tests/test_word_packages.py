from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from webapp import create_app
from webapp.db import get_db
from webapp.services.cycles import create_cycle
from webapp.services.sap_import import import_sap_workbook
from webapp.services.word_packages import create_word_package, load_word_config, prior_goals
from webapp.services.word_templates import render_word_form, W
from webapp.services.legacy_forms import COMPETENCY_TAGS
from tests.sample_data import create_sap_sample

NS = {"w": W}


def synthetic_template(path, prefix):
    def control(tag, index):
        date = '<w:date w:fullDate="1999-01-01T00:00:00Z"/>' if "datum" in tag else ''
        return f'<w:sdt><w:sdtPr><w:id w:val="{index}"/><w:tag w:val="{tag}"/>{date}<w:showingPlcHdr/></w:sdtPr><w:sdtContent><w:p><w:r><w:t> </w:t></w:r></w:p></w:sdtContent></w:sdt>'
    tags = [f"{prefix}_{suffix}" for suffix in ("name", "pn", "funktion", "oe", "name_vg", "pn_vg", "datum_von", "datum_bis", "datum_gespraech")]
    content = ''.join(control(t, i) for i, t in enumerate(tags, 1))
    if prefix == "rb":
        content += control('rb_nebenbeschaeftigung', 20)
        groups = [[f'rb_ziel_{s}_1' for s in ('vorjahr', 'kriterien', 'schritte', 'termin')]]
        groups += [[f'rb_{tag}_vorjahr_{s}_1' for s in ('ziel', 'kriterien', 'schritte', 'termin')] for tag in COMPETENCY_TAGS]
        for group_index, group in enumerate(groups):
            content += '<w:tbl><w:tr>' + ''.join('<w:tc>' + control(t, 100 + group_index * 4 + i) + '</w:tc>' for i, t in enumerate(group)) + '</w:tr></w:tbl>'
    with ZipFile(path, 'w') as z:
        z.writestr('word/document.xml', f'<w:document xmlns:w="{W}"><w:body>{content}</w:body></w:document>')
        z.writestr('word/styles.xml', b'preserved-template-styles')


def xml_for(raw):
    return ET.fromstring(ZipFile(io.BytesIO(raw)).read('word/document.xml'))


def controls(root):
    return {s.find('w:sdtPr/w:tag', NS).get(f'{{{W}}}val'): ''.join(s.itertext()) for s in root.findall('.//w:sdt', NS)}


class WordPackagesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = {kind: str(self.root / f'{kind}.docx') for kind in ('review', 'outlook', 'probation')}
        for kind, prefix in [('review', 'rb'), ('outlook', 'ab'), ('probation', 'pz')]:
            synthetic_template(Path(self.paths[kind]), prefix)
        self.app = create_app({"HR_GOAL_WORKFLOW": False, 'TESTING': True, 'AUTH_DISABLED': True, 'SECRET_KEY': 'test',
            'DATABASE': str(self.root / 'db.sqlite3'), 'STORAGE_ROOT': str(self.root / 'data'),
            'BACKUP_ROOT': str(self.root / 'backup'), 'DOSSIER_HANDOFF_ROOT': str(self.root / 'handoff'),
            'WORD_TEMPLATE_PATHS': self.paths})
        self.context = self.app.app_context(); self.context.push()
        self.db = get_db()
        sample = create_sap_sample(self.root / 'sap.xlsx')
        result = import_sap_workbook(self.db, sample, original_filename='sap.xlsx', stored_filename='sap.xlsx')
        self.cycle_id = create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        self.case_id = self.db.execute("SELECT case_id FROM dialog_cases WHERE employee_pn='111113'").fetchone()[0]

    def tearDown(self):
        self.context.pop(); self.tmp.cleanup()

    def generate(self):
        return create_word_package(self.db, cycle_id=self.cycle_id, manager_pn='111116',
            template_paths=self.paths, output_dir=self.root / 'output', case_id=self.case_id)

    def add_goals(self, title='Erstes Ziel', source_hash='hash1'):
        cursor = self.db.execute("""INSERT INTO legacy_form_imports(goal_year,document_type,employee_pn,assignment_number,original_filename,sha256,imported_at)
            VALUES (2025,'outlook','111113','1','old.docx',?,'2026-10-09')""", (source_hash,))
        self.db.execute("""INSERT INTO historical_goals(legacy_form_import_id,employee_pn,assignment_number,goal_year,goal_kind,sequence,title,criteria,steps,target_date,created_at)
            VALUES (?,'111113','1',2025,'performance',1,?,'Kriterium','• Schritt A\n• Schritt B','31.12.2025','2026-10-09')""", (cursor.lastrowid, title))
        self.db.commit()

    def test_probation_june_boundary(self):
        from webapp.services.cycles import _suggest_scope
        for end,expected in [('2025-06-29','full'),('2025-06-30','outlook_only'),('2025-07-01','outlook_only'),('2025-12-31','outlook_only'),('2024-06-30','full')]:
            with self.subTest(end=end):
                self.assertEqual(_suggest_scope('',end,2025)[0],expected)
        self.assertEqual(_suggest_scope('2025-11-30','2025-06-30',2025)[0],'review_only')
        # An entry after the review year leaves nothing to look back on, whatever the probation says.
        for entry,end,expected in [('2026-01-01','2026-04-01','outlook_only'),('2026-01-05','','outlook_only'),
                                   ('2025-12-31','2026-03-31','full'),('2025-12-01','2026-02-28','outlook_only'),('','2026-04-01','full')]:
            with self.subTest(entry=entry,end=end):
                self.assertEqual(_suggest_scope('',end,2025,entry)[0],expected)

    def test_existing_june_30_case_corrected_and_package_contains_only_outlook(self):
        from webapp.services.cycles import repair_probation_boundary
        self.db.execute("UPDATE employees SET probation_end='2025-06-30',exit_date='' WHERE pn='111113'")
        self.db.execute("UPDATE dialog_cases SET suggested_scope='full',suggestion_reason='Probezeit endete am 30.06.2025; regulärer Rückblick und Ausblick zum Jahresende.' WHERE case_id=?",(self.case_id,))
        self.db.commit()
        self.assertEqual(repair_probation_boundary(self.db),1)
        event=self.db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?',(self.case_id,)).fetchone()
        self.assertEqual(event['required_scope'],'outlook_only');self.assertEqual(event['sap_leading'],0)
        obligation=self.db.execute("SELECT required,status FROM document_obligations WHERE dialog_event_id=? AND document_kind='review'",(event['id'],)).fetchone()
        self.assertEqual(tuple(obligation),(0,'waived'))
        path,manifest=self.generate()
        self.assertEqual([doc['kind'] for doc in manifest['documents']],['outlook'])
        self.assertEqual(repair_probation_boundary(self.db),0)
        from webapp.db import init_db
        init_db(self.db)
        self.assertEqual(repair_probation_boundary(self.db),0)
        self.assertEqual(self.db.execute("SELECT required FROM document_obligations WHERE dialog_event_id=? AND document_kind='review'",(event['id'],)).fetchone()[0],0)

    def test_boundary_repair_preserves_confirmed_scope(self):
        from webapp.services.cycles import repair_probation_boundary
        self.db.execute("UPDATE employees SET probation_end='2025-06-30',exit_date='' WHERE pn='111113'")
        self.db.execute("UPDATE dialog_cases SET official_scope='full',suggestion_reason='Probezeit endete am 30.06.2025' WHERE case_id=?",(self.case_id,))
        self.db.commit()
        self.assertEqual(repair_probation_boundary(self.db),0)
        self.assertEqual(self.db.execute('SELECT official_scope FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],'full')

    def test_dynamic_rows_empty_competencies_and_date_metadata(self):
        fields = {'name': 'Test & Beispiel', 'datum_von': '01.01.2026', 'datum_bis': '31.12.2026'}
        goals = [{'title': f'Ziel {i}', 'steps': '• Eins\n• Zwei'} for i in range(6)]
        development = [{'title': 'Entwicklung', 'competency': 'Selbstmanagement'}] * 2
        raw = render_word_form(Path(self.paths['review']), kind='review', fields=fields, performance_goals=goals, development_goals=development)
        root = xml_for(raw); values = controls(root)
        self.assertEqual(values['rb_name'], 'Test & Beispiel')
        self.assertIn('6. Ziel 5', values['rb_ziel_vorjahr_6'])
        self.assertIn('2. Entwicklung', values['rb_selbstmanagement_vorjahr_ziel_2'])
        self.assertEqual(values['rb_werteorientierung_vorjahr_ziel_1'], '')
        ids = [n.get(f'{{{W}}}val') for n in root.findall('.//w:sdtPr/w:id', NS)]
        self.assertEqual(len(ids), len(set(ids)))
        dates = root.findall('.//w:date', NS)
        self.assertEqual([n.get(f'{{{W}}}fullDate') for n in dates], ['2026-01-01T00:00:00Z', '2026-12-31T00:00:00Z', None])
        self.assertEqual(ZipFile(io.BytesIO(raw)).read('word/styles.xml'), b'preserved-template-styles')
        self.assertEqual(len(root.findall('.//w:br', NS)), 6)

    def test_late_goals_only_affect_new_output_and_do_not_mark_sent(self):
        first, manifest = self.generate(); first_bytes = first.read_bytes()
        self.assertEqual(len(manifest['documents']), 2)
        self.add_goals()
        second, manifest = self.generate()
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), first_bytes)
        self.assertEqual(manifest['documents'][0]['performance_goals'], 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM package_events').fetchone()[0], 0)
        with ZipFile(second) as z:
            review = next(n for n in z.namelist() if n.startswith('Rückblick'))
            self.assertIn('Erstes Ziel', controls(xml_for(z.read(review)))['rb_ziel_vorjahr_1'])

    def test_conflicting_goal_sources_stop_generation_without_partial_output(self):
        self.add_goals(); self.add_goals('Andere Version', 'hash2')
        with self.assertRaisesRegex(ValueError, 'mehrere Quellen für Vorjahresziele'):
            self.generate()
        self.assertEqual(list((self.root / 'output').iterdir()), [])

    def test_unknown_competency_and_wrong_template_are_not_silently_ignored(self):
        with self.assertRaisesRegex(ValueError, 'bekannte Kompetenz'):
            render_word_form(Path(self.paths['review']), kind='review', fields={}, development_goals=[{'title': 'X', 'competency': 'Unbekannt'}])
        with self.assertRaisesRegex(ValueError, 'fehlt'):
            render_word_form(Path(self.paths['outlook']), kind='review', fields={})

    def test_missing_goal_diagnostics_show_wrong_year_without_copying_it(self):
        self.add_goals()
        self.db.execute("UPDATE historical_goals SET goal_year=2024")
        path, manifest = self.generate()
        self.assertEqual(manifest['documents'][0]['performance_goals'], 0)
        self.assertEqual(len(manifest['goal_warnings']), 1)
        self.assertIn('Rückblickjahr 2025', manifest['goal_warnings'][0])
        self.assertIn('2024 / Ans. 1', manifest['goal_warnings'][0])
        self.db.execute("UPDATE historical_goals SET goal_year=2025")
        _, manifest = self.generate()
        self.assertEqual(manifest['goal_warnings'], [])
        self.assertEqual(manifest['documents'][0]['performance_goals'], 1)

    def test_partial_goals_without_competency_remain_in_word_output(self):
        raw=render_word_form(Path(self.paths['review']),kind='review',fields={},
                             performance_goals=[{'criteria':'Messung ohne Titel'}],
                             development_goals=[{'steps':'Erster Schritt\nZweiter Schritt','target_date':'31.12.'}])
        root=xml_for(raw);values=controls(root)
        self.assertEqual(values['rb_ziel_vorjahr_1'],'')
        self.assertEqual(values['rb_ziel_kriterien_1'],'Messung ohne Titel')
        text=''.join(root.itertext())
        self.assertIn('ohne Kompetenzzuordnung',text)
        self.assertIn('Erster Schritt',text);self.assertIn('Zweiter Schritt',text);self.assertIn('31.12.',text)

    def test_read_config_resolves_relative_paths(self):
        config = self.root / 'word_config.json'
        config.write_text(json.dumps({'templates': {'review': 'review.docx'}}))
        self.assertEqual(load_word_config(config)['review'], self.paths['review'])

    def test_probation_uses_own_template_and_explicit_period(self):
        self.db.execute("UPDATE dialog_events SET event_type='probation_review' WHERE legacy_case_id=?", (self.case_id,))
        self.db.execute("UPDATE dialog_cases SET official_scope='review_only', period_start='2025-02-01', period_end='2025-04-30' WHERE case_id=?", (self.case_id,))
        path, manifest = self.generate()
        self.assertEqual([d['kind'] for d in manifest['documents']], ['probation'])
        with ZipFile(path) as archive:
            values = controls(xml_for(archive.read(archive.namelist()[0])))
            self.assertEqual(values['pz_datum_von'], '01.02.2025')
            self.assertEqual(values['pz_datum_bis'], '30.04.2025')

    def test_missing_second_template_removes_incomplete_package(self):
        Path(self.paths['outlook']).unlink()
        with self.assertRaisesRegex(ValueError, 'konfiguriert'):
            self.generate()
        self.assertEqual(list((self.root / 'output').iterdir()), [])

    def test_goal_assignment_is_not_taken_from_another_employment(self):
        self.add_goals()
        self.assertEqual(prior_goals(self.db, employee_pn='111113', assignment='2', year=2025), ([], [], {}))

    def test_preparation_attachments_once_with_manager_data_and_blank_employee(self):
        from webapp.services.word_packages import preparation_templates
        path, manifest = self.generate()
        self.assertEqual(len(manifest['attachments']), 2)
        manager = self.db.execute("SELECT * FROM employees WHERE pn='111116'").fetchone()
        with ZipFile(path) as archive:
            self.assertEqual(archive.read('MD_Reflexion.docx'), preparation_templates({})['reflection'].read_bytes())
            feedback = next(a for a in manifest['attachments'] if a['kind']=='feedback')
            self.assertTrue(feedback['filename'].startswith('NameMA_Feedback_an_'))
            self.assertTrue(feedback['filename'].endswith('_111116.docx'))
            values = controls(xml_for(archive.read(feedback['filename'])))
            self.assertEqual(values['fb_name_vg'], f"{manager['first_name']} {manager['last_name']}")
            self.assertEqual(values['fb_pn_vg'], '111116')
            self.assertIn('Mitarbeitende/r', values['fb_name_ma'])
            self.assertNotIn('111113', values['fb_name_ma'])

    def test_broken_feedback_template_removes_incomplete_package(self):
        self.paths['feedback'] = str(self.root/'missing.docx')
        with self.assertRaisesRegex(ValueError, 'Beilage'):
            self.generate()
        self.assertEqual(list((self.root/'output').iterdir()), [])

    def test_stored_package_downloads_zip_and_generation_by_hand_is_gone(self):
        # Packages are made by «Versand»; a stored package can still be downloaded.
        client = self.app.test_client()
        response = client.post(f'/cycles/{self.cycle_id}/managers/111116/word-package', data={'case_id': self.case_id})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM audit_log WHERE action='word_package_created'").fetchone()[0], 0)
        from tests import dispatch_packages
        _batch, ids = dispatch_packages.prepare(self.db, self.cycle_id, manager_pns=['111116'],
                                                template_paths=self.paths, output_dir=self.root/'dispatch')
        manifest = json.loads(self.db.execute('SELECT manifest_json FROM word_dispatch_packages WHERE id=?', (ids[0],)).fetchone()[0])
        response = client.get(f"/word-packages/{ids[0]}/download")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(ZipFile(io.BytesIO(response.data)).namelist()),
                         len(manifest['documents'])+len(manifest['attachments']))
        response.close()


if __name__ == '__main__':
    unittest.main()
