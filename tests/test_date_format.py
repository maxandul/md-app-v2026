"""Dates in the interface: one display format, no ISO date in visible text.

Synthetic data only (invented names, ``example.invalid``); no Outlook and no mail is used.
"""
import html as html_lib
import re
import unittest
from collections import deque
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

from tests import test_legacy_case_pages as legacy
from tests import test_person_file as file_fixtures
from tests.test_navigation import anchors
from tests.test_reminder_batches import send_everything
from webapp.formatting import date_label, datum, zeitpunkt, zeitraum

ISO_DATE = re.compile(r'\b\d{4}-\d{2}-\d{2}\b')
SKIPPED = re.compile(r'/(?:download|original|logout)\b|\.(?:docx|pdf|zip|csv|xlsx)$|/export')


def visible_text(page):
    """Text a reader sees: no tags, attribute values, scripts or styles; option labels count."""
    page = re.sub(r'(?is)<(script|style)\b.*?</\1\s*>', ' ', page)
    page = re.sub(r'(?s)<!--.*?-->', ' ', page)
    page = re.sub(r'(?s)<[^>]*>', ' ', page)
    return html_lib.unescape(page)


def iso_dates(page):
    text = visible_text(page)
    found = []
    for match in ISO_DATE.finditer(text):
        found.append(' '.join(text[max(0, match.start() - 40):match.end() + 20].split()))
    return found


class FormatFunctionsTest(unittest.TestCase):
    def test_date(self):
        self.assertEqual(datum('2025-01-31'), '31.01.2025')
        self.assertEqual(datum(date(2025, 1, 31)), '31.01.2025')
        # A moment is shown as its local day.
        self.assertEqual(datum('2026-01-20T23:30:00+00:00'), '21.01.2026')
        self.assertEqual(datum('2026-01-20T09:00:00'), '20.01.2026')

    def test_moment_in_local_time_summer_and_winter(self):
        self.assertEqual(zeitpunkt('2026-01-20T09:00:00+01:00'), '20.01.2026 09:00')
        self.assertEqual(zeitpunkt('2026-01-20T08:00:00Z'), '20.01.2026 09:00')  # winter: UTC+1
        self.assertEqual(zeitpunkt('2026-07-01T08:00:00+00:00'), '01.07.2026 10:00')  # summer: UTC+2
        self.assertEqual(zeitpunkt(datetime(2026, 3, 29, 1, 30, tzinfo=timezone.utc)), '29.03.2026 03:30')  # after the change
        self.assertEqual(zeitpunkt('2026-10-25T00:59:00+00:00'), '25.10.2026 02:59')
        self.assertEqual(zeitpunkt('2026-10-25T01:00:00+00:00'), '25.10.2026 02:00')  # back to winter time
        self.assertEqual(zeitpunkt('2026-01-20T09:05:00'), '20.01.2026 09:05')  # naive: taken as local
        self.assertEqual(zeitpunkt('2026-01-20'), '20.01.2026')  # a plain date has no time

    def test_period(self):
        self.assertEqual(zeitraum('2025-01-01', '2025-12-31'), '01.01.2025 – 31.12.2025')
        self.assertEqual(zeitraum('2025-01-01', ''), '01.01.2025')
        self.assertEqual(zeitraum('', '2025-12-31'), '31.12.2025')
        self.assertEqual(zeitraum('', None, '–'), '–')

    def test_empty_keeps_the_place_and_invalid_stays(self):
        for function in (datum, zeitpunkt):
            self.assertEqual(function(''), '')
            self.assertEqual(function(None), '')
            self.assertEqual(function('', '–'), '–')
            self.assertEqual(function('unbekannt'), 'unbekannt')
            self.assertEqual(function('2025-13-45'), '2025-13-45')
        self.assertEqual(date_label(''), 'Nicht hinterlegt')
        self.assertEqual(date_label(None, True), 'Nicht hinterlegt')
        self.assertEqual(date_label('2025-05-01'), '01.05.2025')
        self.assertEqual(date_label('2026-07-01T08:00:00+00:00', True), '01.07.2026 10:00')

    def test_guard_sees_text_and_options_but_not_attributes(self):
        page = ('<input type="date" value="2025-01-01"><a href="/x?von=2025-01-01">Link</a><script>var d="2025-01-01"</script>'
                '<style>/* 2025-01-01 */</style><select><option value="2025-02-02">2025-03-03</option></select><p>2025-04-04</p>')
        self.assertEqual(ISO_DATE.findall(visible_text(page)), ['2025-03-03', '2025-04-04'])
        self.assertEqual(len(iso_dates(page)), 2)

    def test_filters_and_global_in_templates(self):
        from webapp import create_app
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            app = create_app({'TESTING': True, 'SECRET_KEY': 'x', 'DATABASE': root + '/db.sqlite3'}, instance_path=root)
            render = app.jinja_env.from_string(
                "{{ a|datum }}|{{ b|zeitpunkt }}|{{ a|zeitraum(c) }}|{{ ''|datum('–') }}|{{ date_label('') }}")
            self.assertEqual(render.render(a='2025-01-01', b='2026-07-01T08:00:00Z', c='2025-12-31'),
                             '01.01.2025|01.07.2026 10:00|01.01.2025 – 31.12.2025|–|Nicht hinterlegt')


class VisibleDatesTest(unittest.TestCase):
    setUp = file_fixtures.PersonFileTest.setUp
    tearDown = file_fixtures.PersonFileTest.tearDown
    imported = file_fixtures.PersonFileTest.imported
    current = file_fixtures.PersonFileTest.current
    publish = file_fixtures.PersonFileTest.publish
    page = file_fixtures.PersonFileTest.page
    person = file_fixtures.PersonFileTest.person
    stage = file_fixtures.PersonFileTest.stage
    confirm = file_fixtures.PersonFileTest.confirm
    generate = file_fixtures.PersonFileTest.generate
    ready = file_fixtures.PersonFileTest.ready
    assign = file_fixtures.PersonFileTest.assign
    older_version = legacy.LegacyCasePagesTest.older_version
    not_conducted = legacy.LegacyCasePagesTest.not_conducted
    declined_incoming = legacy.LegacyCasePagesTest.declined_incoming

    def data(self):
        """A cycle with returns, replaced versions, reminders, a manual conversation and Word outputs."""
        from webapp.services.dialog_events import create_manual_event
        self.ready()  # confirmed goals with a checked output, prepared for dispatch
        send_everything(self.db, self.cycle_id)
        doc, _ = self.imported(rating='A')
        self.older_version(doc)
        self.publish(doc)
        self.declined_incoming('outlook')
        self.not_conducted()
        self.assign('outlook')
        create_manual_event(self.db, employee_pn='111113', assignment_number='1', manager_pn='111118',
                            event_type='interim', required_scope='review_only', review_year=2025,
                            period_start='2025-01-01', period_end='2025-08-31', reason='Stellvertretung bei Vakanz',
                            form_org_source='manager')
        self.db.commit()
        return doc

    def test_no_iso_date_in_visible_text_of_linked_pages(self):
        doc = self.data()
        from webapp.navigation import AREAS
        with self.app.test_request_context():
            from flask import url_for
            seeds = [url_for(endpoint) for _, endpoint, _ in AREAS]
        seeds += [f'/mitarbeitende/{self.person()}', '/mitarbeitende/111116', '/mitarbeitende/111113',
                  f'/arbeit/dialogteile/{self.case_id}/review', f'/arbeit/dialogteile/{self.case_id}/outlook',
                  f'/arbeit/ruecklaeufe/{doc}', f'/mitarbeitende/{self.person()}?verlauf=1']
        seen, queue, problems = set(), deque(seeds), {}
        while queue and len(seen) < 600:
            path = queue.popleft()
            key = re.sub(r'([?&])back=[^&]*&?', r'\1', path).rstrip('?&')
            if key in seen:
                continue
            seen.add(key)
            response = self.client.get(path, follow_redirects=True)
            if response.status_code != 200 or 'text/html' not in response.content_type:
                continue
            page = response.get_data(as_text=True)
            found = iso_dates(page)
            if found:
                problems[urlsplit(path).path] = found[:3]
            for _, href in anchors(page):
                target = href.split('#')[0]
                parts = urlsplit(target)
                if target.startswith('/') and not target.startswith('//') and not parts.netloc and not SKIPPED.search(parts.path):
                    queue.append(target)
        self.assertGreater(len(seen), 120)
        self.maxDiff = None
        self.assertEqual(problems, {})


if __name__ == '__main__':
    unittest.main()
