"""Überfällige Pflichten und sichere Outlook-Erinnerungsentwürfe."""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import date, datetime
from typing import Any

from webapp.adapters.outlook import OutlookDraftAdapter
from webapp.services.mail_dispatch import DEFAULT_SENDER, configured_sender
from webapp.migrations import available
from ..formatting import datum
from .outlook_lock import serialized_goal_delivery


def _message(candidate: dict[str, Any], sender_email: str) -> tuple[str, str]:
    term='ausstehende' if candidate.get('manual_selection') else 'überfällige'
    subject = f"Mitarbeitenden-Dialog: Erinnerung an {candidate['overdue_count']} {term} Unterlage(n)"
    name = html.escape(candidate["manager_name"])
    oldest = html.escape(datum(candidate["oldest_due_date"]))
    kinds = html.escape(candidate["document_kinds"])
    sections = candidate.get('missing_sections')
    if sections is None:
        sections = [('Diese Unterlagen fehlen noch', candidate.get('missing_details', []))]
    details = ''.join('<h3>'+html.escape(title)+'</h3><ul>'+''.join('<li>'+html.escape(value)+'</li>' for value in values)+'</ul>'
                      for title, values in sections if values)
    intro=(f"Für deine Mitarbeitenden stehen noch {candidate['overdue_count']} Unterlage(n) zum Mitarbeitenden-Dialog aus. Die Fristen sind unten je Unterlage aufgeführt." if candidate.get('manual_selection') else f"Für deine Mitarbeitenden sind noch {candidate['overdue_count']} Unterlage(n) zum Mitarbeitenden-Dialog überfällig. Die älteste Frist war am {oldest}.")
    body = f"""
    <p>Guten Tag {name}</p>
    <p>{intro} Bereits bei HR eingegangene Unterlagen werden nicht nochmals angefordert.</p>
    <p><strong>Betroffene Dokumentarten:</strong> {kinds}</p>
    {details}
    <p>Bitte sende die fehlenden PDFs mit den gemäss Formular erforderlichen Unterschriften an
    <a href="mailto:{html.escape(sender_email)}">{html.escape(sender_email)}</a>.
    Bei einer offenen Scanpflicht benötigen wir den handschriftlich unterzeichneten Scan.
    Rücksendungen müssen S/MIME-verschlüsselt erfolgen.</p>
    <p>Freundliche Grüsse<br>Human Resources</p>
    """
    return subject, "".join(line.strip() for line in body.splitlines())


def blocking_pdfs(connection):
    """Open PDF intakes that pause reminders: all but those waiting for a requested complete version.

    A return asked for again from its manager (valid request, same file)
    stays open for weeks; it must not hold back every reminder meanwhile.
    """
    from .hr_workflow import pending_pdfs
    from .return_requests import without_requested
    return without_requested(connection, pending_pdfs(connection))


def reminder_candidates(
    connection: sqlite3.Connection, *, cycle_id: int, today: date | None = None,
    sender_email: str = DEFAULT_SENDER, obligation_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    cutoff = (today or date.today()).isoformat()
    if available(connection):
        return _part_candidates(connection,cycle_id,cutoff,sender_email,obligation_ids)
    rows = connection.execute(
        """
        WITH overdue AS (
            SELECT ma.manager_person_number AS manager_pn, o.id AS obligation_id,
                   o.document_kind, o.due_date
            FROM document_obligations o
            JOIN dialog_events de ON de.id = o.dialog_event_id
            JOIN manager_assignments ma ON ma.id = de.manager_assignment_id
            WHERE de.cycle_id = ? AND o.required = 1
              AND o.status IN ('open', 'rejected', 'scan_pending') AND de.status <> 'cancelled'
              AND o.due_date <> '' AND o.due_date < ?
        ), latest AS (
            SELECT manager_pn, MAX(id) AS reminder_id
            FROM reminders WHERE cycle_id = ? GROUP BY manager_pn
        )
        SELECT od.manager_pn, COUNT(*) AS overdue_count,
               MIN(od.due_date) AS oldest_due_date,
               SUM(CASE WHEN od.document_kind = 'review' THEN 1 ELSE 0 END) AS review_count,
               SUM(CASE WHEN od.document_kind = 'outlook' THEN 1 ELSE 0 END) AS outlook_count,
               COALESCE(NULLIF(TRIM(e.first_name || ' ' || e.last_name), ''),
                        NULLIF(TRIM(p.first_name || ' ' || p.last_name), ''),
                        'PN ' || od.manager_pn) AS manager_name,
               COALESCE(NULLIF(e.email, ''), p.email, '') AS recipient_email,
               r.id AS latest_reminder_id, r.status AS latest_status,
               r.updated_at AS latest_updated_at, r.error_message
        FROM overdue od
        LEFT JOIN employees e ON e.pn = od.manager_pn
        LEFT JOIN persons p ON p.person_number = od.manager_pn
        LEFT JOIN latest l ON l.manager_pn = od.manager_pn
        LEFT JOIN reminders r ON r.id = l.reminder_id
        GROUP BY od.manager_pn
        ORDER BY manager_name, od.manager_pn
        """,
        (cycle_id, cutoff, cycle_id),
    ).fetchall()
    review_pending = bool(blocking_pdfs(connection))
    result = []
    for row in rows:
        item = dict(row)
        kinds = []
        if item["review_count"]:
            kinds.append(f"Rückblick ({item['review_count']})")
        if item["outlook_count"]:
            kinds.append(f"Ausblick ({item['outlook_count']})")
        item["document_kinds"] = ", ".join(kinds)
        item["draft_open"] = item["latest_status"] == "draft_created"
        item["ready"] = bool(item["recipient_email"] and not item["draft_open"] and not review_pending)
        item['readiness_error'] = 'Zuerst den offenen PDF-Eingang prüfen; er könnte bereits gesuchte Unterlagen enthalten.' if review_pending else ''
        details = connection.execute("""SELECT p.first_name,p.last_name,ea.person_number,ea.assignment_number,o.document_kind,o.status,o.due_date
            FROM document_obligations o JOIN dialog_events de ON de.id=o.dialog_event_id
            JOIN employment_assignments ea ON ea.id=de.employment_id JOIN persons p ON p.person_number=ea.person_number
            JOIN manager_assignments ma ON ma.id=de.manager_assignment_id
            WHERE de.cycle_id=? AND ma.manager_person_number=? AND o.required=1
              AND o.status IN ('open','rejected','scan_pending') AND de.status<>'cancelled'
              AND o.due_date<>'' AND o.due_date<? ORDER BY p.last_name,p.first_name,o.id""",(cycle_id,item['manager_pn'],cutoff)).fetchall()
        item['missing_details'] = [f"{d['first_name']} {d['last_name']} (PN {d['person_number']}, Ans. {d['assignment_number']}): "
            f"{'Rückblick' if d['document_kind']=='review' else 'Ausblick'} – "
            f"{ {'open':'noch ausstehend','rejected':'Korrektur erforderlich','scan_pending':'unterschriebener Scan ausstehend'}[d['status']] }, Frist {datum(d['due_date'])}" for d in details]
        item["subject"], item["body_html"] = _message(item, sender_email)
        item["obligation_ids"] = [
            value["id"] for value in connection.execute(
                """
                SELECT o.id FROM document_obligations o
                JOIN dialog_events de ON de.id = o.dialog_event_id
                JOIN manager_assignments ma ON ma.id = de.manager_assignment_id
                WHERE de.cycle_id = ? AND ma.manager_person_number = ?
                  AND o.required = 1 AND o.status IN ('open', 'rejected', 'scan_pending') AND de.status <> 'cancelled'
                  AND o.due_date <> '' AND o.due_date < ?
                ORDER BY o.id
                """,
                (cycle_id, item["manager_pn"], cutoff),
            ).fetchall()
        ]
        result.append(item)
    return result


@serialized_goal_delivery
def create_reminder_drafts(connection, **kwargs):
    return _create_reminder_drafts(connection, **kwargs)


def _create_reminder_drafts(
    connection: sqlite3.Connection, *, cycle_id: int, manager_pns: list[str],
    sender_email: str = DEFAULT_SENDER, adapter: OutlookDraftAdapter | None = None,
    created_at: datetime | None = None, today: date | None = None,
    obligation_ids: list[int] | None = None, expected_candidates=None, action_preview_id=None,
) -> dict[str, Any]:
    sender_email = configured_sender(sender_email)
    if blocking_pdfs(connection):
        raise ValueError('Erinnerungen pausiert: Bitte zuerst alle offenen PDF-Eingänge prüfen oder zurückstellen. So werden eingereichte Unterlagen nicht nochmals angefordert.')
    selected = {value.strip() for value in manager_pns if value.strip()}
    if not selected:
        raise ValueError("Bitte wähle mindestens eine überfällige Führungskraft aus.")
    available = {
        item["manager_pn"]: item for item in reminder_candidates(
            connection, cycle_id=cycle_id, today=today, sender_email=sender_email, obligation_ids=obligation_ids
        ) if item["manager_pn"] in selected
    }
    if expected_candidates is not None:
        if json.dumps(available, sort_keys=True) != json.dumps(expected_candidates, sort_keys=True):
            raise ValueError('Die Erinnerungsvorschau ist nicht mehr aktuell. Bitte erneut prüfen.')
    if selected.difference(available):
        raise ValueError("Mindestens eine Auswahl ist nicht mehr überfällig oder gültig.")
    if any(item["draft_open"] for item in available.values()):
        raise ValueError("Für mindestens eine Auswahl besteht bereits ein offener Entwurf.")
    if any(not item['ready'] and item.get('readiness_error') for item in available.values()):
        raise ValueError(next(item['readiness_error'] for item in available.values() if item.get('readiness_error')))

    outlook = adapter or OutlookDraftAdapter()
    timestamp = (created_at or datetime.now().astimezone()).isoformat(timespec="seconds")
    results = {"created": 0, "failed": 0, "errors": []}
    for manager_pn in sorted(selected):
        current={r['manager_pn']:r for r in reminder_candidates(connection,cycle_id=cycle_id,today=today,sender_email=sender_email,obligation_ids=obligation_ids)}
        item=current.get(manager_pn)
        if not item or json.dumps(item,sort_keys=True)!=json.dumps(available[manager_pn],sort_keys=True) or (not item['ready'] and item.get('readiness_error')):
            raise ValueError('Zuständigkeit, Frist oder Rücklaufstand geändert. Erinnerungsauswahl erneut prüfen.')
        cursor = connection.execute(
            """
            INSERT INTO reminders (
                cycle_id, manager_pn, sender_email, recipient_email, subject,
                body_html, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'prepared', ?, ?)
            """,
            (
                cycle_id, manager_pn, sender_email, item["recipient_email"] or "",
                item["subject"], item["body_html"], timestamp, timestamp,
            ),
        )
        reminder_id = cursor.lastrowid
        if action_preview_id:
            connection.execute('INSERT INTO hr_part_action_reminders VALUES (?,?)',(action_preview_id,reminder_id))
        for obligation_id in item["obligation_ids"]:
            due_date = connection.execute(
                "SELECT due_date FROM document_obligations WHERE id = ?", (obligation_id,)
            ).fetchone()["due_date"]
            connection.execute(
                "INSERT INTO reminder_obligations VALUES (?, ?, ?)",
                (reminder_id, obligation_id, due_date),
            )
        error = "" if item["recipient_email"] else "Geschäftliche E-Mail-Adresse fehlt."
        # Persist the reservation before COM; a crash must not enable a blind retry.
        connection.commit()
        if not error:
            try:
                draft = outlook.create_encrypted_draft(
                    sender_email=sender_email,
                    recipient_email=item["recipient_email"],
                    subject=item["subject"], body_html=item["body_html"], attachments=[],
                )
                if not draft.encryption_flag_verified:
                    error = "Unsicherer Adapterzustand: Verschlüsselungsmarkierung nicht bestätigt."
            except Exception as exc:
                error = str(exc)
        if error:
            connection.execute(
                "UPDATE reminders SET status = 'failed', error_message = ?, updated_at = ? WHERE id = ?",
                (error, timestamp, reminder_id),
            )
            results["failed"] += 1
            results["errors"].append(f"{item['manager_name']}: {error}")
        else:
            connection.execute(
                """
                UPDATE reminders SET status = 'draft_created', encryption_flag_verified = 1,
                    outlook_entry_id = ?, updated_at = ? WHERE id = ?
                """,
                (draft.entry_id, timestamp, reminder_id),
            )
            results["created"] += 1
        connection.commit()
    connection.commit()
    return results


def _part_candidates(connection,cycle_id,cutoff,sender_email,obligation_ids=None):
    import json
    selection=' AND o.id IN (SELECT value FROM json_each(?))' if obligation_ids is not None else ''
    pending_items=blocking_pdfs(connection)
    pending=bool(pending_items) or bool(connection.execute('''SELECT 1 FROM inbound_mail_attachments a
        WHERE a.file_kind='md_pdf' AND a.status IN ('stored','review_required','failed') AND a.official_document_id IS NULL
        AND NOT EXISTS(SELECT 1 FROM word_pdf_imports w WHERE w.sha256=a.sha256)
        AND NOT EXISTS(SELECT 1 FROM hr_goal_sources s WHERE s.sha256=a.sha256)''').fetchone())
    rows=connection.execute('''SELECT o.*,COALESCE(e.first_name||' '||e.last_name,'PN '||o.manager_pn) AS manager_name,
        COALESCE(e.email,'') AS recipient_email FROM hr_resolved_obligations o
        LEFT JOIN employees e ON e.pn=o.manager_pn WHERE o.cycle_id=? AND o.required=1 AND o.active=1
        AND o.document_kind IN ('review','outlook') AND o.status IN ('open','rejected','scan_pending')
        AND o.event_status<>'cancelled' '''+("AND o.due_date<>'' AND o.due_date<?" if obligation_ids is None else '')+selection+' ORDER BY o.last_name,o.first_name,o.id',([cycle_id,cutoff] if obligation_ids is None else [cycle_id,json.dumps(obligation_ids)])).fetchall()
    groups={}
    for row in rows:groups.setdefault(row['manager_pn'],[]).append(dict(row))
    result=[]
    for manager,parts in groups.items():
        from .word_returns import decorate
        for part in parts:
            decorate(connection, part)
        latest=connection.execute('SELECT * FROM reminders WHERE cycle_id=? AND manager_pn=? ORDER BY id DESC LIMIT 1',(cycle_id,manager)).fetchone()
        ids=[p['id'] for p in parts]
        open_rows=connection.execute('''SELECT DISTINCT r.id FROM reminders r JOIN reminder_obligations ro ON ro.reminder_id=r.id
            WHERE ro.obligation_id IN ('''+','.join('?' for _ in ids)+''') AND r.status IN ('prepared','draft_created','failed')
            AND NOT EXISTS(SELECT 1 FROM hr_reminder_resolutions rr WHERE rr.reminder_id=r.id)''',ids).fetchall()
        item={'manual_selection':obligation_ids is not None,'manager_pn':manager,'manager_name':parts[0]['manager_name'],'recipient_email':parts[0]['recipient_email'],
              'overdue_count':len(parts),'review_count':sum(p['document_kind']=='review' for p in parts),
              'outlook_count':sum(p['document_kind']=='outlook' for p in parts),'oldest_due_date':min(p['due_date'] for p in parts),
              'latest_reminder_id':latest['id'] if latest else None,'latest_status':latest['status'] if latest else None,
              'latest_updated_at':latest['updated_at'] if latest else None,'error_message':latest['error_message'] if latest else '',
              'draft_open':bool(open_rows),'obligation_ids':sorted(ids),'open_reminder_ids':[r['id'] for r in open_rows],
              'basis':[(p['id'],p['manager_pn'],p['recipient_email'],p['due_date'],p['status'],p['responsibility_revision']) for p in parts]}
        item['document_kinds']=', '.join(f'{label} ({item[key]})' for key,label in [('review_count','Rückblick'),('outlook_count','Ausblick')] if item[key])
        review_details, outlook_details, scan_details = [], [], []
        for part in parts:
            detail = f"{part['first_name']} {part['last_name']} · {part['form_org_unit']} · Frist {datum(part['due_date'])}"
            if part['status'] == 'scan_pending':
                scan_details.append(detail + ' – PDF bereits eingegangen; bitte nur den vollständigen unterschriebenen Scan nachreichen.')
            elif part.get('word_only'):
                filenames = ', '.join(w['original_filename'] for w in part['word_returns'])
                review_details.append(detail + f' – Word-Datei bereits eingegangen ({filenames}). Bitte den Rückblick als PDF nachreichen.')
            else:
                (review_details if part['document_kind']=='review' else outlook_details).append(detail + ' – PDF ausstehend' + ('; Korrektur erforderlich.' if part['status']=='rejected' else '.'))
        item['missing_sections'] = [('Diese Rückblicke fehlen noch', review_details), ('Diese Ausblicke fehlen noch', outlook_details), ('Hier fehlt nur der unterschriebene Scan', scan_details)]
        item['missing_details'] = review_details + outlook_details + scan_details
        group_pending=pending
        if obligation_ids is not None:
            relevant={(str(p['employee_pn']),p['document_kind']) for p in parts}
            group_pending=False
            for incoming in pending_items:
                data=json.loads(incoming['reviewed_json'] or incoming['parsed_json'] or '{}').get('data',{})
                if data.get('document_kind')=='feedback':continue
                if any(str(data.get('pn',''))==pn and data.get('document_kind',kind)==kind for pn,kind in relevant):group_pending=True
            from .return_identity import filename_pn
            for incoming in connection.execute('''SELECT a.original_filename FROM inbound_mail_attachments a
                WHERE a.file_kind='md_pdf' AND a.status IN ('stored','review_required','failed') AND a.official_document_id IS NULL
                AND NOT EXISTS(SELECT 1 FROM word_pdf_imports w WHERE w.sha256=a.sha256)
                AND NOT EXISTS(SELECT 1 FROM hr_goal_sources s WHERE s.sha256=a.sha256)'''):
                if filename_pn(incoming['original_filename']) in {pn for pn,_ in relevant}:group_pending=True
        item['readiness_error']=('Zuerst den offenen PDF-Eingang prüfen; er könnte bereits gesuchte Unterlagen enthalten.' if group_pending else
            'Für betroffene Gesprächsteile besteht ein offener Erinnerungsentwurf. Tatsächlichen Outlook-Stand zuerst klären.' if open_rows else '')
        item['ready']=bool(item['recipient_email'] and not item['readiness_error'])
        item['subject'],item['body_html']=_message(item,sender_email)
        result.append(item)
    return sorted(result,key=lambda r:(r['manager_name'],r['manager_pn']))


@serialized_goal_delivery
def resolve_reminder(connection,reminder_id,*,outcome,reason,checked,user_id=None):
    if not checked or outcome not in ('cancelled','sent_confirmed'):
        raise ValueError('Bitte tatsächlichen Outlook-Stand ausdrücklich prüfen und bestätigen.')
    row=connection.execute('SELECT * FROM reminders WHERE id=?',(reminder_id,)).fetchone()
    if not row or row['status'] not in ('prepared','draft_created','failed'):
        raise ValueError('Kein offener Erinnerungsvorgang vorhanden.')
    if outcome=='sent_confirmed' and not row['encryption_flag_verified']:
        raise ValueError('Eine bestätigte S/MIME-Verschlüsselung fehlt. Den unklaren Entwurf in Outlook prüfen und gegebenenfalls verwerfen.')
    from .part_responsibilities import stamp
    with connection:
        if connection.execute('SELECT 1 FROM hr_reminder_resolutions WHERE reminder_id=?',(reminder_id,)).fetchone():
            raise ValueError('Dieser Erinnerungsvorgang wurde bereits geklärt.')
        connection.execute('INSERT INTO hr_reminder_resolutions VALUES (?,?,?,?,?)',(reminder_id,outcome,reason.strip(),user_id,stamp()))
        if outcome=='sent_confirmed':connection.execute("UPDATE reminders SET status='sent_confirmed',updated_at=? WHERE id=?",(stamp(),reminder_id))


def confirm_reminder_sent(
    connection: sqlite3.Connection, *, reminder_id: int,
    confirmed_at: datetime | None = None,
) -> sqlite3.Row:
    reminder = connection.execute(
        "SELECT * FROM reminders WHERE id = ?", (reminder_id,)
    ).fetchone()
    if not reminder:
        raise LookupError("Erinnerung nicht gefunden.")
    if reminder["status"] != "draft_created" or not reminder["encryption_flag_verified"]:
        raise ValueError("Nur ein geprüfter Outlook-Entwurf kann als versendet bestätigt werden.")
    timestamp = (confirmed_at or datetime.now().astimezone()).isoformat(timespec="seconds")
    connection.execute(
        "UPDATE reminders SET status = 'sent_confirmed', updated_at = ? WHERE id = ?",
        (timestamp, reminder_id),
    )
    connection.commit()
    return connection.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
