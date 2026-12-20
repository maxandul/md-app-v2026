"""The former case and reporting-line pages are gone: documents on the part, redirects, no dead forms.

Synthetic data only (invented names, ``example.invalid``); no Outlook and no mail is used.
"""
import json
import re
import unittest
from collections import deque
from urllib.parse import parse_qs, urlencode, urlsplit

from tests import test_person_file as file_fixtures
from tests.test_navigation import anchors

OLD_CASE_LINK = re.compile(r'/cycles/\d+/cases/[^/"?#]+(?:["?#]|$)')
OLD_MANAGER_LINK = re.compile(r'/cycles/\d+/managers/')
# Pages another change owns; their links are left as they are.
NOT_CHECKED = re.compile(r'^/(?:cycles/\d+)?$')
SKIPPED = re.compile(r'/(?:download|original|logout)\b|\.(?:docx|pdf|zip|csv|xlsx)$|/export')


class LegacyCasePagesTest(unittest.TestCase):
    setUp = file_fixtures.PersonFileTest.setUp
    tearDown = file_fixtures.PersonFileTest.tearDown
    imported = file_fixtures.PersonFileTest.imported
    current = file_fixtures.PersonFileTest.current
    publish = file_fixtures.PersonFileTest.publish
    page = file_fixtures.PersonFileTest.page
    person = file_fixtures.PersonFileTest.person
    section = file_fixtures.PersonFileTest.section
    stage = file_fixtures.PersonFileTest.stage
    confirm = file_fixtures.PersonFileTest.confirm
    generate = file_fixtures.PersonFileTest.generate
    ready = file_fixtures.PersonFileTest.ready

    def part_page(self, kind='review', **query):
        return self.page(f'/arbeit/dialogteile/{self.case_id}/{kind}', **query)

    def documents_section(self, html):
        start = html.index('id="dokumente"')
        return html[start:html.index('</section>', start)]

    def snapshot(self):
        """Rows of the tables the removed forms used to change."""
        tables = ('official_documents', 'case_corrections', 'dialog_cases', 'word_person_corrections')
        return {t: [tuple(r) for r in self.db.execute(f'SELECT * FROM {t} ORDER BY rowid')] for t in tables}

    def older_version(self, doc, reason='Unterschrift fehlte in der ersten Fassung'):
        """Turn the imported version ``doc`` into the replacement of an older, synthetic version."""
        row = dict(self.db.execute('SELECT * FROM official_documents WHERE id=?', (doc,)).fetchone())
        with self.db:
            for key in ('id', 'replaces_document_id'):
                row.pop(key)
            row.update(is_current=0, sha256='0' * 64, original_filename='rueckblick-erste-fassung.pdf',
                       received_at='2026-01-05T09:00:00+01:00', replaced_at='2026-01-20T09:00:00+01:00')
            older = self.db.execute(f'INSERT INTO official_documents ({",".join(row)}) VALUES ({",".join("?" for _ in row)})',
                                    list(row.values())).lastrowid
            self.db.execute('UPDATE official_documents SET replaces_document_id=?,replacement_reason=? WHERE id=?',
                            (older, reason, doc))
        return older

    def not_conducted(self):
        """A confirmation «not conducted» for the whole conversation."""
        case = self.db.execute('SELECT cycle_id,employee_pn,manager_pn FROM dialog_cases WHERE case_id=?', (self.case_id,)).fetchone()
        with self.db:
            return self.db.execute('''INSERT INTO official_documents(case_id,cycle_id,employee_pn,manager_pn,document_kind,variant,
                original_filename,stored_path,sha256,received_at,data_block_json)
                VALUES (?,?,?,?,'no_md','administrative','bestaetigung.pdf','/nicht/vorhanden.pdf',?,'2026-02-02T10:00:00+01:00',?)''',
                (self.case_id, *case, '1' * 64, json.dumps({'conducted': 'nein', 'no_md_reason': 'Austritt vor dem Gespräch'}))).lastrowid

    def declined_incoming(self, kind='review'):
        reviewed = {'_intake_decision': {'action': 'expect_current'}, 'data': {'document_kind': kind}}
        with self.db:
            return self.db.execute('''INSERT INTO word_pdf_imports(original_filename,stored_path,sha256,parsed_json,reviewed_json,
                status,case_id,review_note,created_at) VALUES ('rueckblick-entwurf.pdf','/nicht/vorhanden.pdf',?,'{}',?,'pending',?,
                'Ältere Fassung eingereicht','2026-01-25T08:00:00+01:00')''', ('2' * 64, json.dumps(reviewed), self.case_id)).lastrowid

    # -- documents on the part ---------------------------------------------

    def test_part_shows_current_and_replaced_versions_with_original(self):
        doc, _ = self.imported()
        older = self.older_version(doc)
        incoming = self.declined_incoming()
        docs = self.documents_section(self.part_page())
        self.assertIn('<th>Dokument</th><th>Eingang</th><th>Stand</th><th>Aktion</th>', docs)
        self.assertLess(docs.index(f'/documents/{doc}/original'), docs.index(f'/documents/{older}/original'))  # current first
        self.assertEqual(docs.count('>Original öffnen</a>'), 2)
        self.assertIn('Aktuell', docs)
        self.assertIn('Ersetzt', docs)
        self.assertIn('Ersetzt die frühere Version: Unterschrift fehlte in der ersten Fassung', docs)
        self.assertIn('05.01.2026', docs)
        # The checksums are technical details: folded under «Verlauf und Details», one per version.
        page = self.part_page()
        sums = page[page.index('id="pruefsummen"'):]
        self.assertEqual(sums.count('<summary>Prüfsumme</summary>'), 2)
        self.assertIn(f'href="/arbeit/ruecklaeufe/{doc}?back=', docs)  # the current return can be opened
        self.assertIn('Eingereichtes Dokument nicht übernommen', docs)
        self.assertIn(f'href="/word-pdf-imports/{incoming}"', docs)
        self.assertIn('25.01.2026', docs)
        self.assertNotIn('ß', docs)
        # The original stays behind the same route as before.
        self.assertEqual(self.client.get(f'/documents/{doc}/original').status_code, 200)

    def test_not_conducted_confirmation_belongs_to_both_parts(self):
        self.not_conducted()
        for kind in ('review', 'outlook'):
            docs = self.documents_section(self.part_page(kind))
            self.assertIn('Bestätigung «nicht durchgeführt»', docs)
            self.assertIn('Nicht durchgeführt: Austritt vor dem Gespräch', docs)

    def test_part_without_documents_has_no_section(self):
        html = self.part_page()
        self.assertNotIn('id="dokumente"', html)
        self.assertNotIn('Original öffnen', html)

    def test_open_part_names_the_deadline_and_says_when_it_is_overdue(self):
        file_fixtures.send_everything(self.db, self.cycle_id)  # dispatched: the part waits for the manager
        def due(value):
            self.db.execute("UPDATE document_obligations SET due_date=? WHERE document_kind='review'", (value,))
            self.db.commit()
        due('2999-01-31')
        html = self.part_page()
        self.assertIn('<span class="state-tag state-tag--open">Offen · Frist 31.01.2999</span>', html)
        self.assertIn('Gewartet wird auf das ausgefüllte PDF', html)
        due('2000-01-31')
        html = self.part_page()
        self.assertIn('<span class="state-tag state-tag--warning">Überfällig seit 31.01.2000</span>', html)
        self.assertIn('ist seit 31.01.2000 überfällig', html)
        self.assertNotIn('Gewartet wird auf das ausgefüllte PDF', html)

    def test_file_link_documents_leads_to_the_section(self):
        doc, _ = self.imported()
        pn = self.person()
        links = [href for text, href in anchors(self.section(self.page(f'/mitarbeitende/{pn}'), 'rueckblicke')) if text == 'Dokumente']
        self.assertEqual(len(links), 1)  # only the review has a document; the outlook offers no empty section
        review = links[0]
        self.assertIn('/review?', review)
        self.assertTrue(review.startswith(f'/arbeit/dialogteile/{self.case_id}/review?back=/mitarbeitende/{pn}'))
        self.assertTrue(review.endswith('#dokumente'))
        self.assertIn(f'/documents/{doc}/original', self.documents_section(self.page(review.split('#')[0])))

    def test_file_offers_documents_only_where_the_section_exists(self):
        pn = self.person()

        def kinds():
            section = self.section(self.page(f'/mitarbeitende/{pn}'), 'rueckblicke')
            return sorted(href.split('?')[0].rsplit('/', 1)[1] for text, href in anchors(section) if text == 'Dokumente')

        self.assertEqual(kinds(), [])
        self.declined_incoming('outlook')  # a declined submission is shown on its part
        self.assertEqual(kinds(), ['outlook'])
        self.assertIn('id="dokumente"', self.part_page('outlook'))
        self.not_conducted()  # the confirmation belongs to both parts
        self.assertEqual(kinds(), ['outlook', 'review'])

    def test_part_of_a_manual_conversation_shows_the_saved_form_unit(self):
        from webapp.services.dialog_events import create_manual_event
        unit = self.db.execute("SELECT org_unit FROM employees WHERE pn='111118'").fetchone()[0]
        key = create_manual_event(self.db, employee_pn='111113', assignment_number='1', manager_pn='111118',
                                  event_type='interim', required_scope='review_only', review_year=2025,
                                  period_start='2025-01-01', period_end='2025-08-31', reason='Stellvertretung bei Vakanz',
                                  form_org_source='manager')
        case = self.db.execute('SELECT legacy_case_id FROM dialog_events WHERE event_id=?', (key,)).fetchone()[0]
        with self.db:
            self.db.execute("UPDATE employees SET org_unit='Später geändert' WHERE pn='111118'")
        head = self.page(f'/arbeit/dialogteile/{case}/review').split('</section>', 1)[0]
        self.assertIn(f'<dt>OE</dt><dd>{unit}</dd>', head)  # saved, not the later master data
        self.assertNotIn('Später geändert', head)

    # -- redirects of the former pages ---------------------------------------

    def test_former_case_page_leads_to_the_file(self):
        pn = self.person()
        response = self.client.get(f'/cycles/{self.cycle_id}/cases/{self.case_id}')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, f'/mitarbeitende/{pn}#rueckblicke')
        back = '/arbeit/dialogteile?state=open'
        response = self.client.get(f'/cycles/{self.cycle_id}/cases/{self.case_id}?' + urlencode({'back': back}))
        self.assertEqual(urlsplit(response.location).path, f'/mitarbeitende/{pn}')
        self.assertIn(f'<a class="breadcrumb__back" href="{back.replace("&", "&amp;")}">← Zurück</a>', self.page(response.location.split('#')[0]))
        self.assertEqual(self.client.get(f'/cycles/{self.cycle_id}/cases/erfunden-000').status_code, 404)
        self.assertEqual(self.client.get(f'/cycles/{self.cycle_id + 99}/cases/{self.case_id}').status_code, 404)

    def test_former_reporting_line_leads_to_the_team(self):
        response = self.client.get(f'/cycles/{self.cycle_id}/managers/111116')
        self.assertEqual((response.status_code, response.location), (302, '/mitarbeitende/111116#team'))
        response = self.client.get(f'/cycles/{self.cycle_id}/managers/111116?back=/versand')
        self.assertEqual(response.location, '/mitarbeitende/111116?back=/versand#team')
        self.assertIn('id="team"', self.page('/mitarbeitende/111116'))

    def test_no_page_links_to_the_former_pages(self):
        doc, _ = self.imported()
        self.declined_incoming('outlook')
        seen, queue, problems = set(), deque(['/start', f'/mitarbeitende/{self.person()}', '/mitarbeitende/111116',
                                              f'/arbeit/dialogteile/{self.case_id}/review', f'/arbeit/ruecklaeufe/{doc}']), []
        while queue and len(seen) < 250:
            path = queue.popleft()
            key = re.sub(r'([?&])back=[^&]*&?', r'\1', path).rstrip('?&')  # the same page from elsewhere
            if key in seen:
                continue
            seen.add(key)
            response = self.client.get(path)
            if response.status_code != 200 or 'text/html' not in response.content_type:
                continue
            came_from = parse_qs(urlsplit(path).query).get('back', [''])[0]
            for _, href in anchors(response.get_data(as_text=True)):
                if href == came_from:
                    continue  # «Zurück» to the page the crawl came from
                target_path = urlsplit(href).path  # a «back» value is the page the crawl came from
                if OLD_CASE_LINK.search(target_path + '"') or OLD_MANAGER_LINK.search(target_path):
                    problems.append((path, href))
                starts_recreation = target_path.endswith('/word-correction') and not urlsplit(href).fragment.startswith('correction-')
                if starts_recreation and not re.match(r'/(?:mitarbeitende/\d+|cycles/\d+/cases/[^/]+/word-correction)$', urlsplit(path).path):
                    problems.append((path, href))  # only an existing single output is linked from elsewhere
                target = href.split('#')[0]
                parts = urlsplit(target)
                if (target.startswith('/') and not target.startswith('//') and not parts.netloc
                        and not NOT_CHECKED.match(parts.path) and not SKIPPED.search(parts.path)):
                    queue.append(target)
        self.assertGreater(len(seen), 30)
        self.maxDiff = None
        self.assertEqual(problems, [])

    # -- removed forms -----------------------------------------------------

    def test_removed_forms_answer_not_found_and_change_nothing(self):
        doc, _ = self.imported()
        before = self.snapshot()
        for path, data in (
                (f'/cycles/{self.cycle_id}/cases/{self.case_id}/correction',
                 {'field_name': 'dialog_date', 'new_value': '2026-01-15', 'reason': 'Am Original abgelesen'}),
                (f'/cycles/{self.cycle_id}/cases/{self.case_id}/replacement-pdf', {'replacement_reason': 'Neue Fassung'}),
                (f'/documents/{doc}/signature-checked', {'checked': 'yes'}),
                (f'/cases/{self.case_id}/scans/review', {'scan_checked': 'yes'})):
            with self.subTest(path=path):
                response = self.client.post(path, data={'csrf_token': self.csrf, **data})
                self.assertIn(response.status_code, (404, 405))
        self.assertEqual(self.snapshot(), before)

    def test_deadline_form_of_the_cycle_refuses_single_parts(self):
        before = self.db.execute('SELECT COUNT(*) FROM deadline_changes').fetchone()[0]
        for scope in ('case', 'manager', ''):
            response = self.client.post(f'/cycles/{self.cycle_id}/deadlines', data={
                'csrf_token': self.csrf, 'scope': scope, 'case_id': self.case_id, 'manager_pn': '111116',
                'document_kind': 'review', 'new_due_date': '2026-03-31', 'reason': 'Ferien'})
            self.assertEqual(response.status_code, 400, scope)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM deadline_changes').fetchone()[0], before)

    # -- single recreation of documents --------------------------------------

    def test_recreation_is_an_action_of_the_file_and_returns_there(self):
        pn = self.person()
        actions = [href for text, href in anchors(self.section(self.page(f'/mitarbeitende/{pn}'), 'weitere-aktionen'))
                   if text == 'Unterlagen neu erstellen']
        url = f'/cycles/{self.cycle_id}/cases/{self.case_id}/word-correction'
        # One action per open review or outlook, each with its own part preselected.
        self.assertEqual(sorted((urlsplit(href).path, parse_qs(urlsplit(href).query)['kind'][0]) for href in actions),
                         [(url, 'outlook'), (url, 'review')])
        html = self.page(url)
        self.assertIn(f'<a class="breadcrumb__back" href="/mitarbeitende/{pn}#rueckblicke">← Zurück</a>', html)
        for elsewhere in (f'/arbeit/dialogteile/{self.case_id}/review', f'/arbeit/dialogteile/{self.case_id}/outlook',
                          '/arbeit/dialogteile', '/start'):
            self.assertNotIn('word-correction', self.page(elsewhere), elsewhere)
        response = self.client.post(url, data={'csrf_token': self.csrf, 'kind': ['review']})
        self.assertEqual(response.status_code, 302)
        self.assertIn('word-correction', response.location)  # files and message are checked on the page first
        correction = self.db.execute('SELECT id FROM word_person_corrections WHERE case_id=?', (self.case_id,)).fetchone()[0]
        with self.db:  # the draft as Outlook would have left it; no Outlook in tests
            self.db.execute("UPDATE word_person_corrections SET status='draft_created' WHERE id=?", (correction,))
        response = self.client.post(f'/word-corrections/{correction}/action',
                                    data={'csrf_token': self.csrf, 'action': 'sent_confirmed', 'checked': 'yes'})
        self.assertEqual((response.status_code, response.location), (302, f'/mitarbeitende/{pn}#rueckblicke'))

    def test_recreation_starts_from_each_open_conversation_of_the_person(self):
        def clone(table, row, **values):
            record = dict(row); record.pop('id', None); record.update(values)
            return self.db.execute(f'INSERT INTO {table} ({",".join(record)}) VALUES ({",".join("?" for _ in record)})', list(record.values())).lastrowid
        pn = self.person()
        case = self.db.execute('SELECT * FROM dialog_cases WHERE case_id=?', (self.case_id,)).fetchone()
        event = self.db.execute('SELECT * FROM dialog_events WHERE legacy_case_id=?', (self.case_id,)).fetchone()
        cycle = self.db.execute('SELECT * FROM cycles WHERE id=?', (self.cycle_id,)).fetchone()
        with self.db:  # an earlier conversation of the same person that is still open
            earlier = clone('cycles', cycle, review_year=cycle['review_year'] - 1, outlook_year=cycle['outlook_year'] - 1)
            clone('dialog_cases', case, case_id='frueher', cycle_id=earlier)
            event_id = clone('dialog_events', event, event_id='frueher', legacy_case_id='frueher', cycle_id=earlier,
                             review_year=cycle['review_year'] - 1)
            for obligation in self.db.execute('SELECT * FROM document_obligations WHERE dialog_event_id=?', (event['id'],)).fetchall():
                clone('document_obligations', obligation, obligation_id='frueher-' + obligation['document_kind'], dialog_event_id=event_id)
            # A finished part offers no recreation.
            self.db.execute("UPDATE document_obligations SET status='complete' WHERE obligation_id='frueher-outlook'")
        section = self.section(self.page(f'/mitarbeitende/{pn}'), 'weitere-aktionen')
        actions = sorted((urlsplit(href).path, parse_qs(urlsplit(href).query)['kind'][0])
                         for text, href in anchors(section) if text == 'Unterlagen neu erstellen')
        current = f'/cycles/{self.cycle_id}/cases/{self.case_id}/word-correction'
        self.assertEqual(actions, [(current, 'outlook'), (current, 'review'), (f'/cycles/{earlier}/cases/frueher/word-correction', 'review')])
        self.assertEqual(self.client.get(f'/cycles/{earlier}/cases/frueher/word-correction?kind=review').status_code, 200)

    def test_recreation_with_open_outputs_stays_and_abort_returns_to_the_given_page(self):
        pn = self.person()
        url = f'/cycles/{self.cycle_id}/cases/{self.case_id}/word-correction'
        back = f'/mitarbeitende/{pn}?state=all'
        for kind in ('review', 'outlook'):
            self.client.post(url, data={'csrf_token': self.csrf, 'kind': [kind], 'back': back})
            with self.db:  # the draft as Outlook would have left it; no Outlook in tests
                self.db.execute("UPDATE word_person_corrections SET status='draft_created' WHERE case_id=?", (self.case_id,))
        ids = [r[0] for r in self.db.execute('SELECT id FROM word_person_corrections WHERE case_id=? ORDER BY id', (self.case_id,))]
        self.assertEqual(len(ids), 2)
        response = self.client.post(f'/word-corrections/{ids[0]}/action',
                                    data={'csrf_token': self.csrf, 'action': 'cancelled', 'checked': 'yes', 'back': back})
        self.assertTrue(urlsplit(response.location).path.endswith('/word-correction'))  # another output is still open
        response = self.client.post(f'/word-corrections/{ids[-1]}/action',
                                    data={'csrf_token': self.csrf, 'action': 'cancelled', 'checked': 'yes', 'back': back})
        self.assertEqual(response.location, back)


if __name__ == '__main__':
    unittest.main()
