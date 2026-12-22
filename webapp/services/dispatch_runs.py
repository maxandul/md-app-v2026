"""Dispatch runs: the documents of a cycle, prepared and handed to Outlook in one step.

HR sends everything ready with one confirmation. Per manager the run makes the
package (``dispatch_stages.write_package``, one stage key per run) and hands it
to Outlook at once: sent, or left as an encrypted draft. Nothing waits for a
check by HR; held back are only the parts that need a correction first, each
with a fixed reason, and they go along with the next run once corrected.

* ``plan``      the open parts of a cycle not yet covered (``part_delivery``):
                ready, grouped by manager, and held back with a reason (no
                manager, open contradiction in the master data, open decision
                in the SAP comparison, no address, other Outlook work open, part
                not clearly linked). Never raises for a single part.
* ``start`` / ``step`` a run in short steps (time budget, limit). Per manager
                the package and its mail are reserved (``processing``, committed)
                before Outlook is called, so no manager gets a second mail.
                A package that cannot be made fails for that manager only.
                Outlook not reachable, unconfirmed encryption or an unclear
                outcome hold the run (``pause_code``); «Weiter» goes on. Managers
                not sent are tried again with «Erneut versuchen», with a new package.
* ``follow_up`` the deadline of its own of a later dispatch («Nachversand»): a part whose
                deadline is missing, past or less than 14 days away gets the date of the run
                (default: today plus 14 days), written with the reservation of the
                package. The mail names the deadline of each document.
* ``resolve_unclear`` HR says what happened to interrupted mails, several at once.
* ``settle_drafts`` all drafts confirmed as sent, or discarded, at once.

Open regular packages of the earlier dispatch page are taken over: drafts and
unclear or failed mails are settled here like those of a run; packages never
handed to Outlook hold nothing (``prepared_packages``) and a run discards them.

The documentation stays where it was: ``word_dispatch_packages`` and
``word_mail_deliveries``, so reminders, returns, ``part_delivery`` and the
evaluations read it as before. Audit entries and log messages hold ids, counts
and codes only, never names, addresses, file names or paths.
"""
from __future__ import annotations

from datetime import date, timedelta
import json
import logging
from pathlib import Path
import shutil
from string import Formatter
import tempfile
import time
import uuid

from webapp.adapters.outlook import EncryptionVerificationError, OutlookDraftAdapter, OutlookUnavailableError

from . import deadlines, dispatch_stages as stages, part_delivery as delivery, return_decisions as decisions

logger = logging.getLogger(__name__)

ADAPTER_EXTENSION = 'md_dispatch_run_outlook'
MODES = ('send', 'draft')
SUBJECT_LIMIT = 200
BODY_LIMIT = 20000
# A later dispatch leaves at least this many days: a nearer deadline is replaced by the one of the run.
FOLLOW_UP_DAYS = 14
# The values ``word_dispatch.word_message`` fills in.
PLACEHOLDERS = ('greeting', 'manager_name', 'manager_first_name', 'years', 'review_year', 'outlook_year',
                'review_due', 'outlook_due', 'sender_email', 'attachment_instructions', 'introduction')
KIND_LABELS = {'review': 'Rückblick', 'outlook': 'Ausblick', 'probation': 'Rückblick Probezeit'}

# Why an open part is held back, in the order they are checked.
HELD = {
    'no_manager': 'Keine zuständige Führungskraft',
    'unclear_part': 'Rückblick oder Ausblick nicht eindeutig verknüpft',
    'conflict': 'Widerspruch in den Stammdaten',
    'decision_open': 'Offener Entscheid im Stammdaten-Abgleich',
    'no_email': 'Keine Mailadresse der Führungskraft',
    'outlook_open': 'Anderer Outlook-Vorgang offen',
}
# Reasons HR cannot settle in the app: the SAP data has to change (see the page «Versand»).
OUTSIDE = ('conflict', 'no_email')
ERROR_CODES = {
    'outlook_unavailable': 'Outlook nicht erreichbar',
    'encryption_unverified': 'Verschlüsselung von Outlook nicht bestätigt',
    'package_error': 'Unterlagen liessen sich nicht erstellen',
    'technical_error': 'Technischer Fehler',
    'released_by_hr': 'Von HR als nicht gesendet vermerkt',
    'confirmed_by_hr': 'Von HR in Outlook bestätigt',
}
# Failures after which the run is held: the next mail would fail the same way.
STOPPING = ('outlook_unavailable', 'encryption_unverified', 'outlook_error')
PAUSE_CODES = {
    '': '',
    'outlook_unavailable': 'Outlook ist nicht erreichbar. Der Versand ist angehalten. '
                           'Bitte Outlook starten und dann «Weiter» wählen.',
    'encryption_unverified': 'Outlook hat die Verschlüsselung nicht bestätigt. Der Versand ist angehalten. '
                             'Bitte die Verschlüsselung in Outlook prüfen und dann «Weiter» wählen.',
    'outlook_error': 'Outlook meldete einen unerwarteten Fehler. Der Versand ist angehalten. '
                     'Bitte unten in Outlook nachsehen und dann «Weiter» wählen.',
    'technical_error': 'Ein technischer Fehler ist aufgetreten. Der Versand ist angehalten. '
                       'Bitte später «Weiter» wählen.',
    'failed': 'Nicht alle Unterlagen sind gesendet.',
}
STOP_CODES = {'': '', 'cancelled': 'Der Versand wurde beendet, bevor alle Führungskräfte an der Reihe waren.'}
UNCLEAR_TEXT = 'Ausgang unklar – bitte in Outlook nachsehen'
# The delivery text of a mail the run settled itself (no names, no paths).
RETIRED = 'Nicht an Outlook übergeben; beim erneuten Versuch durch neue Unterlagen ersetzt.'
ENDED = 'Nicht an Outlook übergeben; Versandlauf beendet.'


def available(db) -> bool:
    """Migration 021 is present."""
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='hr_dispatch_run_items'").fetchone() is not None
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


def outlook_lock(db):
    """The one reservation boundary of all Outlook routes (the same as for reminders and requests)."""
    from .return_requests import outlook_lock as lock
    return lock(db)


def _stamp() -> str:
    return decisions.now()


def _name(first, last, fallback='Führungskraft ohne Namen') -> str:
    return f"{first or ''} {last or ''}".strip() or fallback


# --- Scope --------------------------------------------------------------------------------------


def scope(org_units=(), manager_pns=()) -> dict:
    """The limit of a run to areas (form OE, sub-units included) or managers; empty means everything."""
    units = sorted({str(unit).strip() for unit in org_units if str(unit).strip()})
    managers = sorted({str(pn).strip() for pn in manager_pns if str(pn).strip()})
    return {'org_units': units, 'manager_pns': managers}


def in_scope(limit: dict, unit: str, manager_pn: str) -> bool:
    """A part belongs to the run when it is in a chosen area or goes to a chosen manager."""
    if not limit['org_units'] and not limit['manager_pns']:
        return True
    unit = unit or ''
    return manager_pn in limit['manager_pns'] or any(
        unit == value or unit.startswith(value + ' ') or unit.startswith(value + '/') for value in limit['org_units'])


# --- Plan ---------------------------------------------------------------------------------------


# A regular package of the cycle: not a probation request and not a repeated delivery (they keep their page).
REGULAR = ("json_extract(p.manifest_json,'$.probation_request') IS NULL "
           "AND json_extract(p.manifest_json,'$.redelivery') IS NULL")


def _not_in_run(db) -> str:
    """SQL: the package ``p`` was not made by a run (it comes from the earlier dispatch page)."""
    return 'AND p.id NOT IN (SELECT package_id FROM hr_dispatch_run_items WHERE package_id IS NOT NULL)' \
        if available(db) else ''


def _retry_packages(db) -> set[int]:
    """Packages of runs whose mail failed safely: nothing reached Outlook, they hold nothing."""
    if not available(db):
        return set()
    return {row[0] for row in db.execute('''SELECT i.package_id FROM hr_dispatch_run_items i
        JOIN word_mail_deliveries d ON d.package_id=i.package_id WHERE d.status='failed' ''')}


def prepared_packages(db, cycle_id) -> list[int]:
    """Regular packages of the earlier dispatch page never handed to Outlook (no mail), still current.

    Nothing of them reached a manager and no way sends them any more: they hold
    nothing, their parts are ready again, and a run discards them when it starts.
    """
    return [row[0] for row in db.execute(f'''SELECT p.id FROM word_dispatch_packages p
        LEFT JOIN word_mail_deliveries d ON d.package_id=p.id
        WHERE p.cycle_id=? AND p.discarded_at='' AND d.id IS NULL AND {REGULAR} {_not_in_run(db)}
          AND p.id=(SELECT MAX(x.id) FROM word_dispatch_packages x WHERE x.cycle_id=p.cycle_id
              AND x.manager_pn=p.manager_pn AND x.discarded_at=''
              AND COALESCE(json_extract(x.manifest_json,'$.stage_key'),'')
                  =COALESCE(json_extract(p.manifest_json,'$.stage_key'),''))
        ORDER BY p.id''', (cycle_id,))]


def _held_outputs(db, cycle_id) -> dict:
    """``part_delivery.outputs`` without the packages that hold nothing.

    Left out are packages of runs that are tried again and regular packages of the
    earlier page never handed to Outlook (``prepared_packages``).
    """
    outputs = delivery.outputs(db, cycle_id=cycle_id)
    retry = _retry_packages(db) | set(prepared_packages(db, cycle_id))
    if not retry:
        return outputs
    return {key: [output for output in values if output.get('package_id') not in retry]
            for key, values in outputs.items()}


def _conflicts(db, cycle_id) -> set[str]:
    """People with an open blocking contradiction of the cycle's SAP import.

    The same check that stopped the whole package (``word_dispatch.source_snapshot``,
    ``word_packages.check_sap_assignments``), applied per person here.
    """
    return {row[0] for row in db.execute('''SELECT DISTINCT i.person_number FROM sap_import_issues i
        JOIN cycles c ON c.sap_import_id=i.sap_import_id
        WHERE c.id=? AND i.status='open' AND i.severity='blocking' ''', (cycle_id,))}


def _open_decisions(db) -> dict[str, str]:
    """People whose documents wait for a decision in the SAP comparison: person number -> group.

    A contradiction in the file, a person missing from it and a change of manager
    not yet decided: until HR decides in the group, it is open who gets the
    documents, or whether the person still gets any.
    """
    from . import sap_overview, sap_staging
    if not sap_staging.available(db):
        return {}
    split = sap_overview.classify(db, sap_overview.open_rows(db))
    waiting: dict[str, str] = {}
    for code in (sap_overview.CONFLICT, sap_overview.MISSING, sap_overview.MANAGER_CHANGE):
        for row in split[code]:
            waiting.setdefault(row['person_number'], code)
    return waiting


def _goal_open(db) -> set[str]:
    """Cases with a dispatch of updated reviews still open in Outlook (``outlook_lock.check_goal_workflow``)."""
    from webapp.migrations import available as modern
    if not modern(db):
        return set()
    return {row[0] for row in db.execute('''SELECT DISTINCT o.case_id FROM hr_goal_dispatches d
        JOIN hr_goal_dispatch_outputs m ON m.dispatch_id=d.id JOIN hr_goal_outputs o ON o.id=m.output_id
        WHERE d.status IN ('processing','draft_created','failed')''')}


def _broken(db, row: dict, held: dict) -> dict | None:
    """A part ``part_responsibilities.resolve`` cannot read: held back, unless it needs nothing."""
    info = db.execute('''SELECT o.required,o.status,de.status AS event_status,de.event_type,dc.manager_pn,
            e.first_name,e.last_name,COALESCE(fo.org_unit,e.org_unit,'') AS org_unit,
            r.manager_pn AS assigned_pn,r.form_org_unit AS assigned_unit
        FROM document_obligations o JOIN dialog_events de ON de.id=o.dialog_event_id
        JOIN dialog_cases dc ON dc.case_id=de.legacy_case_id LEFT JOIN employees e ON e.pn=dc.employee_pn
        LEFT JOIN dialog_form_org_units fo ON fo.dialog_event_id=de.id
        LEFT JOIN hr_part_responsibilities r ON r.obligation_id=o.id WHERE o.id=?''',
                      (row['obligation_id'],)).fetchone()
    if info is None or not info['required'] or info['status'] == 'waived' \
            or info['event_status'] in ('cancelled', 'no_md'):
        return None
    manager = info['assigned_pn'] if info['assigned_pn'] is not None else info['manager_pn']
    if delivery.covering(held.get((row['case_id'], row['document_kind']), []), manager, info['status']):
        return None
    known = bool(manager) and db.execute('SELECT 1 FROM employees WHERE pn=?', (manager,)).fetchone() is not None
    kind = 'probation' if row['document_kind'] == 'review' and info['event_type'] == 'probation_review' \
        else row['document_kind']
    return {'obligation_id': row['obligation_id'], 'case_id': row['case_id'], 'kind': row['document_kind'],
            'document': KIND_LABELS[kind], 'employee_pn': row['employee_pn'],
            'person': _name(info['first_name'], info['last_name'], 'Person ohne Namen'),
            'manager_pn': manager or '', 'manager_name': '',
            'form_org_unit': (info['assigned_unit'] if info['assigned_unit'] is not None else info['org_unit']) or '',
            'reason': 'unclear_part' if known else 'no_manager'}


def _reasons(held: list[dict]) -> list[dict]:
    """The held parts per reason, as short rows: per manager for a missing address, else per person."""
    reasons = []
    for code, text in HELD.items():
        parts = [part for part in held if part['reason'] == code]
        if not parts:
            continue
        rows: dict = {}
        for part in parts:
            key = part['manager_pn'] if code == 'no_email' else part['employee_pn']
            row = rows.setdefault(key, {
                'name': part['manager_name'] if code == 'no_email' else part['person'],
                'manager_pn': part['manager_pn'], 'employee_pn': part['employee_pn'],
                'case_id': part['case_id'], 'kind': part['kind'], 'group': part.get('group', ''), 'documents': 0})
            row['documents'] += 1
        reasons.append({'reason': code, 'text': text, 'documents': len(parts),
                        'rows': sorted(rows.values(), key=lambda row: (row['name'], row['manager_pn']))})
    return reasons


def plan(db, cycle_id, *, limit: dict | None = None) -> dict:
    """What a run of ``cycle_id`` would send now, and what it holds back. Reads only.

    ``groups``: one per manager with the ready parts and ``selected_parts`` for the
    package; ``held``: parts held back, each with the first reason that applies;
    ``reasons``: the held parts per reason in short rows. ``units`` and ``managers``:
    the choices to limit the run (all open parts, whatever the limit).
    """
    limit = limit or scope()
    held_outputs = _held_outputs(db, cycle_id)
    broken: list[dict] = []
    items = stages.inventory(db, cycle_id, held=held_outputs, on_error=lambda row, _error: broken.append(row))
    conflicts = _conflicts(db, cycle_id)
    waiting = _open_decisions(db)
    goal_open = _goal_open(db)
    groups: dict[str, dict] = {}
    held = []
    units: set[str] = set()
    managers: dict[str, str] = {}
    for part in items:
        if part['covered']:
            continue
        manager = part['manager_pn']
        unit = part['form_org_unit'] or ''
        manager_name = part['manager_name'] or 'Führungskraft ohne Namen'
        units.add(unit)
        managers[manager] = manager_name
        if not in_scope(limit, unit, manager):
            continue
        email = (part['recipient_email'] or '').strip()
        checks = (('conflict', part['employee_pn'] in conflicts or manager in conflicts),
                  ('decision_open', part['employee_pn'] in waiting),
                  ('no_email', not email),
                  ('outlook_open', part['kind'] == 'review' and part['case_id'] in goal_open))
        code = next((name for name, applies in checks if applies), '')
        entry = {'obligation_id': part['obligation_id'], 'case_id': part['case_id'], 'kind': part['kind'],
                 'document_kind': part['document_kind'], 'document': KIND_LABELS[part['document_kind']],
                 'employee_pn': part['employee_pn'],
                 'person': _name(part['first_name'], part['last_name'], 'Person ohne Namen'),
                 'manager_pn': manager, 'manager_name': manager_name, 'form_org_unit': unit,
                 'period_end': part['period_end'], 'due_date': part['due_date']}
        if code:
            held.append({**entry, 'reason': code, 'group': waiting.get(part['employee_pn'], '')})
            continue
        group = groups.setdefault(manager, {'manager_pn': manager, 'manager_name': manager_name, 'email': email,
                                            'parts': [], 'selected_parts': {}})
        group['parts'].append(entry)
        group['selected_parts'].setdefault(part['case_id'], []).append(part['document_kind'])
    for row in broken:
        part = _broken(db, row, held_outputs)
        if part is None:
            continue
        units.add(part['form_org_unit'])
        if in_scope(limit, part['form_org_unit'], part['manager_pn']):
            held.append(part)
    ordered = sorted(groups.values(), key=lambda group: (group['manager_name'], group['manager_pn']))
    return {'cycle_id': cycle_id, 'scope': limit, 'groups': ordered, 'held': held, 'reasons': _reasons(held),
            'documents': sum(len(group['parts']) for group in ordered), 'messages': len(ordered),
            'units': sorted(unit for unit in units if unit),
            'managers': dict(sorted(managers.items(), key=lambda item: (item[1], item[0])))}


# The required parts of a cycle as ``dispatch_stages.inventory`` reads them, in one query instead of one
# ``part_responsibilities.resolve`` per part. ``ambiguous``: the case has another part of the kind
# (resolve refuses it); ``known_employee`` / ``known_manager``: present in the master data.
COUNT_PARTS = """SELECT dc.case_id,o.document_kind AS kind,o.required,o.status,de.status AS event_status,
        dc.employee_pn,COALESCE(r.manager_pn,dc.manager_pn) AS manager_pn,COALESCE(m.email,'') AS email,
        m.pn IS NOT NULL AS known_manager,e.pn IS NOT NULL AS known_employee,
        (SELECT COUNT(*) FROM dialog_events x JOIN document_obligations y ON y.dialog_event_id=x.id
         WHERE x.legacy_case_id=dc.case_id AND y.document_kind=o.document_kind)>1 AS ambiguous
    FROM dialog_cases dc JOIN dialog_events de ON de.legacy_case_id=dc.case_id
    JOIN document_obligations o ON o.dialog_event_id=de.id
    LEFT JOIN employees e ON e.pn=dc.employee_pn
    LEFT JOIN {responsibilities} r ON r.obligation_id=o.id
    LEFT JOIN employees m ON m.pn=COALESCE(r.manager_pn,dc.manager_pn)
    WHERE dc.cycle_id=? AND dc.active=1 AND o.document_kind IN ('review','outlook')"""


def counts(db, cycle_id) -> dict:
    """The numbers of ``plan`` without a limit, for «Heute» and the task list. Reads only.

    ``managers`` and ``documents`` ready, ``held`` held back; of these ``held_conflict``
    and ``held_no_email``, the reasons only the SAP data can settle (``OUTSIDE``). The
    same rules as ``plan`` (``part_delivery.covering``, the first reason of ``HELD``),
    read in one query instead of one resolution per part.
    """
    result = {'managers': 0, 'documents': 0, 'held': 0, 'held_conflict': 0, 'held_no_email': 0}
    if not db.execute('SELECT 1 FROM cycles WHERE id=?', (cycle_id,)).fetchone():
        return result
    from webapp.migrations import available as modern
    held_outputs = _held_outputs(db, cycle_id)
    conflicts = _conflicts(db, cycle_id)
    waiting = _open_decisions(db)
    goal_open = _goal_open(db)
    responsibilities = 'hr_part_responsibilities' if modern(db) else '(SELECT NULL AS obligation_id,NULL AS manager_pn)'
    ready: set[str] = set()
    for row in db.execute(COUNT_PARTS.format(responsibilities=responsibilities), (cycle_id,)):
        if not row['required'] or row['status'] == 'waived' or row['event_status'] in ('cancelled', 'no_md'):
            continue
        manager = row['manager_pn']
        if delivery.covering(held_outputs.get((row['case_id'], row['kind']), []), manager, row['status']):
            continue
        if row['ambiguous'] or not row['known_employee'] or not row['known_manager']:
            result['held'] += 1  # held back as in ``_broken``: no manager, or the part not clearly linked
            continue
        if row['employee_pn'] in conflicts or manager in conflicts:
            result['held'] += 1
            result['held_conflict'] += 1
            continue
        if row['employee_pn'] in waiting or not row['email'].strip() \
                or (row['kind'] == 'review' and row['case_id'] in goal_open):
            result['held'] += 1
            if row['employee_pn'] not in waiting and not row['email'].strip():
                result['held_no_email'] += 1
            continue
        result['documents'] += 1
        ready.add(manager)
    result['managers'] = len(ready)
    return result


def obstacles(plan_value: dict, template_paths: dict) -> str:
    """One message when something missing holds everything back (Word templates), else ''."""
    from .word_packages import preparation_templates
    kinds = sorted({part['document_kind'] for group in plan_value['groups'] for part in group['parts']})
    missing = [KIND_LABELS[kind] for kind in kinds
               if not template_paths.get(kind) or not Path(template_paths[kind]).is_file()]
    if plan_value['groups']:
        labels = {'reflection': 'Reflexion', 'feedback': 'Feedback'}
        missing += [labels[kind] for kind, path in preparation_templates(template_paths).items() if not path.is_file()]
    if not missing:
        return ''
    return ('Word-Vorlage fehlt: ' + ', '.join(missing) + '. Es wird nichts versendet, bis sie in der '
            'Einrichtung hinterlegt ist.')


# --- Deadline of a later dispatch ---------------------------------------------------------------


def _today() -> date:
    return date.today()


def _after(day: date) -> str:
    return (day + timedelta(days=FOLLOW_UP_DAYS)).isoformat()


def follow_up(db, cycle_id, plan_value: dict) -> dict | None:
    """The deadline a run of ``plan_value`` would set, or None for the first dispatch of the cycle.

    ``due_date``: the default (today plus 14 days); ``earliest``: today; ``documents``: the ready parts whose
    own deadline is missing, past or less than 14 days away. Reads only.
    """
    from . import cycle_follow
    if cycle_follow.follows(db, cycle_id):
        return None
    due_date = _after(_today())
    near = sum(1 for group in plan_value['groups'] for part in group['parts'] if part['due_date'] < due_date)
    return {'due_date': due_date, 'earliest': _today().isoformat(), 'documents': near}


def follow_up_date(value) -> str:
    """The date HR entered for a later dispatch, None for the default. Raises ValueError."""
    if value is None:
        return _after(_today())
    try:
        chosen = date.fromisoformat(str(value).strip())
    except ValueError:
        raise ValueError('Bitte ein gültiges Datum als neue Frist angeben.') from None
    if chosen < _today():
        raise ValueError('Die neue Frist darf nicht in der Vergangenheit liegen.')
    return chosen.isoformat()


def _own_deadline(run: dict, due_date: str) -> str:
    """The deadline that holds for a part with ``due_date`` in this later dispatch.

    Far enough away, it stays. Otherwise the date of the run holds, but a deadline is never
    shortened: a later one stays (HR chose an early date, or the part came near only since the start).
    """
    if due_date >= _after(_today()):
        return due_date
    return max(run['follow_up_due_date'], due_date)


def _mail_deadlines(db, run: dict, parts: list[dict]) -> dict:
    """The deadlines the mail names: per part, and per kind for a kind without a part in the package."""
    cycle = db.execute('SELECT review_due_date,outlook_due_date FROM cycles WHERE id=?', (run['cycle_id'],)).fetchone()
    return {'parts': [{'case_id': part['case_id'], 'kind': part['kind'],
                       'due_date': _own_deadline(run, part['due_date'])} for part in parts],
            'review': _own_deadline(run, cycle['review_due_date'] or ''),
            'outlook': _own_deadline(run, cycle['outlook_due_date'] or '')}


def _set_deadlines(db, run: dict, group: dict, stamp: str) -> dict:
    """Write the deadlines of the parts of one package in the open transaction; returns ``_mail_deadlines``.

    A part that already has the date of the run (a retry) is left as it is.
    """
    current = {row['id']: row['due_date'] for row in db.execute(
        'SELECT id,due_date FROM document_obligations WHERE id IN (SELECT value FROM json_each(?))',
        (json.dumps([part['obligation_id'] for part in group['parts']]),))}
    parts = [{**part, 'due_date': current[part['obligation_id']]} for part in group['parts']]
    for part in parts:
        due_date = _own_deadline(run, part['due_date'])
        if due_date == part['due_date']:
            continue
        db.execute('UPDATE document_obligations SET due_date=?,updated_at=? WHERE id=?',
                   (due_date, stamp, part['obligation_id']))
        db.execute('''INSERT INTO deadline_changes(cycle_id,obligation_id,manager_pn,scope,document_kind,
            old_due_date,new_due_date,reason,user_id,created_at) VALUES (?,?,?,'case',?,?,?,?,?,?)''',
                   (run['cycle_id'], part['obligation_id'], group['manager_pn'], part['kind'], part['due_date'],
                    due_date, deadlines.FOLLOW_UP_REASON, run['user_id'], stamp))
    return _mail_deadlines(db, run, parts)


def _renew_follow_up(db, run: dict) -> None:
    """A run going on after its own date passed gets a new one, so that no mail names a past deadline."""
    if not run['follow_up_due_date'] or run['follow_up_due_date'] >= _today().isoformat():
        return
    run['follow_up_due_date'] = _after(_today())
    with db:
        db.execute('UPDATE hr_dispatch_runs SET follow_up_due_date=? WHERE id=?', (run['follow_up_due_date'], run['id']))
        decisions._audit(db, run['user_id'], 'dispatch_run_deadline_renewed', 'hr_dispatch_runs', run['id'],
                         {'days': FOLLOW_UP_DAYS}, _stamp())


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
    """The subject and text templates of a run, checked; empty means the default. Raises ValueError."""
    from .word_dispatch import DEFAULT_WORD_BODY, DEFAULT_WORD_SUBJECT
    subject = str(subject_template or '').strip() or DEFAULT_WORD_SUBJECT
    body = str(body_template or '').replace('\r\n', '\n').strip() or DEFAULT_WORD_BODY
    if len(subject) > SUBJECT_LIMIT or '\n' in subject or '\r' in subject:
        raise ValueError(f'Der Betreff muss eine Zeile mit höchstens {SUBJECT_LIMIT} Zeichen sein.')
    if len(body) > BODY_LIMIT:
        raise ValueError(f'Der Text ist zu lang (höchstens {BODY_LIMIT} Zeichen).')
    _fields(subject)
    _fields(body)
    return subject, body


def _mail_row(db, cycle_id, manager_pn: str, manifest: dict) -> dict:
    row = db.execute('''SELECT c.review_year,c.outlook_year,c.review_due_date,c.outlook_due_date,
            e.first_name,e.last_name,e.salutation FROM cycles c LEFT JOIN employees e ON e.pn=?
        WHERE c.id=?''', (manager_pn, cycle_id)).fetchone()
    return {'manager_pn': manager_pn, 'manager_name': _name(row['first_name'], row['last_name'], ''),
            'manager_first_name': row['first_name'] or '', 'manager_salutation': row['salutation'] or '',
            'review_year': row['review_year'], 'outlook_year': row['outlook_year'],
            'review_due_date': row['review_due_date'], 'outlook_due_date': row['outlook_due_date'],
            'manifest_json': json.dumps(manifest, ensure_ascii=False)}


def compose(db, cycle_id, manager_pn: str, manifest: dict, *, sender_email: str, subject_template: str = '',
            body_template: str = '') -> tuple[str, str]:
    """Subject and HTML text of the mail with one package, exactly as written. Raises ValueError."""
    from .word_dispatch import word_message
    subject, body = templates(subject_template, body_template)
    return word_message(_mail_row(db, cycle_id, manager_pn, manifest), sender_email=sender_email,
                        subject_template=subject, body_template=body, as_written=True)


def sample(db, cycle_id, *, template_paths: dict, work_dir, manager_pn: str = '', limit: dict | None = None) -> dict:
    """The package one manager of the plan would get (the first by default), made but not registered.

    Nothing is written to the database; the file exists only in a temporary folder
    while it is read. Returns the bytes, the file name, the manifest and the group.
    Raises ValueError (nothing ready, or the package cannot be made).
    """
    from .word_packages import create_word_package
    groups = plan(db, cycle_id, limit=limit)['groups']
    if not groups:
        raise ValueError('Es ist nichts bereit zum Versand.')
    group = next((value for value in groups if value['manager_pn'] == manager_pn), groups[0])
    Path(work_dir).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='md-sample-', dir=work_dir) as directory:
        try:
            path, manifest = create_word_package(db, cycle_id=cycle_id, manager_pn=group['manager_pn'],
                                                 template_paths=template_paths, output_dir=Path(directory),
                                                 selected_parts=group['selected_parts'])
        except LookupError as error:
            raise ValueError(str(error)) from None
        return {'content': path.read_bytes(), 'filename': path.name, 'manifest': manifest, 'group': group}


def preview(db, cycle_id, *, template_paths: dict, work_dir, sender_email: str, manager_pn: str = '',
            subject_template: str = '', body_template: str = '', limit: dict | None = None,
            follow_up_due_date: str | None = None) -> dict:
    """The mail one manager of the plan would get, with the text as edited. Raises ValueError.

    ``follow_up_due_date``: the date entered for a later dispatch (None: the default).
    """
    subject, body = templates(subject_template, body_template)
    own = follow_up(db, cycle_id, {'groups': []})
    due_date = follow_up_date(follow_up_due_date) if own else ''
    made = sample(db, cycle_id, template_paths=template_paths, work_dir=work_dir, manager_pn=manager_pn, limit=limit)
    group = made['group']
    # The run gives every package its stage key; the list of documents follows from it.
    manifest = {**made['manifest'], 'stage_key': 'vorschau'}
    if own:
        run = {'cycle_id': cycle_id, 'follow_up_due_date': due_date}
        manifest['deadlines'] = _mail_deadlines(db, run, group['parts'])
    subject, body_html = compose(db, cycle_id, group['manager_pn'], manifest, sender_email=sender_email,
                                 subject_template=subject, body_template=body)
    return {'subject': subject, 'body_html': body_html, 'recipient': group['email'],
            'manager_pn': group['manager_pn'], 'manager_name': group['manager_name']}


# --- Run ----------------------------------------------------------------------------------------


def get(db, run_id) -> dict | None:
    """A run with the counts of its managers."""
    if run_id is None or not available(db):
        return None
    row = db.execute('SELECT * FROM hr_dispatch_runs WHERE id=?', (run_id,)).fetchone()
    if not row:
        return None
    run = dict(row)
    counts = {'sent_confirmed': 0, 'draft_created': 0, 'processing': 0, 'failed': 0}
    documents = {'sent_confirmed': 0, 'draft_created': 0}
    errors: dict[str, int] = {}
    for item in db.execute('SELECT status,error_code,documents FROM hr_dispatch_run_items WHERE run_id=?', (run_id,)):
        counts[item['status']] = counts.get(item['status'], 0) + 1
        if item['status'] in documents:
            documents[item['status']] += item['documents']
        if item['status'] == 'failed':
            errors[item['error_code']] = errors.get(item['error_code'], 0) + 1
    for key in ('held_json', 'scope_json'):
        try:
            run[key[:-5]] = json.loads(run[key] or '{}')
        except ValueError:
            run[key[:-5]] = {}
    run['scope'] = scope(run['scope'].get('org_units', ()), run['scope'].get('manager_pns', ()))
    run.update(counts=counts, documents=documents, errors=errors, managers=sum(counts.values()))
    return run


def active(db) -> dict | None:
    """The run still going on, if any (it stays until every manager is done or HR ends it)."""
    if not available(db):
        return None
    row = db.execute("SELECT id FROM hr_dispatch_runs WHERE finished_at='' ORDER BY id DESC LIMIT 1").fetchone()
    return get(db, row['id']) if row else None


def _finish(db, run_id: int, stop_code: str = '', user_id=None) -> None:
    """End the run. Its mails that failed safely are settled as not handed over: the parts are free again."""
    stamp = _stamp()
    with db:
        changed = db.execute("""UPDATE hr_dispatch_runs SET stop_code=?,pause_code='',finished_at=?,updated_at=?
            WHERE id=? AND finished_at=''""", (stop_code, stamp, stamp, run_id)).rowcount
        if changed:
            db.execute('''UPDATE word_mail_deliveries SET status='cancelled',error_message=?,updated_at=?
                WHERE status='failed' AND package_id IN (SELECT package_id FROM hr_dispatch_run_items
                    WHERE run_id=? AND package_id IS NOT NULL)''', (ENDED, stamp, run_id))
            run = db.execute('SELECT user_id FROM hr_dispatch_runs WHERE id=?', (run_id,)).fetchone()
            counts = {row['status']: row['n'] for row in db.execute(
                'SELECT status,COUNT(*) AS n FROM hr_dispatch_run_items WHERE run_id=? GROUP BY status', (run_id,))}
            decisions._audit(db, user_id if user_id is not None else run['user_id'], 'dispatch_run_finished',
                             'hr_dispatch_runs', run_id, {'stop_code': stop_code, 'managers': counts}, stamp)


def _pause(db, run_id: int, code: str) -> None:
    with db:
        db.execute("UPDATE hr_dispatch_runs SET pause_code=?,updated_at=? WHERE id=? AND finished_at=''",
                   (code, _stamp(), run_id))


def end(db, run_id: int, *, user_id=None) -> bool:
    """HR ends a run before every manager is done (mails already made stay as they are)."""
    run = active(db)
    if not run or run['id'] != run_id:
        return False
    with outlook_lock(db):
        _finish(db, run_id, 'cancelled', user_id)
    return True


def start(db, cycle_id, *, mode: str, sender_email: str, request_key: str, template_paths: dict,
          subject_template: str = '', body_template: str = '', limit: dict | None = None, user_id=None,
          follow_up_due_date: str | None = None) -> int:
    """A new run with the text for all its mails. Raises ValueError.

    ``follow_up_due_date``: the date HR entered for a later dispatch (None: the default,
    ``follow_up``); the first dispatch of a cycle ignores it.

    The same ``request_key`` (one confirmation, clicked twice or sent from two
    windows) gives the run it started, never a second one. While a run is going
    on, no other starts.
    """
    from .word_dispatch import DEFAULT_WORD_BODY, DEFAULT_WORD_SUBJECT
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    request_key = str(request_key or '').strip()[:100]
    if not request_key:
        raise ValueError('Die Seite ist abgelaufen. Bitte neu laden.')
    known = db.execute('SELECT id FROM hr_dispatch_runs WHERE request_key=?', (request_key,)).fetchone()
    if known:
        return known['id']
    if mode not in MODES:
        raise ValueError('Bitte «Jetzt senden» oder «Als Outlook-Entwürfe anlegen» wählen.')
    subject, body = templates(subject_template, body_template)
    if not db.execute('SELECT 1 FROM cycles WHERE id=?', (cycle_id,)).fetchone():
        raise ValueError('Bitte einen Durchlauf wählen.')
    if active(db):
        raise ValueError('Ein Versand läuft bereits. Bitte diesen zuerst fortsetzen oder beenden.')
    limit = limit or scope()
    current = plan(db, cycle_id, limit=limit)
    if not current['messages']:
        raise ValueError('Es ist nichts bereit zum Versand.')
    problem = obstacles(current, template_paths)
    if problem:
        raise ValueError(problem)
    own = follow_up(db, cycle_id, current)
    own_date = follow_up_date(follow_up_due_date) if own else ''
    held: dict[str, int] = {}
    for part in current['held']:
        held[part['reason']] = held.get(part['reason'], 0) + 1
    stamp = _stamp()
    edited = subject != DEFAULT_WORD_SUBJECT or body != DEFAULT_WORD_BODY
    try:
        db.execute('BEGIN IMMEDIATE')
        known = db.execute('SELECT id FROM hr_dispatch_runs WHERE request_key=?', (request_key,)).fetchone()
        if known:
            db.rollback()
            return known['id']
        if db.execute("SELECT 1 FROM hr_dispatch_runs WHERE finished_at=''").fetchone():
            db.rollback()
            raise ValueError('Ein Versand läuft bereits. Bitte diesen zuerst fortsetzen oder beenden.')
        run_id = db.execute('''INSERT INTO hr_dispatch_runs(cycle_id,user_id,mode,sender_email,subject_template,
            body_template,scope_json,stage_key,request_key,held_json,created_at,updated_at,follow_up_due_date)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                            (cycle_id, user_id, mode, sender_email, subject, body, json.dumps(limit, sort_keys=True),
                             uuid.uuid4().hex, request_key, json.dumps(held, sort_keys=True), stamp, stamp,
                             own_date)).lastrowid
        # Packages of the earlier page that never reached Outlook: their parts go with this run.
        prepared = prepared_packages(db, cycle_id)
        discarded = db.execute(f'''UPDATE word_dispatch_packages SET discarded_at=? WHERE discarded_at=''
            AND id IN ({','.join('?' for _ in prepared) or 'NULL'})
            AND NOT EXISTS(SELECT 1 FROM word_mail_deliveries d WHERE d.package_id=word_dispatch_packages.id)''',
                               (stamp, *prepared)).rowcount
        details = {'mode': mode, 'cycle_id': cycle_id, 'managers': current['messages'],
                   'documents': current['documents'], 'held': held,
                   'limited': bool(limit['org_units'] or limit['manager_pns']), 'edited': edited}
        if discarded:
            details['discarded'] = discarded
        if own and own['documents']:
            details['new_deadlines'] = own['documents']
        decisions._audit(db, user_id, 'dispatch_run_started', 'hr_dispatch_runs', run_id, details, stamp)
        db.commit()
    except ValueError:
        raise
    except Exception:
        decisions._rollback(db)
        raise
    return run_id


def _overlaps(manifest_json: str, parts: set) -> bool:
    documents = json.loads(manifest_json).get('documents', [])
    return any((doc['case_id'], delivery.part_kind(doc['kind'])) in parts for doc in documents)


def _reserve(db, run: dict, group: dict, *, template_paths: dict, directory: Path, sender_email: str):
    """Package, mail and entry as 'processing', committed before Outlook; None when the manager is done.

    Raises for a package that cannot be made; the caller records the failure.
    """
    from .word_dispatch import source_snapshot
    stamp = _stamp()
    db.execute('BEGIN IMMEDIATE')
    existing = db.execute('SELECT id,status FROM hr_dispatch_run_items WHERE run_id=? AND manager_pn=?',
                          (run['id'], group['manager_pn'])).fetchone()
    if existing and existing['status'] != 'failed':
        db.rollback()
        return None
    # Before the snapshot, which holds the deadlines: undone with the package if it cannot be made.
    extra = {'dispatch_run_id': run['id']}
    if run['follow_up_due_date']:
        extra['deadlines'] = _set_deadlines(db, run, group, stamp)
    snapshot = source_snapshot(db, cycle_id=run['cycle_id'], manager_pn=group['manager_pn'],
                               template_paths=template_paths, selected_parts=group['selected_parts'])
    package_id, manifest = stages.write_package(
        db, cycle_id=run['cycle_id'], group={**group, 'snapshot': snapshot}, template_paths=template_paths,
        directory=directory, stage_key=run['stage_key'], extra=extra)
    # A mail of a run that failed safely for these parts is replaced by this one.
    wanted = {(part['case_id'], part['kind']) for part in group['parts']}
    for row in db.execute('''SELECT p.id,p.manifest_json FROM hr_dispatch_run_items i
            JOIN word_dispatch_packages p ON p.id=i.package_id JOIN word_mail_deliveries d ON d.package_id=p.id
            WHERE d.status='failed' AND p.cycle_id=?''', (run['cycle_id'],)).fetchall():
        if _overlaps(row['manifest_json'], wanted):
            db.execute('''UPDATE word_mail_deliveries SET status='cancelled',error_message=?,updated_at=?
                WHERE package_id=? AND status='failed' ''', (RETIRED, stamp, row['id']))
    subject, body_html = compose(db, run['cycle_id'], group['manager_pn'], manifest, sender_email=sender_email,
                                 subject_template=run['subject_template'], body_template=run['body_template'])
    db.execute('''INSERT INTO word_mail_deliveries(package_id,sender_email,recipient_email,subject,body_html,status,
        created_at,updated_at) VALUES (?,?,?,?,?,'processing',?,?)''',
               (package_id, sender_email, group['email'], subject, body_html, stamp, stamp))
    documents = len(manifest['documents'])
    if existing:
        db.execute('''UPDATE hr_dispatch_run_items SET package_id=?,status='processing',error_code='',documents=?,
            updated_at=? WHERE id=?''', (package_id, documents, stamp, existing['id']))
    else:
        db.execute('''INSERT INTO hr_dispatch_run_items(run_id,manager_pn,package_id,status,documents,created_at,
            updated_at) VALUES (?,?,?,'processing',?,?,?)''',
                   (run['id'], group['manager_pn'], package_id, documents, stamp, stamp))
    db.execute('UPDATE hr_dispatch_runs SET updated_at=? WHERE id=?', (stamp, run['id']))
    # Committed before Outlook: an interruption leaves 'processing', never a blind second mail.
    db.commit()
    stored = db.execute('SELECT stored_path FROM word_dispatch_packages WHERE id=?', (package_id,)).fetchone()[0]
    return {'package_id': package_id, 'manifest': manifest, 'stored_path': stored, 'subject': subject,
            'body_html': body_html, 'documents': documents}


def _record_failure(db, run: dict, group: dict, code: str) -> None:
    """A manager whose package could not be made: an entry 'failed' without a mail; never raises."""
    stamp = _stamp()
    try:
        with db:
            changed = db.execute('''UPDATE hr_dispatch_run_items SET status='failed',error_code=?,updated_at=?
                WHERE run_id=? AND manager_pn=? AND status='failed' ''',
                                 (code, stamp, run['id'], group['manager_pn'])).rowcount
            if not changed:
                db.execute('''INSERT OR IGNORE INTO hr_dispatch_run_items(run_id,manager_pn,status,error_code,documents,
                    created_at,updated_at) VALUES (?,?,'failed',?,?,?,?)''',
                           (run['id'], group['manager_pn'], code, len(group['parts']), stamp, stamp))
            decisions._audit(db, run['user_id'], 'dispatch_run_message', 'hr_dispatch_runs', run['id'],
                             {'status': 'failed', 'error_code': code, 'documents': len(group['parts']),
                              'mode': run['mode']}, stamp)
    except Exception as error:
        decisions._rollback(db)
        logger.error('Versandlauf: Fehler nicht gespeichert (%s)', type(error).__name__)


def _keep_unclear(db, run: dict, reserved: dict, error: Exception) -> str:
    """Outlook failed somewhere between creating and sending: the mail may exist.

    Mail and entry stay 'processing' («In Outlook nachsehen», HR decides) and the run
    is held instead of repeating the mail.
    """
    logger.error('Versandlauf: Outlook mit unklarem Ausgang (%s)', type(error).__name__)
    try:
        with db:
            decisions._audit(db, run['user_id'], 'dispatch_run_message', 'word_dispatch_packages',
                             reserved['package_id'], {'run_id': run['id'], 'status': 'processing',
                                                      'error_code': 'outlook_error', 'documents': reserved['documents'],
                                                      'mode': run['mode']}, _stamp())
    except Exception:
        decisions._rollback(db)
    return 'outlook_error'


def _send_one(db, run: dict, group: dict, adapter, *, template_paths: dict, output_dir: Path) -> str:
    """Make, hand over and record the mail to one manager. Returns a status or error code."""
    from .mail_attachments import outlook_attachments, package_documents
    directory = Path(output_dir) / ('WORD-RUN-' + uuid.uuid4().hex)
    try:
        reserved = _reserve(db, run, group, template_paths=template_paths, directory=directory,
                            sender_email=run['sender_email'])
    except (ValueError, LookupError, OSError) as error:
        decisions._rollback(db)
        shutil.rmtree(directory, ignore_errors=True)
        logger.warning('Versandlauf: Unterlagen nicht erstellt (%s)', type(error).__name__)
        _record_failure(db, run, group, 'package_error')
        return 'package_error'
    except Exception as error:
        decisions._rollback(db)
        shutil.rmtree(directory, ignore_errors=True)
        logger.error('Versandlauf: Reservierung fehlgeschlagen (%s)', type(error).__name__)
        _record_failure(db, run, group, 'technical_error')
        return 'technical_error'
    if reserved is None:
        shutil.rmtree(directory, ignore_errors=True)
        return 'dropped'
    code = ''
    response = None
    unclear_error = None
    called = False
    try:
        with outlook_attachments(reserved['stored_path'], package_documents(reserved['manifest'])) as attachments:
            method = adapter.send_encrypted if run['mode'] == 'send' else adapter.create_encrypted_draft
            called = True
            try:
                response = method(sender_email=run['sender_email'], recipient_email=group['email'],
                                  subject=reserved['subject'], body_html=reserved['body_html'], attachments=attachments)
                if not getattr(response, 'encryption_flag_verified', False):
                    code = 'encryption_unverified'
            except OutlookUnavailableError as error:
                # The adapter says whether Outlook failed before anything could exist.
                if getattr(error, 'outcome_uncertain', False):
                    unclear_error = error
                else:
                    code = 'outlook_unavailable'
            except EncryptionVerificationError:
                code = 'encryption_unverified'
            except FileNotFoundError:
                # The adapter checks the attachments before Outlook is opened.
                code = 'package_error'
            except Exception as error:
                unclear_error = error
    except (ValueError, OSError) as error:
        if not called:
            # The stored package could not be read: nothing reached Outlook.
            logger.warning('Versandlauf: Paket nicht lesbar (%s)', type(error).__name__)
            code = 'package_error'
        else:
            logger.warning('Versandlauf: Temporäre Anhänge nicht entfernt (%s)', type(error).__name__)
    if unclear_error is not None:
        return _keep_unclear(db, run, reserved, unclear_error)
    status = 'failed' if code else ('sent_confirmed' if run['mode'] == 'send' else 'draft_created')
    stamp = _stamp()
    try:
        with db:
            db.execute('''UPDATE word_mail_deliveries SET status=?,encryption_flag_verified=?,outlook_entry_id=?,
                error_message=?,updated_at=? WHERE package_id=? AND status='processing' ''',
                       (status, 0 if code else 1, '' if code else str(getattr(response, 'entry_id', '') or ''),
                        ERROR_CODES.get(code, ''), stamp, reserved['package_id']))
            db.execute('''UPDATE hr_dispatch_run_items SET status=?,error_code=?,updated_at=?
                WHERE run_id=? AND manager_pn=? AND status='processing' ''',
                       (status, code, stamp, run['id'], group['manager_pn']))
            decisions._audit(db, run['user_id'], 'dispatch_run_message', 'word_dispatch_packages',
                             reserved['package_id'], {'run_id': run['id'], 'status': status, 'error_code': code,
                                                      'documents': reserved['documents'], 'mode': run['mode']}, stamp)
    except Exception as error:
        # The mail may exist: the entry stays 'processing' and the page shows «In Outlook nachsehen».
        decisions._rollback(db)
        logger.error('Versandlauf: Ergebnis nicht gespeichert (%s)', type(error).__name__)
        return 'outlook_error'
    return code or status


def _not_sent(db, run_id: int, managers: set[str]) -> int:
    """Managers of the run whose mail failed safely and who still have something ready."""
    return sum(1 for row in db.execute(
        "SELECT manager_pn FROM hr_dispatch_run_items WHERE run_id=? AND status='failed'", (run_id,))
        if row['manager_pn'] in managers)


def step(db, run_id: int, *, template_paths: dict, output_dir, adapter=None, user_id=None, time_budget=None,
         limit=None) -> dict | None:
    """One step of the active run ``run_id``; returns the run afterwards, or None.

    None when ``run_id`` is not the active run. The plan is computed once per
    step; mails are made one manager after the other until ``limit`` managers or
    ``time_budget`` seconds are reached. Raises ``outlook_lock.LockBusyError`` (a
    ValueError) when another Outlook operation runs at the same time; the run
    then simply goes on later.
    """
    run = active(db)
    if not run or run['id'] != run_id:
        return None
    started = time.monotonic()
    with outlook_lock(db):
        if run['pause_code']:
            with db:
                db.execute("UPDATE hr_dispatch_runs SET pause_code='' WHERE id=?", (run_id,))
            run['pause_code'] = ''
        _renew_follow_up(db, run)
        current = plan(db, run['cycle_id'], limit=run['scope'])
        made = {row['manager_pn']: row['status'] for row in db.execute(
            'SELECT manager_pn,status FROM hr_dispatch_run_items WHERE run_id=?', (run_id,))}
        # A manager not sent is tried again, after those not tried yet.
        todo = sorted((group for group in current['groups'] if made.get(group['manager_pn'], 'failed') == 'failed'),
                      key=lambda group: group['manager_pn'] in made)
        adapter = adapter if adapter is not None else outlook_adapter()
        processed = 0
        for group in todo:
            if limit is not None and processed >= limit:
                break
            if time_budget is not None and processed and time.monotonic() - started >= time_budget:
                break
            code = _send_one(db, run, group, adapter, template_paths=template_paths, output_dir=Path(output_dir))
            processed += 1
            if code in STOPPING:
                _pause(db, run_id, code)
                return get(db, run_id)
        if processed >= len(todo):
            waiting = _not_sent(db, run_id, {group['manager_pn'] for group in todo})
            if waiting:
                _pause(db, run_id, 'failed')
            else:
                _finish(db, run_id, '', user_id)
    return get(db, run_id)


def progress_text(run: dict) -> str:
    """What the page shows while a run goes on (counts only)."""
    from .return_overview import number
    made = run['counts']['sent_confirmed'] + run['counts']['draft_created']
    verb = 'gesendet' if run['mode'] == 'send' else 'als Entwurf angelegt'
    return f"Unterlagen werden versendet: {number(made)} {'Mail' if made == 1 else 'Mails'} bisher {verb}."


def pause_text(run: dict) -> str:
    """Why the run is held, for the page."""
    if run['pause_code'] == 'failed':
        from .return_overview import number
        failed = run['counts']['failed']
        return (f"{number(failed)} nicht gesendet. «Erneut versuchen» erstellt ihre Unterlagen neu und versucht es "
                f"nochmals. Wenn du den Versand beendest, gehen sie beim nächsten Versand mit.")
    return PAUSE_CODES.get(run['pause_code'], '')


def result_lines(run: dict) -> list[str]:
    """Result of a run in plain language (counts and fixed reasons only)."""
    from .return_overview import number

    def unit(value, one, many):
        return f'{number(value)} {one if value == 1 else many}'

    lines = []
    counts, documents = run['counts'], run['documents']
    if counts.get('sent_confirmed'):
        lines.append(f"{unit(counts['sent_confirmed'], 'Mail', 'Mails')} gesendet "
                     f"({unit(documents['sent_confirmed'], 'Unterlage', 'Unterlagen')}).")
    if counts.get('draft_created'):
        lines.append(f"{unit(counts['draft_created'], 'Entwurf', 'Entwürfe')} in Outlook angelegt "
                     f"({unit(documents['draft_created'], 'Unterlage', 'Unterlagen')}).")
    for code, value in sorted(run['held'].items(), key=lambda item: list(HELD).index(item[0])
                              if item[0] in HELD else len(HELD)):
        lines.append(f"{unit(value, 'Unterlage', 'Unterlagen')} angehalten: {HELD.get(code, code)}.")
    for code, value in sorted(run['errors'].items()):
        lines.append(f'{number(value)} nicht gesendet: {ERROR_CODES.get(code, ERROR_CODES["technical_error"])}.')
    if counts.get('processing'):
        lines.append(f"{number(counts['processing'])} mit unklarem Ausgang; bitte in Outlook nachsehen.")
    if run['stop_code']:
        lines.append(STOP_CODES.get(run['stop_code'], ''))
    return [line for line in lines if line] or ['Es wurde nichts versendet.']


# --- Corrections by HR --------------------------------------------------------------------------


def unclear(db, cycle_id=None) -> list[dict]:
    """Mails with an unclear outcome, oldest first, with the manager's name.

    Mails of runs in work or interrupted (``id``: the run entry), and regular mails
    of the earlier dispatch page interrupted or failed (``id`` None): that page asked
    to look in Outlook before any retry, so a failure there is not known to be safe.
    """
    if not available(db):
        return []
    name = """COALESCE(NULLIF(TRIM(COALESCE(e.first_name,'')||' '||COALESCE(e.last_name,'')),''),
        'Führungskraft ohne Namen') AS manager_name"""
    rows = [dict(row) for row in db.execute(f'''SELECT i.id,i.package_id,i.manager_pn,i.documents,i.created_at,r.mode,
            r.cycle_id,{name}
        FROM hr_dispatch_run_items i JOIN hr_dispatch_runs r ON r.id=i.run_id
        JOIN word_mail_deliveries d ON d.package_id=i.package_id
        LEFT JOIN employees e ON e.pn=i.manager_pn
        WHERE i.status='processing' AND d.status='processing' AND (? IS NULL OR r.cycle_id=?)
        ORDER BY i.id''', (cycle_id, cycle_id))]
    rows += [dict(row) for row in db.execute(f'''SELECT NULL AS id,p.id AS package_id,p.manager_pn,
            json_array_length(p.manifest_json,'$.documents') AS documents,d.updated_at AS created_at,'' AS mode,
            p.cycle_id,{name}
        FROM word_dispatch_packages p JOIN word_mail_deliveries d ON d.package_id=p.id
        LEFT JOIN employees e ON e.pn=p.manager_pn
        WHERE d.status IN ('processing','failed') AND {REGULAR} {_not_in_run(db)} AND (? IS NULL OR p.cycle_id=?)
        ORDER BY p.id''', (cycle_id, cycle_id))]
    return rows


def _resolve_page_packages(db, package_ids, outcome: str, user_id, stamp) -> int:
    """Mails of the earlier page HR looked up in Outlook: sent, or not sent (the parts are ready again)."""
    ids = sorted({int(value) for value in package_ids})
    if not ids:
        return 0
    status, code = ('sent_confirmed', 'confirmed_by_hr') if outcome == 'sent' else ('cancelled', 'released_by_hr')
    changed = 0
    for row in db.execute(f'''SELECT p.id FROM word_dispatch_packages p JOIN word_mail_deliveries d ON d.package_id=p.id
            WHERE d.status IN ('processing','failed') AND {REGULAR} {_not_in_run(db)}
            AND p.id IN (SELECT value FROM json_each(?))''', (json.dumps(ids),)).fetchall():
        updated = db.execute('''UPDATE word_mail_deliveries SET status=?,encryption_flag_verified=?,error_message=?,
            updated_at=? WHERE package_id=? AND status IN ('processing','failed')''',
                             (status, int(status == 'sent_confirmed'), ERROR_CODES[code], stamp, row['id'])).rowcount
        if updated:
            changed += 1
            decisions._audit(db, user_id, 'dispatch_run_resolved', 'word_dispatch_packages', row['id'],
                             {'status': status, 'error_code': code}, stamp)
    return changed


def resolve_unclear(db, item_ids, outcome: str, *, user_id=None, package_ids=()) -> int:
    """HR says what happened to interrupted mails: ``sent`` or ``not_sent``. Raises ValueError.

    ``sent``: the mail is there as the run intended (sent, or a draft for a run of
    drafts). ``not_sent``: the mail counts as not handed over; its parts are ready
    again (and an active run tries the manager again). ``item_ids``: entries of
    runs; ``package_ids``: mails of the earlier page (``unclear`` with ``id`` None),
    which count as sent or as cancelled.
    """
    if outcome not in ('sent', 'not_sent'):
        raise ValueError('Bitte «Wurde gesendet» oder «Wurde nicht gesendet» wählen.')
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    ids = sorted({int(value) for value in item_ids})
    if not ids and not package_ids:
        raise ValueError('Bitte mindestens eine Mail auswählen.')
    with outlook_lock(db):
        stamp = _stamp()
        changed = 0
        with db:
            for row in db.execute('''SELECT i.id,i.package_id,r.mode FROM hr_dispatch_run_items i
                    JOIN hr_dispatch_runs r ON r.id=i.run_id
                    WHERE i.status='processing' AND i.id IN (SELECT value FROM json_each(?))''',
                                  (json.dumps(ids),)).fetchall():
                there = 'draft_created' if row['mode'] == 'draft' else 'sent_confirmed'
                if outcome == 'sent':
                    status, delivered, code = there, there, 'confirmed_by_hr'
                else:
                    status, delivered, code = 'failed', 'cancelled', 'released_by_hr'
                updated = db.execute('''UPDATE word_mail_deliveries SET status=?,encryption_flag_verified=?,
                    error_message=?,updated_at=? WHERE package_id=? AND status='processing' ''',
                                     (delivered, int(delivered == 'sent_confirmed'), ERROR_CODES[code], stamp,
                                      row['package_id'])).rowcount
                if not updated:
                    continue
                changed += db.execute('''UPDATE hr_dispatch_run_items SET status=?,error_code=?,resolved_by=?,updated_at=?
                    WHERE id=? AND status='processing' ''', (status, code, user_id, stamp, row['id'])).rowcount
                decisions._audit(db, user_id, 'dispatch_run_resolved', 'word_dispatch_packages', row['package_id'],
                                 {'status': delivered, 'error_code': code}, stamp)
            changed += _resolve_page_packages(db, package_ids, outcome, user_id, stamp)
    if not changed:
        raise ValueError('Diese Mails sind nicht mehr offen. Bitte die Seite neu laden.')
    return changed


def drafts(db, cycle_id) -> list[dict]:
    """Drafts of regular packages of ``cycle_id`` in Outlook nobody confirmed yet, from a run or the earlier page."""
    if not available(db):
        return []
    return [dict(row) for row in db.execute(f'''SELECT p.id AS package_id,p.manager_pn,
            COALESCE(i.documents,json_array_length(p.manifest_json,'$.documents')) AS documents,
            COALESCE(NULLIF(TRIM(COALESCE(e.first_name,'')||' '||COALESCE(e.last_name,'')),''),'Führungskraft ohne Namen')
                AS manager_name
        FROM word_dispatch_packages p JOIN word_mail_deliveries d ON d.package_id=p.id
        LEFT JOIN hr_dispatch_run_items i ON i.package_id=p.id LEFT JOIN employees e ON e.pn=p.manager_pn
        WHERE p.cycle_id=? AND d.status='draft_created' AND (i.id IS NOT NULL OR ({REGULAR}))
        ORDER BY manager_name,p.manager_pn,p.id''', (cycle_id,))]


def settle_drafts(db, cycle_id, package_ids, outcome: str, *, user_id=None) -> int:
    """All drafts shown at once: ``sent`` (HR sent them in Outlook) or ``discarded``. Raises ValueError.

    Only the drafts HR saw (``package_ids``) and that are still drafts change.
    Discarded drafts free their parts for the next run.
    """
    if outcome not in ('sent', 'discarded'):
        raise ValueError('Bitte «Alle Entwürfe sind versendet» oder «Entwürfe verworfen» wählen.')
    shown = {int(value) for value in package_ids}
    ids = sorted(row['package_id'] for row in drafts(db, cycle_id) if row['package_id'] in shown)
    if not ids:
        raise ValueError('Es gibt keine offenen Entwürfe mehr. Bitte die Seite neu laden.')
    status = 'sent_confirmed' if outcome == 'sent' else 'cancelled'
    with outlook_lock(db):
        stamp = _stamp()
        with db:
            changed = db.execute(f'''UPDATE word_mail_deliveries SET status=?,updated_at=?,
                    error_message=CASE WHEN ?='cancelled' THEN 'Von HR als verworfen vermerkt.' ELSE error_message END
                WHERE status='draft_created' AND package_id IN ({','.join('?' for _ in ids)})''',
                                 (status, stamp, status, *ids)).rowcount
            decisions._audit(db, user_id, 'dispatch_run_drafts', 'cycle', cycle_id,
                             {'status': status, 'drafts': changed}, stamp)
    return changed


def date_label(value: str) -> str:
    try:
        return date.fromisoformat(value).strftime('%d.%m.%Y')
    except (TypeError, ValueError):
        return value or ''
