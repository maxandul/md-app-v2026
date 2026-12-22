"""Begründete Fristanpassungen für Dokumentpflichten.

``extend_deadlines`` is the change HR makes. The second part is the rule of every dispatch
(dispatch runs, single corrections, repeated deliveries): a document whose own deadline is
missing, past or less than ``DISPATCH_DAYS`` away gets a new one, never an earlier one, and
the mail names the deadline that holds. Probation requests and the dispatch of updated
reviews have rules of their own and do not use it.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any


DOCUMENT_KINDS = {"review": "Rückblick", "outlook": "Ausblick"}
SCOPES = {"cycle", "manager", "case"}
# A dispatch leaves at least this many days to return a document.
DISPATCH_DAYS = 14
# The fixed reason of a deadline the app sets with a dispatch.
DISPATCH_REASON = "Versand nach abgelaufener oder naher Frist"
# The reason the app wrote while only a later dispatch of a cycle set deadlines; such rows stay.
FOLLOW_UP_REASON = "Nachversand nach abgelaufener oder naher Frist"
# Every reason that marks a deadline as set by the app, not by HR.
APP_REASONS = (DISPATCH_REASON, FOLLOW_UP_REASON)


def _valid_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError("Bitte gib eine gültige neue Frist ein.") from exc


def extend_deadlines(
    connection: sqlite3.Connection,
    *,
    cycle_id: int,
    scope: str,
    document_kind: str,
    new_due_date: str,
    reason: str,
    user_id: int | None = None,
    manager_pn: str = "",
    case_id: str = "",
    changed_at: datetime | None = None,
) -> dict[str, Any]:
    """Ändert offene Fristen und schreibt je Pflicht eine unveränderliche Spur."""
    if scope not in SCOPES:
        raise ValueError("Der Geltungsbereich der Fristanpassung ist ungültig.")
    if document_kind not in DOCUMENT_KINDS:
        raise ValueError("Die Dokumentart ist ungültig.")
    reason = reason.strip()
    new_due_date = _valid_date(new_due_date)

    where = [
        "de.cycle_id = ?", "o.document_kind = ?", "o.required = 1",
        "o.status NOT IN ('complete', 'waived')",
    ]
    params: list[Any] = [cycle_id, document_kind]
    from webapp.migrations import available
    modern=available(connection)
    manager_column='rp.manager_pn' if modern else 'ma.manager_person_number'
    part_join='LEFT JOIN hr_resolved_obligations rp ON rp.id=o.id' if modern else ''
    if scope == "manager":
        if not manager_pn:
            raise ValueError("Die Personalnummer der vorgesetzten Person fehlt.")
        where.append(manager_column+" = ?")
        params.append(manager_pn)
    elif scope == "case":
        if not case_id:
            raise ValueError("Die Fall-ID fehlt.")
        where.append("de.legacy_case_id = ?")
        params.append(case_id)

    rows = connection.execute(
        f"""
        SELECT o.id, o.due_date, {manager_column} AS manager_pn
        FROM document_obligations o
        JOIN dialog_events de ON de.id = o.dialog_event_id
        JOIN manager_assignments ma ON ma.id = de.manager_assignment_id
        {part_join}
        WHERE {' AND '.join(where)}
        ORDER BY o.id
        """,
        params,
    ).fetchall()
    if not rows:
        raise ValueError("Für diese Auswahl gibt es keine offene Dokumentpflicht.")
    rows = [row for row in rows if row["due_date"] != new_due_date]
    if not rows:
        raise ValueError("Die neue Frist entspricht bereits der bestehenden Frist.")

    timestamp = (changed_at or datetime.now().astimezone()).isoformat(timespec="seconds")
    try:
        for row in rows:
            connection.execute(
                "UPDATE document_obligations SET due_date = ?, updated_at = ? WHERE id = ?",
                (new_due_date, timestamp, row["id"]),
            )
            connection.execute(
                """
                INSERT INTO deadline_changes (
                    cycle_id, obligation_id, manager_pn, scope, document_kind,
                    old_due_date, new_due_date, reason, user_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cycle_id, row["id"], row["manager_pn"], scope, document_kind,
                    row["due_date"], new_due_date, reason, user_id, timestamp,
                ),
            )
        if scope == "cycle":
            column = "review_due_date" if document_kind == "review" else "outlook_due_date"
            connection.execute(
                f"UPDATE cycles SET {column} = ? WHERE id = ?",
                (new_due_date, cycle_id),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return {
        "changed": len(rows),
        "scope": scope,
        "document_kind": document_kind,
        "new_due_date": new_due_date,
        "reason": reason,
    }


# --- Deadline of a dispatch ---------------------------------------------------------------------


def _today() -> date:
    return date.today()


def dispatch_date() -> str:
    """The deadline a dispatch of today sets by default."""
    return (_today() + timedelta(days=DISPATCH_DAYS)).isoformat()


def for_dispatch(due_date: str, chosen: str = "") -> str:
    """The deadline that holds for a document with ``due_date`` when it is dispatched today.

    Far enough away, it stays. Otherwise ``chosen`` holds (empty: ``dispatch_date``), but a
    deadline is never shortened: a later one stays.
    """
    if due_date >= dispatch_date():
        return due_date
    return max(chosen or dispatch_date(), due_date)


def document_parts(connection, documents) -> list[dict]:
    """The obligations behind the documents of a package manifest, with their current deadline."""
    wanted = [[doc["case_id"], "outlook" if doc["kind"] == "outlook" else "review"] for doc in documents]
    return [dict(row) for row in connection.execute(
        """SELECT o.id AS obligation_id,de.legacy_case_id AS case_id,o.document_kind AS kind,o.due_date
        FROM document_obligations o JOIN dialog_events de ON de.id=o.dialog_event_id
        WHERE EXISTS(SELECT 1 FROM json_each(?) w WHERE json_extract(w.value,'$[0]')=de.legacy_case_id
            AND json_extract(w.value,'$[1]')=o.document_kind) ORDER BY o.id""", (json.dumps(wanted),))]


def for_mail(connection, cycle_id: int, parts, chosen: str = "") -> dict:
    """The deadlines a mail dispatched today names; reads only.

    ``parts``: per document; ``review`` and ``outlook``: for a kind without a document in the
    mail (from the deadlines of the cycle), so that the text never names a past date.
    """
    cycle = connection.execute(
        "SELECT review_due_date,outlook_due_date FROM cycles WHERE id=?", (cycle_id,)).fetchone()
    return {"parts": [{"case_id": part["case_id"], "kind": part["kind"],
                       "due_date": for_dispatch(part["due_date"], chosen)} for part in parts],
            "review": for_dispatch(cycle["review_due_date"] or "", chosen),
            "outlook": for_dispatch(cycle["outlook_due_date"] or "", chosen)}


def set_for_dispatch(connection, *, cycle_id: int, manager_pn: str, parts, stamp: str,
                     user_id: int | None = None, chosen: str = "") -> dict:
    """Write the deadlines of the dispatched parts in the open transaction; returns ``for_mail``.

    The deadlines are read again here. A part that already has the date (a repeated attempt)
    is left as it is, so nothing is recorded twice.
    """
    current = {row["id"]: row["due_date"] for row in connection.execute(
        "SELECT id,due_date FROM document_obligations WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps([part["obligation_id"] for part in parts]),))}
    parts = [{**part, "due_date": current[part["obligation_id"]]} for part in parts]
    for part in parts:
        due_date = for_dispatch(part["due_date"], chosen)
        if due_date == part["due_date"]:
            continue
        connection.execute("UPDATE document_obligations SET due_date=?,updated_at=? WHERE id=?",
                           (due_date, stamp, part["obligation_id"]))
        connection.execute(
            """INSERT INTO deadline_changes(cycle_id,obligation_id,manager_pn,scope,document_kind,
            old_due_date,new_due_date,reason,user_id,created_at) VALUES (?,?,?,'case',?,?,?,?,?,?)""",
            (cycle_id, part["obligation_id"], manager_pn, part["kind"], part["due_date"], due_date,
             DISPATCH_REASON, user_id, stamp))
    return for_mail(connection, cycle_id, parts, chosen)
