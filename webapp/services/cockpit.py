"""Aggregierte Daten fuer die operative HR-Uebersicht."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime

from .cycles import CYCLE_STATUS_LABELS, dashboard_data


def _selected_cycle(cycles: list[sqlite3.Row], selected_cycle_id: int | None):
    if selected_cycle_id is not None:
        selected = next((row for row in cycles if row["id"] == selected_cycle_id), None)
        if selected is not None:
            return selected
    return next(
        (row for row in cycles if row["status"] != "abgeschlossen"),
        cycles[0] if cycles else None,
    )


def cockpit_overview(
    connection: sqlite3.Connection, *, selected_cycle_id: int | None = None
) -> dict:
    """Liefert nur heute bereits belastbar ableitbare Kennzahlen und Aufgaben."""
    base = dashboard_data(connection)
    cycles = [dict(row) for row in base["cycles"]]
    base["cycles"] = cycles
    selected_cycle = _selected_cycle(cycles, selected_cycle_id)
    latest_import = base["imports"][0] if base["imports"] else None

    metrics = {
        "workbooks_missing": 0,
        "cases_open": 0,
        "obligations_open": 0,
        "obligations_overdue": 0,
        "scans_pending": 0,
        "dossier_ready": 0,
        "master_data_issues": 0,
        "mail_review_required": 0,
        "sap_exports_pending": 0,
    }
    tasks: list[dict] = []

    mail_reviews = connection.execute(
        """
        SELECT id, sender_email, subject, received_at, contains_probation
        FROM inbound_mail_messages
        WHERE (status = 'review_required' AND review_completed_at = '')
           OR status = 'failed'
        ORDER BY received_at
        """
    ).fetchall()
    metrics["mail_review_required"] = len(mail_reviews)
    for message in mail_reviews:
        tasks.append(
            {
                "priority": "hoch" if message["contains_probation"] else "mittel",
                "priority_rank": 2 if message["contains_probation"] else 4,
                "kind": "Postfach",
                "title": (
                    "Probezeitrückblick prüfen"
                    if message["contains_probation"]
                    else "E-Mail-Anhänge prüfen"
                ),
                "subject": message["sender_email"],
                "context": message["subject"] or "Ohne Betreff",
                "date": message["received_at"],
                "target": "mail",
            }
        )

    if latest_import:
        issue_rows = connection.execute(
            """
            SELECT sii.*, si.original_filename
            FROM sap_import_issues sii
            JOIN sap_imports si ON si.id = sii.sap_import_id
            WHERE sii.sap_import_id = ? AND sii.status = 'open'
              AND sii.severity IN ('blocking', 'warning')
            ORDER BY CASE sii.severity WHEN 'blocking' THEN 1 ELSE 2 END,
                     sii.person_number, sii.id
            """,
            (latest_import["id"],),
        ).fetchall()
        metrics["master_data_issues"] = len(issue_rows)
        for issue in issue_rows:
            person = f"PN {issue['person_number']}" if issue["person_number"] else "SAP-Import"
            tasks.append(
                {
                    "priority": "hoch" if issue["severity"] == "blocking" else "mittel",
                    "priority_rank": 1 if issue["severity"] == "blocking" else 4,
                    "kind": "Stammdaten",
                    "title": "SAP-Konflikt klären" if issue["severity"] == "blocking" else "SAP-Hinweis prüfen",
                    "subject": person,
                    "context": issue["original_filename"],
                    "date": issue["created_at"],
                    "target": "import",
                    "import_id": issue["sap_import_id"],
                }
            )

    if selected_cycle:
        cycle_id = selected_cycle["id"]
        metrics["sap_exports_pending"] = connection.execute(
            """
            SELECT COUNT(DISTINCT de.id) AS count
            FROM dialog_cases dc
            JOIN dialog_events de ON de.legacy_case_id = dc.case_id
            WHERE dc.cycle_id = ? AND dc.status = 'vollstaendig'
              AND COALESCE(
                  NULLIF(dc.official_scope, ''),
                  CASE WHEN json_valid(dc.data_json)
                       THEN json_extract(dc.data_json, '$.scope') END,
                  ''
              ) IN ('full', 'review_only')
              AND de.sap_leading = 1
              AND NOT EXISTS (
                  SELECT 1 FROM sap_export_rows ser WHERE ser.dialog_event_id = de.id
              )
            """,
            (cycle_id,),
        ).fetchone()["count"]
        if metrics["sap_exports_pending"]:
            tasks.append(
                {
                    "priority": "mittel",
                    "priority_rank": 4,
                    "kind": "SAP-Export",
                    "title": "Massenupload erstellen",
                    "subject": f"{metrics['sap_exports_pending']} neue Datensätze",
                    "context": "Noch nicht exportierte Rückblicke",
                    "date": selected_cycle["created_at"],
                    "target": "sap_export",
                    "cycle_id": cycle_id,
                }
            )
        metrics["cases_open"] = connection.execute(
            """
            SELECT COUNT(*) AS count
            FROM dialog_cases
            WHERE cycle_id = ? AND active = 1 AND status IN ('offen', 'in_bearbeitung')
            """,
            (cycle_id,),
        ).fetchone()["count"]
        obligation_summary = connection.execute(
            """
            SELECT
                SUM(CASE WHEN o.required = 1 AND o.status NOT IN ('complete', 'waived') THEN 1 ELSE 0 END) AS open_count,
                SUM(CASE WHEN o.required = 1 AND o.status NOT IN ('complete', 'waived')
                          AND o.due_date <> '' AND o.due_date < ? THEN 1 ELSE 0 END) AS overdue_count
            FROM document_obligations o
            JOIN dialog_events de ON de.id = o.dialog_event_id
            WHERE de.cycle_id = ? AND de.status <> 'cancelled'
            """,
            (date.today().isoformat(), cycle_id),
        ).fetchone()
        metrics["obligations_open"] = obligation_summary["open_count"] or 0
        metrics["obligations_overdue"] = obligation_summary["overdue_count"] or 0

        overdue_managers = connection.execute(
            """
            SELECT ma.manager_person_number AS manager_pn,
                   COALESCE(NULLIF(TRIM(mp.first_name || ' ' || mp.last_name), ''),
                            'VG ' || ma.manager_person_number) AS manager_name,
                   COUNT(*) AS obligation_count, MIN(o.due_date) AS oldest_due
            FROM document_obligations o
            JOIN dialog_events de ON de.id = o.dialog_event_id
            JOIN manager_assignments ma ON ma.id = de.manager_assignment_id
            LEFT JOIN persons mp ON mp.person_number = ma.manager_person_number
            WHERE de.cycle_id = ? AND de.status <> 'cancelled'
              AND o.required = 1 AND o.status NOT IN ('complete', 'waived')
              AND o.due_date <> '' AND o.due_date < ?
            GROUP BY ma.manager_person_number, manager_name
            ORDER BY oldest_due, manager_name
            """,
            (cycle_id, date.today().isoformat()),
        ).fetchall()
        from webapp.migrations import available
        if available(connection):
            overdue_managers=connection.execute('''SELECT o.manager_pn,COALESCE(e.first_name||' '||e.last_name,o.manager_pn) AS manager_name,
                COUNT(*) AS obligation_count,MIN(o.due_date) AS oldest_due FROM hr_resolved_obligations o
                LEFT JOIN employees e ON e.pn=o.manager_pn WHERE o.cycle_id=? AND o.active=1 AND o.required=1
                AND o.event_status<>'cancelled' AND o.status IN ('open','rejected','scan_pending')
                AND o.due_date<>'' AND o.due_date<? GROUP BY o.manager_pn ORDER BY oldest_due,manager_name''',(cycle_id,date.today().isoformat())).fetchall()
        for manager in overdue_managers:
            tasks.append(
                {
                    "priority": "hoch",
                    "priority_rank": 2,
                    "kind": "Frist",
                    "title": "Pflichtdokumente überfällig",
                    "subject": manager["manager_name"],
                    "context": f"{manager['obligation_count']} Dokument(e) ausstehend",
                    "date": manager["oldest_due"],
                    "target": "dialogs",
                    "cycle_id": cycle_id,
                    "manager_pn": manager["manager_pn"],
                }
            )

        missing_workbooks = connection.execute(
            """
            SELECT dc.manager_pn,
                   COALESCE(NULLIF(TRIM(m.first_name || ' ' || m.last_name), ''),
                            'VG ' || dc.manager_pn) AS manager_name,
                   COUNT(*) AS case_count
            FROM dialog_cases dc
            LEFT JOIN employees m ON m.pn = dc.manager_pn
            WHERE dc.cycle_id = ? AND dc.active = 1
              AND NOT EXISTS (
                  SELECT 1 FROM package_events pe
                  WHERE pe.cycle_id = dc.cycle_id
                    AND pe.manager_pn = dc.manager_pn
                    AND pe.direction = 'versand'
              )
              AND COALESCE(NULLIF(dc.official_scope,''),dc.suggested_scope) <> 'none'
              AND NOT EXISTS (SELECT 1 FROM word_dispatch_packages wp
                  WHERE wp.cycle_id=dc.cycle_id AND wp.manager_pn=dc.manager_pn AND wp.discarded_at='')
            GROUP BY dc.manager_pn, manager_name
            ORDER BY manager_name
            """,
            (cycle_id,),
        ).fetchall()
        if available(connection):
            missing_workbooks=connection.execute('''SELECT o.manager_pn,COALESCE(e.first_name||' '||e.last_name,o.manager_pn) AS manager_name,
                COUNT(DISTINCT o.employee_pn) AS case_count FROM hr_resolved_obligations o LEFT JOIN employees e ON e.pn=o.manager_pn
                WHERE o.cycle_id=? AND o.active=1 AND o.required=1 AND o.status NOT IN ('complete','waived')
                AND o.event_status NOT IN ('cancelled','no_md')
                AND NOT EXISTS(SELECT 1 FROM word_dispatch_packages p WHERE p.cycle_id=o.cycle_id AND p.manager_pn=o.manager_pn AND p.discarded_at='')
                AND NOT EXISTS(SELECT 1 FROM package_events p WHERE p.cycle_id=o.cycle_id AND p.manager_pn=o.manager_pn AND p.direction='versand')
                GROUP BY o.manager_pn ORDER BY manager_name''',(cycle_id,)).fetchall()
        metrics["workbooks_missing"] = len(missing_workbooks)
        for manager in missing_workbooks:
            tasks.append(
                {
                    "priority": "mittel",
                    "priority_rank": 5,
                    "kind": "Versand",
                    "title": "Vorlagen bereitstellen",
                    "subject": manager["manager_name"],
                    "context": f"{manager['case_count']} Mitarbeitende",
                    "date": selected_cycle["created_at"],
                    "target": "manager",
                    "cycle_id": cycle_id,
                    "manager_pn": manager["manager_pn"],
                }
            )

        pending_word_mail = connection.execute("""SELECT p.manager_pn,p.created_at,
            COALESCE(NULLIF(TRIM(e.first_name || ' ' || e.last_name),''),p.manager_pn) AS manager_name,
            d.status FROM word_dispatch_packages p LEFT JOIN employees e ON e.pn=p.manager_pn
            LEFT JOIN word_mail_deliveries d ON d.package_id=p.id
            WHERE p.cycle_id=? AND p.id=(SELECT MAX(p2.id) FROM word_dispatch_packages p2
                WHERE p2.cycle_id=p.cycle_id AND p2.manager_pn=p.manager_pn AND p2.discarded_at='' AND COALESCE(json_extract(p2.manifest_json,'$.stage_key'),'')=COALESCE(json_extract(p.manifest_json,'$.stage_key'),''))
            AND COALESCE(d.status,'')<>'sent_confirmed'""",(cycle_id,)).fetchall()
        for package in pending_word_mail:
            tasks.append({'priority':'mittel','priority_rank':5,'kind':'Versand',
                'title':'Word-Versand abschliessen','subject':package['manager_name'],
                'context':'Entwurf versenden und bestätigen' if package['status']=='draft_created' else 'Word-Paket und Outlook-Status prüfen',
                'date':package['created_at'],'target':'dispatch','cycle_id':cycle_id,
                'manager_pn':package['manager_pn']})

        scans_pending = connection.execute(
            """
            SELECT od.case_id, od.manager_pn, od.employee_pn,
                   od.document_kind, od.received_at,
                   e.first_name, e.last_name,
                   COALESCE(NULLIF(TRIM(m.first_name || ' ' || m.last_name), ''),
                            'VG ' || od.manager_pn) AS manager_name
            FROM official_documents od
            JOIN employees e ON e.pn = od.employee_pn
            LEFT JOIN employees m ON m.pn = od.manager_pn
            WHERE od.cycle_id = ? AND od.variant = 'digital'
              AND od.is_current = 1 AND od.scan_required = 1
              AND NOT EXISTS (
                  SELECT 1 FROM official_documents scan
                  WHERE scan.case_id = od.case_id
                    AND scan.document_kind = od.document_kind
                    AND scan.variant = 'scan' AND scan.is_current = 1
              )
            ORDER BY od.received_at
            """,
            (cycle_id,),
        ).fetchall()
        metrics["scans_pending"] = len(scans_pending)
        for document in scans_pending:
            tasks.append(
                {
                    "priority": "hoch",
                    "priority_rank": 3,
                    "kind": "Rücklauf",
                    "title": "Handschriftlichen Scan ergänzen",
                    "subject": f"{document['first_name']} {document['last_name']}",
                    "context": document["manager_name"],
                    "date": document["received_at"],
                    "target": "manager",
                    "cycle_id": cycle_id,
                    "manager_pn": document["manager_pn"],
                    "case_id": document["case_id"],
                }
            )

        metrics["dossier_ready"] = connection.execute(
            """
            SELECT COUNT(*) AS count
            FROM official_documents
            WHERE cycle_id = ? AND is_current = 1 AND handoff_status = 'staged'
            """,
            (cycle_id,),
        ).fetchone()["count"]

    from .hr_workflow import pending_pdfs
    pdfs = pending_pdfs(connection)
    metrics['pdfs_pending'] = len(pdfs)
    for item in pdfs:
        tasks.append(dict(priority='hoch',priority_rank=2,kind='PDF-Prüfung',title='Eingegangenes PDF prüfen',subject=item['original_filename'],context='Durchlaufübergreifender Eingang; noch nicht freigegeben',date=item['created_at'],target='word_pdf',import_id=item['id']))
    signatures = connection.execute("""SELECT d.*,e.first_name,e.last_name FROM official_documents d JOIN employees e ON e.pn=d.employee_pn
        WHERE d.is_current=1 AND d.variant='digital' AND d.signature_checked=0 AND (? IS NULL OR d.cycle_id=?)""",(selected_cycle['id'] if selected_cycle else None,selected_cycle['id'] if selected_cycle else None)).fetchall()
    metrics['signatures_pending'] = len(signatures)
    for item in signatures:
        tasks.append(dict(priority='hoch',priority_rank=2,kind='Rücklauf',title='Dossierübergabe erneut versuchen',subject=item['first_name']+' '+item['last_name'],context='PDF-Fachdaten übernommen; Übergabe noch offen',date=item['received_at'],target='case',case_id=item['case_id'],cycle_id=item['cycle_id'],manager_pn=item['manager_pn']))
    from . import return_review
    if return_review.available(connection):
        tracked_cases={r[0] for r in connection.execute('''SELECT DISTINCT d.case_id FROM official_documents d
            JOIN hr_return_reviews r ON r.document_id=d.id WHERE d.is_current=1''')}
        tasks=[t for t in tasks if not (t['kind']=='Rücklauf' and t.get('case_id') in tracked_cases)]
        return_tasks=return_review.tasks(connection)
        tasks.extend(return_tasks)
        metrics['signatures_pending']=sum(t['title']=='Unterschriftenprüfung offen' for t in return_tasks)
        metrics['scans_pending']=sum(t['title']=='Unterschriebener Scan fehlt' for t in return_tasks)
    for item in connection.execute("SELECT * FROM dialog_events WHERE cycle_id IS NULL AND status<>'cancelled'"):
        tasks.append(dict(priority='hoch',priority_rank=2,kind='Zuordnung',title='Ereignis einem Durchlauf zuordnen',subject=item['event_id'],context='Ohne Zuordnung sind Word-Erzeugung und Fallprüfung noch nicht möglich',date=item['created_at'],target='unassigned'))

    from .sap_staging import available as staged
    if staged(connection):
        for row in connection.execute('''SELECT b.id,b.original_filename,b.created_at,COUNT(*) AS count
            FROM hr_sap_batches b JOIN hr_sap_changes c ON c.batch_id=b.id WHERE c.superseded_by IS NULL
            AND ((c.data_status='pending' AND c.category<>'unchanged') OR c.followup_status='open') GROUP BY b.id'''):
            tasks.append(dict(priority='mittel',priority_rank=3,kind='Stammdaten',title='SAP-Abgleich und Dialogfolgen prüfen',
                subject=row['original_filename'],context=f"{row['count']} Personeneinträge offen",date=row['created_at'],target='sap_preview',batch_id=row['id']))
        for row in connection.execute('''SELECT cycle_id,COUNT(*) AS count FROM hr_resolved_obligations
            WHERE active=1 AND event_status<>'cancelled' AND required=1 AND status NOT IN ('complete','waived')
              AND document_kind IN ('review','outlook') AND (? IS NULL OR cycle_id<>?) GROUP BY cycle_id''',
            (selected_cycle['id'] if selected_cycle else None,selected_cycle['id'] if selected_cycle else None)):
            tasks.append(dict(priority='mittel',priority_rank=4,kind='Weitere Jahre',title='Offene Gesprächsteile aus anderen Jahren',
                subject=f"{row['count']} Gesprächsteile",context=f"Durchlauf {row['cycle_id']}; auch nach Kampagnenabschluss bearbeitbar",date='',target='dialogs',cycle_id=row['cycle_id']))
    tasks.sort(key=lambda item: (item["priority_rank"], item["date"] or ""))
    for cycle in cycles:
        cycle["status_label"] = CYCLE_STATUS_LABELS.get(cycle["status"], cycle["status"])

    return {
        **base,
        "selected_cycle": selected_cycle,
        "latest_import": latest_import,
        "metrics": metrics,
        "tasks": tasks,
        "task_count": len(tasks),
        "generated_at": datetime.now().astimezone().isoformat(timespec="minutes"),
    }
