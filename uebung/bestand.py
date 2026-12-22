"""Der Übungsbestand: erfundene Personen, ein Durchlauf mitten im Gang und die Dateien der Aufgaben.

Alles wird über die Service-Wege der App erzeugt (Stammdaten-Abgleich, Durchlauf,
Versand, Postfach einlesen), nicht von Hand in Tabellen geschrieben. Personalnummern
900xxx, Adressen auf ``@example.invalid``. Die Daten hängen vom Startdatum ab.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from io import BytesIO
from pathlib import Path
import uuid

import pandas as pd

from .dateien import read_bytes, write_bytes

DOMAIN = 'example.invalid'
HR_MAILBOX = 'hr-uebung@' + DOMAIN
NEW_SAP_FILE = 'Personaldaten_neu.xlsx'
NO_MANAGER = '000000'

OE_LEAD = 'Leitung Übungsamt'
OE_NORTH = 'Abteilung Nord'
OE_SOUTH = 'Abteilung Süd'
OE_WEST = 'Abteilung West'
OE_EAST = 'Fachstelle Ost'


@dataclass(frozen=True)
class Person:
    pn: str
    first: str
    last: str
    manager: str
    unit: str
    email: bool = True
    entry: str = '2019-03-01'

    @property
    def name(self) -> str:
        return f'{self.first} {self.last}'

    @property
    def address(self) -> str:
        if not self.email:
            return ''
        plain = (self.first + '.' + self.last).casefold()
        for umlaut, replacement in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue')):
            plain = plain.replace(umlaut, replacement)
        return f'{plain}@{DOMAIN}'


# Führungskräfte (feste Rollen der Aufgaben).
IDA = Person('900100', 'Ida', 'Berg', NO_MANAGER, OE_LEAD, entry='2012-04-01')
EVA = Person('900101', 'Eva', 'Sommer', IDA.pn, OE_NORTH, entry='2015-08-01')
LUCA = Person('900102', 'Luca', 'Winter', IDA.pn, OE_SOUTH, entry='2016-01-01')
NORA = Person('900103', 'Nora', 'Frei', IDA.pn, OE_WEST, entry='2017-05-01')
BEN = Person('900104', 'Ben', 'Graf', IDA.pn, OE_EAST, email=False, entry='2018-02-01')
MANAGERS = (IDA, EVA, LUCA, NORA, BEN)

LENA = Person('900001', 'Lena', 'Meier', EVA.pn, OE_NORTH)
NOAH = Person('900002', 'Noah', 'Keller', EVA.pn, OE_NORTH)
MIRA = Person('900003', 'Mira', 'Steiner', LUCA.pn, OE_SOUTH)
JONAS = Person('900004', 'Jonas', 'Weber', LUCA.pn, OE_SOUTH)
ALEX = Person('900005', 'Alex', 'Huber', LUCA.pn, OE_SOUTH)
SARA = Person('900006', 'Sara', 'Brunner', EVA.pn, OE_NORTH)
TIM = Person('900007', 'Tim', 'Roth', EVA.pn, OE_NORTH)
LAURA = Person('900008', 'Laura', 'Frey', EVA.pn, OE_NORTH)
PAUL = Person('900009', 'Paul', 'Kunz', LUCA.pn, OE_SOUTH)
ANNA = Person('900010', 'Anna', 'Vogel', LUCA.pn, OE_SOUTH)
LEA = Person('900011', 'Lea', 'Fischer', NORA.pn, OE_WEST)
DAVID = Person('900012', 'David', 'Moser', NORA.pn, OE_WEST)
JULIA = Person('900013', 'Julia', 'Baumann', NORA.pn, OE_WEST)
SIMON = Person('900014', 'Simon', 'Gerber', NORA.pn, OE_WEST)
SOFIA = Person('900015', 'Sofia', 'Zimmermann', BEN.pn, OE_EAST)
MARCO = Person('900016', 'Marco', 'Schmid', BEN.pn, OE_EAST)
ELENA = Person('900017', 'Elena', 'Wyss', BEN.pn, OE_EAST)
LUKAS = Person('900018', 'Lukas', 'Bühler', BEN.pn, OE_EAST)
CHIARA = Person('900019', 'Chiara', 'Lang', IDA.pn, OE_LEAD)
# Kommt mit dem zweiten SAP-Export dazu und wird nach dem Hauptversand in den Durchlauf aufgenommen.
NICO = Person('900020', 'Nico', 'Hofer', EVA.pn, OE_NORTH, entry='2025-04-01')
# Nur in der neuen SAP-Datei der Aufgabe 1.
NINA = Person('900199', 'Nina', 'Neu', NORA.pn, OE_WEST, entry='')

EMPLOYEES = (LENA, NOAH, MIRA, JONAS, ALEX, SARA, TIM, LAURA, PAUL, ANNA, LEA, DAVID, JULIA, SIMON,
             SOFIA, MARCO, ELENA, LUKAS, CHIARA)
FIRST_EXPORT = MANAGERS + EMPLOYEES
SECOND_EXPORT = FIRST_EXPORT + (NICO,)
EVERYONE = SECOND_EXPORT + (NINA,)

# Aufgabe 1: Veränderungen in der neuen SAP-Datei.
MISSING_IN_NEW_FILE = ELENA          # fehlt in der Datei, hat offene Gespräche: zu entscheiden
CONFLICT_IN_NEW_FILE = MARCO         # zwei widersprüchliche Zeilen: zu entscheiden
MANAGER_CHANGE = (LEA, EVA)          # Lea Fischer wechselt von Nora Frei zu Eva Sommer (Rückblicke erledigt)


def by_pn(pn: str) -> Person:
    return next(person for person in EVERYONE if person.pn == pn)


def review_year(today: date) -> int:
    """Das Rückblickjahr des Übungsdurchlaufs: ab Oktober das laufende Jahr, davor das Vorjahr."""
    return today.year if today.month >= 10 else today.year - 1


def new_entry(today: date) -> str:
    """Eintritt der neuen Person: vor rund zehn Wochen, spätestens im Oktober des Rückblickjahrs."""
    return min((today - timedelta(days=75)).replace(day=1), date(review_year(today), 10, 1)).isoformat()


def sap_row(person: Person, *, manager: str | None = None, unit: str | None = None, today: date) -> dict:
    entry = person.entry or new_entry(today)
    probation = (date.fromisoformat(entry) + timedelta(days=90)).isoformat()
    return {
        'ID_NO_ZERO': person.pn,
        'Rufname': person.first,
        'Nachname': person.last,
        'Austritt': None,
        'BsGrd': 100,
        'Eintritt': entry,
        'Ende Probezeit': probation,
        'OE Bez.': unit or person.unit,
        'Dir. Vorgesetzter (PN)': manager or person.manager,
        'Ans.': '1',
        'Plans. Bez.': 'Leitung' if person in MANAGERS else 'Fachperson',
        'lange ID/Nummer': person.address,
        'Anredeschlüssel': None,
        'Beginn Bewilligung': None,
        'Ende Bewilligung': None,
        'Bewilligung': None,
        'Bewilligung für': None,
    }


def export_bytes(rows: list[dict]) -> bytes:
    """Ein SAP-Export als XLSX im Arbeitsspeicher."""
    buffer = BytesIO()
    pd.DataFrame(rows).to_excel(buffer, index=False)
    return buffer.getvalue()


def first_export(today: date) -> list[dict]:
    return [sap_row(person, today=today) for person in FIRST_EXPORT]


def second_export(today: date) -> list[dict]:
    return [sap_row(person, today=today) for person in SECOND_EXPORT]


def new_export(today: date) -> list[dict]:
    """Die Datei der Aufgabe 1: ein vollständiger SAP-Export mit vier Veränderungen."""
    rows = []
    for person in SECOND_EXPORT + (NINA,):
        if person == MISSING_IN_NEW_FILE:
            continue
        if person == MANAGER_CHANGE[0]:
            rows.append(sap_row(person, manager=MANAGER_CHANGE[1].pn, unit=MANAGER_CHANGE[1].unit, today=today))
            continue
        rows.append(sap_row(person, today=today))
        if person == CONFLICT_IN_NEW_FILE:
            rows.append(sap_row(person, unit=OE_SOUTH, today=today))
    return rows


# --- Rückläufe ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Return:
    """Eine eingehende Mail mit einem Formular."""
    kind: str                 # review, outlook, feedback
    person: Person
    rating: str = 'Gut'
    pn: str = ''              # abweichende Personalnummer auf dem Formular
    note: str = ''
    date_typo: bool = False   # Gesprächsdatum ein Jahr zu spät (in der Zukunft): zeigt das Ersatzdatum der SAP-Datei

    @property
    def manager(self) -> Person:
        return by_pn(self.person.manager)


# Vor der Übung eingegangen und übernommen.
EARLIER_RETURNS = (
    Return('review', LENA, 'Sehr gut'), Return('outlook', LENA),
    Return('review', NOAH, 'Gut'),
    Return('review', LEA, 'Gut'), Return('outlook', LEA),
    Return('review', DAVID, 'Vorzüglich', date_typo=True), Return('outlook', DAVID),
    Return('review', EVA, 'Sehr gut'),
)

# Im Posteingang der Übung (Aufgabe 3).
INBOX_RETURNS = (
    Return('review', MIRA, 'Gut'),
    Return('review', ALEX, 'Gut', pn='900055', note='Personalnummer falsch'),
    Return('review', PAUL, '', note='Gesamtbeurteilung fehlt'),
    Return('review', ANNA, 'Genügend', note='Gesamtbeurteilung D'),
    Return('feedback', NOAH),
    Return('review', JULIA, 'Sehr gut'),
    Return('outlook', SIMON),
    Return('review', SARA, 'Gut'),
    Return('outlook', TIM),
    Return('review', CHIARA, 'Vorzüglich'),
)


# Das Gespräch fand eine Woche vor dem Eingang der Mail statt.
DIALOG_BEFORE_RECEIPT = timedelta(days=7)


def dialog_date(item: Return, received: date) -> date:
    """Gesprächsdatum auf dem Formular: vor dem Eingang und damit am Übungstag plausibel.

    Ein Formular (``date_typo``) trägt bewusst ein Datum ein Jahr später; die SAP-Datei setzt
    dafür ein Ersatzdatum und zeigt den Sammelhinweis.
    """
    day = received - DIALOG_BEFORE_RECEIPT
    return day + timedelta(days=365) if item.date_typo else day


def form_file(item: Return, review_year: int, conversation: date | None = None) -> tuple[str, bytes]:
    from .dokumente import feedback_pdf, form_pdf, pdf_bytes
    person = item.person
    if item.kind == 'feedback':
        content = pdf_bytes(lambda target: feedback_pdf(target, name=person.name, pn=item.manager.pn,
                                                        text='Mehr Zeit für Rückfragen'))
        return f'Feedback_{person.last}_{person.first}.pdf', content
    year = review_year if item.kind == 'review' else review_year + 1
    raw = conversation.strftime('%d.%m.%Y') if conversation else None
    content = pdf_bytes(lambda target: form_pdf(target, kind=item.kind, rating=item.rating, pn=item.pn or person.pn,
                                                manager=item.manager.pn, year=year, employee_name=person.name,
                                                raw_dialog_date=raw))
    label = 'Rückblick' if item.kind == 'review' else 'Ausblick'
    return f'{label}_{year}_{person.last}_{person.first}_{item.pn or person.pn}.pdf', content


def deliver(outlook, item: Return, review_year: int, received: datetime) -> None:
    name, content = form_file(item, review_year, dialog_date(item, received.date()))
    label = {'review': 'Rückblick', 'outlook': 'Ausblick', 'feedback': 'Feedback'}[item.kind]
    sender = item.manager.address or f'{item.manager.pn}@{DOMAIN}'
    outlook.deliver(sender_email=sender, subject=f'{label} {item.person.name}', received_at=received,
                    attachments=[(name, content)], body=f'Guten Tag\n\nIm Anhang der {label} von {item.person.name}.\n\nFreundliche Grüsse\n{item.manager.name}')


# --- Aufbau -------------------------------------------------------------------------------------

def deadlines(today: date) -> tuple[str, str]:
    """Frist Rückblick rund zehn Tage vorbei, Frist Ausblick rund drei Wochen voraus."""
    return (today - timedelta(days=10)).isoformat(), (today + timedelta(days=21)).isoformat()


def _take_over(db, path: Path, rows: list[dict]):
    """Einen SAP-Export einmal in den Übungsordner schreiben und über den Stammdaten-Abgleich übernehmen."""
    from webapp.services import sap_staging
    write_bytes(path, export_bytes(rows))
    read_bytes(path)  # wartet, bis die neue Datei wieder lesbar ist (Synchronisation, Virenscanner)
    batch = sap_staging.stage(db, path, original_filename=path.name)
    result = sap_staging.apply_clear(db, batch)
    if result.outcome != 'applied':
        raise RuntimeError(f'Übungsbestand: SAP-Datei {path.name} nicht übernommen ({result.outcome}).')
    return result


@contextmanager
def _dispatch_day(day: date):
    """Der Hauptversand liegt in der Übung zurück: seine Fristen waren damals noch nicht nah."""
    from webapp.services import deadlines as rule
    today, rule._today = rule._today, lambda: day
    try:
        yield
    finally:
        rule._today = today


def _send_everything_ready(app, db, cycle_id) -> None:
    from webapp.services import dispatch_runs
    run_id = dispatch_runs.start(db, cycle_id, mode='send', sender_email=HR_MAILBOX, request_key=uuid.uuid4().hex,
                                 template_paths=app.config['WORD_TEMPLATE_PATHS'])
    for _ in range(50):
        run = dispatch_runs.step(db, run_id, template_paths=app.config['WORD_TEMPLATE_PATHS'],
                                 output_dir=Path(app.config['STORAGE_ROOT']) / 'word_dispatch')
        if not run or run['finished_at']:
            break
    run = dispatch_runs.get(db, run_id)
    if not run['finished_at'] or run.get('stop_code'):
        raise RuntimeError('Übungsbestand: Der Hauptversand ist nicht vollständig durchgelaufen.')


def _scan(app, db) -> dict:
    from webapp.services.mail_intake import scan_outlook_inbox
    root = Path(app.config['STORAGE_ROOT'])
    return scan_outlook_inbox(db, mailbox_name=app.config['OUTLOOK_MAILBOX_NAME'],
                              recipient_email=app.config['HR_MAILBOX_EMAIL'],
                              target_folder=app.config['OUTLOOK_TARGET_FOLDER'],
                              inbox_dir=root / 'mail_inbox', pdf_dir=root / 'pdf_processed',
                              handoff_dir=Path(app.config['DOSSIER_HANDOFF_ROOT']))


def build(app, outlook, directory: Path, today: date) -> dict:
    """Den ganzen Bestand in der leeren Übungsdatenbank aufbauen; gibt die Eckdaten zurück."""
    from webapp.db import get_db
    from webapp.services import cycle_additions, return_decisions
    from webapp.services.cycles import create_cycle

    sources = directory / 'quellen'
    sources.mkdir()
    year = review_year(today)
    review_due, outlook_due = deadlines(today)
    with app.app_context():
        db = get_db()
        outlook.phase = 'bestand'
        return_decisions.set_mode(db, 'apply')
        # Die Übung liest das Postfach nur mit «Postfach jetzt lesen», nie im Hintergrund.
        db.execute('UPDATE mail_scan_schedule SET enabled=0 WHERE id=1')
        db.commit()
        first = _take_over(db, sources / 'Personaldaten_Stand_1.xlsx', first_export(today))
        cycle_id = create_cycle(db, review_year=year, sap_import_id=first.import_id,
                                review_due_date=review_due, outlook_due_date=outlook_due)
        with _dispatch_day(today - timedelta(days=30)):
            _send_everything_ready(app, db, cycle_id)
        # Ein Eintritt nach dem Hauptversand: die App nimmt ihn mit der Übernahme auf, seine Unterlagen
        # sind für den Nachversand bereit. Was die App nicht aufnehmen konnte, nimmt HR hier auf.
        _take_over(db, sources / 'Personaldaten_Stand_2.xlsx', second_export(today))
        keys = {candidate.key
                for candidate in cycle_additions.proposal(db, cycle_id)}
        if keys:
            cycle_additions.take_up(db, cycle_id, keys)
        received = datetime.combine(today - timedelta(days=20), time(9, 0)).astimezone()
        for index, item in enumerate(EARLIER_RETURNS):
            deliver(outlook, item, year, received + timedelta(hours=index))
        _scan(app, db)
        received = datetime.combine(today - timedelta(days=2), time(8, 0)).astimezone()
        for index, item in enumerate(INBOX_RETURNS):
            deliver(outlook, item, year, received + timedelta(minutes=37 * index))
        write_bytes(directory / NEW_SAP_FILE, export_bytes(new_export(today)))
        outlook.phase = 'uebung'
    return {'cycle_id': cycle_id, 'review_year': year, 'review_due': review_due, 'outlook_due': outlook_due}
