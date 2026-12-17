"""A-to-Z walkthrough of a fresh installation through the real routes.

The test behaves like a browser: it loads a page, parses the real HTML form
(hidden fields and CSRF token included), submits it and follows redirects.
Only invented people and synthetic documents are used. Outlook is replaced
by a stub, so nothing leaves the test process.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import html
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

import pandas as pd

from webapp import create_app
from webapp.adapters import outlook
from webapp.db import get_db
from webapp.organisation import DEFAULTS
from tests.e2_pdf_factory import form_pdf
from tests.hr_sandbox import PEOPLE, complete_word_package
from tests.test_word_packages import synthetic_template


ADMIN_EMAIL = 'hr.test@example.invalid'
ADMIN_PASSWORD = 'Testpasswort-2026'
HR_MAILBOX = 'hr@example.invalid'
REVIEW_YEAR = 2025
MANAGER_PN = '900101'
EMPLOYEE_PN = '900001'


# --------------------------------------------------------------------------
# Minimal browser: HTML form parsing and submission
# --------------------------------------------------------------------------

@dataclass
class Control:
    tag: str
    name: str
    kind: str = ''
    value: str = ''
    checked: bool = False
    disabled: bool = False
    form_id: str = ''
    options: list = field(default_factory=list)
    text: str = ''
    formaction: str = ''


@dataclass
class Form:
    action: str
    method: str
    enctype: str
    form_id: str
    controls: list = field(default_factory=list)

    @property
    def buttons(self):
        return [control for control in self.controls if control.kind == 'submit']

    def describe(self):
        labels = [button.text or button.value for button in self.buttons]
        return f'{self.method.upper()} {self.action or "(same page)"} buttons={labels}'


class FormParser(HTMLParser):
    """Collects forms, their controls and the visible messages of a page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self.orphans = []
        self.messages = []
        self.headings = []
        self._form = None
        self._button = None
        self._select = None
        self._option = None
        self._textarea = None
        self._message_depth = 0
        self._message_text = []
        self._heading = None

    def _add(self, control):
        if self._form is not None and not control.form_id:
            self._form.controls.append(control)
        else:
            self.orphans.append(control)

    def handle_starttag(self, tag, attrs):
        attributes = {key: (value if value is not None else '') for key, value in attrs}
        css_class = attributes.get('class', '').split()
        if self._message_depth:
            self._message_depth += 1
        elif 'message' in css_class:
            self._message_depth = 1
            self._message_text = []
        if tag in ('h1', 'h2'):
            self._heading = []
        if tag == 'form':
            self._form = Form(
                action=attributes.get('action', ''),
                method=attributes.get('method', 'get').lower(),
                enctype=attributes.get('enctype', ''),
                form_id=attributes.get('id', ''),
            )
            self.forms.append(self._form)
        elif tag == 'input':
            kind = attributes.get('type', 'text').lower()
            control = Control(
                tag='input',
                name=attributes.get('name', ''),
                kind='submit' if kind in ('submit', 'image') else kind,
                value=attributes.get('value', 'on' if kind in ('checkbox', 'radio') else ''),
                checked='checked' in attributes,
                disabled='disabled' in attributes,
                form_id=attributes.get('form', ''),
                text=attributes.get('value', ''),
                formaction=attributes.get('formaction', ''),
            )
            self._add(control)
        elif tag == 'button':
            kind = attributes.get('type', 'submit').lower()
            self._button = Control(
                tag='button',
                name=attributes.get('name', ''),
                kind='submit' if kind == 'submit' else kind,
                value=attributes.get('value', ''),
                disabled='disabled' in attributes,
                form_id=attributes.get('form', ''),
                formaction=attributes.get('formaction', ''),
            )
            self._add(self._button)
        elif tag == 'select':
            self._select = Control(
                tag='select',
                name=attributes.get('name', ''),
                kind='select-multiple' if 'multiple' in attributes else 'select',
                disabled='disabled' in attributes,
                form_id=attributes.get('form', ''),
            )
            self._add(self._select)
        elif tag == 'option' and self._select is not None:
            self._option = {
                'value': attributes.get('value'),
                'selected': 'selected' in attributes,
                'text': '',
            }
            self._select.options.append(self._option)
        elif tag == 'textarea':
            self._textarea = Control(
                tag='textarea',
                name=attributes.get('name', ''),
                kind='textarea',
                disabled='disabled' in attributes,
                form_id=attributes.get('form', ''),
            )
            self._add(self._textarea)

    def handle_endtag(self, tag):
        if self._message_depth:
            self._message_depth -= 1
            if not self._message_depth:
                self.messages.append(' '.join(''.join(self._message_text).split()))
        if tag in ('h1', 'h2') and self._heading is not None:
            self.headings.append(' '.join(''.join(self._heading).split()))
            self._heading = None
        if tag == 'form':
            self._form = None
        elif tag == 'button' and self._button is not None:
            self._button.text = ' '.join(self._button.text.split())
            self._button = None
        elif tag == 'select':
            self._select = None
        elif tag == 'option' and self._option is not None:
            if self._option['value'] is None:
                self._option['value'] = self._option['text'].strip()
            self._option = None
        elif tag == 'textarea':
            self._textarea = None

    def handle_data(self, data):
        if self._message_depth:
            self._message_text.append(data)
        if self._heading is not None:
            self._heading.append(data)
        if self._button is not None:
            self._button.text += data
        if self._option is not None:
            self._option['text'] += data
        if self._textarea is not None:
            self._textarea.value += data

    def close(self):
        super().close()
        by_id = {form.form_id: form for form in self.forms if form.form_id}
        for control in self.orphans:
            if control.form_id in by_id:
                by_id[control.form_id].controls.append(control)


@dataclass
class Page:
    url: str
    status: int
    html: str
    forms: list
    messages: list
    headings: list

    @property
    def path(self):
        return urlsplit(self.url).path


class WalkthroughBrowser:
    """Drives the Flask test client like a person with a browser would."""

    def __init__(self, client):
        self.client = client
        self.page = None
        self.step = ''

    # -- diagnostics -------------------------------------------------------

    def describe(self):
        if self.page is None:
            return 'no page loaded yet'
        lines = [
            f'page: {self.page.url} (HTTP {self.page.status})',
            f'headings: {self.page.headings[:4]}',
            f'messages: {self.page.messages[:6]}',
            'forms:',
        ]
        lines.extend('  ' + form.describe() for form in self.page.forms)
        return '\n'.join(lines)

    def fail(self, problem):
        raise AssertionError(f'Walkthrough step "{self.step}": {problem}\n{self.describe()}')

    def expect(self, condition, problem):
        if not condition:
            self.fail(problem)

    # -- navigation --------------------------------------------------------

    def _load(self, response):
        final_url = response.request.url if response.request else ''
        markup = response.get_data(as_text=True) if response.mimetype == 'text/html' else ''
        parser = FormParser()
        parser.feed(markup)
        parser.close()
        self.page = Page(
            url=final_url,
            status=response.status_code,
            html=markup,
            forms=parser.forms,
            messages=parser.messages,
            headings=parser.headings,
        )
        if response.status_code >= 400:
            self.fail(f'server answered HTTP {response.status_code}')
        return self.page

    def _request(self, method, url, **options):
        try:
            return self.client.open(url, method=method, follow_redirects=True, **options)
        except Exception as error:
            # In testing mode Flask re-raises server errors; keep the step context.
            raise AssertionError(
                f'Walkthrough step "{self.step}": {method} {url} raised '
                f'{type(error).__name__}: {error}\nlast page before the request:\n{self.describe()}'
            ) from error

    def open(self, url):
        return self._load(self._request('GET', url))

    def click(self, link_text):
        """Follow the first link whose visible text is exactly the given text, as a person would."""
        for attributes, inner in re.findall(r'<a\b([^>]*)>(.*?)</a>', self.page.html, re.S):
            label = ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', inner)).split())
            href = re.search(r'href="([^"]*)"', attributes)
            if label == link_text and href:
                return self.open(urljoin(self.page.url, html.unescape(href.group(1))))
        self.fail(f'no link labelled "{link_text}" on the page')

    def find_form(self, button_text):
        """Return the form and button whose visible label contains the text."""
        for form in self.page.forms:
            for button in form.buttons:
                if button_text in (button.text or button.value):
                    return form, button
        self.fail(f'no button labelled "{button_text}" on the page')

    def submit(self, button_text, *, fill=None, check=(), files=None):
        """Submit the form owning the button, as the browser would.

        fill: values by field name; check: checkboxes or radio buttons to
        tick, given as name or (name, value); files: {field name:
        [(filename, bytes), ...]}. Everything else keeps the value the page
        rendered, including hidden fields and the CSRF token.
        """
        form, button = self.find_form(button_text)
        fill = dict(fill or {})
        files = dict(files or {})
        wanted_checks = {item if isinstance(item, tuple) else (item, None) for item in check}
        known_names = {control.name for control in form.controls}
        for name in list(fill) + list(files) + [name for name, _ in wanted_checks]:
            self.expect(name in known_names, f'form "{button_text}" has no field "{name}"')

        data = []
        for control in form.controls:
            if not control.name or control.disabled:
                continue
            if control.kind == 'submit':
                continue
            if control.kind in ('checkbox', 'radio'):
                ticked = (
                    (control.name, control.value) in wanted_checks
                    or (control.name, None) in wanted_checks
                )
                radio_chosen_here = any(name == control.name for name, _ in wanted_checks)
                if control.kind == 'radio' and radio_chosen_here:
                    if ticked:
                        data.append((control.name, control.value))
                elif ticked or control.checked:
                    data.append((control.name, control.value))
            elif control.kind == 'file':
                for filename, content in files.get(control.name, []):
                    data.append((control.name, (BytesIO(content), filename)))
            elif control.tag == 'select':
                if control.name in fill:
                    data.append((control.name, fill[control.name]))
                    continue
                chosen = [option for option in control.options if option['selected']]
                if not chosen and control.options and control.kind == 'select':
                    chosen = control.options[:1]
                data.extend((control.name, option['value']) for option in chosen)
            else:
                data.append((control.name, fill.get(control.name, control.value)))
        if button.name:
            data.append((button.name, button.value))

        target = urljoin(self.page.url, button.formaction or form.action or self.page.url)
        if form.method != 'post':
            self.fail('only POST forms are supported by this walkthrough')
        payload = {}
        for name, value in data:
            payload.setdefault(name, []).append(value)
        response = self._request(
            'POST',
            target,
            data=payload,
            content_type='multipart/form-data' if files or 'multipart' in form.enctype else None,
            headers={'Referer': self.page.url},
        )
        return self._load(response)

    def text(self):
        plain = re.sub(r'<[^>]+>', ' ', self.page.html)
        return ' '.join(html.unescape(plain).split())


# --------------------------------------------------------------------------
# Synthetic input files
# --------------------------------------------------------------------------

def write_templates(root):
    template_dir = root / 'vorlagen'
    template_dir.mkdir()
    paths = {}
    for kind, prefix in (('review', 'rb'), ('outlook', 'ab'), ('probation', 'pz')):
        target = template_dir / f'{kind}.docx'
        synthetic_template(target, prefix)
        with ZipFile(target) as archive:
            xml = archive.read('word/document.xml')
        complete_word_package(target, xml)
        paths[kind] = str(target)
    return paths


def sap_export_bytes():
    rows = []
    for pn, first_name, last_name, manager in PEOPLE:
        rows.append({
            'ID_NO_ZERO': pn,
            'Rufname': first_name,
            'Nachname': last_name,
            'Austritt': None,
            'BsGrd': 100,
            'Eintritt': '2020-01-01',
            'Ende Probezeit': '2020-04-01',
            'OE Bez.': 'Testbereich A' if manager == '900101' else 'Testbereich B',
            'Dir. Vorgesetzter (PN)': manager,
            'Ans.': '1',
            'Plans. Bez.': 'Testfunktion',
            'lange ID/Nummer': pn + '@example.invalid',
            'Anredeschlüssel': 'Frau',
            'Beginn Bewilligung': None,
            'Ende Bewilligung': None,
            'Bewilligung': None,
            'Bewilligung für': None,
        })
    buffer = BytesIO()
    pd.DataFrame(rows).to_excel(buffer, index=False)
    return buffer.getvalue()


def fake_outlook(self, *args, **kwargs):
    return outlook.DraftResult(entry_id='TEST-ENTRY', encryption_flag_verified=True)


# --------------------------------------------------------------------------
# The walkthrough
# --------------------------------------------------------------------------

class EndToEndWalkthroughTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patches = [
            patch('webapp.organisation.load_organisation', return_value=dict(DEFAULTS)),
            patch.object(outlook.OutlookDraftAdapter, 'create_encrypted_draft', fake_outlook),
            patch.object(outlook.OutlookDraftAdapter, 'send_encrypted', fake_outlook),
        ]
        for active in patches:
            active.start()
            self.addCleanup(active.stop)
        settings = {
            'TESTING': True,
            'SECRET_KEY': 'walkthrough-test',
            'HR_MAILBOX_EMAIL': HR_MAILBOX,
            'WORD_TEMPLATE_PATHS': write_templates(self.root),
        }
        self.app = create_app(settings, instance_path=str(self.root / 'instance'))
        self.browser = WalkthroughBrowser(self.app.test_client())

    def query(self, sql, parameters=()):
        with self.app.app_context():
            return get_db().execute(sql, parameters).fetchall()

    def scalar(self, sql, parameters=()):
        return self.query(sql, parameters)[0][0]

    def test_fresh_installation_from_account_to_year_end(self):
        browser = self.browser

        browser.step = '1 first visit and account setup'
        page = browser.open('/')
        browser.expect(page.path == '/auth/setup', 'the first visit must lead to the account setup')
        page = browser.submit('Konto erstellen', fill={
            'email': ADMIN_EMAIL,
            'password': ADMIN_PASSWORD,
            'confirmation': ADMIN_PASSWORD,
        })
        browser.expect(page.path == '/start', 'after the setup the signed-in start page must open')

        browser.step = '2 upload SAP export and apply master data'
        browser.click('Durchlauf')
        browser.click('Stammdaten-Abgleich')
        # The first import of a clear export is taken over by the upload itself.
        page = browser.submit('Hochladen und Eindeutiges übernehmen', files={
            'sap_file': [('SAP-Testexport.xlsx', sap_export_bytes())],
        })
        browser.expect('SAP-Testexport.xlsx' in page.headings, 'the uploaded export must be shown')
        browser.expect('Übernommen: 0 unverändert, 0 geändert, 7 neu.' in browser.text(),
                       'the upload must report all seven people as taken over')
        employee_count = self.scalar('SELECT COUNT(*) FROM employees')
        browser.expect(employee_count == 7, f'expected 7 people after the import, found {employee_count}')

        browser.step = '3 create the cycle for the review year'
        browser.click('Durchlauf')
        page = browser.submit('Durchlauf eröffnen',
                              fill={'review_year': str(REVIEW_YEAR)})
        browser.expect(page.path == '/durchlauf', 'creating the cycle must return to the cycle page')
        cycles = self.query('SELECT id FROM cycles WHERE review_year=?', (REVIEW_YEAR,))
        browser.expect(len(cycles) == 1, f'expected one cycle for {REVIEW_YEAR}, found {len(cycles)}')
        cycle_id = cycles[0]['id']
        case_count = self.scalar('SELECT COUNT(*) FROM dialog_cases WHERE cycle_id=?', (cycle_id,))
        browser.expect(case_count == 5, f'expected 5 cases in the cycle, found {case_count}')
        browser.expect('5 Gespräche · 10 Rückblicke und Ausblicke, davon 10 offen' in browser.text(),
                       'the cycle page must report 5 conversations with 10 required reviews and outlooks')

        browser.step = '4 send everything ready of the cycle as Outlook drafts («Versand»)'
        page = browser.click('Versand')
        browser.expect(page.path == f'/arbeit/versandetappen/{cycle_id}', 'step 3 of the cycle page must open «Versand»')
        browser.expect('Bereit: 2 Führungskräfte, 10 Unterlagen' in browser.text(),
                       'the dispatch page must offer both managers with all 10 documents')
        browser.submit('Als Outlook-Entwürfe anlegen')
        packages = self.query(
            "SELECT * FROM word_dispatch_packages WHERE cycle_id=? AND discarded_at='' ORDER BY id",
            (cycle_id,),
        )
        browser.expect(len(packages) == 2, f'expected 2 Word packages, found {len(packages)}')
        package_ids = [row['id'] for row in packages if row['manager_pn'] == MANAGER_PN]
        browser.expect(len(package_ids) == 1, f'expected one package for manager {MANAGER_PN}')
        package_id = package_ids[0]
        browser.expect(Path(packages[0]['stored_path']).is_file(), 'the package file must exist')
        deliveries = self.query('SELECT * FROM word_mail_deliveries WHERE package_id=?', (package_id,))
        browser.expect(len(deliveries) == 1 and deliveries[0]['status'] == 'draft_created',
                       'the Outlook draft must be recorded for the package')
        browser.expect(deliveries[0]['outlook_entry_id'] == 'TEST-ENTRY',
                       'the draft must come from the Outlook stub, not from a real Outlook')
        browser.expect(deliveries[0]['sender_email'] == HR_MAILBOX, 'the HR mailbox must be the sender')

        browser.step = '5 confirm all drafts as sent with one confirmation'
        browser.submit('Alle 2 Entwürfe sind versendet')
        status = self.scalar('SELECT status FROM word_mail_deliveries WHERE package_id=?', (package_id,))
        browser.expect(status == 'sent_confirmed', f'the dispatch must be confirmed, status is "{status}"')

        browser.step = '6 upload a returned review PDF and confirm it'
        browser.click('Eingänge')
        pdf_path = self.root / 'rueckblick.pdf'
        form_pdf(pdf_path, kind='review', rating='Gut', pn=EMPLOYEE_PN, manager=MANAGER_PN,
                 year=REVIEW_YEAR, employee_name='Lena Meier')
        pdf_name = f'Rückblick_{REVIEW_YEAR}_Meier_Lena_{EMPLOYEE_PN}.pdf'
        page = browser.submit('Einlesen und prüfen', files={
            'word_pdf_files': [(pdf_name, pdf_path.read_bytes())],
        })
        browser.expect(page.path.startswith('/word-pdf-imports/'),
                       'a single uploaded PDF must open its review page')
        browser.submit('Geprüfte Angaben übernehmen', check=['checked'])
        documents = self.query(
            "SELECT * FROM official_documents WHERE employee_pn=? AND document_kind='review'",
            (EMPLOYEE_PN,),
        )
        browser.expect(len(documents) == 1, f'expected one official review document, found {len(documents)}')
        document_id = documents[0]['id']
        rating = json.loads(documents[0]['data_block_json']).get('rating')
        # "Gut" on the form is rating C in the application.
        browser.expect(rating == 'C', f'the overall rating must be taken over as C, found "{rating}"')

        browser.step = '7 provide the document for the personnel file'
        browser.submit('Im Personaldossier ablegen')
        document = self.query('SELECT * FROM official_documents WHERE id=?', (document_id,))[0]
        browser.expect(document['handoff_status'] == 'staged',
                       f'the document must be staged, status is "{document["handoff_status"]}"')
        handoff_root = Path(self.app.config['DOSSIER_HANDOFF_ROOT'])
        handed_over = [path for path in handoff_root.rglob('*') if path.is_file()]
        browser.expect(len(handed_over) == 1,
                       f'expected one file in the handoff folder, found {[p.name for p in handed_over]}')
        browser.expect(handed_over[0].name.endswith(f'{EMPLOYEE_PN}.pdf'),
                       f'the handoff file name must end with the personnel number: {handed_over[0].name}')

        browser.step = '8 create the SAP batch'
        browser.click('Durchlauf')
        page = browser.click('SAP-Datei')
        browser.expect(page.path == f'/abschluss-export/{cycle_id}/sap', 'step 5 of the cycle page must open the SAP file')
        browser.submit('SAP-Datei mit 1 Rückblick erstellen')
        batches = self.query('SELECT * FROM sap_export_batches WHERE cycle_id=?', (cycle_id,))
        browser.expect(len(batches) == 1, f'expected one SAP batch, found {len(batches)}')
        export_path = Path(batches[0]['stored_path'])
        browser.expect(export_path.suffix == '.xlsx' and export_path.is_file(),
                       f'the SAP file must exist as XLSX: {export_path}')
        export = pd.read_excel(export_path, dtype=str)
        browser.expect(len(export) == 1, f'the SAP file must hold exactly one data row, found {len(export)}')
        browser.expect(export.loc[0, 'PersNr'] == EMPLOYEE_PN,
                       f'wrong personnel number in the SAP file: {export.loc[0, "PersNr"]}')
        browser.expect(export.loc[0, 'Gesamtbeurteilung'] == 'C',
                       f'wrong overall rating in the SAP file: {export.loc[0, "Gesamtbeurteilung"]}')

        browser.step = '9 closing pages'
        for url in (f'/cycles/{cycle_id}/abschluss', f'/arbeit/jahresabschluss/{cycle_id}'):
            page = browser.open(url)
            browser.expect(page.status == 200 and not page.path.startswith('/auth/'),
                           f'{url} must open with HTTP 200 for the signed-in user')


if __name__ == '__main__':
    unittest.main()
