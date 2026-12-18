"""The line above the page title: one form on every page (docs/SEITENREGELN.md, rule «Pfad»).

Main pages of the menu have no path; every other page has exactly one, built by ``page_path`` and
starting at the menu entry highlighted on that page. No kicker line inside the page content.
The guard walks every linked GET page of a synthetic instance (same data as the date guard).
Synthetic data only (invented names, ``example.invalid``); no Outlook and no mail is used.
"""
import re
import tempfile
import unittest
from collections import deque
from urllib.parse import urlsplit

from tests.test_date_format import SKIPPED, VisibleDatesTest, visible_text
from tests.test_navigation import anchors

MAIN = re.compile(r'<main\b.*?</main>', re.S)
MENU = re.compile(r'<nav class="workspace-nav".*?</nav>', re.S)
PATH = re.compile(r'<nav class="breadcrumb"[^>]*>(.*?)</nav>', re.S)


def text(fragment):
    return ' '.join(visible_text(fragment).split())


def highlighted(page):
    """``(label, kind)`` of the menu entry marked on a page: kind ``page`` for the menu page itself."""
    menu = MENU.search(page)
    if not menu:
        return None
    for attributes, inner in re.findall(r'<a\b([^>]*)>(.*?)</a>', menu.group(0), re.S):
        current = re.search(r'aria-current="([^"]+)"', attributes)
        if current:
            return text(inner), current.group(1)
    return None


def path_problem(page):
    """What is wrong with the line above the title of one page, or None."""
    main = MAIN.search(page)
    if not main or '<h1' not in main.group(0):
        return None
    content = main.group(0)
    if 'class="kicker' in content:
        return 'kicker in content: ' + text(re.search(r'class="kicker[^>]*>(.*?)</', content, re.S).group(1))
    title = text(re.search(r'<h1\b[^>]*>(.*?)</h1>', content, re.S).group(1))
    if title == 'Das hat nicht geklappt':  # the error page stands outside the menu
        return None
    paths = PATH.findall(content)
    entry = highlighted(page)
    # «Administration» is listed below the menu for system administrators only; without login it is hidden,
    # so its page and the pages beneath it highlight nothing.
    if entry is None and title == 'Administration':
        entry = ('Administration', 'page')
    elif entry is None and paths:
        entry = ('Administration', 'true')
    if entry is None:
        return f'no menu entry highlighted ({title})'
    label, kind = entry
    if kind == 'page':
        return f'main page «{label}» with a path: {text(paths[0])}' if paths else None
    if len(paths) != 1:
        return f'{len(paths)} paths, expected one starting at «{label}» ({title})'
    trail = re.search(r'<span class="breadcrumb__trail">(.*)', paths[0], re.S)
    if not trail:
        return 'path not built by page_path: ' + text(paths[0])
    first = re.search(r'<(a|span)\b[^>]*>(.*?)</\1>', trail.group(1), re.S)
    if text(first.group(2)) != label:
        return f'path starts at «{text(first.group(2))}», menu shows «{label}»: {text(paths[0])}'
    return None


class PagePathMacroTest(unittest.TestCase):
    def setUp(self):
        from webapp import create_app
        self.root = tempfile.TemporaryDirectory()
        self.app = create_app({'TESTING': True, 'SECRET_KEY': 'x', 'DATABASE': self.root.name + '/db.sqlite3'},
                              instance_path=self.root.name)

    def tearDown(self):
        self.root.cleanup()

    def render(self, call):
        return self.app.jinja_env.from_string("{% from '_bausteine.html' import page_path %}" + call).render()

    def test_last_step_is_this_page_and_never_a_link(self):
        html = self.render("{{ page_path([('Durchlauf', '/durchlauf'), ('Versand', '/versand'), ('Erneut zustellen', '/x')]) }}")
        self.assertIn('<nav class="breadcrumb" aria-label="Pfad">', html)
        self.assertIn('<a href="/durchlauf">Durchlauf</a>', html)
        self.assertIn('<a href="/versand">Versand</a>', html)
        self.assertIn('<span aria-current="page">Erneut zustellen</span>', html)
        self.assertNotIn('href="/x"', html)
        self.assertEqual(html.count('<span class="breadcrumb__sep" aria-hidden="true">/</span>'), 2)
        self.assertNotIn('Zurück', html)

    def test_back_only_when_given_and_not_already_a_step(self):
        html = self.render("{{ page_path([('Personen', '/personen'), ('Akte', '')], back='/personen?q=Meier') }}")
        self.assertIn('<a class="breadcrumb__back" href="/personen?q=Meier">← Zurück</a>', html)
        self.assertLess(html.index('← Zurück'), html.index('Personen'))
        html = self.render("{{ page_path([('Personen', '/personen'), ('Akte', '')], back='/personen') }}")
        self.assertNotIn('Zurück', html)

    def test_guard_finds_kicker_missing_and_wrong_path(self):
        menu = ('<nav class="workspace-nav"><a href="/heute">Heute</a>'
                '<a href="/durchlauf" class="is-active" aria-current="%s">Durchlauf</a></nav>')
        page = lambda current, body: menu % current + '<main>' + body + '</main>'
        path = ('<nav class="breadcrumb" aria-label="Pfad"><span class="breadcrumb__trail"><a href="/durchlauf">%s</a>'
                '<span class="breadcrumb__sep" aria-hidden="true">/</span><span aria-current="page">Versand</span></span></nav>')
        self.assertIsNone(path_problem(page('true', path % 'Durchlauf' + '<h1>Versand</h1>')))
        self.assertIsNone(path_problem(page('page', '<h1>Durchlauf</h1>')))
        self.assertIn('kicker', path_problem(page('true', path % 'Durchlauf' + '<p class="kicker">X</p><h1>V</h1>')))
        self.assertIn('0 paths', path_problem(page('true', '<h1>Versand</h1>')))
        self.assertIn('main page', path_problem(page('page', path % 'Durchlauf' + '<h1>Durchlauf</h1>')))
        self.assertIn('starts at «Heute»', path_problem(page('true', path % 'Heute' + '<h1>Versand</h1>')))


class PagePathTemplatesTest(unittest.TestCase):
    """Pages the crawler does not reach (results of a POST, older page forms): checked in the templates."""
    # Main pages of the menu and pages outside it (login, first account, password, error, practice start).
    WITHOUT_PATH = {'hr/start.html', 'hr/cycle_plan.html', 'intake/index.html', 'returns.html', 'hr/data.html',
                    'help.html', 'setup_guide.html', 'administration.html', 'auth/login.html', 'auth/setup.html',
                    'auth/password_change.html', 'operation_error.html', 'uebung/index.html'}
    FIRST_STEP = re.compile(r"page_path\(\[(area_crumb\(active_nav[,)]|\('Übung', url_for\('uebung\.index'\)\))")

    def test_every_other_page_template_has_one_path_from_its_menu_area(self):
        from pathlib import Path
        problems = {}
        for root in (Path('webapp/templates'), Path('uebung/templates')):
            for path in root.rglob('*.html'):
                name = path.relative_to(root).as_posix()
                source = path.read_text(encoding='utf-8')
                if '<h1' not in source:
                    continue
                if 'class="kicker' in source or 'class="breadcrumb' in source:
                    problems[name] = 'kicker or hand-made path'
                elif name in self.WITHOUT_PATH:
                    if 'page_path(' in source:
                        problems[name] = 'main page with a path'
                elif (source.count('page_path(') != source.count('<h1')  # one per page form of the template
                      or len(self.FIRST_STEP.findall(source)) != source.count('page_path(')):
                    problems[name] = 'not one page_path per title, starting at the menu area'
        self.assertEqual(problems, {})


class PagePathGuardTest(unittest.TestCase):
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

    def test_one_path_form_on_every_linked_page(self):
        doc = self.data()
        from webapp.navigation import AREAS
        with self.app.test_request_context():
            from flask import url_for
            seeds = [url_for(endpoint) for _, endpoint, _ in AREAS]
            seeds += [url_for('main.help_page'), url_for('main.setup_guide'), url_for('main.administration')]
        seeds += [f'/mitarbeitende/{self.person()}', '/mitarbeitende/111116', '/mitarbeitende/111113',
                  f'/arbeit/dialogteile/{self.case_id}/review', f'/arbeit/dialogteile/{self.case_id}/outlook',
                  f'/arbeit/ruecklaeufe/{doc}', f'/mitarbeitende/{self.person()}?verlauf=1',
                  '/suche?q=a', '/arbeit/erinnern', f'/arbeit/erinnern?cycle_id={self.cycle_id}']
        seen, queue, problems, checked = set(), deque(seeds), {}, 0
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
            found = path_problem(page)
            checked += 1
            if found:
                problems.setdefault(urlsplit(path).path, found)
            for _, href in anchors(page):
                target = href.split('#')[0]
                parts = urlsplit(target)
                if target.startswith('/') and not target.startswith('//') and not parts.netloc and not SKIPPED.search(parts.path):
                    queue.append(target)
        self.assertGreater(checked, 120)
        self.maxDiff = None
        self.assertEqual(problems, {})


if __name__ == '__main__':
    unittest.main()
