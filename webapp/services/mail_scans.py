"""Persistent scan receipts and a bounded reading list, separate from case work."""
import json
from datetime import datetime

from .mail_content import preview_text


def available(db):
    return db is not None and bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_mail_scans'"
    ).fetchone())


def start(db):
    if not available(db):
        return None
    cursor = db.execute('INSERT INTO hr_mail_scans(started_at) VALUES (?)',
                        (datetime.now().astimezone().isoformat(timespec='seconds'),))
    db.commit()
    return cursor.lastrowid


def finish(db, scan_id, result, error=''):
    if scan_id is None:
        return
    db.execute('UPDATE hr_mail_scans SET finished_at=?,result_json=?,error_message=? WHERE id=?',
               (datetime.now().astimezone().isoformat(timespec='seconds'),
                json.dumps(result, ensure_ascii=False), error, scan_id))
    db.commit()


def record(db, message_id, message, scan_id=None):
    if not available(db):
        return
    if scan_id is not None:
        db.execute('INSERT OR IGNORE INTO hr_mail_scan_messages VALUES (?,?)', (scan_id, message_id))
    db.execute('''INSERT INTO hr_mail_texts(message_id,body_text,preview_text,read_error)
        VALUES (?,?,?,?) ON CONFLICT(message_id) DO NOTHING''',
        (message_id, message.body_text, preview_text(message.body_text or ''), message.body_read_error))
    db.commit()


def original_location(db, message_id, *, in_inbox):
    if available(db):
        db.execute('UPDATE hr_mail_texts SET original_inbox=? WHERE message_id=?', (int(in_inbox), message_id))


def overview(db, *, scan_id=None, page=1, per_page=25, before=None):
    scans = [dict(r) for r in db.execute(
        'SELECT * FROM hr_mail_scans WHERE (? IS NULL OR id<?) ORDER BY id DESC LIMIT 50', (before, before))]
    selected = scan_id if scan_id is not None else scans[0]['id'] if scans else None
    if selected is None:
        return dict(scans=scans, scan=None, scan_messages=[], scan_page=1, scan_pages=1, scan_total=0)
    scan = db.execute('SELECT * FROM hr_mail_scans WHERE id=?', (selected,)).fetchone()
    if not scan:
        raise ValueError('Scanlauf nicht gefunden.')
    scan = dict(scan)
    scan['result'] = json.loads(scan['result_json'])
    total = db.execute('SELECT COUNT(*) FROM hr_mail_scan_messages WHERE scan_id=?', (selected,)).fetchone()[0]
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(1, page), pages)
    messages = []
    from .mail_intake import attachment_progress, STATUS_LABELS
    for row in db.execute('''SELECT m.*,t.body_text,t.preview_text,t.read_error,t.original_inbox FROM hr_mail_scan_messages s
        JOIN inbound_mail_messages m ON m.id=s.message_id LEFT JOIN hr_mail_texts t ON t.message_id=m.id
        WHERE s.scan_id=? ORDER BY m.received_at,m.id LIMIT ? OFFSET ?''',
        (selected, per_page, (page - 1) * per_page)):
        item = dict(row)
        if item['status'] == 'review_required' and item['review_completed_at']:
            item['status'] = 'review_completed'
        item['status_label'] = STATUS_LABELS.get(item['status'], item['status'])
        item['original_location'] = ('Posteingang' if item['original_inbox'] or item['status'] != 'moved' else item['target_folder'])
        item['attachments'] = [attachment_progress(db, a) for a in db.execute(
            'SELECT * FROM inbound_mail_attachments WHERE mail_message_id=? ORDER BY attachment_index', (item['id'],))]
        from .mail_forwards import get
        item['forward'] = get(db, item['id'])
        messages.append(item)
    return dict(scans=scans, scan=scan, scan_messages=messages, scan_page=page, scan_pages=pages, scan_total=total)
