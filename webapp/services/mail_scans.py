"""Persistent scan receipts and a bounded reading list, separate from case work."""
import json
import re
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


# Words that usually carry a request in a short mail text. Display only: the result decides
# whether a mail is shown open or folded away, never a case decision, deadline or reminder.
REQUEST_WORDS = re.compile(r'bitte|frist|verläng|verlaeng|termin|frage|nachreich|später|spaeter|fehlt|korrigier|'
                           r'änder|aender|dringend|kannst|könnt|koennt|wäre|waere|brauch|problem|leider|rückmeld|rueckmeld',
                           re.IGNORECASE)


def text_needs_reading(preview):
    """True when the text is more than a short note about the attachment."""
    text = (preview or '').strip()
    if not text:
        return False
    return '?' in text or '\n\n' in text or len(text.split()) > 30 or bool(REQUEST_WORDS.search(text))


def needs_reading(item, forward=None):
    """A mail stays open when HR has to read or decide something; the rest is processed.

    An unreadable text counts as to read: only the original in Outlook shows whether it asks something.
    """
    if item['status'] in ('new', 'failed', 'ready_to_move'):
        return True
    if item['status'] == 'review_required' and not item['review_completed_at']:
        return True
    if forward and forward['status'] != 'submitted':
        return True
    if item['has_text'] and item['body_text'] is None and item['status'] != 'ignored':
        return True
    return text_needs_reading(item['preview_text'])


def overview(db, *, scan_id=None, page=1, per_page=25, before=None):
    scans = [dict(r) for r in db.execute(
        'SELECT * FROM hr_mail_scans WHERE (? IS NULL OR id<?) ORDER BY id DESC LIMIT 50', (before, before))]
    selected = scan_id if scan_id is not None else scans[0]['id'] if scans else None
    if selected is None:
        return dict(scans=scans, scan=None, scan_messages=[], scan_page=1, scan_pages=1, scan_total=0,
                    scan_open_total=0, scan_processed_total=0)
    scan = db.execute('SELECT * FROM hr_mail_scans WHERE id=?', (selected,)).fetchone()
    if not scan:
        raise ValueError('Scanlauf nicht gefunden.')
    scan = dict(scan)
    scan['result'] = json.loads(scan['result_json'])
    from .mail_forwards import get
    # Mails to read come first, the processed ones after them; both in order of arrival.
    order = []
    for row in db.execute('''SELECT m.id,m.status,m.review_completed_at,t.message_id IS NOT NULL AS has_text,t.body_text,t.preview_text FROM hr_mail_scan_messages s
        JOIN inbound_mail_messages m ON m.id=s.message_id LEFT JOIN hr_mail_texts t ON t.message_id=m.id
        WHERE s.scan_id=? ORDER BY m.received_at,m.id''', (selected,)):
        order.append((row['id'], needs_reading(row, get(db, row['id']))))
    order.sort(key=lambda entry: not entry[1])
    total = len(order)
    open_total = sum(1 for _, flag in order if flag)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(max(1, page), pages)
    shown = order[(page - 1) * per_page:page * per_page]
    messages = []
    from .mail_intake import attachment_progress, STATUS_LABELS
    for message_id, flag in shown:
        item = dict(db.execute('''SELECT m.*,t.body_text,t.preview_text,t.read_error,t.original_inbox FROM inbound_mail_messages m
            LEFT JOIN hr_mail_texts t ON t.message_id=m.id WHERE m.id=?''', (message_id,)).fetchone())
        item['needs_reading'] = flag
        if item['status'] == 'review_required' and item['review_completed_at']:
            item['status'] = 'review_completed'
        item['status_label'] = STATUS_LABELS.get(item['status'], item['status'])
        item['original_location'] = ('Posteingang' if item['original_inbox'] or item['status'] != 'moved' else item['target_folder'])
        item['attachments'] = [attachment_progress(db, a) for a in db.execute(
            'SELECT * FROM inbound_mail_attachments WHERE mail_message_id=? ORDER BY attachment_index', (item['id'],))]
        item['forward'] = get(db, item['id'])
        messages.append(item)
    return dict(scans=scans, scan=scan, scan_messages=messages, scan_page=page, scan_pages=pages, scan_total=total,
                scan_open_total=open_total, scan_processed_total=total - open_total)


def latest_id(db):
    """The newest pass through the mailbox, or None."""
    if not available(db):
        return None
    return db.execute('SELECT MAX(id) FROM hr_mail_scans').fetchone()[0]


def documents(db, scan_id) -> dict:
    """What became of the PDF documents of the mails of one pass, as they stand now.

    ``taken``: taken over; ``settled``: closed without a takeover (duplicate, no MD form,
    goals of the year before, handed to the HR mailbox, put aside); ``requested``: asked
    for again, waiting for the manager; ``need``: what HR does in the app now, as
    ``[(word, count)]`` by the group of the intake list (``hr_views.intake_groups``).
    Display only; the numbers add up to ``total``.
    """
    from . import hr_views
    from . import return_overview as overview
    rows = db.execute('''SELECT DISTINCT w.id,w.status,COALESCE(s.dismissed,0) AS dismissed,
            EXISTS(SELECT 1 FROM hr_goal_origins o WHERE o.pdf_import_id=w.id) AS goals
        FROM hr_mail_scan_messages m JOIN inbound_mail_attachments a ON a.mail_message_id=m.message_id
        JOIN word_pdf_imports w ON w.sha256=a.sha256 LEFT JOIN workflow_pdf_state s ON s.import_id=w.id
        WHERE m.scan_id=?''', (scan_id,)).fetchall() if available(db) else []
    pending = [row['id'] for row in rows if row['status'] == 'pending' and not row['dismissed'] and not row['goals']]
    intakes = hr_views.intake_groups(db) if pending else None
    groups = intakes['groups'] if intakes else {}
    need: dict[str, int] = {}
    requested = 0
    for import_id in pending:
        group = groups.get(import_id, 'unevaluated' if intakes else 'check')
        if group == overview.REQUESTED:
            requested += 1
        else:
            need[group] = need.get(group, 0) + 1
    words = {key: (singular, plural) for key, (_tab, singular, plural) in overview.GROUPS.items()}
    words.update(unevaluated=('noch nicht ausgewertet', 'noch nicht ausgewertet'),
                 check=('am Original prüfen', 'am Original prüfen'))
    order = list(words)
    taken = sum(1 for row in rows if row['status'] == 'imported' and not row['dismissed'])
    return {'total': len(rows), 'taken': taken, 'settled': len(rows) - taken - len(pending),
            'requested': requested, 'need_total': sum(need.values()),
            'need': [(words[key][0 if need[key] == 1 else 1], need[key]) for key in sorted(need, key=order.index)]}


def documents_text(value: dict | None) -> str:
    """«8 Dokumente übernommen, 2 brauchen dich (1 nachfordern, 1 zuordnen)»; '' without documents."""
    if not value or not value['total']:
        return ''
    parts = []
    if value['taken']:
        parts.append(f"{value['taken']} übernommen")
    if value['settled']:
        parts.append(f"{value['settled']} ohne Übernahme erledigt")
    if value['need_total']:
        details = ', '.join(f'{count} {word}' for word, count in value['need'])
        parts.append(f"{value['need_total']} {'braucht' if value['need_total'] == 1 else 'brauchen'} dich ({details})")
    if value['requested']:
        parts.append(f"{value['requested']} nachgefordert, "
                     f"{'wartet' if value['requested'] == 1 else 'warten'} auf die Führungskraft")
    first = parts[0].split(' ', 1)
    noun = 'Dokument' if first[0] == '1' else 'Dokumente'
    parts[0] = f'{first[0]} {noun} {first[1]}'
    return ', '.join(parts)
