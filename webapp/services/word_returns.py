"""Word originals are evidence of receipt, never completed PDF obligations."""
import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

from .legacy_forms import extract_content_controls, _first, _person_number, parse_legacy_form
from .part_responsibilities import resolve, stamp


LABEL = 'Nur Word eingegangen – PDF ausstehend'


def available(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_word_returns'").fetchone())


def candidates(db, parsed):
    """Require one matching person, employment, period and event kind."""
    matches = []
    if not parsed.get('pn') or not parsed.get('year') or parsed.get('invalid_period'):
        return matches
    for row in db.execute("SELECT * FROM hr_resolved_obligations WHERE employee_pn=? AND document_kind='review'",
                          (parsed['pn'],)):
        if not row['case_id']:
            continue
        part = resolve(db, row['case_id'], 'review')
        if parsed.get('assignment') and parsed['assignment'] != row['assignment_number']:
            continue
        if part['period_end'][:4] != parsed['year']:
            continue
        if (part['event_type'] == 'probation_review') != parsed['probation']:
            continue
        if parsed.get('period_end') and parsed['period_end'] != part['period_end']:
            continue
        if parsed.get('period_start') and parsed['period_start'] != part['period_start']:
            continue
        expected_name = ' '.join((row['first_name'], row['last_name'])).casefold().split()
        if parsed.get('name') and parsed['name'].casefold().split() != expected_name:
            continue
        matches.append(dict(row))
    return matches


def stage(db, path, *, filename, directory):
    """Return None for outlooks; secure reviews once across all input channels."""
    if not available(db) or Path(filename).suffix.lower() not in ('.docx', '.docm'):
        return None
    path = Path(path)
    controls = extract_content_controls(path)
    legacy = parse_legacy_form(path)
    if legacy['document_type'] != 'review' and 'rb_pn' not in controls:
        return None
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    old = db.execute('SELECT id FROM hr_word_returns WHERE sha256=?', (sha,)).fetchone()
    if old:
        return old['id']
    def date_value(tag):
        value = _first(controls, tag)
        for fmt in ('%d.%m.%Y', '%Y-%m-%d'):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                pass
        return ''
    prefix = 'pz' if 'pz_pn' in controls else 'rb'
    start, end = date_value(prefix+'_datum_von'), date_value(prefix+'_datum_bis')
    years = legacy.get('detected_years', [])
    parsed = dict(pn=_person_number(_first(controls, 'pz_pn')) if prefix=='pz' else legacy['employee_pn'], assignment=legacy['assignment_number'],
                  name=_first(controls, prefix+'_name'), period_start=start, period_end=end,
                  year=end[:4] if end else str(years[0]) if len(years) == 1 else '',
                  probation=prefix=='pz' or bool(re.search(r'probezeit|probe.zeit', filename, re.I)))
    parsed['invalid_period'] = any(re.search(r'\d', _first(controls, tag)) and not value
        for tag, value in ((prefix+'_datum_von', start), (prefix+'_datum_bis', end)))
    parsed['invalid_period'] = bool(parsed['invalid_period'])
    matches = candidates(db, parsed)
    obligation_id = matches[0]['id'] if len(matches) == 1 else None
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stored = directory / (sha + Path(filename).suffix.lower())
    if path.resolve() != stored.resolve():
        shutil.copyfile(path, stored)
    with db:
        db.execute('''INSERT OR IGNORE INTO hr_word_returns
            (sha256,original_filename,stored_path,parsed_json,obligation_id,created_at,assigned_at,assignment_note)
            VALUES (?,?,?,?,?,?,?,?)''', (sha, Path(filename).name, str(stored), json.dumps(parsed, ensure_ascii=False),
            obligation_id, stamp(), stamp() if obligation_id else '', 'Eindeutige Formularzuordnung' if obligation_id else ''))
    return db.execute('SELECT id FROM hr_word_returns WHERE sha256=?', (sha,)).fetchone()['id']


def pending_sql(alias='o'):
    return f"""EXISTS(SELECT 1 FROM hr_word_returns w WHERE w.obligation_id={alias}.id)
        AND NOT EXISTS(SELECT 1 FROM official_documents d WHERE d.document_obligation_id={alias}.id
            AND d.is_current=1 AND d.document_kind='review')
        AND {alias}.status IN ('open','rejected') AND {alias}.active=1 AND {alias}.required=1
        AND {alias}.event_status<>'cancelled'"""


def decorate(db, row):
    row['word_only'] = False
    row['word_returns'] = []
    if not available(db):
        return
    row['word_returns'] = [dict(r) for r in db.execute('SELECT * FROM hr_word_returns WHERE obligation_id=? ORDER BY id', (row['id'],))]
    row['word_only'] = bool(db.execute('SELECT 1 FROM hr_resolved_obligations o WHERE o.id=? AND '+pending_sql(), (row['id'],)).fetchone())
    row['last_reminded_at'] = db.execute('''SELECT MAX(r.updated_at) FROM reminders r
        JOIN reminder_obligations ro ON ro.reminder_id=r.id
        WHERE ro.obligation_id=? AND r.status='sent_confirmed' ''', (row['id'],)).fetchone()[0]


def assign(db, word_id, obligation_id, note):
    if not note.strip():
        raise ValueError('Bitte die am Original geprüfte Zuordnung begründen.')
    word = db.execute('SELECT * FROM hr_word_returns WHERE id=?', (word_id,)).fetchone()
    obligation = db.execute("SELECT * FROM hr_resolved_obligations WHERE id=? AND document_kind='review'", (obligation_id,)).fetchone()
    if not word or not obligation:
        raise ValueError('Word-Eingang oder Rückblickauftrag nicht gefunden.')
    if word['obligation_id']:
        raise ValueError('Dieser Word-Eingang ist bereits zugeordnet.')
    with db:
        changed = db.execute('UPDATE hr_word_returns SET obligation_id=?,assigned_at=?,assignment_note=? WHERE id=? AND obligation_id IS NULL',
                   (obligation_id, stamp(), note.strip(), word_id)).rowcount
        if changed != 1:
            raise ValueError('Die Zuordnung wurde inzwischen geändert. Bitte neu laden.')
