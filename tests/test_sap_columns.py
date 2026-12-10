"""Column contracts: explicit partial imports never erase absent fields."""
import io
import json
import unittest
from openpyxl import load_workbook
from tests import test_sap_staging as fixtures
from webapp.services import sap_staging as sap


class SapColumnsTest(unittest.TestCase):
    setUp = fixtures.SapStagingTest.setUp
    tearDown = fixtures.SapStagingTest.tearDown
    frame = fixtures.SapStagingTest.frame
    preview = fixtures.SapStagingTest.preview
    row = fixtures.SapStagingTest.row

    def apply_row(self, batch, pn='111113', **options):
        row = self.row(batch, pn)
        return sap.apply(self.db, {row['id']: row['revision']}, reason='Spaltenumfang geprüft', **options)

    def test_every_optional_column_can_be_absent_without_creating_false_changes(self):
        with self.db:
            self.db.execute("UPDATE employees SET salutation='frau' WHERE pn='111113'")
        frame = self.frame().rename(columns={'BsGrd': 'BG'})
        frame['Anredeschlüssel'] = 'Frau'
        before = sap.snapshot(self.db, '111113')
        for index, names in enumerate(sap.PREVIEW_COLUMNS):
            if names[0] in sap.IDENTITY_COLUMNS:
                continue
            with self.subTest(column=names[0]):
                batch = self.preview(frame.drop(columns=[names[0]]), f'missing-{index}.xlsx')
                row = self.row(batch)
                self.assertEqual(json.loads(row['after_json']), before)
                self.assertEqual(row['category'], 'unchanged')
                with self.assertRaisesRegex(ValueError, 'ausdrücklich bestätigen'):
                    self.apply_row(batch)
                self.apply_row(batch, allow_missing_columns=True)
                self.assertEqual(sap.snapshot(self.db, '111113'), before)

    def test_only_identity_columns_are_required_and_new_people_remain_assignable(self):
        frame = self.frame()[['ID_NO_ZERO', 'Ans.']].copy()
        frame.loc[frame['ID_NO_ZERO'].astype(str) == '111113', 'ID_NO_ZERO'] = '999991'
        batch = self.preview(frame)
        row = self.row(batch, '999991')
        self.assertEqual(row['category'], 'new')
        self.apply_row(batch, '999991', allow_missing_columns=True)
        after = sap.snapshot(self.db, '999991')
        self.assertEqual(after['person']['first_name'], '')
        self.assertEqual(after['employments'][0]['assignment_number'], '1')
        self.assertEqual(after['employments'][0]['managers'], [])

    def test_partial_import_ui_and_server_require_additional_confirmation(self):
        with self.db:
            self.db.execute("UPDATE employees SET salutation='frau' WHERE pn='111113'")
        frame = self.frame().drop(columns=['Anredeschlüssel'])
        frame.loc[frame['ID_NO_ZERO'].astype(str) == '111113', 'OE Bez.'] = 'Neue OE'
        batch = self.preview(frame)
        row = self.row(batch)
        index = self.client.get('/stammdaten/abgleich', query_string={'batch_id': batch})
        self.assertIn('Der Export ist unvollständig', index.text)
        self.assertIn('Anredeschlüssel', index.text)
        values = {'csrf_token': self.csrf, 'selected': f"{row['id']}:{row['revision']}",
                  'batch_id': batch, 'checked': 'yes'}
        page = self.client.post('/stammdaten/abgleich/auswahl', data=values)
        self.assertIn('name="allow_missing_columns"', page.text)
        denied = self.client.post('/stammdaten/abgleich/uebernehmen', data=values, follow_redirects=True)
        self.assertIn('ausdrücklich bestätigen', denied.text)
        self.assertEqual(self.row(batch)['data_status'], 'pending')
        self.client.post('/stammdaten/abgleich/uebernehmen', data={**values, 'allow_missing_columns': 'yes'})
        after = sap.snapshot(self.db, '111113')
        self.assertEqual(after['person']['salutation'], 'frau')
        self.assertEqual(after['employments'][0]['org_unit'], 'Neue OE')
        audit = json.loads(self.db.execute("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='apply'", (row['id'],)).fetchone()[0])
        self.assertEqual(audit['missing_columns'], ['Anredeschlüssel'])
        self.assertTrue(audit['allow_missing_columns'])

    def test_present_empty_column_can_clear_value_and_does_not_reuse_partial_preview(self):
        with self.db:
            self.db.execute("UPDATE employees SET salutation='frau' WHERE pn='111113'")
        partial = self.preview(self.frame().drop(columns=['Anredeschlüssel']), 'partial.xlsx')
        complete = self.preview(self.frame(), 'empty.xlsx')
        self.assertNotEqual(partial, complete)
        self.assertEqual(self.row(partial)['category'], 'unchanged')
        self.assertEqual(self.row(complete)['category'], 'changed')
        self.apply_row(complete)
        self.assertEqual(sap.snapshot(self.db, '111113')['person']['salutation'], '')

    def test_missing_columns_preserve_each_employment_independently(self):
        frame = self.frame()
        second = frame[frame['ID_NO_ZERO'].astype(str) == '111113'].iloc[:1].copy()
        second['Ans.'] = '2'; second['OE Bez.'] = 'Andere OE'; second['Dir. Vorgesetzter (PN)'] = '111114'
        import pandas as pd
        frame = pd.concat([frame, second], ignore_index=True)
        full = self.preview(frame, 'multiple.xlsx'); self.apply_row(full)
        before = sap.snapshot(self.db, '111113')
        partial = self.preview(frame.drop(columns=['OE Bez.', 'Dir. Vorgesetzter (PN)', 'Eintritt']), 'multiple-partial.xlsx')
        self.apply_row(partial, allow_missing_columns=True)
        self.assertEqual(sap.snapshot(self.db, '111113'), before)

    def test_incomplete_permission_columns_preserve_the_complete_prior_set(self):
        frame = self.frame()
        for col, value in {'Beginn Bewilligung': '2026-01-01', 'Ende Bewilligung': '2027-12-31',
                           'Bewilligung': 'Nebenbeschäftigung', 'Bewilligung für': 'Verein'}.items():
            frame[col] = value
        batch = self.preview(frame); self.apply_row(batch)
        before = sap.snapshot(self.db, '111113')
        self.assertTrue(before['employments'][0]['permissions'])
        partial = frame.drop(columns=['Ende Bewilligung'])
        partial['Bewilligung für'] = 'Andere Tätigkeit'
        batch = self.preview(partial, 'partial-permissions.xlsx')
        self.apply_row(batch, allow_missing_columns=True)
        self.assertEqual(sap.snapshot(self.db, '111113'), before)

    def test_missing_entry_column_still_validates_preserved_entry_against_new_exit(self):
        frame = self.frame().drop(columns=['Eintritt'])
        frame.loc[frame['ID_NO_ZERO'].astype(str) == '111113', 'Austritt'] = '2010-01-01'
        batch = self.preview(frame)
        self.assertEqual(self.row(batch)['category'], 'conflict')
        with self.assertRaisesRegex(ValueError, 'widersprüchlichen'):
            self.apply_row(batch, allow_missing_columns=True)

    def test_recomparison_refreshes_preserved_values_and_rejects_stale_selection(self):
        batch=self.preview(self.frame().drop(columns=['Anredeschlüssel']))
        row=self.row(batch)
        with self.db:self.db.execute("UPDATE employees SET salutation='herr' WHERE pn='111113'")
        with self.assertRaisesRegex(ValueError,'veraltet'):
            self.apply_row(batch,allow_missing_columns=True)
        sap.resolve(self.db,row['id'],revision=row['revision'],action='recompare',reason='Bestand neu geprüft',
                    token=sap.context_token(self.db,'111113'))
        refreshed=self.row(batch)
        self.assertEqual(json.loads(refreshed['after_json'])['person']['salutation'],'herr')
        self.assertEqual(refreshed['category'],'unchanged')
        self.apply_row(batch,allow_missing_columns=True)
        self.assertEqual(sap.snapshot(self.db,'111113')['person']['salutation'],'herr')

    def test_missing_degree_column_does_not_reactivate_previous_inactive_assignment(self):
        with self.db:
            self.db.execute("UPDATE employees SET active=0 WHERE pn='111113'")
            self.db.execute("UPDATE employment_assignments SET active=0 WHERE person_number='111113'")
        batch=self.preview(self.frame().drop(columns=['BsGrd']))
        self.apply_row(batch,allow_missing_columns=True)
        after=sap.snapshot(self.db,'111113')
        self.assertEqual(after['active'],0)
        self.assertEqual(after['employments'][0]['active'],0)

    def test_download_template_contains_all_expected_columns_and_no_person_data(self):
        response = self.client.get('/stammdaten/abgleich/vorlage')
        self.assertEqual(response.status_code, 200)
        book = load_workbook(io.BytesIO(response.data))
        sheet = book['SAP-Export']
        self.assertEqual([c.value for c in sheet[1]], [names[0] for names in sap.PREVIEW_COLUMNS])
        self.assertEqual(sheet.max_row, 1)
        self.assertIn('Pflichtspalte', sheet['A1'].comment.text)
        self.assertIn('Hinweise', book.sheetnames)
        book.close()


if __name__ == '__main__':
    unittest.main()
