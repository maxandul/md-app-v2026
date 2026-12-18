"""Terms in the interface: HR sees one word per thing, no replaced technical terms.

The guard walks every linked GET page of a synthetic instance (same data as the date guard)
and checks the visible text, without tags, attribute values, scripts or styles.
Synthetic data only (invented names, ``example.invalid``); no Outlook and no mail is used.
"""
import re
import unittest
from collections import deque
from urllib.parse import urlsplit

from tests.test_date_format import SKIPPED, VisibleDatesTest, visible_text
from tests.test_navigation import anchors

# Replaced terms (docs/STAND_UND_PLAN.md 3.2). A word boundary in front keeps compounds
# such as «SAP-Batch» or «Export-Batch» in scope via the hyphen. «SAP-Export» named two opposite files
# (the master data file from SAP and the file for SAP); «Fassung» is «Version» or «Dokument»;
# «SAP-Abgleich» is «Stammdaten-Abgleich», a «Stapel» is named by what is sent, the mailbox is read, not scanned.
REPLACED = ('Gesprächsteil', 'Gesprächsauftrag', 'Formular-OE', 'Batch', 'Kampagne', 'Cockpit',
            'Roboter', 'RPA', 'Zielquelle', 'Zielnachreichung', 'Folgearbeit', 'Dossierübergabe',
            'Einzelausgabe', 'SAP-Export', 'Fassung', 'SAP-Abgleich', 'Stapel', 'Postfachscan')
PATTERN = re.compile(r'(?<![\w])(%s)' % '|'.join(re.escape(term) for term in REPLACED))
# Free text a person typed into the synthetic data (a reason for a change of responsibility in
# tests/test_part_consumers.py, a replacement reason and a review note in tests/test_legacy_case_pages.py),
# shown as entered. It is data, not interface text.
TYPED_BY_A_PERSON = ('Vertretung für diesen Gesprächsteil bestätigt', 'Unterschrift fehlte in der ersten Fassung',
                     'Ältere Fassung eingereicht')


def replaced_terms(page):
    text = visible_text(page)
    for typed in TYPED_BY_A_PERSON:
        text = text.replace(typed, ' ')
    found = []
    for match in PATTERN.finditer(text):
        found.append(' '.join(text[max(0, match.start() - 40):match.end() + 30].split()))
    return found


class GuardFunctionTest(unittest.TestCase):
    def test_guard_sees_text_but_not_attributes_or_compounds_of_other_words(self):
        page = ('<a href="/arbeit/dialogteile/1?batch=1" title="Batch">Rückblick</a><script>var x="Roboter"</script>'
                '<p>Der SAP-Batch liegt bereit.</p><p>RPA-Ordner</p><option>Kampagne 2026</option>')
        self.assertEqual(PATTERN.findall(visible_text(page)), ['Batch', 'RPA', 'Kampagne'])
        self.assertEqual(PATTERN.findall(visible_text('<p>Gesprächsteile und Gesprächsauftrag</p>')),
                         ['Gesprächsteil', 'Gesprächsauftrag'])
        self.assertEqual(PATTERN.findall(visible_text('<p>Batchname, Zielquellen, Kampagnenphase</p>')),
                         ['Batch', 'Zielquelle', 'Kampagne'])
        self.assertEqual(PATTERN.findall(visible_text('<p>SAP-Exportdatei und Fassungen, nicht die Zusammenfassung</p>')),
                         ['SAP-Export', 'Fassung'])


class VisibleTermsTest(unittest.TestCase):
    setUp = VisibleDatesTest.setUp
    tearDown = VisibleDatesTest.tearDown
    data = VisibleDatesTest.data
    imported = VisibleDatesTest.imported
    current = VisibleDatesTest.current
    publish = VisibleDatesTest.publish
    page = VisibleDatesTest.page
    person = VisibleDatesTest.person
    stage = VisibleDatesTest.stage
    confirm = VisibleDatesTest.confirm
    generate = VisibleDatesTest.generate
    ready = VisibleDatesTest.ready
    assign = VisibleDatesTest.assign
    older_version = VisibleDatesTest.older_version
    not_conducted = VisibleDatesTest.not_conducted
    declined_incoming = VisibleDatesTest.declined_incoming

    def test_no_replaced_term_in_visible_text_of_linked_pages(self):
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
            found = replaced_terms(page)
            if found:
                problems.setdefault(urlsplit(path).path, found[:5])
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
