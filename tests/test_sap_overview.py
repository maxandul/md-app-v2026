"""Open exceptions of the SAP comparison in groups, with the suggestion per row.

Only synthetic people and person numbers; nothing resembles real data.
"""
import json
import time
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

from webapp.services import sap_overview as overview, sap_staging as sap
from tests.test_sap_rules import EMPLOYEES, MANAGERS, TakeoverFixture, changed, sap_row, stock_rows, workbook


def stamp():
    return '2026-11-02T10:00:00+00:00'


class SapGroupsFixture(TakeoverFixture):
    """The takeover fixture with a few helpers for groups and parts."""

    def groups(self):
        return {g['code']: g for g in overview.overview(self.db)['groups']}

    def row_of(self, group, pn):
        return next(r for r in self.groups()[group]['rows'] if r['person_number'] == pn)

    def new_manager_for(self, pn):
        return next(m for m in MANAGERS if m != self.employee_manager(pn))

    def change_manager(self, pn, manager=None):
        manager = manager or self.new_manager_for(pn)
        self.upload(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': manager}))
        return manager

    def parts_of(self, pn):
        return {p['document_kind']: dict(p) for p in self.db.execute(
            'SELECT * FROM hr_resolved_obligations WHERE employee_pn=?', (pn,))}

    def package(self, manager_pn, case_id, kind, status):
        """A dispatch package for one part with the given Outlook status."""
        with self.db:
            package = self.db.execute('''INSERT INTO word_dispatch_packages(export_id,cycle_id,manager_pn,stored_path,sha256,
                source_fingerprint,manifest_json,created_at) VALUES (?,?,?,?,?,?,?,?)''',
                (f'test-{case_id}-{kind}-{status}', self.cycle_id, manager_pn, 'nicht-vorhanden.zip', '0' * 64, 'x',
                 json.dumps({'manager_pn': manager_pn, 'documents': [{'case_id': case_id, 'kind': kind}]}), stamp())).lastrowid
            self.db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,
                created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)''',
                (package, 'hr@example.invalid', manager_pn + '@example.invalid', 'Test', '', status, stamp(), stamp()))
        return package

    def deactivate(self, pn):
        with self.db:
            for table, column in (('employees', 'pn'), ('persons', 'person_number'), ('employment_assignments', 'person_number')):
                self.db.execute(f'UPDATE {table} SET active=0 WHERE {column}=?', (pn,))


class SapOverviewTest(SapGroupsFixture, unittest.TestCase):
    def test_nothing_to_decide(self):
        self.upload(stock_rows())
        self.assertEqual(overview.overview(self.db)['groups'], [])
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('Nichts zu entscheiden.', page)
        self.assertIn('Verlauf und Suche', page)
        self.assertLess(page.index('id="zu-entscheiden"'), page.index('Neue Datei hochladen'))
        self.assertLess(page.index('Neue Datei hochladen'), page.index('Verlauf und Suche'))
        self.assertNotIn('Was steht als Nächstes an?', page)

    def test_conflict_group_with_short_sentence_and_keep(self):
        self.with_cycle()
        rows = stock_rows() + [sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Andere OE'})]
        self.upload(rows)
        group = self.groups()['conflict']
        row = self.row_of('conflict', EMPLOYEES[4])
        self.assertEqual((group['total'], row['suggestion'], row['choices']), (1, 'keep', ('keep', 'wait')))
        self.assertEqual(row['text'], 'OE: «Testbereich» (Zeile 11) und «Andere OE» (Zeile 43).')
        self.assertIn('mit der nächsten Datei erledigt sich der Eintrag von selbst', group['note'])
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('Bisherigen Stand behalten (Vorschlag)', page)
        self.assertIn('1 Entscheid übernehmen', page)
        self.assertIn('<th scope="col">Widerspruch</th>', page)
        self.assertIn(f'aria-label="Entscheid für {row["name"]}"', page)

    def test_missing_group_suggests_left_with_exit_date_and_open_parts(self):
        self.with_cycle()
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] not in (EMPLOYEES[3], MANAGERS[1])])
        row = self.row_of('missing', EMPLOYEES[3])
        self.assertEqual((row['suggestion'], row['exit_date'], row['open_employee'], row['open_manager']), ('left', '', 2, 0))
        manager = self.row_of('missing', MANAGERS[1])
        self.assertGreater(manager['open_manager'], 0)
        self.assertEqual(self.groups()['missing']['note'], '')

    def test_partial_export_suggests_stay_for_everyone(self):
        self.with_cycle()
        gone = set(EMPLOYEES[10:15])
        # A partial export that brings nothing else is not taken over, but still counts as partial.
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] not in gone])
        self.assertEqual((self.result()['outcome'], self.result()['stop']), ('nothing', ['many_missing']))
        self.assertEqual({r['suggestion'] for r in self.groups()['missing']['rows']}, {'stay'})
        rows = changed(stock_rows(), EMPLOYEES[8], **{'OE Bez.': 'Neue OE'})
        self.upload([row for row in rows if row['ID_NO_ZERO'] not in gone])
        self.assertEqual(self.result()['outcome'], 'stopped')
        group = self.groups()['missing']
        self.assertEqual({r['suggestion'] for r in group['rows']}, {'stay'})
        self.assertIn('Teilauszug', group['note'])
        # Still so after the one confirmation.
        self.client.post(f"/stammdaten/abgleich/{self.latest_batch()['id']}/bestaetigen", data={'csrf_token': self.csrf})
        self.assertEqual({r['suggestion'] for r in self.groups()['missing']['rows']}, {'stay'})

    def test_manager_change_suggests_outlook_to_the_new_and_review_with_the_previous(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        new = self.change_manager(pn)
        row = self.row_of('manager_change', pn)
        names = {m: self.employee(m)['first_name'] + ' ' + self.employee(m)['last_name'] for m in (old, new)}
        self.assertEqual(row['text'], f'Rückblick bleibt bei {names[old]}, Ausblick neu an {names[new]}')
        self.assertEqual((row['suggestion'], row['new_manager']), ('suggest', new))
        self.assertEqual([(p['label'], p['state'], p['moves']) for p in row['parts']],
                         [('Rückblick', 'noch nicht versendet', False), ('Ausblick', 'noch nicht versendet', True)])
        self.assertEqual((row['old_managers'], row['new_managers']), ([names[old]], [names[new]]))
        self.assertEqual(row['hints'], [])

    def test_inactive_previous_manager_moves_both_parts_in_the_suggestion(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        new = self.change_manager(pn)
        self.deactivate(old)
        row = self.row_of('manager_change', pn)
        self.assertEqual([p['moves'] for p in row['parts']], [True, True])
        self.assertTrue(row['text'].startswith('Rückblick neu an '))

    def test_several_employments_or_unclear_manager_have_no_suggestion(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        new = self.new_manager_for(pn)
        rows = changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new})
        rows.append(sap_row(pn, new, **{'Ans.': '2'}))
        self.upload(rows)
        row = self.row_of('manager_change', pn)
        # No suggestion: the row stays open or HR closes it; the parts are changed on their own page.
        self.assertEqual((row['choices'], row['suggestion']), (('wait', 'seen'), 'wait'))
        self.assertTrue(row['basis'])
        self.assertIn('Mehrere Anstellungen', row['text'])
        page = self.client.get('/stammdaten/abgleich').text
        self.assertNotIn('Einzeln entscheiden', page)
        self.assertIn('name="choice_%d"' % row['change_id'], page)
        self.assertIn('<option value="wait" selected>Offen lassen</option>', page)
        self.assertIn('<option value="seen">Gespräche bleiben, wie sie sind</option>', page)
        self.assertNotIn('<option value="suggest"', page)
        self.assertIn('Zuständigkeit ändern', page)
        self.assertIn(f'/arbeit/dialogteile/{self.case_of(pn)}/outlook', page)
        # A new manager who is not active in the stock gives no suggestion either.
        other = EMPLOYEES[1]
        target = self.change_manager(other)
        self.deactivate(target)
        self.assertIn('nicht aktiv', self.row_of('manager_change', other)['text'])

    def test_sent_outlook_gets_an_honest_hint_and_a_return_blocks(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        case_id = self.case_of(pn)
        self.package(old, case_id, 'outlook', 'sent_confirmed')
        self.change_manager(pn)
        row = self.row_of('manager_change', pn)
        outlook = row['parts'][1]
        self.assertTrue(outlook['state'].startswith('versendet am 02.11.2026'))
        self.assertEqual(len(row['hints']), 1)
        self.assertIn('steht er danach wieder zum Versand bereit', row['hints'][0])
        self.assertNotIn('ß', row['hints'][0])
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='received' WHERE id=?",
                            (self.parts_of(pn)['outlook']['id'],))
        outlook = self.row_of('manager_change', pn)['parts'][1]
        self.assertEqual((outlook['state'], outlook['blocked']), ('Rücklauf da', ['Rücklauf liegt vor oder Eingang ungeklärt.']))
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn(f'/arbeit/dialogteile/{case_id}/outlook', page)

    def test_other_changes_group_names_the_change_old_to_new(self):
        self.with_cycle()
        pn = EMPLOYEES[6]
        self.upload(changed(stock_rows(), pn, **{'Austritt': '2099-12-31', 'BsGrd': 80}))
        row = self.row_of('other_changes', pn)
        self.assertEqual(row['text'], 'Austritt leer → 31.12.2099; BG 100 % → 80 %.')
        self.assertEqual((row['suggestion'], row['open_employee']), ('seen', 2))
        self.assertIn(f'/mitarbeitende/{pn}', self.client.get('/stammdaten/abgleich').text)

    def test_followup_with_several_codes_is_shown_once_under_the_manager_change(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        new = self.new_manager_for(pn)
        self.upload(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new, 'Austritt': '2099-12-31'}))
        groups = self.groups()
        self.assertNotIn('other_changes', groups)
        row = self.row_of('manager_change', pn)
        self.assertEqual(row['also'], 'Austritt leer → 31.12.2099.')

    def test_earlier_followups_have_one_button(self):
        self.with_cycle()
        with self.db:
            self.db.execute("""UPDATE hr_sap_changes SET followup_status='open' WHERE person_number IN (?,?)""",
                            (EMPLOYEES[0], EMPLOYEES[1]))
        group = self.groups()['earlier']
        self.assertEqual((group['total'], group['rows'], len(group['all'])), (2, [], 2))
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('Alle 2 als geprüft ablegen', page)
        self.assertIn('data-confirm=', page)
        self.assertIn('sap_decisions.js', page)

    def test_people_without_responsible_manager_are_a_notice(self):
        self.with_cycle()
        self.close_parts(EMPLOYEES[6])
        self.upload(changed(stock_rows(), EMPLOYEES[6], **{'Dir. Vorgesetzter (PN)': '799999'}))
        group = self.groups()['no_manager']
        row = self.row_of('no_manager', EMPLOYEES[6])
        self.assertEqual((row['named'], row['choices']), (['PN 799999 (nicht im Bestand)'], ()))
        self.assertIn('erhält die Person im nächsten Durchlauf kein Gespräch', group['note'])
        self.assertEqual(overview.overview(self.db)['decisions'], 0)

    def test_row_limit_names_the_total(self):
        self.with_cycle()
        gone = set(EMPLOYEES[:3])
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] not in gone])
        with patch.object(overview, 'ROW_LIMIT', 2):
            group = self.groups()['missing']
        self.assertEqual((group['total'], len(group['rows']), group['more'], group['decidable']), (3, 2, 1, 2))

    def test_open_details_up_to_ten_rows(self):
        self.with_cycle()
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] not in (EMPLOYEES[0],)])
        page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('<details id="gruppe-missing" open>', page)
        with patch.object(overview, 'OPEN_DETAILS_LIMIT', 0):
            page = self.client.get('/stammdaten/abgleich').text
        self.assertIn('<details id="gruppe-missing">', page)

    def test_superseded_rows_are_not_shown(self):
        self.with_cycle()
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] != EMPLOYEES[0]])
        first = self.row_of('missing', EMPLOYEES[0])['change_id']
        self.upload([row for row in changed(stock_rows(), EMPLOYEES[1], **{'OE Bez.': 'Neue OE'})
                     if row['ID_NO_ZERO'] != EMPLOYEES[0]])
        rows = self.groups()['missing']['rows']
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0]['change_id'], first)


class SapHistoryTest(SapGroupsFixture, unittest.TestCase):
    """«Verlauf und Suche» is information only; what waits links into its group."""

    def history(self, **query):
        page = self.client.get('/stammdaten/abgleich', query_string=query).text
        start = page.index('id="verlauf"')
        return page[start:page.index('</details>', start)]

    def test_history_holds_no_form_but_the_search(self):
        self.with_cycle()
        rows = changed(stock_rows(), EMPLOYEES[8], **{'OE Bez.': 'Neue OE'})
        rows += [sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Andere OE'})]
        self.upload([row for row in rows if row['ID_NO_ZERO'] != EMPLOYEES[3]])
        for query in ({}, {'state': 'all'}, {'state': 'waiting'}, {'batch_id': self.latest_batch()['id']}):
            with self.subTest(query=query):
                history = self.history(**query)
                self.assertEqual(history.count('<form'), 1)
                self.assertIn('<form method="get" role="search"', history)
                for removed in ('method="post"', 'type="checkbox"', 'name="selected"', 'auswählen', 'Prüfen</th>'):
                    self.assertNotIn(removed, history)
        history = self.history(state='all', q=EMPLOYEES[8])
        self.assertIn('Ans. 1 · OE: Testbereich → Neue OE', history)
        self.assertIn('Übernommen am ', history)
        self.assertIn(', automatisch', history)
        self.assertIn('Original</a>', history)
        self.assertIn('Übernommen: ', history)

    def test_unchanged_people_show_only_when_asked_for(self):
        self.with_cycle()
        self.upload(changed(stock_rows(), EMPLOYEES[8], **{'OE Bez.': 'Neue OE'}))
        batch = self.latest_batch()['id']
        history = self.history(batch_id=batch)
        self.assertIn('1 Einträge', history)
        self.assertIn('ohne unveränderte Personen', history)
        self.assertNotIn('<p>Unverändert.</p>', history)
        self.assertNotIn('<p>Unverändert.</p>', self.history(q=EMPLOYEES[0]))
        asked = self.history(batch_id=batch, kind='unchanged')
        self.assertIn('<p>Unverändert.</p>', asked)
        self.assertNotIn('ohne unveränderte Personen', asked)
        self.assertNotIn('Neue OE', asked)

    def test_waiting_rows_link_into_their_group(self):
        self.with_cycle()
        rows = changed(stock_rows(), EMPLOYEES[0], **{'Dir. Vorgesetzter (PN)': self.new_manager_for(EMPLOYEES[0])})
        rows += [sap_row(EMPLOYEES[4], self.employee_manager(EMPLOYEES[4]), **{'OE Bez.': 'Andere OE'})]
        self.upload([row for row in rows if row['ID_NO_ZERO'] != EMPLOYEES[3]])
        history = self.history(state='waiting')
        self.assertIn('3 Einträge', history)
        for code in ('conflict', 'missing', 'manager_change'):
            self.assertIn(f'<a href="#gruppe-{code}">Wartet auf Entscheid</a>', history)
        self.assertNotIn('Übernommen am', history)
        # Once decided, the row is done and links nowhere.
        conflict = self.row_of('conflict', EMPLOYEES[4])
        self.client.post('/stammdaten/abgleich/entscheide/conflict', data=MultiDict([
            ('csrf_token', self.csrf), ('row', f"{conflict['change_id']}:{conflict['revision']}"),
            (f"choice_{conflict['change_id']}", 'keep')]))
        history = self.history(state='done', q=EMPLOYEES[4])
        self.assertIn('Erledigt am ', history)
        self.assertIn('Bisherigen Stand behalten', history)
        self.assertNotIn('#gruppe-conflict', history)
        page = self.client.get(f"/stammdaten/abgleich/person/{conflict['change_id']}").text
        self.assertIn('Bisherigen Stand behalten: Widerspruch in der Datei', page)

    def test_removed_addresses_answer_cleanly(self):
        self.with_cycle()
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] != EMPLOYEES[3]])
        row = self.row_of('missing', EMPLOYEES[3])
        for path in ('/auswahl', '/uebernehmen', '/fehlende/auswahl', '/fehlende/bestaetigen'):
            with self.subTest(path=path):
                response = self.client.post('/stammdaten/abgleich' + path, data={
                    'csrf_token': self.csrf, 'selected': f"{row['change_id']}:{row['revision']}", 'checked': 'yes',
                    'reason': 'Test'})
                self.assertEqual(response.status_code, 404)
                self.assertEqual(self.client.get('/stammdaten/abgleich' + path).status_code, 404)
        detail = f"/stammdaten/abgleich/person/{row['change_id']}"
        self.assertEqual(self.client.get(detail).status_code, 200)
        self.assertEqual(self.client.post(detail, data={'csrf_token': self.csrf, 'action': 'retain', 'reason': 'Test',
                                                        'revision': row['revision']}).status_code, 405)
        self.assertEqual(self.change(EMPLOYEES[3])['data_status'], 'pending')
        self.assertEqual(self.employee(EMPLOYEES[3])['active'], 1)


class SapOverviewVolumeTest(SapGroupsFixture, unittest.TestCase):
    """2'500 people, 150 open follow-ups and 60 missing: page and one group decision."""
    PEOPLE = 2500
    LIMIT_SECONDS = 60  # generous: CI machines are slow

    def test_volume(self):
        from webapp.services import cycles
        managers = [str(720000 + index) for index in range(100)]
        rows = [sap_row(pn, managers[0] if pn != managers[0] else managers[1]) for pn in managers]
        rows += [sap_row(str(730000 + index), managers[index % len(managers)]) for index in range(self.PEOPLE - len(managers))]
        path = self.root / 'volume-1.xlsx'
        path.write_bytes(workbook(rows))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        self.cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        self.db.commit()
        self.dispatch(self.cycle_id)  # a cycle with a dispatch: changes open follow-ups instead of following
        employees = [r for r in rows if r['ID_NO_ZERO'] not in managers]
        changed_rows = {}
        for index, row in enumerate(employees[:150]):
            if index % 2:
                changed_rows[row['ID_NO_ZERO']] = {**row, 'Dir. Vorgesetzter (PN)': managers[(managers.index(row['Dir. Vorgesetzter (PN)']) + 1) % 100]}
            else:
                changed_rows[row['ID_NO_ZERO']] = {**row, 'Austritt': '2099-12-31'}
        gone = {r['ID_NO_ZERO'] for r in employees[150:210]}
        second = [changed_rows.get(r['ID_NO_ZERO'], r) for r in rows if r['ID_NO_ZERO'] not in gone]
        path = self.root / 'volume-2.xlsx'
        path.write_bytes(workbook(second))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        self.assertEqual((result.outcome, result.followups, result.held), ('applied', 150, {'missing': 60}))
        started = time.perf_counter()
        response = self.client.get('/stammdaten/abgleich')
        page_seconds = time.perf_counter() - started
        self.assertEqual(response.status_code, 200)
        groups = self.groups()
        self.assertEqual((groups['manager_change']['total'], groups['other_changes']['total'], groups['missing']['total']),
                         (75, 75, 60))
        started = time.perf_counter()
        response = self.client.get('/stammdaten/abgleich', query_string={'state': 'waiting', 'page': 3})
        history_seconds = time.perf_counter() - started
        self.assertEqual(response.status_code, 200)
        self.assertIn('210 Einträge · Seite 3 von 9', response.text)
        self.assertIn('<a href="#gruppe-', response.text)
        self.assertLess(history_seconds, self.LIMIT_SECONDS)
        form = [('csrf_token', self.csrf)]
        for row in groups['manager_change']['rows']:
            form += [('row', f"{row['change_id']}:{row['revision']}"), (f"choice_{row['change_id']}", row['suggestion']),
                     (f"basis_{row['change_id']}", row['basis'])]
        started = time.perf_counter()
        response = self.client.post('/stammdaten/abgleich/entscheide/manager_change', data=MultiDict(form), follow_redirects=True)
        decide_seconds = time.perf_counter() - started
        print(f'\nSAP overview {self.PEOPLE}: page {page_seconds:.2f}s, history {history_seconds:.2f}s, '
              f'75 manager changes decided {decide_seconds:.2f}s')
        self.assertIn('75 Entscheide übernommen.', response.text)
        self.assertNotIn('manager_change', self.groups())
        self.assertLess(page_seconds, self.LIMIT_SECONDS)
        self.assertLess(decide_seconds, self.LIMIT_SECONDS)


if __name__ == '__main__':
    unittest.main()
