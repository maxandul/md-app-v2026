"""Paket 1, Auftrag B: the shown state of the master data comparison, the SAP file and the closure.

Contradictions in a SAP master data file name their values and Excel rows; the SAP file splits
what stays out by reason and names replacement dates; the closure leads with what is open.
Only synthetic people and person numbers; nothing resembles real data.
"""
import dataclasses
import io
import json
import logging
import re
import unittest
from datetime import date
from unittest.mock import patch

import openpyxl

from tests import test_sap_export_workflow as export_fixtures
from tests.test_practice_mode import PracticeFixture
from tests.test_sap_rules import EMPLOYEES, TakeoverFixture, sap_row, stock_rows
from uebung import bestand
from webapp.services import export_closure_views as views, sap_export, sap_overview as overview, sap_staging as staging
from webapp.services import return_decisions, return_rules, sap_views


def workbook_with_gaps(rows, blank_after=()):
    """An XLSX as SAP writes it, with empty rows after the given row indexes (0-based, without header)."""
    book = openpyxl.Workbook()
    sheet = book.active
    header = list(rows[0])
    sheet.append(header)
    for index, row in enumerate(rows):
        sheet.append([row[column] for column in header])
        if index in blank_after:
            sheet.append([None] * len(header))
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def cell(data, line, column):
    """The value HR sees in Excel at ``line`` in the column named ``column``."""
    sheet = openpyxl.load_workbook(io.BytesIO(data)).active
    names = [c.value for c in sheet[1]]
    return sheet.cell(row=line, column=names.index(column) + 1).value


class ContradictionValuesTest(TakeoverFixture, unittest.TestCase):
    """1.5: the two values with the Excel row, in the row of the page and on the detail page."""

    def post(self, data, name='Personaldaten.xlsx'):
        return self.client.post('/stammdaten/abgleich/upload', follow_redirects=True, data={
            'csrf_token': self.csrf, 'sap_file': (io.BytesIO(data), name)})

    def conflict_row(self, pn):
        group = next(g for g in overview.overview(self.db)['groups'] if g['code'] == 'conflict')
        return group, next(r for r in group['rows'] if r['person_number'] == pn)

    def test_row_numbers_are_the_rows_hr_sees_in_excel_even_after_empty_rows(self):
        self.with_cycle()
        pn = EMPLOYEES[4]
        rows = stock_rows() + [sap_row(pn, self.employee_manager(pn), **{'OE Bez.': 'Abteilung Süd'})]
        data = workbook_with_gaps(rows, blank_after=(2, 7))
        self.post(data)
        group, row = self.conflict_row(pn)
        lines = [int(n) for n in re.findall(r'\(Zeile (\d+)\)', row['text'])]
        self.assertEqual(row['text'], f'OE: «Testbereich» (Zeile {lines[0]}) und «Abteilung Süd» (Zeile {lines[1]}).')
        # The rows point at exactly these values in the file, and at this person.
        self.assertEqual([cell(data, n, 'OE Bez.') for n in lines], ['Testbereich', 'Abteilung Süd'])
        self.assertEqual({str(cell(data, n, 'ID_NO_ZERO')) for n in lines}, {pn})
        self.assertNotIn('..', row['text'])
        self.assertIn('Bis zur Korrektur im SAP bleibt der bisherige Stand', group['note'])
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('OE: «Testbereich» (Zeile', page)
        self.assertIn('Bis zur Korrektur im SAP bleibt der bisherige Stand', page)

    def test_detail_page_shows_the_contradiction_instead_of_no_differences(self):
        self.with_cycle()
        pn = EMPLOYEES[4]
        self.post(workbook_with_gaps(stock_rows() + [sap_row(pn, self.employee_manager(pn), **{'OE Bez.': 'Abteilung Süd'})]))
        change = self.scalar("SELECT id FROM hr_sap_changes WHERE person_number=? AND category='conflict'", (pn,))
        page = self.client.get(f'/stammdaten/abgleich/person/{change}').text
        self.assertNotIn('Keine abweichenden Angaben', page)
        self.assertRegex(page, r'Ans\. 1 · OE</th><td>Testbereich</td><td><strong>Widersprüchlich:</strong> '
                               r'«Testbereich» \(Zeile \d+\) und «Abteilung Süd» \(Zeile \d+\)</td>')
        self.assertIn('Bis zur Korrektur im SAP bleibt der bisherige Stand', page)
        self.assertNotIn('OE Bez.', page.split('<main', 1)[1])

    def test_every_kind_of_check_names_its_values(self):
        pn = EMPLOYEES[2]
        manager = stock_rows()[1]['ID_NO_ZERO']
        other = stock_rows()[2]['ID_NO_ZERO']
        base = sap_row(pn, manager)
        cases = {
            'person': ([base, {**base, 'Rufname': 'Andere'}], f'Vorname: «{base["Rufname"]}» (Zeile 4) und «Andere» (Zeile 5)'),
            'position': ([base, {**base, 'Plans. Bez.': 'Leitung'}], 'Funktion: «Testfunktion» (Zeile 4) und «Leitung» (Zeile 5)'),
            'managers': ([base, {**base, 'Dir. Vorgesetzter (PN)': other}], None),
            'date': ([{**base, 'Eintritt': '32.13.2020'}], 'Eintritt: ungültiges Datum «32.13.2020» (Zeile 4)'),
            'period': ([{**base, 'Austritt': '2019-01-31'}], 'Austritt 31.01.2019 liegt vor Eintritt 01.01.2020 (Zeile 4)'),
        }
        people = [sap_row(manager, manager), sap_row(other, manager)]
        for name, (rows, expected) in cases.items():
            with self.subTest(name):
                path = self.root / f'{name}.xlsx'
                path.write_bytes(workbook_with_gaps(people + rows))
                _, issues, _ = staging.parse(path)
                texts = [sap_views.issue_text(i) for i in issues[pn] if i['blocking']]
                if name == 'managers':
                    self.assertTrue(any(re.fullmatch(r'Direkte Führungskraft: «[^»]+\(PN \d+\)» \(Zeile 4\) und '
                                                     r'«[^»]+\(PN \d+\)» \(Zeile 5\)', t) for t in texts), texts)
                else:
                    self.assertIn(expected, texts)
                # The stored text stays as before, so equal files keep their fingerprint.
                self.assertTrue(all(i['text'] for i in issues[pn]))

    def test_issues_stored_without_values_still_show(self):
        self.with_cycle()
        pn = EMPLOYEES[4]
        self.post(workbook_with_gaps(stock_rows() + [sap_row(pn, self.employee_manager(pn), **{'OE Bez.': 'Andere OE'})]))
        change = self.scalar("SELECT id FROM hr_sap_changes WHERE person_number=? AND category='conflict'", (pn,))
        old = [{'blocking': True, 'text': 'Widersprüchliche Anstellungsangabe: OE Bez.', 'rows': []}]
        with self.db:
            self.db.execute('UPDATE hr_sap_changes SET issues_json=? WHERE id=?', (json.dumps(old), change))
        _, row = self.conflict_row(pn)
        self.assertEqual(row['text'], 'Widersprüchliche Anstellungsangabe: OE.')
        page = self.client.get(f'/stammdaten/abgleich/person/{change}')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Widersprüchliche Anstellungsangabe: OE.', page.text)
        history = self.client.get('/stammdaten/abgleich?kind=conflict').text
        self.assertIn('Widerspruch in der Datei – Widersprüchliche Anstellungsangabe: OE.', history)

    def test_values_never_reach_the_log(self):
        self.with_cycle()
        pn = EMPLOYEES[4]
        records = []
        handler = logging.Handler(logging.DEBUG)
        handler.emit = records.append
        root = logging.getLogger()
        root.addHandler(handler)
        level = root.level
        root.setLevel(logging.DEBUG)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, level)
        self.post(workbook_with_gaps(stock_rows() + [sap_row(pn, self.employee_manager(pn), **{'OE Bez.': 'Geheime Einheit'})]))
        self.assertTrue(self.conflict_row(pn))
        self.assertFalse([r for r in records if 'Geheime Einheit' in r.getMessage()])


class SapFileShownStateTest(unittest.TestCase):
    """1.8 and 1.9a: what stays out by reason; replacement dates named above the button."""
    setUp = export_fixtures.SapWorkflowTest.setUp
    tearDown = export_fixtures.SapWorkflowTest.tearDown
    token = export_fixtures.SapWorkflowTest.token
    document = export_fixtures.SapWorkflowTest.document
    batch = export_fixtures.SapWorkflowTest.batch

    def url(self, **args):
        query = '&'.join(f'{k}={v}' for k, v in args.items())
        return f'/abschluss-export/{self.cycle_id}/sap' + ('?' + query if query else '')

    def waiting_cases(self):
        return [r['case_id'] for r in sap_export.inspect_sap_upload(self.db, self.cycle_id) if r['state'] == 'waiting']

    def intake(self, case_id, number, reason='rating_missing'):
        """An open intake with its stored decision, as the reading leaves it (same file, so the decision counts)."""
        sha = f'{number:064d}'
        with self.db:
            self.db.execute('''INSERT INTO word_pdf_imports(id,original_filename,stored_path,sha256,parsed_json,created_at)
                VALUES (?,?,?,?,'{}','2026-12-10T10:00:00+00:00')''', (number, 'synthetisch.pdf', 'nicht-vorhanden.pdf', sha))
            self.db.execute('''INSERT INTO hr_return_rule_outcomes(import_id,outcome,reason,case_id,part_kind,sha256,rules_version,evaluated_at)
                VALUES (?,?,?,?,?,?,?,'2026-12-10T10:00:00+00:00')''',
                (number, return_rules.REASONS[reason][0], reason, case_id, 'review' if case_id else '', sha, return_decisions.RULES_VERSION))
        return sha

    def clarify(self, number, sha, case_id):
        """HR said in the line which conversation the intake belongs to."""
        decision = return_rules.Decision(outcome=return_rules.REASONS['accepted_rating'][0], reason='accepted_rating',
                                         document_type='review', case_id=case_id, part_kind='review', rating='B', sha256=sha)
        with self.db:
            self.db.execute('''INSERT INTO hr_return_rule_clarifications(import_id,case_id,decision_json,sha256,rules_version,created_at,updated_at)
                VALUES (?,?,?,?,?,'2026-12-11T10:00:00+00:00','2026-12-11T10:00:00+00:00')''',
                (number, case_id, json.dumps(dataclasses.asdict(decision), sort_keys=True), sha, return_decisions.RULES_VERSION))

    def test_what_stays_out_is_split_by_reason_and_adds_up(self):
        self.document()
        before = sap_export.file_fingerprint(sap_export.inspect_sap_upload(self.db, self.cycle_id))
        waiting = self.waiting_cases()
        self.assertGreaterEqual(len(waiting), 4, waiting)
        left, requested, received, outlook_only = waiting[:4]
        with self.db:
            self.db.execute('UPDATE employees SET active=0 WHERE pn=(SELECT employee_pn FROM dialog_cases WHERE case_id=?)', (left,))
            self.db.execute("UPDATE dialog_events SET required_scope='outlook_only' WHERE legacy_case_id=?", (outlook_only,))
        self.intake(requested, 9001)
        self.intake(received, 9002)
        with patch('webapp.services.return_requests.requested_ids', return_value={9001}):
            plan = views.export_plan(self.db, self.cycle_id)
            page = self.client.get(self.url()).text
            only = self.client.get(self.url(state='waiting_requested')).text
        reasons = {r['case_id']: r.get('waiting_reason') for r in plan['rows'] if r['state'] == 'waiting'}
        self.assertEqual((reasons[left], reasons[requested], reasons[received]), ('left', 'requested', 'received'))
        excluded = next(r for r in plan['rows'] if r['case_id'] == outlook_only)
        self.assertEqual((excluded['state'], excluded['reason']), ('excluded', views.NO_REVIEW))
        # The groups add up to what stays out, and the file is the same as before.
        self.assertEqual(sum(g['count'] for g in plan['waiting_groups']), plan['counts']['waiting'])
        self.assertEqual(sap_export.file_fingerprint(sap_export.inspect_sap_upload(self.db, self.cycle_id)), before)
        self.assertEqual(len(plan['ready']), 1)
        out = page[page.index('<h2>Bleibt vorerst draussen</h2>'):]
        out = out[:out.index('</section>')]
        outstanding = plan['counts']['waiting'] - 3
        words = re.sub(r'<[^>]+>', '', out)
        self.assertIn(f'{plan["counts"]["waiting"]} Rückblicke fehlen noch: 1 zurück, aber nachgefordert · '
                      f'1 eingegangen, noch nicht übernommen · 1 ausgetreten · {outstanding} noch nicht zurück.', words)
        self.assertIn('state=waiting_requested', out)
        name = self.db.execute('SELECT e.first_name,e.last_name FROM dialog_cases c JOIN employees e ON e.pn=c.employee_pn '
                               'WHERE c.case_id=?', (requested,)).fetchone()
        listed = only[only.index('<tbody>', only.index('id="einzeln"')):]
        self.assertEqual(listed.count('<tr>'), 1)
        self.assertIn(f'{name[0]} {name[1]}', listed)
        self.assertIn('Zurück, aber nachgefordert (1)', only)
        self.assertIn(f'Keine Beurteilung für SAP ({plan["counts"]["excluded"]})', only)
        self.assertIn(outlook_only, [r['case_id'] for r in plan['rows'] if r['state'] == 'excluded'])

    def test_an_intake_hr_assigned_in_a_clarification_counts_as_received(self):
        self.document()
        case_id = self.waiting_cases()[0]
        sha = self.intake('', 9003, reason='person_unknown')

        def reason():
            plan = views.export_plan(self.db, self.cycle_id)
            return next(r['waiting_reason'] for r in plan['rows'] if r['case_id'] == case_id)
        self.assertEqual(reason(), 'outstanding')  # nobody knows yet whose document it is
        self.clarify(9003, sha, case_id)
        self.assertEqual(reason(), 'received')

    def test_replacement_dates_are_named_above_the_button_and_on_the_file(self):
        self.document(dialog_date='')
        other = self.waiting_cases()[0]
        self.document(other)
        plan = views.export_plan(self.db, self.cycle_id)
        self.assertEqual((plan['replacements']['count'], plan['replacements']['total']), (1, 2))
        origin = next(r for r in plan['rows'] if r['case_id'] == self.case_id)['evidence']['date_origin']
        page = self.client.get(self.url()).text
        block = page[page.index('<h2>Bestätigen</h2>'):page.index('</form>', page.index('<h2>Bestätigen</h2>'))]
        text = re.sub(r'<[^>]+>', '', block)
        self.assertIn(f'1 der 2 Rückblicke kommt in die Datei mit einem Ersatzdatum statt des Gesprächsdatums: '
                      f'1 {views.REPLACEMENT_ORIGINS[origin]}', text)
        self.assertLess(block.index('Ersatzdatum'), block.index('SAP-Datei mit 2 Rückblicken erstellen'))
        self.assertIn('state=replaced', block)
        only = self.client.get(self.url(state='replaced')).text
        listed = only[only.index('<tbody>', only.index('id="einzeln"')):]
        self.assertEqual(listed.count('<tr>'), 1)
        batch = self.batch()
        sheet = self.client.get(f'/abschluss-export/batch/{batch["id"]}').text
        self.assertIn('1 der 2 Rückblicke steht in dieser Datei mit einem Ersatzdatum', re.sub(r'<[^>]+>', '', sheet))
        filtered = self.client.get(f'/abschluss-export/batch/{batch["id"]}?datum=ersatz').text
        self.assertEqual(filtered.split('<tbody>', 1)[1].split('</tbody>', 1)[0].count('<tr>'), 1)

    def test_without_replacement_nothing_is_said(self):
        self.document()
        page = self.client.get(self.url()).text
        self.assertNotIn('Ersatzdatum statt', page)
        batch = self.batch()
        self.assertNotIn('Ersatzdatum statt', self.client.get(f'/abschluss-export/batch/{batch["id"]}').text)


class ClosureAndCycleLinkTest(unittest.TestCase):
    """1.11: open points lead, closing anyway is a side button; the link names what it does."""
    setUp = export_fixtures.SapWorkflowTest.setUp
    tearDown = export_fixtures.SapWorkflowTest.tearDown

    def test_open_points_come_first_and_closing_is_a_side_button(self):
        page = self.client.get(f'/abschluss-export/{self.cycle_id}/abschluss').text
        main = page.split('<main', 1)[1]
        self.assertNotIn('button--primary">Durchlauf abschliessen', main)
        self.assertIn('<button class="button button--quiet">Trotzdem abschliessen</button>', main)
        self.assertLess(main.index('Offene Punkte erledigen'), main.index('Trotzdem abschliessen'))
        self.assertLess(main.index('<th>Prüfpunkt</th>'), main.index('Trotzdem abschliessen'))
        self.assertEqual(main.count('<th>Prüfpunkt</th>'), 1)

    def test_without_open_points_the_main_button_closes(self):
        with patch('webapp.services.hr_workflow.closure_summary', return_value={'Offene Unterlagen für einzelne Personen': 0}):
            page = self.client.get(f'/abschluss-export/{self.cycle_id}/abschluss').text
        main = page.split('<main', 1)[1]
        self.assertIn('<button class="button button--primary">Durchlauf abschliessen</button>', main)
        self.assertNotIn('Trotzdem abschliessen', main)

    def test_new_cycle_link_says_what_it_opens(self):
        page = self.client.get(f'/durchlauf?cycle_id={self.cycle_id}').text
        self.assertIn('>Neuen Durchlauf eröffnen</a>', page)
        self.assertNotIn('Anderes Rückblickjahr', page)


class PracticeFormDatesTest(PracticeFixture, unittest.TestCase):
    """1.9b: practice forms carry a plausible date; exactly one keeps an implausible one on purpose."""

    def setUp(self):
        self.build()

    def test_fresh_practice_stock_shows_form_dates_and_exactly_one_replacement(self):
        from webapp.db import get_db
        with self.app.app_context():
            db = get_db()
            cycle_id = db.execute('SELECT id FROM cycles').fetchone()[0]
            plan = views.export_plan(db, cycle_id)
        ready = [r for r in plan['rows'] if r['state'] == 'ready']
        self.assertGreater(len(ready), 1)
        replaced = [r for r in ready if r['evidence']['date_origin'] != 'form']
        self.assertEqual([(r['first_name'], r['last_name']) for r in replaced], [(bestand.DAVID.first, bestand.DAVID.last)])
        for row in ready:
            if row in replaced:
                continue
            self.assertLessEqual(date.fromisoformat(row['export_row']['dialog_date']), date.today())
            self.assertEqual(row['export_row']['dialog_date'], row['evidence']['original_dialog_date'])
        page = self.browser.open(f'/abschluss-export/{cycle_id}/sap')
        text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', page.html))
        self.assertIn(f'1 der {len(ready)} Rückblicke kommt in die Datei mit einem Ersatzdatum', text)

    def test_dialog_date_lies_before_the_receipt(self):
        received = date(2026, 12, 16)
        plain = bestand.Return('review', bestand.MIRA)
        self.assertEqual(bestand.dialog_date(plain, received), date(2026, 12, 9))
        typo = bestand.Return('review', bestand.DAVID, date_typo=True)
        self.assertGreater(bestand.dialog_date(typo, received), received)
        self.assertEqual(sum(item.date_typo for item in bestand.EARLIER_RETURNS + bestand.INBOX_RETURNS), 1)


if __name__ == '__main__':
    unittest.main()
