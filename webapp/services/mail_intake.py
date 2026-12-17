"""Sichert und klassifiziert eingehende Outlook-Nachrichten idempotent."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Iterable

from werkzeug.utils import secure_filename

from webapp.adapters.outlook import InboundMessage, OutlookInboxAdapter
from webapp.services.documents import import_official_pdf, inspect_pdf
from webapp.services.word_pdf_imports import stage_pdf
from webapp.services.word_pdf import parse_word_pdf_text
from webapp.services.word_feedback import is_feedback as is_word_feedback
from .mail_content import attachment_role
from . import mail_scans, mail_forwards
from webapp.services.feedback import import_feedback_pdf


STATUS_LABELS = {
    "new": "Neu",
    "ready_to_move": "Verarbeitet – Verschieben ausstehend",
    "review_required": "HR-Prüfung erforderlich",
    "review_completed": "Prüfung abgeschlossen",
    "moved": "Verarbeitet und in Outlook verschoben",
    "ignored": "Ohne MD-Bezug ignoriert",
    "failed": "Fehlgeschlagen",
}


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.astimezone()
    return value.isoformat(timespec="seconds")


def _kind(filename: str) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        return "md_pdf"
    if suffix in {".html", ".htm"}:
        return "html_workbook"
    return "other"


def _md_hint(value: str) -> bool:
    return attachment_role(value) != 'other'


def _move_registered(connection, message_id, entry_id, target_folder, move_message, result):
    if move_message is None:
        return
    timestamp = datetime.now().astimezone().isoformat(timespec='seconds')
    try:
        new_entry_id = move_message(entry_id, target_folder)
    except Exception as exc:
        connection.execute('UPDATE inbound_mail_messages SET error_message=?,updated_at=? WHERE id=?',
                           (str(exc), timestamp, message_id))
        result['errors'].append(str(exc))
    else:
        connection.execute("UPDATE inbound_mail_messages SET outlook_entry_id=?,status='moved',error_message='',updated_at=? WHERE id=?",
                           (new_entry_id or entry_id, timestamp, message_id))
        mail_scans.original_location(connection, message_id, in_inbox=False)
        result['moved'] += 1
    connection.commit()


def _existing_attachment_path(
    connection: sqlite3.Connection, digest: str
) -> str:
    row = connection.execute(
        """
        SELECT stored_path FROM inbound_mail_attachments
        WHERE sha256 = ? AND status IN ('imported', 'duplicate')
        ORDER BY id LIMIT 1
        """,
        (digest,),
    ).fetchone()
    if row:
        return row["stored_path"]
    row = connection.execute(
        "SELECT stored_path FROM official_documents WHERE sha256 = ? LIMIT 1",
        (digest,),
    ).fetchone()
    if row:
        return row['stored_path']
    row = connection.execute('SELECT stored_path FROM word_pdf_imports WHERE sha256=?', (digest,)).fetchone()
    return row['stored_path'] if row else ''


def _insert_attachment(
    connection: sqlite3.Connection,
    *,
    message_id: int,
    index: int,
    filename: str,
    stored_path: str,
    digest: str,
    file_kind: str,
    status: str,
    created_at: str,
    error_message: str = "",
) -> int:
    cursor = connection.execute(
        """
        INSERT INTO inbound_mail_attachments (
            mail_message_id, attachment_index, original_filename, stored_path,
            sha256, file_kind, status, error_message, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            message_id, index, filename, stored_path, digest, file_kind,
            status, error_message, created_at,
        ),
    )
    connection.commit()
    return int(cursor.lastrowid)


def process_inbound_messages(
    connection: sqlite3.Connection,
    *,
    messages: Iterable[InboundMessage],
    inbox_dir: Path,
    pdf_dir: Path,
    target_folder: str,
    handoff_dir: Path | None = None,
    move_message: Callable[[str, str], str] | None = None,
    scan_id: int | None = None,
    forward_message: Callable[..., str] | None = None,
    file_at_end: bool = True,
) -> dict[str, Any]:
    """Importiert nur MD-relevante Inhalte und kennzeichnet gemischte Mails.

    ``file_at_end``: am Ende die von den Rücklaufregeln übernommenen Dokumente
    im Personaldossier-Ausgang ablegen; ``scan_outlook_inbox`` tut das selbst,
    einmal am Ende des ganzen Scans.
    """
    result: dict[str, Any] = {
        "read": 0,
        "stored": 0,
        "ready": 0,
        "moved": 0,
        "review": 0,
        "ignored": 0,
        "duplicates": 0,
        "feedback_bundles": 0,
        "failed": 0,
        "errors": [],
    }
    inbox_dir.mkdir(parents=True, exist_ok=True)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    handoff_dir = handoff_dir or pdf_dir
    handoff_dir.mkdir(parents=True, exist_ok=True)

    for message in messages:
        result["read"] += 1
        if message.generated_notice:
            result['ignored'] += 1
            continue
        entry_id = str(message.entry_id or "").strip()
        if not entry_id:
            result["failed"] += 1
            result["errors"].append("Outlook-Nachricht ohne EntryID übersprungen.")
            continue
        duplicate = connection.execute(
            """
            SELECT id, status, review_completed_at, target_folder FROM inbound_mail_messages
            WHERE outlook_entry_id = ?
               OR (internet_message_id <> '' AND internet_message_id = ?)
            LIMIT 1
            """,
            (entry_id, message.internet_message_id or ""),
        ).fetchone()
        if not duplicate:
            duplicate = connection.execute(
                """
                SELECT outlook_entry_id AS id FROM ignored_mail_messages
                WHERE outlook_entry_id = ?
                   OR (internet_message_id <> '' AND internet_message_id = ?)
                LIMIT 1
                """,
                (entry_id, message.internet_message_id or ""),
            ).fetchone()
        pending_goals = duplicate and 'status' in duplicate.keys() and duplicate['status']=='review_required' and not duplicate['review_completed_at'] and connection.execute(
            "SELECT 1 FROM inbound_mail_attachments WHERE mail_message_id=? AND status='review_required' AND (lower(original_filename) LIKE '%.docx' OR lower(original_filename) LIKE '%.docm') LIMIT 1", (duplicate['id'],)).fetchone()
        resume = pending_goals or duplicate and 'status' in duplicate.keys() and (
            duplicate['status'] in {'new', 'failed'} or
            duplicate['status'] == 'review_required' and not duplicate['review_completed_at'])
        if duplicate and 'status' in duplicate.keys() and duplicate['status'] == 'ready_to_move':
            mail_scans.record(connection, duplicate['id'], message, scan_id)
            result['ready'] += 1
            _move_registered(connection, duplicate['id'], entry_id, duplicate['target_folder'], move_message, result)
            continue
        if duplicate and not resume:
            if 'status' in duplicate.keys() and duplicate['status'] == 'moved':
                # It is back in the inbox deliberately. Preserve the completed
                # processing and do not move it a second time.
                mail_scans.original_location(connection, duplicate['id'], in_inbox=True)
                connection.execute('UPDATE inbound_mail_messages SET outlook_entry_id=? WHERE id=?', (entry_id, duplicate['id']))
                connection.commit()
            result["duplicates"] += 1
            continue

        received_at = _timestamp(message.received_at)
        created_at = datetime.now().astimezone().isoformat(timespec="seconds")
        attachments = tuple(a for a in message.attachments if not a.is_inline)
        if not resume and not any(_md_hint(a.filename) for a in attachments):
            connection.execute('''INSERT OR IGNORE INTO ignored_mail_messages
                (outlook_entry_id,internet_message_id,ignored_at) VALUES (?,?,?)''',
                (entry_id, message.internet_message_id or '', created_at))
            connection.commit()
            result['ignored'] += 1
            continue
        if resume:
            message_id = duplicate['id']
            connection.execute("UPDATE inbound_mail_messages SET status='new', error_message='' WHERE id=?", (message_id,))
            connection.commit()
        else:
            cursor = connection.execute(
                """
                INSERT INTO inbound_mail_messages (
                    outlook_entry_id, internet_message_id, sender_email, subject,
                    received_at, status, target_folder, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'new', ?, ?, ?)
                """,
                (
                    entry_id, message.internet_message_id or "", message.sender_email,
                    message.subject, received_at, target_folder, created_at, created_at,
                ),
            )
            message_id = int(cursor.lastrowid)
            connection.commit()

        mail_scans.record(connection, message_id, message, scan_id)
        message_dir = inbox_dir / f"mail-{message_id:06d}"
        saved = connection.execute('SELECT * FROM inbound_mail_attachments WHERE mail_message_id=?', (message_id,)).fetchall()
        needs_review = any(a['status']=='review_required' for a in saved)
        contains_probation = any(attachment_role(a.filename) == 'probation' for a in attachments)
        md_relevant = bool(saved)
        foreign_attachments: list[tuple[Any, str, str]] = []

        with TemporaryDirectory(prefix="md-intake-") as temporary:
            temporary_dir = Path(temporary)
            for attachment in attachments:
                filename = Path(attachment.filename or f"Anhang-{attachment.index}").name
                digest = hashlib.sha256(attachment.content).hexdigest()
                if any(a['attachment_index']==attachment.index and a['sha256']==digest for a in saved):
                    continue
                if attachment_role(filename) == 'other':
                    foreign_attachments.append((attachment, filename, digest))
                    continue
                file_kind = _kind(filename)
                hint = _md_hint(filename)
                existing_path = _existing_attachment_path(connection, digest)
                if existing_path:
                    pending_word = connection.execute("SELECT id FROM word_pdf_imports WHERE sha256=? AND status='pending'", (digest,)).fetchone()
                    if pending_word:
                        needs_review = True
                    _insert_attachment(
                        connection,
                        message_id=message_id,
                        index=attachment.index,
                        filename=filename,
                        stored_path=existing_path,
                        digest=digest,
                        file_kind=file_kind,
                        status="duplicate",
                        created_at=created_at,
                        error_message="MD-Datei wurde bereits früher verarbeitet.",
                    )
                    md_relevant = True
                    result["duplicates"] += 1
                    continue

                temporary_path = temporary_dir / f"{attachment.index:02d}"
                temporary_path.write_bytes(attachment.content)
                if file_kind == "md_pdf":
                    try:
                        inspection = inspect_pdf(temporary_path)
                        is_feedback = inspection.data.get("document", "").upper() == "FEEDBACK"
                        from .return_review import available as return_model
                        if is_feedback or (return_model(connection) and inspection.data and inspection.data.get('document','').upper()!='KEIN_MD') or (not inspection.data and (hint or is_word_feedback(inspection.text, filename) or parse_word_pdf_text(inspection.text)['data'].get('document_kind'))):
                            word_id, duplicate = stage_pdf(connection, temporary_path, filename=filename, directory=pdf_dir / 'word_pdf_imports', auto_handoff_dir=handoff_dir)
                            queued = connection.execute('SELECT * FROM word_pdf_imports WHERE id=?', (word_id,)).fetchone()
                            pending = queued['status'] == 'pending'
                            _insert_attachment(connection, message_id=message_id, index=attachment.index,
                                filename=filename, stored_path=queued['stored_path'], digest=digest,
                                file_kind=file_kind, status='review_required' if pending else ('duplicate' if duplicate else 'imported'),
                                created_at=created_at, error_message='Word-PDF in der Prüfwarteschlange.' if pending else 'Word-PDF verarbeitet; Nachweis und Ablage im Personaldossier beim Rücklauf prüfen.')
                            md_relevant = True
                            needs_review = needs_review or pending
                            result['stored'] += 1
                            continue
                        if is_feedback:
                            imported = import_feedback_pdf(
                                connection,
                                path=temporary_path,
                                original_filename=filename,
                                accepted_dir=pdf_dir / "feedback",
                                source_message_id=message_id,
                                received_at=received_at,
                            )
                        else:
                            imported = import_official_pdf(
                                connection,
                                path=temporary_path,
                                original_filename=filename,
                                accepted_dir=pdf_dir,
                                handoff_dir=handoff_dir,
                                received_at=message.received_at,
                            )
                    except Exception as exc:
                        try:
                            has_md_data = bool(inspect_pdf(temporary_path).data)
                        except Exception:
                            has_md_data = False
                        if hint or has_md_data:
                            message_dir.mkdir(parents=True, exist_ok=True)
                            safe_name = secure_filename(filename) or f"Anhang-{attachment.index}"
                            stored_path = message_dir / f"{attachment.index:02d}_{safe_name}"
                            shutil.move(str(temporary_path), str(stored_path))
                            _insert_attachment(
                                connection,
                                message_id=message_id,
                                index=attachment.index,
                                filename=filename,
                                stored_path=str(stored_path),
                                digest=digest,
                                file_kind=file_kind,
                                status="review_required",
                                created_at=created_at,
                                error_message=str(exc),
                            )
                            md_relevant = True
                            needs_review = True
                            result["stored"] += 1
                        else:
                            foreign_attachments.append((attachment, filename, digest))
                    else:
                        if is_feedback:
                            stored_path = imported["stored_path"]
                        else:
                            document = connection.execute(
                                "SELECT stored_path FROM official_documents WHERE id = ?",
                                (imported["document_id"],),
                            ).fetchone()
                            stored_path = document["stored_path"]
                        _insert_attachment(
                            connection,
                            message_id=message_id,
                            index=attachment.index,
                            filename=filename,
                            stored_path=stored_path,
                            digest=digest,
                            file_kind=file_kind,
                            status="imported",
                            created_at=created_at,
                        )
                        if not is_feedback:
                            connection.execute(
                                """
                                UPDATE inbound_mail_attachments
                                SET official_document_id = ?
                                WHERE mail_message_id = ? AND attachment_index = ?
                                """,
                                (imported["document_id"], message_id, attachment.index),
                            )
                        connection.commit()
                        md_relevant = True
                        result["stored"] += 1
                elif hint:
                    message_dir.mkdir(parents=True, exist_ok=True)
                    safe_name = secure_filename(filename) or f"Anhang-{attachment.index}"
                    stored_path = message_dir / f"{attachment.index:02d}_{safe_name}"
                    shutil.move(str(temporary_path), str(stored_path))
                    _insert_attachment(
                        connection,
                        message_id=message_id,
                        index=attachment.index,
                        filename=filename,
                        stored_path=str(stored_path),
                        digest=digest,
                        file_kind=file_kind,
                        status="review_required",
                        created_at=created_at,
                        error_message="MD-bezogene, aber nicht automatisch verarbeitbare Datei.",
                    )
                    md_relevant = True
                    needs_review = True
                    result["stored"] += 1
                else:
                    foreign_attachments.append((attachment, filename, digest))

        # Feedbacks bleiben bis zur manuellen Bündelung ausschliesslich im Projekt.
        if not md_relevant:
            connection.execute("DELETE FROM inbound_mail_messages WHERE id = ?", (message_id,))
            connection.execute(
                """
                INSERT OR IGNORE INTO ignored_mail_messages (
                    outlook_entry_id, internet_message_id, ignored_at
                ) VALUES (?, ?, ?)
                """,
                (entry_id, message.internet_message_id or "", created_at),
            )
            connection.commit()
            if message_dir.exists():
                shutil.rmtree(message_dir)
            result["ignored"] += 1
            continue

        for attachment, filename, digest in foreign_attachments:
            _insert_attachment(
                connection,
                message_id=message_id,
                index=attachment.index,
                filename=filename,
                stored_path="",
                digest=digest,
                file_kind="other",
                status="review_required",
                created_at=created_at,
                error_message=(
                    "Fremdanlage nicht gespeichert. Bitte diesen Anhang in Outlook prüfen und wie üblich bearbeiten. "
                    "Den Stand der MD-Unterlagen separat beachten."
                ),
            )
            needs_review = True

        from .mail_goals import process_word_goals
        process_word_goals(connection, message_id)
        processed = connection.execute('SELECT status FROM inbound_mail_attachments WHERE mail_message_id=?', (message_id,)).fetchall()
        if processed:
            needs_review = any(a['status']=='review_required' for a in processed) or bool(connection.execute(
                "SELECT 1 FROM inbound_mail_attachments a JOIN word_pdf_imports w ON w.sha256=a.sha256 WHERE a.mail_message_id=? AND w.status='pending' LIMIT 1", (message_id,)).fetchone())
        # The mail text is for subsequent reading only. It creates no HR task
        # and cannot hold up an otherwise processed message.
        notice_ready = mail_forwards.submit(connection, message_id, message=message, callback=forward_message) if mail_forwards.available(connection) else None
        if notice_ready is None and (needs_review or contains_probation):
            # Legacy databases are still readable without activating a second
            # workflow. Production startup installs the additive migration.
            message_status = 'review_required'
            result['review'] += 1
        elif notice_ready is False:
            notice = mail_forwards.get(connection, message_id)
            uncertain = notice['status'] in ('processing','uncertain')
            message_status = 'review_required' if uncertain else 'failed'
            connection.execute('UPDATE inbound_mail_messages SET error_message=? WHERE id=?',
                (('Hinweismail: Versandausgang unklar. Vor erneutem Versand in Outlook prüfen. ' if uncertain else
                  'Hinweis zur Weiterbearbeitung konnte nicht gesendet werden. ') + notice['error_message'], message_id))
            result["review"] += 1
            result['failed'] += 1
            result['errors'].append('Hinweis zur Weiterbearbeitung konnte nicht abschliessend an Outlook übergeben werden: '+notice['error_message'])
        else:
            # Secured exceptions remain in the document queue. Mail movement is
            # independent of their later resolution after the required notice.
            message_status = "ready_to_move"
            result["ready"] += 1
        connection.execute(
            """
            UPDATE inbound_mail_messages
            SET status = ?, contains_probation = ?, updated_at = ?
            WHERE id = ?
            """,
            (message_status, int(contains_probation), created_at, message_id),
        )
        connection.commit()
        if message_status == "ready_to_move" and move_message is not None:
            _move_registered(connection, message_id, entry_id, target_folder, move_message, result)
    if file_at_end:
        _file_taken_over(connection, handoff_dir, result)
    return result


def _file_taken_over(connection, handoff_dir, result) -> None:
    """Ablage der übernommenen Dokumente am Ende des Einlesevorgangs (nie je Datei)."""
    from . import return_decisions
    filing = return_decisions.file_pending(connection, handoff_dir)
    if filing['interrupted'] and not filing['technical']:
        result['errors'].append('Personaldossier-Ausgang nicht erreichbar. Übernommene Dokumente werden später abgelegt.')


def scan_outlook_inbox(
    connection: sqlite3.Connection,
    *,
    mailbox_name: str,
    target_folder: str,
    inbox_dir: Path,
    pdf_dir: Path,
    handoff_dir: Path,
    adapter: OutlookInboxAdapter | None = None,
    recipient_email: str = '',
) -> dict[str, Any]:
    outlook = adapter or OutlookInboxAdapter()
    scan_id = mail_scans.start(connection)
    try:
        messages = outlook.read_messages(mailbox_name=mailbox_name)
    except Exception as exc:
        mail_scans.finish(connection, scan_id, {}, str(exc))
        raise
    result = {key: 0 for key in ('read','stored','ready','moved','review','ignored','duplicates','feedback_bundles','failed')}
    result['errors'] = []
    for message in messages:
        try:
            part = process_inbound_messages(connection, messages=[message], inbox_dir=inbox_dir,
                pdf_dir=pdf_dir, handoff_dir=handoff_dir, target_folder=target_folder,
                scan_id=scan_id, file_at_end=False,
                forward_message=(lambda **kwargs: outlook.forward_for_processing(mailbox_name=mailbox_name,
                    recipient_email=recipient_email, **kwargs)) if hasattr(outlook, 'forward_for_processing') else None,
                move_message=lambda entry_id, folder: outlook.move_message(mailbox_name=mailbox_name, entry_id=entry_id, target_folder=folder))
            for key,value in part.items():
                if key == 'errors': result[key].extend(value)
                else: result[key] += value
        except Exception as exc:
            connection.rollback()
            connection.execute("UPDATE inbound_mail_messages SET status='failed',error_message=? WHERE outlook_entry_id=? AND status='new'",(str(exc),message.entry_id))
            connection.commit()
            result['read'] += 1
            result['failed'] += 1
            result['errors'].append(f'«{message.subject}»: {exc}. Bereits gespeicherte Anhänge bleiben erhalten; Verarbeitung erneut versuchen.')
    _file_taken_over(connection, handoff_dir, result)
    read_errors = getattr(outlook, "read_errors", [])
    result["failed"] += len(read_errors)
    result["errors"].extend(read_errors)
    mail_scans.finish(connection, scan_id, result)
    return result


def resolve_inbound_message(
    connection: sqlite3.Connection,
    *,
    message_id: int,
    mailbox_name: str,
    target_folder: str,
    adapter: OutlookInboxAdapter | None = None,
    review_note: str = "",
) -> dict[str, Any]:
    message = connection.execute(
        "SELECT * FROM inbound_mail_messages WHERE id = ?", (message_id,)
    ).fetchone()
    if not message:
        raise LookupError("Die Outlook-Nachricht wurde nicht gefunden.")
    notice = mail_forwards.get(connection, message_id)
    if notice and notice['status'] != 'submitted':
        raise ValueError('Zuerst die Weitergabe ans HR-Postfach abschliessen oder ihren unklaren Ausgang in Outlook prüfen.')
    if message["status"] == "review_required":
        pending_word = connection.execute("""SELECT w.id FROM word_pdf_imports w
            JOIN inbound_mail_attachments a ON a.sha256=w.sha256
            WHERE a.mail_message_id=? AND w.status='pending' AND NOT EXISTS (SELECT 1 FROM workflow_pdf_state s WHERE s.import_id=w.id AND s.dismissed=1) LIMIT 1""", (message_id,)).fetchone()
        if pending_word:
            raise ValueError('Bitte zuerst die offene Word-PDF-Prüfung abschliessen.')
        if message["review_completed_at"]:
            raise ValueError("Diese Outlook-Nachricht ist bereits erledigt.")
        timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
        connection.execute(
            """
            UPDATE inbound_mail_messages
            SET review_completed_at = ?, review_note = ?, error_message = '', updated_at = ?
            WHERE id = ?
            """,
            (timestamp, review_note.strip(), timestamp, message_id),
        )
        connection.commit()
        return {"id": message_id, "status": "review_completed"}
    if message["status"] not in {"review_required", "ready_to_move", "failed"}:
        raise ValueError("Diese Outlook-Nachricht ist bereits erledigt.")
    outlook = adapter or OutlookInboxAdapter()
    new_entry_id = outlook.move_message(
        mailbox_name=mailbox_name,
        entry_id=message["outlook_entry_id"],
        target_folder=target_folder,
    )
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    connection.execute(
        """
        UPDATE inbound_mail_messages
        SET outlook_entry_id = ?, status = 'moved', error_message = '', updated_at = ?
        WHERE id = ?
        """,
        (new_entry_id or message["outlook_entry_id"], timestamp, message_id),
    )
    mail_scans.original_location(connection, message_id, in_inbox=False)
    connection.commit()
    return {"id": message_id, "status": "moved", "target_folder": target_folder}


def attachment_progress(connection, attachment):
    item=dict(attachment)
    item.update(progress='Prüfung erforderlich; noch keine Ablage im Personaldossier', next_step='Original prüfen. Bei Unklarheit Rückfrage halten; erst nach Klärung die Mailprüfung abschliessen.', case_id='', cycle_id=None, original_available=bool(item['stored_path'] and Path(item['stored_path']).is_file()))
    from . import word_returns
    if word_returns.available(connection):
        predecessor = connection.execute('SELECT * FROM hr_word_returns WHERE sha256=?', (item['sha256'],)).fetchone()
        if predecessor:
            item['word_return_id'] = predecessor['id']
            part = connection.execute('SELECT * FROM hr_resolved_obligations WHERE id=?', (predecessor['obligation_id'],)).fetchone()
            state = dict(part) if part else {}
            if part:
                word_returns.decorate(connection, state)
            item.update(progress=word_returns.LABEL if state.get('word_only') else 'Word als Ergänzung gesichert; PDF-Stand beim Rückblick prüfen.' if part else 'Word-Rückblick gesichert – Zuordnung offen',
                        next_step='Word-Eingänge öffnen und Gesprächszuordnung prüfen. Word erfüllt keinen PDF-Rücklauf.')
            return item
    notice = mail_forwards.get(connection, item.get('mail_message_id'))
    word = connection.execute('SELECT id FROM word_pdf_imports WHERE sha256=?', (item['sha256'],)).fetchone()
    if attachment_role(item['original_filename']) == 'probation' and word and mail_forwards.external(connection, word['id']):
        item.update(progress='Zur vollständigen Probezeitbearbeitung ans HR-Postfach übergeben; keine Ablage im Personaldossier in der App',
                    next_step='Die weitere Klärung und allfällige Nachforderung liegen bei der Postfachbetreuung.')
        return item
    if not item['stored_path'] and item.get('file_kind') == 'other':
        item.update(progress='Fremdanlage ans HR-Postfach zur Prüfung übergeben; keine Ablage im Personaldossier' if notice and notice['status']=='submitted' else 'Fremdanlage: Weitergabe ans HR-Postfach noch offen; keine Ablage im Personaldossier',
            next_step='Die Postfachbetreuung prüft diesen Anhang in der Hinweismail.' if notice and notice['status']=='submitted' else 'Weitergabe beim Postfacheingang prüfen. Original in Outlook verfügbar.')
        return item
    from webapp.migrations import available
    if available(connection):
        source=connection.execute('SELECT id FROM hr_goal_sources WHERE sha256=?',(item['sha256'],)).fetchone()
        if source:
            from .goal_queries import source_state,LABELS
            item.update(goal_source_id=source['id'],progress=LABELS[source_state(connection,source['id'])],
                next_step='Vorjahresziele direkt öffnen. Die Mailablage ist davon unabhängig.')
            return item
    word=connection.execute('SELECT w.*, COALESCE(s.dismissed,0) AS dismissed FROM word_pdf_imports w LEFT JOIN workflow_pdf_state s ON s.import_id=w.id WHERE w.sha256=?',(item['sha256'],)).fetchone()
    if word and word['dismissed'] and json.loads(word['reviewed_json'] or '{}').get('_intake',{}).get('classification')=='not_md':
        item.update(word_pdf_import_id=word['id'],progress='Kein MD-Dokument – ausgeschlossen',
            next_step='Dieser Anhang blockiert keine weiteren MD-Schritte. Die übrigen Anhänge und allfällige Mailanliegen separat prüfen. Das Original bleibt erhalten.')
        return item
    doc=connection.execute('SELECT * FROM official_documents WHERE id=? OR sha256=? ORDER BY id DESC LIMIT 1',(word['official_document_id'] if word else item.get('official_document_id'),item['sha256'])).fetchone()
    if doc:
        item.update(case_id=doc['case_id'],cycle_id=doc['cycle_id'])
        from . import return_review
        if return_review.available(connection) and connection.execute('SELECT 1 FROM hr_return_reviews WHERE document_id=?',(doc['id'],)).fetchone():
            state=return_review.view(connection,doc['id'],include_history=False)
            item.update(return_document_id=doc['id'],progress='Angaben übernommen · '+return_review.next_action(state),
                next_step='Rücklauf öffnen: Scan und getrennten Stand der Ablage weiterbearbeiten.')
            if state['mark'] and return_review.next_action(state)!=state['mark']:item['progress']+=' · '+state['mark']
            if state['locally_staged']:item['progress']+=' · im Personaldossier-Ausgang abgelegt'
            if state['external_open']:item['progress']+=' · externe Klärung offen'
            return item
        status=doc['handoff_status']
        item['progress']={'staged':'Kopie im Personaldossier-Ausgang abgelegt; Original im Projekt','waiting_scan':'Original im Projekt; Scan ausstehend, noch keine Ablage im Personaldossier','needs_signature_check':'Angaben übernommen; Ablage im Personaldossier noch offen','not_applicable':'Original im Projekt; keine weitere Übergabe dieses Dokuments vorgesehen'}.get(status,status)
        item['next_step']={'staged':'Keine erneute Ablage. Bei Fehlern bereits erfolgte Dossierverarbeitung separat klären.','waiting_scan':'Rückblick D/E: unterschriebenen Scan anfordern, zuordnen und Unterschriften prüfen.','needs_signature_check':'Akte öffnen und Ablage im Personaldossier erneut versuchen; bei falschen Angaben zuerst korrigiertes PDF einlesen.','not_applicable':'Kein weiterer Ablageschritt für dieses Dokument.'}.get(status,'Akte öffnen.')
    elif word:
        item['word_pdf_import_id']=word['id']
        if word['dismissed']:
            item.update(progress='zurückgestellt; Original im Projekt, keine Ablage im Personaldossier',next_step='Bei Bedarf Prüfung wieder öffnen. Sonst Mailprüfung nach Bearbeitung aller übrigen Anhänge abschliessen.')
        elif word['status']=='pending':
            item.update(progress='Original im Projekt; PDF-Prüfung offen, keine Ablage im Personaldossier',next_step='PDF-Prüfung öffnen: Person/Anstellung, Zeitraum und Angaben vergleichen. OK: übernehmen. Nicht OK: Entwurf und Rückfrage oder zurückstellen.')
        elif word['status']=='historical':
            item.update(progress='Als Vorjahresziele im Projekt gespeichert; keine Ablage im Personaldossier',next_step='Keine weitere Ablage. Ziele stehen für neue Word-Unterlagen bereit.')
        else:
            feedback=connection.execute('SELECT bundle_id FROM word_feedback_submissions WHERE import_id=?',(word['id'],)).fetchone()
            if feedback:
                item.update(progress='Feedback-Sammel-PDF im Personaldossier-Ausgang abgelegt; Original im Projekt' if feedback['bundle_id'] else 'Feedback in Projektsammlung; noch keine Ablage im Personaldossier',next_step='Keine erneute Ablage.' if feedback['bundle_id'] else 'Unter Feedbacks die Sammlung prüfen und manuell zusammenführen.')
            else:
                item.update(progress='Dublette; keine zusätzliche Ablage',next_step='Bereits vorhandene Verarbeitung prüfen; nicht erneut ablegen.')
    elif item['stored_path'] and Path(item['original_filename']).suffix.lower() in {'.docx', '.docm'}:
        if item['status']=='review_required' and item['error_message'].startswith('Teilweise übernommen:'):
            item.update(progress=item['error_message'], next_step='Lesbare Ziele stehen bereits für den Rückblick bereit. Nur die genannten Stellen im Original prüfen und nötigenfalls im neu erzeugten Rückblick ergänzen. Ergebnis der Klärung festhalten und Mailprüfung abschliessen; diese Aktion verschiebt keine Mail.')
        elif item['status'] in ('imported','duplicate'):
            item.update(progress=item['error_message'] or 'Vorjahresziele aus Word bereits übernommen; keine Ablage im Personaldossier.', next_step='Die betroffenen Rückblicke gehen über Versand → Aktualisierte Rückblicke. Der Scan verschickt keine Formulare.')
        else:
            item.update(progress='Vorjahresziele aus Word noch nicht übernommen: '+item['error_message'], next_step='Zuordnung bzw. Quelle klären. Bei fehlendem Zieljahr über Stammdaten → Vorjahresziele importieren. Danach Postfach erneut prüfen; nicht bloss die Mailprüfung als erledigt markieren.')
    elif not item['stored_path']:
        item.update(progress='Fremdanlage nicht im Projekt gespeichert; keine Ablage im Personaldossier',next_step='In Outlook öffnen und ausserhalb des MD-Prozesses bearbeiten. Danach Mailprüfung als erledigt markieren.')
    if item['stored_path'] and Path(item['original_filename']).suffix.lower() in {'.docx', '.docm'}:
        source = connection.execute('SELECT * FROM legacy_form_imports WHERE sha256=?', (item['sha256'],)).fetchone()
        if source:
            item['goal_cases'] = [dict(row) for row in connection.execute("""
                SELECT dc.case_id,dc.cycle_id,dc.manager_pn,e.first_name,e.last_name,dc.employment_assignment
                FROM dialog_cases dc JOIN cycles c ON c.id=dc.cycle_id JOIN employees e ON e.pn=dc.employee_pn
                WHERE dc.active=1 AND dc.employee_pn=? AND dc.employment_assignment=? AND c.review_year=?
                  AND COALESCE(NULLIF(dc.official_scope,''),dc.suggested_scope) IN ('full','review_only')
                ORDER BY dc.case_id""", (source['employee_pn'],source['assignment_number'],source['goal_year']))]
    return item


def mail_inbox_overview(
    connection: sqlite3.Connection,
    *,
    page: int = 1,
    query: str = "",
    status: str = "",
    per_page: int = 50,
) -> dict[str, Any]:
    page = max(1, page)
    where: list[str] = []
    params: list[Any] = []
    query = query.strip()
    if query:
        where.append("(m.sender_email LIKE ? OR m.subject LIKE ?)")
        params.extend((f"%{query}%", f"%{query}%"))
    if status == "review_completed":
        where.append("m.status = 'review_required' AND m.review_completed_at <> ''")
    elif status == "review_required":
        where.append("m.status = 'review_required' AND m.review_completed_at = ''")
    elif status == 'open':
        where.append("((m.status='review_required' AND m.review_completed_at='') OR m.status IN ('new','failed','ready_to_move'))")
    elif status in STATUS_LABELS:
        where.append("m.status = ?")
        params.append(status)
    condition = "WHERE " + " AND ".join(where) if where else ""
    total = connection.execute(
        f"SELECT COUNT(*) AS count FROM inbound_mail_messages m {condition}", params
    ).fetchone()["count"]
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    message_rows = connection.execute(
        f"""
        SELECT m.*,
               COUNT(a.id) AS attachment_count,
               SUM(CASE WHEN a.status = 'review_required' THEN 1 ELSE 0 END) AS review_count
        FROM inbound_mail_messages m
        LEFT JOIN inbound_mail_attachments a ON a.mail_message_id = m.id
        {condition}
        GROUP BY m.id
        ORDER BY m.received_at DESC, m.id DESC
        LIMIT ? OFFSET ?
        """,
        (*params, per_page, (page - 1) * per_page),
    ).fetchall()
    messages: list[dict[str, Any]] = []
    for row in message_rows:
        item = dict(row)
        if item["status"] == "review_required" and item["review_completed_at"]:
            item["status"] = "review_completed"
        item["status_label"] = STATUS_LABELS.get(item["status"], item["status"])
        item['forward'] = mail_forwards.get(connection, item['id'])
        item["attachments"] = [
            attachment_progress(connection, attachment)
            for attachment in connection.execute(
                """
                SELECT a.*, w.id AS word_pdf_import_id FROM inbound_mail_attachments a
                LEFT JOIN word_pdf_imports w ON w.sha256=a.sha256
                WHERE a.mail_message_id = ? ORDER BY a.attachment_index
                """,
                (item["id"],),
            ).fetchall()
        ]
        messages.append(item)
    counts: dict[str, int] = {}
    for row in connection.execute(
        "SELECT status, review_completed_at FROM inbound_mail_messages"
    ).fetchall():
        row_status = (
            "review_completed"
            if row["status"] == "review_required" and row["review_completed_at"]
            else row["status"]
        )
        counts[row_status] = counts.get(row_status, 0) + 1
    return {
        "mail_messages": messages,
        "mail_status_counts": counts,
        "mail_total": total,
        "mail_page": page,
        "mail_pages": pages,
        "mail_query": query,
        "selected_mail_status": status,
        "mail_status_labels": STATUS_LABELS,
    }
