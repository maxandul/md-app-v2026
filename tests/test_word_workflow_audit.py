"""Regression des Word-PDF-Ablaufs über die tatsächlich angebotenen HTTP-Aktionen."""
import io
import unittest
from pathlib import Path
from tests import test_word_packages as fixtures
from tests.test_word_pdf_imports import sample_pdf


class WordWorkflowAuditTest(unittest.TestCase):
    setUp=fixtures.WordPackagesTest.setUp
    tearDown=fixtures.WordPackagesTest.tearDown

    def test_whole_http_workflow_download_review_handoff_and_sap(self):
        client=self.app.test_client()
        manager=f'/cycles/{self.cycle_id}/managers/111116'
        for page in ['/stammdaten','/dialoge','/ruecklaeufe','/sap-export','/auswertungen']:
            self.assertEqual(client.get(page).status_code,200,page)
        self.assertEqual(client.get('/',follow_redirects=True).status_code,200)
        self.assertEqual(client.get('/versand').status_code,302)
        # Packages are made by «Versand»; the former manager page is gone.
        self.assertEqual(client.post(manager+'/word-package').status_code,404)
        from tests import dispatch_packages
        dispatch_packages.prepare(self.db,self.cycle_id,manager_pns=['111116'],template_paths=self.paths,output_dir=Path(self.app.config['STORAGE_ROOT'])/'word_dispatch')
        package=self.db.execute('SELECT id FROM word_dispatch_packages').fetchone()[0]
        with client.get(f'/word-packages/{package}/download') as response:
            self.assertTrue(response.data.startswith(b'PK'))
        for kind,year in [('review',2025),('outlook',2026)]:
            path=sample_pdf(self.root/f'{kind}.pdf',kind=kind,year=year)
            response=client.post('/word-pdf-imports',data={'word_pdf_files':(io.BytesIO(path.read_bytes()),f'{kind}.pdf')})
            review_url=response.location
            self.assertIn('/word-pdf-imports/',review_url)
            form={'document_kind':kind,'pn':'111113','manager_pn':'111116','period_start':f'{year}-01-01','period_end':f'{year}-12-31','dialog_date':f'{year}-12-15','conducted':'ja','rating':'C' if kind=='review' else '', 'scope':'full','assignment':'1','case_id':self.case_id,'destination':'case','checked':'yes'}
            form.update(performance_title='Erstes Ziel', performance_criteria='Messbar', performance_steps='1. Schritt eins\n2. Schritt zwei', performance_target_date='31.12.', development_title='Entwicklung', development_competency='Selbstmanagement', development_steps='Plan')
            response=client.post(review_url,data=form,follow_redirects=True)
            self.assertIn('Keine Unterschriftenprüfung erforderlich',response.text)
            row=self.db.execute('SELECT id,handoff_status FROM official_documents WHERE document_kind=?',(kind,)).fetchone()
            self.assertEqual(row['handoff_status'],'staged')
            document=self.db.execute('SELECT * FROM official_documents WHERE id=?',(row['id'],)).fetchone()
            self.assertEqual(document['handoff_status'],'staged')
            self.assertTrue(Path(document['stored_path']).is_file())
            with client.get(review_url+'/original') as response:
                self.assertEqual(response.status_code,200)
        self.assertEqual(self.db.execute('SELECT status FROM dialog_cases WHERE case_id=?',(self.case_id,)).fetchone()[0],'vollstaendig')
        with client.post(f'/cycles/{self.cycle_id}/sap-export') as response:
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.data.startswith(b'PK'))
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM sap_export_rows').fetchone()[0],1)
        self.assertEqual(client.post(f'/cycles/{self.cycle_id}/sap-export').status_code,302)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM sap_export_rows').fetchone()[0],1)

        # The accepted outlook must become next year's Word review goals.
        from webapp.services.cycles import create_cycle
        from webapp.services.word_packages import prior_goals
        from zipfile import ZipFile
        sap_import = self.db.execute('SELECT sap_import_id FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()[0]
        next_cycle = create_cycle(self.db, review_year=2026, sap_import_id=sap_import)
        goals, development, source = prior_goals(self.db, employee_pn='111113', assignment='1', year=2026)
        self.assertEqual([goal['title'] for goal in goals], ['Erstes Ziel'])
        self.assertEqual([goal['title'] for goal in development], ['Entwicklung'])
        self.assertEqual(source['case_id'], self.case_id)
        next_case = self.db.execute("SELECT case_id FROM dialog_cases WHERE cycle_id=? AND employee_pn='111113'", (next_cycle,)).fetchone()[0]
        from webapp.services.word_packages import create_word_package
        path, _manifest = create_word_package(self.db, cycle_id=next_cycle, manager_pn='111116', template_paths=self.paths,
                                              output_dir=self.root/'next', case_id=next_case)
        with ZipFile(path) as archive:
            reviews = [name for name in archive.namelist() if name.endswith('.docx') and 'Rückblick' in name]
            contents = [fixtures.controls(fixtures.xml_for(archive.read(name))) for name in reviews]
        self.assertTrue(any('Erstes Ziel' in value.get('rb_ziel_vorjahr_1', '') for value in contents))
        self.assertEqual(self.db.execute('SELECT status FROM dialog_cases WHERE case_id=?',(next_case,)).fetchone()[0], 'offen')

        # Restore a real workflow snapshot, including stored PDFs and Word ZIPs.
        from webapp.services.operations import create_system_backup, restore_system_backup
        from webapp.db import close_db, get_db
        import hashlib
        roots = [Path(self.app.config[key]) for key in ('STORAGE_ROOT', 'DOSSIER_HANDOFF_ROOT')]
        files = {p: hashlib.sha256(p.read_bytes()).hexdigest() for root in roots for p in root.rglob('*') if p.is_file()}
        self.assertTrue(any(p.suffix == '.zip' for p in files))
        self.assertTrue(any(p.suffix == '.pdf' for p in files))
        options = dict(database_path=Path(self.app.config['DATABASE']), storage_root=roots[0], dossier_root=roots[1])
        backup = create_system_backup(self.db, **options, backup_root=Path(self.app.config['BACKUP_ROOT']))
        for path in files:
            path.unlink()
        self.db.execute('DELETE FROM sap_export_rows')
        self.db.commit()
        close_db()
        restore_system_backup(backup['path'], **options)
        self.db = get_db()
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM sap_export_rows').fetchone()[0], 1)
        for path, digest in files.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, str(path))
        document_paths = [row[0] for row in self.db.execute('SELECT stored_path FROM official_documents')]
        self.assertTrue(all(Path(path).is_file() for path in document_paths))

    def test_default_ui_hides_legacy_and_admin_shows_configured_address(self):
        from unittest.mock import patch
        client=self.app.test_client()
        for page in ['/', '/stammdaten','/dialoge','/versand','/ruecklaeufe',f'/cycles/{self.cycle_id}']:
            html=client.get(page).text
            self.assertNotIn('Arbeitsmappe',html,page)
            self.assertNotIn('START-Datei',html,page)
        self.app.config.update(PUBLIC_BASE_URL='https://md.example.invalid',SERVER_BIND_HOST='127.0.0.1',SERVER_BIND_PORT=5050)
        with patch('socket.gethostname',return_value='TEST-SERVER'):
            html=client.get('/administration').text
        self.assertIn('TEST-SERVER',html)
        self.assertIn('https://md.example.invalid',html)
        self.assertIn('Erreichbarkeit nicht geprüft',html)
        self.app.config['LEGACY_WORKBOOKS']='enabled'
        self.assertNotIn('Arbeitsmappe',client.get('/versand?workflow=workbook').text)

if __name__=='__main__': unittest.main()
