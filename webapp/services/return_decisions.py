"""Decisions of the return rules in the live intake: evaluate, store, apply.

One entry point per step, so that the intake and a later page only call:

* ``evaluate_import``   the raw decision of one PDF intake by ``return_rules``
                        (with R5/R2 for scans). A scan whose text does not
                        allow a reading is read once with the OCR, as row text,
                        and decided again with the reading by position.
* ``store_evaluation``  keeps the raw decision per intake
                        (``hr_return_rule_outcomes``); ``parsed_json`` of the
                        intake stays unchanged, the OCR analysis is kept beside
                        it so that nothing has to be read twice.
* ``resolved_decisions`` the rules between returns (pairs, duplicates,
                        competing versions) over all open intakes, from the
                        stored raw decisions; nothing is parsed again.
* ``apply_accepted``    takes over one intake whose resolved outcome is
                        «Angenommen», without a manual check, through the
                        existing ``confirm_import`` / ``confirm_feedback``.
                        A PDF and a scan of the same part (``_pair_plan``):
                        the PDF is the document, the scan is attached to it
                        as evidence; a PDF beside a scan taken over already
                        is closed without handover.
* ``file_pending``      files the documents taken over in the dossier outbox,
                        once at the end of an intake process (not per file):
                        the PDF, or the scan as soon as there is one.
* ``settle``            closes a duplicate or a document without MD form the
                        way HR does it by hand.
* ``refresh_open``      decides the open intakes again from their stored
                        analysis after a change of the master data.

Facts HR supplies in the list (``return_clarifications``) take the place of
the raw decision before the rules between returns; such an intake is taken
over only with ``apply_all_accepted(selection='clarified')``, as a takeover by
the HR person who supplied the facts.
* ``mode`` / ``set_mode`` the setting off / propose / apply (default off).

Nothing here raises to the caller: a failure ends as a fixed code. Codes
and texts never contain data of a document; messages of underlying
exceptions are not stored (they can contain names).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import sys
import time

from . import ocr_layout
from .outlook_lock import LockBusyError
from . import return_candidates as candidates_module
from . import return_rules as rules

logger = logging.getLogger(__name__)

# Changes whenever the rules change what they decide; stored with every decision.
RULES_VERSION = '2026-12-15.1'

MODES = {
    'off': 'Aus: Eingänge werden wie bisher einzeln geprüft',
    'propose': 'Vorschlag: Entscheid berechnen und anzeigen, nichts übernehmen',
    'apply': 'Automatik: Angenommene sofort übernehmen',
}
DEFAULT_MODE = 'off'

# Strict scan outcomes a reading with OCR can improve.
OCR_REASONS = ('scan_no_text', 'scan_no_form', 'scan_identity_unreadable', 'scan_rating_unreadable')

TEXT_SOURCES = {
    'layer': 'Textebene der Datei',
    'ocr_lines': 'Texterkennung, Zeilen wie geliefert',
    'ocr_rows': 'Texterkennung, zeilenweise nach Position',
}
OCR_CODES = {
    '': 'nicht nötig',
    'read': 'mit Texterkennung gelesen',
    'unavailable': 'Texterkennung nicht verfügbar',
    'original_missing': 'Original fehlt',
    'file_changed': 'Original wurde verändert',
    'read_failed': 'Lesen technisch abgebrochen',
    'no_page_read': 'keine Seite gelesen',
    'evaluation_failed': 'erkannter Text technisch nicht auswertbar',
}
ERROR_CODES = {
    '': '',
    'stored_analysis_invalid': 'Gespeicherte Auswertung des Eingangs fehlt oder ist ungültig',
    'rules_failed': 'Regeln technisch nicht anwendbar',
}
# Texts for HR: plain language, what happened and, where needed, what to do.
APPLY_CODES = {
    'applied': 'Übernommen',
    'settled_duplicate': 'Gleicher Inhalt wie ein bereits übernommenes Dokument; als Dublette erledigt',
    'not_accepted': 'Nicht eindeutig; bitte von Hand prüfen',
    'not_pending': 'Wurde inzwischen schon erledigt',
    'no_decision': 'Noch nicht ausgewertet',
    'decision_changed': 'Ergebnis der Auswertung hat sich geändert; wurde neu ausgewertet',
    'others_unevaluated': 'Andere offene Eingänge sind noch nicht ausgewertet',
    'pair_not_automatic': 'PDF und Scan zum selben Gespräch; bitte von Hand prüfen',
    'draft': 'Prüfung wurde von Hand begonnen; bitte dort abschliessen',
    'dismissed': 'Zurückgestellt; bitte von Hand prüfen',
    'existing_version': 'Für dieses Gespräch ist schon ein Dokument übernommen; bitte von Hand prüfen',
    'goal_source': 'Wird bei den Vorjahreszielen bearbeitet',
    'forwarded': 'An die Postfachbetreuung übergeben',
    'feedback_unclassified': 'Feedback nicht sicher erkannt; bitte von Hand prüfen',
    'no_cycle': 'Für dieses Jahr gibt es keinen Durchlauf; bitte von Hand prüfen',
    'part_manager_unclear': 'Vorgesetzte Person nicht eindeutig; bitte von Hand prüfen',
    'part_creation_failed': 'Gespräch konnte nicht neu angelegt werden; bitte von Hand prüfen',
    'precondition_failed': 'Übernahme nicht möglich; bitte von Hand prüfen',
    'not_available': 'Die Datenbank ist noch nicht bereit; bitte die App neu starten',
    'technical_error': 'Technischer Fehler; bitte von Hand prüfen',
    'backup_failed': 'Datensicherung nicht möglich; nichts übernommen',
    'clarified_pending': 'Von HR geklärt; wird mit dem Knopf für die geklärten Rückläufe übernommen',
    'not_clarified': 'Keine Angabe von HR vorgemerkt',
    'scan_attach_deferred': 'Scan wird beim nächsten Durchgang als Nachweis angehängt',
}
# Codes meaning «not taken over automatically in this version»; HR decides as before.
NOT_AUTOMATIC = ('pair_not_automatic', 'draft', 'dismissed', 'existing_version', 'goal_source', 'forwarded',
                 'feedback_unclassified')
HANDOFF_CODES = {
    '': 'nicht abgelegt',
    'pending': 'Ablage folgt am Ende des Einlesevorgangs',
    'staged': 'im Personaldossier-Ausgang bereitgestellt',
    # Only results stored before the visual check of the signatures was abolished.
    'signature_required': 'früher wegen D oder E zurückgehalten; wird am Ende des nächsten Einlesevorgangs oder mit «Jetzt ablegen» abgelegt',
    'handoff_failed': 'Ablage fehlgeschlagen; die Übernahme gilt trotzdem',
}
SETTLE_CODES = {
    'settled_duplicate': 'Als Dublette erledigt',
    'settled_not_md': 'Als «kein MD-Dokument» erledigt',
    'settled_superseded': 'Als unvollständige Version erledigt',
    'settled_scan_attached': 'Scan als Nachweis an das Dokument zum selben Gespräch angehängt',
    'settled_pdf_beside_scan': 'PDF zu einem bereits übernommenen Scan; nicht nötig, nicht übergeben',
    'not_settleable': 'Weder Dublette noch Dokument ohne MD-Formular',
    'original_unknown': 'Das Original zur Dublette ist nicht auffindbar; bitte von Hand prüfen',
}
# Stored results after which an accepted intake is still taken over by a batch:
# nothing tried yet, or a condition that has passed since.
RETRY_CODES = ('', 'decision_changed', 'others_unevaluated', 'scan_attach_deferred')
# Note of an incomplete version closed because the complete one was taken over.
SUPERSEDED_NOTE = 'Erledigt: vollständige Version übernommen (Rücklaufregeln).'
# Note of a PDF closed because the scan of the same part was taken over already (case C).
PDF_BESIDE_SCAN_NOTE = 'Erledigt: PDF zu einem bereits übernommenen Scan; nicht nötig (Rücklaufregeln).'
# Results of a PDF and a scan of the same part handled without HR: they close an intake
# without taking over data of their own (``_pair_plan``).
PAIR_CODES = ('settled_scan_attached', 'settled_pdf_beside_scan')
# PDF and scan of the same part (same case, same kind of document), see ``_pair_plan``:
PAIR_BOTH_OPEN = 'both_open'                  # A: both open; the PDF is taken over, the scan attached
PAIR_SCAN_TO_DOCUMENT = 'scan_to_document'    # B: scan beside a digital document taken over already
PAIR_PDF_TO_SCAN = 'pdf_to_scan'              # C: PDF beside a scan taken over already
PAIR_DOCUMENT_TYPES = ('review', 'probation_review', 'outlook')
# What the list shows beside an accepted intake that is part of such a pair (stage «propose»).
PAIR_HINTS = {
    (PAIR_BOTH_OPEN, 'digital'): 'Der Scan desselben Gesprächs wird als Nachweis angehängt',
    (PAIR_BOTH_OPEN, 'scan'): 'Wird als Nachweis an das PDF desselben Gesprächs angehängt',
    (PAIR_SCAN_TO_DOCUMENT, 'scan'): 'Wird als Nachweis an das bereits übernommene Dokument angehängt',
    (PAIR_PDF_TO_SCAN, 'digital'): 'Der Scan ist bereits übernommen; das PDF wird ohne Ablage im Personaldossier erledigt',
}
# Reason confirm_import requires when the submitting manager differs from the part.
MANAGER_DIFFERS_REASON = ('Automatisch übernommen (Rücklaufregeln): eingereicht von einer anderen Führungskraft '
                          'als im Bestand. Rückblick oder Ausblick ist auch ohne Führungskraft eindeutig.')
NEW_PART_REASON = 'Eindeutiger PDF-Rücklauf ohne vorherigen Auftrag (Intranet).'
# Added to the note of a clarified takeover when the submitting manager differs from the part.
MANAGER_DIFFERS_NOTE = 'Eingereicht von einer anderen Führungskraft als im Bestand.'
# Form values taken into a reviewed return; for scans only the first group.
SCAN_FORM_KEYS = ('period_start', 'period_end', 'dialog_date', 'conducted')
FORM_KEYS = SCAN_FORM_KEYS + ('manager_pn', 'no_md_reason', 'higher_manager_requested', 'sap_current',
                              'career_requested')
CONTENT_GROUPS = ('narratives', 'assessments', 'performance_goals', 'development_goals')
DECISION_FIELDS = ('outcome', 'reason', 'detail', 'document_type', 'source', 'case_id', 'part_kind', 'rating',
                   'employment_decision', 'fingerprint', 'sha256', 'feedback_manager_pn', 'notice')
OCR_EXTENSION = 'md_return_ocr'
# Seconds an intake in mode «apply» may spend evaluating older open intakes first.
STAGED_EVALUATION_BUDGET = 3
# Results of ``file_pending`` per document; «pending» stays when the outbox was not reachable.
FILING_CODES = ('staged', 'handoff_failed')
# Documents held back before the visual check of the signatures was abolished (migration 019,
# ``hr_return_filing_backlog``). True: the end of the next intake process files them like any
# other document (decided by the client). False: only «Jetzt ablegen» files them; they are
# counted in its line either way.
FILE_BACKLOG_AUTOMATICALLY = True
# Errors before the copy that a later attempt can overcome: the outbox or an original was not
# readable, the database was busy, or another Outlook or filing step held the shared lock.
TRANSIENT_ERRORS = (OSError, sqlite3.OperationalError, LockBusyError)


class _Stop(Exception):
    """Ends a takeover with a fixed code; the transaction is rolled back."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def available(db) -> bool:
    """Migration 015 and the return review model are present."""
    names = {row[0] for row in db.execute("""SELECT name FROM sqlite_master WHERE type='table'
        AND name IN ('hr_return_rule_outcomes','hr_return_rule_settings','hr_return_reviews')""")}
    return len(names) == 3


# --- Setting -------------------------------------------------------------------------------


def mode(db) -> str:
    """The stored setting; 'off' without the table or on any failure."""
    try:
        if not available(db):
            return DEFAULT_MODE
        row = db.execute('SELECT mode FROM hr_return_rule_settings WHERE id=1').fetchone()
    except Exception:
        return DEFAULT_MODE
    return row['mode'] if row and row['mode'] in MODES else DEFAULT_MODE


def set_mode(db, value: str, *, user_id=None) -> str:
    """Change the setting and write an audit entry, like the inbox schedule."""
    if value not in MODES:
        raise ValueError('Unbekannte Einstellung für die Rücklaufregeln.')
    if not available(db):
        raise ValueError('Die Datenbank kennt die Rücklaufregeln noch nicht. Bitte die App einmal neu starten.')
    previous = mode(db)
    stamp = now()
    with db:
        db.execute('INSERT OR IGNORE INTO hr_return_rule_settings(id) VALUES (1)')
        db.execute('UPDATE hr_return_rule_settings SET mode=?,updated_at=?,updated_by=? WHERE id=1',
                   (value, stamp, user_id))
        _audit(db, user_id, 'return_rules_mode_changed', 'hr_return_rule_settings', '1',
               {'mode': value, 'previous': previous}, stamp)
    return value


def _audit(db, user_id, action, object_type, object_id, details, stamp=None):
    db.execute('''INSERT INTO audit_log(user_id,action,object_type,object_id,details_json,created_at)
        VALUES (?,?,?,?,?,?)''', (user_id, action, object_type, str(object_id),
                                  json.dumps(details, ensure_ascii=False, sort_keys=True), stamp or now()))


# --- OCR access ----------------------------------------------------------------------------


class ThreadedOcr:
    """Runs every call of a reader in one dedicated worker thread.

    The WinRT calls of ``WindowsOcr`` wait synchronously, which is not
    allowed in a single-threaded COM apartment (GUI thread, or a thread that
    imported ``pythoncom`` for Outlook, like the inbox worker). A thread of
    its own never touches COM for Outlook.
    """

    def __init__(self, reader):
        self.reader = reader
        self.max_pages = getattr(reader, 'max_pages', 0)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='md-ocr')

    def availability(self):
        return self._executor.submit(self.reader.availability).result()

    def read_pdf(self, path):
        return self._executor.submit(self.reader.read_pdf, path).result()


_module_reader: dict[str, object] = {}


def _windows_reader():
    if sys.platform != 'win32':
        return None
    try:
        from webapp.adapters.windows_ocr import WindowsOcr
        reader = ThreadedOcr(WindowsOcr())
        return reader if reader.availability().available else None
    except Exception:
        return None


def ocr_reader():
    """The OCR for the live intake, or None when it is not available.

    Within the app the reader is kept in ``app.extensions['md_return_ocr']``;
    a test puts a stand-in (or None) there. Outside the app it is kept per
    process.
    """
    try:
        from flask import current_app, has_app_context
        if has_app_context():
            extensions = current_app.extensions
            if OCR_EXTENSION not in extensions:
                extensions[OCR_EXTENSION] = _windows_reader()
            return extensions[OCR_EXTENSION]
    except Exception:
        return None
    if 'reader' not in _module_reader:
        _module_reader['reader'] = _windows_reader()
    return _module_reader['reader']


# --- Evaluation ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Evaluation:
    """Raw decision of one intake and what it is based on.

    ``parsed`` is the analysis the decision rests on: the stored one, or the
    analysis of the OCR row text. ``ocr_code``/``error_code`` are fixed codes.
    """

    decision: rules.Decision
    parsed: dict | None
    text_source: str = 'layer'
    ocr_code: str = ''
    ocr_facts: dict = field(default_factory=dict)
    positions: candidates_module.PositionalReadings | None = None
    error_code: str = ''
    person_number: str = ''


def _load_analysis(value) -> dict | None:
    try:
        parsed = json.loads(value or '{}')
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict) or not isinstance(parsed.get('data'), dict):
        return None
    return parsed


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def _reading_facts(reading) -> dict:
    return {'page_count': int(reading.page_count or 0), 'pages_read': reading.pages_read,
            'pages_failed': reading.pages_failed, 'pages_skipped': reading.pages_skipped,
            'geometry': [page.geometry for page in reading.pages if page.error is None],
            'failed_stages': sorted({page.stage for page in reading.pages if page.error is not None}
                                    | ({reading.stage} if reading.error is not None and reading.stage else set()))}


def evaluate_import(db, import_row, *, ocr=None, people=None) -> Evaluation:
    """Raw decision of one stored PDF intake; reads, never writes. Never raises.

    The stored analysis is decided first (strict rules, R5/R2 for scans).
    When that leaves a scan outcome OCR can improve and ``ocr`` is available,
    the original is read once, its row text analysed like a text layer and
    decided with R5/R2 and the reading by position (as the dry run does).
    Without OCR, or when reading fails, the first decision stays and
    ``ocr_code`` says why.
    """
    sha = import_row['sha256'] or ''
    filename = import_row['original_filename'] or ''
    try:
        people = people or candidates_module.PersonDirectory(db)
    except Exception:
        return Evaluation(rules.decide('evaluation_error', sha256=sha), None, error_code='rules_failed')
    stored = _load_analysis(import_row['parsed_json'])
    if stored is None:
        return Evaluation(rules.decide('evaluation_error', sha256=sha), None, error_code='stored_analysis_invalid')
    try:
        first = candidates_module.evaluate_scan_with_r2(db, stored, filename, people, sha256=sha)
    except Exception:
        decision = rules.decide('evaluation_error', document_type=rules.document_type_of(stored['data']), sha256=sha)
        return Evaluation(decision, stored, error_code='rules_failed')
    result = Evaluation(first, stored, person_number=_person_of(db, stored, first, filename, people))
    if first.reason not in OCR_REASONS:
        return result
    if ocr is None:
        return replace(result, ocr_code='unavailable')
    try:
        if not ocr.availability().available:
            return replace(result, ocr_code='unavailable')
    except Exception:
        return replace(result, ocr_code='unavailable')
    path = Path(import_row['stored_path'] or '')
    try:
        if not path.is_file():
            return replace(result, ocr_code='original_missing')
        if _digest(path) != sha:
            return replace(result, ocr_code='file_changed')
        reading = ocr.read_pdf(path)
    except Exception:
        return replace(result, ocr_code='read_failed')
    try:
        facts = _reading_facts(reading)
    except Exception:
        return replace(result, ocr_code='read_failed')
    if reading.error is not None:
        return replace(result, ocr_code='read_failed', ocr_facts=facts)
    if not reading.pages_read:
        return replace(result, ocr_code='no_page_read', ocr_facts=facts)
    try:
        from .word_pdf_imports import analyse_pdf
        layouts = ocr_layout.document_layouts(reading)
        row_text = ocr_layout.document_row_text(reading)
        positions = candidates_module.positional_readings(layouts, reading.text)
        parsed = analyse_pdf(db, path, filename=filename, recognised_text=row_text)
        decision = candidates_module.evaluate_scan_with_r2(db, parsed, filename, people, sha256=sha,
                                                           positions=positions)
        person = _person_of(db, parsed, decision, filename, people)
    except Exception:
        return replace(result, ocr_code='evaluation_failed', ocr_facts=facts)
    source = 'ocr_rows' if any(layout.has_geometry for layout in layouts) else 'ocr_lines'
    return Evaluation(decision, parsed, source, 'read', facts, positions, person_number=person)


def _person_of(db, parsed: dict, decision: rules.Decision, filename: str, people) -> str:
    """Personnel number the decision rests on ('' when there is none)."""
    if decision.document_type == 'feedback':
        return ''
    if decision.case_id:
        row = db.execute('SELECT employee_pn FROM dialog_cases WHERE case_id=?', (decision.case_id,)).fetchone()
        return row['employee_pn'] if row else ''
    data = parsed.get('data', {})
    if decision.source == 'digital':
        return str(data.get('pn') or '')
    strict = rules.evaluate(db, parsed)
    if strict.reason in candidates_module.R2_TAKES_OVER:
        return candidates_module.scan_person(people, str(parsed.get('text') or ''), filename)
    return str((parsed.get('ocr_candidates') or data).get('pn') or '')


def store_evaluation(db, import_id: int, evaluation: Evaluation) -> None:
    """Keep the raw decision of one intake; replaces an earlier one (and its apply state)."""
    decision = evaluation.decision
    ocr_parsed = evaluation.parsed if evaluation.text_source != 'layer' and evaluation.parsed is not None else None
    with db:
        db.execute('''INSERT OR REPLACE INTO hr_return_rule_outcomes(import_id,outcome,reason,detail,document_type,
            source,case_id,person_number,part_kind,rating,employment_decision,layout_validated,creates_part,
            fingerprint,sha256,feedback_manager_pn,feedback_cycle_id,notice,text_source,ocr_code,ocr_facts_json,
            ocr_parsed_json,positions_json,error_code,rules_version,evaluated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                   (import_id, decision.outcome, decision.reason, decision.detail, decision.document_type,
                    decision.source, decision.case_id, evaluation.person_number, decision.part_kind, decision.rating,
                    decision.employment_decision, int(decision.layout_validated), int(decision.creates_part),
                    decision.fingerprint, decision.sha256, decision.feedback_manager_pn, decision.feedback_cycle_id,
                    decision.notice, evaluation.text_source, evaluation.ocr_code,
                    json.dumps(evaluation.ocr_facts, ensure_ascii=False, sort_keys=True),
                    json.dumps(ocr_parsed, ensure_ascii=False) if ocr_parsed is not None else '',
                    json.dumps(asdict(evaluation.positions), sort_keys=True) if evaluation.positions else '',
                    evaluation.error_code, RULES_VERSION, now()))


def decision_of(record) -> rules.Decision:
    """The raw decision of a stored row."""
    return rules.Decision(
        outcome=record['outcome'], reason=record['reason'], detail=record['detail'],
        document_type=record['document_type'], source=record['source'], case_id=record['case_id'],
        part_kind=record['part_kind'], rating=record['rating'], employment_decision=record['employment_decision'],
        layout_validated=bool(record['layout_validated']), creates_part=bool(record['creates_part']),
        fingerprint=record['fingerprint'], sha256=record['sha256'],
        feedback_manager_pn=record['feedback_manager_pn'], feedback_cycle_id=record['feedback_cycle_id'],
        notice=record['notice'])


def _record(db, import_id):
    row = db.execute('SELECT * FROM hr_return_rule_outcomes WHERE import_id=?', (import_id,)).fetchone()
    return dict(row) if row else None


def _open_without_decision(db):
    """Open intakes without a current decision (none, other file or other rules version)."""
    return db.execute('''SELECT w.* FROM word_pdf_imports w
        LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
        LEFT JOIN hr_return_rule_outcomes o ON o.import_id=w.id
        WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0
          AND (o.import_id IS NULL OR o.sha256<>w.sha256 OR o.rules_version<>?)
        ORDER BY w.id''', (RULES_VERSION,)).fetchall()


def unevaluated_count(db, *, exclude: int | None = None) -> int:
    """Open, not dismissed intakes without a current decision (see ``_open_without_decision``).

    The one definition of «not evaluated yet»: no stored decision, one for
    another file, or one of an older rules version. 0 without migration 015.
    """
    if not available(db):
        return 0
    return sum(1 for row in _open_without_decision(db) if row['id'] != exclude)


def evaluate_pending(db, *, ocr=None, limit=None, time_budget=None) -> dict:
    """Compute missing decisions of open intakes in batches. Never raises.

    Stops after ``limit`` intakes or once ``time_budget`` seconds have
    passed (checked between intakes), so that a request does not run for
    minutes. Returns the number evaluated and the number still missing.
    """
    if not available(db):
        return {'evaluated': 0, 'remaining': 0, 'failed': 0}
    started = time.monotonic()
    rows = _open_without_decision(db)
    people = candidates_module.PersonDirectory(db)
    evaluated = failed = 0
    for row in rows:
        if limit is not None and evaluated + failed >= limit:
            break
        if time_budget is not None and evaluated + failed and time.monotonic() - started >= time_budget:
            break
        try:
            store_evaluation(db, row['id'], evaluate_import(db, row, ocr=ocr, people=people))
            evaluated += 1
        except Exception:
            _rollback(db)
            failed += 1
    return {'evaluated': evaluated, 'remaining': len(_open_without_decision(db)), 'failed': failed}


def _open_with_decision(db, after_id: int):
    return db.execute('''SELECT w.*,o.import_id AS decided FROM word_pdf_imports w
        JOIN hr_return_rule_outcomes o ON o.import_id=w.id
        LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
        WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0 AND o.sha256=w.sha256 AND o.rules_version=?
          AND w.id>? ORDER BY w.id''', (RULES_VERSION, after_id)).fetchall()


def refresh_available(db) -> bool:
    return available(db) and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                        "AND name='hr_return_rule_refresh'").fetchone() is not None


def refresh_pending(db) -> bool:
    """A new evaluation after a change of the master data is not finished yet."""
    try:
        return refresh_available(db) and db.execute('SELECT 1 FROM hr_return_rule_refresh WHERE id=1').fetchone() \
            is not None
    except Exception:
        return False


def request_refresh(db) -> None:
    """Mark that the open intakes must be decided again (from the first one)."""
    if not refresh_available(db):
        return
    with db:
        db.execute('INSERT OR REPLACE INTO hr_return_rule_refresh(id,last_import_id,requested_at) VALUES (1,0,?)',
                   (now(),))


def refresh_open(db, *, time_budget=None, limit=None) -> dict:
    """Decide the open intakes again from their stored analysis, in batches. Never raises.

    For an intake with a current decision the raw decision is computed again
    as ``_fresh_decision`` does it (no file is read, no OCR); a changed one is
    stored (which also clears an earlier result of a takeover attempt). The
    decision of a current clarification of HR is computed again as well; a
    clarification whose basis changed (other file or rules version) is
    removed. Intakes without a current decision are left to
    ``evaluate_pending``.

    Goes on where an unfinished refresh stopped (``hr_return_rule_refresh``)
    or starts from the first intake; stops after ``limit`` intakes or once
    ``time_budget`` seconds have passed. Returns counts and whether intakes
    are left (``remaining``).
    """
    result = {'refreshed': 0, 'changed': 0, 'remaining': False, 'failed': 0}
    if not available(db):
        return result
    try:
        from . import return_clarifications
        started = time.monotonic()
        tracked = refresh_available(db)
        row = db.execute('SELECT last_import_id FROM hr_return_rule_refresh WHERE id=1').fetchone() if tracked else None
        after = row['last_import_id'] if row else 0
        if tracked and row is None:
            request_refresh(db)
        if after == 0:
            return_clarifications.remove_stale(db)
        people = candidates_module.PersonDirectory(db)
        rows = _open_with_decision(db, after)
        last = after
        for item in rows:
            done = result['refreshed'] + result['failed']
            if (limit is not None and done >= limit) or \
                    (time_budget is not None and done and time.monotonic() - started >= time_budget):
                result['remaining'] = True
                break
            try:
                record = _record(db, item['id'])
                fresh = _fresh_decision(db, item, record, people)
                if not _same(fresh, decision_of(record)):
                    _store_fresh(db, item['id'], record, fresh, item, people)
                    result['changed'] += 1
                    record = _record(db, item['id'])
                if return_clarifications.refresh(db, item, record, people):
                    result['changed'] += 1
                result['refreshed'] += 1
            except Exception:
                _rollback(db)
                result['failed'] += 1
            last = item['id']
        if tracked:
            with db:
                if result['remaining']:
                    db.execute('UPDATE hr_return_rule_refresh SET last_import_id=? WHERE id=1', (last,))
                else:
                    db.execute('DELETE FROM hr_return_rule_refresh WHERE id=1')
    except Exception as error:
        _rollback(db)
        logger.error('Neue Auswertung der offenen Eingänge technisch fehlgeschlagen (%s)', type(error).__name__)
        result['failed'] += 1
    return result


def after_master_data_change(db, *, time_budget=3) -> None:
    """Called when a master data import is complete: decide the open intakes again. Never raises.

    A short first batch runs at once; what is left is shown on the intake
    page («Neu auswerten») and goes on there.
    """
    try:
        if not refresh_available(db):
            return
        request_refresh(db)
        refresh_open(db, time_budget=time_budget)
    except Exception as error:
        _rollback(db)
        logger.error('Neue Auswertung nach dem Stammdaten-Import fehlgeschlagen (%s)', type(error).__name__)


def after_change_in_app(db) -> None:
    """Called after HR changed in the app what decisions of open intakes rest on. Never raises.

    The manager of a part, a part that is no longer expected, a conversation added to the
    cycle: an intake held for such a reason is decided again without «Neu auswerten».
    """
    after_master_data_change(db)


# --- Rules between the intakes ---------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedEntry:
    """One open intake: the decision the rules between returns start from (``raw``) and their result.

    ``clarification`` is the current row of ``hr_return_rule_clarifications``
    when HR supplied facts; ``raw`` is then the decision with these facts.
    """

    import_id: int
    raw: rules.Decision
    decision: rules.Decision
    record: dict
    clarification: dict | None = None

    @property
    def clarified(self) -> bool:
        return self.clarification is not None

    @property
    def person_number(self) -> str:
        if self.clarification is not None:
            return self.clarification['decision_person']
        return self.record.get('person_number') or ''


def resolved_decisions(db) -> list[ResolvedEntry]:
    """Decisions of all open intakes after the rules between returns.

    Built from the stored raw decisions of the open, not dismissed intakes
    (in the order of their arrival), against the current documents already
    taken over. A current clarification of HR replaces the raw decision of
    its intake before the rules between returns. Nothing is parsed or read
    again.
    """
    if not available(db):
        return []
    rows = [dict(row) for row in db.execute('''SELECT o.* FROM hr_return_rule_outcomes o
        JOIN word_pdf_imports w ON w.id=o.import_id
        LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
        WHERE w.status='pending' AND COALESCE(s.dismissed,0)=0 AND o.sha256=w.sha256
        ORDER BY o.import_id''')]
    from . import return_clarifications
    clarifications = return_clarifications.current(db)
    raw = [clarifications[row['import_id']]['decision'] if row['import_id'] in clarifications else decision_of(row)
           for row in rows]
    existing = rules.existing_documents(db, fingerprints=_taken_over_fingerprints(db))
    resolved, _pairs = rules.resolve_batch(raw, existing, [row['import_id'] for row in rows])
    return [ResolvedEntry(row['import_id'], first, decision, row, clarifications.get(row['import_id']))
            for row, first, decision in zip(rows, raw, resolved)]


def _taken_over_fingerprints(db) -> dict[int, str]:
    """Content fingerprint per official document, from the decision of the intake it came from.

    Only the intake of the file the document holds counts, not a scan attached to it as evidence.
    """
    return {row[0]: row[1] for row in db.execute('''SELECT w.official_document_id,o.fingerprint
        FROM word_pdf_imports w JOIN hr_return_rule_outcomes o ON o.import_id=w.id
        JOIN official_documents d ON d.id=w.official_document_id AND d.sha256=w.sha256
        WHERE w.official_document_id IS NOT NULL AND o.sha256=w.sha256 AND o.fingerprint<>'' ''')}


def _resolved_one(db, import_id: int) -> ResolvedEntry | None:
    return next((entry for entry in resolved_decisions(db) if entry.import_id == import_id), None)


# --- Takeover --------------------------------------------------------------------------------


@dataclass(frozen=True)
class ApplyResult:
    import_id: int
    code: str
    handoff_code: str = ''
    document_id: int | None = None
    # Results of other intakes closed in the same step (the scan or the PDF of the same part).
    companions: tuple = ()

    @property
    def applied(self) -> bool:
        return self.code == 'applied'

    @property
    def text(self) -> str:
        return APPLY_CODES.get(self.code, SETTLE_CODES.get(self.code, self.code))


def _rollback(db) -> None:
    try:
        db.rollback()
    except Exception:
        pass


def _record_result(db, import_id: int, code: str, *, handoff_code: str = '', document_id=None) -> None:
    """Store the result of a takeover at the decision; never raises."""
    try:
        with db:
            # A takeover already recorded stays recorded (e.g. a second window that lost the race).
            db.execute('''UPDATE hr_return_rule_outcomes SET applied=?,apply_code=?,handoff_code=?,
                applied_document_id=?,applied_at=? WHERE import_id=? AND (applied=0 OR ?)''',
                       (int(code == 'applied'), code, handoff_code, document_id, now(), import_id,
                        int(code == 'applied')))
    except Exception:
        _rollback(db)


def _analysis_of(item, record) -> tuple[dict | None, candidates_module.PositionalReadings | None]:
    """The analysis a stored decision rests on, with its positional reading."""
    if record['text_source'] == 'layer':
        return _load_analysis(item['parsed_json']), None
    parsed = _load_analysis(record['ocr_parsed_json'])
    positions = None
    if record['positions_json']:
        positions = candidates_module.PositionalReadings(**json.loads(record['positions_json']))
    return parsed, positions


def _fresh_decision(db, item, record, people) -> rules.Decision:
    """The raw decision again, from the stored analysis (no file is read)."""
    stored = decision_of(record)
    if record['error_code']:
        return stored
    parsed, positions = _analysis_of(item, record)
    if parsed is None:
        return stored
    return candidates_module.evaluate_scan_with_r2(db, parsed, item['original_filename'] or '', people,
                                                   sha256=item['sha256'], positions=positions)


def _same(left: rules.Decision, right: rules.Decision) -> bool:
    return all(getattr(left, name) == getattr(right, name) for name in DECISION_FIELDS) and \
        left.creates_part == right.creates_part and left.feedback_cycle_id == right.feedback_cycle_id


def _held_code(db, item) -> str:
    """Why HR keeps an intake by hand: draft, dismissed, goal source or forwarded ('' when none)."""
    if item['reviewed_json']:
        return 'draft'
    if db.execute('SELECT 1 FROM workflow_pdf_state WHERE import_id=? AND dismissed=1', (item['id'],)).fetchone():
        return 'dismissed'
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_goal_origins'").fetchone() and \
            db.execute('SELECT 1 FROM hr_goal_origins WHERE pdf_import_id=?', (item['id'],)).fetchone():
        return 'goal_source'
    from .mail_forwards import external, reserved
    if external(db, item['id']) or reserved(db, item['id']):
        return 'forwarded'
    return ''


def _blocking_code(db, item, decision: rules.Decision, pair: 'PairPlan | None' = None) -> str:
    """Why an accepted intake is not taken over automatically in this version ('' when it is).

    ``pair``: the plan for a PDF and a scan of the same part (``_pair_plan``); its own
    reason against an automatic step comes after the reasons HR keeps an intake by hand.
    """
    if pair is None and decision.reason in ('accepted_rating_from_pdf', 'accepted_rating_from_scan'):
        return 'pair_not_automatic'
    held = _held_code(db, item)
    if held:
        return held
    if decision.document_type == 'feedback':
        stored = _load_analysis(item['parsed_json']) or {}
        return '' if stored.get('data', {}).get('document_kind') == 'feedback' else 'feedback_unclassified'
    if pair is not None:
        return pair.blocking
    if decision.case_id and db.execute('''SELECT 1 FROM official_documents WHERE case_id=? AND document_kind=?
            AND is_current=1''', (decision.case_id, decision.part_kind)).fetchone():
        return 'existing_version'
    return ''


# --- PDF and scan of the same part ------------------------------------------------------------


@dataclass(frozen=True)
class PairPlan:
    """What happens with an accepted intake that has a counterpart of the other kind of file.

    ``kind`` is one of ``PAIR_BOTH_OPEN``, ``PAIR_SCAN_TO_DOCUMENT``, ``PAIR_PDF_TO_SCAN``;
    ``blocking`` the fixed code that keeps it with HR ('' when the step runs without HR);
    ``partner`` the open intake of the other file (A), ``document_id`` the current document (B, C).
    """

    kind: str
    blocking: str = ''
    partner: ResolvedEntry | None = None
    document_id: int | None = None


def _role(decision: rules.Decision) -> str:
    return 'digital' if decision.source == 'digital' else 'scan'


def _not_conducted(decision: rules.Decision) -> bool:
    return decision.reason == 'accepted_not_conducted'


def _document_answer(document, decision: rules.Decision) -> str:
    """Rating (review) or decision on the employment (probation review) of a current document."""
    if decision.document_type == 'probation_review':
        try:
            data = json.loads(document['validation_json'] or '{}').get('data', {})
        except (TypeError, ValueError, AttributeError):
            return ''
        return str(data.get('employment_continues') or '') if isinstance(data, dict) else ''
    if decision.document_type == 'review':
        return document['overall_rating_code'] or ''
    return ''


def _pair_plan(db, entry: ResolvedEntry, entries: list[ResolvedEntry]) -> PairPlan | None:
    """The plan for an accepted intake beside the other kind of file of the same part; reads only.

    None when there is no such counterpart: then nothing changes against before (a current
    document of the same kind of file keeps the intake with HR, ``existing_version``).

    * A (``PAIR_BOTH_OPEN``): the PDF and the scan are both open. Without HR only when they are
      the only open intakes of the part (duplicates aside), both accepted without facts of HR,
      ready, not held by hand, for an existing part, neither says «not conducted», and their
      ratings or decisions do not differ (one of them may be missing). Else ``pair_not_automatic``.
    * B (``PAIR_SCAN_TO_DOCUMENT``): a scan beside the current digital document (no scan attached
      yet). C (``PAIR_PDF_TO_SCAN``): a PDF beside the current document taken over from a scan.
      Without HR only when the intake is the only open one of the part (duplicates aside),
      accepted without facts of HR, not «not conducted», the document is no waiver and has no
      external correction open, and its rating or decision is the same as the one of the intake
      (or the intake has none). Else ``existing_version``.
    """
    decision = entry.decision
    if decision.outcome != rules.ACCEPTED or not decision.case_id or \
            decision.document_type not in PAIR_DOCUMENT_TYPES:
        return None
    role = _role(decision)
    same = [other for other in entries if other.import_id != entry.import_id
            and (other.decision.case_id, other.decision.part_kind) == (decision.case_id, decision.part_kind)
            and other.decision.outcome not in (rules.DUPLICATE, rules.NOT_MD)]
    documents = db.execute('''SELECT d.id,d.variant,c.overall_rating_code,r.source_role,r.evidence_id,
            r.external_followup,r.validation_json
        FROM official_documents d JOIN dialog_cases c ON c.case_id=d.case_id
        LEFT JOIN hr_return_reviews r ON r.document_id=d.id
        WHERE d.case_id=? AND d.document_kind=? AND d.is_current=1''',
                           (decision.case_id, decision.part_kind)).fetchall()
    if documents:
        if len(documents) != 1 or documents[0]['source_role'] is None:
            return None
        document = documents[0]
        if ('scan' if document['source_role'] == 'scan' else 'digital') == role:
            return None
        clear = (not entry.clarified and not same and document['variant'] != 'administrative'
                 and not document['external_followup'] and not _not_conducted(decision)
                 and (not decision.answer or decision.answer == _document_answer(document, decision))
                 and (role == 'digital' or document['evidence_id'] is None))
        kind = PAIR_SCAN_TO_DOCUMENT if role == 'scan' else PAIR_PDF_TO_SCAN
        return PairPlan(kind, '' if clear else 'existing_version', document_id=document['id'])
    partners = [other for other in same if _role(other.decision) != role]
    if not partners:
        return None
    partner = partners[0]
    answers = {value for value in (decision.answer, partner.decision.answer) if value}
    clear = (len(same) == 1 and not entry.clarified and not partner.clarified
             and partner.decision.outcome == rules.ACCEPTED and ready_for_takeover(partner)
             and not decision.creates_part and not partner.decision.creates_part
             and not _not_conducted(decision) and not _not_conducted(partner.decision) and len(answers) <= 1)
    if clear:
        other = db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (partner.import_id,)).fetchone()
        clear = other is not None and other['status'] == 'pending' and not _held_code(db, other)
    return PairPlan(PAIR_BOTH_OPEN, '' if clear else 'pair_not_automatic', partner=partner)


def pair_hint(db, entry: ResolvedEntry, entries: list[ResolvedEntry]) -> str:
    """What happens with an accepted intake of such a pair without HR ('' when nothing special). Never raises."""
    try:
        plan = _pair_plan(db, entry, entries)
    except Exception:
        _rollback(db)
        return ''
    if plan is None or plan.blocking:
        return ''
    return PAIR_HINTS.get((plan.kind, _role(entry.decision)), '')


def _apply_pair(db, item, record, entry: ResolvedEntry, plan: PairPlan, *, handoff_dir, user_id,
                people) -> ApplyResult:
    """Take the step of ``plan`` (no blocking code) for the accepted intake ``item``."""
    decision = entry.decision
    if plan.kind == PAIR_SCAN_TO_DOCUMENT:
        return _attach_scan(db, item['id'], plan.document_id, user_id=user_id, reason=decision.reason)
    if plan.kind == PAIR_PDF_TO_SCAN:
        return _close_pdf_beside_scan(db, item, plan.document_id, user_id=user_id, reason=decision.reason)
    if _role(decision) == 'scan':
        # The PDF is the document: take it over (with its own checks), it attaches this scan.
        first = _apply(db, plan.partner.import_id, handoff_dir=handoff_dir, user_id=user_id, people=people)
        own = next((value for value in first.companions if value.import_id == item['id']), None)
        if own is None:
            # The PDF was not taken over: a passing condition is tried again, else the pair stays with HR.
            # Taken over without this scan: the scan is decided again beside the document.
            code = 'decision_changed' if first.applied else \
                (first.code if first.code in RETRY_CODES else 'pair_not_automatic')
            if code == 'pair_not_automatic':
                _record_result(db, item['id'], code)
            return ApplyResult(item['id'], code, companions=(first,))
        return replace(own, companions=(replace(first, companions=()),))
    result = _apply_document(db, item, record, decision, handoff_dir=handoff_dir, user_id=user_id,
                             pair_scan=plan.partner.import_id)
    if not result.applied or result.document_id is None:
        # The scan stays open; it is decided again beside what came of the PDF.
        return result
    scan = _attach_scan(db, plan.partner.import_id, result.document_id, user_id=user_id,
                        reason=plan.partner.decision.reason)
    return replace(result, companions=(scan,))


def _evidence_dir(item) -> Path:
    return _app_path('STORAGE_ROOT', 'return_evidence') or Path(item['stored_path']).parent.parent / 'return_evidence'


def _attach_scan(db, import_id: int, document_id: int, *, user_id, reason: str) -> ApplyResult:
    """Attach an open scan as evidence to the current document (A, B) and close its intake.

    Through ``return_review.attach_evidence``, which takes no data of the scan, guards against
    the same scan twice and makes the scan the file due for the dossier (``due_file``). Filed
    with the document at the end of the intake process (``file_pending``). A busy lock or
    database leaves the intake as it is (``scan_attach_deferred``); it is tried again.
    """
    item = db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (import_id,)).fetchone()
    if not item or item['status'] != 'pending':
        return ApplyResult(import_id, 'not_pending')
    held = _held_code(db, item)
    if held:
        _record_result(db, import_id, held)
        return ApplyResult(import_id, held)
    from . import return_review
    try:
        state = return_review.view(db, document_id, include_history=False)
        return_review.attach_evidence(db, document_id, path=Path(item['stored_path']),
                                      filename=item['original_filename'] or 'scan.pdf', directory=_evidence_dir(item),
                                      revision=state['revision'], token=state['token'], user_id=user_id,
                                      import_id=import_id)
    except (LockBusyError, sqlite3.OperationalError):
        _rollback(db)
        _record_result(db, import_id, 'scan_attach_deferred')
        return ApplyResult(import_id, 'scan_attach_deferred')
    except (ValueError, LookupError, OSError):
        _rollback(db)
        _record_result(db, import_id, 'precondition_failed')
        return ApplyResult(import_id, 'precondition_failed')
    except Exception as error:
        _rollback(db)
        logger.error('Scan nicht als Nachweis angehängt (%s)', type(error).__name__)
        _record_result(db, import_id, 'technical_error')
        return ApplyResult(import_id, 'technical_error')
    try:
        with db:
            _audit(db, user_id, 'return_rules_scan_attached', 'word_pdf_import', import_id,
                   {'reason': reason, 'document_id': document_id, 'rules_version': RULES_VERSION})
    except Exception:
        _rollback(db)
    _record_result(db, import_id, 'settled_scan_attached', document_id=document_id)
    return ApplyResult(import_id, 'settled_scan_attached', document_id=document_id)


def _close_pdf_beside_scan(db, item, document_id: int, *, user_id, reason: str) -> ApplyResult:
    """Case C, decided here and only here: a PDF beside a document taken over from a scan.

    The PDF is closed the way an outdated version is put aside by hand (reversible) and is
    not handed over; the data of the document stay as they are, nothing of the PDF is taken
    in. Whether contents of the PDF should be added to the document in this case is still
    open with the client; this function is the one place to change that.
    """
    from .hr_workflow import advance_pdf
    with db:
        advance_pdf(db, item['id'], dismissed=1, reason=PDF_BESIDE_SCAN_NOTE)
        _audit(db, user_id, 'return_rules_pdf_beside_scan', 'word_pdf_import', item['id'],
               {'reason': reason, 'document_id': document_id, 'rules_version': RULES_VERSION}, now())
    _record_result(db, item['id'], 'settled_pdf_beside_scan', document_id=document_id)
    return ApplyResult(item['id'], 'settled_pdf_beside_scan', document_id=document_id)


def complete_interrupted_pairs(db, *, user_id=None) -> int:
    """Attach the scans whose attaching to the PDF taken over did not happen yet. Never raises.

    The takeover of the PDF and the attaching of the scan are two transactions; the PDF taken
    over carries the intake of its scan (``reviewed['_rules']['pair_scan']``). A scan whose
    attaching met a busy lock or database is marked ``scan_attach_deferred``. Called by
    ``file_pending`` before anything is filed, so that neither case files the PDF while its
    scan waits. Only scans without a fixed result; not at stage «off». Returns the number attached.
    """
    attached = 0
    try:
        if not available(db) or mode(db) == 'off':
            return 0
        rows = db.execute('''SELECT s.id FROM word_pdf_imports p JOIN word_pdf_imports s
                ON s.id=CASE WHEN json_valid(p.reviewed_json)
                    THEN json_extract(p.reviewed_json,'$._rules.pair_scan') END
            WHERE p.status='imported' AND s.status='pending' AND p.reviewed_json LIKE '%pair_scan%'
            UNION SELECT w.id FROM word_pdf_imports w JOIN hr_return_rule_outcomes o ON o.import_id=w.id
            WHERE w.status='pending' AND o.apply_code='scan_attach_deferred'
            ORDER BY 1''').fetchall()
        for row in rows:
            record = _record(db, row[0])
            if record and (record['apply_code'] or '') not in RETRY_CODES:
                continue
            if apply_accepted(db, row[0], user_id=user_id).code == 'settled_scan_attached':
                attached += 1
    except Exception as error:
        _rollback(db)
        logger.error('Offene Scans zu übernommenen PDF nicht geprüft (%s)', type(error).__name__)
    return attached


def apply_accepted(db, import_id: int, *, handoff_dir=None, user_id=None, people=None,
                   clarified: bool = False) -> ApplyResult:
    """Take over one intake whose resolved outcome is «Angenommen». Never raises.

    The raw decision is computed again from the stored analysis first; when
    it changed, the new one is stored and nothing is taken over. Every
    failing precondition rolls the whole takeover back (including a newly
    created part) and is stored as a fixed code; the intake stays open.

    ``clarified`` selects the intakes HR clarified (taken over as HR's own,
    ``validation_origin='manual'``, with the facts HR gave); without it only
    intakes accepted without a clarification are taken over.
    """
    try:
        return _apply(db, import_id, handoff_dir=handoff_dir, user_id=user_id, people=people, clarified=clarified)
    except Exception as error:
        _rollback(db)
        # Only the type: messages can contain names.
        logger.error('Automatische Übernahme technisch fehlgeschlagen (%s)', type(error).__name__)
        _record_result(db, import_id, 'technical_error')
        return ApplyResult(import_id, 'technical_error')


def _apply(db, import_id, *, handoff_dir, user_id, people, clarified=False) -> ApplyResult:
    if not available(db):
        return ApplyResult(import_id, 'not_available')
    item = db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (import_id,)).fetchone()
    if not item or item['status'] != 'pending':
        return ApplyResult(import_id, 'not_pending')
    record = _record(db, import_id)
    if not record or record['sha256'] != item['sha256'] or record['rules_version'] != RULES_VERSION:
        return ApplyResult(import_id, 'no_decision')
    if unevaluated_count(db, exclude=import_id):
        # Rules between returns need every open intake; fail closed until all are evaluated.
        _record_result(db, import_id, 'others_unevaluated')
        return ApplyResult(import_id, 'others_unevaluated')
    people = people or candidates_module.PersonDirectory(db)
    fresh = _fresh_decision(db, item, record, people)
    if not _same(fresh, decision_of(record)):
        _store_fresh(db, import_id, record, fresh, item, people)
        _record_result(db, import_id, 'decision_changed')
        return ApplyResult(import_id, 'decision_changed')
    entries = resolved_decisions(db)
    entry = next((value for value in entries if value.import_id == import_id), None)
    if entry is None:
        code = 'dismissed'
        _record_result(db, import_id, code)
        return ApplyResult(import_id, code)
    if entry.clarified != clarified:
        # A clarified intake waits for its own button; nothing is recorded.
        return ApplyResult(import_id, 'clarified_pending' if entry.clarified else 'not_clarified')
    if entry.clarified:
        from . import return_clarifications
        again, person = return_clarifications.clarified_decision(
            db, item, record, return_clarifications.given_of(entry.clarification), people)
        if not _same(again, entry.raw) or person != entry.clarification['decision_person']:
            return_clarifications.update_decision(db, import_id, again, person)
            _record_result(db, import_id, 'decision_changed')
            return ApplyResult(import_id, 'decision_changed')
    decision = entry.decision
    if decision.outcome != rules.ACCEPTED:
        return ApplyResult(import_id, 'not_accepted')
    pair = _pair_plan(db, entry, entries)
    blocking = _blocking_code(db, item, decision, pair)
    if blocking:
        _record_result(db, import_id, blocking)
        return ApplyResult(import_id, blocking)
    if pair is not None:
        return _apply_pair(db, item, record, entry, pair, handoff_dir=handoff_dir, user_id=user_id, people=people)
    if decision.document_type == 'feedback':
        if entry.clarified:
            return ApplyResult(import_id, 'not_accepted')
        return _apply_feedback(db, item, decision, handoff_dir=handoff_dir, user_id=user_id)
    return _apply_document(db, item, record, decision, handoff_dir=handoff_dir, user_id=user_id,
                           clarification=entry.clarification)


def _store_fresh(db, import_id, record, fresh: rules.Decision, item, people) -> None:
    parsed, positions = _analysis_of(item, record)
    person = _person_of(db, parsed, fresh, item['original_filename'] or '', people) if parsed else ''
    evaluation = Evaluation(fresh, parsed, record['text_source'], record['ocr_code'],
                            json.loads(record['ocr_facts_json'] or '{}'), positions, record['error_code'], person)
    store_evaluation(db, import_id, evaluation)


def _apply_feedback(db, item, decision: rules.Decision, *, handoff_dir, user_id) -> ApplyResult:
    from . import word_feedback
    from .hr_workflow import advance_pdf
    stored = _load_analysis(item['parsed_json']) or {}
    fields = {key: value for key, value in (stored.get('feedback_fields') or {}).items()
              if key in word_feedback.FIELDS and isinstance(value, str)}
    archive_dir = _app_path('STORAGE_ROOT', 'feedback_bundles')
    db.execute('BEGIN IMMEDIATE')
    try:
        late_bundle = word_feedback.confirm_feedback(
            db, item['id'], cycle_id=decision.feedback_cycle_id, manager_pn=decision.feedback_manager_pn,
            fields=fields, reason='', user_id=user_id,
            handoff_dir=Path(handoff_dir) if handoff_dir is not None else None, archive_dir=archive_dir)
        advance_pdf(db, item['id'])
        _audit(db, user_id, 'return_rules_applied', 'word_pdf_import', item['id'],
               {'reason': decision.reason, 'rules_version': RULES_VERSION})
        db.commit()
    except (ValueError, LookupError):
        _rollback(db)
        _record_result(db, item['id'], 'precondition_failed')
        return ApplyResult(item['id'], 'precondition_failed')
    except Exception:
        _rollback(db)
        _record_result(db, item['id'], 'technical_error')
        return ApplyResult(item['id'], 'technical_error')
    handoff_code = ''
    if late_bundle and handoff_dir is not None:
        try:
            from .feedback_workflow import publish
            handoff_code = 'staged' if publish(db, late_bundle) == 'staged' else 'handoff_failed'
        except Exception:
            _rollback(db)
            handoff_code = 'handoff_failed'
    _record_result(db, item['id'], 'applied', handoff_code=handoff_code)
    return ApplyResult(item['id'], 'applied', handoff_code)


def _app_path(key: str, *parts: str):
    try:
        from flask import current_app, has_app_context
        if has_app_context() and current_app.config.get(key):
            return Path(current_app.config[key]).joinpath(*parts)
    except Exception:
        pass
    return None


def _apply_document(db, item, record, decision: rules.Decision, *, handoff_dir, user_id,
                    clarification: dict | None = None, pair_scan: int | None = None) -> ApplyResult:
    """Take over a document; with ``clarification`` as HR's own takeover with the facts HR gave.

    ``pair_scan``: the open scan of the same part that is attached right after (A); kept with
    the takeover (``reviewed['_rules']['pair_scan']``) so that an interruption in between is
    completed by ``complete_interrupted_pairs``.
    """
    from .word_pdf_imports import confirm_import
    parsed, _positions = _analysis_of(item, record)
    if parsed is None:
        _record_result(db, item['id'], 'technical_error')
        return ApplyResult(item['id'], 'technical_error')
    given_codes: list[str] = []
    if clarification is not None:
        from . import return_clarifications
        given_codes = return_clarifications.given_codes(clarification, decision)
        person = clarification['decision_person']
        assignment = clarification['assignment']
        user_id = clarification['user_id']
    else:
        person, assignment = record['person_number'], ''
    db.execute('BEGIN IMMEDIATE')
    try:
        part = _part_for(db, decision, parsed, person, assignment=assignment)
        reviewed = reviewed_for(db, item, parsed, decision, part, text_source=record['text_source'],
                                given=given_codes if clarification is not None else None)
        if pair_scan is not None:
            reviewed['_rules']['pair_scan'] = pair_scan
        stored =(_load_analysis(item['parsed_json']) or {}).get('data', {})
        differs = bool(stored.get('manager_pn')) and stored['manager_pn'] != part['manager_pn']
        if clarification is not None:
            from . import return_clarifications
            reason = return_clarifications.note(given_codes) + (' ' + MANAGER_DIFFERS_NOTE if differs else '')
        else:
            reason = MANAGER_DIFFERS_REASON if differs else ''
        document_id = confirm_import(db, item['id'], reviewed=reviewed, assignment=part['employment_assignment'],
                                     case_id=part['case_id'], historical=False, reason=reason, user_id=user_id,
                                     validation_origin='manual' if clarification is not None else 'automatic')
    except _Stop as stop:
        _rollback(db)
        _record_result(db, item['id'], stop.code)
        return ApplyResult(item['id'], stop.code)
    except (ValueError, LookupError):
        _rollback(db)
        _record_result(db, item['id'], 'precondition_failed')
        return ApplyResult(item['id'], 'precondition_failed')
    except Exception:
        _rollback(db)
        _record_result(db, item['id'], 'technical_error')
        return ApplyResult(item['id'], 'technical_error')
    if document_id is None:
        # confirm_import found the same content as an earlier takeover and closed it as a duplicate.
        _record_result(db, item['id'], 'settled_duplicate')
        return ApplyResult(item['id'], 'settled_duplicate')
    try:
        with db:
            details = {'reason': decision.reason, 'document_id': document_id, 'rules_version': RULES_VERSION,
                       'text_source': record['text_source'], 'clarified': given_codes}
            if pair_scan is not None:
                details['pair_scan'] = pair_scan
            _audit(db, user_id, 'return_rules_applied', 'word_pdf_import', item['id'], details)
    except Exception:
        _rollback(db)
    # Filed at the end of the intake process (``file_pending``), not here.
    handoff_code = _filing_state(db, document_id, handoff_dir)
    _record_result(db, item['id'], 'applied', handoff_code=handoff_code, document_id=document_id)
    settle_superseded(db, decision.case_id or part['case_id'], decision.part_kind, user_id=user_id)
    return ApplyResult(item['id'], 'applied', handoff_code, document_id)


def _filing_state(db, document_id: int, handoff_dir) -> str:
    """Handoff code right after a takeover: '' without outbox, else «pending» (also at D or E)."""
    return '' if handoff_dir is None else 'pending'


def _handoff(db, document_id: int, handoff_dir, user_id) -> str | None:
    """Dossier handoff as the old automation does it, only where the existing logic allows it.

    None: nothing was copied and no unclear handoff state arose, and a
    later attempt can succeed (outbox not reachable, database busy, another
    Outlook or filing step holds the shared lock); the document stays
    «pending» and is tried again by the next ``file_pending``. A handoff
    whose state is unclear (``hr_return_handoffs`` processing or uncertain)
    is never repeated automatically: ``handoff_failed``, HR clarifies it on
    the page of the document. ``return_review.handoff`` hands over the file
    now due: the scan when there is one, else the PDF.
    """
    from . import return_review
    try:
        state = return_review.view(db, document_id, include_history=False)
        return_review.handoff(db, document_id, directory=Path(handoff_dir), revision=state['revision'],
                              token=state['token'], user_id=user_id)
        return 'staged'
    except Exception as error:
        _rollback(db)
        return _after_failed_handoff(db, document_id, handoff_dir, error)


def _outbox_reachable(handoff_dir) -> bool:
    try:
        Path(handoff_dir).mkdir(parents=True, exist_ok=True)
        return Path(handoff_dir).is_dir()
    except OSError:
        return False


def _after_failed_handoff(db, document_id: int, handoff_dir, error: Exception) -> str | None:
    try:
        row = db.execute("SELECT 1 FROM hr_return_handoffs WHERE document_id=? AND status IN ('processing','uncertain')",
                         (document_id,)).fetchone()
        if row:
            return 'handoff_failed'
        from . import return_review
        state = return_review.view(db, document_id, include_history=False)
        if state['locally_staged'] and not state['due_file']:
            # Filed meanwhile by another window or by hand: nothing is due any more. A PDF filed
            # earlier alone does not make a failed scan «staged».
            return 'staged'
    except Exception:
        _rollback(db)
    if isinstance(error, OSError) and _outbox_reachable(handoff_dir):
        # The outbox is there, so this document's own original could not be read. Waiting does
        # not help it and must not hold up the others: HR clarifies it on the page of the document.
        return 'handoff_failed'
    if isinstance(error, TRANSIENT_ERRORS):
        return None
    return 'handoff_failed'


def _pending_documents(db, *, by_hand: bool) -> list[tuple[int | None, int]]:
    """(import_id or None, document_id) of what ``file_pending`` files, in this order:

    * taken over by the return rules and «pending» (filed at the end of an intake process);
    * a file due beside one handed over (or tried) already, that is the scan after the PDF:
      ``hr_return_status.due_file`` without a handoff of that file and without external clarification;
    * a scan the rules attached to a document that was never handed over (``settled_scan_attached``);
    * the documents held back for the signature check before migration 019
      (``hr_return_filing_backlog``) the same way, only ``by_hand`` unless
      ``FILE_BACKLOG_AUTOMATICALLY``.

    A file whose handoff is unclear or failed is never taken here: HR clarifies it on the page.
    Neither, unless ``by_hand``, the PDF of a pair whose scan is still an open intake.
    """
    result: dict[int, int | None] = {}
    for row in db.execute("""SELECT import_id,applied_document_id FROM hr_return_rule_outcomes
            WHERE applied=1 AND handoff_code='pending' AND applied_document_id IS NOT NULL ORDER BY import_id"""):
        result.setdefault(row['applied_document_id'], row['import_id'])
    due = """SELECT s.document_id,(SELECT MAX(o.import_id) FROM hr_return_rule_outcomes o
            WHERE o.applied=1 AND o.applied_document_id=s.document_id) AS import_id
        FROM hr_return_status s WHERE s.is_current=1 AND s.due_file<>'' AND NOT s.external_open
        AND NOT EXISTS(SELECT 1 FROM hr_return_handoffs h WHERE h.document_id=s.document_id AND h.file_role=s.due_file)"""
    for row in db.execute(due + ' AND (s.locally_staged OR EXISTS(SELECT 1 FROM hr_return_handoffs t '
                          'WHERE t.document_id=s.document_id)) ORDER BY s.document_id'):
        result.setdefault(row['document_id'], row['import_id'])
    # A scan the rules attached to a document that was never handed over (e.g. taken over by
    # hand): the scan is the file due and goes out like any other at the end of the intake.
    for row in db.execute(due + """ AND s.due_file='scan' AND EXISTS(SELECT 1 FROM hr_return_rule_outcomes a
            WHERE a.apply_code='settled_scan_attached' AND a.applied_document_id=s.document_id)
            ORDER BY s.document_id"""):
        result.setdefault(row['document_id'], row['import_id'])
    if by_hand or FILE_BACKLOG_AUTOMATICALLY:
        for row in db.execute(due + ' AND s.document_id IN (SELECT document_id FROM hr_return_filing_backlog) '
                              'ORDER BY s.document_id'):
            result.setdefault(row['document_id'], row['import_id'])
    # The PDF of a pair waits while its scan is still an open intake (attaching failed, HR
    # decides): else the PDF would go out alone and the scan in addition later. «Jetzt ablegen»
    # (``by_hand``) files it all the same.
    held = set() if by_hand else _waiting_for_scan(db)
    return [(import_id, document_id) for document_id, import_id in result.items() if document_id not in held]


def _waiting_for_scan(db) -> set[int]:
    """Documents whose PDF is due while the scan of the same part is known and still open (A)."""
    return {row[0] for row in db.execute('''SELECT p.official_document_id FROM word_pdf_imports p
        JOIN word_pdf_imports s ON s.id=CASE WHEN json_valid(p.reviewed_json)
            THEN json_extract(p.reviewed_json,'$._rules.pair_scan') END
        JOIN hr_return_status v ON v.document_id=p.official_document_id AND v.due_file='document'
        WHERE p.status='imported' AND p.reviewed_json LIKE '%pair_scan%' AND s.status='pending'
            AND NOT EXISTS(SELECT 1 FROM workflow_pdf_state w WHERE w.import_id=s.id AND w.dismissed=1)''')}


def pending_count(db, *, by_hand: bool = True) -> int:
    """Documents taken over whose filing in the dossier outbox is still to come. 0 on any failure.

    ``by_hand``: as «Jetzt ablegen» counts them (with the held back ones), else as the end of
    an intake process does.
    """
    try:
        if not available(db):
            return 0
        return len(_pending_documents(db, by_hand=by_hand))
    except Exception:
        _rollback(db)
        return 0


def _record_filing(db, import_id: int | None, document_id: int, code: str) -> None:
    if import_id is None:
        return
    with db:
        # Only a pending or held back result changes; «staged» also replaces a failure another
        # window recorded, unless the handoff of the other file of the document is still unclear.
        db.execute("""UPDATE hr_return_rule_outcomes SET handoff_code=? WHERE import_id=?
            AND (handoff_code IN ('pending','signature_required') OR (?='staged' AND handoff_code='handoff_failed'
                AND NOT EXISTS(SELECT 1 FROM hr_return_handoffs h WHERE h.document_id=?
                    AND h.status IN ('processing','uncertain'))))""",
                   (code, import_id, code, document_id))


def file_pending(db, handoff_dir, user_id=None, *, time_budget=None, limit=None, by_hand=False) -> dict:
    """File every document with a file due in the dossier outbox (``_pending_documents``). Never raises.

    Called once at the end of an intake process (upload, inbox scan, run of
    the list) and by «Jetzt ablegen» (``by_hand``: also the documents held
    back before migration 019). Each document goes through ``_handoff``
    (``return_review.handoff``), which hands over the file now due: the
    scan when there is one, else the PDF, also at D or E. The result per
    document is ``staged`` or ``handoff_failed``; ``scan_required`` counts
    the documents filed that carry the note «Scan erforderlich».
    Idempotent: a document filed already has no file due any more.

    When the outbox is not reachable before a copy (or the database or the
    shared Outlook lock is busy), the document stays «pending», the pass
    stops (``interrupted``) and the next call tries again. An original that
    cannot be read while the outbox is there fails alone (``handoff_failed``)
    and does not hold up the others. ``limit`` and ``time_budget`` (seconds, checked between
    documents, at least one is tried) end a pass early; ``remaining`` counts
    what is still to file by such a pass. A technical failure also ends the pass
    (``interrupted`` and ``technical``). Without ``handoff_dir`` nothing is done.
    First ``complete_interrupted_pairs`` attaches a scan whose PDF was taken over without it.
    """
    result = {code: 0 for code in FILING_CODES}
    result.update(scan_required=0, remaining=0, interrupted=False, technical=False)
    if handoff_dir is None:
        return result
    started = time.monotonic()
    try:
        if not available(db):
            return result
        # A scan whose attaching to the PDF taken over was interrupted comes first: never the PDF without it.
        complete_interrupted_pairs(db, user_id=user_id)
        done = 0
        for import_id, document_id in _pending_documents(db, by_hand=by_hand):
            if (limit is not None and done >= limit) or \
                    (time_budget is not None and done and time.monotonic() - started >= time_budget):
                break
            code = _handoff(db, document_id, handoff_dir, user_id)
            if code is None:
                # No details: messages of the error can contain a path.
                logger.warning('Personaldossier-Ausgang nicht erreichbar; Ablage folgt später')
                result['interrupted'] = True
                break
            _record_filing(db, import_id, document_id, code)
            result[code] += 1
            if code == 'staged' and _scan_missing(db, document_id):
                result['scan_required'] += 1
            done += 1
    except Exception as error:
        _rollback(db)
        logger.error('Ablage im Personaldossier-Ausgang technisch fehlgeschlagen (%s)', type(error).__name__)
        result.update(interrupted=True, technical=True)
    result['remaining'] = pending_count(db, by_hand=by_hand)
    return result


def _scan_missing(db, document_id: int) -> bool:
    row = db.execute('SELECT scan_missing FROM hr_return_status WHERE document_id=?', (document_id,)).fetchone()
    return bool(row and row[0])


# --- Conversation part -----------------------------------------------------------------------


def _cycle_exists(db, year: int) -> bool:
    return db.execute('SELECT 1 FROM cycles WHERE review_year=? AND outlook_year=?', (year, year + 1)).fetchone() \
        is not None


def form_data(parsed: dict, decision: rules.Decision, person_number: str, assignment: str = '') -> dict:
    """Form values of an intake as the rules read them, completed by the decision.

    A scan contributes only person (from the rules), period, conversation
    date and «conducted»; its OCR reading of the manager and of the optional
    answers is not trusted (as in the rules).
    """
    scan = decision.source != 'digital'
    source = (parsed.get('ocr_candidates') or parsed.get('data', {})) if scan else parsed.get('data', {})
    keys = SCAN_FORM_KEYS if scan else FORM_KEYS
    data = {key: str(source.get(key) or '') for key in keys}
    for key in FORM_KEYS:
        data.setdefault(key, '')
    data['document_kind'] = decision.part_kind or ('outlook' if decision.document_type == 'outlook' else 'review')
    data['probation'] = 'ja' if decision.document_type == 'probation_review' else 'nein'
    data['pn'] = person_number
    if not scan and source.get('ans'):
        data['ans'] = str(source['ans'])
    if assignment:
        # The employment HR chose narrows a new part as it narrowed the rules.
        data['ans'] = assignment
    return data


def _part_for(db, decision: rules.Decision, parsed: dict, person_number: str, *, assignment: str = '') -> dict:
    """The existing part of the decision, or a new one (inside the caller's transaction)."""
    from .part_responsibilities import resolve
    if not decision.creates_part:
        if not decision.case_id:
            raise _Stop('precondition_failed')
        return resolve(db, decision.case_id, decision.part_kind)
    if not person_number:
        raise _Stop('part_creation_failed')
    data = form_data(parsed, decision, person_number, assignment)
    if decision.document_type == 'probation_review':
        return _create_probation_part(db, data)
    if decision.document_type != 'review':
        raise _Stop('part_creation_failed')
    from .import_periods import review_year
    from .return_assignment import create_received_part
    try:
        year = review_year(data, parsed.get('period_original', {}) or {})
    except ValueError:
        raise _Stop('part_creation_failed') from None
    if not _cycle_exists(db, year):
        raise _Stop('no_cycle')
    selection = {**data, 'period_end': data.get('period_end') or f'{year}-12-31'}
    try:
        return create_received_part(db, selection, normalize_review=True)
    except ValueError:
        raise _Stop('part_creation_failed') from None


def _probation_manager(db, employment, start: str, end: str) -> str:
    """The single manager with a reporting line for the employment during probation."""
    rows = db.execute('''SELECT DISTINCT manager_person_number FROM manager_assignments WHERE employment_id=?
        AND (valid_from='' OR valid_from<=?) AND (valid_to='' OR valid_to>=?)''',
                      (employment['id'], end, start)).fetchall()
    return rows[0][0] if len(rows) == 1 else ''


def _create_probation_part(db, data: dict) -> dict:
    """A new probation part with the period of ``return_rules.probation_period``.

    Entry to the end of probation, cut at an earlier exit. The form period
    is ignored (as in the rules); the manager comes from the form, else from
    the single reporting line during probation. Same follow-up steps as
    ``return_assignment.create_received_part``.
    """
    from .dialog_events import _create_manual_event
    from .part_responsibilities import resolve
    employment, problem, _detail = rules._probation_employment(db, data)
    if problem:
        raise _Stop('part_creation_failed')
    start, end = rules.probation_period(employment)
    manager = data.get('manager_pn') or _probation_manager(db, employment, start, end)
    if not manager:
        raise _Stop('part_manager_unclear')
    year = int(end[:4])
    if not _cycle_exists(db, year):
        raise _Stop('no_cycle')
    try:
        event_id = _create_manual_event(db, employee_pn=data['pn'], assignment_number=employment['assignment_number'],
                                        manager_pn=manager, event_type='probation_review', required_scope='review_only',
                                        review_year=year, period_start=start, period_end=end, reason=NEW_PART_REASON,
                                        commit=False)
    except ValueError:
        raise _Stop('part_creation_failed') from None
    event = db.execute('SELECT * FROM dialog_events WHERE event_id=?', (event_id,)).fetchone()
    db.execute('UPDATE manager_assignments SET active=0 WHERE id=?', (event['manager_assignment_id'],))
    if not db.execute('SELECT 1 FROM dialog_events WHERE employment_id=? AND review_year=? AND sap_leading=1',
                      (event['employment_id'], year)).fetchone():
        db.execute('UPDATE dialog_events SET sap_leading=1 WHERE event_id=?', (event_id,))
    db.execute("UPDATE dialog_events SET source='rule' WHERE event_id=?", (event_id,))
    return resolve(db, event_id, 'review')


# --- Reviewed data -----------------------------------------------------------------------------


def _valid_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


def reviewed_for(db, item, parsed: dict, decision: rules.Decision, part: dict, *, text_source: str,
                 given: list[str] | None = None) -> dict:
    """The reviewed return ``confirm_import`` takes, built from analysis and decision.

    Rating or decision come from the decision of the rules. Period and
    conversation date are set to valid values where the form gives none
    (deterministic, recorded like the old automation in
    ``period_normalization``/``filled_fields`` and ``dialog_date_normalization``):

    * regular review: the form period clamped to year and employment
      (``import_periods.normalize``); when that does not lie within the
      part, the period of the part;
    * probation review and outlook: the period of the part (the rules ignore
      the form period there);
    * conversation date: kept when it is a valid date and, for a review, not
      before the period; else left empty, and ``confirm_import`` fills in
      the current date as for a manual takeover. Not conducted: empty.

    A digital form contributes its contents as the old automation takes
    them. A scan (or a former workbook version) contributes no contents:
    they are marked unavailable, so that no empty goals or texts replace
    anything.

    ``given`` lists the codes of the facts HR supplied (``return_review.GIVEN_BY_HR``);
    they are already part of the decision and are only recorded.
    """
    scan = decision.source != 'digital'
    legacy = 'MD-DATENBLOCK' in str(parsed.get('text') or '')
    data = form_data(parsed, decision, part['employee_pn'])
    data['ans'] = part['employment_assignment']
    if scan:
        data['manager_pn'] = part['manager_pn']
    else:
        data['manager_pn'] = data.get('manager_pn') or part['manager_pn']
    not_conducted = decision.reason == 'accepted_not_conducted'
    if not_conducted and not scan and parsed.get('unavailable_content'):
        # As the older automation: a waiver with unclear contents is checked by hand.
        raise _Stop('precondition_failed')
    data['conducted'] = 'nein' if not_conducted else ('' if data.get('conducted') == 'nein' else data.get('conducted', ''))
    kind = data['document_kind']
    probation = data['probation'] == 'ja'
    data['rating'] = decision.rating if kind == 'review' and not probation and not not_conducted else ''
    data['employment_continues'] = decision.employment_decision if probation and not not_conducted else ''
    reviewed: dict = {'data': data}
    original_period = parsed.get('period_original', {}) or {}
    if kind == 'review' and not probation:
        from .import_periods import normalize
        employment = db.execute('SELECT * FROM employment_assignments WHERE person_number=? AND assignment_number=?',
                                (part['employee_pn'], part['employment_assignment'])).fetchone()
        try:
            period = normalize(data, employment, int(part['review_year']))
        except (ValueError, TypeError):
            period = {'period_start': part['period_start'], 'period_end': part['period_end']}
            origin = 'part_period'
        else:
            origin = 'employment_year'
        if not part['period_start'] <= period['period_start'] <= period['period_end'] <= part['period_end']:
            period, origin = {'period_start': part['period_start'], 'period_end': part['period_end']}, 'part_period'
    else:
        period, origin = {'period_start': part['period_start'], 'period_end': part['period_end']}, 'part_period'
    changed = {key: {'original': data.get(key) or original_period.get(key, ''), 'value': value, 'origin': origin}
               for key, value in period.items() if value != data.get(key)}
    if changed:
        reviewed['period_normalization'] = changed
        reviewed['filled_fields'] = {key: {'value': value['value'], 'origin': value['origin']}
                                     for key, value in changed.items()}
    data.update(period)
    dialog_date = data.get('dialog_date', '')
    reason = ''
    if not_conducted:
        reason = 'not_conducted' if dialog_date else ''
    elif dialog_date and not _valid_date(dialog_date):
        reason = 'invalid'
    elif dialog_date and kind == 'review' and dialog_date < data['period_start']:
        reason = 'before_period'
    if reason:
        reviewed['dialog_date_normalization'] = {'original': dialog_date, 'value': '', 'origin': reason}
        data['dialog_date'] = ''
    if scan or legacy:
        for group in CONTENT_GROUPS:
            reviewed[group] = {} if group in ('narratives', 'assessments') else []
        reviewed['unavailable_content'] = list(CONTENT_GROUPS)
        reviewed['content_warnings'] = ['Inhalte nicht automatisch übernommen (Scan oder frühere Version); '
                                        'massgebend ist das Original.']
    else:
        for group in CONTENT_GROUPS:
            reviewed[group] = deepcopy(parsed.get(group, {} if group in ('narratives', 'assessments') else []))
        reviewed['content_warnings'] = list(parsed.get('content_warnings', []))
        reviewed['unavailable_content'] = list(parsed.get('unavailable_content', []))
        for entry in reviewed['unavailable_content']:
            group, _, name = entry.partition('.')
            if name and isinstance(reviewed.get(group), dict):
                reviewed[group].pop(name, None)
            elif group in reviewed:
                reviewed[group] = {} if group in ('narratives', 'assessments') else []
        for key in ('performance_goals', 'development_goals'):
            for goal in reviewed[key]:
                goal.pop('evidence', None)
        if parsed.get('validation'):
            reviewed['format_validation'] = {**parsed['validation'], 'sha256': item['sha256']}
    if parsed.get('form_name_hint'):
        reviewed['identity_basis'] = parsed['form_name_hint']
    reviewed.update(scope=part['official_scope'] or part['suggested_scope'],
                    source_role='scan' if scan else 'digital', scan_required=False)
    reviewed['_rules'] = {'version': RULES_VERSION, 'reason': decision.reason, 'text_source': text_source,
                          'source': decision.source}
    if given is not None:
        reviewed['_rules']['clarified'] = list(given)
    return reviewed


# --- Batch and settling ------------------------------------------------------------------------


@dataclass(frozen=True)
class BatchResult:
    counts: dict
    handoff_counts: dict
    backup: str = ''
    # Accepted intakes still to be tried (only with ``only_ready``; else 0).
    remaining: int = 0


def ready_for_takeover(entry: ResolvedEntry) -> bool:
    """Accepted, and no earlier attempt ended with a fixed reason against a takeover."""
    return entry.decision.outcome == rules.ACCEPTED and (entry.record.get('apply_code') or '') in RETRY_CODES


def _app_backup(db) -> str:
    """A backup with the app's existing mechanism; returns the file name."""
    from flask import current_app
    from .operations import create_system_backup
    config = current_app.config
    result = create_system_backup(db, database_path=Path(config['DATABASE']),
                                  storage_root=Path(config['STORAGE_ROOT']),
                                  dossier_root=Path(config['DOSSIER_HANDOFF_ROOT']),
                                  backup_root=Path(config['BACKUP_ROOT']), keep=config['BACKUP_KEEP'])
    return result['filename']


SELECTIONS = ('plain', 'clarified')


def in_selection(entry: ResolvedEntry, selection: str) -> bool:
    """``plain``: accepted without a clarification of HR; ``clarified``: accepted with one."""
    return entry.clarified == (selection == 'clarified')


def _targets(db, only_ready: bool, selection: str = 'plain') -> list[int]:
    check = ready_for_takeover if only_ready else (lambda entry: entry.decision.outcome == rules.ACCEPTED)
    chosen = [entry for entry in resolved_decisions(db) if check(entry) and in_selection(entry, selection)]
    # Digital PDFs first: where a PDF and a scan of the same new part are both open, the PDF
    # becomes the document and the scan follows as its evidence.
    return [entry.import_id for entry in sorted(chosen, key=lambda entry: _role(entry.decision) != 'digital')]


def apply_all_accepted(db, *, handoff_dir=None, user_id=None, limit=None, backup=None, time_budget=None,
                       only_ready=False, selection: str = 'plain') -> BatchResult:
    """Take over all open accepted intakes; counts per result code. Never raises.

    Before the first writing step a backup is made (``backup``: a callable
    returning a name; by default the app's own backup when an app context
    exists). When the backup fails or cannot be made, nothing is taken over.
    Nothing is taken over either while open intakes are not evaluated yet
    (``others_unevaluated``): the rules between returns need all of them.

    ``limit`` and ``time_budget`` (seconds, checked between intakes) end a
    batch early; ``only_ready`` skips intakes an earlier attempt already
    stopped with a fixed reason, so that a run in several batches tries
    each intake once and ``remaining`` counts what is left.

    ``selection`` ``plain`` takes over the intakes accepted without facts of
    HR (as automatic takeovers); ``clarified`` those HR clarified (each as
    a takeover of the HR person who gave the facts). Never both in one batch.
    """
    started = time.monotonic()
    counts: dict[str, int] = {}
    handoffs: dict[str, int] = {}
    if selection not in SELECTIONS:
        return BatchResult({'technical_error': 1}, {})
    clarified = selection == 'clarified'
    try:
        targets = _targets(db, only_ready, selection)
        unevaluated = unevaluated_count(db)
    except Exception:
        _rollback(db)
        return BatchResult({'technical_error': 1}, {})
    if not targets:
        return BatchResult({}, {})
    if unevaluated:
        return BatchResult({'others_unevaluated': len(targets)}, {}, remaining=len(targets) if only_ready else 0)
    if limit is not None:
        targets = targets[:limit]
    backup_name = ''
    try:
        if backup is not None:
            backup_name = backup(db) or ''
        else:
            from flask import has_app_context
            if not has_app_context():
                # No way to make a backup: nothing is taken over.
                return BatchResult({'backup_failed': len(targets)}, {}, 'failed')
            backup_name = _app_backup(db)
    except Exception:
        _rollback(db)
        return BatchResult({'backup_failed': len(targets)}, {}, 'failed')
    people = candidates_module.PersonDirectory(db)
    # Intakes closed already as the scan or the PDF of a pair taken over in this batch.
    done: set[int] = set()
    for import_id in targets:
        if import_id in done:
            continue
        if time_budget is not None and counts and time.monotonic() - started >= time_budget:
            break
        result = apply_accepted(db, import_id, handoff_dir=handoff_dir, user_id=user_id, people=people,
                                clarified=clarified)
        for value in (result, *result.companions):
            done.add(value.import_id)
            counts[value.code] = counts.get(value.code, 0) + 1
            if value.handoff_code:
                handoffs[value.handoff_code] = handoffs.get(value.handoff_code, 0) + 1
    remaining = 0
    if only_ready:
        try:
            remaining = len(_targets(db, True, selection))
        except Exception:
            _rollback(db)
    return BatchResult(counts, handoffs, backup_name, remaining)


def _duplicate_original(db, entry: ResolvedEntry, entries: list[ResolvedEntry]):
    """The original a duplicate repeats: ``(import id or None, original known)``.

    Same file: the current official document with that file (its intake, if
    it came as a PDF). Same content: the earlier open intake of the same
    part and source with the same content, else the intake the current
    document of that part was taken over from.
    """
    decision = entry.decision
    if decision.reason == 'duplicate_file':
        row = db.execute('''SELECT w.id FROM official_documents d JOIN word_pdf_imports w
            ON w.official_document_id=d.id WHERE d.sha256=? ORDER BY w.id LIMIT 1''', (decision.sha256,)).fetchone()
        if row:
            return row['id'], True
        exists = db.execute('SELECT 1 FROM official_documents WHERE sha256=?', (decision.sha256,)).fetchone()
        return None, bool(exists)
    role = 'digital' if decision.source == 'digital' else 'scan'
    for other in entries:
        if other.import_id >= entry.import_id:
            break
        raw = other.raw
        if (raw.case_id, raw.part_kind) == (decision.case_id, decision.part_kind) and \
                ('digital' if raw.source == 'digital' else 'scan') == role and raw.fingerprint == decision.fingerprint:
            return other.import_id, True
    if decision.fingerprint:
        # A copy of a document taken over already.
        row = db.execute('''SELECT w.id FROM word_pdf_imports w
            JOIN hr_return_rule_outcomes o ON o.import_id=w.id
            JOIN official_documents d ON d.id=w.official_document_id
            WHERE d.case_id=? AND d.document_kind=? AND d.is_current=1 AND o.sha256=w.sha256 AND o.fingerprint=?
            ORDER BY w.id LIMIT 1''', (decision.case_id, decision.part_kind, decision.fingerprint)).fetchone()
        if row:
            return row['id'], True
    return None, False


def settle(db, import_id: int, *, user_id=None, by_hr: bool = False) -> ApplyResult:
    """Close a duplicate or a document without MD form as HR does by hand. Never raises.

    Duplicate: status ``duplicate`` with ``duplicate_of`` the original intake
    (empty when the original came by another way); the original itself stays
    as it is, open or taken over. No MD document:
    classified ``not_md`` and dismissed, like the manual action. ``by_hr``:
    HR confirmed it for this one intake in the list (other note).
    """
    try:
        return _settle(db, import_id, user_id=user_id, by_hr=by_hr)
    except Exception as error:
        _rollback(db)
        logger.error('Automatisches Erledigen technisch fehlgeschlagen (%s)', type(error).__name__)
        _record_result(db, import_id, 'technical_error')
        return ApplyResult(import_id, 'technical_error')


SETTLEABLE = (rules.DUPLICATE, rules.NOT_MD)


def settleable(entry: ResolvedEntry) -> bool:
    """A duplicate or a document without MD form that no earlier attempt stopped."""
    return entry.decision.outcome in SETTLEABLE and (entry.record.get('apply_code') or '') in RETRY_CODES


def settle_all(db, *, user_id=None, time_budget=None, limit=None) -> dict:
    """Settle every open duplicate and document without MD form, in batches. Never raises.

    Returns ``{'counts': {code: n}, 'remaining': n}``; an intake an attempt
    could not settle keeps its code and is not tried again.
    """
    started = time.monotonic()
    counts: dict[str, int] = {}
    try:
        targets = [entry.import_id for entry in resolved_decisions(db) if settleable(entry)]
    except Exception:
        _rollback(db)
        return {'counts': {'technical_error': 1}, 'remaining': 0}
    for index, import_id in enumerate(targets):
        if limit is not None and index >= limit:
            break
        if time_budget is not None and counts and time.monotonic() - started >= time_budget:
            break
        code = settle(db, import_id, user_id=user_id).code
        counts[code] = counts.get(code, 0) + 1
    try:
        remaining = sum(1 for entry in resolved_decisions(db) if settleable(entry))
    except Exception:
        _rollback(db)
        remaining = 0
    return {'counts': counts, 'remaining': remaining}


# Reasons under which HR may close one intake in the list as «kein MD-Dokument».
NOT_MD_REASONS = ('scan_no_form', 'scan_no_text', 'not_md_document')
NOT_MD_BY_HR = 'Von HR in der Prüfliste geprüft: kein MD-Dokument.'


def settle_not_md(db, import_id: int, *, user_id=None) -> ApplyResult:
    """HR closes one intake the rules could not read as a form: no MD document. Never raises.

    Only for an open intake whose current decision is «kein MD-Formular» or
    an unreadable scan without form (``NOT_MD_REASONS``); the same steps as
    the manual action «kein MD-Dokument» (reversible on the review page).
    """
    try:
        if not available(db):
            return ApplyResult(import_id, 'not_available')
        item = db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (import_id,)).fetchone()
        if not item or item['status'] != 'pending':
            return ApplyResult(import_id, 'not_pending')
        entry = _resolved_one(db, import_id)
        if entry is None:
            return ApplyResult(import_id, 'no_decision')
        if entry.decision.reason not in NOT_MD_REASONS:
            return ApplyResult(import_id, 'not_settleable')
        if item['reviewed_json']:
            return ApplyResult(import_id, 'draft')
        _close_not_md(db, item, NOT_MD_BY_HR, user_id)
        return ApplyResult(import_id, 'settled_not_md')
    except Exception as error:
        _rollback(db)
        logger.error('Erledigen als kein MD-Dokument technisch fehlgeschlagen (%s)', type(error).__name__)
        return ApplyResult(import_id, 'technical_error')


def _close_not_md(db, item, reason: str, user_id) -> None:
    from .hr_workflow import advance_pdf, stamp
    reviewed = _load_analysis(item['parsed_json']) or {}
    reviewed['_intake'] = {'classification': 'not_md', 'classified_at': stamp()}
    with db:
        db.execute('UPDATE word_pdf_imports SET reviewed_json=? WHERE id=?',
                   (json.dumps(reviewed, ensure_ascii=False), item['id']))
        advance_pdf(db, item['id'], dismissed=1, reason=reason)
        _audit(db, user_id, 'word_pdf_not_md', 'word_pdf_import', item['id'], {'reason': reason}, now())
    _record_result(db, item['id'], 'settled_not_md')


def _settle(db, import_id, *, user_id, by_hr=False) -> ApplyResult:
    if not available(db):
        return ApplyResult(import_id, 'not_available')
    item = db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (import_id,)).fetchone()
    if not item or item['status'] != 'pending':
        return ApplyResult(import_id, 'not_pending')
    entries = resolved_decisions(db)
    entry = next((value for value in entries if value.import_id == import_id), None)
    if entry is None:
        return ApplyResult(import_id, 'no_decision')
    decision = entry.decision
    if decision.outcome not in (rules.DUPLICATE, rules.NOT_MD):
        return ApplyResult(import_id, 'not_settleable')
    if item['reviewed_json']:
        _record_result(db, import_id, 'draft')
        return ApplyResult(import_id, 'draft')
    timestamp = now()
    if decision.reason == 'superseded_incomplete':
        _close_superseded(db, item, user_id)
        return ApplyResult(import_id, 'settled_superseded')
    if decision.outcome == rules.DUPLICATE:
        original, known = _duplicate_original(db, entry, entries)
        if not known:
            _record_result(db, import_id, 'original_unknown')
            return ApplyResult(import_id, 'original_unknown')
        case_id = decision.case_id or None
        if case_id and not db.execute('SELECT 1 FROM dialog_cases WHERE case_id=?', (case_id,)).fetchone():
            case_id = None
        reviewed = {'_rules': {'version': RULES_VERSION, 'reason': decision.reason}}
        note = ('Als Dublette erledigt (Rücklaufregeln, von HR in der Prüfliste bestätigt).' if by_hr
                else 'Automatisch als Dublette erkannt (Rücklaufregeln).')
        with db:
            db.execute("""UPDATE word_pdf_imports SET status='duplicate',duplicate_of=?,reviewed_json=?,case_id=?,
                review_note=?,reviewed_by=?,reviewed_at=? WHERE id=? AND status='pending'""",
                       (original, json.dumps(reviewed, ensure_ascii=False), case_id, note, user_id, timestamp,
                        import_id))
            _audit(db, user_id, 'return_rules_settled', 'word_pdf_import', import_id,
                   {'reason': decision.reason, 'duplicate_of': original}, timestamp)
        _record_result(db, import_id, 'settled_duplicate')
        return ApplyResult(import_id, 'settled_duplicate')
    _close_not_md(db, item, 'Automatisch: kein MD-Formular erkannt (Rücklaufregeln).', user_id)
    return ApplyResult(import_id, 'settled_not_md')


def _close_superseded(db, item, user_id) -> None:
    """Close an incomplete version the way HR puts an outdated one aside by hand (reversible)."""
    from .hr_workflow import advance_pdf
    with db:
        advance_pdf(db, item['id'], dismissed=1, reason=SUPERSEDED_NOTE)
        _audit(db, user_id, 'return_rules_superseded', 'word_pdf_import', item['id'],
               {'reason': 'superseded_incomplete', 'rules_version': RULES_VERSION}, now())
    _record_result(db, item['id'], 'settled_superseded')


def settle_superseded(db, case_id: str, part_kind: str, *, user_id=None) -> int:
    """After a takeover: close the open incomplete versions of the part it made obsolete. Never raises.

    Only intakes the rules between returns now decide as
    ``superseded_incomplete`` for this part (they arrived before the version
    taken over, and still needed a request). A failure leaves them open; they
    then show up as settleable in the list. Returns the number closed.
    """
    closed = 0
    try:
        if not case_id or not db.execute('''SELECT 1 FROM hr_return_rule_outcomes o
                JOIN word_pdf_imports w ON w.id=o.import_id
                WHERE w.status='pending' AND o.sha256=w.sha256 AND o.case_id=? AND o.part_kind=? AND o.outcome=?
                LIMIT 1''', (case_id, part_kind, rules.REQUEST)).fetchone():
            return 0
        for entry in resolved_decisions(db):
            decision = entry.decision
            if decision.reason != 'superseded_incomplete' or decision.case_id != case_id or \
                    decision.part_kind != part_kind:
                continue
            item = db.execute("SELECT * FROM word_pdf_imports WHERE id=? AND status='pending'",
                              (entry.import_id,)).fetchone()
            if item is None or item['reviewed_json']:
                continue
            try:
                _close_superseded(db, item, user_id)
                closed += 1
            except Exception as error:
                _rollback(db)
                logger.error('Unvollständige Version nicht erledigt (%s)', type(error).__name__)
    except Exception as error:
        _rollback(db)
        logger.error('Unvollständige Versionen nicht geprüft (%s)', type(error).__name__)
    return closed


# --- Intake ----------------------------------------------------------------------------------


def _current_user_id():
    try:
        from flask import g, has_request_context
        if has_request_context() and getattr(g, 'user', None):
            return g.user['id']
    except Exception:
        pass
    return None


def on_staged(db, import_id: int, *, setting: str | None = None, handoff_dir=None, ocr=None) -> ApplyResult | None:
    """Called by ``stage_pdf`` after the intake is committed. Never raises.

    ``propose``: decide and store. ``apply``: additionally take over an
    accepted intake at once; it is filed in the dossier outbox by the caller
    at the end of the intake process (``file_pending``). ``off``: nothing.
    """
    try:
        setting = setting or mode(db)
        if setting not in ('propose', 'apply') or not available(db):
            return None
        row = db.execute("SELECT * FROM word_pdf_imports WHERE id=? AND status='pending'", (import_id,)).fetchone()
        if not row:
            return None
        reader = ocr if ocr is not None else ocr_reader()
        store_evaluation(db, import_id, evaluate_import(db, row, ocr=reader))
        if setting != 'apply':
            return None
        if unevaluated_count(db):
            # A small rest of older intakes is evaluated here; a larger one stops the takeover.
            evaluate_pending(db, ocr=reader, time_budget=STAGED_EVALUATION_BUDGET)
        return apply_accepted(db, import_id, handoff_dir=handoff_dir, user_id=_current_user_id())
    except Exception as error:
        _rollback(db)
        logger.error('Rücklaufregeln beim Eingang technisch fehlgeschlagen (%s)', type(error).__name__)
        return None
