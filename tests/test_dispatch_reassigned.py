"""A part moved to another manager after its dispatch is offered to the new manager again.

Only fictitious people and person numbers; the Outlook adapter is a stand-in.
"""
from datetime import date
import json
import unittest

from tests import test_goal_workflow as fixtures
from tests import test_part_changes as part_change_tests
from tests.test_return_decisions import Fixture as ReturnFixture
from tests.test_word_dispatch import FakeOutlook
from webapp.services import dispatch_stages as stages, part_delivery, part_responsibilities as parts
from webapp.services import reminder_batches, return_decisions as decisions, word_dispatch as dispatch

OLD, NEW = '111116', '111114'
LATER = date(2099, 1, 1)


class RuleTest(unittest.TestCase):
    """The rule alone, on plain values."""

    def out(self, status, manager):
        return {'status': status, 'manager_pn': manager}

    def test_output_for_the_responsible_manager_covers(self):
        held = [self.out('sent_confirmed', OLD)]
        self.assertEqual(part_delivery.covering(held, OLD, 'open'), held[0])
        self.assertFalse(part_delivery.sent_elsewhere(held, OLD, 'open'))

    def test_output_only_for_another_manager_does_not_cover(self):
        for status in ('sent_confirmed', 'prepared'):
            self.assertIsNone(part_delivery.covering([self.out(status, OLD)], NEW, 'open'))
        self.assertTrue(part_delivery.sent_elsewhere([self.out('sent_confirmed', OLD)], NEW, 'open'))
        self.assertFalse(part_delivery.sent_elsewhere([self.out('prepared', OLD)], NEW, 'open'))

    def test_return_or_open_outlook_step_keeps_it_covered(self):
        sent = self.out('sent_confirmed', OLD)
        for status in part_delivery.RETURNED:
            self.assertEqual(part_delivery.covering([sent], NEW, status), sent)
        self.assertEqual(part_delivery.covering([], NEW, 'received'), {'status': 'received'})
        for status in part_delivery.OUTLOOK_OPEN:
            self.assertEqual(part_delivery.covering([sent, self.out(status, OLD)], NEW, 'open')['status'], status)

    def test_output_not_yet_sent_to_the_responsible_manager_is_no_delivery(self):
        sent = self.out('sent_confirmed', OLD)
        for status in ('prepared',) + part_delivery.OUTLOOK_OPEN:
            held = [sent, self.out(status, NEW)]
            self.assertEqual(part_delivery.covering(held, NEW, 'open')['status'], status)
            self.assertTrue(part_delivery.sent_elsewhere(held, NEW, 'open'), status)
        self.assertFalse(part_delivery.sent_elsewhere([sent, self.out('sent_confirmed', NEW)], NEW, 'open'))
        for status in part_delivery.RETURNED:
            self.assertFalse(part_delivery.sent_elsewhere([sent], NEW, status), status)

    def test_cancelled_and_nothing_never_cover(self):
        self.assertIsNone(part_delivery.covering([self.out('cancelled', NEW)], NEW, 'open'))
        self.assertIsNone(part_delivery.covering([], NEW, 'open'))
        self.assertFalse(part_delivery.sent_elsewhere([], NEW, 'open'))


class Fixture:
    def listed(self, kind='outlook'):
        return next(p for p in stages.inventory(self.db, self.cycle_id)
                    if p['case_id'] == self.case_id and p['kind'] == kind)

    def plan(self, *managers):
        return stages.plan(self.db, self.cycle_id, manager_pns=list(managers), template_paths=self.paths)

    def offered(self, manager):
        """The (case, kind) the stage would send to ``manager`` now."""
        return {(p['case_id'], p['kind']) for g in self.plan(manager)['groups'] if g['manager_pn'] == manager
                for p in g['parts']}

    def send_stage(self, manager, mode='send'):
        """Prepare a dispatch stage for ``manager`` and send it (``mode`` None: prepare only)."""
        value = self.plan(manager)
        _, ids = stages.prepare(self.db, self.cycle_id, expected=value['fingerprint'], template_paths=self.paths,
                                output_dir=self.root / 'stages', manager_pns=[manager])
        if mode:
            dispatch.dispatch_word_packages(self.db, cycle_id=self.cycle_id, package_ids=ids, template_paths=self.paths,
                                            sender_email='hr@example.invalid', adapter=FakeOutlook(), delivery_mode=mode)
        return ids

    def move(self, manager=NEW, kind='outlook'):
        part = parts.resolve(self.db, self.case_id, kind)
        parts.assign(self.db, self.case_id, kind=kind, manager_pn=manager, form_org_source=part['form_org_source'],
                     period_start=part['period_start'], period_end=part['period_end'],
                     expected_revision=part['responsibility_revision'], reason='Fiktiver Führungswechsel')

    def status(self, package_id):
        return self.db.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?', (package_id,)).fetchone()[0]


class DispatchTest(Fixture, unittest.TestCase):
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def test_sent_part_moved_is_offered_to_the_new_manager_and_covered_after_sending(self):
        first = self.send_stage(OLD)
        self.assertEqual(self.listed()['covered']['status'], 'sent_confirmed')
        self.move()
        self.assertEqual((self.listed()['manager_pn'], self.listed()['covered']), (NEW, None))
        # The review stays with the earlier manager and stays covered.
        self.assertEqual((self.listed('review')['manager_pn'], self.listed('review')['covered']['package_id']), (OLD, first[0]))
        self.assertIn((self.case_id, 'outlook'), self.offered(NEW))
        self.assertNotIn((self.case_id, 'outlook'), self.offered(OLD))
        second = self.send_stage(NEW)
        manifest = json.loads(self.db.execute('SELECT manifest_json FROM word_dispatch_packages WHERE id=?',
                                              (second[0],)).fetchone()[0])
        self.assertIn({'case_id': self.case_id, 'kind': 'outlook'},
                      [{'case_id': d['case_id'], 'kind': d['kind']} for d in manifest['documents']])
        self.assertEqual(self.listed()['covered'], {'package_id': second[0], 'status': 'sent_confirmed', 'manager_pn': NEW})
        self.assertNotIn((self.case_id, 'outlook'), self.offered(NEW))
        self.assertEqual(self.status(first[0]), 'sent_confirmed')

    def test_never_sent_part_behaves_as_before(self):
        self.assertIsNone(self.listed()['covered'])
        self.assertIn((self.case_id, 'outlook'), self.offered(OLD))
        self.move()
        self.assertIsNone(self.listed()['covered'])
        self.assertIn((self.case_id, 'outlook'), self.offered(NEW))
        self.assertNotIn((self.case_id, 'outlook'), self.offered(OLD))

    def test_return_keeps_the_part_covered(self):
        self.send_stage(OLD)
        self.move()
        with self.db:
            self.db.execute("UPDATE document_obligations SET status='received' WHERE id=?",
                            (self.listed()['obligation_id'],))
        self.assertEqual(self.listed()['covered']['status'], 'sent_confirmed')
        self.assertNotIn((self.case_id, 'outlook'), self.offered(NEW))

    def test_open_outlook_step_for_the_earlier_manager_keeps_the_part_covered(self):
        self.send_stage(OLD, mode='draft')
        self.move()  # the change preview forbids this; the rule must hold all the same
        self.assertEqual(self.listed()['covered']['status'], 'draft_created')
        self.assertNotIn((self.case_id, 'outlook'), self.offered(NEW))

    def test_prepared_package_of_the_earlier_manager_goes_nowhere(self):
        first = self.send_stage(OLD, mode=None)
        self.assertEqual(self.listed()['covered']['status'], 'prepared')
        self.move()
        # The earlier manager's package no longer matches its sources: it cannot be sent.
        candidate = next(c for c in dispatch.word_dispatch_candidates(self.db, cycle_id=self.cycle_id,
                                                                      template_paths=self.paths) if c['id'] == first[0])
        self.assertFalse(candidate['ready'])
        self.assertIn('veraltet', candidate['readiness_error'])
        with self.assertRaises(ValueError):
            dispatch.dispatch_word_packages(self.db, cycle_id=self.cycle_id, package_ids=first, template_paths=self.paths,
                                            sender_email='hr@example.invalid', adapter=FakeOutlook(), delivery_mode='send')
        self.assertIsNone(self.listed()['covered'])
        self.assertIn((self.case_id, 'outlook'), self.offered(NEW))
        second = self.send_stage(NEW)
        self.assertEqual(self.listed()['covered']['package_id'], second[0])
        with self.assertRaises(ValueError):
            dispatch.dispatch_word_packages(self.db, cycle_id=self.cycle_id, package_ids=first, template_paths=self.paths,
                                            sender_email='hr@example.invalid', adapter=FakeOutlook(), delivery_mode='send')
        self.assertIsNone(self.db.execute('SELECT status FROM word_mail_deliveries WHERE package_id=?',
                                          (first[0],)).fetchone())

    def test_moved_back_to_the_earlier_manager_is_covered_again(self):
        self.send_stage(OLD)
        self.move()
        self.move(OLD)
        self.assertEqual(self.listed()['covered']['status'], 'sent_confirmed')
        self.assertNotIn((self.case_id, 'outlook'), self.offered(OLD))


class RouteTest(Fixture, unittest.TestCase):
    """The change by hand over the part route behaves like the decision of the SAP comparison."""
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown
    _helpers = part_change_tests.PartChangeTest
    values, preview, token, apply_preview = _helpers.values, _helpers.preview, _helpers.token, _helpers.apply_preview

    def test_sent_part_changed_by_hand_is_offered_to_the_new_manager(self):
        self.send_stage(OLD)
        response = self.apply_preview(self.token(self.preview()))
        self.assertEqual(response.status_code, 302)
        self.assertEqual((self.listed()['manager_pn'], self.listed()['covered']), (NEW, None))
        self.assertIn((self.case_id, 'outlook'), self.offered(NEW))


class ReminderTest(Fixture, unittest.TestCase):
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def reminded(self):
        """manager -> obligation ids in the mail, and obligation id -> reason left out."""
        value = reminder_batches.plan(self.db, self.cycle_id, today=LATER)
        return ({g['manager_pn']: {p['obligation_id'] for p in g['parts']} for g in value['groups']},
                {r['obligation_id']: r['reason'] for r in value['excluded']})

    def test_new_manager_is_reminded_only_after_the_part_was_sent_to_them(self):
        self.send_stage(OLD)
        outlook = self.listed()['obligation_id']
        groups, _ = self.reminded()
        self.assertIn(outlook, groups[OLD])
        self.move()
        groups, excluded = self.reminded()
        self.assertEqual(excluded.get(outlook), 'not_delivered')
        self.assertNotIn(outlook, groups.get(NEW, set()))
        # The earlier manager is no longer responsible: not reminded of it either; the review stays.
        self.assertNotIn(outlook, groups.get(OLD, set()))
        self.assertIn(self.listed('review')['obligation_id'], groups[OLD])
        self.send_stage(NEW)
        groups, excluded = self.reminded()
        self.assertIn(outlook, groups[NEW])
        self.assertNotIn(outlook, excluded)

    def test_new_manager_is_not_reminded_while_their_output_is_only_prepared_or_a_draft(self):
        self.send_stage(OLD)
        outlook = self.listed()['obligation_id']
        self.move()
        for mode in (None, 'draft'):
            with self.subTest(mode=mode):
                self.send_stage(NEW, mode=mode) if mode is None else dispatch.dispatch_word_packages(
                    self.db, cycle_id=self.cycle_id, package_ids=[self.listed()['covered']['package_id']],
                    template_paths=self.paths, sender_email='hr@example.invalid', adapter=FakeOutlook(),
                    delivery_mode=mode)
                self.assertEqual(self.listed()['covered']['manager_pn'], NEW)
                groups, excluded = self.reminded()
                self.assertEqual(excluded.get(outlook), 'not_delivered')
                self.assertNotIn(outlook, groups.get(NEW, set()))

    def test_never_sent_part_is_not_reminded_but_counted_and_reminded_once_sent(self):
        # Reminded is only what was sent: a part never sent goes with the dispatch, before and after the move.
        outlook = self.listed()['obligation_id']
        groups, excluded = self.reminded()
        self.assertEqual((groups, excluded.get(outlook)), ({}, 'not_delivered'))
        self.move()
        value = reminder_batches.plan(self.db, self.cycle_id, today=LATER)
        groups, excluded = self.reminded()
        self.assertEqual(excluded.get(outlook), 'not_delivered')
        self.assertNotIn(outlook, groups.get(NEW, set()))
        self.assertEqual(value['not_sent'], len(value['excluded']))
        self.assertNotIn('not_delivered', {reason['reason'] for reason in value['reasons']})
        self.send_stage(NEW)
        groups, excluded = self.reminded()
        self.assertIn(outlook, groups[NEW])
        self.assertNotIn(outlook, excluded)

    def test_reason_text(self):
        text = reminder_batches.EXCLUSIONS['not_delivered']
        self.assertNotIn('ß', text)
        self.assertEqual(list(reminder_batches.EXCLUSIONS)[0], 'not_delivered')


class EarlierManagerReturnTest(ReturnFixture, Fixture, unittest.TestCase):
    """A form the earlier manager still sends back is read in as today: the person decides, not the manager."""
    setUp = fixtures.GoalWorkflowTest.setUp
    tearDown = fixtures.GoalWorkflowTest.tearDown

    def test_outlook_returned_by_the_earlier_manager_is_taken_over(self):
        self.send_stage(OLD)
        self.move()
        decisions.set_mode(self.db, 'apply')
        self.use_ocr(None)
        intake = ReturnFixture.stage(self, 'outlook', kind='outlook', manager=OLD)
        record = self.record(intake)
        self.assertEqual((record['case_id'], record['notice'], record['apply_code']),
                         (self.case_id, 'manager_differs', 'applied'))
        self.assertEqual(self.listed()['covered']['status'], 'sent_confirmed')
        self.assertNotIn((self.case_id, 'outlook'), self.offered(NEW))


if __name__ == '__main__':
    unittest.main()
