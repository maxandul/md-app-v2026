"""One durable processing notice per original; Outlook submission is a separate step."""
import json
import uuid
from datetime import datetime

from webapp.adapters.outlook import ForwardNotSubmittedError
from .mail_content import attachment_role


def stamp():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_mail_forwards'").fetchone())


def get(db, message_id):
    if not available(db):
        return None
    row = db.execute('SELECT * FROM hr_mail_forwards WHERE message_id=?', (message_id,)).fetchone()
    return dict(row) if row else None


def external(db, import_id):
    if not available(db):
        return False
    return bool(db.execute('SELECT 1 FROM hr_external_probation_imports WHERE import_id=?', (import_id,)).fetchone())


def reserved(db, import_id):
    if not available(db):
        return False
    return bool(db.execute('''SELECT 1 FROM hr_mail_forwards f,json_each(f.external_imports_json) i
        WHERE i.value=? AND f.status IN ('prepared','processing','uncertain')''', (import_id,)).fetchone())


def probation_note(db, attachment):
    """Read the committed outcome for exactly this file, never infer RPA success."""
    item = db.execute('SELECT * FROM word_pdf_imports WHERE sha256=?', (attachment['sha256'],)).fetchone()
    name = attachment['original_filename']
    if not item:
        return (f'{name} wurde noch nicht dem Roboter übergeben. '
                f"{attachment['error_message'] or 'Dokumentformat oder Zuordnung muss geprüft werden.'} "
                'Die zuständige Person klärt die Dossierablage in der MD-App. '
                'Bitte den separaten Probezeitprozess weiterführen und das Dokument nicht zusätzlich ablegen.', None)
    parsed = json.loads(item['parsed_json'])
    data = parsed.get('data', {})
    reasons = list(parsed.get('automation', {}).get('reasons', []))
    if data.get('employment_continues') not in ('ja','nein') and data.get('conducted') != 'nein':
        reasons.append('Anstellungsentscheid fehlt oder ist nicht eindeutig lesbar.')
    conflict = parsed.get('form_name_pn_conflict')
    if conflict and data.get('probation') == 'ja' and not item['official_document_id'] and not item['reviewed_json']:
        note = (f"Im Formular {name} steht {conflict['name']}. Die angegebene Personalnummer "
                f"{conflict['pn']} gehört laut Stammdaten zu {conflict['pn_name']}, einer anderen Person. "
                'Das Dokument wurde nicht ins Personaldossier abgelegt. Bitte kläre im Probezeitprozess, '
                'wer gemeint ist, oder fordere bei der Führungskraft das korrigierte Formular an. '
                'Die weitere Bearbeitung liegt bei dir.')
        return note + (' Weitere Befunde: ' + ' '.join(dict.fromkeys(reasons)) if reasons else ''), item['id']
    if item['official_document_id']:
        handoff = db.execute('SELECT * FROM hr_return_handoffs WHERE document_id=?', (item['official_document_id'],)).fetchone()
        if handoff and handoff['status'] == 'staged':
            return (f'{name} wurde dem Roboter zur Ablage ins Personaldossier übergeben. '
                    'Bitte den separaten Probezeitprozess weiterführen. Eine zusätzliche manuelle Dossierablage ist nicht nötig.', None)
        if handoff and handoff['status'] in ('processing','uncertain'):
            return (f'Die Übergabe von {name} konnte nicht bestätigt werden. '
                    f"{handoff['error_message']} Die zuständige Person prüft dies in der MD-App. "
                    'Bitte den separaten Probezeitprozess weiterführen und das Dokument nicht zusätzlich ablegen.', None)
        from .return_review import view
        state = view(db, item['official_document_id'], include_history=False)
        reasons.append(state['signature_label'] if not state['signature_ready'] else 'Dossierübergabe noch offen.')
    else:
        reasons.extend(parsed.get('identity_conflicts', []))
        reasons.extend(parsed.get('validation', {}).get('reasons', []))
        if not reasons:
            reasons.append('Dokumentprüfung und eindeutige Zuordnung in der MD-App noch offen.')
    return (f'{name} wurde noch nicht dem Roboter übergeben. ' + ' '.join(dict.fromkeys(reasons)) +
            ' Die zuständige Person klärt die Dossierablage in der MD-App. '
            'Bitte den separaten Probezeitprozess weiterführen und das Dokument nicht zusätzlich ablegen.', None)


def prepare(db, message_id):
    prior = get(db, message_id)
    if prior and prior['status'] != 'failed':
        return prior
    message = db.execute('SELECT * FROM inbound_mail_messages WHERE id=?', (message_id,)).fetchone()
    selected, notes, imports = [], [], []
    for attachment in db.execute('SELECT * FROM inbound_mail_attachments WHERE mail_message_id=? ORDER BY attachment_index', (message_id,)):
        role = attachment_role(attachment['original_filename'])
        if role == 'regular':
            continue
        selected.append({'index':attachment['attachment_index'], 'name':attachment['original_filename'], 'sha256':attachment['sha256']})
        if role == 'probation':
            note, import_id = probation_note(db, attachment)
            notes.append(note)
            if import_id:
                imports.append(import_id)
        else:
            notes.append(f"Bitte prüfe den weiteren Anhang {attachment['original_filename']} und bearbeite ihn wie üblich.")
    if not selected:
        return None
    body = (f"Absender der Originalmail: {message['sender_email']}\n"
            f"Originalbetreff: {message['subject']}\nEingang: {message['received_at']}\n\n" +
            '\n\n'.join(notes) + '\n\nDie übrigen MD-Unterlagen werden in der MD-App bearbeitet.')
    with db:
        db.execute('''INSERT INTO hr_mail_forwards(message_id,token,status,subject,body_text,attachments_json,
            external_imports_json,created_at) VALUES (?,?,'prepared',?,?,?,?,?)
            ON CONFLICT(message_id) DO UPDATE SET body_text=excluded.body_text,
                attachments_json=excluded.attachments_json,external_imports_json=excluded.external_imports_json''',
            (message_id, uuid.uuid4().hex, 'MD: Anhänge zur Weiterbearbeitung – '+message['subject'],
             body, json.dumps(selected, ensure_ascii=False), json.dumps(imports), stamp()))
    return get(db, message_id)


def finish_submission(db, message_id, *, outlook_entry_id='', note=''):
    """Atomically finish the notice and relinquish only the named identity conflicts."""
    from .hr_workflow import advance_pdf
    row = get(db, message_id)
    with db:
        db.execute("UPDATE hr_mail_forwards SET status='submitted',outlook_entry_id=?,submitted_at=?,error_message='',resolution_note=? WHERE message_id=?",
                   (outlook_entry_id, stamp(), note, message_id))
        for import_id in json.loads(row['external_imports_json']):
            if external(db, import_id):
                continue
            item = db.execute('SELECT status,official_document_id,reviewed_json FROM word_pdf_imports WHERE id=?', (import_id,)).fetchone()
            if item['status'] != 'pending' or item['official_document_id'] or item['reviewed_json']:
                continue
            db.execute('INSERT OR IGNORE INTO hr_external_probation_imports VALUES (?,?,?)', (import_id, message_id, stamp()))
            advance_pdf(db, import_id, dismissed=1, reason='Vollständig an die Postfachbetreuung zur externen Probezeitbearbeitung übergeben.')


def submit(db, message_id, *, message, callback):
    row = prepare(db, message_id)
    if not row or row['status'] == 'submitted':
        return True
    if row['status'] in ('processing','uncertain'):
        return False
    if callback is None:
        with db:
            db.execute("UPDATE hr_mail_forwards SET status='failed',error_message=? WHERE message_id=?",
                       ('Hinweis konnte nicht gesendet werden: Outlook-Weiterleitung ist nicht verfügbar.', message_id))
        return False
    selected = json.loads(row['attachments_json'])
    import hashlib
    attachments = {a.index:a for a in message.attachments}
    if any(s['index'] not in attachments or attachments[s['index']].filename != s['name'] or
           hashlib.sha256(attachments[s['index']].content).hexdigest() != s['sha256'] for s in selected):
        with db:
            db.execute("UPDATE hr_mail_forwards SET status='failed',error_message=? WHERE message_id=?",
                       ('Anhänge im Original haben sich geändert. Weitergabe in Outlook prüfen.', message_id))
        return False
    with db:
        changed = db.execute("UPDATE hr_mail_forwards SET status='processing',error_message='' WHERE message_id=? AND status IN ('prepared','failed')", (message_id,)).rowcount
    if not changed:
        return False
    try:
        entry_id = callback(entry_id=message.entry_id, subject=row['subject'], body_text=row['body_text'],
                            attachment_indices=[s['index'] for s in selected], attachment_manifest=selected, token=row['token'])
    except Exception as exc:
        with db:
            db.execute('UPDATE hr_mail_forwards SET status=?,error_message=? WHERE message_id=?',
                       ('failed' if isinstance(exc, ForwardNotSubmittedError) else 'uncertain', str(exc), message_id))
        return False
    finish_submission(db, message_id, outlook_entry_id=entry_id or '')
    return True


def reconcile(db, message_id, *, submitted, note):
    row = get(db, message_id)
    if not row or row['status'] not in ('prepared','failed','processing','uncertain') or not note.strip():
        raise ValueError('Bitte die noch offene Weitergabe in Outlook prüfen und das Ergebnis festhalten.')
    if submitted:
        finish_submission(db, message_id, note=note.strip())
        with db:
            db.execute("UPDATE inbound_mail_messages SET status='ready_to_move',error_message='' WHERE id=? AND status<>'moved'", (message_id,))
    else:
        with db:
            db.execute("UPDATE hr_mail_forwards SET status='failed',error_message='',resolution_note=? WHERE message_id=?", (note.strip(), message_id))
            db.execute("UPDATE inbound_mail_messages SET status='failed',error_message=? WHERE id=?", ('Weiterleitung nach geprüfter Nichtübergabe erneut versuchen.', message_id))
