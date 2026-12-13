"""Trockenlauf: bisherige PDF-Rückläufe nach den neuen Regeln einordnen.

Liest die Datenbank und die gespeicherten Originale ausschliesslich lesend.
Es werden keine Migrationen ausgeführt, kein Postfach und kein Outlook
gestartet und nichts übernommen oder bereitgestellt. Geschrieben werden nur
zwei Dateien in einem eigenen Ausgabeordner:

* eine Zusammenfassung ohne Personendaten (zur Weitergabe gedacht),
* eine Detailliste mit Dateinamen (NUR LOKAL, nicht weitergeben).
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from dataclasses import dataclass, field, replace
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import dry_run_layout as layouting  # noqa: E402
from scripts import dry_run_probe as probing  # noqa: E402
from webapp.adapters.windows_ocr import Availability, SelfTestResult  # noqa: E402
from webapp.services import ocr_layout  # noqa: E402
from webapp.services import return_candidates as candidates_rule  # noqa: E402
from webapp.services import return_rules as rules  # noqa: E402
from webapp.services.word_pdf import parse_word_pdf_text  # noqa: E402
from webapp.services.word_pdf_imports import analyse_pdf  # noqa: E402

OUTPUT_FOLDER = 'trockenlauf'
MIGRATIONS = ROOT / 'webapp' / 'migrations'
REQUIRED_TABLES = ('word_pdf_imports', 'persons', 'dialog_cases', 'official_documents', 'hr_return_reviews')
HR_STATES = {
    'pending': 'offen',
    'dismissed': 'zurückgestellt',
    'imported': 'übernommen',
    'historical': 'als Zielquelle übernommen',
    'duplicate': 'als Dublette erledigt',
}
COMPARISON_LABELS = {
    'same': 'gleicher Gesprächsteil',
    'other': 'anderer Gesprächsteil',
    'none': 'kein Gesprächsteil',
}
FEEDBACK_COMPARISON_LABELS = {
    'same': 'gleiche Führungskraft und gleicher Durchlauf',
    'other_cycle': 'gleiche Führungskraft, anderer Durchlauf',
    'other_manager': 'andere Führungskraft',
    'none': 'keine Wahl (Ausnahme)',
    'not_feedback': 'nicht als Feedback erkannt',
}
SCAN_SOURCES = ('scan_readable', 'scan_unreadable')
# (label, smallest, largest); None means open-ended.
TEXT_CLASSES = (
    ('0 Zeichen', 0, 0),
    ('1–199 Zeichen', 1, 199),
    ('200–999 Zeichen', 200, 999),
    ('ab 1000 Zeichen', 1000, None),
)
PAGE_CLASSES = (
    ('1 Seite', 1, 1),
    ('2 Seiten', 2, 2),
    ('3–4 Seiten', 3, 4),
    ('5–6 Seiten', 5, 6),
    ('ab 7 Seiten', 7, None),
)
UNKNOWN_PAGES = 'unbekannt'
# Reason groups of the scan tables: (reason code or '' for the rest, column title).
SCAN_REASON_COLUMNS = (
    ('scan_no_text', 'OhneTxt'),
    ('scan_no_form', 'OhneMD'),
    ('scan_identity_unreadable', 'Person'),
    ('', 'Übrige'),
)
NAME_SPELLING = str.maketrans({'ä': 'ae', 'ö': 'oe', 'ü': 'ue'})
# OCR measurement: groups of scans read again with Windows-OCR (reason codes).
OCR_GROUPS = {
    'textless': ('scan_no_text', 'scan_no_form'),
    'identity': ('scan_identity_unreadable',),
}
OCR_GROUP_COLUMNS = {'textless': 'OhneTxt+MD', 'identity': 'Person'}
OCR_STATES = {
    'read': 'gelesen',
    'failed': 'technischer Abbruch (kein Text gelesen)',
    'original_missing': 'nicht versucht: Original fehlt',
    'file_changed': 'nicht versucht: Original verändert',
    'unavailable': 'nicht versucht: OCR nicht verfügbar',
    'stopped': 'nicht versucht: Messung vorzeitig beendet',
}
# The OCR phase stops after this many scans in a row without any read page.
MAX_OCR_FAILURES_IN_ROW = 5
SKEW_DEGREES = 1.0


class DryRunError(Exception):
    """A condition under which the dry run stops without touching anything."""


@dataclass(frozen=True)
class ScanInsight:
    """Informative observations on one scan. They never change the outcome.

    The candidate numbers stay internal; the summary only counts them.
    """

    text_length: int = 0
    page_count: int = 0
    # Rule (a): the single known number in the OCR text whose last name occurs there.
    ocr_candidate: str = ''
    ocr_candidate_alone: bool = False
    # Rule (b): the single known number in the file name whose last name occurs in the OCR text.
    filename_candidate: str = ''
    # Textless scans: a single known number in the file name, with its last name there too.
    filename_number_known: bool = False
    filename_name_matches: bool = False


@dataclass(frozen=True)
class OcrMeasurement:
    """What Windows-OCR changed for one scan. Holds no recognised text."""

    group: str
    status: str
    page_count: int = 0
    pages_read: int = 0
    pages_failed: int = 0
    pages_skipped: int = 0
    page_seconds: tuple[float, ...] = ()
    skewed_pages: int = 0
    seconds: float = 0.0
    text_length: int = 0
    # Decision of the OCR text alone, before the rules between returns.
    raw_decision: rules.Decision | None = None
    # Decision after the rules between returns (set once all scans are read).
    decision: rules.Decision | None = None
    insight: ScanInsight | None = None
    diagnoses: tuple[str, ...] = ()
    # Structure of the OCR text and candidate rules (no recognised text).
    probe: probing.TextProbe | None = None
    # Row text version of the same reading (no recognised text).
    layout: layouting.LayoutProbe | None = None


@dataclass(frozen=True)
class OcrRun:
    """Overall facts of the OCR measurement, for the summary."""

    availability: Availability
    self_test: SelfTestResult | None
    max_pages: int
    long_side: int
    seconds: float
    stopped_early: bool
    changed_others: int
    scans_accepted_after: int


@dataclass
class Entry:
    import_id: int
    filename: str
    hr_state: str
    hr_case_id: str
    hr_answer: str
    hr_document_type: str
    stored_analysis_used: bool
    decision: rules.Decision
    diagnosis: str = ''
    scan: ScanInsight | None = None
    hr_feedback_manager_pn: str = ''
    hr_feedback_cycle_id: int | None = None
    ocr: OcrMeasurement | None = None
    probe: probing.ProbeRow | None = None
    # Decisions with the row text version of the OCR scans, after the rules
    # between returns (set only with the OCR measurement).
    rows_strict: rules.Decision | None = None
    rows_r2: rules.Decision | None = None


@dataclass
class RunResult:
    summary_path: Path
    details_path: Path
    entries: list[Entry] = field(default_factory=list)


def default_instance() -> Path:
    """Same location Flask uses for the app: ``instance`` next to ``webapp``."""
    return ROOT / 'instance'


def open_read_only(database: Path) -> sqlite3.Connection:
    """Open SQLite strictly read-only, without creating side files.

    While the app runs, the write-ahead log exists and a normal read-only
    connection shares it. Without a log no writer is active; then the file is
    opened as immutable so SQLite creates no ``-wal``/``-shm`` files either.
    """
    if not database.is_file():
        raise DryRunError(f'Datenbank nicht gefunden: {database}')
    with database.open('rb') as stream:
        header = stream.read(100)
    if not header.startswith(b'SQLite format 3\x00'):
        raise DryRunError(f'Die Datei ist keine SQLite-Datenbank: {database}')
    wal_mode = len(header) > 19 and header[18] == 2
    log_present = Path(str(database) + '-wal').exists()
    uri = database.resolve().as_uri() + '?mode=ro'
    if wal_mode and not log_present:
        uri += '&immutable=1'
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA query_only = ON')
    connection.execute('PRAGMA busy_timeout = 5000')
    return connection


def expected_migrations() -> dict[str, str]:
    # Same digest as webapp.migrations.migrate (text read as UTF-8).
    return {path.stem: hashlib.sha256(path.read_text(encoding='utf-8').encode()).hexdigest()
            for path in sorted(MIGRATIONS.glob('*.sql'))}


def check_schema(db: sqlite3.Connection) -> str:
    """Stop when the database and this code are not at the same schema state."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    restart_hint = ('Bitte die MD-App einmal mit diesem Programmstand starten und wieder beenden '
                    'und den Trockenlauf danach erneut ausführen. Der Trockenlauf selbst passt nichts an.')
    if 'schema_migrations' not in tables:
        raise DryRunError('Die Datenbank hat keinen Migrationsstand (ältere Version). ' + restart_hint)
    applied = {row[0]: row[1] for row in db.execute('SELECT version, sha256 FROM schema_migrations')}
    expected = expected_migrations()
    missing = sorted(set(expected) - set(applied))
    unknown = sorted(set(applied) - set(expected))
    changed = sorted(version for version in set(expected) & set(applied) if expected[version] != applied[version])
    if missing:
        raise DryRunError('Die Datenbank ist älter als dieser Programmstand (fehlend: '
                          + ', '.join(missing) + '). ' + restart_hint)
    if unknown:
        raise DryRunError('Die Datenbank ist neuer als dieser Programmstand (unbekannt: '
                          + ', '.join(unknown) + '). Bitte den Trockenlauf mit dem aktuellen Programmstand ausführen.')
    if changed:
        raise DryRunError('Migrationsdateien weichen vom Stand der Datenbank ab ('
                          + ', '.join(changed) + '). Bitte den Programmstand prüfen.')
    absent = [name for name in REQUIRED_TABLES if name not in tables]
    if absent:
        raise DryRunError('Benötigte Tabellen fehlen: ' + ', '.join(absent) + '. ' + restart_hint)
    return max(expected) if expected else 'unbekannt'


def code_version() -> str:
    """Commit of the program files, read without starting git."""
    git = ROOT / '.git'
    try:
        if git.is_file():
            git = (ROOT / git.read_text(encoding='utf-8').split(':', 1)[1].strip()).resolve()
        common = git
        if (git / 'commondir').is_file():
            common = (git / (git / 'commondir').read_text(encoding='utf-8').strip()).resolve()
        head = (git / 'HEAD').read_text(encoding='utf-8').strip()
        if not head.startswith('ref:'):
            return head[:10]
        ref = head.split(':', 1)[1].strip()
        for base in (git, common):
            if (base / ref).is_file():
                return (base / ref).read_text(encoding='utf-8').strip()[:10]
        packed = common / 'packed-refs'
        if packed.is_file():
            for line in packed.read_text(encoding='utf-8').splitlines():
                if line.endswith(' ' + ref):
                    return line.split(' ', 1)[0][:10]
    except (OSError, IndexError, UnicodeDecodeError):
        pass
    return 'unbekannt'


class OriginalFinder:
    """Find a stored original, also when the instance folder was moved."""

    def __init__(self, storage_root: Path):
        self.storage_root = storage_root
        self._index: dict[str, Path] | None = None

    def find(self, stored_path: str) -> Path | None:
        path = Path(stored_path)
        if stored_path and path.is_file():
            return path
        name = stored_path.replace('\\', '/').rsplit('/', 1)[-1]
        if not name:
            return None
        if self._index is None:
            self._index = {}
            if self.storage_root.is_dir():
                for folder, _dirs, files in os.walk(self.storage_root):
                    for file_name in files:
                        self._index.setdefault(file_name, Path(folder) / file_name)
        return self._index.get(name)


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def _document_type_of(parsed: dict | None) -> str:
    if not parsed:
        return 'unknown'
    return rules.document_type_of(parsed.get('data', {}))


def diagnosis_of(error: BaseException) -> str:
    """Error type and code location, without the message.

    Messages can contain names or personnel numbers; the type and the place
    in the program cannot, and they are enough to find the cause.
    """
    frames = traceback.extract_tb(error.__traceback__)
    own = [frame for frame in frames if 'webapp' in Path(frame.filename).parts]
    if not own and not frames:
        return type(error).__name__
    frame = (own or frames)[-1]
    return f'{type(error).__name__} in {Path(frame.filename).name}:{frame.name}:{frame.lineno}'


def evaluate_import(db, row, finder: OriginalFinder) -> tuple[rules.Decision, bool, str, dict | None]:
    """Decision for one stored return, whether the stored analysis was used,
    the diagnosis of a technical failure (empty when there was none) and the
    analysis the decision is based on (None when there is none)."""
    try:
        stored = json.loads(row['parsed_json'] or '{}')
        if not isinstance(stored, dict) or not isinstance(stored.get('data'), dict):
            stored = None
    except ValueError:
        stored = None
    document_type = _document_type_of(stored)
    path = finder.find(row['stored_path'] or '')
    if path is None:
        if stored is None:
            return rules.decide('file_missing', document_type=document_type, sha256=row['sha256']), False, '', None
        parsed, used_stored = stored, True
    else:
        try:
            if file_digest(path) != row['sha256']:
                return rules.decide('file_changed', document_type=document_type, sha256=row['sha256']), False, '', None
            parsed = analyse_pdf(db, path, filename=row['original_filename'])
        except Exception as error:
            decision = rules.decide('file_unreadable', document_type=document_type, sha256=row['sha256'])
            return decision, False, diagnosis_of(error), None
        used_stored = False
    try:
        return rules.evaluate(db, parsed, sha256=row['sha256']), used_stored, '', parsed
    except Exception as error:
        decision = rules.decide('evaluation_error', document_type=_document_type_of(parsed), sha256=row['sha256'])
        return decision, used_stored, diagnosis_of(error), parsed


def _hr_view(db, row) -> tuple[str, str, str, str]:
    """HR's earlier decision: state, part, answer and document type."""
    state = row['status']
    if state == 'pending' and row['dismissed']:
        state = 'dismissed'
    answer = ''
    document_type = ''
    try:
        reviewed = json.loads(row['reviewed_json']) if row['reviewed_json'] else {}
        data = reviewed.get('data', {}) if isinstance(reviewed, dict) else {}
        if isinstance(data, dict):
            document_type = rules.document_type_of(data) if data.get('document_kind') else ''
            if document_type == 'review':
                answer = data.get('rating', '') if data.get('rating', '') in tuple('ABCDE') else ''
            elif document_type == 'probation_review':
                answer = data.get('employment_continues', '') if data.get('employment_continues') in ('ja', 'nein') else ''
    except ValueError:
        pass
    return state, row['case_id'] or '', answer, document_type


def name_words(value: str) -> str:
    """Lower-case words between single spaces, umlauts spelt out (ä = ae)."""
    words = re.findall(r'[^\W_]+', value.casefold().translate(NAME_SPELLING))
    return ' ' + ' '.join(words) + ' '


class PersonIndex:
    """Known personnel numbers with their last names, read once per run."""

    def __init__(self, db):
        self.last_names = {row['person_number']: name_words(row['last_name'] or '')
                           for row in db.execute('SELECT person_number, last_name FROM persons')}

    def known_numbers(self, value: str) -> list[str]:
        numbers = re.findall(r'(?<!\d)\d+(?!\d)', value)
        return list(dict.fromkeys(number for number in numbers if number in self.last_names))

    def last_name_in(self, number: str, words: str) -> bool:
        last_name = self.last_names.get(number, ' ')
        return last_name.strip() != '' and last_name in words


def scan_insight(people: PersonIndex, parsed: dict | None, filename: str) -> ScanInsight:
    """Text amount, page count and what looser identity rules would find."""
    parsed = parsed or {}
    text = ' '.join(str(parsed.get('text') or '').replace('\u00ad', '').split())
    try:
        page_count = int(parsed.get('page_count') or 0)
    except (TypeError, ValueError):
        page_count = 0
    text_words = name_words(text)
    ocr_numbers = people.known_numbers(text)
    ocr_named = [number for number in ocr_numbers if people.last_name_in(number, text_words)]
    ocr_candidate = ocr_named[0] if len(ocr_named) == 1 else ''
    file_numbers = people.known_numbers(filename)
    file_number = file_numbers[0] if len(file_numbers) == 1 else ''
    filename_candidate = file_number if file_number and people.last_name_in(file_number, text_words) else ''
    return ScanInsight(
        text_length=len(text),
        page_count=page_count,
        ocr_candidate=ocr_candidate,
        ocr_candidate_alone=bool(ocr_candidate) and len(ocr_numbers) == 1,
        filename_candidate=filename_candidate,
        filename_number_known=bool(file_number),
        filename_name_matches=bool(file_number) and people.last_name_in(file_number, name_words(filename)),
    )


def hr_feedback_choices(db) -> dict[int, tuple[str, int]]:
    """Manager and cycle HR chose for PDF returns taken over as feedback."""
    if count_table(db, 'word_feedback_submissions') is None:
        return {}
    rows = db.execute('SELECT import_id, cycle_id, manager_pn FROM word_feedback_submissions')
    return {row['import_id']: (row['manager_pn'], row['cycle_id']) for row in rows}


def comparison(entry: Entry) -> str:
    """Compare the dry-run part with HR's earlier manual choice."""
    if entry.hr_state != 'imported' or not entry.hr_case_id or entry.decision.document_type == 'feedback':
        return ''
    chosen = entry.decision.case_id if entry.decision.outcome != rules.ASSIGN else ''
    if not chosen:
        return 'none'
    return 'same' if chosen == entry.hr_case_id else 'other'


def feedback_comparison(entry: Entry) -> str:
    """Compare the dry-run manager and cycle with HR's earlier feedback choice."""
    if entry.hr_feedback_cycle_id is None:
        return ''
    decision = entry.decision
    if decision.document_type != 'feedback':
        return 'not_feedback'
    if decision.outcome == rules.ASSIGN or decision.feedback_cycle_id is None:
        return 'none'
    if decision.feedback_manager_pn != entry.hr_feedback_manager_pn:
        return 'other_manager'
    if decision.feedback_cycle_id != entry.hr_feedback_cycle_id:
        return 'other_cycle'
    return 'same'


def classify(value: int, classes) -> str:
    for label, smallest, largest in classes:
        if value >= smallest and (largest is None or value <= largest):
            return label
    return UNKNOWN_PAGES


def answer_comparison(rated: list[Entry]) -> str:
    same = sum(1 for entry in rated if entry.decision.answer == entry.hr_answer)
    missing = sum(1 for entry in rated if not entry.decision.answer)
    return (f'verglichen {len(rated)}, gleich {same}, '
            f'abweichend {len(rated) - same - missing}, im Trockenlauf nicht gelesen {missing}')


def count_table(db, name: str) -> int | None:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
        return None
    return db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]


def percent(part: int, total: int) -> str:
    return f'{part / total * 100:5.1f} %' if total else '    – '


def build_summary(entries: list[Entry], *, pairs: int, extra_counts: dict, header: dict,
                  ocr_run: OcrRun | None = None) -> str:
    total = len(entries)
    decisions = [entry.decision for entry in entries]
    outcome_counts = Counter(decision.outcome for decision in decisions)
    lines = [
        'MD-App: Trockenlauf Rückläufe nach den neuen Regeln',
        '=' * 52,
        f"Erstellt am:     {header['created']}",
        f"Code-Stand:      {header['commit']}",
        f"Schemastand:     {header['schema']}",
        f"Laufzeit:        {header['duration']}",
        f"Datenbankmodus:  {header['mode']}",
        '',
        'Diese Zusammenfassung enthält nur Zahlen: keine Namen, Personalnummern,',
        'Dateinamen, Pfade oder Texte aus Dokumenten. Es wurde nichts verändert.',
    ]
    if header.get('warning'):
        lines += ['', 'ACHTUNG: ' + header['warning']]

    compared = [entry for entry in entries if comparison(entry)]
    compare_counts = Counter(comparison(entry) for entry in compared)
    digital = [decision for decision in decisions if decision.source == 'digital']
    scans = [decision for decision in decisions if decision.source in SCAN_SOURCES]
    digital_accepted = sum(decision.outcome == rules.ACCEPTED for decision in digital)
    scans_accepted = sum(decision.outcome == rules.ACCEPTED for decision in scans)
    lines += ['', '1. Kernzahlen', '-' * 13,
              f"Ausgewertete PDF-Eingänge:                    {total:6d}",
              f"Angenommen ohne Handlung von HR:              {outcome_counts[rules.ACCEPTED]:6d}  {percent(outcome_counts[rules.ACCEPTED], total)}",
              f"  bei digitalen PDFs:                         {digital_accepted:6d} von {len(digital)}  {percent(digital_accepted, len(digital))}",
              f"  bei Scans:                                  {scans_accepted:6d} von {len(scans)}  {percent(scans_accepted, len(scans))}",
              f"Trefferquote gegenüber Handentscheiden HR:    {compare_counts['same']:6d} von {len(compared)}  {percent(compare_counts['same'], len(compared))}",
              f"Anderer Gesprächsteil als HR (Fehlzuordnung): {compare_counts['other']:6d}"]

    lines += ['', '2. Ausgang', '-' * 10]
    for outcome, label in rules.OUTCOMES.items():
        lines.append(f'{label:<40} {outcome_counts[outcome]:6d}  {percent(outcome_counts[outcome], total)}')
        if outcome == rules.ACCEPTED:
            accepted = [decision for decision in decisions if decision.outcome == rules.ACCEPTED]
            validated = sum(decision.layout_validated for decision in accepted)
            lines.append(f"{'  davon Formularlayout validiert':<40} {validated:6d}")
            lines.append(f"{'  davon Formularlayout nicht validiert':<40} {len(accepted) - validated:6d}")
            lines.append(f"{'  davon Gesprächsteil neu anzulegen':<40} {sum(d.creates_part for d in accepted):6d}")
    lines.append(f"{'Gesamt':<40} {total:6d}")

    lines += ['', '3. Dokumentart und Ausgang', '-' * 26]
    columns = list(rules.OUTCOMES)
    short = {rules.ACCEPTED: 'Angen.', rules.REQUEST: 'Nachf.', rules.ASSIGN: 'Zuord.',
             rules.SCAN_UNREADABLE: 'ScanNL', rules.DUPLICATE: 'Dubl.', rules.NOT_MD: 'KeinMD',
             rules.FILE_ERROR: 'Datei'}
    lines.append(f"{'Dokumentart':<20}" + ''.join(f'{short[c]:>8}' for c in columns) + f"{'Total':>8}")
    for document_type, label in rules.DOCUMENT_TYPES.items():
        row = Counter(d.outcome for d in decisions if d.document_type == document_type)
        lines.append(f'{label:<20}' + ''.join(f'{row[c]:>8d}' for c in columns) + f'{sum(row.values()):>8d}')
    lines.append('Legende: ' + ', '.join(f'{short[c]} = {rules.OUTCOMES[c]}' for c in columns))
    lines += ['', 'Angenommen nach Formularlayout',
              f"{'Dokumentart':<20}{'Angen.':>8}{'valid.':>8}{'n.val.':>8}"]
    for document_type, label in rules.DOCUMENT_TYPES.items():
        accepted = [d for d in decisions if d.document_type == document_type and d.outcome == rules.ACCEPTED]
        validated = sum(d.layout_validated for d in accepted)
        lines.append(f'{label:<20}{len(accepted):>8d}{validated:>8d}{len(accepted) - validated:>8d}')
    lines += ['Das Formularlayout wird nur bei digitalen Rückblicken und Ausblicken geprüft;',
              'Feedback und Scans zählen immer als «nicht validiert».']

    lines += ['', '4. Gründe', '-' * 9]
    reason_counts = Counter(decision.reason for decision in decisions)
    detail_counts = Counter(decision.detail for decision in decisions if decision.detail)
    for reason, (outcome, text) in rules.REASONS.items():
        if not reason_counts[reason]:
            continue
        lines.append(f'{reason_counts[reason]:6d}  {rules.OUTCOMES[outcome]}: {text} [{reason}]')
        detailed = 0
        for detail, (parent, detail_text) in rules.DETAILS.items():
            if parent == reason and detail_counts[detail]:
                detailed += detail_counts[detail]
                lines.append(f'        davon {detail_counts[detail]:4d}  {detail_text} [{detail}]')
        if detailed and detailed < reason_counts[reason]:
            lines.append(f'        davon {reason_counts[reason] - detailed:4d}  ohne Untercode')
    if not reason_counts:
        lines.append('     –  keine Eingänge')

    lines += ['', '5. Quelle', '-' * 9]
    source_counts = Counter(decision.source for decision in decisions)
    for source, label in rules.SOURCES.items():
        lines.append(f'{label:<40} {source_counts[source]:6d}')
    lines.append(f"{'Gesprächsteile mit PDF und Scan':<40} {pairs:6d}")
    stored = sum(entry.stored_analysis_used for entry in entries)
    lines.append(f"{'Original fehlt, gespeicherte Auswertung':<40} {stored:6d}")

    lines += ['', '6. Vergleich mit den bisherigen Handentscheiden', '-' * 47,
              'Grundlage: Rückblicke und Ausblicke, die HR bereits von Hand einem',
              'Gesprächsteil zugeordnet und übernommen hat.',
              f"{'Verglichene Eingänge':<48} {len(compared):6d}"]
    choices = {'same': 'gleichen Gesprächsteil', 'other': 'anderen Gesprächsteil', 'none': 'keinen Gesprächsteil'}
    for key, label in choices.items():
        lines.append(f'{"Trockenlauf wählt " + label:<48} {compare_counts[key]:6d}  {percent(compare_counts[key], len(compared))}')
    exception_known = sum(1 for entry in compared if comparison(entry) == 'none' and entry.decision.case_id)
    lines.append(f"{'  davon Teil erkannt, aber Ausnahme (Fassung)':<48} {exception_known:6d}")
    for document_type, title in (('review', 'Gesamtbeurteilung (Rückblick)'),
                                 ('probation_review', 'Entscheid (Probezeitrückblick)')):
        rated = [entry for entry in compared if entry.hr_answer and entry.hr_document_type == document_type]
        lines.append(f'{title}: {answer_comparison(rated)}')
        validated = [entry for entry in rated if entry.decision.layout_validated]
        not_validated = [entry for entry in rated if not entry.decision.layout_validated]
        lines.append(f'  Formularlayout validiert: {answer_comparison(validated)}')
        lines.append(f'  Formularlayout nicht validiert: {answer_comparison(not_validated)}')
    feedback_compared = [entry for entry in entries if feedback_comparison(entry)]
    feedback_counts = Counter(feedback_comparison(entry) for entry in feedback_compared)
    lines += ['', 'Feedback, das HR bereits einer Führungskraft und einem Durchlauf',
              'zugeordnet und übernommen hat:',
              f"{'Verglichene Feedback-Eingänge':<58} {len(feedback_compared):6d}"]
    for key, label in FEEDBACK_COMPARISON_LABELS.items():
        lines.append(f'{"Trockenlauf: " + label:<58} {feedback_counts[key]:6d}  '
                     f'{percent(feedback_counts[key], len(feedback_compared))}')

    lines += ['', '7. Bisheriger Stand und Ausgang im Trockenlauf', '-' * 46]
    lines.append(f"{'Bisheriger Stand':<28}" + ''.join(f'{short[c]:>8}' for c in columns) + f"{'Total':>8}")
    for state, label in HR_STATES.items():
        row = Counter(entry.decision.outcome for entry in entries if entry.hr_state == state)
        lines.append(f'{label:<28}' + ''.join(f'{row[c]:>8d}' for c in columns) + f'{sum(row.values()):>8d}')

    lines += ['', '8. Weitere Eingänge (nur gezählt, nicht ausgewertet)', '-' * 52]
    for label, value in extra_counts.items():
        lines.append(f"{label:<48} {'nicht vorhanden' if value is None else value:>6}")
    lines += ['', '9. Technische Abbrüche bei der Auswertung', '-' * 41,
              'Fehlertyp und Stelle im Programm, ohne Meldungstext. Diese Eingänge stehen oben',
              'unter «Datei fehlt oder defekt» bzw. «Automatische Auswertung nicht möglich».']
    diagnosis_counts = Counter(entry.diagnosis for entry in entries if entry.diagnosis)
    for diagnosis, count in diagnosis_counts.most_common():
        lines.append(f'{count:6d}  {diagnosis}')
    if not diagnosis_counts:
        lines.append('     –  keine')
    lines += scan_section(entries)
    if ocr_run is not None:
        lines += ocr_section(entries, ocr_run)
        lines += probing.probe_sections([entry.probe for entry in entries if entry.probe is not None])
        lines += layouting.layout_sections(entries, ocr_run.scans_accepted_after)
    lines += ['', 'Ende der Zusammenfassung.', '']
    return '\n'.join(lines)


def _scan_reason_column(decision: rules.Decision) -> str:
    named = {reason for reason, _title in SCAN_REASON_COLUMNS if reason}
    return decision.reason if decision.reason in named else ''


def _scan_table(scans: list[Entry], title: str, label_of, labels) -> list[str]:
    lines = [f'{title:<20}' + ''.join(f'{column:>8}' for _reason, column in SCAN_REASON_COLUMNS) + f"{'Total':>8}"]
    for label in labels:
        row = Counter(_scan_reason_column(entry.decision) for entry in scans if label_of(entry) == label)
        lines.append(f'{label:<20}' + ''.join(f'{row[reason]:>8d}' for reason, _column in SCAN_REASON_COLUMNS)
                     + f'{sum(row.values()):>8d}')
    return lines


def _rule_row(label: str, group: list[Entry]) -> str:
    rule_a = sum(bool(entry.scan.ocr_candidate) for entry in group)
    rule_b = sum(bool(entry.scan.filename_candidate) for entry in group)
    either = sum(bool(entry.scan.ocr_candidate or entry.scan.filename_candidate) for entry in group)
    differ = sum(bool(entry.scan.ocr_candidate and entry.scan.filename_candidate
                      and entry.scan.ocr_candidate != entry.scan.filename_candidate) for entry in group)
    return f'{label:<44}{len(group):>8d}{rule_a:>6d}{rule_b:>6d}{either:>8d}{differ:>7d}'


def scan_section(entries: list[Entry]) -> list[str]:
    """Counts only: text amount, page count and looser identity rules."""
    scans = [entry for entry in entries if entry.decision.source in SCAN_SOURCES and entry.scan]
    lines = ['', '10. Scans: Textmenge, Seitenzahl und Personenerkennung', '-' * 54,
             'Scans sind alle Eingänge der Quelle «Scan lesbar» oder «Scan nicht lesbar».',
             f"{'Scans':<48} {len(scans):6d}",
             '', 'Extrahierter Text (Zeichen, Leerraum zusammengefasst) nach Grund']
    text_labels = [label for label, _smallest, _largest in TEXT_CLASSES]
    lines += _scan_table(scans, 'Text', lambda entry: classify(entry.scan.text_length, TEXT_CLASSES), text_labels)
    lines += ['', 'Seitenzahl nach Grund']
    page_labels = [label for label, _smallest, _largest in PAGE_CLASSES] + [UNKNOWN_PAGES]
    lines += _scan_table(scans, 'Seiten', lambda entry: classify(entry.scan.page_count, PAGE_CLASSES), page_labels)
    lines.append('Legende: OhneTxt = ' + rules.REASONS['scan_no_text'][1]
                 + ', OhneMD = ' + rules.REASONS['scan_no_form'][1]
                 + ', Person = ' + rules.REASONS['scan_identity_unreadable'][1] + ', Übrige = alle anderen Gründe')

    unreadable = [entry for entry in scans if entry.decision.reason == 'scan_identity_unreadable']
    lines += ['', 'Scan: Person nicht sicher lesbar. Wäre die Person mit einer gelockerten Regel',
              'eindeutig? Nur zur Information; der Ausgang bleibt «Scan nicht lesbar».',
              '(a) genau eine Personalnummer aus dem Bestand im OCR-Text, deren',
              '    Familienname im OCR-Text vorkommt',
              '(b) genau eine Personalnummer aus dem Bestand im Dateinamen, deren',
              '    Familienname im OCR-Text vorkommt',
              f"{'Untercode':<44}{'Anzahl':>8}{'(a)':>6}{'(b)':>6}{'a o. b':>8}{'a ≠ b':>7}"]
    details = [detail for detail, (parent, _text) in rules.DETAILS.items() if parent == 'scan_identity_unreadable']
    for detail in details:
        group = [entry for entry in unreadable if entry.decision.detail == detail]
        lines.append(_rule_row(detail, group))
    without_detail = [entry for entry in unreadable if entry.decision.detail not in details]
    if without_detail:
        lines.append(_rule_row('ohne Untercode', without_detail))
    alone = sum(entry.scan.ocr_candidate_alone for entry in unreadable)
    lines += [_rule_row('Total', unreadable),
              f"{'(a) ohne weitere Personalnummer aus dem Bestand im Text':<58} {alone:6d}",
              'Spalten: a o. b = mindestens eine der beiden Regeln eindeutig;',
              'a ≠ b = beide eindeutig, aber verschiedene Personen.']

    textless = [entry for entry in scans if entry.decision.reason == 'scan_no_text']
    known = sum(entry.scan.filename_number_known for entry in textless)
    named = sum(entry.scan.filename_name_matches for entry in textless)
    lines += ['', 'Bild-PDF ohne Textebene: Hinweise im Dateinamen. Nur zur Information;',
              'der Dateiname allein gilt nicht als sichere Zuordnung.',
              f"{'Betroffene Scans':<58} {len(textless):6d}",
              f"{'Dateiname mit genau einer Personalnummer aus dem Bestand':<58} {known:6d}",
              f"{'  davon passender Familienname ebenfalls im Dateinamen':<58} {named:6d}"]
    return lines


# --- OCR measurement -------------------------------------------------------


def ocr_group(decision: rules.Decision) -> str:
    """The OCR group of a scan, or '' when it is not read again."""
    for group, reasons in OCR_GROUPS.items():
        if decision.reason in reasons:
            return group
    return ''


def ocr_diagnosis(error: BaseException) -> str:
    """Like ``diagnosis_of``, plus fixed codes: the HRESULT of a Windows error
    and the name of a missing module."""
    diagnosis = diagnosis_of(error)
    code = getattr(error, 'winerror', None)
    if isinstance(error, OSError) and isinstance(code, int) and code:
        diagnosis += f' HRESULT 0x{code & 0xFFFFFFFF:08X}'
    if isinstance(error, ImportError) and error.name:
        diagnosis += f' Modul {error.name}'
    return diagnosis


def _self_test_names(text: str) -> set[str]:
    return {' '.join(re.findall(r'\w+', name.casefold())) for name in re.findall(rules.NAME_PATTERN, text, re.I)}


def _self_test_ratings(text: str) -> list[str]:
    return re.findall(rules.SCAN_RATING_PATTERN, ' '.join(text.split()), re.I)


def _self_test_data(text: str) -> dict:
    return parse_word_pdf_text(text)['data']


# Checks of the self test: the same patterns the rules use, on the invented
# probe text of the adapter. Only "ja"/"nein" is reported.
SELF_TEST_CHECKS = {
    'Dokumentart': lambda text: _self_test_data(text).get('document_kind') == 'review',
    'Personalnummer': lambda text: _self_test_data(text).get('pn') == '4711',
    'Name': lambda text: _self_test_names(text) == {'erika beispiel'},
    'Zeitraum': lambda text: (_self_test_data(text).get('period_start'),
                              _self_test_data(text).get('period_end')) == ('2025-01-01', '2025-12-31'),
    'Beurteilung': lambda text: [rating.casefold() for rating in _self_test_ratings(text)] == ['sehr gut'],
}


def _self_test_rows(page) -> list[str]:
    return [' '.join(row.split()) for row in ocr_layout.layout_of(page).text.splitlines()]


def _self_test_rating(page) -> bool:
    layout = ocr_layout.layout_of(page)
    places = [candidates_rule.rating_place(layout, match)
              for match in ocr_layout.find_label(layout, candidates_rule.RATING_LABEL)]
    return places == [('right_one', 'C')]


# Checks on page 2 of the self test (word positions and rows). Only "ja"/"nein"
# is reported.
SELF_TEST_LAYOUT_CHECKS = {
    'Wortgeometrie vorhanden': lambda page: page is not None and page.geometry == 'words' and bool(page.words),
    'Kopf zeilenweise gelesen': lambda page: {'Name VG: Max Muster PN VG: 4712',
                                              'Ort: Musterstadt Datum: 20.01.2026'} <= set(_self_test_rows(page)),
    'Beurteilung rechts gelesen': _self_test_rating,
}


def read_scan_with_ocr(db, reader, row, group: str, finder: OriginalFinder, people: PersonIndex,
                       prober: probing.Prober | None = None,
                       layout_prober: layouting.LayoutProber | None = None) -> OcrMeasurement:
    """Read one stored scan with OCR and evaluate the text like a scanner text layer."""
    path = finder.find(row['stored_path'] or '')
    if path is None:
        return OcrMeasurement(group, 'original_missing')
    try:
        if file_digest(path) != row['sha256']:
            return OcrMeasurement(group, 'file_changed')
        reading = reader.read_pdf(path)
    except Exception as error:
        return OcrMeasurement(group, 'failed', diagnoses=('Dokument lesen: ' + ocr_diagnosis(error),))
    if reading.error is not None:
        return OcrMeasurement(group, 'failed', seconds=reading.seconds,
                              diagnoses=(f'Dokument [{reading.stage}]: {ocr_diagnosis(reading.error)}',))
    diagnoses = [f'Seite [{page.stage}]: {ocr_diagnosis(page.error)}'
                 for page in reading.pages if page.error is not None]
    facts = {
        'page_count': reading.page_count,
        'pages_read': reading.pages_read,
        'pages_failed': reading.pages_failed,
        'pages_skipped': reading.pages_skipped,
        'page_seconds': tuple(page.seconds for page in reading.pages),
        'skewed_pages': sum(1 for page in reading.pages
                            if page.text_angle is not None and abs(page.text_angle) > SKEW_DEGREES),
        'seconds': reading.seconds,
        'text_length': len(' '.join(reading.text.replace('\u00ad', '').split())),
    }
    if reading.pages and not reading.pages_read:
        return OcrMeasurement(group, 'failed', diagnoses=tuple(diagnoses), **facts)
    filename = row['original_filename'] or ''
    parsed = None
    try:
        parsed = analyse_pdf(db, path, filename=filename, recognised_text=reading.text)
        decision = rules.evaluate(db, parsed, sha256=row['sha256'])
    except Exception as error:
        decision = rules.decide('evaluation_error', document_type=_document_type_of(parsed), sha256=row['sha256'])
        diagnoses.append('Auswertung: ' + ocr_diagnosis(error))
    insight = scan_insight(people, parsed, filename)
    probe = None
    if prober is not None:
        probe = prober.probe(parsed, filename, row['sha256']) if parsed is not None else probing.TextProbe('error')
    layout = None
    if layout_prober is not None:
        # Second text version from the same reading: no second OCR pass.
        layout = layout_prober.probe(reading, path, filename, row['sha256'], parsed)
    return OcrMeasurement(group, 'read', raw_decision=decision, insight=insight, diagnoses=tuple(diagnoses),
                          probe=probe, layout=layout, **facts)


def measure_ocr(db, reader, rows, entries: list[Entry], raw_decisions: list[rules.Decision], existing,
                finder: OriginalFinder, people: PersonIndex, *, progress,
                prober: probing.Prober | None = None,
                layout_prober: layouting.LayoutProber | None = None) -> tuple[list[Entry], OcrRun]:
    """Read the selected scans with OCR and decide again; outcomes without OCR stay as they are."""
    started = time.monotonic()
    availability = reader.availability()
    self_test = None
    if availability.available:
        progress(f'Windows-OCR verfügbar (Sprache {availability.language_tag}). Selbsttest läuft ...')
        self_test = reader.self_test(SELF_TEST_CHECKS, layout_checks=SELF_TEST_LAYOUT_CHECKS)
        progress('Selbsttest ' + ('bestanden.' if self_test.passed else 'NICHT bestanden.'))
    else:
        progress(f'Windows-OCR nicht verfügbar [{availability.code}].')
    targets = [(index, group) for index, entry in enumerate(entries) if (group := ocr_group(entry.decision))]
    measurements: dict[int, OcrMeasurement] = {}
    after_raw = list(raw_decisions)
    failures_in_row = 0
    stopped = False
    if availability.available:
        progress(f'{len(targets)} Scans werden mit OCR gelesen ...')
    for number, (index, group) in enumerate(targets, 1):
        if not availability.available:
            measurement = OcrMeasurement(group, 'unavailable')
        elif stopped:
            measurement = OcrMeasurement(group, 'stopped')
        else:
            measurement = read_scan_with_ocr(db, reader, rows[index], group, finder, people, prober, layout_prober)
            failures_in_row = failures_in_row + 1 if measurement.status == 'failed' else 0
            stopped = failures_in_row >= MAX_OCR_FAILURES_IN_ROW
            progress(f'  OCR {number:4d} / {len(targets)}: {measurement.pages_read} Seiten gelesen, '
                     f'{measurement.seconds:.1f} s')
            if stopped:
                progress(f'  OCR-Messung nach {MAX_OCR_FAILURES_IN_ROW} technischen Abbrüchen in Folge beendet.')
        if measurement.raw_decision is not None:
            after_raw[index] = measurement.raw_decision
        measurements[index] = measurement
    after, _pairs = rules.resolve_batch(after_raw, existing)
    updated = list(entries)
    for index, measurement in measurements.items():
        decision = after[index] if measurement.raw_decision is not None else None
        updated[index] = replace(entries[index], ocr=replace(measurement, decision=decision))
    changed_others = sum(1 for index, entry in enumerate(entries)
                         if index not in measurements and _outcome_key(entry.decision) != _outcome_key(after[index]))
    scans_accepted_after = sum(1 for index, entry in enumerate(entries)
                               if entry.decision.source in SCAN_SOURCES and after[index].outcome == rules.ACCEPTED)
    run_facts = OcrRun(availability=availability, self_test=self_test, max_pages=getattr(reader, 'max_pages', 0),
                       long_side=reader.long_side() if availability.available else 0,
                       seconds=time.monotonic() - started, stopped_early=stopped,
                       changed_others=changed_others, scans_accepted_after=scans_accepted_after)
    return updated, run_facts


def attach_probes(entries: list[Entry], raw_decisions: list[rules.Decision],
                  layer_probes: dict[int, probing.TextProbe], existing) -> list[Entry]:
    """Combine text-layer and OCR probes per scan and resolve the outcomes with R2.

    R2 replaces strict decisions (``return_candidates.with_r2``) only in a
    separate list, so the rules between returns (pairs, versions) apply as
    well. The entries' own decisions stay unchanged.
    """
    rows: dict[int, probing.ProbeRow] = {}
    r2_raw = list(raw_decisions)
    for index, entry in enumerate(entries):
        measurement = entry.ocr
        ocr_read = measurement is not None and measurement.status == 'read'
        if ocr_read and measurement.raw_decision is not None:
            r2_raw[index] = measurement.raw_decision
        if index not in layer_probes and not ocr_read:
            continue
        strict = measurement.decision if ocr_read and measurement.decision is not None else entry.decision
        row = probing.ProbeRow(layer=layer_probes.get(index), ocr=measurement.probe if ocr_read else None,
                               ocr_read=ocr_read, strict=strict)
        if row.probe is not None:
            r2_raw[index] = candidates_rule.with_r2(r2_raw[index], row.probe.what_if)
        rows[index] = row
    resolved, _pairs = rules.resolve_batch(r2_raw, existing)
    updated = list(entries)
    for index, row in rows.items():
        row = replace(row, with_r2=resolved[index], raw_with_r2=r2_raw[index])
        if row.probe is not None and row.probe.what_if is not None:
            hr_part, hr_answer = _hr_comparison(entries[index], resolved[index])
            row = replace(row, what_if=resolved[index], hr_part=hr_part, hr_answer=hr_answer)
        updated[index] = replace(entries[index], probe=row)
    return updated


def _hr_comparison(entry: Entry, decision: rules.Decision) -> tuple[str, str]:
    """Part and rating of a what-if decision against HR's manual choice."""
    part = comparison(replace(entry, decision=decision))
    if not part or not entry.hr_answer or entry.hr_document_type not in ('review', 'probation_review'):
        return part, ''
    if not decision.answer:
        return part, 'missing'
    return part, 'same' if decision.answer == entry.hr_answer else 'differs'


def _outcome_key(decision: rules.Decision) -> tuple[str, str, str]:
    return decision.outcome, decision.reason, decision.detail


def _ocr_after_entry(entry: Entry) -> Entry:
    """The entry as it would be with the OCR decision and the OCR text insight."""
    return replace(entry, decision=entry.ocr.decision, scan=entry.ocr.insight)


def _group_row(label: str, groups: dict[str, list], value) -> str:
    counts = [value(groups[group]) for group in OCR_GROUPS]
    return f'{label:<48}' + ''.join(f'{count:>11d}' for count in counts) + f'{sum(counts):>8d}'


def _seconds(value: float) -> str:
    return f'{value:.1f} s'


def ocr_section(entries: list[Entry], run_facts: OcrRun) -> list[str]:
    """Counts only: availability, self test, effort and outcomes after OCR."""
    availability = run_facts.availability
    self_test = run_facts.self_test
    measured = [entry for entry in entries if entry.ocr is not None]
    groups = {group: [entry for entry in measured if entry.ocr.group == group] for group in OCR_GROUPS}
    read = {group: [entry for entry in members if entry.ocr.status == 'read'] for group, members in groups.items()}
    lines = ['', '11. Messung: Texterkennung mit Windows-OCR', '-' * 42,
             'Nur zur Information: Die Abschnitte 1 bis 10 gelten ohne OCR. Hier steht, was',
             'die in Windows eingebaute Texterkennung bei Scans ohne verwertbaren Text',
             '(OhneTxt, OhneMD) und bei Scans mit nicht sicher lesbarer Person (Person)',
             'ergeben würde, nach denselben Regeln. Erkannter Text wird nicht gespeichert.',
             '',
             f"{'OCR verfügbar':<34} {'ja' if availability.available else 'nein'} [{availability.code}]"]
    if availability.error is not None:
        lines.append(f"{'  Ursache':<34} {ocr_diagnosis(availability.error)}")
    lines += [f"{'OCR-Sprache':<34} {availability.language_tag or '–'}",
              f"{'Installierte OCR-Sprachen':<34} {', '.join(availability.installed_languages) or '–'}",
              f"{'Grösste Bildkante der OCR':<34} {availability.max_image_dimension or '–'} Pixel",
              f"{'Gerenderte Bildkante (lange Seite)':<34} {run_facts.long_side or '–'} Pixel",
              f"{'Obergrenze Seiten je Dokument':<34} {run_facts.max_pages}"]
    if self_test is None:
        lines.append(f"{'Selbsttest':<34} nicht ausgeführt")
    else:
        verdict = 'bestanden' if self_test.passed else 'NICHT bestanden'
        lines.append(f"{'Selbsttest':<34} {verdict} (Wörter erkannt {self_test.found_words} von "
                     f"{self_test.expected_words}, {_seconds(self_test.seconds)})")
        if self_test.checks:
            checks = ', '.join(f"{name} {'ja' if passed else 'nein'}" for name, passed in self_test.checks.items())
            lines.append(f'  Formularmuster im Testtext erkannt: {checks}')
        if self_test.layout_checks:
            checks = ', '.join(f"{name} {'ja' if passed else 'nein'}"
                               for name, passed in self_test.layout_checks.items())
            lines.append(f'  Zeilen nach Position (Testseite 2): {checks}')
        if self_test.error is not None:
            lines.append(f'  Abbruch im Selbsttest [{self_test.stage}]: {ocr_diagnosis(self_test.error)}')

    header = f"{'':<48}" + ''.join(f'{OCR_GROUP_COLUMNS[group]:>11}' for group in OCR_GROUPS) + f"{'Total':>8}"
    lines += ['', 'Umfang und Dauer', header,
              _group_row('Scans in der Messung', groups, len)]
    for status, label in OCR_STATES.items():
        lines.append(_group_row('  ' + label, groups,
                                lambda members, status=status: sum(entry.ocr.status == status for entry in members)))
    lines += [_group_row('Seiten gelesen', groups, lambda members: sum(entry.ocr.pages_read for entry in members)),
              _group_row('Seiten mit technischem Abbruch', groups,
                         lambda members: sum(entry.ocr.pages_failed for entry in members)),
              _group_row('Seiten nicht gelesen (Obergrenze)', groups,
                         lambda members: sum(entry.ocr.pages_skipped for entry in members)),
              _group_row(f'Seiten schräg erkannt (über {SKEW_DEGREES:.0f} Grad)', groups,
                         lambda members: sum(entry.ocr.skewed_pages for entry in members))]
    page_seconds = [seconds for entry in measured for seconds in entry.ocr.page_seconds]
    ocr_seconds = sum(entry.ocr.seconds for entry in measured)
    mean = sum(page_seconds) / len(page_seconds) if page_seconds else 0.0
    longest = max(page_seconds, default=0.0)
    lines += [f"{'Dauer der Messung gesamt':<48} {_seconds(run_facts.seconds):>10}",
              f"{'  davon Lesen der Scans':<48} {_seconds(ocr_seconds):>10}",
              f"{'Dauer je Seite (Mittel / Maximum)':<48} {_seconds(mean):>10} / {_seconds(longest)}"]
    if run_facts.stopped_early:
        lines.append(f'ACHTUNG: Messung nach {MAX_OCR_FAILURES_IN_ROW} technischen Abbrüchen in Folge beendet.')

    lines += ['', 'Erkannter Text der gelesenen Scans (Zeichen, Leerraum zusammengefasst)', header]
    for label, smallest, largest in TEXT_CLASSES:
        lines.append(_group_row(label, read, lambda members, label=label: sum(
            classify(entry.ocr.text_length, TEXT_CLASSES) == label for entry in members)))

    columns = list(rules.OUTCOMES)
    short = {rules.ACCEPTED: 'Angen.', rules.REQUEST: 'Nachf.', rules.ASSIGN: 'Zuord.',
             rules.SCAN_UNREADABLE: 'ScanNL', rules.DUPLICATE: 'Dubl.', rules.NOT_MD: 'KeinMD',
             rules.FILE_ERROR: 'Datei'}
    all_read = [entry for members in read.values() for entry in members]
    lines += ['', 'Ausgang vorher (ohne OCR) und nachher (mit OCR), gelesene Scans',
              f"{'Grund vorher':<28}" + ''.join(f'{short[c]:>8}' for c in columns) + f"{'Total':>8}"]
    for reasons in OCR_GROUPS.values():
        for reason in reasons:
            row = Counter(entry.ocr.decision.outcome for entry in all_read if entry.decision.reason == reason)
            lines.append(f'{reason:<28}' + ''.join(f'{row[c]:>8d}' for c in columns) + f'{sum(row.values()):>8d}')
    total_row = Counter(entry.ocr.decision.outcome for entry in all_read)
    lines.append(f"{'Total':<28}" + ''.join(f'{total_row[c]:>8d}' for c in columns) + f'{sum(total_row.values()):>8d}')
    lines.append('Abkürzungen wie in Abschnitt 3; Spalten OhneTxt+MD und Person wie in Abschnitt 10.')

    lines += ['', 'Grund nach OCR, gelesene Scans', header]
    after_reasons = Counter(entry.ocr.decision.reason for entry in all_read)
    after_details = Counter(entry.ocr.decision.detail for entry in all_read if entry.ocr.decision.detail)
    for reason, (outcome, _text) in rules.REASONS.items():
        if not after_reasons[reason]:
            continue
        lines.append(_group_row(f'{short[outcome]:<7}[{reason}]', read, lambda members, reason=reason: sum(
            entry.ocr.decision.reason == reason for entry in members)))
        for detail, (parent, _detail_text) in rules.DETAILS.items():
            if parent == reason and after_details[detail]:
                lines.append(_group_row(f'  davon [{detail}]', read, lambda members, detail=detail: sum(
                    entry.ocr.decision.detail == detail for entry in members)))
    if not all_read:
        lines.append('     –  keine gelesenen Scans')

    scans = [entry for entry in entries if entry.decision.source in SCAN_SOURCES]
    scans_before = sum(entry.decision.outcome == rules.ACCEPTED for entry in scans)
    lines += ['', 'Wirkung',
              _group_row('Durch OCR «Angenommen»', read, lambda members: sum(
                  entry.ocr.decision.outcome == rules.ACCEPTED for entry in members)),
              f"{'Scans angenommen ohne OCR':<48} {scans_before:6d} von {len(scans)}  "
              f"{percent(scans_before, len(scans))}",
              f"{'Scans angenommen mit OCR':<48} {run_facts.scans_accepted_after:6d} von {len(scans)}  "
              f"{percent(run_facts.scans_accepted_after, len(scans))}",
              f"{'Andere Eingänge mit anderem Ausgang (Paare usw.)':<48} {run_facts.changed_others:6d}"]

    after_entries = [_ocr_after_entry(entry) for entry in all_read]
    compared = [entry for entry in after_entries if comparison(entry)]
    compare_counts = Counter(comparison(entry) for entry in compared)
    lines += ['', 'Vergleich mit den Handentscheiden von HR (gelesene Scans, von HR übernommen)',
              f"{'Verglichene Scans':<48} {len(compared):6d}"]
    choices = {'same': 'gleichen Gesprächsteil', 'other': 'anderen Gesprächsteil', 'none': 'keinen Gesprächsteil'}
    for key, label in choices.items():
        share = percent(compare_counts[key], len(compared))
        lines.append(f'{"OCR wählt " + label:<48} {compare_counts[key]:6d}  {share}')
    for document_type, title in (('review', 'Gesamtbeurteilung (Rückblick)'),
                                 ('probation_review', 'Entscheid (Probezeitrückblick)')):
        rated = [entry for entry in compared if entry.hr_answer and entry.hr_document_type == document_type]
        lines.append(f'{title}: {answer_comparison(rated)}')
    feedback_compared = [entry for entry in after_entries if feedback_comparison(entry)]
    feedback_same = sum(feedback_comparison(entry) == 'same' for entry in feedback_compared)
    feedback_label = 'Feedback wie HR (Führungskraft und Durchlauf)'
    lines.append(f'{feedback_label:<48} {feedback_same:6d} von {len(feedback_compared)}')

    unreadable = [entry for entry in after_entries if entry.decision.reason == 'scan_identity_unreadable']
    lines += ['', 'Nach OCR weiterhin «Person nicht sicher lesbar»: wäre die Person mit einer',
              'gelockerten Regel eindeutig? Regeln (a) und (b) wie in Abschnitt 10, auf den OCR-Text.',
              f"{'Untercode':<44}{'Anzahl':>8}{'(a)':>6}{'(b)':>6}{'a o. b':>8}{'a ≠ b':>7}"]
    details = [detail for detail, (parent, _text) in rules.DETAILS.items() if parent == 'scan_identity_unreadable']
    for detail in details:
        lines.append(_rule_row(detail, [entry for entry in unreadable if entry.decision.detail == detail]))
    alone = sum(entry.scan.ocr_candidate_alone for entry in unreadable)
    lines += [_rule_row('Total', unreadable),
              f"{'(a) ohne weitere Personalnummer aus dem Bestand im Text':<58} {alone:6d}"]

    lines += ['', 'Technische Abbrüche der OCR (Schritt, Fehlertyp und Stelle im Programm,',
              'ohne Meldungstext). Schritte: copy/load = PDF laden, page = Seite öffnen,',
              'render = Seite als Bild, decode = Bild decodieren, recognize = Texterkennung,',
              'result = Ergebnis übernehmen.']
    diagnosis_counts = Counter(diagnosis for entry in measured for diagnosis in entry.ocr.diagnoses)
    for diagnosis, count in diagnosis_counts.most_common():
        lines.append(f'{count:6d}  {diagnosis}')
    if not diagnosis_counts:
        lines.append('     –  keine')
    return lines


def _csv_cell(value) -> str:
    text = str(value)
    # Keep Excel from interpreting a file name as a formula.
    return "'" + text if text[:1] in ('=', '+', '-', '@') else text


OCR_DETAIL_COLUMNS = ['OCR: Gruppe', 'OCR: Stand', 'OCR: Seiten gelesen', 'OCR: Zeichen', 'Ausgang nach OCR',
                      'Grund nach OCR', 'Grundcode nach OCR', 'Untercode nach OCR',
                      'Beurteilung/Entscheid nach OCR', 'OCR: Technischer Abbruch']


def _ocr_details(entry: Entry) -> list:
    measurement = entry.ocr
    if measurement is None:
        return [''] * len(OCR_DETAIL_COLUMNS)
    decision = measurement.decision
    values = [OCR_GROUP_COLUMNS[measurement.group], OCR_STATES[measurement.status],
              measurement.pages_read if measurement.status == 'read' else '',
              measurement.text_length if measurement.status == 'read' else '']
    if decision is None:
        values += ['', '', '', '', '']
    else:
        values += [decision.outcome_text, decision.reason_text, decision.reason, decision.detail, decision.answer]
    values.append(' | '.join(measurement.diagnoses))
    return values


def write_details(path: Path, entries: list[Entry], *, with_ocr: bool = False) -> None:
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, delimiter=';')
        writer.writerow(['NUR LOKAL - enthält Personendaten (Dateinamen). Nicht weitergeben, nicht per Mail versenden.'])
        writer.writerow(['ID', 'Dateiname', 'Dokumentart', 'Ausgang', 'Grund', 'Grundcode', 'Untergrund',
                         'Untercode', 'Quelle', 'Formularlayout validiert', 'Bisheriger Stand', 'Vergleich mit HR',
                         'Beurteilung/Entscheid Trockenlauf', 'Beurteilung/Entscheid HR', 'Vergleich Feedback mit HR',
                         'Scan: Zeichen', 'Scan: Seiten', 'Scan: Regel (a) eindeutig', 'Scan: Regel (b) eindeutig',
                         'Scan: Personalnummer im Dateinamen', 'Scan: Familienname im Dateinamen', 'Hinweis',
                         'Technischer Abbruch']
                        + (OCR_DETAIL_COLUMNS + probing.DETAIL_COLUMNS + layouting.DETAIL_COLUMNS
                           if with_ocr else []))
        for entry in entries:
            decision = entry.decision
            scan = entry.scan
            ocr_values = (_ocr_details(entry) + probing.detail_values(entry.probe) + layouting.detail_values(entry)
                          if with_ocr else [])
            writer.writerow([_csv_cell(value) for value in (
                entry.import_id, entry.filename, rules.DOCUMENT_TYPES[decision.document_type],
                decision.outcome_text, decision.reason_text, decision.reason, decision.detail_text, decision.detail,
                rules.SOURCES[decision.source],
                'ja' if decision.layout_validated else 'nein', HR_STATES.get(entry.hr_state, entry.hr_state),
                COMPARISON_LABELS.get(comparison(entry), ''),
                decision.answer, entry.hr_answer,
                FEEDBACK_COMPARISON_LABELS.get(feedback_comparison(entry), ''),
                scan.text_length if scan else '', scan.page_count if scan else '',
                _yes_no(scan, scan and scan.ocr_candidate), _yes_no(scan, scan and scan.filename_candidate),
                _yes_no(scan, scan and scan.filename_number_known), _yes_no(scan, scan and scan.filename_name_matches),
                'Original fehlt; gespeicherte Auswertung verwendet' if entry.stored_analysis_used else '',
                entry.diagnosis, *ocr_values)])


def _yes_no(present, value) -> str:
    if not present:
        return ''
    return 'ja' if value else 'nein'


def _file_state(path: Path) -> tuple[int, int]:
    status = path.stat()
    return status.st_size, status.st_mtime_ns


def run(database: Path, storage_root: Path, output_dir: Path, *, progress=print, ocr=None) -> RunResult:
    """Evaluate every stored PDF return; with ``ocr`` also measure Windows-OCR on scans.

    ``ocr`` is an object like ``webapp.adapters.windows_ocr.WindowsOcr``
    (``availability``, ``self_test``, ``read_pdf``, ``long_side``).
    """
    started = time.monotonic()
    before = _file_state(database)
    db = open_read_only(database)
    try:
        mode = 'nur lesend, App geöffnet' if Path(str(database) + '-wal').exists() else 'nur lesend, App geschlossen'
        schema = check_schema(db)
        rows = db.execute("""SELECT w.*, COALESCE(s.dismissed,0) AS dismissed FROM word_pdf_imports w
            LEFT JOIN workflow_pdf_state s ON s.import_id=w.id ORDER BY w.id""").fetchall()
        finder = OriginalFinder(storage_root)
        people = PersonIndex(db)
        feedback_choices = hr_feedback_choices(db)
        entries = []
        prober = probing.Prober(db) if ocr is not None else None
        layout_prober = layouting.LayoutProber(db, prober.people, prober.masker) if prober is not None else None
        layer_probes: dict[int, probing.TextProbe] = {}
        total = len(rows)
        progress(f'{total} PDF-Eingänge gefunden. Auswertung läuft ...')
        for number, row in enumerate(rows, 1):
            decision, used_stored, diagnosis, parsed = evaluate_import(db, row, finder)
            state, case_id, answer, document_type = _hr_view(db, row)
            scan = None
            if decision.source in SCAN_SOURCES:
                scan = scan_insight(people, parsed, row['original_filename'] or '')
                if prober is not None:
                    layer_probes[len(entries)] = prober.probe(parsed, row['original_filename'] or '', row['sha256'])
            hr_manager, hr_cycle = feedback_choices.get(row['id'], ('', None))
            entries.append(Entry(row['id'], row['original_filename'], state, case_id, answer, document_type,
                                 used_stored, decision, diagnosis, scan=scan,
                                 hr_feedback_manager_pn=hr_manager, hr_feedback_cycle_id=hr_cycle))
            if number % 25 == 0 or number == total:
                progress(f'  {number:5d} / {total} ausgewertet')
        own_documents = [row['official_document_id'] for row in rows if row['official_document_id']]
        existing = rules.existing_documents(db, exclude_ids=own_documents)
        raw_decisions = [entry.decision for entry in entries]
        resolved, pairs = rules.resolve_batch(raw_decisions, existing)
        entries = [replace(entry, decision=decision) for entry, decision in zip(entries, resolved)]
        ocr_run = None
        if ocr is not None:
            entries, ocr_run = measure_ocr(db, ocr, rows, entries, raw_decisions, existing, finder, people,
                                           progress=progress, prober=prober, layout_prober=layout_prober)
            entries = attach_probes(entries, raw_decisions, layer_probes, existing)
            entries = layouting.attach_layout(entries, raw_decisions, existing)
        extra_counts = {
            'Word-Rückläufe (Word-Dateien)': count_table(db, 'hr_word_returns'),
            'Feedback-Importe (Datenblock)': count_table(db, 'feedback_submissions'),
            'Als Feedback übernommene PDF-Eingänge': count_table(db, 'word_feedback_submissions'),
        }
    finally:
        db.close()
    warning = ''
    if _file_state(database) != before:
        warning = ('Die Datenbank wurde während des Laufs von der App verändert. '
                   'Für ein sicheres Ergebnis den Trockenlauf bei geschlossener App wiederholen.')
    duration = time.monotonic() - started
    now = datetime.now()
    header = {'created': now.strftime('%d.%m.%Y %H:%M'), 'commit': code_version(), 'schema': schema,
              'duration': f'{int(duration // 60)} min {int(duration % 60)} s', 'mode': mode, 'warning': warning}
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime('%Y%m%d_%H%M%S')
    summary_path = output_dir / f'Trockenlauf_Zusammenfassung_{stamp}.txt'
    details_path = output_dir / f'Trockenlauf_Details_NUR_LOKAL_{stamp}.csv'
    summary = build_summary(entries, pairs=pairs, extra_counts=extra_counts, header=header, ocr_run=ocr_run)
    summary_path.write_text(summary, encoding='utf-8')
    write_details(details_path, entries, with_ocr=ocr_run is not None)
    if warning:
        progress('ACHTUNG: ' + warning)
    return RunResult(summary_path, details_path, entries)


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Trockenlauf: PDF-Rückläufe nach den neuen Regeln einordnen (nur lesend).')
    parser.add_argument('--instance', type=Path, default=None,
                        help='Instanzordner der App (Standard: instance neben dem Programm).')
    parser.add_argument('--database', type=Path, default=None, help='Datenbankdatei (Standard: <Instanz>/md.sqlite3).')
    parser.add_argument('--storage', type=Path, default=None, help='Ablage der Originale (Standard: <Instanz>/data).')
    parser.add_argument('--output', type=Path, default=None, help='Ausgabeordner (Standard: <Instanz>/trockenlauf).')
    parser.add_argument('--ocr', action='store_true',
                        help='Scans ohne verwertbaren Text zusätzlich mit der Windows-OCR lesen (Messung).')
    parser.add_argument('--ocr-max-pages', type=int, default=10,
                        help='Höchstens so viele Seiten je Scan mit OCR lesen (Standard: 10).')
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    instance = (args.instance or default_instance()).expanduser().resolve()
    database = (args.database or instance / 'md.sqlite3').expanduser().resolve()
    storage = (args.storage or instance / 'data').expanduser().resolve()
    output = (args.output or instance / OUTPUT_FOLDER).expanduser().resolve()
    print('MD-App Trockenlauf (nur lesend)', flush=True)
    print(f'Datenbank: {database}', flush=True)
    print(f'Ablage:    {storage}', flush=True)
    reader = None
    if args.ocr:
        from webapp.adapters.windows_ocr import WindowsOcr
        reader = WindowsOcr(max_pages=max(1, args.ocr_max_pages))
        print('OCR-Messung: eingeschaltet', flush=True)
    try:
        result = run(database, storage, output, progress=lambda text: print(text, flush=True), ocr=reader)
    except DryRunError as exc:
        print(f'ABBRUCH: {exc}', flush=True)
        return 2
    except sqlite3.Error as exc:
        print(f'ABBRUCH: Die Datenbank konnte nicht gelesen werden ({type(exc).__name__}). '
              'Es wurde nichts verändert.', flush=True)
        return 2
    print('', flush=True)
    print('Fertig. Weitergeben nur diese Datei (enthält keine Personendaten):', flush=True)
    print(f'  {result.summary_path}', flush=True)
    print('Nur lokal verwenden, NICHT weitergeben:', flush=True)
    print(f'  {result.details_path}', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
