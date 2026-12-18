"""Erzeugt den SAP-Massenupload aus eindeutig zugeordneten Rückblicken."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from copy import copy
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

from openpyxl import load_workbook

from .form_data import bounded_review_period


HEADERS = [
    "PersNr",
    "Beurteilungsart",
    "Beginndatum IT9075",
    "Endedatum IT9075",
    "Ans.",
    "Datum MAB",
    "Beurteilungszeitraum von",
    "Beurteilungszeitraum bis",
    "Gesamtbeurteilung",
    "Zielerreichung",
    "Fachliche Kompetenz",
    "Sozialkompetenz (Verhalten)",
    "Führungskompetenz",
    "Nächster Termin",
]


@dataclass(frozen=True)
class SapUploadRow:
    personal_number: int
    assessment_type: int
    it9075_start: date
    it9075_end: date
    employment_assignment: int
    dialog_date: date
    assessment_period_start: date
    assessment_period_end: date
    overall_rating: str
    dialog_event_id: int = 0
    case_id: str = ""
    source_document_id: int | None = None
    source_version: str = ""
    evidence_json: str = "{}"
    correction_of: int | None = None

    def as_excel_row(self) -> list[Any]:
        return [
            self.personal_number,
            self.assessment_type,
            self.it9075_start,
            self.it9075_end,
            self.employment_assignment,
            self.dialog_date,
            self.assessment_period_start,
            self.assessment_period_end,
            self.overall_rating,
            None,
            None,
            None,
            None,
            None,
        ]


def _required_integer(value: Any, label: str, pn: str) -> int:
    text = str(value or "").strip()
    if not text or not text.isdigit():
        raise ValueError(f"PN {pn}: {label} fehlt oder ist nicht numerisch.")
    return int(text)



def _rating_code(value: Any, pn: str) -> str:
    match = re.match(r"^\s*([A-E])\b", str(value or ""), flags=re.IGNORECASE)
    if not match:
        raise ValueError(f"PN {pn}: Gesamtbeurteilung A bis E fehlt.")
    return match.group(1).upper()


def _date(value):
    try:
        text = str(value or '')
        if 'T' in text or ' ' in text:
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo:
                return parsed.astimezone(ZoneInfo('Europe/Zurich')).date()
            return parsed.date()
        return date.fromisoformat(text)
    except (ValueError, TypeError):
        return None


def _object(value):
    result = json.loads(value or '{}')
    if not isinstance(result, dict):
        raise ValueError('Gespeicherter MD-Datensatz ist ungültig.')
    return result


def inspect_sap_upload(connection, cycle_id, *, today=None):
    """One decision per case. Preview, counts and writer share these decisions."""
    today = today or datetime.now(ZoneInfo('Europe/Zurich')).date()
    cycle = connection.execute('SELECT * FROM cycles WHERE id=?', (cycle_id,)).fetchone()
    if not cycle:
        raise LookupError('Jahresprozess nicht gefunden.')
    cases = connection.execute("""
        SELECT c.*, e.first_name, e.last_name,
               d.id AS event_db_id, d.status AS event_status, d.sap_leading, d.event_type,
               d.review_year AS event_year, d.employment_id,
               a.assignment_number AS selected_assignment,
               a.entry_date AS selected_entry, a.exit_date AS selected_exit,
               e.entry_date AS employee_entry, e.exit_date AS employee_exit
        FROM dialog_cases c JOIN employees e ON e.pn=c.employee_pn
        LEFT JOIN dialog_events d ON d.legacy_case_id=c.case_id
        LEFT JOIN employment_assignments a ON a.id=d.employment_id
        WHERE c.cycle_id=? ORDER BY e.last_name,e.first_name,c.case_id
    """, (cycle_id,)).fetchall()
    decisions = []
    for case in cases:
        item = dict(case)
        item.update(state='excluded', reason='', export_row=None, batch_id=None,
                    exported_rating='', exported_version='', evidence={}, correction=False)
        decisions.append(item)
        try:
            payload = _object(case['data_json'])
            review = payload.get('review') or {}
            if not isinstance(review, dict):
                raise ValueError('Gespeicherter Rückblick ist ungültig.')
            if not case['active'] or case['event_status'] == 'cancelled':
                item['reason'] = 'Auftrag nicht mehr vorgesehen; Nachweise bleiben erhalten.'
                continue
            if review.get('conducted') == 'nein' or case['status'] == 'kein_md':
                item['reason'] = 'Verzicht – keine SAP-Beurteilung.'
                continue
            doc = connection.execute("""SELECT * FROM official_documents
                WHERE case_id=? AND document_kind='review' AND is_current=1
                ORDER BY CASE variant WHEN 'digital' THEN 0 WHEN 'scan' THEN 1 ELSE 2 END,id DESC LIMIT 1
            """, (case['case_id'],)).fetchone()
            # Legacy completed workbook data remain usable; an open Word-only case is not a PDF return.
            legacy = not doc and case['status'] == 'vollstaendig' and bool(payload)
            if not doc and (case['official_scope'] or payload.get('scope')) == 'outlook_only':
                item['reason'] = 'Kein regulärer Rückblick vorgesehen.'
                continue
            if not doc and not legacy:
                item.update(state='waiting', reason='Eindeutiger Rückblick als PDF noch ausstehend.')
                continue
            block = _object(doc['data_block_json']) if doc else {}
            if doc and (doc['variant'] == 'administrative' or block.get('conducted') == 'nein'):
                item['reason'] = 'Verzicht – keine SAP-Beurteilung.'
                continue
            if case['event_type'] in ('probation_review', 'probation_outlook'):
                item['reason'] = 'Probezeitunterlagen sind keine reguläre SAP-Beurteilung.'
                continue
            if not case['event_db_id']:
                raise ValueError('Gesprächsereignis und Anstellung sind nicht eindeutig verknüpft.')
            if not case['sap_leading']:
                leading = connection.execute("""SELECT 1 FROM dialog_events
                    WHERE employment_id=? AND review_year=? AND sap_leading=1 AND status<>'cancelled'
                """, (case['employment_id'],case['event_year'])).fetchone()
                if leading:
                    item['reason'] = 'Ein anderer Rückblick dieser Anstellung und dieses Jahres ist massgebend.'
                    continue
                raise ValueError('Das führende SAP-Ereignis ist nicht festgelegt.')
            pn = str(case['employee_pn'])
            assignment = case['selected_assignment'] or case['employment_assignment']
            entry = case['selected_entry'] if case['selected_entry'] is not None else case['employee_entry']
            exit_date = case['selected_exit'] if case['selected_exit'] is not None else case['employee_exit']
            if not entry:
                raise ValueError('Eintrittsdatum fehlt; der SAP-Zeitraum kann nicht sicher geprüft werden.')
            year = int(case['event_year'])
            lower, upper = map(date.fromisoformat, bounded_review_period(year, entry, exit_date))
            original_start = case['period_start'] or review.get('period_start') or payload.get('period_start') or block.get('period_start', '')
            original_end = case['period_end'] or review.get('period_end') or payload.get('period_end') or block.get('period_end', '')
            import_id = block.get('word_pdf_import_id') or review.get('word_pdf_import_id')
            import_item = connection.execute('SELECT * FROM word_pdf_imports WHERE id=?',(import_id,)).fetchone() if import_id else None
            normalized = _object(import_item['reviewed_json']).get('period_normalization',{}) if import_item else {}
            # Keep the raw fault in the SAP evidence while allowing a later
            # explicit HR correction to replace the imported default.
            if original_start == normalized.get('period_start',{}).get('value'):
                original_start = normalized['period_start']['original']
            if original_end == normalized.get('period_end',{}).get('value'):
                original_end = normalized['period_end']['original']
            raw_start, raw_end = _date(original_start), _date(original_end)
            start = min(upper, max(lower, raw_start or lower))
            end = min(upper, max(lower, raw_end or upper))
            if start > end or (raw_start and raw_end and raw_start > raw_end):
                start, end = lower, upper
            rating = _rating_code(case['overall_rating_code'] or review.get('overall_rating') or block.get('rating'), pn)
            original_date = case['dialog_date'] or review.get('dialog_date') or payload.get('dialog_date') or block.get('dialog_date', '')
            origin = 'form'
            if import_id:
                if import_item:
                    filled = _object(import_item['reviewed_json']).get('filled_fields', {}).get('dialog_date', {})
                    if filled and original_date == filled.get('value'):
                        original_date = _object(import_item['parsed_json']).get('data', {}).get('dialog_date', '')
                        origin = filled.get('origin', 'current_date')
            dialog = _date(original_date)
            plausible = dialog and lower <= dialog <= today
            prior = connection.execute('SELECT * FROM sap_export_rows WHERE dialog_event_id=? ORDER BY id DESC',
                                       (case['event_db_id'],)).fetchall()
            if not plausible or origin != 'form':
                dialog = None
                previous = prior[0] if prior else None
                previous_evidence = _object(previous['evidence_json']) if previous and 'evidence_json' in previous.keys() else {}
                frozen_replacement = (previous_evidence.get('source_sha256') == (doc['sha256'] if doc else '')
                    and previous_evidence.get('original_dialog_date') == original_date
                    and previous_evidence.get('date_origin') in ('current_date','received_at','first_import'))
                if frozen_replacement:
                    dialog, origin = _date(previous['dialog_date']), previous_evidence['date_origin']
                if not dialog and year < today.year:
                    mail = connection.execute("""SELECT m.received_at FROM inbound_mail_attachments a
                        JOIN inbound_mail_messages m ON m.id=a.mail_message_id
                        WHERE a.sha256=? ORDER BY m.received_at,m.id LIMIT 1""", (doc['sha256'],)).fetchone() if doc else None
                    if mail and _date(mail['received_at']):
                        dialog, origin = _date(mail['received_at']), 'received_at'
                    elif doc and _date(doc['received_at']):
                        dialog = _date(import_item['created_at'] if import_item else doc['received_at'])
                        origin = 'first_import' if import_item else 'received_at'
                if not dialog and year < today.year and not doc:
                    raise ValueError('Datum MAB fehlt; ursprünglicher Eingang oder erster Import ist nicht belegt.')
                if not dialog:
                    # Keep an already exported replacement stable across repeated exports.
                    previous = prior[0] if prior else None
                    old_evidence = _object(previous['evidence_json']) if previous and 'evidence_json' in previous.keys() else {}
                    if old_evidence.get('original_dialog_date') == original_date and old_evidence.get('date_origin') == 'current_date':
                        dialog = _date(previous['dialog_date'])
                    else:
                        dialog = _date(block.get('dialog_date')) if origin == 'current_date' else today
                    dialog = dialog or today
                    origin = 'current_date'
                if dialog > today:
                    raise ValueError('Das belegte Ersatzdatum liegt in der Zukunft; Eingang prüfen.')
            evidence = dict(original_period_start=original_start, original_period_end=original_end,
                original_dialog_date=original_date, date_origin=origin,
                entry_date=entry, exit_date=exit_date, review_year=year,
                source_sha256=doc['sha256'] if doc else '',
                period_normalized=(str(original_start)!=start.isoformat() or str(original_end)!=end.isoformat()))
            values = dict(personal_number=_required_integer(pn,'Personalnummer',pn), assessment_type=1,
                it9075_start=start,it9075_end=end,
                employment_assignment=_required_integer(assignment,'Ans.',pn),dialog_date=dialog,
                assessment_period_start=start,assessment_period_end=end,overall_rating=rating)
            version = hashlib.sha256(json.dumps(values,default=str,sort_keys=True).encode()).hexdigest()
            row = SapUploadRow(**values,dialog_event_id=case['event_db_id'],case_id=case['case_id'],
                source_document_id=doc['id'] if doc else None,source_version=version,
                evidence_json=json.dumps(evidence,ensure_ascii=False,sort_keys=True),
                correction_of=prior[0]['id'] if prior else None)
            item['evidence'] = evidence
            same = next((old for old in prior if old['source_version']==version or (
                old['overall_rating']==rating and old['dialog_date']==dialog.isoformat()
                and old['assessment_period_start']==start.isoformat() and old['assessment_period_end']==end.isoformat()
                and int(old['employee_pn'])==values['personal_number']
                and int(old['employment_assignment'])==values['employment_assignment'])), None)
            if prior:
                item.update(batch_id=prior[0]['batch_id'],exported_rating=prior[0]['overall_rating'],exported_version=prior[0]['source_version'])
            if same:
                item.update(state='exported',batch_id=same['batch_id'],reason='Diese Version des Rückblicks ist bereits in der gespeicherten SAP-Datei enthalten. Kein Nachweis einer Übernahme in SAP.')
            else:
                item.update(state='ready',export_row=row,correction=bool(prior),
                    reason='Korrektur für Massenupload bereit.' if prior else 'Rückblick für SAP bereit; Ausblick und Scan werden separat verfolgt.')
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            item.update(state='attention',reason=str(exc))
    return decisions


def file_fingerprint(decisions):
    """Covers only what the file and its batch record would contain.

    Waiting, excluded or unclear cases do not enter the file, so they do not
    invalidate a confirmation; a new, changed or corrected ready row does.
    """
    content = [{'row': asdict(d['export_row']), 'exported_rating': d['exported_rating']}
               for d in decisions if d['state'] == 'ready']
    return hashlib.sha256(json.dumps(content, default=str, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def collect_sap_upload_rows(connection, cycle_id, *, _case_id=None):
    decisions = inspect_sap_upload(connection,cycle_id)
    rows = [r['export_row'] for r in decisions if r['state']=='ready' and (_case_id is None or r['case_id']==_case_id)]
    if not rows:
        raise ValueError('Es gibt keine neuen Rückblicke für SAP, die noch in keiner SAP-Datei stehen.')
    return rows


def write_sap_upload(
    rows: list[SapUploadRow], template_path: Path, output_path: Path
) -> Path:
    workbook = load_workbook(template_path)
    worksheet = workbook["Massenupload"] if "Massenupload" in workbook.sheetnames else workbook.active
    actual_headers = [worksheet.cell(1, column).value for column in range(1, len(HEADERS) + 1)]
    if actual_headers != HEADERS:
        raise ValueError("Die SAP-Massenupload-Vorlage hat nicht die erwartete Spaltenstruktur.")

    template_styles = []
    for column in range(1, len(HEADERS) + 1):
        cell = worksheet.cell(2, column)
        template_styles.append(
            {
                "font": copy(cell.font),
                "fill": copy(cell.fill),
                "border": copy(cell.border),
                "alignment": copy(cell.alignment),
                "protection": copy(cell.protection),
                "number_format": cell.number_format,
            }
        )
    if worksheet.max_row > 1:
        worksheet.delete_rows(2, worksheet.max_row - 1)

    for row_number, row in enumerate(rows, start=2):
        for column, value in enumerate(row.as_excel_row(), start=1):
            cell = worksheet.cell(row_number, column, value)
            style = template_styles[column - 1]
            cell.font = copy(style["font"])
            cell.fill = copy(style["fill"])
            cell.border = copy(style["border"])
            cell.alignment = copy(style["alignment"])
            cell.protection = copy(style["protection"])
            cell.number_format = "DD.MM.YYYY" if column in {3, 4, 6, 7, 8} else style["number_format"]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name('.'+output_path.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        workbook.save(temporary)
        temporary.replace(output_path)
    finally:
        workbook.close()
        temporary.unlink(missing_ok=True)
    return output_path


def create_sap_upload_file(
    connection: sqlite3.Connection,
    *,
    cycle_id: int,
    template_path: Path,
    output_dir: Path,
    created_at: datetime | None = None,
) -> Path:
    return create_sap_upload_batch(
        connection,
        cycle_id=cycle_id,
        template_path=template_path,
        output_dir=output_dir,
        created_at=created_at,
    )["path"]


def _create_sap_upload_batch(
    connection: sqlite3.Connection,
    *,
    cycle_id: int,
    template_path: Path,
    output_dir: Path,
    user_id: int | None = None,
    created_at: datetime | None = None,
    request_key: str = "",
    rows: list[SapUploadRow] | None = None,
) -> dict[str, Any]:
    cycle = connection.execute(
        "SELECT review_year FROM cycles WHERE id = ?", (cycle_id,)
    ).fetchone()
    if not cycle:
        raise LookupError("Jahresprozess nicht gefunden.")
    created = created_at or datetime.now().astimezone()
    timestamp = created.strftime("%Y%m%d_%H%M%S")
    token = uuid.uuid4().hex[:8]
    output_path = output_dir / (
        f"SAP_Massenupload_MD_{cycle['review_year']}_{timestamp}_{token}.xlsx"
    )
    if rows is None:
        rows = collect_sap_upload_rows(connection, cycle_id)
    if not rows:
        raise ValueError('Es gibt keine neuen Rückblicke für SAP, die noch in keiner SAP-Datei stehen.')
    try:
        write_sap_upload(rows, template_path, output_path)
        file_hash = hashlib.sha256(output_path.read_bytes()).hexdigest()
        cursor = connection.execute(
            """
            INSERT INTO sap_export_batches (
                cycle_id, filename, stored_path, sha256, row_count, user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cycle_id, output_path.name, str(output_path), file_hash, len(rows), user_id,
                created.isoformat(timespec="seconds"),
            ),
        )
        batch_id = cursor.lastrowid
        for row in rows:
            connection.execute(
                """
                INSERT INTO sap_export_rows (
                    batch_id, dialog_event_id, case_id, source_document_id,
                    source_version, employee_pn, employment_assignment,
                    assessment_type, it9075_start, it9075_end, dialog_date,
                    assessment_period_start, assessment_period_end, overall_rating, evidence_json, correction_of
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id, row.dialog_event_id, row.case_id, row.source_document_id,
                    row.source_version, str(row.personal_number),
                    str(row.employment_assignment), row.assessment_type,
                    row.it9075_start.isoformat(), row.it9075_end.isoformat(),
                    row.dialog_date.isoformat(), row.assessment_period_start.isoformat(),
                    row.assessment_period_end.isoformat(), row.overall_rating, row.evidence_json, row.correction_of,
                ),
            )
        if request_key:
            connection.execute("INSERT INTO audit_log(user_id,action,object_type,object_id,details_json,created_at) VALUES (?,'sap_export_reviewed','sap_export_batch',?,?,?)",
                (user_id,str(batch_id),json.dumps({'request_key':request_key}),created.isoformat()))
        connection.commit()
    except Exception:
        connection.rollback()
        output_path.unlink(missing_ok=True)
        raise
    return {
        "id": batch_id,
        "path": output_path,
        "filename": output_path.name,
        "sha256": file_hash,
        "row_count": len(rows),
    }


def sap_export_batches(
    connection: sqlite3.Connection, *, cycle_id: int | None = None
) -> list[sqlite3.Row]:
    where = "WHERE seb.cycle_id = ?" if cycle_id is not None else ""
    params = (cycle_id,) if cycle_id is not None else ()
    return connection.execute(
        f"""
        SELECT seb.*, c.review_year, c.outlook_year,
               COALESCE(u.email, 'System/Testbetrieb') AS user_email
        FROM sap_export_batches seb
        JOIN cycles c ON c.id = seb.cycle_id
        LEFT JOIN app_users u ON u.id = seb.user_id
        {where}
        ORDER BY seb.created_at DESC, seb.id DESC
        """,
        params,
    ).fetchall()


def get_sap_export_batch(connection: sqlite3.Connection, batch_id: int) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM sap_export_batches WHERE id = ?", (batch_id,)
    ).fetchone()
    if not row:
        raise LookupError("Diese SAP-Datei ist nicht vorhanden.")
    if not Path(row["stored_path"]).is_file():
        raise ValueError("Die gespeicherte SAP-Datei wurde nicht gefunden. Wende dich an die Betreuung der App.")
    if hashlib.sha256(Path(row['stored_path']).read_bytes()).hexdigest()!=row['sha256']:
        raise ValueError('Die gespeicherte SAP-Datei stimmt nicht mehr mit ihrem Nachweis überein. Sie wurde nicht geliefert. Wende dich an die Betreuung der App.')
    return row


from .outlook_lock import serialized_goal_delivery

@serialized_goal_delivery
def create_sap_upload_batch(connection, *, expected_fingerprint=None, request_key='',
                            corrections_checked=False, **values):
    connection.execute('BEGIN IMMEDIATE')
    try:
        if request_key:
            previous = connection.execute("""SELECT object_id FROM audit_log
                WHERE action='sap_export_reviewed' AND json_extract(details_json,'$.request_key')=?""",
                (request_key,)).fetchone()
            if previous:
                batch = dict(get_sap_export_batch(connection,int(previous[0])))
                connection.rollback()
                return {**batch,'path':Path(batch['stored_path'])}
        # One decision per case for this request: the confirmed fingerprint
        # and the written rows come from the same inspection.
        decisions = inspect_sap_upload(connection,values['cycle_id'])
        if expected_fingerprint is not None and file_fingerprint(decisions) != expected_fingerprint:
            raise ValueError('Der Inhalt der SAP-Datei hat sich inzwischen geändert. Bitte den neuen Stand unten bestätigen.')
        ready = [d for d in decisions if d['state']=='ready']
        if not ready:
            raise ValueError('Es gibt keine neuen Rückblicke für SAP, die noch in keiner SAP-Datei stehen.')
        if any(d['correction'] for d in ready) and not corrections_checked:
            raise ValueError('Bitte die erneute Übermittlung der Korrekturen ausdrücklich bestätigen.')
        return _create_sap_upload_batch(connection,request_key=request_key,rows=[d['export_row'] for d in ready],**values)
    except Exception:
        connection.rollback()
        raise
