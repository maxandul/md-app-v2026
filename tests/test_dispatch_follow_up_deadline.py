"""Every dispatch run gives documents with a past or near deadline a new one, the first and a later one.

Invented data only; Outlook is replaced by a stand-in, no mail leaves the test. ``deadlines._today``
is a fixed day of the test, so nothing depends on the time of day.
"""
from datetime import date, timedelta
import json
from pathlib import Path
import re
from unittest.mock import patch

from tests.test_dispatch_runs import RunFixture
from webapp.adapters.outlook import OutlookUnavailableError
from webapp.services import cycle_follow, deadlines, dispatch_runs as runs, person_history
from webapp.services import part_responsibilities as parts, reminder_batches

FIELD = 'name="follow_up_due_date"'
BODY = '{greeting}\n\nRückblick {review_due}, Ausblick {outlook_due}.'


class DeadlineFixture(RunFixture):
    """A cycle not yet dispatched, on a day the test sets."""

    def setUp(self):
        super().setUp()
        self.day = date.today()
        patcher = patch.object(deadlines, '_today', side_effect=lambda: self.day)
        patcher.start()
        self.addCleanup(patcher.stop)

    def iso(self, days):
        return (self.day + timedelta(days=days)).isoformat()

    def label(self, days):
        return (self.day + timedelta(days=days)).strftime('%d.%m.%Y')

    def due(self, days, obligation_id=None):
        """The deadline of one part, or of the cycle and all its parts (``days`` None: empty)."""
        value = '' if days is None else self.iso(days)
        with self.db:
            if obligation_id is None:
                self.db.execute('UPDATE cycles SET review_due_date=?,outlook_due_date=?', (value, value))
            self.db.execute('UPDATE document_obligations SET due_date=? WHERE ? IS NULL OR id=?',
                            (value, obligation_id, obligation_id))

    def move(self, pn='111113', kind='outlook', manager='111117'):
        part = self.part(pn, kind)
        current = parts.resolve(self.db, part['case_id'], kind)
        parts.assign(self.db, part['case_id'], kind=kind, manager_pn=manager,
                     form_org_source=current['form_org_source'], period_start=current['period_start'],
                     period_end=current['period_end'], expected_revision=current['responsibility_revision'],
                     reason='Fiktiver Führungswechsel')
        return part['id']

    def due_date(self, obligation_id):
        return self.db.execute('SELECT due_date FROM document_obligations WHERE id=?', (obligation_id,)).fetchone()[0]

    def changes(self):
        return [tuple(row) for row in self.db.execute(
            'SELECT obligation_id,old_due_date,new_due_date,reason,scope FROM deadline_changes ORDER BY id')]

    def change(self, obligation_id, old, new):
        return (obligation_id, self.iso(old), self.iso(new), deadlines.DISPATCH_REASON, 'case')

    def cycle_dates(self):
        return tuple(self.db.execute('SELECT review_due_date,outlook_due_date FROM cycles WHERE id=?',
                                     (self.cycle_id,)).fetchone())

    def other_people(self, count):
        """People of the manager 111116 with an open review and outlook."""
        return [row[0] for row in self.db.execute('''SELECT employee_pn FROM hr_resolved_obligations
            WHERE cycle_id=? AND manager_pn='111116' AND required=1 AND document_kind IN ('review','outlook')
            GROUP BY employee_pn HAVING COUNT(DISTINCT document_kind)=2 ORDER BY employee_pn LIMIT ?''',
                                               (self.cycle_id, count))]


class FollowUpFixture(DeadlineFixture):
    """The first dispatch of the cycle is out and its deadline is past; single parts then move to the manager 111117."""

    def setUp(self):
        super().setUp()
        self.due(60)
        self.begin('send')
        self.assertEqual((self.sent(), self.changes()), (['111116', '111117', '111118'], []))
        self.mails.calls.clear()
        self.due(-30)


class ConfirmationTest(FollowUpFixture):
    def test_field_with_number_and_default_only_when_a_part_is_concerned(self):
        part = self.move()
        html = self.page()
        self.assertEqual(html.count(FIELD), 1)
        self.assertIn('Neue Frist für 1 Unterlage mit abgelaufener oder naher Frist', html)
        self.assertIn(f'value="{self.iso(14)}" min="{self.iso(0)}" required', html)
        for days, shown in ((13, True), (14, False), (60, False), (None, True)):
            with self.subTest(days=days):
                self.due(days, part)
                self.assertEqual(FIELD in self.page(), shown)

    def test_invalid_or_past_date_starts_nothing(self):
        part = self.move()
        before = self.count('hr_dispatch_runs')
        for value, message in (('', 'Bitte ein gültiges Datum als neue Frist angeben.'),
                               ('31.02.2027', 'Bitte ein gültiges Datum als neue Frist angeben.'),
                               (self.iso(-1), 'Die neue Frist darf nicht in der Vergangenheit liegen.')):
            with self.subTest(value=value):
                self.assertIn(message, self.begin('send', follow_up_due_date=value))
                response = self.post('/vorschau', body_template=BODY, follow_up_due_date=value)
                self.assertEqual((response.status_code, response.json['error']), (400, message))
        self.assertEqual((self.count('hr_dispatch_runs'), self.mails.calls, self.changes()), (before, [], []))
        self.assertEqual(self.due_date(part), self.iso(-30))
        # Today itself is allowed.
        self.begin('send', follow_up_due_date=self.iso(0))
        self.assertEqual(self.due_date(part), self.iso(0))


class DeadlineTest(FollowUpFixture):
    def test_default_is_written_once_with_its_reason_and_the_cycle_stays(self):
        user = self.db.execute('''INSERT INTO app_users(email,password_hash,role,created_at,updated_at)
            VALUES ('hr-konto@example.invalid','x','hr_admin','2026-01-01','2026-01-01')''').lastrowid
        self.db.commit()
        part = self.move()
        run_id = runs.start(self.db, self.cycle_id, mode='send', sender_email='hr@example.invalid', request_key='k',
                            template_paths=self.paths, user_id=user)
        runs.step(self.db, run_id, template_paths=self.paths, output_dir=self.root / 'out', adapter=self.mails)
        self.assertEqual(self.changes(), [self.change(part, -30, 14)])
        row = self.db.execute('SELECT user_id,manager_pn,document_kind FROM deadline_changes').fetchone()
        self.assertEqual(tuple(row), (user, '111117', 'outlook'))
        self.assertEqual(self.due_date(part), self.iso(14))
        self.assertEqual(self.cycle_dates(), (self.iso(-30),) * 2)
        # Parts already sent keep their deadline.
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM document_obligations WHERE due_date=?',
                                         (self.iso(14),)).fetchone()[0], 1)
        audit = self.db.execute("SELECT details_json FROM audit_log WHERE action='dispatch_run_started' "
                                'ORDER BY id DESC LIMIT 1').fetchone()[0]
        self.assertEqual(json.loads(audit)['new_deadlines'], 1)
        for secret in ('Rufname', '@', '1111'):
            self.assertNotIn(secret, audit)

    def test_date_of_hr_holds_and_an_extended_part_stays(self):
        first, second = self.other_people(2)
        near, far = self.move(first), self.move(second)
        self.due(40, far)
        self.assertIn('Neue Frist für 1 Unterlage ', self.page())
        self.begin('send', follow_up_due_date=self.iso(20))
        self.assertEqual((self.due_date(near), self.due_date(far)), (self.iso(20), self.iso(40)))
        self.assertEqual(self.changes(), [self.change(near, -30, 20)])

    def test_an_early_date_of_hr_shortens_no_deadline(self):
        first, second = self.other_people(2)
        past, near = self.move(first), self.move(second)
        self.due(10, near)
        self.assertIn('Neue Frist für 2 Unterlagen ', self.page())
        self.begin('send', follow_up_due_date=self.iso(5))
        self.assertEqual((self.due_date(past), self.due_date(near)), (self.iso(5), self.iso(10)))
        self.assertEqual(self.changes(), [self.change(past, -30, 5)])
        self.assertIn(f'· Frist {self.label(10)}', self.mails.calls[0]['body_html'])

    def test_history_names_a_change_with_the_earlier_reason_the_same_way(self):
        part = self.part('111113', 'outlook')['id']
        with self.db:
            self.db.execute('''INSERT INTO deadline_changes(cycle_id,obligation_id,manager_pn,scope,document_kind,
                old_due_date,new_due_date,reason,created_at) VALUES (?,?,'111117','case','outlook','',?,?,'')''',
                            (self.cycle_id, part, self.iso(14), 'Nachversand nach abgelaufener oder naher Frist'))
        texts = [row['text'] for row in person_history.entries(self.db, '111113')['rows']]
        self.assertIn(f'Frist für den Ausblick 2026 auf {self.label(14)} geändert (beim Versand).', texts)

    def test_missing_deadline_gets_the_one_of_the_run(self):
        part = self.move()
        self.due(None, part)
        self.begin('send')
        self.assertEqual(self.due_date(part), self.iso(14))
        texts = [row['text'] for row in person_history.entries(self.db, '111113')['rows']]
        self.assertIn(f'Frist für den Ausblick 2026 auf {self.label(14)} geändert (beim Versand).', texts)

    def test_history_of_the_person_names_the_dispatch(self):
        self.move()
        self.begin('send')
        texts = [row['text'] for row in person_history.entries(self.db, '111113')['rows']]
        self.assertIn(f'Frist für den Ausblick 2026 von {self.label(-30)} auf {self.label(14)} geändert (beim Versand).',
                      texts)

    def test_package_that_cannot_be_made_changes_no_deadline(self):
        part = self.move()
        with patch('webapp.services.dispatch_stages.create_word_package', side_effect=ValueError('x')):
            self.begin('send')
        self.assertEqual((self.due_date(part), self.changes()), (self.iso(-30), []))
        self.proceed()
        self.assertEqual(self.changes(), [self.change(part, -30, 14)])


class FirstDispatchTest(DeadlineFixture):
    """The same rule for the first dispatch of a cycle."""

    def test_past_deadline_gets_the_new_one_with_its_change_and_reminder_only_after_it(self):
        self.due(-30)
        self.assertIn('Neue Frist für 15 Unterlagen mit abgelaufener oder naher Frist', self.page())
        preview = self.post('/vorschau', preview_manager_pn='111116', body_template=BODY).json
        self.assertEqual(self.changes(), [])
        self.begin('send', body_template=BODY)
        parts_ = [row[0] for row in self.db.execute("SELECT id FROM document_obligations WHERE due_date=? ORDER BY id",
                                                    (self.iso(14),))]
        self.assertEqual(len(parts_), 15)
        self.assertEqual(sorted(self.changes()), [self.change(part, -30, 14) for part in parts_])
        self.assertEqual(self.cycle_dates(), (self.iso(-30),) * 2)
        bodies = {call['recipient_email']: call['body_html'] for call in self.mails.calls}
        self.assertEqual(bodies['person-111116@example.invalid'], preview['body_html'])
        for body in bodies.values():
            self.assertEqual(body.count(f'· Frist {self.label(14)}'), 5)
            self.assertNotIn(self.label(-30), body)
        for days, documents in ((0, 0), (14, 0), (15, 15)):
            with self.subTest(days=days):
                self.assertEqual(reminder_batches.plan(self.db, self.cycle_id, today=self.day + timedelta(days=days))
                                 ['documents'], documents)

    def test_only_the_part_concerned_changes_and_the_mail_names_each_deadline(self):
        self.due(60)
        near, far = self.part('111113', 'outlook')['id'], self.part('111113', 'review')['id']
        self.due(3, near)
        self.due(90, far)
        self.assertIn('Neue Frist für 1 Unterlage ', self.page())
        self.begin('send', body_template=BODY, follow_up_due_date=self.iso(20))
        self.assertEqual(self.changes(), [self.change(near, 3, 20)])
        self.assertEqual(self.due_date(far), self.iso(90))
        body = next(call['body_html'] for call in self.mails.calls if self.label(20) in call['body_html'])
        lines = dict(re.findall(r'(Ausblick|Rückblick)_\S*_111113\.docx · [^<]*?Frist (\d\d\.\d\d\.\d{4})', body))
        self.assertEqual(lines, {'Ausblick': self.label(20), 'Rückblick': self.label(90)})
        self.assertNotIn(self.label(3), body)

    def test_without_a_part_concerned_there_is_no_field_and_no_change(self):
        self.due(60)
        self.assertNotIn(FIELD, self.page())
        self.begin('send')
        self.assertEqual((len(self.mails.calls), self.changes()), (3, []))
        self.assertIn(f'Bis zum {self.label(60)}:', self.mails.calls[0]['body_html'])
        self.assertIn(f'· Frist {self.label(60)}', self.mails.calls[0]['body_html'])

    def test_discarded_drafts_leave_the_deadline_and_the_cycle_follows_again(self):
        self.due(-30)
        self.begin('draft')
        with self.db:
            self.db.execute("UPDATE word_mail_deliveries SET status='cancelled'")
        self.assertTrue(cycle_follow.follows(self.db, self.cycle_id))
        cycle = self.db.execute('SELECT * FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()
        self.assertEqual(cycle_follow.touched_cases(self.db, cycle), set())
        self.begin('draft')
        self.assertEqual((len(self.mails.calls), len(self.changes())), (6, 15))

    def test_run_started_without_a_date_gets_the_default_when_it_goes_on(self):
        self.due(-30)
        self.mails.failures[1] = OutlookUnavailableError('Outlook fehlt.')
        self.begin('send')
        with self.db:  # as a first dispatch started before the rule held for it
            self.db.execute("UPDATE hr_dispatch_runs SET follow_up_due_date=''")
            self.db.execute('DELETE FROM deadline_changes')
        self.due(-30)
        self.proceed()
        self.assertEqual(len(self.changes()), 15)
        self.assertNotIn(self.label(-30), self.mails.calls[-1]['body_html'])


class ContinueTest(FollowUpFixture):
    def test_retry_keeps_the_date_and_records_it_once(self):
        part = self.move()
        self.mails.failures[1] = OutlookUnavailableError('Outlook fehlt.')
        self.begin('send', follow_up_due_date=self.iso(20))
        self.assertEqual(self.changes(), [self.change(part, -30, 20)])
        chosen = self.label(20)
        expected = self.changes()
        self.day += timedelta(days=10)  # the date is less than 14 days away by now
        self.proceed()
        self.assertEqual((len(self.mails.calls), self.changes()), (2, expected))
        for call in self.mails.calls:
            self.assertIn(f'· Frist {chosen}', call['body_html'])

    def test_several_steps_use_one_date(self):
        first, second = self.other_people(2)
        a, b = self.move(first), self.move(second, manager='111118')
        self.app.config['DISPATCH_RUN_LIMIT'] = 1
        self.begin('send', follow_up_due_date=self.iso(20))
        self.assertEqual(len(self.changes()), 1)
        self.day += timedelta(days=1)
        self.proceed()
        self.assertEqual({self.due_date(a), self.due_date(b)}, {self.iso(19)})
        self.assertEqual(sorted(change[0] for change in self.changes()), sorted((a, b)))

    def test_part_not_counted_at_the_start_is_never_shortened(self):
        first, second = self.other_people(2)
        self.move(first)
        later = self.move(second, manager='111118')
        self.due(15, later)
        self.app.config['DISPATCH_RUN_LIMIT'] = 1
        with patch.object(runs, 'step', return_value=runs.get(self.db, 1)):
            self.begin('send', follow_up_due_date=self.iso(10))
        before = self.due_date(later)
        self.day += timedelta(days=3)
        while runs.active(self.db):
            self.proceed()
        self.assertEqual(self.due_date(later), before)
        self.assertEqual(len(self.changes()), 1)

    def test_run_continued_after_its_date_gets_a_new_one(self):
        part = self.move()
        self.mails.failures[1] = OutlookUnavailableError('Outlook fehlt.')
        self.begin('send')
        self.day += timedelta(days=30)
        self.proceed()
        self.assertEqual(self.due_date(part), self.iso(14))
        self.assertIn(f'· Frist {self.label(14)}', self.mails.calls[-1]['body_html'])
        self.assertNotIn(self.label(-16), self.mails.calls[-1]['body_html'])
        self.assertEqual(len(self.changes()), 2)


class MailTest(FollowUpFixture):
    def test_default_text_names_the_new_deadline_and_no_past_one(self):
        self.move()
        self.begin('send')
        body = self.mails.calls[0]['body_html']
        self.assertIn(f'Bis zum {self.label(14)}:', body)
        # No review in the mail, but the feedback form may be: a date still to come, and what is missing.
        self.assertIn(f'Bis zum {self.label(14)} (kein Rückblick beigelegt):', body)
        self.assertNotIn(self.label(-30), body)

    def test_mixed_deadlines_name_the_earliest_and_each_in_the_list(self):
        first, second = self.other_people(2)
        self.move(first)
        far = self.move(second)
        review = self.move(first, 'review')
        self.due(40, far)
        self.due(50, review)
        text = {'subject_template': 'Unterlagen', 'body_template': BODY, 'follow_up_due_date': self.iso(20)}
        preview = self.post('/vorschau', preview_manager_pn='111117', **text).json
        self.assertEqual(self.changes(), [])  # the preview writes nothing
        self.begin('send', **text)
        body = self.mails.calls[0]['body_html']
        self.assertEqual(preview['body_html'], body)
        self.assertIn(f'Rückblick {self.label(50)}, Ausblick {self.label(20)} '
                      '(einzelne später, siehe Liste am Schluss).', body)
        lines = re.findall(r'(Ausblick|Rückblick)_\S*_(\d+)\.docx · [^<]*?Frist (\d\d\.\d\d\.\d{4})', body)
        self.assertEqual(sorted(lines), sorted([('Ausblick', first, self.label(20)), ('Ausblick', second, self.label(40)),
                                                ('Rückblick', first, self.label(50))]))

    def test_word_forms_print_no_deadline(self):
        self.move()
        self.begin('send')
        from zipfile import ZipFile
        path = self.db.execute('SELECT stored_path FROM word_dispatch_packages ORDER BY id DESC LIMIT 1').fetchone()[0]
        with ZipFile(path) as archive:
            for name in archive.namelist():
                with archive.open(name) as stream, ZipFile(stream) as document:
                    text = re.sub(r'<[^>]+>', '', document.read('word/document.xml').decode('utf-8'))
                self.assertNotIn(self.label(14), text)
                self.assertNotIn(self.label(-30), text)


class EffectTest(FollowUpFixture):
    def test_reminded_only_after_the_new_deadline(self):
        part = self.move()
        self.begin('send')

        def reminded(days):
            value = reminder_batches.plan(self.db, self.cycle_id, today=self.day + timedelta(days=days))
            return {p['obligation_id'] for group in value['groups'] for p in group['parts']}
        self.assertNotIn(part, reminded(0))
        self.assertNotIn(part, reminded(14))
        self.assertIn(part, reminded(15))

    def test_deadline_set_by_the_app_is_no_trace_of_hand_work(self):
        part, case_id = self.part('111113', 'outlook')
        cycle = self.db.execute('SELECT * FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()
        self.assertNotIn(case_id, cycle_follow.touched_cases(self.db, cycle))
        for reason, touched in ((deadlines.DISPATCH_REASON, False), (deadlines.FOLLOW_UP_REASON, False),
                                ('Ferien', True)):
            with self.subTest(reason=reason):
                with self.db:
                    self.db.execute('''INSERT INTO deadline_changes(cycle_id,obligation_id,manager_pn,scope,document_kind,
                        old_due_date,new_due_date,reason,created_at) VALUES (?,?,'111117','case','outlook','','',?,'')''',
                                    (self.cycle_id, part, reason))
                self.assertEqual(case_id in cycle_follow.touched_cases(self.db, cycle), touched)

    def test_texts_have_no_sharp_s(self):
        source = Path(__file__).resolve().parents[1] / 'webapp'
        for name in ('services/dispatch_runs.py', 'services/word_dispatch.py', 'services/deadlines.py',
                     'services/person_corrections.py', 'services/redeliveries.py', 'templates/person_word_correction.html', 'services/reminder_batches.py',
                     'services/person_history.py', 'templates/shipping/run.html',
                     'migrations/025_dispatch_follow_up_deadline.sql'):
            with self.subTest(name=name):
                self.assertNotIn('ß', (source / name).read_text(encoding='utf-8'))
