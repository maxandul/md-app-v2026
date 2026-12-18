"""Erzeugt Jahresprozesse und liefert Prozessübersichten."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime


# Stored in ``cycles.status``: only open or closed steers anything. A new or reopened
# cycle stores ``OPEN``; values of the former manual phases may remain in older data.
OPEN = "vorbereitung"
CLOSED = "abgeschlossen"
PREPARATION, DISPATCH, RETURNS = "vorbereitung", "versand", "ruecklauf"
PHASE_LABELS = {
    PREPARATION: "Vorbereitung",
    DISPATCH: "Versand",
    RETURNS: "Rücklauf",
    CLOSED: "Abgeschlossen",
}


def _sent(connection: sqlite3.Connection, cycle_id: int) -> bool:
    """Something of the cycle was confirmed sent (``part_delivery.SENT``): a package, an individual output or a former package."""
    from .part_delivery import SENT
    return bool(connection.execute(
        """
        SELECT EXISTS(SELECT 1 FROM word_dispatch_packages p JOIN word_mail_deliveries d ON d.package_id = p.id
                      WHERE p.cycle_id = :cycle AND d.status = :sent)
            OR EXISTS(SELECT 1 FROM word_person_corrections w JOIN dialog_cases c ON c.case_id = w.case_id
                      WHERE c.cycle_id = :cycle AND w.status = :sent)
            OR EXISTS(SELECT 1 FROM package_events e JOIN mail_deliveries m ON m.package_event_id = e.id
                      WHERE e.cycle_id = :cycle AND m.status = :sent)
        """,
        {"cycle": cycle_id, "sent": SENT},
    ).fetchone()[0])


def _returned(connection: sqlite3.Connection, cycle_id: int) -> bool:
    """A review or outlook of the cycle came back (``part_delivery.RETURNED``)."""
    from .part_delivery import RETURNED
    marks = ",".join("?" for _ in RETURNED)
    return bool(connection.execute(
        f"""
        SELECT EXISTS(SELECT 1 FROM document_obligations o JOIN dialog_events e ON e.id = o.dialog_event_id
                      WHERE e.cycle_id = ? AND o.status IN ({marks}))
        """,
        (cycle_id, *RETURNED),
    ).fetchone()[0])


def default_cycle(connection: sqlite3.Connection, year=None):
    """Id of the cycle a page opens when none is chosen.

    The newest open cycle, else the newest; with ``year`` the newest cycle of
    that review year. None without any cycle.
    """
    if year:
        row = connection.execute(
            "SELECT id FROM cycles WHERE review_year = ? ORDER BY id DESC LIMIT 1", (year,)
        ).fetchone()
        if row:
            return row["id"]
    row = connection.execute(
        "SELECT id FROM cycles ORDER BY status = ?, review_year DESC, id DESC LIMIT 1", (CLOSED,)
    ).fetchone()
    return row["id"] if row else None


def cycle_phase(connection: sqlite3.Connection, cycle) -> str:
    """The phase of a cycle, derived from its data and never stored.

    «abgeschlossen» once closed; otherwise «ruecklauf» from the first return,
    «versand» from the first confirmed dispatch, else «vorbereitung». Which open
    value ``cycles.status`` holds steers nothing.
    """
    if cycle["status"] == CLOSED:
        return CLOSED
    if _returned(connection, cycle["id"]):
        return RETURNS
    if _sent(connection, cycle["id"]):
        return DISPATCH
    return PREPARATION


def phase_labels(connection: sqlite3.Connection, cycles) -> dict[int, str]:
    """Cycle id -> label of its phase («Vorbereitung», «Versand», «Rücklauf», «Abgeschlossen»)."""
    return {cycle["id"]: PHASE_LABELS[cycle_phase(connection, cycle)] for cycle in cycles}


def close_cycle(
    connection: sqlite3.Connection, *, cycle_id: int, closure_reason: str = "", closure_owner: str = "", external_checked: bool = False
) -> None:
    """Closes an open cycle, from any phase, and records the closure (``workflow_cycle_closures``).

    Requires the external processing checked and, while tasks are open, a
    person responsible for the remaining cases.
    """
    cycle = connection.execute(
        "SELECT status FROM cycles WHERE id = ?", (cycle_id,)
    ).fetchone()
    if not cycle:
        raise LookupError("Jahresprozess nicht gefunden.")
    if cycle["status"] == CLOSED:
        raise ValueError("Der Durchlauf ist bereits abgeschlossen.")
    from .hr_workflow import closure_summary, stamp
    import json
    summary = closure_summary(connection, cycle_id)
    if not external_checked:
        raise ValueError('Bitte zuerst die Abschlussprüfung öffnen und die externe Dossier-/SAP-Verarbeitung prüfen.')
    if any(summary.values()) and not closure_owner.strip():
        raise ValueError('Es bestehen offene Aufgaben. Bitte zuerst erledigen oder eine verantwortliche Person für Restfälle angeben.')
    connection.execute("""INSERT INTO workflow_cycle_closures(cycle_id,reason,owner,summary_json,created_at) VALUES (?,?,?,?,?)
        ON CONFLICT(cycle_id) DO UPDATE SET reason=excluded.reason,owner=excluded.owner,summary_json=excluded.summary_json,created_at=excluded.created_at""",(cycle_id,closure_reason.strip(),closure_owner.strip(),json.dumps(summary,ensure_ascii=False),stamp()))
    connection.execute("UPDATE cycles SET status = ? WHERE id = ?", (CLOSED, cycle_id))
    connection.commit()


def reopen_cycle(connection: sqlite3.Connection, *, cycle_id: int) -> None:
    """Opens a closed cycle again; its phase is derived from its data again. The closure record stays."""
    cycle = connection.execute(
        "SELECT status FROM cycles WHERE id = ?", (cycle_id,)
    ).fetchone()
    if not cycle:
        raise LookupError("Jahresprozess nicht gefunden.")
    if cycle["status"] != CLOSED:
        raise ValueError("Der Durchlauf ist nicht abgeschlossen.")
    connection.execute("UPDATE cycles SET status = ? WHERE id = ?", (OPEN, cycle_id))
    connection.commit()


def _suggest_scope(exit_date: str, probation_end: str, review_year: int, entry_date: str = "") -> tuple[str, str]:
    if entry_date:
        parsed = date.fromisoformat(entry_date)
        if parsed > date(review_year, 12, 31):
            # No day of the employment lies in the review year: there is nothing to look back on.
            return (
                "outlook_only",
                f"Eintritt am {parsed.strftime('%d.%m.%Y')}, nach dem Rückblickjahr {review_year}; "
                "verpflichtend ist nur der Ausblick auf das neue Jahr.",
            )
    if exit_date:
        parsed = date.fromisoformat(exit_date)
        if date(review_year, 10, 1) <= parsed <= date(review_year + 1, 1, 31):
            return (
                "review_only",
                f"Austritt am {parsed.strftime('%d.%m.%Y')}. "
                "Auf Wunsch des Mitarbeitenden kann auf den Rückblick verzichtet werden.",
            )
    if probation_end:
        parsed = date.fromisoformat(probation_end)
        if parsed.year == review_year and parsed < date(review_year, 6, 30):
            return "full", f"Probezeit endete am {parsed.strftime('%d.%m.%Y')}; regulärer Rückblick und Ausblick zum Jahresende."
        if date(review_year, 6, 30) <= parsed < date(review_year + 1, 3, 1):
            tense = "endete" if parsed.year == review_year else "endet"
            return "outlook_only", f"Probezeit {tense} am {parsed.strftime('%d.%m.%Y')}; im Jahresdialog ist nur der Ausblick auf das neue Jahr verpflichtend."
    return "full", "Standardfall gemäss SAP-Stammdaten."


def planned_lines(connection: sqlite3.Connection, sap_import_id: int) -> list[sqlite3.Row]:
    """The reporting lines a cycle opened on this import plans a conversation for.

    Active people under an active manager; the employment falls back to the
    person's main employment, then to «1».
    """
    return connection.execute(
        """
        SELECT rl.employee_pn, rl.manager_pn,
               COALESCE(NULLIF(rl.employment_assignment, ''), NULLIF(e.employment_assignment, ''), '1') AS employment_assignment,
               e.exit_date, e.probation_end,
               COALESCE(NULLIF(ea.entry_date, ''), e.entry_date, '') AS entry_date
        FROM reporting_lines rl
        JOIN employees e ON e.pn = rl.employee_pn
        JOIN employees manager ON manager.pn = rl.manager_pn AND manager.active = 1
        LEFT JOIN employment_assignments ea ON ea.person_number = rl.employee_pn AND ea.assignment_number =
            COALESCE(NULLIF(rl.employment_assignment, ''), NULLIF(e.employment_assignment, ''), '1')
        WHERE rl.sap_import_id = ? AND e.active = 1
        ORDER BY rl.manager_pn, e.last_name, e.first_name, e.pn
        """,
        (sap_import_id,),
    ).fetchall()


def count_lines(lines) -> dict[tuple[str, str], int]:
    """Lines per (employee, manager): several employments under one manager get distinct case ids."""
    counts: dict[tuple[str, str], int] = {}
    for line in lines:
        key = (line["employee_pn"], line["manager_pn"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def planned_case_id(review_year: int, line, line_counts) -> str:
    case_id = f"{review_year}-{line['manager_pn']}-{line['employee_pn']}"
    if line_counts[(line["employee_pn"], line["manager_pn"])] > 1:
        case_id += f"-{line['employment_assignment']}"
    return case_id


def free_case_id(connection: sqlite3.Connection, case_id: str) -> str:
    """``case_id``, or with the first free suffix «-2», «-3» … where it is taken."""
    candidate, suffix = case_id, 2
    while connection.execute("SELECT 1 FROM dialog_cases WHERE case_id = ?", (candidate,)).fetchone():
        candidate = f"{case_id}-{suffix}"
        suffix += 1
    return candidate


def repair_probation_boundary(connection: sqlite3.Connection) -> int:
    """Korrigiert unbestätigte Jahresfälle am 30. Juni, ohne Rückläufe zu verändern."""
    from .sap_staging import available
    if available(connection):return 0
    rows = connection.execute("""SELECT dc.case_id,c.review_year,e.exit_date,e.probation_end,de.id AS event_id
        FROM dialog_cases dc JOIN cycles c ON c.id=dc.cycle_id
        JOIN employees e ON e.pn=dc.employee_pn
        JOIN dialog_events de ON de.legacy_case_id=dc.case_id
        WHERE c.status<>'abgeschlossen' AND dc.active=1 AND dc.official_scope=''
          AND dc.status='offen' AND COALESCE(dc.data_json,'') IN ('','{}')
          AND de.event_type='annual' AND de.source='rule'
          AND e.probation_end=printf('%04d-06-30',c.review_year)
          AND dc.suggestion_reason LIKE 'Probezeit %'
          AND NOT EXISTS (SELECT 1 FROM official_documents od WHERE od.case_id=dc.case_id)
          AND (dc.suggested_scope='full' OR de.required_scope='full' OR de.sap_leading=1
               OR EXISTS (SELECT 1 FROM document_obligations o WHERE o.dialog_event_id=de.id AND o.document_kind='review' AND o.required=1))
        """).fetchall()
    changed=0
    for row in rows:
        from webapp.migrations import available
        if available(connection) and connection.execute('''SELECT 1 FROM hr_part_responsibilities p
            JOIN document_obligations o ON o.id=p.obligation_id WHERE o.dialog_event_id=?''',(row['event_id'],)).fetchone():
            continue
        scope,reason=_suggest_scope(row['exit_date'],row['probation_end'],row['review_year'])
        if scope != 'outlook_only':
            continue
        connection.execute('UPDATE dialog_cases SET suggested_scope=?,suggestion_reason=? WHERE case_id=?',(scope,reason,row['case_id']))
        connection.execute('UPDATE dialog_events SET required_scope=?,source_reason=?,sap_leading=0 WHERE id=?',(scope,reason,row['event_id']))
        connection.execute("UPDATE document_obligations SET required=0,status='waived' WHERE dialog_event_id=? AND document_kind='review' AND status IN ('open','waived')",(row['event_id'],))
        changed+=1
    connection.commit()
    return changed


def create_cycle(
    connection: sqlite3.Connection,
    *,
    review_year: int,
    sap_import_id: int,
    created_at: datetime | None = None,
    review_due_date: str = "",
    outlook_due_date: str = "",
) -> int:
    if review_year < 2020 or review_year > 2100:
        raise ValueError("Das Rückblickjahr liegt ausserhalb des unterstützten Bereichs.")
    sap_import = connection.execute(
        "SELECT id FROM sap_imports WHERE id = ?", (sap_import_id,)
    ).fetchone()
    if not sap_import:
        raise ValueError("Der gewählte SAP-Import existiert nicht.")

    timestamp = (created_at or datetime.now().astimezone()).isoformat(timespec="seconds")
    from .dialog_events import default_due_dates

    default_review_due, default_outlook_due = default_due_dates(review_year)
    review_due_date = review_due_date or default_review_due
    outlook_due_date = outlook_due_date or default_outlook_due
    try:
        cursor = connection.execute(
            """
            INSERT INTO cycles (
                review_year, outlook_year, sap_import_id, review_due_date,
                outlook_due_date, status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'vorbereitung', ?)
            """,
            (
                review_year, review_year + 1, sap_import_id, review_due_date,
                outlook_due_date, timestamp,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"Der Jahresprozess {review_year}/{review_year + 1} existiert bereits.") from exc
    cycle_id = int(cursor.lastrowid)

    lines = planned_lines(connection, sap_import_id)
    line_counts = count_lines(lines)
    for line in lines:
        scope, reason = _suggest_scope(line["exit_date"], line["probation_end"], review_year, line["entry_date"])
        case_id = planned_case_id(review_year, line, line_counts)
        connection.execute(
            """
            INSERT INTO dialog_cases (
                case_id, cycle_id, employee_pn, employment_assignment, manager_pn,
                suggested_scope, suggestion_reason, status, data_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'offen', '', ?)
            """,
            (
                case_id, cycle_id, line["employee_pn"], line["employment_assignment"],
                line["manager_pn"], scope, reason, timestamp,
            ),
        )
    connection.commit()
    from .dialog_events import sync_cycle_events

    sync_cycle_events(connection, cycle_id)
    return cycle_id


def synchronize_cycle_with_import(
    connection: sqlite3.Connection,
    *,
    cycle_id: int,
    sap_import_id: int,
    updated_at: datetime | None = None,
) -> dict[str, int]:
    """Gleicht einen offenen Durchlauf mit einem neueren vollständigen SAP-Import ab."""
    from .sap_staging import available as staged
    if staged(connection):
        # With the SAP staging, a cycle follows the master data in the takeover itself (``cycle_follow``).
        return {"added":0,"reactivated":0,"deactivated":0}
    cycle = connection.execute(
        "SELECT * FROM cycles WHERE id = ?", (cycle_id,)
    ).fetchone()
    if not cycle:
        raise LookupError("Jahresprozess nicht gefunden.")
    if cycle["status"] == "abgeschlossen":
        return {"added": 0, "reactivated": 0, "deactivated": 0}
    imported = connection.execute(
        "SELECT id FROM sap_imports WHERE id = ?", (sap_import_id,)
    ).fetchone()
    if not imported:
        raise ValueError("Der SAP-Import existiert nicht.")
    timestamp = (updated_at or datetime.now().astimezone()).isoformat(timespec="seconds")
    existing_rows = connection.execute(
        "SELECT * FROM dialog_cases WHERE cycle_id = ?", (cycle_id,)
    ).fetchall()
    existing = {
        (row["employee_pn"], row["employment_assignment"], row["manager_pn"]): row
        for row in existing_rows
    }
    # Preserve explicit A/B part decisions; general SAP staging follows in stage D.
    from webapp.migrations import available
    protected = {}
    if available(connection):
        protected = {r['case_id']: r for r in connection.execute('''SELECT DISTINCT dc.*
            FROM dialog_cases dc JOIN dialog_events e ON e.legacy_case_id=dc.case_id
            JOIN document_obligations o ON o.dialog_event_id=e.id
            JOIN hr_part_responsibilities p ON p.obligation_id=o.id WHERE dc.cycle_id=?''',(cycle_id,))}
    protected_employments = {(r['employee_pn'],r['employment_assignment']) for r in protected.values()}
    lines = planned_lines(connection, sap_import_id)
    line_counts = count_lines(lines)

    connection.execute(
        """
        UPDATE dialog_cases SET active = 0, updated_at = ?
        WHERE cycle_id = ? AND NOT EXISTS (
            SELECT 1 FROM dialog_events de
            WHERE de.legacy_case_id = dialog_cases.case_id AND de.source = 'manual'
        )
        """,
        (timestamp, cycle_id),
    )
    added = 0
    reactivated = 0
    for row in protected.values():
        connection.execute('UPDATE dialog_cases SET active=?,updated_at=? WHERE id=?',(row['active'],row['updated_at'],row['id']))
    for line in lines:
        if (line['employee_pn'],line['employment_assignment']) in protected_employments:
            continue
        key = (line["employee_pn"], line["employment_assignment"], line["manager_pn"])
        scope, reason = _suggest_scope(line["exit_date"], line["probation_end"], cycle["review_year"], line["entry_date"])
        if key in existing:
            if not existing[key]["active"]:
                reactivated += 1
            connection.execute(
                """
                UPDATE dialog_cases
                SET active = 1, suggested_scope = ?, suggestion_reason = ?, updated_at = ?
                WHERE id = ?
                """,
                (scope, reason, timestamp, existing[key]["id"]),
            )
            continue
        case_id = free_case_id(connection, planned_case_id(cycle["review_year"], line, line_counts))
        connection.execute(
            """
            INSERT INTO dialog_cases (
                case_id, cycle_id, employee_pn, employment_assignment, manager_pn,
                suggested_scope, suggestion_reason, status, data_json, active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'offen', '', 1, ?)
            """,
            (
                case_id, cycle_id, line["employee_pn"], line["employment_assignment"],
                line["manager_pn"], scope, reason, timestamp,
            ),
        )
        added += 1
    active_keys = {
        (line["employee_pn"], line["employment_assignment"], line["manager_pn"])
        for line in lines
    }
    manual_case_ids = {
        row["legacy_case_id"]
        for row in connection.execute(
            """
            SELECT legacy_case_id FROM dialog_events
            WHERE cycle_id = ? AND source = 'manual' AND legacy_case_id IS NOT NULL
            """,
            (cycle_id,),
        ).fetchall()
    }
    deactivated = sum(
        1 for key, row in existing.items()
        if row["active"] and key not in active_keys and row["case_id"] not in manual_case_ids and row['case_id'] not in protected
    )
    connection.execute(
        "UPDATE cycles SET sap_import_id = ? WHERE id = ?", (sap_import_id, cycle_id)
    )
    connection.execute(
        """
        UPDATE dialog_events
        SET status = 'cancelled', updated_at = ?
        WHERE cycle_id = ? AND legacy_case_id IN (
            SELECT case_id FROM dialog_cases WHERE cycle_id = ? AND active = 0
        )
        """,
        (timestamp, cycle_id, cycle_id),
    )
    connection.commit()
    from .dialog_events import sync_cycle_events

    sync_cycle_events(connection, cycle_id)
    repair_probation_boundary(connection)
    return {"added": added, "reactivated": reactivated, "deactivated": deactivated}


def synchronize_open_cycles(
    connection: sqlite3.Connection, *, sap_import_id: int
) -> dict[str, int]:
    totals = {"cycles": 0, "added": 0, "reactivated": 0, "deactivated": 0}
    cycles = connection.execute(
        "SELECT id FROM cycles WHERE status <> 'abgeschlossen' ORDER BY id"
    ).fetchall()
    for cycle in cycles:
        result = synchronize_cycle_with_import(
            connection, cycle_id=cycle["id"], sap_import_id=sap_import_id
        )
        totals["cycles"] += 1
        for key in ("added", "reactivated", "deactivated"):
            totals[key] += result[key]
    return totals


def dashboard_data(connection: sqlite3.Connection) -> dict:
    imports = connection.execute(
        """
        SELECT si.*,
               SUM(CASE WHEN sii.severity = 'blocking' AND sii.status = 'open' THEN 1 ELSE 0 END) AS blocking_issue_count,
               SUM(CASE WHEN sii.severity = 'warning' AND sii.status = 'open' THEN 1 ELSE 0 END) AS open_warning_count,
               COUNT(sii.id) AS issue_count
        FROM sap_imports si
        LEFT JOIN sap_import_issues sii ON sii.sap_import_id = si.id
        GROUP BY si.id
        ORDER BY si.imported_at DESC, si.id DESC
        """
    ).fetchall()
    cycles = connection.execute(
        """
        SELECT c.*,
               COUNT(dc.id) AS case_count,
               COUNT(DISTINCT dc.manager_pn) AS manager_count,
               SUM(CASE WHEN dc.status IN ('vollstaendig', 'kein_md') THEN 1 ELSE 0 END) AS done_count
        FROM cycles c
        LEFT JOIN dialog_cases dc ON dc.cycle_id = c.id AND dc.active = 1
        GROUP BY c.id
        ORDER BY c.review_year DESC
        """
    ).fetchall()
    return {"imports": imports, "cycles": cycles}
