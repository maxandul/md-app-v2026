"""What happened to the reviews and outlooks of one person, newest first; reading only.

Sources: changes to a case (``hr_goal_events``), deadlines, decisions on returns,
justified corrections and the confirmed delivery of the documents, including
updated reviews with last year's goals (``hr_goal_dispatches``). Each entry is
one sentence in HR terms; no raw codes, no JSON and no names of third parties
except the responsible manager.
"""
from datetime import datetime, timezone
import json

from . import part_delivery
from .deadlines import FOLLOW_UP_REASON
from .dialog_events import EVENT_TYPE_LABELS, SCOPE_LABELS
from .intake_views import date_label
from .return_review import ACTION_LABELS

PAGE = 50

# Decisions on a return in the wording of the return page; the filing in the terms of the surface.
RETURN_ACTIONS = {
    **ACTION_LABELS,
    'handoff_started': 'Ablage im Personaldossier begonnen', 'handoff_uncertain': 'Ablage im Personaldossier unklar',
    'handoff_staged': 'Für die Ablage im Personaldossier bereitgestellt', 'handoff_not_delivered': 'Ablage im Personaldossier nicht erfolgt',
}
DATE_FIELDS = ('dialog_date', 'period_start', 'period_end')
# Fields of the former justified correction of a case; earlier corrections stay readable.
CORRECTED_FIELDS = {
    'official_scope': 'Verbindlicher Umfang', 'dialog_date': 'Gesprächsdatum',
    'period_start': 'Zeitraum von', 'period_end': 'Zeitraum bis',
    'overall_rating_code': 'Gesamtbeurteilung', 'agreement': 'Einigkeitsstatus',
}


def _placeholders(values):
    return ','.join('?' for _ in values)


def _sort_key(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return datetime.min
    return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed


def _details(value):
    try:
        result = json.loads(value or '{}')
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}


def _part(cases, case_id, kind):
    """«Rückblick 2025» or «Ausblick 2026»; the year is the one of the cycle."""
    case = cases.get(case_id) or {}
    if kind == 'outlook':
        return ('Ausblick ' + str(case['outlook_year'])) if case.get('outlook_year') else 'Ausblick'
    return ('Rückblick ' + str(case['review_year'])) if case.get('review_year') else 'Rückblick'


def _goal_event(action, details, part, names):
    kind = details.get('kind') if details.get('kind') in ('review', 'outlook') else 'review'
    if action == 'responsibility_changed':
        name = details.get('manager_name') or names.get(details.get('manager_pn'), '')
        return f'Zuständigkeit für den {part(kind)} geändert' + (f', neu zuständig: {name}.' if name else '.')
    if action == 'additional_conversation_created':
        proposal = details.get('proposal') if isinstance(details.get('proposal'), dict) else {}
        label = EVENT_TYPE_LABELS.get(proposal.get('event_type'), '')
        text = 'Durch neuen Auftrag ersetzt' if proposal.get('disposition') == 'replace' else 'Zusätzliches Gespräch erfasst'
        return text + (f': {label}.' if label else '.')
    if action == 'part_requirement_changed':
        return f"{part(kind)} {'wird wieder benötigt' if details.get('action') == 'restore' else 'entfällt'}."
    if action == 'probation_outlook_decided':
        proposal = details.get('proposal') if isinstance(details.get('proposal'), dict) else {}
        if proposal.get('outcome') == 'requested':
            return 'Ausblick fürs Restjahr nach der Probezeit angefordert.'
        return 'Entscheid zum Ausblick fürs Restjahr nach der Probezeit gespeichert.'
    if action == 'probation_request_prepared':
        return 'Probezeit-Unterlagen auf Anfrage vorbereitet.'
    if action == 'probation_request_reprepared':
        return 'Probezeit-Unterlagen auf Anfrage erneut vorbereitet.'
    if action == 'followup_decided':
        return 'Entscheid zu den Vorjahreszielen gespeichert.'
    if action == 'output_created':
        return 'Rückblick mit Vorjahreszielen erstellt.'
    if action == 'output_approved':
        return 'Rückblick mit Vorjahreszielen freigegeben.'
    return 'Änderung am Gespräch erfasst.'


def _correction_value(field, value):
    if not value:
        return 'leer'
    if field in DATE_FIELDS:
        return date_label(value)
    if field == 'official_scope':
        return SCOPE_LABELS.get(value, value)
    return value


def entries(db, pn, *, page=1):
    """``{'rows': [{'at', 'text', 'account'}], 'more': bool}``: page ``page`` of 50 entries, newest first.

    Every source reads at most ``page * 50 + 1`` rows of this person's cases.
    """
    page = max(1, int(page or 1))
    limit = page * PAGE + 1
    cases = {r['case_id']: dict(r) for r in db.execute('''SELECT dc.case_id,dc.cycle_id,c.review_year,c.outlook_year
        FROM dialog_cases dc JOIN cycles c ON c.id=dc.cycle_id WHERE dc.employee_pn=?''', (pn,))}
    if not cases:
        return {'rows': [], 'more': False, 'page': 1}
    ids = list(cases)
    marks = _placeholders(ids)
    names = {r['pn']: f"{r['first_name']} {r['last_name']}".strip() for r in db.execute('SELECT pn,first_name,last_name FROM employees')}
    part = lambda case_id: (lambda kind: _part(cases, case_id, kind))
    found = []

    def add(at, text, account=''):
        found.append({'at': at, 'text': text, 'account': account or ''})

    for row in db.execute(f'''SELECT e.case_id,e.action,e.details_json,e.created_at,u.email FROM hr_goal_events e
            LEFT JOIN app_users u ON u.id=e.user_id WHERE e.case_id IN ({marks})
            ORDER BY e.created_at DESC,e.id DESC LIMIT ?''', [*ids, limit]):
        add(row['created_at'], _goal_event(row['action'], _details(row['details_json']), part(row['case_id']), names), row['email'])

    obligations = {r['id']: r['case_id'] for r in db.execute(f'''SELECT o.id,de.legacy_case_id AS case_id FROM document_obligations o
            JOIN dialog_events de ON de.id=o.dialog_event_id WHERE de.legacy_case_id IN ({marks})''', ids)}
    cycles = sorted({c['cycle_id'] for c in cases.values()})
    if obligations:
        for row in db.execute(f'''SELECT d.obligation_id,d.document_kind,d.old_due_date,d.new_due_date,d.reason,d.created_at,u.email
                FROM deadline_changes d LEFT JOIN app_users u ON u.id=d.user_id
                WHERE d.cycle_id IN ({_placeholders(cycles)}) AND d.obligation_id IN ({_placeholders(obligations)})
                ORDER BY d.created_at DESC,d.id DESC LIMIT ?''', [*cycles, *obligations, limit]):
            label = _part(cases, obligations[row['obligation_id']], row['document_kind'])
            before = f"von {date_label(row['old_due_date'])} " if row['old_due_date'] else ''
            why = ' (Nachversand)' if row['reason'] == FOLLOW_UP_REASON else ''
            add(row['created_at'], f"Frist für den {label} {before}auf {date_label(row['new_due_date'])} geändert{why}.", row['email'])

    documents = {r['id']: (r['case_id'], r['document_kind']) for r in db.execute(
        f'SELECT id,case_id,document_kind FROM official_documents WHERE case_id IN ({marks})', ids)}
    if documents:
        for row in db.execute(f'''SELECT x.document_id,x.action,x.created_at,u.email FROM hr_return_decisions x
                LEFT JOIN app_users u ON u.id=x.user_id WHERE x.document_id IN ({_placeholders(documents)})
                ORDER BY x.created_at DESC,x.id DESC LIMIT ?''', [*documents, limit]):
            case_id, kind = documents[row['document_id']]
            add(row['created_at'], f"{_part(cases, case_id, kind)}: {RETURN_ACTIONS.get(row['action'], 'Eingang bearbeitet')}.", row['email'])

    for row in db.execute(f'''SELECT k.field_name,k.old_value,k.new_value,k.created_at,u.email FROM case_corrections k
            LEFT JOIN app_users u ON u.id=k.user_id WHERE k.case_id IN ({marks})
            ORDER BY k.created_at DESC,k.id DESC LIMIT ?''', [*ids, limit]):
        field = row['field_name']
        add(row['created_at'], f"Begründete Korrektur: {CORRECTED_FIELDS.get(field, 'Angabe')} von "
            f"«{_correction_value(field, row['old_value'])}» auf «{_correction_value(field, row['new_value'])}».", row['email'])

    sent = []
    for cycle_id in cycles:
        for (case_id, kind), held in part_delivery.outputs(db, cycle_id=cycle_id, case_ids=ids).items():
            sent += [(case_id, kind, output) for output in held if output['status'] == part_delivery.SENT]
    packages = {o['package_id'] for _, _, o in sent if 'package_id' in o}
    corrections = {o['correction_id'] for _, _, o in sent if 'correction_id' in o}
    stamps = {}
    if packages:
        stamps.update({('package_id', r[0]): r[1] for r in db.execute(
            f'SELECT package_id,updated_at FROM word_mail_deliveries WHERE package_id IN ({_placeholders(packages)})', list(packages))})
    if corrections:
        stamps.update({('correction_id', r[0]): r[1] for r in db.execute(
            f'SELECT id,updated_at FROM word_person_corrections WHERE id IN ({_placeholders(corrections)})', list(corrections))})
    for case_id, kind, output in sent:
        key = ('package_id', output['package_id']) if 'package_id' in output else ('correction_id', output['correction_id'])
        name = names.get(output['manager_pn'], '')
        text = 'Einzeln neu erstellte Unterlagen' if key[0] == 'correction_id' else 'Unterlagen'
        add(stamps.get(key, ''), f'{text} für den {_part(cases, case_id, kind)} versendet' + (f' an {name}.' if name else '.'))

    # Updated reviews with last year's goals go out on their own way; the confirmation carries no case.
    for row in db.execute(f'''SELECT DISTINCT d.id,d.manager_pn,d.updated_at,o.case_id,u.email FROM hr_goal_dispatches d
            JOIN hr_goal_dispatch_outputs m ON m.dispatch_id=d.id JOIN hr_goal_outputs o ON o.id=m.output_id
            LEFT JOIN app_users u ON u.id=d.user_id WHERE d.status='sent_confirmed' AND o.case_id IN ({marks})
            ORDER BY d.updated_at DESC,d.id DESC LIMIT ?''', [*ids, limit]):
        name = names.get(row['manager_pn'], '')
        add(row['updated_at'], f"{_part(cases, row['case_id'], 'review')} mit Vorjahreszielen versendet" + (f' an {name}.' if name else '.'), row['email'])

    found.sort(key=lambda entry: _sort_key(entry['at']), reverse=True)
    start = (page - 1) * PAGE
    return {'rows': found[start:start + PAGE], 'more': len(found) > start + PAGE, 'page': page}
