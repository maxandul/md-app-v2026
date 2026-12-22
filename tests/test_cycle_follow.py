"""A cycle from which nothing was dispatched follows the new SAP stock by itself.

Only synthetic people and person numbers; nothing resembles real data.
"""
import json
import time
import unittest
from unittest.mock import patch

from webapp.db import connect_database, init_db
from webapp.migrations import migrate
from webapp.services import cycle_follow, cycles, deadlines, dialog_events, part_responsibilities as parts
from webapp.services import sap_overview, sap_staging as sap
from tests.test_sap_overview import SapGroupsFixture
from tests.test_sap_rules import EMPLOYEES, MANAGERS, changed, sap_row, stock_rows, workbook

TABLES = ('dialog_cases', 'dialog_events', 'document_obligations', 'hr_part_responsibilities')


class FollowFixture(SapGroupsFixture):
    def active_cases(self, pn, cycle_id=None):
        return [dict(r) for r in self.db.execute('SELECT * FROM dialog_cases WHERE employee_pn=? AND active=1 AND cycle_id=?',
                                                 (pn, cycle_id or self.cycle_id))]

    def rows_of(self, pn):
        """Every stored row of the person's cases, events, parts and responsibilities, updated_at included."""
        cases = [r['case_id'] for r in self.db.execute('SELECT case_id FROM dialog_cases WHERE employee_pn=?', (pn,))]
        marks = ','.join('?' for _ in cases)
        return {
            'dialog_cases': [tuple(r) for r in self.db.execute(f'SELECT * FROM dialog_cases WHERE case_id IN ({marks}) ORDER BY id', cases)],
            'dialog_events': [tuple(r) for r in self.db.execute(f'SELECT * FROM dialog_events WHERE legacy_case_id IN ({marks}) ORDER BY id', cases)],
            'document_obligations': [tuple(r) for r in self.db.execute(f'''SELECT o.* FROM document_obligations o JOIN dialog_events e
                ON e.id=o.dialog_event_id WHERE e.legacy_case_id IN ({marks}) ORDER BY o.id''', cases)],
            # Without the basis the takeover freezes for every case (``sap_staging.preserve_parts``), as before.
            'hr_part_responsibilities': [tuple(r) for r in self.db.execute(f'''SELECT r.* FROM hr_part_responsibilities r
                JOIN hr_resolved_obligations o ON o.id=r.obligation_id WHERE o.case_id IN ({marks}) AND r.origin<>'preserved'
                ORDER BY r.obligation_id''', cases)],
            'parts': [part for case_id in cases for part in self.part_state(case_id)],
        }

    def everything(self):
        return {table: [tuple(r) for r in self.db.execute(f'SELECT * FROM {table} ORDER BY 1')] for table in TABLES}

    def open_parts(self, pn, cycle_id=None):
        """kind -> (manager, status) of the person's open required parts in the cycle."""
        return {r['document_kind']: (r['manager_pn'], r['status']) for r in self.db.execute(
            'SELECT * FROM hr_resolved_obligations o WHERE o.employee_pn=? AND o.cycle_id=? AND ' + sap.OPEN_PART,
            (pn, cycle_id or self.cycle_id))}

    def page(self):
        return self.client.get('/stammdaten/abgleich').text


class CycleFollowTest(FollowFixture, unittest.TestCase):
    # manager change

    def test_manager_change_without_dispatch_follows_without_a_decision(self):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[0]
        old_case = self.case_of(pn)
        new = self.change_manager(pn)
        row = self.change(pn)
        self.assertEqual((row['data_status'], row['followup_status']), ('applied', 'none'))
        self.assertEqual(self.result()['followups'], 0)
        self.assertNotIn('manager_change', self.groups())
        cases = self.active_cases(pn)
        self.assertEqual([(c['manager_pn'], c['suggested_scope'], c['case_id']) for c in cases], [(new, 'full', f'2025-{new}-{pn}')])
        self.assertEqual(self.open_parts(pn), {'review': (new, 'open'), 'outlook': (new, 'open')})
        old = self.db.execute('SELECT active FROM dialog_cases WHERE case_id=?', (old_case,)).fetchone()
        self.assertEqual(old['active'], 0)
        self.assertEqual(self.scalar('SELECT status FROM dialog_events WHERE legacy_case_id=?', (old_case,)), 'cancelled')
        self.assertEqual(self.result()['follow'], [{'cycle_id': self.cycle_id, 'label': '2025/2026', 'manager': 1, 'added': 0,
                                                     'dropped': 0, 'updated': 0}])
        self.assertIn('Durchlauf 2025/2026 angepasst: 1 mit neuer Führungskraft.', self.page())
        # The adjustment stays traceable per case and per cycle.
        audits = {(r['object_id'], json.loads(r['details_json'])['change']) for r in self.db.execute(
            "SELECT * FROM audit_log WHERE action='cycle_follow'")}
        self.assertEqual(audits, {(old_case, 'dropped'), (cases[0]['case_id'], 'added')})
        cycle = json.loads(self.scalar("SELECT details_json FROM audit_log WHERE action='cycle_followed' AND object_id=?",
                                       (str(self.cycle_id),)))
        self.assertEqual((cycle['manager'], cycle['import_id']), (1, self.result()['import_id']))

    def test_manager_change_in_a_cycle_with_dispatch_waits_for_a_decision(self):
        self.with_cycle()  # one part of the cycle is sent
        pn = EMPLOYEES[0]
        before = self.rows_of(pn)
        self.change_manager(pn)
        self.assertEqual(self.change(pn)['followup_status'], 'open')
        self.assertIn('manager_change', self.groups())
        self.assertEqual(self.rows_of(pn), before)
        self.assertEqual(self.result()['follow'], [])
        self.assertNotIn('angepasst:', self.page())

    def test_outlook_draft_counts_as_dispatch_but_a_prepared_or_cancelled_package_does_not(self):
        self.with_cycle(sent=False)
        self.dispatch(self.cycle_id, 'cancelled')
        package = self.dispatch(self.cycle_id, 'processing')
        with self.db:  # only prepared: the package has no Outlook step
            self.db.execute('DELETE FROM word_mail_deliveries WHERE package_id=?', (package,))
        self.assertEqual([c['id'] for c in cycle_follow.following_cycles(self.db)], [self.cycle_id])
        self.dispatch(self.cycle_id, 'draft_created')
        self.assertEqual(cycle_follow.following_cycles(self.db), [])

    def test_individual_output_in_outlook_stops_the_cycle_from_following(self):
        self.with_cycle(sent=False)
        with self.db:
            self.db.execute('''INSERT INTO word_person_corrections(case_id,stored_path,manifest_json,recipient_email,status,
                created_at,updated_at) VALUES (?,?,?,?,?,?,?)''', (self.case_of(EMPLOYEES[9]), 'x.zip', '{"documents":[]}',
                'a@example.invalid', 'sent_confirmed', '2026-11-01', '2026-11-01'))
        self.assertEqual(cycle_follow.following_cycles(self.db), [])

    # touched conversations stay as they are and wait for the decision

    def assert_touched_case_stays(self, touch):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[0]
        touch(pn, self.case_of(pn))
        before = self.rows_of(pn)
        self.change_manager(pn)
        self.assertEqual(self.rows_of(pn), before)
        self.assertEqual(self.change(pn)['followup_status'], 'open')
        self.assertIn(pn, [r['person_number'] for r in self.groups()['manager_change']['rows']])
        self.assertEqual(self.result()['follow'], [])

    def test_hand_assignment_keeps_the_case(self):
        self.assert_touched_case_stays(lambda pn, case_id: parts.assign(
            self.db, case_id, kind='review', manager_pn=self.employee_manager(pn), form_org_source='employee',
            period_start='2025-01-01', period_end='2025-12-31', expected_revision=0, reason='Test: von Hand bestätigt'))

    def test_waiver_keeps_the_case(self):
        def waive(pn, case_id):
            with self.db:
                self.db.execute('''INSERT INTO hr_part_requirements(obligation_id,mode,revision,reason,effective_date,updated_at)
                    VALUES (?,'waived',1,'Test: Verzicht','2025-12-01','2026-11-01')''', (self.parts_of(pn)['review']['id'],))
        self.assert_touched_case_stays(waive)

    def test_manual_event_keeps_the_employment(self):
        self.assert_touched_case_stays(lambda pn, case_id: dialog_events.create_manual_event(
            self.db, employee_pn=pn, assignment_number='1', manager_pn=self.employee_manager(pn), event_type='interim',
            required_scope='review_only', review_year=2025, period_start='2025-03-01', period_end='2025-08-31',
            reason='Test: unterjähriges Gespräch', cycle_id=self.cycle_id))

    def test_return_keeps_the_case(self):
        def received(pn, case_id):
            with self.db:
                self.db.execute("UPDATE document_obligations SET status='received' WHERE id=?", (self.parts_of(pn)['outlook']['id'],))
        self.assert_touched_case_stays(received)

    def test_individual_deadline_keeps_the_case_but_a_deadline_for_the_cycle_does_not(self):
        self.assert_touched_case_stays(lambda pn, case_id: deadlines.extend_deadlines(
            self.db, cycle_id=self.cycle_id, scope='case', case_id=case_id, document_kind='review',
            new_due_date='2026-03-31', reason='Test: individuelle Frist'))
        other = EMPLOYEES[1]
        deadlines.extend_deadlines(self.db, cycle_id=self.cycle_id, scope='cycle', document_kind='outlook',
                                   new_due_date='2026-04-30', reason='Test: Frist für alle')
        new = self.change_manager(other)
        self.assertEqual(self.change(other)['followup_status'], 'none')
        self.assertEqual([c['manager_pn'] for c in self.active_cases(other)], [new])

    def test_explicit_followup_decision_keeps_the_cases_of_the_person(self):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[0]
        with self.db:  # an earlier decision «alles bei der bisherigen Führungskraft lassen»
            change = self.change(pn)
            self.db.execute('''INSERT INTO hr_sap_decisions(change_id,action,reason,details_json,created_at)
                VALUES (?,'followup_manager','Test','{}','2099-01-01T00:00:00+00:00')''', (change['id'],))
        before = self.rows_of(pn)
        self.change_manager(pn)
        self.assertEqual(self.rows_of(pn), before)
        self.assertEqual(self.change(pn)['followup_status'], 'open')

    # new people, exits, dates

    def test_new_person_gets_a_conversation_with_the_suggested_scope(self):
        self.with_cycle(sent=False)
        new_pn = '719001'
        self.upload(stock_rows() + [sap_row(new_pn, MANAGERS[1], **{'Eintritt': '2025-09-01', 'Ende Probezeit': '2025-11-30'})])
        cases = self.active_cases(new_pn)
        self.assertEqual([(c['manager_pn'], c['suggested_scope']) for c in cases], [(MANAGERS[1], 'outlook_only')])
        self.assertEqual(self.open_parts(new_pn), {'outlook': (MANAGERS[1], 'open')})
        event = self.db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?', (cases[0]['case_id'],)).fetchone()
        self.assertEqual((event['source'], event['status'], event['period_start'], event['period_end'], event['sap_leading']),
                         ('rule', 'open', '2025-09-01', '2025-12-31', 0))
        self.assertEqual(self.result()['follow'][0]['added'], 1)
        self.assertIn('Durchlauf 2025/2026 angepasst: 1 neu.', self.page())

    def test_missing_person_with_past_exit_is_marked_as_left_and_the_conversation_drops(self):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[3]
        rows = changed(stock_rows(), pn, Austritt='2026-06-30')
        self.upload(rows)
        self.assertEqual(self.change(pn)['followup_status'], 'none')  # the open parts follow by themselves
        self.assertEqual(self.result()['follow'], [])  # nothing planned changed
        case_id = self.case_of(pn)
        self.upload([row for row in rows if row['ID_NO_ZERO'] != pn])
        result = self.result()
        self.assertEqual((result['exited'], result['held'], result['followups']), (1, {}, 0))
        self.assertEqual(self.employee(pn)['active'], 0)
        self.assertEqual(self.active_cases(pn), [])
        self.assertEqual(self.scalar('SELECT status FROM dialog_events WHERE legacy_case_id=?', (case_id,)), 'cancelled')
        self.assertEqual(self.open_parts(pn), {})
        self.assertEqual(result['follow'][0]['dropped'], 1)
        groups = self.groups()
        self.assertFalse({'missing', 'other_changes', 'manager_change'} & set(groups))
        self.assertIn('1 entfallen.', self.page())

    def test_missing_person_marked_as_left_by_hand_drops_the_conversation(self):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[3]
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] != pn])
        self.assertIn('missing', self.groups())
        response = self.client.post('/stammdaten/abgleich/entscheide/missing', follow_redirects=True, data={
            'csrf_token': self.csrf, 'row': f"{self.change(pn)['id']}:{self.change(pn)['revision']}",
            f"choice_{self.change(pn)['id']}": 'left'})
        self.assertIn('1 Entscheid übernommen. 1 Person als ausgetreten vermerkt. Durchlauf 2025/2026 angepasst: 1 entfallen.',
                      response.text)
        self.assertEqual(self.change(pn)['followup_status'], 'none')
        self.assertEqual(self.active_cases(pn), [])

    def test_exit_in_the_window_reduces_the_scope_without_a_decision(self):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[6]
        case_id = self.case_of(pn)
        self.upload(changed(stock_rows(), pn, Austritt='2026-01-15'))
        self.assertEqual(self.change(pn)['followup_status'], 'none')
        case = self.active_cases(pn)[0]
        self.assertEqual((case['case_id'], case['suggested_scope']), (case_id, 'review_only'))
        self.assertEqual(self.open_parts(pn), {'review': (self.employee_manager(pn), 'open')})
        self.assertEqual(self.scalar('SELECT required_scope FROM dialog_events WHERE legacy_case_id=?', (case_id,)), 'review_only')
        self.assertEqual(self.result()['follow'][0]['updated'], 1)
        self.assertIn('1 mit geänderten Angaben.', self.page())

    def test_cosmetic_change_releases_the_frozen_basis_but_names_nothing(self):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[0]
        self.upload(changed(stock_rows(), pn, **{'OE Bez.': 'Neue OE'}))
        self.assertEqual({p['form_org_unit'] for p in self.part_state(self.case_of(pn))}, {'Neue OE'})
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM hr_part_responsibilities WHERE origin='preserved'"), 0)
        self.assertEqual(self.result()['follow'], [])
        self.assertNotIn('angepasst:', self.page())

    # managers

    def test_leaving_manager_whose_team_is_reassigned_needs_no_followup(self):
        self.with_cycle(sent=False)
        leaving, successor = MANAGERS[1], MANAGERS[2]
        team = [pn for pn in EMPLOYEES if self.employee_manager(pn) == leaving]
        rows = changed(stock_rows(), leaving, Austritt='2026-03-31')
        for pn in team:
            rows = changed(rows, pn, **{'Dir. Vorgesetzter (PN)': successor})
        self.upload(rows)
        self.assertEqual(self.change(leaving)['followup_status'], 'none')
        self.assertEqual(self.result()['followups'], 0)
        for pn in team:
            self.assertEqual(self.open_parts(pn), {'review': (successor, 'open'), 'outlook': (successor, 'open')})
        self.assertEqual(self.scalar('''SELECT COUNT(*) FROM hr_resolved_obligations o WHERE o.manager_pn=? AND '''
                                     + sap.OPEN_PART, (leaving,)), 0)
        self.assertEqual(self.result()['follow'][0]['manager'], len(team))
        self.assertEqual(overview_decisions(self), 0)

    def test_leaving_manager_with_a_touched_team_case_still_opens_the_followup(self):
        self.with_cycle(sent=False)
        leaving = MANAGERS[1]
        member = next(pn for pn in EMPLOYEES if self.employee_manager(pn) == leaving)
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='received' WHERE id=?", (self.parts_of(member)['outlook']['id'],))
        self.upload(changed(stock_rows(), leaving, Austritt='2026-03-31'))
        self.assertEqual(self.change(leaving)['followup_status'], 'open')
        details = json.loads(self.scalar("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='auto_apply'",
                                         (self.change(leaving)['id'],)))
        self.assertEqual(details['reasons'], ['manager_leaves'])

    # several cycles, closed cycles, idempotence

    def test_two_cycles_only_the_one_without_dispatch_follows(self):
        self.with_cycle()  # 2025/2026 with a dispatch
        later = cycles.create_cycle(self.db, review_year=2026, sap_import_id=self.result()['import_id'])
        pn = EMPLOYEES[0]
        old = self.employee_manager(pn)
        before = [r for r in self.rows_of(pn)['dialog_cases'] if r[2] == self.cycle_id]
        new = self.change_manager(pn)
        self.assertEqual([r for r in self.rows_of(pn)['dialog_cases'] if r[2] == self.cycle_id], before)
        self.assertEqual(self.open_parts(pn), {'review': (old, 'open'), 'outlook': (old, 'open')})
        self.assertEqual(self.open_parts(pn, later), {'review': (new, 'open'), 'outlook': (new, 'open')})
        self.assertEqual(self.change(pn)['followup_status'], 'open')  # for the parts of the cycle with dispatch
        self.assertEqual([(f['cycle_id'], f['label'], f['manager']) for f in self.result()['follow']], [(later, '2026/2027', 1)])
        page = self.page()
        self.assertIn('Durchlauf 2026/2027 angepasst: 1 mit neuer Führungskraft.', page)
        self.assertNotIn('Durchlauf 2025/2026 angepasst', page)

    def test_closed_cycle_does_not_follow(self):
        self.with_cycle(sent=False)
        with self.db:
            self.db.execute("UPDATE cycles SET status='abgeschlossen' WHERE id=?", (self.cycle_id,))
        pn = EMPLOYEES[0]
        before = self.rows_of(pn)
        self.change_manager(pn)
        self.assertEqual(self.rows_of(pn), before)
        self.assertEqual(self.result()['follow'], [])

    def test_following_twice_changes_nothing(self):
        self.with_cycle(sent=False)
        rows = changed(stock_rows(), EMPLOYEES[0], **{'Dir. Vorgesetzter (PN)': self.new_manager_for(EMPLOYEES[0])})
        rows = changed(rows, EMPLOYEES[6], Austritt='2026-01-15')
        self.upload(rows + [sap_row('719001', MANAGERS[1])])
        state = self.everything()
        audits = self.scalar('SELECT COUNT(*) FROM audit_log')
        with self.db:
            self.assertEqual(cycle_follow.follow(self.db), [])
        self.assertEqual(self.everything(), state)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM audit_log'), audits)
        # A manager change back takes the earlier case of this cycle up again.
        old_case = self.scalar("SELECT case_id FROM dialog_cases WHERE employee_pn=? AND active=0", (EMPLOYEES[0],))
        self.upload(stock_rows() + [sap_row('719001', MANAGERS[1])])
        cases = self.active_cases(EMPLOYEES[0])
        self.assertEqual([c['case_id'] for c in cases], [old_case])
        self.assertEqual(self.open_parts(EMPLOYEES[0]), {'review': (self.employee_manager(EMPLOYEES[0]), 'open'),
                                                         'outlook': (self.employee_manager(EMPLOYEES[0]), 'open')})
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM dialog_cases WHERE employee_pn=?', (EMPLOYEES[0],)), 2)

    def test_untouched_cases_keep_their_rows_when_nothing_planned_changes(self):
        self.with_cycle(sent=False)
        state = self.everything()
        self.upload(changed(stock_rows(), EMPLOYEES[0], **{'Plans. Bez.': 'Neue Funktion'}))
        self.assertEqual(self.everything(), state)

    def test_sap_leading_stays_unique_per_employment(self):
        self.with_cycle(sent=False)
        pn = EMPLOYEES[0]
        self.change_manager(pn)
        self.upload(changed(stock_rows(), EMPLOYEES[20], **{'Plans. Bez.': 'Neue Funktion'}))  # back again
        leading = self.db.execute('''SELECT de.employment_id,de.review_year,COUNT(*) FROM dialog_events de
            WHERE de.sap_leading=1 GROUP BY de.employment_id,de.review_year HAVING COUNT(*)>1''').fetchall()
        self.assertEqual(leading, [])
        case_id = self.case_of(pn)
        self.assertEqual(self.scalar('SELECT sap_leading FROM dialog_events WHERE legacy_case_id=? AND status<>?',
                                     (case_id, 'cancelled')), 1)

    def test_leading_review_chosen_by_hand_stays_when_the_employment_is_settled(self):
        """Two reviews of one employment (older stock: the staging holds two managers back as a conflict):
        none leads by itself, the one HR chose keeps leading."""
        self.with_cycle(sent=False)
        pn = EMPLOYEES[0]
        first = self.db.execute('SELECT * FROM dialog_cases WHERE employee_pn=?', (pn,)).fetchone()
        other = self.new_manager_for(pn)
        with self.db:
            self.db.execute('''INSERT INTO dialog_cases(case_id,cycle_id,employee_pn,employment_assignment,manager_pn,
                suggested_scope,suggestion_reason,status,data_json,active,updated_at) VALUES (?,?,?,?,?,'full','','offen','',1,?)''',
                (f'2025-{other}-{pn}', self.cycle_id, pn, first['employment_assignment'], other, first['updated_at']))
        dialog_events.sync_cycle_events(self.db, self.cycle_id)
        events = [r['id'] for r in self.db.execute('''SELECT de.id FROM dialog_events de JOIN dialog_cases dc
            ON dc.case_id=de.legacy_case_id WHERE dc.employee_pn=? AND dc.active=1 ORDER BY de.id''', (pn,))]
        self.assertEqual(len(events), 2)
        dialog_events.set_leading_sap_event(self.db, events[1])
        self.db.commit()
        cycle = self.db.execute('SELECT * FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()
        with self.db:
            cycle_follow.settle_leading(self.db, cycle, (pn, first['employment_assignment'] or '1'))
        leading = [r['id'] for r in self.db.execute('''SELECT de.id FROM dialog_events de JOIN dialog_cases dc
            ON dc.case_id=de.legacy_case_id WHERE dc.employee_pn=? AND de.sap_leading=1''', (pn,))]
        self.assertEqual(leading, [events[1]])

    def test_like_newly_opened(self):
        """After following, the cycle plans the same conversations and parts as one opened on the new stock."""
        self.with_cycle(sent=False)
        rows = changed(stock_rows(), EMPLOYEES[0], **{'Dir. Vorgesetzter (PN)': self.new_manager_for(EMPLOYEES[0])})
        rows = changed(rows, EMPLOYEES[6], Austritt='2026-01-15')
        rows = changed(rows, EMPLOYEES[7], **{'OE Bez.': 'Neue OE'})
        rows = changed(rows, EMPLOYEES[8], **{'Ende Probezeit': '2025-09-30', 'Eintritt': '2025-04-01'})
        rows = changed(rows, MANAGERS[3], Austritt='2026-01-31')
        rows = [row for row in rows if row['ID_NO_ZERO'] != EMPLOYEES[9]] + [sap_row('719001', MANAGERS[1]),
                                                                            sap_row('719002', MANAGERS[2], **{'Ans.': '2'})]
        self.upload(rows)
        self.assertEqual(self.result()['held'], {'missing': 1})  # no exit date: waits for the decision
        self.client.post('/stammdaten/abgleich/entscheide/missing', data={
            'csrf_token': self.csrf, 'row': f"{self.change(EMPLOYEES[9])['id']}:{self.change(EMPLOYEES[9])['revision']}",
            f"choice_{self.change(EMPLOYEES[9])['id']}": 'left'})
        followed = planned_state(self.db, self.cycle_id)
        fresh = fresh_state(self.root / 'fresh', rows)
        self.assertEqual(followed, fresh)
        self.assertEqual(overview_decisions(self), 0)


class SettledFollowupTest(FollowFixture, unittest.TestCase):
    """Open follow-ups that the following made moot close by themselves."""

    def earlier_followup(self, pn):
        """A follow-up opened while the cycle had a dispatch; then the dispatch is gone (as before the following existed)."""
        new = self.change_manager(pn)
        self.assertEqual(self.change(pn)['followup_status'], 'open')
        batch = self.latest_batch()
        with self.db:
            self.db.execute('DELETE FROM word_mail_deliveries')
            self.db.execute('DELETE FROM word_dispatch_packages')
        return new, batch

    def test_earlier_followup_closes_with_the_next_upload(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        new, batch = self.earlier_followup(pn)
        self.assertEqual(sap_overview.counts(self.db)['groups']['manager_change'], 1)
        rows = changed(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new}), EMPLOYEES[20], **{'OE Bez.': 'Neue OE'})
        self.upload(rows)
        row = self.change(pn, batch)
        self.assertEqual(row['followup_status'], 'done')
        details = json.loads(self.scalar("SELECT details_json FROM hr_sap_decisions WHERE change_id=? AND action='auto_follow'",
                                         (row['id'],)))
        self.assertEqual(details['cycle_ids'], [self.cycle_id])
        self.assertEqual(self.open_parts(pn), {'review': (new, 'open'), 'outlook': (new, 'open')})
        self.assertEqual(self.result()['settled'], 1)
        self.assertNotIn('manager_change', self.groups())
        self.assertEqual(sap_overview.counts(self.db)['decisions'], 0)
        self.assertIn('1 früherer Entscheid hat sich damit erledigt.', self.page())
        # Idempotent, and the closing decision does not freeze the person (it is no ``followup*`` action).
        with self.db:
            self.assertEqual(sap.follow_cycles(self.db), ([], 0))
        self.assertNotIn(pn, {r[0] for r in self.db.execute(cycle_follow.DECIDED_PEOPLE, ('2000-01-01',))})

    def test_followup_with_a_touched_case_stays_open(self):
        self.with_cycle()
        pn = EMPLOYEES[0]
        new, batch = self.earlier_followup(pn)
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='received' WHERE id=?", (self.parts_of(pn)['outlook']['id'],))
        self.upload(changed(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new}), EMPLOYEES[20], **{'OE Bez.': 'Neue OE'}))
        self.assertEqual(self.change(pn, batch)['followup_status'], 'open')
        self.assertEqual(self.result()['settled'], 0)
        self.assertIn('manager_change', self.groups())

    def test_followup_with_a_part_in_a_cycle_with_dispatch_stays_open(self):
        self.with_cycle()  # 2025/2026 with a dispatch
        later = cycles.create_cycle(self.db, review_year=2026, sap_import_id=self.result()['import_id'])
        pn = EMPLOYEES[0]
        new = self.change_manager(pn)
        batch = self.latest_batch()
        self.upload(changed(changed(stock_rows(), pn, **{'Dir. Vorgesetzter (PN)': new}), EMPLOYEES[20], **{'OE Bez.': 'Neue OE'}))
        self.assertEqual(self.open_parts(pn, later), {'review': (new, 'open'), 'outlook': (new, 'open')})
        self.assertEqual(self.change(pn, batch)['followup_status'], 'open')
        self.assertEqual(self.result()['settled'], 0)

    def test_followup_without_relation_to_a_following_cycle_stays_open(self):
        self.with_cycle(sent=False)
        loner = '719500'  # no responsible manager: no conversation in any cycle
        self.upload(stock_rows() + [sap_row(loner, '799999')])
        self.assertEqual(self.active_cases(loner), [])
        with self.db:
            self.db.execute("UPDATE hr_sap_changes SET followup_status='open' WHERE person_number=?", (loner,))
        self.upload(changed(stock_rows(), EMPLOYEES[20], **{'OE Bez.': 'Neue OE'}) + [sap_row(loner, '799999')])
        first = self.db.execute("SELECT followup_status FROM hr_sap_changes WHERE person_number=? ORDER BY id LIMIT 1",
                                (loner,)).fetchone()[0]
        self.assertEqual(first, 'open')
        self.assertEqual(self.result()['settled'], 0)


class IdleTest(FollowFixture, unittest.TestCase):
    def test_same_file_right_after_opening_changes_nothing(self):
        """No write, no backup, no following: the cycle was opened on this very stock."""
        self.with_cycle(sent=False)
        state = self.everything()
        calls = []
        with patch.object(cycle_follow, 'follow', lambda *a, **k: calls.append(1) or []):
            self.upload(stock_rows())
        self.assertEqual(calls, [])
        self.assertEqual(self.result().get('follow'), [])
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'cycle_follow%'"), 0)
        self.assertEqual(self.everything(), state)
        # And had it run, it would find nothing to do either.
        with self.db:
            self.assertEqual(sap.follow_cycles(self.db), ([], 0))
        self.assertEqual(self.everything(), state)


def overview_decisions(test):
    from webapp.services import sap_overview
    return sap_overview.overview(test.db)['decisions']


def planned_state(db, cycle_id):
    """Active cases with scope, event and parts with responsibility, keyed by case id."""
    result = {}
    for case in db.execute('SELECT * FROM dialog_cases WHERE cycle_id=? AND active=1', (cycle_id,)):
        event = db.execute("SELECT * FROM dialog_events WHERE legacy_case_id=? AND status<>'cancelled'", (case['case_id'],)).fetchone()
        result[case['case_id']] = (
            case['employee_pn'], case['employment_assignment'], case['manager_pn'], case['suggested_scope'], case['suggestion_reason'],
            (event['required_scope'], event['period_start'], event['period_end'], event['status'], event['sap_leading']),
            sorted((p['document_kind'], p['manager_pn'], p['form_org_unit'], p['required'], p['status'], p['due_date'],
                    p['responsibility_revision']) for p in db.execute('SELECT * FROM hr_resolved_obligations WHERE case_id=?',
                                                                      (case['case_id'],))))
    return result


def fresh_state(root, rows):
    """A new database: the rows as first import, a cycle opened on it."""
    root.mkdir()
    db = connect_database(str(root / 'fresh.sqlite3'))
    try:
        init_db(db)
        migrate(db)
        path = root / 'fresh.xlsx'
        path.write_bytes(workbook(rows))
        result = sap.apply_clear(db, sap.stage(db, path, original_filename=path.name))
        cycle_id = cycles.create_cycle(db, review_year=2025, sap_import_id=result.import_id)
        return planned_state(db, cycle_id)
    finally:
        db.close()


class CycleFollowVolumeTest(FollowFixture, unittest.TestCase):
    """2'500 people, one cycle without dispatch, a second file with about 5 % changes."""
    PEOPLE = 2500
    LIMIT_SECONDS = 2  # following, on top of the takeover

    def test_volume(self):
        managers = [str(720000 + index) for index in range(100)]
        rows = [sap_row(pn, managers[0] if pn != managers[0] else managers[1]) for pn in managers]
        rows += [sap_row(str(730000 + index), managers[index % len(managers)]) for index in range(self.PEOPLE - len(managers))]
        path = self.root / 'volume-1.xlsx'
        path.write_bytes(workbook(rows))
        result = sap.apply_clear(self.db, sap.stage(self.db, path, original_filename=path.name))
        self.cycle_id = cycles.create_cycle(self.db, review_year=2025, sap_import_id=result.import_id)
        employees = rows[len(managers):]
        second = list(rows)
        for index in range(0, 100):  # 100 manager changes
            row = employees[index * 20]
            second[second.index(row)] = {**row, 'Dir. Vorgesetzter (PN)': managers[(managers.index(row['Dir. Vorgesetzter (PN)']) + 1) % 100]}
        for index in range(25):  # 25 exits in the window
            row = employees[index * 20 + 7]
            second[second.index(row)] = {**row, 'Austritt': '2026-01-15'}
        second += [sap_row(str(740000 + index), managers[index]) for index in range(25)]  # 25 new people
        path = self.root / 'volume-2.xlsx'
        path.write_bytes(workbook(second))
        batch = sap.stage(self.db, path, original_filename=path.name)
        timings = {'follow': 0.0, 'facts': 0.0}

        def timed(name, function):
            def wrapper(*args, **kwargs):
                started = time.perf_counter()
                try:
                    return function(*args, **kwargs)
                finally:
                    timings[name] += time.perf_counter() - started
            return wrapper

        started = time.perf_counter()
        with patch.object(cycle_follow, 'follow', timed('follow', cycle_follow.follow)), \
                patch.object(cycle_follow, 'following_case_ids', timed('facts', cycle_follow.following_case_ids)):
            result = sap.apply_clear(self.db, batch)
        total = time.perf_counter() - started
        print(f"\nCycle follow {self.PEOPLE}: takeover {total:.2f}s, of which following {timings['follow']:.2f}s "
              f"and the facts of following parts {timings['facts']:.2f}s; {result.follow}")
        self.assertEqual((result.outcome, result.followups), ('applied', 0))
        self.assertEqual([(f['manager'], f['added'], f['updated']) for f in result.follow], [(100, 25, 25)])
        self.assertLess(timings['follow'] + timings['facts'], self.LIMIT_SECONDS)


if __name__ == '__main__':
    unittest.main()
