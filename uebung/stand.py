"""Stand der acht Aufgaben, aus dem Übungsbestand berechnet (für die Moderation).

Jede Aufgabe ist «erreicht» oder «offen». Gezählt wird nur, was in der Übung geschah:
Mails des vorbereiteten Bestands (Phase «bestand») zählen nicht.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json

from . import bestand


@dataclass
class Task:
    number: int
    title: str
    reached: bool
    criterion: str
    details: list = field(default_factory=list)
    answer: list = field(default_factory=list)   # nur Aufgabe 6: die richtige Antwort


def _practice_entries(outlook) -> set[str]:
    return {record['entry_id'] for record in outlook.sent() if record['phase'] == 'uebung'}


def _linked(db, table: str, entries: set[str]) -> list[dict]:
    if not entries:
        return []
    marks = ','.join('?' for _ in entries)
    return [dict(row) for row in db.execute(
        f'SELECT * FROM {table} WHERE outlook_entry_id IN ({marks}) ORDER BY id', tuple(entries))]


def _shown(db, template_paths) -> dict:
    from webapp.services import today
    state = today.overview(db, template_paths=template_paths)
    return {line['key']: line['count'] for block in state['blocks'] for line in block['lines']}


def _name(db, pn: str) -> str:
    row = db.execute('SELECT first_name,last_name FROM employees WHERE pn=?', (pn,)).fetchone()
    return f'{row[0]} {row[1]}' if row else pn


def _part(db, pn: str, kind: str, cycle_id: int):
    return db.execute('''SELECT * FROM hr_resolved_obligations WHERE employee_pn=? AND document_kind=?
        AND cycle_id=? AND active=1 ORDER BY id DESC LIMIT 1''', (pn, kind, cycle_id)).fetchone()


STATUS = {'open': 'offen', 'received': 'eingegangen', 'review': 'eingegangen, Prüfung offen',
          'scan_pending': 'eingegangen, Scan erforderlich', 'complete': 'eingegangen und abgeschlossen',
          'waived': 'entfällt', 'rejected': 'zu entscheiden'}


def tasks(db, outlook, facts: dict, template_paths: dict) -> list[Task]:
    from webapp.formatting import datum
    from webapp.services import cycle_additions, part_delivery, reminder_batches
    cycle_id = facts['cycle_id']
    entries = _practice_entries(outlook)
    shown = _shown(db, template_paths)
    result = []

    # 1. Neue Personaldaten
    batch = db.execute('SELECT * FROM hr_sap_batches WHERE original_filename=? ORDER BY id DESC LIMIT 1',
                       (bestand.NEW_SAP_FILE,)).fetchone()
    taken = bool(batch) and (json.loads(batch['summary_json']).get('auto') or {}).get('outcome') == 'applied'
    open_decisions = shown.get('sap_decisions', 0) + shown.get('sap_waiting', 0)
    additions = cycle_additions.count(db, cycle_id)
    # Nina Neu kommt mit der Datei und wird von der App in den Durchlauf aufgenommen.
    nina = bool(_part(db, bestand.NINA.pn, 'outlook', cycle_id) or _part(db, bestand.NINA.pn, 'review', cycle_id))
    by_app = {item['person_number'] for item in cycle_additions.by_app(db, cycle_id)}
    result.append(Task(1, 'Neue Personaldaten', taken and not open_decisions and not additions and nina,
                       'Die Datei ist übernommen, im Stammdaten-Abgleich ist nichts mehr zu entscheiden, und Nina Neu '
                       'ist im Durchlauf (die App nimmt sie beim Hochladen von selbst auf).',
                       [f'Datei übernommen: {"ja" if taken else "nein"}',
                        f'Offene Entscheide im Stammdaten-Abgleich: {open_decisions}',
                        f'Nina Neu im Durchlauf: {"ja" if nina else "nein"}'
                        + (' (von der App aufgenommen)' if bestand.NINA.pn in by_app else ''),
                        f'Neue Personen für den Durchlauf, noch nicht entschieden: {additions}']))

    # 2. Unterlagen versenden
    deliveries = _linked(db, 'word_mail_deliveries', entries)
    regular = [row for row in deliveries if db.execute(
        "SELECT json_extract(manifest_json,'$.dispatch_run_id') FROM word_dispatch_packages WHERE id=?",
        (row['package_id'],)).fetchone()[0]]
    from webapp.services import dispatch_runs
    ready = dispatch_runs.plan(db, cycle_id)['documents']
    result.append(Task(2, 'Unterlagen versenden', bool(regular),
                       'Im Übungs-Postausgang liegt mindestens ein Nachversand.',
                       [f'Mails aus «Versand» im Übungs-Postausgang: {len(regular)}',
                        f'Jetzt noch bereit zum Versand: {ready}',
                        'Richtige Antwort: Ben Graf erhält nichts, weil seine Mailadresse fehlt.']))

    # 3. Posteingang
    waiting = [mail for mail in outlook.inbox_mails() if mail['ordner'] == 'Posteingang']
    # «Nachfordern» ist Aufgabe 4; zu entscheiden bleiben die übrigen Ausnahmen.
    requests_open = shown.get('request_new', 0) + shown.get('request_unclear', 0)
    exceptions = shown.get('exceptions', 0) - requests_open + shown.get('unevaluated', 0) + shown.get('pdf', 0)
    result.append(Task(3, 'Posteingang', not waiting and not exceptions,
                       'Das Postfach ist eingelesen, und es gibt keinen Eingang mehr zu entscheiden '
                       '(der nachzufordernde Rückblick zählt zu Aufgabe 4).',
                       [f'Mails noch im Übungs-Posteingang: {len(waiting)}',
                        f'Eingänge zu entscheiden: {exceptions}']))

    # 4. Unvollständiger Rückblick
    requests = _linked(db, 'hr_return_request_messages', entries)
    result.append(Task(4, 'Unvollständiger Rückblick', bool(requests),
                       'Die Nachforderung liegt im Übungs-Postausgang.',
                       [f'Nachforderung an {_name(db, row["manager_pn"])}' for row in requests]
                       or ['Noch keine Nachforderung im Übungs-Postausgang.']))

    # 5. Frist abgelaufen
    reminders = _linked(db, 'hr_reminder_messages', entries)
    remaining = reminder_batches.plan(db, cycle_id)['messages'] if reminder_batches.available(db) else 0
    result.append(Task(5, 'Frist abgelaufen', bool(reminders) and not remaining,
                       'Erinnerungen liegen im Übungs-Postausgang, und es ist niemand mehr zu erinnern.',
                       [f'Erinnerung an {_name(db, row["manager_pn"])}' for row in reminders]
                       + [f'Noch zu erinnern: {remaining} Führungskräfte']))

    # 6. Auskunft am Telefon (mündlich): die richtige Antwort.
    mira = bestand.MIRA
    review, outlook_part = _part(db, mira.pn, 'review', cycle_id), _part(db, mira.pn, 'outlook', cycle_id)
    answer = []
    if review:
        received = db.execute('''SELECT d.received_at FROM official_documents d WHERE d.employee_pn=?
            AND d.document_kind='review' ORDER BY d.id DESC LIMIT 1''', (mira.pn,)).fetchone()
        text = f'Rückblick: {STATUS.get(review["status"], review["status"])}'
        if received:
            text += f' (eingegangen am {datum(received[0])})'
        answer.append(text)
    if outlook_part:
        answer.append(f'Ausblick: {STATUS.get(outlook_part["status"], outlook_part["status"])}, '
                      f'zuständig {_name(db, outlook_part["manager_pn"])}')
    result.append(Task(6, 'Auskunft am Telefon', False, 'Mündliche Antwort; die Moderation vergleicht mit '
                       'der richtigen Antwort.', [], answer))

    # 7. Neue Führungskraft
    jonas = _part(db, bestand.JONAS.pn, 'outlook', cycle_id)
    moved = bool(jonas) and jonas['manager_pn'] == bestand.NORA.pn
    sent = False
    if jonas:
        outputs = part_delivery.outputs(db, case_ids=[jonas['case_id']]).get((jonas['case_id'], 'outlook'), [])
        nora_ids = [output.get('package_id') for output in outputs if output['manager_pn'] == bestand.NORA.pn
                    and output['status'] in (part_delivery.SENT, 'draft_created')]
        corrections = [output.get('correction_id') for output in outputs if output['manager_pn'] == bestand.NORA.pn
                       and output.get('correction_id') and output['status'] not in ('cancelled', 'prepared')]
        sent = bool(nora_ids or corrections)
    result.append(Task(7, 'Neue Führungskraft', moved and sent,
                       'Der Ausblick von Jonas Weber liegt bei Nora Frei, und seine Unterlagen sind an sie '
                       'im Übungs-Postausgang.',
                       [f'Ausblick zuständig: {_name(db, jonas["manager_pn"]) if jonas else "nicht gefunden"}',
                        f'Unterlagen an Nora Frei: {"ja" if sent else "nein"}']))

    # 8. Daten für SAP
    batches = db.execute('SELECT * FROM sap_export_batches WHERE cycle_id=? ORDER BY id', (cycle_id,)).fetchall()
    details = [f'SAP-Dateien erstellt: {len(batches)}',
               f'Rückblicke in den Dateien: {sum(row["row_count"] for row in batches)}']
    result.append(Task(8, 'Daten für SAP', bool(batches), 'Die SAP-Datei ist erstellt.', details))
    return result
