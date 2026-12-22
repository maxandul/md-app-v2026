"""Group decisions on the SAP exceptions and the automatic marking of people who left.

Only synthetic people and person numbers; nothing resembles real data.
"""
import json
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

from webapp.services import dispatch_stages, part_responsibilities as parts, sap_actions as actions
from tests.test_sap_overview import SapGroupsFixture
from tests.test_sap_rules import EMPLOYEES, MANAGERS, changed, sap_row, stock_rows

URL = '/stammdaten/abgleich/entscheide/'


class SapActionsTest(SapGroupsFixture, unittest.TestCase):
    def post(self, group, rows, choices=None, **extra):
        """Post the rows of a group with their suggestion or the given choice per person."""
        form = [('csrf_token', self.csrf)]
        for row in rows:
            choice = (choices or {}).get(row['person_number'], row['suggestion'])
            form += [('row', f"{row['change_id']}:{row['revision']}"), (f"choice_{row['change_id']}", choice)]
            if row.get('basis'):
                form.append((f"basis_{row['change_id']}", row['basis']))
        form += list(extra.items())
        return self.client.post(URL + group, data=MultiDict(form), follow_redirects=True)

    def decisions(self, change_id, action):
        return [json.loads(r[0]) for r in self.db.execute(
            'SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action=? ORDER BY id', (change_id, action))]

    def manager_of_part(self, pn, kind):
        return self.parts_of(pn)[kind]['manager_pn']

    # conflicts

    def test_conflict_keep_retains_and_wait_leaves_open(self):
        self.with_cycle()
        rows = stock_rows() + [sap_row(pn, self.employee_manager(pn), **{'OE Bez.': 'Andere OE'}) for pn in EMPLOYEES[4:6]]
        self.upload(rows)
        shown = self.groups()['conflict']['rows']
        response = self.post('conflict', shown, {EMPLOYEES[5]: 'wait'})
        self.assertIn('1 Entscheid übernommen.', response.text)
        kept = self.change(EMPLOYEES[4])
        self.assertEqual(kept['data_status'], 'retained')
        self.assertEqual(self.decisions(kept['id'], 'conflict_keep')[0]['decision'], 'keep')
        self.assertEqual(self.change(EMPLOYEES[5])['data_status'], 'pending')
        self.assertEqual(self.employee(EMPLOYEES[4])['org_unit'], 'Testbereich')
        self.assertEqual([r['person_number'] for r in self.groups()['conflict']['rows']], [EMPLOYEES[5]])

    # missing people

    def test_missing_left_without_open_parts_has_no_followup(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.close_parts(pn)
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] != pn])
        backups = len(list((self.root / 'backup').glob('*.zip')))
        response = self.post('missing', self.groups()['missing']['rows'])
        self.assertIn('1 Entscheid übernommen.', response.text)
        self.assertEqual(len(list((self.root / 'backup').glob('*.zip'))), backups + 1)
        self.assertEqual(self.employee(pn)['active'], 0)
        self.assertEqual(self.employee(pn)['exit_date'], '')
        row = self.change(pn)
        self.assertEqual((row['data_status'], row['followup_status']), ('applied', 'none'))
        details = self.decisions(row['id'], 'missing_left')[0]
        self.assertEqual((details['decision'], details['reasons'], details['exit_date_inferred']), ('left', [], False))
        self.assertEqual(details['after']['active'], 0)
        self.assertNotIn('missing', self.groups())

    def test_missing_left_with_open_parts_opens_a_followup_with_codes(self):
        self.with_cycle()
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] not in (EMPLOYEES[3], MANAGERS[1])])
        cases = [tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases ORDER BY id')]
        self.post('missing', self.groups()['missing']['rows'])
        employee = self.change(EMPLOYEES[3])
        manager = self.change(MANAGERS[1])
        # The exit of the employee was decided with her open parts in the same row («offene Unterlagen
        # bleiben»): its follow-up is settled with the decision. The manager's open parts as manager stay.
        self.assertEqual((employee['followup_status'], manager['followup_status']), ('none', 'open'))
        decided = self.decisions(employee['id'], 'missing_left')[0]
        self.assertEqual((decided['reasons'], decided['settled']), ([], ['exit_or_inactive']))
        self.assertIn('manager_leaves', self.decisions(manager['id'], 'missing_left')[0]['reasons'])
        # Dialogs stay as they are; the manager now waits under «weitere Änderungen».
        self.assertEqual(cases, [tuple(r) for r in self.db.execute('SELECT * FROM dialog_cases ORDER BY id')])
        group = self.groups()['other_changes']
        texts = {r['person_number']: r['text'] for r in group['rows']}
        self.assertNotIn(EMPLOYEES[3], texts)
        self.assertIn('ist Führungskraft mit offenen Unterlagen', texts[MANAGERS[1]])

    def test_missing_stay_retains_and_keeps_active(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] != pn])
        backups = len(list((self.root / 'backup').glob('*.zip')))
        self.post('missing', self.groups()['missing']['rows'], {pn: 'stay'})
        self.assertEqual(len(list((self.root / 'backup').glob('*.zip'))), backups)
        self.assertEqual(self.employee(pn)['active'], 1)
        self.assertEqual(self.change(pn)['data_status'], 'retained')
        self.assertEqual(len(self.decisions(self.change(pn)['id'], 'missing_stay')), 1)

    def test_stale_row_is_left_out_and_counted_while_the_rest_is_taken_over(self):
        self.with_cycle()
        gone = (EMPLOYEES[3], EMPLOYEES[4])
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] not in gone])
        shown = self.groups()['missing']['rows']
        with self.db:  # the stock of one person changes after the page was shown
            self.db.execute("UPDATE employees SET email='neu@example.invalid' WHERE pn=?", (EMPLOYEES[4],))
        response = self.post('missing', shown, {EMPLOYEES[3]: 'stay', EMPLOYEES[4]: 'stay'})
        self.assertIn('1 Entscheid übernommen, 1 inzwischen geändert und noch offen.', response.text)
        self.assertEqual(self.change(EMPLOYEES[3])['data_status'], 'retained')
        self.assertEqual(self.change(EMPLOYEES[4])['data_status'], 'pending')
        # An outdated revision is stale too.
        result = actions.decide(self.db, 'missing', [actions.Entry(shown[1]['change_id'], shown[1]['revision'] + 5, 'stay')])
        self.assertEqual((result.decided, result.stale), (0, 1))

    # manager change

    def test_manager_change_suggestion_moves_the_outlook_only(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        new = self.change_manager(pn)
        case_id = self.case_of(pn)
        with patch('webapp.sap_routes.refresh_return_rules') as refreshed:
            response = self.post('manager_change', self.groups()['manager_change']['rows'])
        self.assertTrue(refreshed.called)
        self.assertIn('1 Entscheid übernommen.', response.text)
        self.assertEqual((self.manager_of_part(pn, 'review'), self.manager_of_part(pn, 'outlook')), (old, new))
        outlook = parts.resolve(self.db, case_id, 'outlook')
        self.assertEqual((outlook['reason'], outlook['form_org_source'], outlook['period_start'], outlook['period_end']),
                         ('Führungswechsel laut SAP', 'employee', '2026-01-01', '2026-12-31'))
        events = self.db.execute("SELECT details_json FROM hr_goal_events WHERE case_id=? AND action='responsibility_changed'",
                                 (case_id,)).fetchall()
        self.assertEqual([json.loads(e[0])['kind'] for e in events], ['outlook'])
        row = self.change(pn)
        self.assertEqual(row['followup_status'], 'done')
        details = self.decisions(row['id'], 'followup_manager')[0]
        self.assertEqual((details['decision'], [c['kind'] for c in details['changes']]), ('suggest', ['outlook']))
        self.assertNotIn('manager_change', self.groups())

    def test_manager_change_all_new_and_keep(self):
        self.with_cycle()
        first, second = EMPLOYEES[0], EMPLOYEES[1]
        new_first = self.new_manager_for(first)
        new_second = self.new_manager_for(second)
        rows = changed(stock_rows(), first, **{'Dir. Vorgesetzter (PN)': new_first})
        self.upload(changed(rows, second, **{'Dir. Vorgesetzter (PN)': new_second}))
        old_second = self.employee_manager(second)
        self.post('manager_change', self.groups()['manager_change']['rows'], {first: 'all_new', second: 'keep'})
        self.assertEqual((self.manager_of_part(first, 'review'), self.manager_of_part(first, 'outlook')), (new_first, new_first))
        self.assertEqual((self.manager_of_part(second, 'review'), self.manager_of_part(second, 'outlook')), (old_second, old_second))
        self.assertEqual((self.change(first)['followup_status'], self.change(second)['followup_status']), ('done', 'done'))
        self.assertEqual(self.decisions(self.change(second)['id'], 'followup_manager')[0]['changes'], [])

    def test_inactive_previous_manager_moves_both_parts(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        new = self.change_manager(pn)
        self.deactivate(old)
        self.post('manager_change', self.groups()['manager_change']['rows'])
        self.assertEqual((self.manager_of_part(pn, 'review'), self.manager_of_part(pn, 'outlook')), (new, new))

    def test_locked_part_is_not_moved_and_the_row_stays_open_with_the_reason(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        self.package(old, self.case_of(pn), 'outlook', 'draft_created')
        self.change_manager(pn)
        response = self.post('manager_change', self.groups()['manager_change']['rows'], {pn: 'all_new'})
        self.assertIn('0 Entscheide übernommen, 1 gesperrt und noch offen.', response.text)
        # The review was free and moved; the outlook with the open Outlook draft stays.
        self.assertEqual(self.manager_of_part(pn, 'outlook'), old)
        self.assertNotEqual(self.manager_of_part(pn, 'review'), old)
        row = self.change(pn)
        self.assertEqual(row['followup_status'], 'open')
        blocked = self.decisions(row['id'], 'followup_blocked')[0]
        self.assertEqual(list(blocked['blocked'].values()), [['outlook_open']])
        shown = self.row_of('manager_change', pn)
        self.assertEqual(shown['parts'][1]['blocked'], ['Outlook-Vorgang offen.'])
        self.assertIn('Outlook-Vorgang offen.', self.client.get('/stammdaten/abgleich').text)

    def test_changed_basis_is_stale(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        self.change_manager(pn)
        shown = self.groups()['manager_change']['rows']
        self.deactivate(old)  # the suggestion changes: the review would move too
        response = self.post('manager_change', shown)
        self.assertIn('0 Entscheide übernommen, 1 inzwischen geändert und noch offen.', response.text)
        self.assertEqual(self.manager_of_part(pn, 'outlook'), old)
        self.assertEqual(self.change(pn)['followup_status'], 'open')

    def test_manager_change_without_suggestion_is_closed_in_its_group_and_moves_nothing(self):
        self.with_cycle()
        pn, waiting = EMPLOYEES[0], EMPLOYEES[1]
        new = self.new_manager_for(pn)
        rows = changed(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new}),
                       waiting, **{'Dir. Vorgesetzter (PN)': self.new_manager_for(waiting)})
        rows += [sap_row(pn, new, **{'Ans.': '2'}), sap_row(waiting, self.new_manager_for(waiting), **{'Ans.': '2'})]
        self.upload(rows)
        shown = self.groups()['manager_change']['rows']
        self.assertEqual({r['person_number']: r['choices'] for r in shown}, {pn: ('wait', 'seen'), waiting: ('wait', 'seen')})
        managers = {kind: part['manager_pn'] for kind, part in self.parts_of(pn).items()}
        # A suggestion that the row does not offer is stale, not carried out.
        response = self.post('manager_change', [r for r in shown if r['person_number'] == pn], {pn: 'all_new'})
        self.assertIn('0 Entscheide übernommen, 1 inzwischen geändert und noch offen.', response.text)
        self.assertEqual(self.change(pn)['followup_status'], 'open')
        response = self.post('manager_change', shown, {pn: 'seen'})
        self.assertIn('1 Entscheid übernommen.', response.text)
        row = self.change(pn)
        self.assertEqual(row['followup_status'], 'done')
        self.assertEqual(self.decisions(row['id'], 'followup_seen')[0]['decision'], 'seen')
        self.assertEqual({kind: part['manager_pn'] for kind, part in self.parts_of(pn).items()}, managers)
        self.assertEqual(self.change(waiting)['followup_status'], 'open')
        # A part changed since the page was shown makes the closing stale.
        shown = self.groups()['manager_change']['rows']
        current = parts.resolve(self.db, self.case_of(waiting), 'outlook')
        with self.db:
            parts.write_assignment(self.db, self.case_of(waiting), kind='outlook', manager_pn=self.new_manager_for(waiting),
                                   form_org_source=current['form_org_source'], period_start=current['period_start'],
                                   period_end=current['period_end'], expected_revision=current['responsibility_revision'],
                                   reason='Test: von Hand geändert')
        response = self.post('manager_change', shown, {waiting: 'seen'})
        self.assertIn('1 inzwischen geändert und noch offen', response.text)
        self.assertEqual(self.change(waiting)['followup_status'], 'open')

    def test_sent_outlook_moved_to_the_new_manager_is_offered_to_them_again(self):
        """The dispatch to the earlier manager does not cover the part for the new one (``part_delivery``)."""
        self.with_cycle()
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        case_id = self.case_of(pn)
        self.package(old, case_id, 'outlook', 'sent_confirmed')
        new = self.change_manager(pn)
        self.post('manager_change', self.groups()['manager_change']['rows'])
        self.assertEqual(self.manager_of_part(pn, 'outlook'), new)
        item = next(p for p in dispatch_stages.inventory(self.db, self.cycle_id)
                    if p['case_id'] == case_id and p['kind'] == 'outlook')
        self.assertEqual((item['manager_pn'], item['covered']), (new, None))
        review = next(p for p in dispatch_stages.inventory(self.db, self.cycle_id)
                      if p['case_id'] == case_id and p['kind'] == 'review')
        self.assertEqual(review['manager_pn'], old)

    # other changes and earlier follow-ups

    def test_other_changes_seen_closes_the_followup(self):
        self.with_cycle()
        pn = EMPLOYEES[6]
        self.upload(changed(stock_rows(), pn, Austritt='2099-12-31'))
        before = self.part_state(self.case_of(pn))
        self.post('other_changes', self.groups()['other_changes']['rows'])
        self.assertEqual(self.change(pn)['followup_status'], 'done')
        self.assertEqual(self.part_state(self.case_of(pn)), before)
        self.assertEqual(self.decisions(self.change(pn)['id'], 'followup_seen')[0]['decision'], 'seen')

    def test_earlier_followups_are_archived_with_one_button(self):
        self.with_cycle()
        with self.db:
            self.db.execute("UPDATE hr_sap_changes SET followup_status='open' WHERE person_number IN (?,?)",
                            (EMPLOYEES[0], EMPLOYEES[1]))
        group = self.groups()['earlier']
        form = [('csrf_token', self.csrf)] + [('row', f"{r['change_id']}:{r['revision']}") for r in group['all']]
        response = self.client.post(URL + 'earlier', data=MultiDict(form), follow_redirects=True)
        self.assertIn('2 Entscheide übernommen.', response.text)
        self.assertNotIn('earlier', self.groups())
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM hr_sap_decisions WHERE action='followup_archived'"), 2)

    # routes

    def test_routes_are_protected_like_their_neighbours(self):
        self.with_cycle()
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] != EMPLOYEES[3]])
        row = self.groups()['missing']['rows'][0]
        form = {'row': f"{row['change_id']}:{row['revision']}", f"choice_{row['change_id']}": 'stay'}
        self.assertEqual(self.client.post(URL + 'missing', data=form).status_code, 400)
        self.assertEqual(self.client.post(URL + 'missing', data={**form, 'csrf_token': self.csrf, 'row': 'x'}).status_code, 400)
        response = self.client.post(URL + 'unbekannt', data={**form, 'csrf_token': self.csrf}, follow_redirects=True)
        self.assertIn('Unbekannte Gruppe.', response.text)
        response = self.client.post(URL + 'missing', data={**form, 'csrf_token': self.csrf, f"choice_{row['change_id']}": 'left_all'},
                                    follow_redirects=True)
        self.assertIn('Unbekannter Entscheid.', response.text)
        self.app.config['AUTH_DISABLED'] = False
        response = self.client.post(URL + 'missing', data={**form, 'csrf_token': self.csrf})
        self.assertIn('/auth/login', response.headers['Location'])
        self.app.config['AUTH_DISABLED'] = True
        self.app.config['HR_GOAL_WORKFLOW'] = False
        self.assertEqual(self.client.post(URL + 'missing', data={**form, 'csrf_token': self.csrf}).status_code, 404)
        self.app.config['HR_GOAL_WORKFLOW'] = True
        self.assertEqual(self.change(EMPLOYEES[3])['data_status'], 'pending')

    def test_failed_backup_decides_nothing(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] != pn])
        with patch('webapp.sap_routes.backup_before_takeover', side_effect=OSError('Test: kein Speicherplatz')):
            response = self.post('missing', self.groups()['missing']['rows'])
        self.assertIn('Die Sicherung vor den Entscheiden ist fehlgeschlagen', response.text)
        self.assertEqual((self.employee(pn)['active'], self.change(pn)['data_status']), (1, 'pending'))


class AutoExitTest(SapGroupsFixture, unittest.TestCase):
    """A missing person with a past exit date and no open part is marked as left by the upload."""

    def leave(self, pn, exit_date):
        """Close the person's parts and give the stock an exit date."""
        self.close_parts(pn)
        self.upload(changed(stock_rows(), pn, Austritt=exit_date))
        self.assertEqual((self.employee(pn)['exit_date'], self.employee(pn)['active']), (exit_date, 1))
        return [row for row in changed(stock_rows(), pn, Austritt=exit_date) if row['ID_NO_ZERO'] != pn]

    def test_past_exit_without_open_parts_is_marked_even_if_nothing_else_changes(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        rows = self.leave(pn, '2026-06-30')
        backups = len(list((self.root / 'backup').glob('*.zip')))
        response = self.upload(rows)
        result = self.result()
        self.assertEqual((result['outcome'], result['exited'], result['held']), ('applied', 1, {}))
        self.assertEqual(len(list((self.root / 'backup').glob('*.zip'))), backups + 1)
        self.assertEqual((self.employee(pn)['active'], self.employee(pn)['exit_date']), (0, '2026-06-30'))
        row = self.change(pn)
        self.assertEqual((row['data_status'], row['followup_status']), ('applied', 'none'))
        decision = self.db.execute("SELECT * FROM hr_sap_decisions WHERE change_id=? AND action='auto_deactivate'", (row['id'],)).fetchone()
        details = json.loads(decision['details_json'])
        self.assertEqual((details['reasons'], details['exit_date_inferred'], details['after']['active']), (['exited'], False, 0))
        self.assertIn('1 ausgetretene Person vermerkt.', response.text)
        self.assertNotIn('missing', self.groups())

    def test_future_or_no_exit_date_or_open_parts_stay_held(self):
        self.with_cycle()
        future, open_parts, without = EMPLOYEES[3], EMPLOYEES[4], EMPLOYEES[5]
        self.close_parts(future)
        rows = changed(stock_rows(), future, Austritt='2099-12-31')
        rows = changed(rows, open_parts, Austritt='2026-06-30')
        self.upload(rows)
        self.close_parts(without)
        self.upload([row for row in rows if row['ID_NO_ZERO'] not in (future, open_parts, without)])
        self.assertEqual(self.result()['held'], {'missing': 3})
        self.assertEqual(self.result().get('exited'), 0)
        for pn in (future, open_parts, without):
            self.assertEqual(self.employee(pn)['active'], 1)
            self.assertEqual(self.change(pn)['data_status'], 'pending')

    def test_file_stop_writes_nothing_until_confirmed(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        rows = self.leave(pn, '2026-06-30')
        gone = set(EMPLOYEES[10:15])
        self.upload([row for row in rows if row['ID_NO_ZERO'] not in gone])
        self.assertEqual((self.result()['outcome'], self.result()['exited']), ('stopped', 0))
        self.assertEqual(self.employee(pn)['active'], 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM hr_sap_decisions WHERE action='auto_deactivate'"), 0)
        self.client.post(f"/stammdaten/abgleich/{self.latest_batch()['id']}/bestaetigen", data={'csrf_token': self.csrf})
        self.assertEqual((self.result()['outcome'], self.result()['exited']), ('applied', 1))
        self.assertEqual(self.employee(pn)['active'], 0)
        for other in gone:
            self.assertEqual(self.employee(other)['active'], 1)


if __name__ == '__main__':
    unittest.main()
