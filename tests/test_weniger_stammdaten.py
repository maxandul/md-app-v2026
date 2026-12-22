"""Fewer steps in the master data comparison (Paket 2, points 2.2 and 2.4).

2.2: an exit is one decision; open parts stay or are waived with it, with the decision of a
part's own page. 2.4: clear new people go into the running cycle by themselves, and HR can
withdraw them while nothing happened to their conversation.

Only synthetic people and person numbers; Outlook is not used.
"""
import json
import logging
import unittest
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

from tests.test_dispatch_followup import NEW, AdditionFixture, lines, proposed_only
from tests.test_sap_rules import EMPLOYEES, MANAGERS, changed, sap_row, stock_rows
from webapp.services import cycle_additions as additions
from webapp.services import sap_actions as actions, sap_overview as overview

DECIDE = '/stammdaten/abgleich/entscheide/'


class ExitFixture(AdditionFixture):
    def post(self, group, rows, choices=None):
        """Post the rows of a group with their suggestion or the given choice per person."""
        form = [('csrf_token', self.csrf)]
        for row in rows:
            choice = (choices or {}).get(row['person_number'], row['suggestion'])
            form += [('row', f"{row['change_id']}:{row['revision']}"), (f"choice_{row['change_id']}", choice)]
        return self.client.post(DECIDE + group, data=MultiDict(form), follow_redirects=True).text

    def statuses(self, pn):
        """kind -> (status, required) of the person's parts in the cycle."""
        return {r['document_kind']: (r['status'], r['required']) for r in self.db.execute(
            'SELECT document_kind,status,required FROM hr_resolved_obligations WHERE employee_pn=? AND cycle_id=?',
            (pn, self.cycle_id))}

    def decisions(self, pn, action):
        return [json.loads(r[0]) for r in self.db.execute(
            '''SELECT d.details_json FROM hr_sap_decisions d JOIN hr_sap_changes c ON c.id=d.change_id
            WHERE c.person_number=? AND d.action=? ORDER BY d.id''', (pn, action))]

    def missing(self, *pns):
        """An upload without the people ``pns``."""
        self.upload([row for row in stock_rows() if row['ID_NO_ZERO'] not in pns])


class ExitInOneDecisionTest(ExitFixture, unittest.TestCase):
    """2.2: a missing person with open parts: one decision, three choices, no second row."""

    def test_missing_person_with_open_parts_has_three_choices_and_names_the_parts(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.missing(pn)
        row = self.row_of('missing', pn)
        self.assertEqual((row['choices'], row['suggestion']), (('left', 'left_waive', 'stay'), 'left'))
        self.assertEqual(row['parts_text'], '2 offene Unterlagen: Rückblick 2025, Ausblick 2026')
        page = self.client.get('/stammdaten/abgleich').text
        for text in ('Ausgetreten – offene Unterlagen bleiben (Vorschlag)', 'Ausgetreten – offene Unterlagen entfallen lassen',
                     'Aktiv lassen', '2 offene Unterlagen: Rückblick 2025, Ausblick 2026', '1 Entscheid übernehmen'):
            self.assertIn(text, page)

    def test_missing_person_without_open_parts_keeps_the_two_choices(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.close_parts(pn)
        self.missing(pn)
        row = self.row_of('missing', pn)
        self.assertEqual((row['choices'], row['parts']), (('left', 'stay'), []))
        self.assertIn('Als ausgetreten vermerken (Vorschlag)', self.client.get('/stammdaten/abgleich').text)

    def test_parts_received_or_asked_for_again_are_no_open_parts_of_an_exit(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        with self.db:
            self.db.execute('''UPDATE document_obligations SET status='received' WHERE id IN
                (SELECT id FROM hr_resolved_obligations WHERE employee_pn=? AND document_kind='review')''', (pn,))
        self.missing(pn)
        self.assertEqual(self.row_of('missing', pn)['parts_text'], '1 offene Unterlage: Ausblick 2026')

    def test_parts_stay_and_there_is_no_second_decision(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.missing(pn)
        html = self.post('missing', self.groups()['missing']['rows'])
        self.assertIn('1 Entscheid übernommen. 1 Person als ausgetreten vermerkt.', html)
        self.assertEqual(self.employee(pn)['active'], 0)
        self.assertEqual(self.statuses(pn), {'review': ('open', 1), 'outlook': ('open', 1)})
        self.assertEqual(self.change(pn)['followup_status'], 'none')
        self.assertEqual(self.groups(), {})
        decided = self.decisions(pn, 'missing_left')[0]
        self.assertEqual((decided['decision'], decided['reasons'], decided['settled']), ('left', [], ['exit_or_inactive']))
        reason = self.scalar('''SELECT d.reason FROM hr_sap_decisions d JOIN hr_sap_changes c ON c.id=d.change_id
            WHERE c.person_number=? AND d.action='missing_left' ''', (pn,))
        self.assertEqual(reason, actions.LEFT_KEEP_REASON)

    def test_waive_ends_every_open_part_with_the_decision_of_its_own_page(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.missing(pn)
        backups = len(list((self.root / 'backup').glob('*.zip')))
        html = self.post('missing', self.groups()['missing']['rows'], {pn: 'left_waive'})
        self.assertIn('1 Entscheid übernommen. 1 Person als ausgetreten vermerkt, 2 offene Unterlagen entfallen.', html)
        self.assertEqual(len(list((self.root / 'backup').glob('*.zip'))), backups + 1)
        self.assertEqual(self.employee(pn)['active'], 0)
        self.assertEqual(self.statuses(pn), {'review': ('waived', 0), 'outlook': ('waived', 0)})
        # The same record as «Nur diesen Teil entfallen lassen»: requirement and event of the part.
        modes = {r[0] for r in self.db.execute('''SELECT r.mode FROM hr_part_requirements r
            JOIN hr_resolved_obligations o ON o.id=r.obligation_id WHERE o.employee_pn=?''', (pn,))}
        self.assertEqual(modes, {'waived'})
        events = [json.loads(r[0]) for r in self.db.execute(
            "SELECT details_json FROM hr_goal_events WHERE action='part_requirement_changed' AND case_id=?",
            (self.case_of(pn),))]
        self.assertEqual(sorted((e['kind'], e['action'], e['reason']) for e in events),
                         [('outlook', 'waive', actions.WAIVE_REASON), ('review', 'waive', actions.WAIVE_REASON)])
        self.assertEqual(self.groups(), {})
        self.assertEqual(self.decisions(pn, 'missing_left')[0]['waived'], 2)
        # The person file shows the parts as no longer required.
        self.assertEqual(self.client.get(f'/mitarbeitende/{pn}').status_code, 200)

    def test_a_locked_part_waives_nothing_and_the_row_says_why(self):
        self.with_cycle()
        pn = EMPLOYEES[3]
        self.package(self.employee_manager(pn), self.case_of(pn), 'outlook', 'draft_created')
        self.missing(pn)
        row = self.row_of('missing', pn)
        self.assertEqual([p['blocked'] for p in row['parts']], [[], ['Outlook-Vorgang offen.']])
        html = self.post('missing', self.groups()['missing']['rows'], {pn: 'left_waive'})
        self.assertIn('0 Entscheide übernommen, 1 gesperrt und noch offen.', html)
        self.assertIn('Ausblick 2026: Outlook-Vorgang offen.', html)
        self.assertEqual(self.employee(pn)['active'], 1)
        self.assertEqual(self.statuses(pn), {'review': ('open', 1), 'outlook': ('open', 1)})
        self.assertEqual(self.change(pn)['data_status'], 'pending')
        self.assertEqual(self.decisions(pn, 'exit_blocked')[0]['decision'], 'left_waive')
        self.assertFalse(self.decisions(pn, 'missing_left'))

    def test_exit_that_came_with_the_file_can_waive_the_open_parts(self):
        self.with_cycle()
        pn, other = EMPLOYEES[6], EMPLOYEES[7]
        rows = changed(changed(stock_rows(), pn, Austritt='2099-12-31'), other, Eintritt='2020-02-01')
        self.upload(rows)
        row = self.row_of('other_changes', pn)
        self.assertEqual((row['choices'], row['suggestion']), (('seen', 'waive', 'wait'), 'seen'))
        self.assertEqual(row['parts_text'], '2 offene Unterlagen: Rückblick 2025, Ausblick 2026')
        # Other changes get no such choice.
        self.assertEqual(self.row_of('other_changes', other)['choices'], ('seen', 'wait'))
        self.assertIn('Offene Unterlagen entfallen lassen', self.client.get('/stammdaten/abgleich').text)
        html = self.post('other_changes', [row], {pn: 'waive'})
        self.assertIn('1 Entscheid übernommen. 2 offene Unterlagen entfallen.', html)
        self.assertEqual(self.statuses(pn), {'review': ('waived', 0), 'outlook': ('waived', 0)})
        self.assertEqual(self.change(pn)['followup_status'], 'done')
        self.assertEqual(self.decisions(pn, 'followup_waived')[0]['waived'], 2)
        self.assertEqual(self.change(other)['followup_status'], 'open')

    def test_waive_is_refused_for_a_row_that_does_not_offer_it(self):
        self.with_cycle()
        pn = EMPLOYEES[7]
        self.upload(changed(stock_rows(), pn, Eintritt='2020-02-01'))
        row = self.row_of('other_changes', pn)
        result = actions.decide(self.db, 'other_changes', [actions.Entry(row['change_id'], row['revision'], 'waive')])
        self.assertEqual((result.decided, result.stale), (0, 1))
        self.assertEqual(self.statuses(pn), {'review': ('open', 1), 'outlook': ('open', 1)})


class TakenUpByTheAppTest(ExitFixture, unittest.TestCase):
    """2.4: clear new people go into the running cycle by themselves."""

    def newcomer(self, *pns):
        return self.upload(stock_rows() + [sap_row(pn, MANAGERS[1]) for pn in pns]).text

    def test_new_person_after_the_first_dispatch_is_taken_up_without_a_click(self):
        self.with_cycle()
        html = self.newcomer(NEW[0])
        sentence = '1 neue Person in den laufenden Durchlauf aufgenommen. Ihre Unterlagen stehen beim Versand bereit.'
        self.assertIn(sentence, html)
        self.assertIn(f'/durchlauf?cycle_id={self.cycle_id}#von-der-app">Liste ansehen</a>', html)
        self.assertIn(f'href="/arbeit/versandetappen/{self.cycle_id}">Zum Versand</a>', html)
        # Once in the message, once in «Ergebnis der letzten Datei».
        self.assertEqual(html.count(sentence), 2)
        self.assertEqual([(c['manager_pn'], c['suggested_scope']) for c in self.active_cases(NEW[0])], [(MANAGERS[1], 'full')])
        self.assertLessEqual({(NEW[0], 'review'), (NEW[0], 'outlook')}, self.ready_parts())
        self.assertEqual(self.proposed(), [])
        stored = self.db.execute('SELECT * FROM hr_cycle_additions').fetchone()
        self.assertEqual((stored['decision'], stored['by_app'], stored['user_id']), ('added', 1, None))
        audits = [json.loads(r[0]) for r in self.db.execute(
            "SELECT details_json FROM audit_log WHERE action LIKE 'cycle_addition%' AND user_id IS NULL")]
        self.assertTrue(audits and all(a['by_app'] for a in audits))
        self.assertNotIn(NEW[0], json.dumps(audits))
        self.assertEqual(self.result()['added'], [{'cycle_id': self.cycle_id, 'label': '2025/2026', 'people': 1}])
        # «Heute» shows the dispatch, no line «neue Person für den Durchlauf»; the comparison has nothing to decide.
        shown = lines(self.db)
        self.assertNotIn('cycle_additions', shown)
        self.assertEqual(shown['dispatch_ready']['prefix'], 'Nachversand:')
        self.assertIn('Nichts zu entscheiden', self.client.get('/stammdaten/abgleich').text)
        page = self.cycle_page()
        self.assertIn('Von der App aufgenommen · 1', page)
        self.assertIn('Doch nicht aufnehmen', page)
        self.assertNotIn('in den Durchlauf aufnehmen', page)

    def test_a_following_cycle_takes_up_by_itself_as_before(self):
        self.with_cycle(sent=False)
        html = self.newcomer(NEW[0])
        self.assertEqual(len(self.active_cases(NEW[0])), 1)
        self.assertNotIn('in den laufenden Durchlauf aufgenommen', html)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM hr_cycle_additions'), 0)

    def test_withdraw_drops_the_conversation_and_the_person_does_not_come_back(self):
        self.with_cycle()
        self.newcomer(*NEW)
        html = self.client.post(f'/durchlauf/{self.cycle_id}/neue-personen', follow_redirects=True, data={
            'csrf_token': self.csrf, 'action': 'withdraw', 'person': f'{NEW[0]}|1'}).text
        self.assertIn('Vorname01 Test001 ist nicht mehr im Durchlauf.', html)
        self.assertIn('Es steht nichts weiter an.', html)
        self.assertEqual(self.active_cases(NEW[0]), [])
        self.assertFalse({pn for pn, _kind in self.ready_parts()} & {NEW[0]})
        self.assertEqual(self.scalar("SELECT status FROM dialog_events WHERE legacy_case_id LIKE ?", (f'%{NEW[0]}',)),
                         'cancelled')
        stored = self.db.execute('SELECT decision,by_app FROM hr_cycle_additions WHERE person_number=?', (NEW[0],)).fetchone()
        self.assertEqual(tuple(stored), ('declined', 0))
        self.assertEqual([p['person_number'] for p in additions.by_app(self.db, self.cycle_id)], [NEW[1]])
        self.assertTrue(self.scalar("SELECT COUNT(*) FROM audit_log WHERE action='cycle_addition_withdrawn'"))
        # The next upload that writes master data brings it again: the person stays out and is not proposed.
        rows = changed(stock_rows(), EMPLOYEES[0], **{'OE Bez.': 'Neue OE'}) + [sap_row(pn, MANAGERS[1]) for pn in NEW]
        html = self.upload(rows).text
        self.assertEqual(self.result()['outcome'], 'applied')
        self.assertEqual(self.result()['added'], [])
        self.assertEqual(self.active_cases(NEW[0]), [])
        self.assertEqual(self.proposed(), [])
        self.assertNotIn('in den laufenden Durchlauf aufgenommen', html)

    def test_withdraw_is_refused_once_something_happened(self):
        self.with_cycle()
        self.newcomer(NEW[0])
        case_id = self.active_cases(NEW[0])[0]['case_id']
        self.package(MANAGERS[1], case_id, 'review', 'sent_confirmed')
        item = additions.by_app(self.db, self.cycle_id)[0]
        self.assertFalse(item['withdrawable'])
        page = self.cycle_page()
        self.assertIn(f'/mitarbeitende/{NEW[0]}#rueckblicke">Gespräch ansehen</a>', page)
        self.assertNotIn('Doch nicht aufnehmen</button>', page)
        html = self.client.post(f'/durchlauf/{self.cycle_id}/neue-personen', follow_redirects=True, data={
            'csrf_token': self.csrf, 'action': 'withdraw', 'person': f'{NEW[0]}|1'}).text
        self.assertIn('Am Gespräch ist schon etwas geschehen.', html)
        self.assertEqual(len(self.active_cases(NEW[0])), 1)

    def test_a_failed_take_up_keeps_the_master_data_and_the_proposal(self):
        self.with_cycle()
        with patch('webapp.services.cycle_follow.take_up', side_effect=RuntimeError('Test')), \
                self.assertLogs('webapp.services.cycle_additions', logging.WARNING) as logged:
            html = self.newcomer(NEW[0])
        self.assertIn('Datei übernommen.', html)
        self.assertEqual(self.employee(NEW[0])['active'], 1)
        self.assertEqual((self.active_cases(NEW[0]), self.scalar('SELECT COUNT(*) FROM hr_cycle_additions')), ([], 0))
        self.assertEqual(self.proposed(), [(NEW[0], '1')])
        self.assertNotIn(NEW[0], ' '.join(logged.output))
        self.assertIn('Alle 1 in den Durchlauf aufnehmen', self.cycle_page())

    def test_people_proposed_before_are_taken_up_with_the_next_master_data_decision(self):
        self.with_cycle()
        with proposed_only():
            self.newcomer(NEW[0])
        self.assertEqual(self.proposed(), [(NEW[0], '1')])
        # Deciding on a missing person writes master data: the proposal is taken up with it.
        self.close_parts(EMPLOYEES[3])
        with proposed_only():
            self.upload([row for row in stock_rows() + [sap_row(NEW[0], MANAGERS[1])] if row['ID_NO_ZERO'] != EMPLOYEES[3]])
        html = self.post('missing', self.groups()['missing']['rows'])
        self.assertIn('1 neue Person in den laufenden Durchlauf aufgenommen.', html)
        self.assertEqual(self.proposed(), [])
        self.assertEqual(len(self.active_cases(NEW[0])), 1)

    def test_texts_have_no_sharp_s(self):
        from pathlib import Path
        source = Path(__file__).resolve().parents[1]
        for name in ('webapp/services/cycle_additions.py', 'webapp/services/sap_actions.py', 'webapp/services/sap_overview.py',
                     'webapp/templates/hr/cycle_plan.html', 'webapp/templates/sap/index.html', 'webapp/sap_routes.py',
                     'webapp/migrations/024_cycle_additions_by_app.sql', 'uebung/stand.py'):
            with self.subTest(name=name):
                self.assertNotIn('ß', (source / name).read_text(encoding='utf-8'))


class ExitPartsQueryTest(ExitFixture, unittest.TestCase):
    def test_parts_of_a_following_cycle_are_not_offered(self):
        # A cycle without dispatch drops the conversation of a person who left by itself.
        self.with_cycle(sent=False)
        pn = EMPLOYEES[3]
        self.missing(pn)
        self.assertEqual(overview.waivable_parts(self.db, [pn]), {})
        self.assertEqual(self.row_of('missing', pn)['choices'], ('left', 'stay'))


if __name__ == '__main__':
    unittest.main()
