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
import sqlite3
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp.services import return_rules as rules  # noqa: E402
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


class DryRunError(Exception):
    """A condition under which the dry run stops without touching anything."""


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


def evaluate_import(db, row, finder: OriginalFinder) -> tuple[rules.Decision, bool, str]:
    """Decision for one stored return, whether the stored analysis was used,
    and the diagnosis of a technical failure (empty when there was none)."""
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
            return rules.decide('file_missing', document_type=document_type, sha256=row['sha256']), False, ''
        parsed, used_stored = stored, True
    else:
        try:
            if file_digest(path) != row['sha256']:
                return rules.decide('file_changed', document_type=document_type, sha256=row['sha256']), False, ''
            parsed = analyse_pdf(db, path, filename=row['original_filename'])
        except Exception as error:
            decision = rules.decide('file_unreadable', document_type=document_type, sha256=row['sha256'])
            return decision, False, diagnosis_of(error)
        used_stored = False
    try:
        return rules.evaluate(db, parsed, sha256=row['sha256']), used_stored, ''
    except Exception as error:
        decision = rules.decide('evaluation_error', document_type=_document_type_of(parsed), sha256=row['sha256'])
        return decision, used_stored, diagnosis_of(error)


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


def comparison(entry: Entry) -> str:
    """Compare the dry-run part with HR's earlier manual choice."""
    if entry.hr_state != 'imported' or not entry.hr_case_id or entry.decision.document_type == 'feedback':
        return ''
    chosen = entry.decision.case_id if entry.decision.outcome != rules.ASSIGN else ''
    if not chosen:
        return 'none'
    return 'same' if chosen == entry.hr_case_id else 'other'


def count_table(db, name: str) -> int | None:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
        return None
    return db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]


def percent(part: int, total: int) -> str:
    return f'{part / total * 100:5.1f} %' if total else '    – '


def build_summary(entries: list[Entry], *, pairs: int, extra_counts: dict, header: dict) -> str:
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
    lines += ['', '1. Kernzahlen', '-' * 13,
              f"Ausgewertete PDF-Eingänge:                    {total:6d}",
              f"Angenommen ohne Handlung von HR:              {outcome_counts[rules.ACCEPTED]:6d}  {percent(outcome_counts[rules.ACCEPTED], total)}",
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

    lines += ['', '4. Gründe', '-' * 9]
    reason_counts = Counter(decision.reason for decision in decisions)
    for reason, (outcome, text) in rules.REASONS.items():
        if reason_counts[reason]:
            lines.append(f'{reason_counts[reason]:6d}  {rules.OUTCOMES[outcome]}: {text} [{reason}]')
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
        same = sum(1 for entry in rated if entry.decision.answer == entry.hr_answer)
        missing = sum(1 for entry in rated if not entry.decision.answer)
        lines.append(f'{title}: verglichen {len(rated)}, gleich {same}, '
                     f'abweichend {len(rated) - same - missing}, im Trockenlauf nicht gelesen {missing}')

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
    lines += ['', 'Ende der Zusammenfassung.', '']
    return '\n'.join(lines)


def _csv_cell(value) -> str:
    text = str(value)
    # Keep Excel from interpreting a file name as a formula.
    return "'" + text if text[:1] in ('=', '+', '-', '@') else text


def write_details(path: Path, entries: list[Entry]) -> None:
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, delimiter=';')
        writer.writerow(['NUR LOKAL - enthält Personendaten (Dateinamen). Nicht weitergeben, nicht per Mail versenden.'])
        writer.writerow(['ID', 'Dateiname', 'Dokumentart', 'Ausgang', 'Grund', 'Grundcode', 'Quelle',
                         'Formularlayout validiert', 'Bisheriger Stand', 'Vergleich mit HR', 'Hinweis',
                         'Technischer Abbruch'])
        for entry in entries:
            decision = entry.decision
            writer.writerow([_csv_cell(value) for value in (
                entry.import_id, entry.filename, rules.DOCUMENT_TYPES[decision.document_type],
                decision.outcome_text, decision.reason_text, decision.reason, rules.SOURCES[decision.source],
                'ja' if decision.layout_validated else 'nein', HR_STATES.get(entry.hr_state, entry.hr_state),
                COMPARISON_LABELS.get(comparison(entry), ''),
                'Original fehlt; gespeicherte Auswertung verwendet' if entry.stored_analysis_used else '',
                entry.diagnosis)])


def _file_state(path: Path) -> tuple[int, int]:
    status = path.stat()
    return status.st_size, status.st_mtime_ns


def run(database: Path, storage_root: Path, output_dir: Path, *, progress=print) -> RunResult:
    started = time.monotonic()
    before = _file_state(database)
    db = open_read_only(database)
    try:
        mode = 'nur lesend, App geöffnet' if Path(str(database) + '-wal').exists() else 'nur lesend, App geschlossen'
        schema = check_schema(db)
        rows = db.execute("""SELECT w.*, COALESCE(s.dismissed,0) AS dismissed FROM word_pdf_imports w
            LEFT JOIN workflow_pdf_state s ON s.import_id=w.id ORDER BY w.id""").fetchall()
        finder = OriginalFinder(storage_root)
        entries = []
        total = len(rows)
        progress(f'{total} PDF-Eingänge gefunden. Auswertung läuft ...')
        for number, row in enumerate(rows, 1):
            decision, used_stored, diagnosis = evaluate_import(db, row, finder)
            state, case_id, answer, document_type = _hr_view(db, row)
            entries.append(Entry(row['id'], row['original_filename'], state, case_id, answer, document_type,
                                 used_stored, decision, diagnosis))
            if number % 25 == 0 or number == total:
                progress(f'  {number:5d} / {total} ausgewertet')
        own_documents = [row['official_document_id'] for row in rows if row['official_document_id']]
        existing = rules.existing_documents(db, exclude_ids=own_documents)
        resolved, pairs = rules.resolve_batch([entry.decision for entry in entries], existing)
        entries = [replace(entry, decision=decision) for entry, decision in zip(entries, resolved)]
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
    summary_path.write_text(build_summary(entries, pairs=pairs, extra_counts=extra_counts, header=header),
                            encoding='utf-8')
    write_details(details_path, entries)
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
    try:
        result = run(database, storage, output, progress=lambda text: print(text, flush=True))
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
