"""Reminders as a batch: one encrypted mail per manager with all overdue documents of a cycle.

HR reminds every manager with overdue documents in one go. One confirmation
covers the whole batch; it either sends at once or leaves Outlook drafts,
always S/MIME-encrypted through the existing adapter. The text has a fixed
default (the content of the earlier single reminders) that HR may edit for
this one batch. A sent mail or a draft left in Outlook counts as reminded;
nothing is confirmed one by one.

* ``plan``          the overdue parts of a cycle grouped by manager, and the
                    parts left out with a fixed reason (never sent to the
                    manager responsible today, no address, open intake of the
                    person, reminded recently, earlier mail unclear, earlier
                    single reminder not settled, return asked for again).
                    Reminded is only what was delivered
                    (``part_delivery.delivered``); a part never sent belongs to
                    the page «Versand» and is only counted here (``not_sent``).
* ``start`` / ``step`` a batch in short steps (time budget, limit); each mail is
                    reserved (``processing``, committed) before Outlook is
                    called, so that no manager gets a second mail in a batch.
                    Outlook not reachable, unconfirmed encryption or an unclear
                    outcome holds the batch (``pause_code``); «Weiter» goes on.
* ``resolve_unclear`` HR says what happened to interrupted mails, several at once.
* ``settle_legacy`` open reminders of the earlier single way, settled together.
* ``unsettled``     mails in work or unclear for one part (the part changes wait).

Audit entries and log messages hold ids, counts and codes only, never names,
addresses or mail texts. Nothing raises to the route for a failing mail; it
ends as a fixed code.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import logging
from string import Formatter
import time

from webapp.adapters.outlook import EncryptionVerificationError, OutlookDraftAdapter, OutlookUnavailableError

from . import part_delivery, return_decisions as decisions

logger = logging.getLogger(__name__)

ADAPTER_EXTENSION = 'md_reminder_batch_outlook'
MODES = ('send', 'draft')
DEFAULT_GAP_DAYS = 7
GAP_LIMIT = 365
OPEN_STATUSES = ('open', 'rejected', 'scan_pending')

DEFAULT_SUBJECT = 'Mitarbeitenden-Dialog: Erinnerung an {anzahl} überfällige Unterlage(n)'
DEFAULT_BODY = """{greeting}

Für deine Mitarbeitenden sind noch {anzahl} Unterlage(n) zum Mitarbeitenden-Dialog überfällig. Die älteste Frist war am {aelteste_frist}. Bereits bei HR eingegangene Unterlagen werden nicht nochmals angefordert.

{liste}

Bitte sende die fehlenden PDFs mit den gemäss Formular erforderlichen Unterschriften an {sender_email}. Bei einer offenen Scanpflicht benötigen wir den handschriftlich unterzeichneten Scan. Rücksendungen müssen S/MIME-verschlüsselt erfolgen.

Freundliche Grüsse
Human Resources"""
PLACEHOLDERS = ('greeting', 'anzahl', 'aelteste_frist', 'liste', 'sender_email')
SUBJECT_LIMIT = 200
BODY_LIMIT = 10000

# The three sections of the list, as in the earlier single reminders.
SECTIONS = (('review', 'Diese Rückblicke fehlen noch'), ('outlook', 'Diese Ausblicke fehlen noch'),
            ('scan', 'Hier fehlt nur der unterschriebene Scan'))
# Why an overdue part is left out of the batch, in the order they are checked.
EXCLUSIONS = {
    'not_delivered': 'Noch nie an die heute zuständige Führungskraft versendet',
    'requested': 'Nachforderung läuft',
    'pending_intake': 'Offener Eingang zu dieser Person',
    'legacy_open': 'Frühere Erinnerung nicht bestätigt',
    'unclear': 'Früherer Sendestand unklar',
    'recent': 'Kürzlich erinnert',
    'no_email': 'Keine Mailadresse der Führungskraft',
}
ERROR_CODES = {
    'outlook_unavailable': 'Outlook nicht erreichbar',
    'encryption_unverified': 'Verschlüsselung von Outlook nicht bestätigt',
    'technical_error': 'Technischer Fehler',
    'released_by_hr': 'Von HR als nicht gesendet vermerkt',
    'confirmed_by_hr': 'Von HR in Outlook bestätigt',
}
# Failures after which the batch is held: the next mail would fail the same way.
STOPPING = ('outlook_unavailable', 'encryption_unverified', 'outlook_error')
PAUSE_CODES = {
    '': '',
    'outlook_unavailable': 'Outlook ist nicht erreichbar. Der Versand der Erinnerungen ist angehalten. '
                           'Bitte Outlook starten und dann «Weiter» wählen.',
    'encryption_unverified': 'Outlook hat die Verschlüsselung nicht bestätigt. Der Versand der Erinnerungen ist angehalten. '
                             'Bitte die Verschlüsselung in Outlook prüfen und dann «Weiter» wählen.',
    'outlook_error': 'Outlook meldete einen unerwarteten Fehler. Der Versand der Erinnerungen ist angehalten. '
                     'Bitte den Ausgang der letzten Mail in Outlook prüfen und unten klären.',
    'technical_error': 'Ein technischer Fehler ist aufgetreten. Der Versand der Erinnerungen ist angehalten. '
                       'Bitte später «Weiter» wählen.',
}
STOP_CODES = {'': '', 'cancelled': 'Der Versand der Erinnerungen wurde beendet, bevor alle Führungskräfte erinnert waren.'}
UNCLEAR_TEXT = 'Ausgang unklar – bitte in Outlook prüfen'


def available(db) -> bool:
    """Migration 020 is present."""
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='hr_reminder_message_parts'").fetchone() is not None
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


def _moment(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else moment.astimezone()


def _date_label(value: str) -> str:
    try:
        return date.fromisoformat(value).strftime('%d.%m.%Y')
    except (TypeError, ValueError):
        return value or ''


def gap(value) -> int:
    """The minimum gap in whole days (0 allowed); empty means the default. Raises ValueError."""
    text = str(value if value is not None else '').strip()
    if not text:
        return DEFAULT_GAP_DAYS
    if not text.isdigit() or int(text) > GAP_LIMIT:
        raise ValueError(f'Bitte den Mindestabstand in ganzen Tagen angeben (0 bis {GAP_LIMIT}).')
    return int(text)


# --- Plan ---------------------------------------------------------------------------------------


def _overdue(db, cycle_id: int, cutoff: str) -> list[dict]:
    return [dict(row) for row in db.execute('''SELECT o.id,o.case_id,o.employee_pn,o.manager_pn,o.document_kind,
            o.event_type,o.status,o.due_date,o.form_org_unit,o.first_name,o.last_name,
            e.first_name AS manager_first_name,e.last_name AS manager_last_name,COALESCE(e.email,'') AS recipient_email
        FROM hr_resolved_obligations o LEFT JOIN employees e ON e.pn=o.manager_pn
        WHERE o.cycle_id=? AND o.required=1 AND o.active=1 AND o.document_kind IN ('review','outlook')
          AND o.status IN ('open','rejected','scan_pending') AND o.event_status<>'cancelled'
          AND o.due_date<>'' AND o.due_date<? ORDER BY o.last_name,o.first_name,o.id''', (cycle_id, cutoff))]


def _legacy_open_parts(db) -> set[int]:
    """Parts of a reminder of the earlier single way that was never settled."""
    return {row[0] for row in db.execute('''SELECT DISTINCT ro.obligation_id FROM reminders r
        JOIN reminder_obligations ro ON ro.reminder_id=r.id
        WHERE r.status IN ('prepared','draft_created','failed')
          AND NOT EXISTS(SELECT 1 FROM hr_reminder_resolutions rr WHERE rr.reminder_id=r.id)''')}


def _requested_parts(db) -> set[tuple[str, str]]:
    """``(case_id, kind)`` of the parts whose return is asked for again (valid or unclear request)."""
    from . import return_requests
    state = return_requests.request_state(db)
    if not state:
        return set()
    parts = set()
    for entry in decisions.resolved_decisions(db):
        if entry.import_id not in state:
            continue
        decision = entry.decision
        if decision.document_type == 'feedback' or not decision.case_id:
            continue
        parts.add((decision.case_id, 'outlook' if decision.part_kind == 'outlook' else 'review'))
    return parts


def _intake_people(db) -> set[str]:
    """Personnel numbers of the open intakes that may hold a document still waited for.

    The intakes that paused all reminders before: open PDF intakes (without
    those waiting for a requested complete version) and mail attachments not
    read in yet. Where HR said whose document it is (clarification in the
    line), that person counts and nobody else. Otherwise the person is taken
    from the form, else from the stored decision, else from the file name.
    Feedback forms hold no review or outlook; an intake without a person
    holds back nobody.
    """
    from . import return_clarifications
    from .reminders import blocking_pdfs
    from .return_identity import filename_pn
    pending = blocking_pdfs(db)
    clarified = return_clarifications.current(db) if pending else {}
    if not pending:
        recorded = {}
    else:
        recorded = {row['import_id']: row for row in db.execute(
            'SELECT import_id,person_number,document_type,sha256 FROM hr_return_rule_outcomes')} \
            if decisions.available(db) else {}
    people = set()
    for item in pending:
        given = clarified.get(item['id'])
        if given is not None:
            # The intake stays open until it is taken over; HR's identity replaces the form's.
            if given['decision'].document_type != 'feedback' and given['decision_person']:
                people.add(str(given['decision_person']))
            continue
        try:
            data = json.loads(item['reviewed_json'] or item['parsed_json'] or '{}').get('data') or {}
        except (TypeError, ValueError, AttributeError):
            data = {}
        record = recorded.get(item['id'])
        if record is not None and record['sha256'] != item['sha256']:
            record = None
        if data.get('document_kind') == 'feedback' or (record is not None and record['document_type'] == 'feedback'):
            continue
        number = str(data.get('pn') or '') or (record['person_number'] if record is not None else '') \
            or filename_pn(item['original_filename'] or '')
        if number:
            people.add(str(number))
    for row in db.execute('''SELECT a.original_filename FROM inbound_mail_attachments a
            WHERE a.file_kind='md_pdf' AND a.status IN ('stored','review_required','failed')
              AND a.official_document_id IS NULL
              AND NOT EXISTS(SELECT 1 FROM word_pdf_imports w WHERE w.sha256=a.sha256)
              AND NOT EXISTS(SELECT 1 FROM hr_goal_sources s WHERE s.sha256=a.sha256)'''):
        number = filename_pn(row['original_filename'] or '')
        if number:
            people.add(number)
    return people


def last_reminders(db) -> dict[str, datetime]:
    """When each manager was last reminded: a batch mail sent or left as a draft, or an earlier single one."""
    result: dict[str, datetime] = {}
    rows = list(db.execute('''SELECT r.manager_pn,r.created_at FROM reminders r
        WHERE r.status IN ('sent_confirmed','draft_created')'''))
    if available(db):
        rows += list(db.execute('''SELECT m.manager_pn,m.created_at FROM hr_reminder_messages m
            WHERE m.status IN ('sent_confirmed','draft_created')'''))
    for row in rows:
        moment = _moment(row['created_at'])
        if moment is not None and (row['manager_pn'] not in result or moment > result[row['manager_pn']]):
            result[row['manager_pn']] = moment
    return result


def _unclear_managers(db, batch_id=None) -> set[str]:
    if not available(db):
        return set()
    return {row[0] for row in db.execute(
        "SELECT DISTINCT manager_pn FROM hr_reminder_messages WHERE status='processing' AND batch_id<>?",
        (batch_id or 0,))}


def _word_states(db, ids: list[int]) -> dict[int, tuple[list, bool]]:
    """Word returns per review and whether only Word arrived (as ``word_returns.decorate``, in two queries)."""
    from . import word_returns
    if not ids or not word_returns.available(db):
        return {}
    packed = json.dumps(ids)
    names: dict[int, list] = {}
    for row in db.execute('''SELECT obligation_id,original_filename FROM hr_word_returns
            WHERE obligation_id IN (SELECT value FROM json_each(?)) ORDER BY id''', (packed,)):
        names.setdefault(row['obligation_id'], []).append({'original_filename': row['original_filename']})
    only = {row[0] for row in db.execute('SELECT o.id FROM hr_resolved_obligations o WHERE o.id IN '
                                         '(SELECT value FROM json_each(?)) AND ' + word_returns.pending_sql(), (packed,))}
    return {value: (names.get(value, []), value in only) for value in set(names) | only}


def _line(part: dict) -> tuple[str, str]:
    """Section and text of one part in the mail, as in the earlier single reminders."""
    detail = (f"{part['first_name']} {part['last_name']} · {part['form_org_unit']} · "
              f"Frist {_date_label(part['due_date'])}")
    if part['status'] == 'scan_pending':
        return 'scan', detail + ' – PDF bereits eingegangen; bitte nur den vollständigen unterschriebenen Scan nachreichen.'
    if part.get('word_only'):
        names = ', '.join(word['original_filename'] for word in part['word_returns'])
        return 'review', detail + f' – Word-Datei bereits eingegangen ({names}). Bitte den Rückblick als PDF nachreichen.'
    section = 'review' if part['document_kind'] == 'review' else 'outlook'
    return section, detail + ' – PDF ausstehend' + ('; Korrektur erforderlich.' if part['status'] == 'rejected' else '.')


def _document(part: dict) -> str:
    if part['document_kind'] == 'outlook':
        return 'Ausblick'
    if part['status'] == 'scan_pending':
        return 'Scan zum Rückblick'
    return 'Rückblick Probezeit' if part['event_type'] == 'probation_review' else 'Rückblick'


def plan(db, cycle_id, *, gap_days: int = DEFAULT_GAP_DAYS, today: date | None = None,
         now: datetime | None = None, batch_id=None) -> dict:
    """The overdue parts of ``cycle_id`` that would be reminded now. Reads only.

    Everything that holds a part or a manager back is read once (no query per
    manager beyond the Word returns of the reviews). ``groups``: one per
    manager with the parts of the mail; ``excluded``: parts left out, each
    with the first reason that applies. ``not_sent``: overdue parts never
    sent to the manager responsible today (``part_delivery.delivered``); they
    are left out first and named on the page in one line only, as they go
    with the next dispatch. ``batch_id``: the batch going on, whose own
    unfinished mail does not count as an earlier one.
    """
    empty = {'cycle_id': cycle_id, 'groups': [], 'excluded': [], 'reasons': [], 'documents': 0, 'messages': 0,
             'gap_days': gap_days, 'not_sent': 0}
    if cycle_id is None:
        return empty
    cutoff = (today or date.today()).isoformat()
    moment = now or datetime.now().astimezone()
    parts = _overdue(db, cycle_id, cutoff)
    if not parts:
        return empty
    held = part_delivery.outputs(db, cycle_id=cycle_id)
    legacy = _legacy_open_parts(db)
    requested = _requested_parts(db)
    people = _intake_people(db)
    unclear = _unclear_managers(db, batch_id)
    recent = {manager for manager, last in last_reminders(db).items()
              if gap_days and last > moment - timedelta(days=gap_days)}
    words = _word_states(db, [part['id'] for part in parts
                              if part['document_kind'] == 'review' and part['status'] != 'scan_pending'])
    groups: dict[str, dict] = {}
    excluded = []
    for part in parts:
        manager = part['manager_pn']
        manager_name = f"{part['manager_first_name'] or ''} {part['manager_last_name'] or ''}".strip() \
            or 'Führungskraft ohne Namen'
        # Reminded is only what reached the manager responsible today: a part never sent, or sent
        # to an earlier manager only, goes with the next dispatch instead. A Word file that came
        # back for the part proves the receipt, even where no dispatch is on record.
        received = part['id'] in words or part_delivery.delivered(
            held.get((part['case_id'], part['document_kind']), []), manager, part['status'])
        checks = (('not_delivered', not received),
                  ('requested', (part['case_id'], part['document_kind']) in requested),
                  ('pending_intake', part['employee_pn'] in people),
                  ('legacy_open', part['id'] in legacy),
                  ('unclear', manager in unclear),
                  ('recent', manager in recent),
                  ('no_email', not part['recipient_email'].strip()))
        code = next((name for name, applies in checks if applies), '')
        person = f"{part['first_name']} {part['last_name']}".strip()
        if code:
            excluded.append({'obligation_id': part['id'], 'manager_pn': manager, 'manager_name': manager_name,
                             'person': person, 'document': _document(part), 'reason': code,
                             'reason_text': EXCLUSIONS[code]})
            continue
        part['word_returns'], part['word_only'] = words.get(part['id'], ([], False))
        section, line = _line(part)
        group = groups.setdefault(manager, {
            'manager_pn': manager, 'manager_name': manager_name, 'email': part['recipient_email'].strip(),
            'parts': []})
        group['parts'].append({'obligation_id': part['id'], 'status': part['status'], 'due_date': part['due_date'],
                               'section': section, 'line': line, 'person': person, 'document': _document(part)})
    ordered = sorted(groups.values(), key=lambda group: (group['manager_name'], group['manager_pn']))
    reasons = []
    for code, text in EXCLUSIONS.items():
        if code == 'not_delivered':
            continue  # one line on the page, with the link to the dispatch
        rows = [row for row in excluded if row['reason'] == code]
        if rows:
            reasons.append({'reason': code, 'text': text, 'rows': rows,
                            'managers': len({row['manager_pn'] for row in rows})})
    return {'cycle_id': cycle_id, 'groups': ordered, 'excluded': excluded, 'reasons': reasons,
            'documents': sum(len(group['parts']) for group in ordered), 'messages': len(ordered),
            'gap_days': gap_days, 'not_sent': sum(1 for row in excluded if row['reason'] == 'not_delivered')}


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
            raise ValueError('Ungültiger Platzhalter im Mailtext: {' + name[:30] + '}. Möglich sind '
                             + ', '.join('{' + value + '}' for value in PLACEHOLDERS) + '.')
        names.append(name)
    return names


def templates(subject_template: str = '', body_template: str = '') -> tuple[str, str]:
    """The subject and text templates of a batch, checked; empty means the default. Raises ValueError."""
    subject = str(subject_template or '').strip() or DEFAULT_SUBJECT
    body = str(body_template or '').replace('\r\n', '\n').strip() or DEFAULT_BODY
    if len(subject) > SUBJECT_LIMIT or '\n' in subject or '\r' in subject:
        raise ValueError(f'Der Betreff muss eine Zeile mit höchstens {SUBJECT_LIMIT} Zeichen sein.')
    if len(body) > BODY_LIMIT:
        raise ValueError(f'Der Text ist zu lang (höchstens {BODY_LIMIT} Zeichen).')
    if 'liste' in _fields(subject):
        raise ValueError('Der Platzhalter {liste} gehört in den Text, nicht in den Betreff.')
    if 'liste' not in _fields(body):
        raise ValueError('Im Text fehlt der Platzhalter {liste}. Ohne ihn weiss die Führungskraft nicht, '
                         'welche Unterlagen fehlen.')
    return subject, body


def greeting(group: dict) -> str:
    """«Guten Tag Vorname Nachname», as in the earlier single reminders."""
    name = (group.get('manager_name') or '').strip()
    return 'Guten Tag ' + name if name and name != 'Führungskraft ohne Namen' else 'Guten Tag'


def listing(parts: list[dict]) -> str:
    """The list of the mail: one paragraph per section with its parts."""
    blocks = []
    for section, title in SECTIONS:
        lines = [part['line'] for part in parts if part['section'] == section]
        if lines:
            blocks.append(f'**{title}**')
            blocks.append('\n'.join('- ' + line for line in lines))
    return '\n\n'.join(blocks)


def compose(group: dict, parts: list[dict], *, sender_email: str, subject_template: str = '',
            body_template: str = '') -> tuple[str, str]:
    """Subject and HTML text of the mail to one manager. Raises ValueError for an invalid template."""
    from .word_dispatch import _mail_html
    subject, body = templates(subject_template, body_template)
    values = {'greeting': greeting(group), 'anzahl': str(len(parts)), 'sender_email': sender_email,
              'aelteste_frist': _date_label(min((part['due_date'] for part in parts), default='')),
              'liste': listing(parts)}
    try:
        return subject.format_map(values), _mail_html(body.format_map(values))
    except (ValueError, KeyError, IndexError, AttributeError):
        raise ValueError('Ungültiger Platzhalter im Mailtext.') from None


def preview(db, cycle_id, *, sender_email: str, manager_pn: str = '', subject_template: str = '',
            body_template: str = '', gap_days: int = DEFAULT_GAP_DAYS) -> dict:
    """The personalised mail of one manager of the plan (the first one by default). Raises ValueError."""
    groups = plan(db, cycle_id, gap_days=gap_days)['groups']
    if not groups:
        raise ValueError('Es gibt niemanden zu erinnern.')
    group = next((value for value in groups if value['manager_pn'] == manager_pn), groups[0])
    subject, body_html = compose(group, group['parts'], sender_email=sender_email,
                                 subject_template=subject_template, body_template=body_template)
    return {'subject': subject, 'body_html': body_html, 'recipient': group['email'], 'manager_pn': group['manager_pn']}


# --- Batch --------------------------------------------------------------------------------------


def outlook_lock(db):
    """The one reservation boundary of all Outlook routes (the same as for the requests)."""
    from .return_requests import outlook_lock as lock
    return lock(db)


def get(db, batch_id) -> dict | None:
    """A batch with the counts of its mails."""
    if batch_id is None or not available(db):
        return None
    row = db.execute('SELECT * FROM hr_reminder_batches WHERE id=?', (batch_id,)).fetchone()
    if not row:
        return None
    batch = dict(row)
    counts = {'sent_confirmed': 0, 'draft_created': 0, 'processing': 0, 'failed': 0}
    documents = {'sent_confirmed': 0, 'draft_created': 0}
    errors: dict[str, int] = {}
    for message in db.execute('''SELECT m.status,m.error_code,COUNT(p.obligation_id) AS documents
            FROM hr_reminder_messages m LEFT JOIN hr_reminder_message_parts p ON p.message_id=m.id
            WHERE m.batch_id=? GROUP BY m.id''', (batch_id,)):
        counts[message['status']] = counts.get(message['status'], 0) + 1
        if message['status'] in documents:
            documents[message['status']] += message['documents']
        if message['status'] == 'failed':
            errors[message['error_code']] = errors.get(message['error_code'], 0) + 1
    try:
        excluded = json.loads(batch['excluded_json'] or '{}')
    except ValueError:
        excluded = {}
    batch.update(counts=counts, documents=documents, errors=errors, excluded=excluded,
                 messages=sum(counts.values()))
    return batch


def active(db) -> dict | None:
    """The batch still going on, if any (it stays until every manager is done or HR ends it)."""
    if not available(db):
        return None
    row = db.execute("SELECT id FROM hr_reminder_batches WHERE finished_at='' ORDER BY id DESC LIMIT 1").fetchone()
    return get(db, row['id']) if row else None


def _finish(db, batch_id: int, stop_code: str = '', user_id=None) -> None:
    stamp = _stamp()
    with db:
        changed = db.execute("""UPDATE hr_reminder_batches SET stop_code=?,pause_code='',finished_at=?,updated_at=?
            WHERE id=? AND finished_at=''""", (stop_code, stamp, stamp, batch_id)).rowcount
        if changed:
            batch = db.execute('SELECT user_id FROM hr_reminder_batches WHERE id=?', (batch_id,)).fetchone()
            counts = {row['status']: row['n'] for row in db.execute(
                'SELECT status,COUNT(*) AS n FROM hr_reminder_messages WHERE batch_id=? GROUP BY status', (batch_id,))}
            decisions._audit(db, user_id if user_id is not None else batch['user_id'], 'reminder_batch_finished',
                             'hr_reminder_batches', batch_id, {'stop_code': stop_code, 'messages': counts}, stamp)


def _pause(db, batch_id: int, code: str) -> None:
    with db:
        db.execute("UPDATE hr_reminder_batches SET pause_code=?,updated_at=? WHERE id=? AND finished_at=''",
                   (code, _stamp(), batch_id))


def end(db, batch_id: int, *, user_id=None) -> bool:
    """HR ends a batch before every manager is done (mails already made stay as they are)."""
    batch = active(db)
    if not batch or batch['id'] != batch_id:
        return False
    with outlook_lock(db):
        _finish(db, batch_id, 'cancelled', user_id)
    return True


def start(db, cycle_id, *, mode: str, sender_email: str, request_key: str, subject_template: str = '',
          body_template: str = '', gap_days=None, user_id=None) -> int:
    """A new batch with the text for all its mails. Raises ValueError.

    The same ``request_key`` (one confirmation, clicked twice or sent from two
    windows) gives the batch it started, never a second one. While a batch
    is going on, no other starts.
    """
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    request_key = str(request_key or '').strip()[:100]
    if not request_key:
        raise ValueError('Die Seite ist abgelaufen. Bitte neu laden.')
    known = db.execute('SELECT id FROM hr_reminder_batches WHERE request_key=?', (request_key,)).fetchone()
    if known:
        return known['id']
    if mode not in MODES:
        raise ValueError('Bitte «Jetzt senden» oder «Als Entwürfe in Outlook ablegen» wählen.')
    subject, body = templates(subject_template, body_template)
    days = gap(gap_days)
    if not db.execute('SELECT 1 FROM cycles WHERE id=?', (cycle_id,)).fetchone():
        raise ValueError('Bitte einen Durchlauf wählen.')
    if active(db):
        raise ValueError('Ein Versand der Erinnerungen läuft bereits. Bitte ihn zuerst fortsetzen oder beenden.')
    current = plan(db, cycle_id, gap_days=days)
    if not current['messages']:
        raise ValueError('Es gibt niemanden zu erinnern.')
    excluded: dict[str, int] = {}
    for row in current['excluded']:
        excluded[row['reason']] = excluded.get(row['reason'], 0) + 1
    stamp = _stamp()
    edited = subject != DEFAULT_SUBJECT or body != DEFAULT_BODY
    try:
        db.execute('BEGIN IMMEDIATE')
        known = db.execute('SELECT id FROM hr_reminder_batches WHERE request_key=?', (request_key,)).fetchone()
        if known:
            db.rollback()
            return known['id']
        if db.execute("SELECT 1 FROM hr_reminder_batches WHERE finished_at=''").fetchone():
            db.rollback()
            raise ValueError('Ein Versand der Erinnerungen läuft bereits. Bitte ihn zuerst fortsetzen oder beenden.')
        batch_id = db.execute('''INSERT INTO hr_reminder_batches(cycle_id,user_id,mode,sender_email,subject_template,
            body_template,gap_days,request_key,excluded_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                              (cycle_id, user_id, mode, sender_email, subject, body, days, request_key,
                               json.dumps(excluded, sort_keys=True), stamp, stamp)).lastrowid
        decisions._audit(db, user_id, 'reminder_batch_started', 'hr_reminder_batches', batch_id,
                         {'mode': mode, 'cycle_id': cycle_id, 'messages': current['messages'],
                          'documents': current['documents'], 'excluded': excluded, 'gap_days': days,
                          'edited': edited}, stamp)
        db.commit()
    except ValueError:
        raise
    except Exception:
        decisions._rollback(db)
        raise
    return batch_id


def _current_parts(db, group: dict) -> list[dict]:
    """Right before the mail: the parts still overdue, with the same manager, status and due date."""
    ids = [part['obligation_id'] for part in group['parts']]
    rows = {row['id']: row for row in db.execute(
        '''SELECT id,manager_pn,status,due_date,required,active,event_status FROM hr_resolved_obligations
           WHERE id IN (SELECT value FROM json_each(?))''', (json.dumps(ids),))}
    kept = []
    for part in group['parts']:
        row = rows.get(part['obligation_id'])
        if row is None or row['manager_pn'] != group['manager_pn'] or row['status'] not in OPEN_STATUSES:
            continue
        if row['status'] != part['status'] or row['due_date'] != part['due_date']:
            continue
        if not row['required'] or not row['active'] or row['event_status'] == 'cancelled':
            continue
        kept.append(part)
    return kept


def _reserve(db, batch: dict, group: dict, parts: list[dict], subject: str, body_html: str, now: datetime):
    """The mail as 'processing', committed before Outlook; None when the manager must not get it."""
    stamp = _stamp()
    db.execute('BEGIN IMMEDIATE')
    existing = db.execute('SELECT id,status FROM hr_reminder_messages WHERE batch_id=? AND manager_pn=?',
                          (batch['id'], group['manager_pn'])).fetchone()
    if existing and existing['status'] != 'failed':
        db.rollback()
        return None
    if db.execute("SELECT 1 FROM hr_reminder_messages WHERE manager_pn=? AND status='processing'",
                  (group['manager_pn'],)).fetchone():
        db.rollback()
        return None
    if batch['gap_days']:
        threshold = now - timedelta(days=batch['gap_days'])
        for row in db.execute('''SELECT created_at FROM hr_reminder_messages
                WHERE manager_pn=? AND status IN ('sent_confirmed','draft_created')
                UNION ALL SELECT created_at FROM reminders
                WHERE manager_pn=? AND status IN ('sent_confirmed','draft_created')''',
                              (group['manager_pn'], group['manager_pn'])):
            moment = _moment(row['created_at'])
            if moment is not None and moment > threshold:
                db.rollback()
                return None
    if existing:
        # A mail that failed safely in this batch is tried again («Weiter» after Outlook is back).
        message_id = existing['id']
        db.execute('''UPDATE hr_reminder_messages SET recipient_email=?,subject=?,body_html=?,status='processing',
            error_code='',outlook_entry_id='',created_at=?,updated_at=? WHERE id=?''',
                   (group['email'], subject, body_html, stamp, stamp, message_id))
        db.execute('DELETE FROM hr_reminder_message_parts WHERE message_id=?', (message_id,))
    else:
        message_id = db.execute('''INSERT INTO hr_reminder_messages(batch_id,manager_pn,recipient_email,subject,
            body_html,status,created_at,updated_at) VALUES (?,?,?,?,?,'processing',?,?)''',
                                (batch['id'], group['manager_pn'], group['email'], subject, body_html, stamp,
                                 stamp)).lastrowid
    for part in parts:
        db.execute('INSERT INTO hr_reminder_message_parts(message_id,obligation_id,part_status,due_date) VALUES (?,?,?,?)',
                   (message_id, part['obligation_id'], part['status'], part['due_date']))
    db.execute('UPDATE hr_reminder_batches SET updated_at=? WHERE id=?', (stamp, batch['id']))
    # Committed before Outlook: an interruption leaves 'processing', never a blind second mail.
    db.commit()
    return message_id


def _keep_unclear(db, batch: dict, message_id: int, documents: int, error: Exception) -> str:
    """Outlook failed somewhere between creating and sending: the mail may exist.

    The row stays 'processing' («Ausgang unklar», HR decides) and the batch is held
    instead of repeating the mail.
    """
    logger.error('Erinnerung in Outlook fehlgeschlagen (%s)', type(error).__name__)
    try:
        with db:
            decisions._audit(db, batch['user_id'], 'reminder_batch_message', 'hr_reminder_messages', message_id,
                             {'batch_id': batch['id'], 'status': 'processing', 'error_code': 'outlook_error',
                              'documents': documents, 'mode': batch['mode']}, _stamp())
    except Exception:
        decisions._rollback(db)
    return 'outlook_error'


def _send_one(db, batch: dict, group: dict, adapter, now: datetime) -> str:
    """Reserve, send or draft, and record the mail to one manager. Returns a status or error code."""
    try:
        parts = _current_parts(db, group)
    except Exception as error:
        decisions._rollback(db)
        logger.error('Erinnerung: Gesprächsteile nicht prüfbar (%s)', type(error).__name__)
        return 'technical_error'
    if not parts:
        return 'dropped'
    subject, body_html = compose(group, parts, sender_email=batch['sender_email'],
                                 subject_template=batch['subject_template'], body_template=batch['body_template'])
    try:
        message_id = _reserve(db, batch, group, parts, subject, body_html, now)
    except Exception as error:
        decisions._rollback(db)
        logger.error('Erinnerung nicht reserviert (%s)', type(error).__name__)
        return 'technical_error'
    if message_id is None:
        return 'dropped'
    code = ''
    response = None
    try:
        method = adapter.send_encrypted if batch['mode'] == 'send' else adapter.create_encrypted_draft
        response = method(sender_email=batch['sender_email'], recipient_email=group['email'], subject=subject,
                          body_html=body_html, attachments=[])
        if not getattr(response, 'encryption_flag_verified', False):
            code = 'encryption_unverified'
    except OutlookUnavailableError as error:
        # The adapter says whether Outlook failed before anything could exist.
        if getattr(error, 'outcome_uncertain', False):
            return _keep_unclear(db, batch, message_id, len(parts), error)
        code = 'outlook_unavailable'
    except EncryptionVerificationError:
        code = 'encryption_unverified'
    except Exception as error:
        return _keep_unclear(db, batch, message_id, len(parts), error)
    status = 'failed' if code else ('sent_confirmed' if batch['mode'] == 'send' else 'draft_created')
    stamp = _stamp()
    try:
        with db:
            db.execute('''UPDATE hr_reminder_messages SET status=?,error_code=?,outlook_entry_id=?,updated_at=?
                WHERE id=? AND status='processing' ''',
                       (status, code, str(getattr(response, 'entry_id', '') or '') if not code else '', stamp,
                        message_id))
            decisions._audit(db, batch['user_id'], 'reminder_batch_message', 'hr_reminder_messages', message_id,
                             {'batch_id': batch['id'], 'status': status, 'error_code': code, 'documents': len(parts),
                              'mode': batch['mode']}, stamp)
    except Exception as error:
        # The mail may exist: the row stays 'processing' and the page shows «Ausgang unklar».
        decisions._rollback(db)
        logger.error('Ergebnis der Erinnerung nicht gespeichert (%s)', type(error).__name__)
        return 'outlook_error'
    return code or status


def step(db, batch_id: int, *, adapter=None, user_id=None, time_budget=None, limit=None,
         today: date | None = None) -> dict | None:
    """One step of the active batch ``batch_id``; returns the batch afterwards, or None.

    None when ``batch_id`` is not the active batch. The plan is computed once
    per step; mails are made one manager after the other until ``limit``
    managers or ``time_budget`` seconds are reached. Raises
    ``outlook_lock.LockBusyError`` (a ValueError) when another Outlook
    operation runs at the same time; the batch then simply goes on later.
    """
    batch = active(db)
    if not batch or batch['id'] != batch_id:
        return None
    started = time.monotonic()
    with outlook_lock(db):
        if batch['pause_code']:
            with db:
                db.execute("UPDATE hr_reminder_batches SET pause_code='' WHERE id=?", (batch_id,))
            batch['pause_code'] = ''
        now = datetime.now().astimezone()
        current = plan(db, batch['cycle_id'], gap_days=batch['gap_days'], today=today, now=now, batch_id=batch_id)
        made = {row['manager_pn']: row['status'] for row in db.execute(
            'SELECT manager_pn,status FROM hr_reminder_messages WHERE batch_id=?', (batch_id,))}
        # A mail that failed safely is tried again, after those not tried yet.
        todo = sorted((group for group in current['groups'] if made.get(group['manager_pn'], 'failed') == 'failed'),
                      key=lambda group: group['manager_pn'] in made)
        adapter = adapter if adapter is not None else outlook_adapter()
        processed = 0
        codes = []
        for group in todo:
            if limit is not None and processed >= limit:
                break
            if time_budget is not None and processed and time.monotonic() - started >= time_budget:
                break
            try:
                code = _send_one(db, batch, group, adapter, now)
            except ValueError:
                # The stored template no longer fits (should not happen: checked at the start).
                code = 'technical_error'
            processed += 1
            codes.append(code)
            if code in STOPPING:
                _pause(db, batch_id, code)
                return get(db, batch_id)
        if 'technical_error' in codes:
            # No row tells of a manager whose mail failed technically: hold the batch, so that
            # «Weiter» tries again, instead of ending it as if everybody were reminded.
            _pause(db, batch_id, 'technical_error')
        elif processed >= len(todo):
            _finish(db, batch_id, '', user_id)
    return get(db, batch_id)


def progress_text(batch: dict) -> str:
    """What the page shows while a batch goes on (counts only)."""
    from .return_overview import number
    made = batch['counts']['sent_confirmed'] + batch['counts']['draft_created']
    verb = 'gesendet' if batch['mode'] == 'send' else 'als Entwurf abgelegt'
    return f"Erinnerungen werden erstellt: {number(made)} {'Mail' if made == 1 else 'Mails'} bisher {verb}."


def result_lines(batch: dict) -> list[str]:
    """Result of a batch in plain language (counts and fixed reasons only)."""
    from .return_overview import number

    def unit(value, one, many):
        return f'{number(value)} {one if value == 1 else many}'

    lines = []
    counts, documents = batch['counts'], batch['documents']
    if counts.get('sent_confirmed'):
        lines.append(f"{unit(counts['sent_confirmed'], 'Mail', 'Mails')} gesendet "
                     f"({unit(documents['sent_confirmed'], 'Unterlage', 'Unterlagen')}).")
    if counts.get('draft_created'):
        one = counts['draft_created'] == 1
        lines.append(f"{unit(counts['draft_created'], 'Entwurf', 'Entwürfe')} "
                     f"({unit(documents['draft_created'], 'Unterlage', 'Unterlagen')}) "
                     + ('liegt in Outlook und muss dort noch gesendet werden. Die Führungskraft gilt als erinnert.' if one
                        else 'liegen in Outlook und müssen dort noch gesendet werden. Die Führungskräfte gelten als erinnert.'))
    for code, value in sorted(batch['excluded'].items(), key=lambda item: list(EXCLUSIONS).index(item[0])
                              if item[0] in EXCLUSIONS else len(EXCLUSIONS)):
        if code == 'not_delivered':
            continue  # never sent: named on the page with the link to the dispatch, no part of the reminder
        lines.append(f"{unit(value, 'Unterlage', 'Unterlagen')} ausgelassen: {EXCLUSIONS.get(code, code)}.")
    for code, value in sorted(batch['errors'].items()):
        lines.append(f'{number(value)} fehlgeschlagen: {ERROR_CODES.get(code, ERROR_CODES["technical_error"])}.')
    if counts.get('processing'):
        lines.append(f"{number(counts['processing'])} mit unklarem Ausgang; bitte in Outlook prüfen und unten klären.")
    if batch['stop_code']:
        lines.append(STOP_CODES.get(batch['stop_code'], ''))
    return [line for line in lines if line] or ['Es wurde niemand erinnert.']


# --- Corrections by HR --------------------------------------------------------------------------


def unclear(db) -> list[dict]:
    """Mails in work or with an unclear outcome, oldest first, with the manager's name."""
    if not available(db):
        return []
    return [dict(row) for row in db.execute('''SELECT m.id,m.manager_pn,m.created_at,b.mode,b.cycle_id,
            COALESCE(NULLIF(TRIM(COALESCE(e.first_name,'')||' '||COALESCE(e.last_name,'')),''),'Führungskraft ohne Namen')
                AS manager_name,
            (SELECT COUNT(*) FROM hr_reminder_message_parts p WHERE p.message_id=m.id) AS documents
        FROM hr_reminder_messages m JOIN hr_reminder_batches b ON b.id=m.batch_id
        LEFT JOIN employees e ON e.pn=m.manager_pn WHERE m.status='processing' ORDER BY m.id''')]


def resolve_unclear(db, message_ids, outcome: str, *, user_id=None) -> int:
    """HR says what happened to interrupted mails: ``sent`` or ``not_sent``. Raises ValueError.

    ``sent`` means the mail is there as the batch intended: sent, or as a
    draft for a batch of drafts; it counts as reminded. ``not_sent``: the
    manager is a candidate again.
    """
    if outcome not in ('sent', 'not_sent'):
        raise ValueError('Bitte «Gesendet bzw. Entwurf vorhanden» oder «Nicht gesendet» wählen.')
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    ids = sorted({int(value) for value in message_ids})
    if not ids:
        raise ValueError('Bitte mindestens eine Mail auswählen.')
    with outlook_lock(db):
        stamp = _stamp()
        changed = 0
        with db:
            for row in db.execute('''SELECT m.id,b.mode FROM hr_reminder_messages m
                    JOIN hr_reminder_batches b ON b.id=m.batch_id
                    WHERE m.status='processing' AND m.id IN (SELECT value FROM json_each(?))''',
                                  (json.dumps(ids),)).fetchall():
                there = 'draft_created' if row['mode'] == 'draft' else 'sent_confirmed'
                status, code = (there, 'confirmed_by_hr') if outcome == 'sent' else ('failed', 'released_by_hr')
                changed += db.execute('''UPDATE hr_reminder_messages SET status=?,error_code=?,resolved_by=?,updated_at=?
                    WHERE id=? AND status='processing' ''', (status, code, user_id, stamp, row['id'])).rowcount
                decisions._audit(db, user_id, 'reminder_batch_resolved', 'hr_reminder_messages', row['id'],
                                 {'status': status, 'error_code': code}, stamp)
    if not changed:
        raise ValueError('Diese Mails sind nicht mehr offen. Bitte die Seite neu laden.')
    return changed


def legacy_open(db, cycle_id) -> list[dict]:
    """Reminders of the earlier single way in ``cycle_id`` whose Outlook state was never settled."""
    if cycle_id is None:
        return []
    return [dict(row) for row in db.execute('''SELECT r.id,r.status,r.encryption_flag_verified FROM reminders r
        WHERE r.cycle_id=? AND r.status IN ('prepared','draft_created','failed')
          AND NOT EXISTS(SELECT 1 FROM hr_reminder_resolutions rr WHERE rr.reminder_id=r.id) ORDER BY r.id''',
                                            (cycle_id,))]


def settle_legacy(db, cycle_id, *, reason: str, checked: bool, user_id=None) -> dict:
    """Settle the open earlier reminders of a cycle together, through ``reminders.resolve_reminder``.

    One with a confirmed encrypted draft is confirmed as sent, every other one
    is discarded. Raises ValueError without the confirmation or a reason.
    """
    from . import reminders
    from .outlook_lock import LockBusyError
    reason = str(reason or '').strip()
    if not checked:
        raise ValueError('Bitte bestätigen, dass der Stand in Outlook geprüft ist.')
    if not reason:
        raise ValueError('Bitte kurz begründen, zum Beispiel «In Outlook geprüft».')
    result = {'sent_confirmed': 0, 'cancelled': 0, 'failed': 0}
    for row in legacy_open(db, cycle_id):
        outcome = 'sent_confirmed' if row['encryption_flag_verified'] else 'cancelled'
        try:
            reminders.resolve_reminder(db, row['id'], outcome=outcome, reason=reason, checked=True, user_id=user_id)
        except LockBusyError:
            raise
        except ValueError:
            decisions._rollback(db)
            result['failed'] += 1
            continue
        result[outcome] += 1
    return result


def unsettled(db, obligation_id) -> list[dict]:
    """Batch mails in work or with an unclear outcome that remind of one part."""
    if not available(db):
        return []
    return [dict(row) for row in db.execute('''SELECT m.id,m.status,m.created_at FROM hr_reminder_messages m
        JOIN hr_reminder_message_parts p ON p.message_id=m.id
        WHERE p.obligation_id=? AND m.status='processing' ORDER BY m.id''', (obligation_id,))]


def last_reminded(db, obligation_id) -> str:
    """When one part was last reminded: a confirmed earlier single reminder or a batch mail ('' if never)."""
    values = [row[0] for row in db.execute('''SELECT MAX(r.updated_at) FROM reminders r
        JOIN reminder_obligations ro ON ro.reminder_id=r.id WHERE ro.obligation_id=? AND r.status='sent_confirmed' ''',
                                           (obligation_id,)) if row[0]]
    if available(db):
        values += [row[0] for row in db.execute('''SELECT MAX(m.created_at) FROM hr_reminder_messages m
            JOIN hr_reminder_message_parts p ON p.message_id=m.id
            WHERE p.obligation_id=? AND m.status IN ('sent_confirmed','draft_created')''', (obligation_id,)) if row[0]]
    known = [value for value in values if _moment(value) is not None]
    return max(known, key=_moment) if known else (values[0] if values else '')
