"""Requests for returns with outcome «Nachfordern»: one encrypted mail per manager.

A return that is clearly assigned but lacks the overall rating (or the
decision on continued employment) is asked for again from the manager who
filled it in. HR starts a batch once; it either sends at once or leaves
Outlook drafts, always S/MIME-encrypted through the existing adapter. The
text has a fixed default that HR may edit for this one batch.

* ``plan``          which open returns would be asked for now, grouped by
                    manager, and which are left out with a fixed reason.
* ``start`` / ``step`` a batch in short steps (time budget, limit); each mail
                    is reserved (``processing``, committed) before Outlook is
                    called, so that no manager gets a second mail in a batch.
* ``request_state`` the request of every open intake: valid (sent or draft,
                    same file), or unclear after an interruption.
* ``release`` / ``resolve_unclear`` HR frees a request again or says what
                    happened to an interrupted mail.

A request counts for an intake only while its ``sha256`` is the one of the
request (migration 018). Audit entries and log messages hold ids, counts and
codes only, never names or mail texts. Nothing raises to the route for a
failing mail; it ends as a fixed code.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import logging
from pathlib import Path
from string import Formatter
import time

from webapp.adapters.outlook import EncryptionVerificationError, OutlookDraftAdapter, OutlookUnavailableError

from . import return_decisions as decisions
from . import return_rules as rules

logger = logging.getLogger(__name__)

ADAPTER_EXTENSION = 'md_return_request_outlook'
BATCH_TIMEOUT = timedelta(minutes=30)
MODES = ('send', 'draft')

DEFAULT_SUBJECT = 'Mitarbeitenden-Dialog: Bitte Unterlagen vollständig nachreichen'
DEFAULT_BODY = """{greeting}

Bei den folgenden Unterlagen zum Mitarbeitenden-Dialog fehlt eine Angabe:

{liste}

Bitte ergänze das Formular und sende es vollständig als PDF S/MIME-verschlüsselt erneut an {sender_email}.

Vielen Dank.

Freundliche Grüsse
HR"""
PLACEHOLDERS = ('greeting', 'liste', 'sender_email')
SUBJECT_LIMIT = 200
BODY_LIMIT = 10000

# What is missing, per reason of the rules (one line of the list).
MISSING_TEXTS = {
    'rating_missing': 'Gesamtbeurteilung fehlt',
    'rating_not_recognized': 'Gesamtbeurteilung nicht erkennbar',
    'decision_missing': 'Entscheid zur Weiterbeschäftigung fehlt',
    'scan_rating_unreadable': 'Gesamtbeurteilung nicht erkennbar',
}
# Why a return to be asked for is left out of the batch.
EXCLUSIONS = {
    'no_email': 'Mailadresse der Führungskraft fehlt',
    'no_manager': 'Führungskraft nicht bestimmbar',
    'complete_version': 'Vollständige Version liegt vor',
    'newer_version': 'Neuere Version liegt vor',
}
ERROR_CODES = {
    'outlook_unavailable': 'Outlook nicht verfügbar',
    'encryption_unverified': 'Verschlüsselung von Outlook nicht bestätigt',
    'technical_error': 'Technischer Fehler',
    'released_by_hr': 'Von HR wieder freigegeben',
    'confirmed_by_hr': 'Von HR in Outlook bestätigt',
}
# Failures after which the batch stops: the next mail would fail the same way.
STOPPING = ('outlook_unavailable', 'encryption_unverified', 'outlook_error')
STOP_CODES = {
    '': '',
    'outlook_unavailable': 'Outlook ist nicht verfügbar. Der Versand der Nachforderungen wurde angehalten.',
    'encryption_unverified': 'Outlook hat die Verschlüsselung nicht bestätigt. Der Versand der Nachforderungen wurde angehalten.',
    'outlook_error': 'Outlook meldete einen unerwarteten Fehler. Der Versand der Nachforderungen wurde angehalten; '
                     'bitte den Ausgang der letzten Mail in Outlook prüfen.',
    'switched_off': 'Die automatische Auswertung wurde ausgeschaltet. Der Versand der Nachforderungen wurde angehalten.',
    'expired': 'Der Versand der Nachforderungen wurde unterbrochen, weil er länger als 30 Minuten nicht weiterlief.',
    'no_progress': 'Der Versand der Nachforderungen kam nicht weiter und wurde angehalten.',
    'replaced': 'Ein neuerer Versand der Nachforderungen wurde gestartet.',
}
STATUS_TEXTS = {'sent_confirmed': 'gesendet', 'draft_created': 'Entwurf in Outlook'}
VALID = ('sent_confirmed', 'draft_created')
UNCLEAR_TEXT = 'Ausgang unklar – bitte in Outlook prüfen'


def available(db) -> bool:
    """Migrations 015 and 018 are present."""
    try:
        if not decisions.available(db):
            return False
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='hr_return_request_items'").fetchone() is not None
    except Exception:
        return False


def outlook_adapter():
    """The Outlook adapter; a test puts a stand-in into ``app.extensions``."""
    try:
        from flask import current_app, has_app_context
        if has_app_context() and current_app.extensions.get(ADAPTER_EXTENSION) is not None:
            return current_app.extensions[ADAPTER_EXTENSION]
    except Exception:
        pass
    return OutlookDraftAdapter()


def _stamp() -> str:
    return decisions.now()


# --- State of the requests --------------------------------------------------------------------


def request_state(db) -> dict[int, dict]:
    """The request of each open intake: ``{'status', 'at', 'mode', 'message_id', 'documents'}``.

    ``status`` is ``sent_confirmed`` or ``draft_created`` for a valid request
    (item not released, same file), or ``processing`` when the mail of the
    latest request was interrupted (outcome unclear). Intakes without either
    are not in the result.
    """
    if not available(db):
        return {}
    result: dict[int, dict] = {}
    for row in db.execute('''SELECT i.import_id,m.id AS message_id,m.status,m.updated_at,b.mode,
            (SELECT COUNT(*) FROM hr_return_request_items x WHERE x.message_id=m.id) AS documents
            FROM hr_return_request_items i JOIN hr_return_request_messages m ON m.id=i.message_id
            JOIN hr_return_request_batches b ON b.id=m.batch_id
            JOIN word_pdf_imports w ON w.id=i.import_id
            WHERE w.status='pending' AND i.sha256=w.sha256 AND i.released_at=''
              AND m.status IN ('processing','sent_confirmed','draft_created')
            ORDER BY m.id'''):
        known = result.get(row['import_id'])
        if known and known['status'] in VALID and row['status'] == 'processing':
            continue
        result[row['import_id']] = {'status': row['status'], 'at': row['updated_at'], 'mode': row['mode'],
                                    'message_id': row['message_id'], 'documents': row['documents']}
    return result


def requested_ids(db) -> set[int]:
    """Open intakes with a valid request (sent or Outlook draft, same file)."""
    try:
        return {import_id for import_id, state in request_state(db).items() if state['status'] in VALID}
    except Exception as error:
        logger.error('Nachforderungen nicht lesbar (%s)', type(error).__name__)
        return set()


def without_requested(db, rows) -> list:
    """``rows`` of open intakes without those waiting for a requested complete version."""
    requested = requested_ids(db)
    return [row for row in rows if row['id'] not in requested]


# --- Plan ---------------------------------------------------------------------------------------


def _role(decision: rules.Decision) -> str:
    return 'digital' if decision.source == 'digital' else 'scan'


def _part_key(entry) -> tuple:
    decision = entry.decision
    part = decision.case_id or f'new:{entry.person_number}:{decision.document_type}'
    return part, decision.part_kind, _role(decision)


def _later_version(entry, entries) -> str:
    """'complete_version' / 'newer_version' when a later open intake of the same part and source exists."""
    key = _part_key(entry)
    later = [other for other in entries if other.import_id > entry.import_id and _part_key(other) == key
             and other.decision.outcome != rules.DUPLICATE]
    if any(other.decision.outcome == rules.ACCEPTED for other in later):
        return 'complete_version'
    return 'newer_version' if later else ''


def _employee(db, number: str):
    if not number:
        return None
    return db.execute('SELECT pn,first_name,last_name,email,salutation FROM employees WHERE pn=?',
                      (number,)).fetchone()


def _form_manager(db, item, record, decision: rules.Decision) -> str:
    """Manager number on a digital form when the stock knows the person ('' otherwise)."""
    if decision.source != 'digital' or item is None:
        return ''
    parsed, _positions = decisions._analysis_of(item, record)
    number = str(((parsed or {}).get('data') or {}).get('manager_pn') or '')
    return number if _employee(db, number) else ''


def _recipient(db, entry, item) -> tuple[str, str, str]:
    """``(manager number, year of the part, exclusion code)`` of one return to ask for.

    The responsible manager of the existing part (as the reminders find
    them); a digital form that names another manager of the stock
    (``manager_differs``) goes to the manager on the form, who filled it in.
    A part still to be created: only the manager on a digital form.
    """
    decision = entry.decision
    form_manager = _form_manager(db, item, entry.record, decision)
    if decision.creates_part or not decision.case_id:
        return (form_manager, '', '') if form_manager else ('', '', 'no_manager')
    from .part_responsibilities import resolve
    try:
        part = resolve(db, decision.case_id, decision.part_kind or 'review')
    except ValueError:
        return '', '', 'no_manager'
    year = str(part.get('review_year') or '') if decision.part_kind != 'outlook' else ''
    if decision.notice == 'manager_differs' and form_manager:
        return form_manager, year, ''
    return part['manager_pn'], year, ''


def _person_label(db, entry) -> str:
    number = entry.person_number
    row = db.execute('SELECT first_name,last_name FROM persons WHERE person_number=?', (number,)).fetchone() \
        if number else None
    name = f"{row['first_name']} {row['last_name']}".strip() if row else ''
    return name or (f'Personalnummer {number}' if number else 'Person offen')


def _document_label(decision: rules.Decision, year: str) -> str:
    if decision.document_type == 'probation_review':
        return 'Rückblick Probezeit'
    return f'Rückblick {year}' if year else 'Rückblick'


def plan(db, entries=None) -> dict:
    """The returns that would be asked for now. Reads only; never raises.

    ``groups``: one per manager with the returns of the mail; ``excluded``:
    returns to ask for that cannot be asked for now, with a fixed reason.
    Returns with a valid or unclear request are in neither.
    """
    empty = {'groups': [], 'excluded': [], 'documents': 0, 'messages': 0}
    if not available(db) or decisions.mode(db) == 'off':
        return empty
    try:
        entries = decisions.resolved_decisions(db) if entries is None else entries
        state = request_state(db)
        wanted = [entry for entry in entries if entry.decision.outcome == rules.REQUEST
                  and entry.import_id not in state]
        groups: dict[str, dict] = {}
        excluded = []
        for entry in wanted:
            item = db.execute('SELECT * FROM word_pdf_imports WHERE id=?', (entry.import_id,)).fetchone()
            person = _person_label(db, entry)
            code = _later_version(entry, entries)
            manager_pn, year, problem = ('', '', '') if code else _recipient(db, entry, item)
            code = code or problem
            manager = _employee(db, manager_pn) if not code else None
            if not code and manager is None:
                code = 'no_manager'
            if not code and not (manager['email'] or '').strip():
                code = 'no_email'
            document = _document_label(entry.decision, year)
            if code:
                excluded.append({'import_id': entry.import_id, 'person': person, 'document': document,
                                 'reason': code, 'reason_text': EXCLUSIONS[code]})
                continue
            group = groups.setdefault(manager_pn, {
                'manager_pn': manager_pn, 'manager_name': f"{manager['first_name']} {manager['last_name']}".strip(),
                'first_name': (manager['first_name'] or '').strip(), 'salutation': manager['salutation'] or '',
                'email': manager['email'].strip(), 'items': []})
            missing = MISSING_TEXTS.get(entry.decision.reason, MISSING_TEXTS['rating_missing'])
            group['items'].append({'import_id': entry.import_id, 'sha256': entry.decision.sha256 or (item['sha256'] if item else ''),
                                   'reason': entry.decision.reason, 'line': f'{person} · {document}: {missing}'})
        ordered = sorted(groups.values(), key=lambda group: (group['manager_name'], group['manager_pn']))
        return {'groups': ordered, 'excluded': excluded, 'documents': sum(len(group['items']) for group in ordered),
                'messages': len(ordered)}
    except Exception as error:
        decisions._rollback(db)
        logger.error('Nachforderungsliste technisch nicht bestimmbar (%s)', type(error).__name__)
        return empty


# --- Text ---------------------------------------------------------------------------------------


def _fields(text: str) -> list[str]:
    try:
        parts = list(Formatter().parse(text))
    except ValueError:
        raise ValueError('Ungültiger Platzhalter im Mailtext: geschweifte Klammern prüfen.') from None
    names = []
    for _literal, name, spec, conversion in parts:
        if name is None:
            continue
        if name not in PLACEHOLDERS or spec or conversion:
            raise ValueError('Ungültiger Platzhalter im Mailtext: {' + name[:30] + '}. '
                             'Möglich sind {greeting}, {liste} und {sender_email}.')
        names.append(name)
    return names


def templates(subject_template: str = '', body_template: str = '') -> tuple[str, str]:
    """The subject and text templates of a batch, checked; empty means the default. Raises ValueError."""
    subject = str(subject_template or '').strip() or DEFAULT_SUBJECT
    body = str(body_template or '').replace('\r\n', '\n').strip() or DEFAULT_BODY
    if len(subject) > SUBJECT_LIMIT or '\n' in subject or '\r' in subject:
        raise ValueError('Der Betreff muss eine Zeile mit höchstens 200 Zeichen sein.')
    if len(body) > BODY_LIMIT:
        raise ValueError('Der Text ist zu lang (höchstens 10000 Zeichen).')
    if 'liste' in _fields(subject):
        raise ValueError('Der Platzhalter {liste} gehört in den Text, nicht in den Betreff.')
    if 'liste' not in _fields(body):
        raise ValueError('Im Text fehlt der Platzhalter {liste}. Ohne ihn weiss die Führungskraft nicht, '
                         'welche Unterlagen fehlen.')
    return subject, body


def greeting(group: dict) -> str:
    """«Liebe Vorname» / «Lieber Vorname» / «Hallo», as in the Word mails."""
    first_name = (group.get('first_name') or '').strip()
    if not first_name:
        return 'Hallo'
    salutation = (group.get('salutation') or '').strip().casefold()
    return {'frau': 'Liebe', 'herr': 'Lieber'}.get(salutation, 'Hallo') + ' ' + first_name


def compose(group: dict, items: list[dict], *, sender_email: str, subject_template: str = '',
            body_template: str = '') -> tuple[str, str]:
    """Subject and HTML text of the mail to one manager. Raises ValueError for an invalid template."""
    from .word_dispatch import _mail_html
    subject, body = templates(subject_template, body_template)
    values = {'greeting': greeting(group), 'sender_email': sender_email,
              'liste': '\n'.join('- ' + item['line'] for item in items)}
    try:
        return subject.format_map(values), _mail_html(body.format_map(values))
    except (ValueError, KeyError, IndexError, AttributeError):
        raise ValueError('Ungültiger Platzhalter im Mailtext.') from None


def preview(db, *, sender_email: str, manager_pn: str = '', subject_template: str = '',
            body_template: str = '') -> dict:
    """The personalised mail of one manager of the plan (the first one by default). Raises ValueError."""
    groups = plan(db)['groups']
    if not groups:
        raise ValueError('Es gibt nichts nachzufordern.')
    group = next((value for value in groups if value['manager_pn'] == manager_pn), groups[0])
    subject, body_html = compose(group, group['items'], sender_email=sender_email,
                                 subject_template=subject_template, body_template=body_template)
    return {'subject': subject, 'body_html': body_html, 'recipient': group['email'], 'manager_pn': group['manager_pn']}


# --- Batch --------------------------------------------------------------------------------------


def _database_path(db) -> str:
    try:
        return next(row[2] for row in db.execute('PRAGMA database_list') if row[1] == 'main') or ''
    except Exception:
        return ''


@contextmanager
def outlook_lock(db):
    """The one reservation boundary of all Outlook routes (``outlook_lock.serialized_goal_delivery``).

    ValueError when another Outlook operation runs, here or in another process.
    """
    path = _database_path(db)
    if not path:
        # A database in memory (tests of single functions): no other process can share it.
        yield
        return
    from .outlook_lock import package_lock
    with package_lock(Path(path).with_suffix('.dispatch')):
        yield


def _batch_row(row) -> dict:
    return dict(row)


def get(db, batch_id) -> dict | None:
    """A batch with the counts of its mails."""
    if batch_id is None or not available(db):
        return None
    row = db.execute('SELECT * FROM hr_return_request_batches WHERE id=?', (batch_id,)).fetchone()
    if not row:
        return None
    batch = _batch_row(row)
    counts = {'sent_confirmed': 0, 'draft_created': 0, 'processing': 0, 'failed': 0}
    documents = {'sent_confirmed': 0, 'draft_created': 0}
    errors: dict[str, int] = {}
    for message in db.execute('''SELECT m.status,m.error_code,COUNT(i.import_id) AS documents
            FROM hr_return_request_messages m LEFT JOIN hr_return_request_items i ON i.message_id=m.id
            WHERE m.batch_id=? GROUP BY m.id''', (batch_id,)):
        counts[message['status']] = counts.get(message['status'], 0) + 1
        if message['status'] in documents:
            documents[message['status']] += message['documents']
        if message['status'] == 'failed':
            errors[message['error_code']] = errors.get(message['error_code'], 0) + 1
    batch.update(counts=counts, documents=documents, errors=errors,
                 messages=sum(counts.values()))
    return batch


def active(db) -> dict | None:
    """The batch still going on, if any; one idle for longer than the timeout is closed."""
    if not available(db):
        return None
    row = db.execute("SELECT * FROM hr_return_request_batches WHERE finished_at='' ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    try:
        idle = datetime.now().astimezone() - datetime.fromisoformat(row['updated_at'])
    except (TypeError, ValueError):
        idle = BATCH_TIMEOUT
    if idle >= BATCH_TIMEOUT:
        _finish(db, row['id'], 'expired')
        return None
    return get(db, row['id'])


def _finish(db, batch_id: int, stop_code: str = '', user_id=None) -> None:
    stamp = _stamp()
    with db:
        changed = db.execute("""UPDATE hr_return_request_batches SET stop_code=?,finished_at=?,updated_at=?
            WHERE id=? AND finished_at=''""", (stop_code, stamp, stamp, batch_id)).rowcount
        if changed:
            batch = db.execute('SELECT user_id FROM hr_return_request_batches WHERE id=?', (batch_id,)).fetchone()
            counts = {row['status']: row['n'] for row in db.execute(
                'SELECT status,COUNT(*) AS n FROM hr_return_request_messages WHERE batch_id=? GROUP BY status',
                (batch_id,))}
            decisions._audit(db, user_id if user_id is not None else batch['user_id'], 'return_requests_finished',
                             'hr_return_request_batches', batch_id, {'stop_code': stop_code, 'messages': counts},
                             stamp)


def start(db, *, mode: str, sender_email: str, subject_template: str = '', body_template: str = '',
          user_id=None) -> int:
    """A new batch with the text for all its mails; a batch still going on is closed. Raises ValueError."""
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    if mode not in MODES:
        raise ValueError('Bitte «Jetzt senden» oder «Als Entwürfe in Outlook ablegen» wählen.')
    subject, body = templates(subject_template, body_template)
    current = plan(db)
    if not current['messages']:
        raise ValueError('Es gibt nichts nachzufordern.')
    running = active(db)
    if running:
        _finish(db, running['id'], 'replaced', user_id)
    stamp = _stamp()
    edited = subject != DEFAULT_SUBJECT or body != DEFAULT_BODY
    with db:
        batch_id = db.execute('''INSERT INTO hr_return_request_batches(user_id,mode,sender_email,subject_template,
            body_template,excluded_count,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)''',
                              (user_id, mode, sender_email, subject, body, len(current['excluded']), stamp,
                               stamp)).lastrowid
        decisions._audit(db, user_id, 'return_requests_started', 'hr_return_request_batches', batch_id,
                         {'mode': mode, 'messages': current['messages'], 'documents': current['documents'],
                          'excluded': len(current['excluded']), 'edited': edited}, stamp)
    return batch_id


def _still_open(db, entry_item: dict, entries_by_id: dict, people) -> bool:
    """Right before the mail: the intake is still open, «Nachfordern», unchanged and not asked for."""
    import_id = entry_item['import_id']
    item = db.execute('''SELECT w.* FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
        WHERE w.id=? AND w.status='pending' AND COALESCE(s.dismissed,0)=0''', (import_id,)).fetchone()
    entry = entries_by_id.get(import_id)
    if item is None or entry is None or entry.decision.outcome != rules.REQUEST:
        return False
    if (entry_item['sha256'] or '') != (item['sha256'] or ''):
        return False
    record = decisions._record(db, import_id)
    if not record or record['sha256'] != item['sha256'] or record['rules_version'] != decisions.RULES_VERSION:
        return False
    if not entry.clarified:
        fresh = decisions._fresh_decision(db, item, record, people)
        if not decisions._same(fresh, decisions.decision_of(record)):
            # The rules decide otherwise now (e.g. master data changed): keep that and leave it out.
            decisions._store_fresh(db, import_id, record, fresh, item, people)
            return False
    return not db.execute('''SELECT 1 FROM hr_return_request_items i JOIN hr_return_request_messages m
        ON m.id=i.message_id WHERE i.import_id=? AND i.sha256=? AND i.released_at=''
        AND m.status IN ('processing','sent_confirmed','draft_created')''', (import_id, item['sha256'])).fetchone()


def _keep_unclear(db, batch: dict, message_id: int, documents: int, error: Exception) -> str:
    """Outlook failed somewhere between creating and sending: the mail may exist.

    The row stays 'processing' («Ausgang unklar», HR decides) and the batch stops instead of
    repeating the mail.
    """
    logger.error('Nachforderung in Outlook fehlgeschlagen (%s)', type(error).__name__)
    try:
        with db:
            decisions._audit(db, batch['user_id'], 'return_request_message', 'hr_return_request_messages',
                             message_id, {'batch_id': batch['id'], 'status': 'processing',
                                          'error_code': 'outlook_error', 'documents': documents,
                                          'mode': batch['mode']}, _stamp())
    except Exception:
        decisions._rollback(db)
    return 'outlook_error'


def _send_one(db, batch: dict, group: dict, adapter, entries_by_id: dict, people) -> str:
    """Reserve, send or draft, and record the mail to one manager. Returns a status or error code."""
    items = []
    for entry_item in group['items']:
        try:
            if _still_open(db, entry_item, entries_by_id, people):
                items.append(entry_item)
        except Exception as error:
            decisions._rollback(db)
            logger.error('Nachforderung: Eingang nicht prüfbar (%s)', type(error).__name__)
    if not items:
        return 'dropped'
    subject, body_html = compose(group, items, sender_email=batch['sender_email'],
                                 subject_template=batch['subject_template'], body_template=batch['body_template'])
    stamp = _stamp()
    try:
        db.execute('BEGIN IMMEDIATE')
        if db.execute('SELECT 1 FROM hr_return_request_messages WHERE batch_id=? AND manager_pn=?',
                      (batch['id'], group['manager_pn'])).fetchone():
            db.rollback()
            return 'dropped'
        message_id = db.execute('''INSERT INTO hr_return_request_messages(batch_id,manager_pn,recipient_email,subject,
            body_html,status,created_at,updated_at) VALUES (?,?,?,?,?,'processing',?,?)''',
                                (batch['id'], group['manager_pn'], group['email'], subject, body_html, stamp,
                                 stamp)).lastrowid
        for entry_item in items:
            db.execute('INSERT INTO hr_return_request_items(message_id,import_id,sha256,reason) VALUES (?,?,?,?)',
                       (message_id, entry_item['import_id'], entry_item['sha256'], entry_item['reason']))
        db.execute('UPDATE hr_return_request_batches SET updated_at=? WHERE id=?', (stamp, batch['id']))
        # Committed before Outlook: an interruption leaves 'processing', never a blind second mail.
        db.commit()
    except Exception as error:
        decisions._rollback(db)
        logger.error('Nachforderung nicht reserviert (%s)', type(error).__name__)
        return 'technical_error'
    code = ''
    response = None
    try:
        method = adapter.send_encrypted if batch['mode'] == 'send' else adapter.create_encrypted_draft
        response = method(sender_email=batch['sender_email'], recipient_email=group['email'], subject=subject,
                          body_html=body_html, attachments=[])
        if not getattr(response, 'encryption_flag_verified', False):
            code = 'encryption_unverified'
    except OutlookUnavailableError as error:
        # The adapter says whether Outlook failed before anything could exist. If it failed after
        # handing the mail over, or left a draft behind, the outcome is as open as below.
        if getattr(error, 'outcome_uncertain', False):
            return _keep_unclear(db, batch, message_id, len(items), error)
        code = 'outlook_unavailable'
    except EncryptionVerificationError:
        code = 'encryption_unverified'
    except Exception as error:
        return _keep_unclear(db, batch, message_id, len(items), error)
    status = 'failed' if code else ('sent_confirmed' if batch['mode'] == 'send' else 'draft_created')
    stamp = _stamp()
    try:
        with db:
            db.execute('''UPDATE hr_return_request_messages SET status=?,error_code=?,outlook_entry_id=?,updated_at=?
                WHERE id=? AND status='processing' ''',
                       (status, code, str(getattr(response, 'entry_id', '') or '') if not code else '', stamp,
                        message_id))
            decisions._audit(db, batch['user_id'], 'return_request_message', 'hr_return_request_messages', message_id,
                             {'batch_id': batch['id'], 'status': status, 'error_code': code, 'documents': len(items),
                              'mode': batch['mode']}, stamp)
    except Exception as error:
        # The mail may exist: the row stays 'processing' and the list shows «Ausgang unklar».
        decisions._rollback(db)
        logger.error('Ergebnis der Nachforderung nicht gespeichert (%s)', type(error).__name__)
        return 'technical_error'
    return code or status


def step(db, batch_id: int, *, adapter=None, user_id=None, time_budget=None, limit=None) -> dict | None:
    """One step of the active batch ``batch_id``; returns the batch afterwards, or None.

    None when ``batch_id`` is not the active batch. Mails are made one manager
    after the other until ``limit`` managers or ``time_budget`` seconds are
    reached; the plan is computed again for every step, so that a return
    taken over, settled or asked for in between drops out. Raises ValueError
    only when another Outlook operation runs at the same time.
    """
    batch = active(db)
    if not batch or batch['id'] != batch_id:
        return None
    if decisions.mode(db) == 'off':
        _finish(db, batch_id, 'switched_off', user_id)
        return get(db, batch_id)
    started = time.monotonic()
    with outlook_lock(db):
        entries = decisions.resolved_decisions(db)
        current = plan(db, entries)
        done = {row['manager_pn'] for row in db.execute(
            'SELECT manager_pn FROM hr_return_request_messages WHERE batch_id=?', (batch_id,))}
        todo = [group for group in current['groups'] if group['manager_pn'] not in done]
        entries_by_id = {entry.import_id: entry for entry in entries}
        from . import return_candidates
        people = return_candidates.PersonDirectory(db)
        adapter = adapter if adapter is not None else outlook_adapter()
        processed = 0
        for group in todo:
            if limit is not None and processed >= limit:
                break
            if time_budget is not None and processed and time.monotonic() - started >= time_budget:
                break
            try:
                code = _send_one(db, batch, group, adapter, entries_by_id, people)
            except ValueError:
                # The stored template no longer fits (should not happen: checked at the start).
                code = 'technical_error'
            processed += 1
            if code in STOPPING:
                _finish(db, batch_id, code, user_id)
                return get(db, batch_id)
        if processed >= len(todo):
            _finish(db, batch_id, '', user_id)
        elif not processed:
            _finish(db, batch_id, 'no_progress', user_id)
    return get(db, batch_id)


def result_lines(batch: dict) -> list[str]:
    """Result of a finished batch in plain language (counts and fixed reasons only)."""
    from .return_overview import number
    lines = []
    counts, documents = batch['counts'], batch['documents']
    if counts.get('sent_confirmed'):
        value = counts['sent_confirmed']
        lines.append(f"{number(value)} {'Mail' if value == 1 else 'Mails'} gesendet "
                     f"({number(documents['sent_confirmed'])} {'Unterlage' if documents['sent_confirmed'] == 1 else 'Unterlagen'}).")
    if counts.get('draft_created'):
        value = counts['draft_created']
        lines.append(f"{number(value)} {'Entwurf' if value == 1 else 'Entwürfe'} in Outlook abgelegt "
                     f"({number(documents['draft_created'])} {'Unterlage' if documents['draft_created'] == 1 else 'Unterlagen'}).")
    for code, value in sorted(batch['errors'].items()):
        lines.append(f'{number(value)} fehlgeschlagen: {ERROR_CODES.get(code, ERROR_CODES["technical_error"])}.')
    if counts.get('processing'):
        lines.append(f"{number(counts['processing'])} mit unklarem Ausgang; bitte in Outlook prüfen.")
    if batch['excluded_count']:
        lines.append(f"{number(batch['excluded_count'])} ausgeschlossen (Grund in der Liste).")
    if batch['stop_code']:
        lines.append(STOP_CODES.get(batch['stop_code'], ''))
    return [line for line in lines if line] or ['Es wurde nichts nachgefordert.']


# --- Corrections by HR --------------------------------------------------------------------------


def release(db, import_id: int, *, user_id=None) -> bool:
    """«Nochmals nachfordern lassen»: the valid request of an open intake no longer counts."""
    if not available(db):
        return False
    stamp = _stamp()
    with db:
        released = db.execute('''UPDATE hr_return_request_items SET released_at=?,released_by=?
            WHERE import_id=? AND released_at='' AND message_id IN (SELECT id FROM hr_return_request_messages
            WHERE status IN ('sent_confirmed','draft_created'))''', (stamp, user_id, import_id)).rowcount
        if released:
            decisions._audit(db, user_id, 'return_request_released', 'word_pdf_import', import_id, {}, stamp)
    return bool(released)


def resolve_unclear(db, message_id: int, outcome: str, *, user_id=None) -> None:
    """HR says what happened to an interrupted mail: ``sent`` or ``release`` (ask again). Raises ValueError.

    ``sent`` means the mail is there as the batch intended: sent, or as a draft for a batch of drafts.
    """
    if outcome not in ('sent', 'release'):
        raise ValueError('Bitte «Wurde gesendet» oder «Nochmals nachfordern lassen» wählen.')
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    row = db.execute('''SELECT m.*,b.mode FROM hr_return_request_messages m
        JOIN hr_return_request_batches b ON b.id=m.batch_id WHERE m.id=? AND m.status='processing' ''',
                     (message_id,)).fetchone()
    if not row:
        raise ValueError('Diese Nachforderung ist nicht mehr offen. Bitte die Seite neu laden.')
    with outlook_lock(db):
        stamp = _stamp()
        with db:
            there = 'draft_created' if row['mode'] == 'draft' else 'sent_confirmed'
            status, code = (there, 'confirmed_by_hr') if outcome == 'sent' else ('failed', 'released_by_hr')
            changed = db.execute('''UPDATE hr_return_request_messages SET status=?,error_code=?,resolved_by=?,updated_at=?
                WHERE id=? AND status='processing' ''', (status, code, user_id, stamp, message_id)).rowcount
            if not changed:
                raise ValueError('Diese Nachforderung ist nicht mehr offen. Bitte die Seite neu laden.')
            if outcome == 'release':
                db.execute("UPDATE hr_return_request_items SET released_at=?,released_by=? WHERE message_id=? "
                           "AND released_at=''", (stamp, user_id, message_id))
            decisions._audit(db, user_id, 'return_request_resolved', 'hr_return_request_messages', message_id,
                             {'status': status, 'error_code': code}, stamp)
