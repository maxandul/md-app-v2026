"""History and search of the SAP comparison: read only, one page of rows at a time.

Each row says what changed and where it stands: taken over, waiting for a
decision (with the group on the page that decides it), done, or not taken
over. The stand comes from the row and its latest decision; nothing is
evaluated per person beyond the rows of the page.
"""
from __future__ import annotations

import json

from . import sap_overview, sap_staging, sap_views
from .intake_views import date_label

PAGE_SIZE = 25

# Filters of the page: kind of change and stand. The keys are the values in the address.
KINDS = {'new': 'Neue Person / Anstellung', 'changed': 'Geänderte Angaben', 'missing': 'Fehlt in der Datei',
         'conflict': 'Widerspruch in der Datei', 'unchanged': 'Unverändert'}
WAITING = 'waiting'
STATES = {
    WAITING: ('Wartet auf Entscheid', sap_overview.OPEN_FILTER),
    'pending': ('Noch nicht übernommen', "superseded_by IS NULL AND data_status='pending' "
                                         "AND category IN ('new','changed','unchanged')"),
    'applied': ('Übernommen', "superseded_by IS NULL AND data_status='applied' AND followup_status='none'"),
    'done': ('Erledigt', "superseded_by IS NULL AND (followup_status='done' OR data_status='retained')"),
}
ALL = 'all'

# What a row's latest decision says, in a few words.
DONE_TEXTS = {
    'conflict_keep': 'Bisherigen Stand behalten',
    'retain': 'Bisherigen Stand behalten',
    'missing_stay': 'Aktiv gelassen',
    'followup_manager': 'Führungswechsel entschieden',
    'followup_seen': 'Gespräche bleiben, wie sie sind',
    'followup_waived': 'Austritt: offene Unterlagen entfallen',
    'followup_archived': 'Als geprüft abgelegt',
    'followup_done': 'Folgen geprüft',
    'auto_follow': 'Gespräche sind dem neuen Stand gefolgt',
}

# The decisions of a row in a few words, where a decision carries no reason of its own.
ACTION_TEXTS = {**DONE_TEXTS, 'apply': 'Stammdaten übernommen', 'recompare': 'Neu verglichen',
                'deactivate_missing': 'Als nicht mehr im Bestand bestätigt', 'missing_left': 'Als ausgetreten vermerkt',
                'followup_blocked': 'Führungswechsel: Teil gesperrt', 'exit_blocked': 'Austritt: Teil gesperrt, nichts geändert'}


def query(batch_id=None, *, q='', kind='', state=ALL):
    """FROM and WHERE of the rows for the filters, with their parameters."""
    where, params = ['1'], []
    if batch_id is not None:
        where.append('batch_id=?')
        params.append(batch_id)
    if q:
        where.append("first_name||' '||last_name||' '||person_number LIKE ?")
        params.append('%' + q + '%')
    if kind in KINDS:
        where.append('category=?')
        params.append(kind)
    else:
        # People the file left as they are say nothing; they show only when asked for.
        where.append("(category<>'unchanged' OR followup_status<>'none')")
    if state in STATES:
        where.append('(' + STATES[state][1] + ')')
    return ' FROM hr_sap_changes WHERE ' + ' AND '.join(where), params


def latest_decisions(db, change_ids) -> dict:
    """Change id -> (action, moment) of its latest decision."""
    ids = sorted(change_ids)
    if not ids:
        return {}
    marks = sap_overview.placeholders(ids)
    return {r[0]: (r[1], r[2]) for r in db.execute(f'''SELECT d.change_id,d.action,d.created_at FROM hr_sap_decisions d
        JOIN (SELECT change_id,MAX(id) AS id FROM hr_sap_decisions WHERE change_id IN ({marks}) GROUP BY change_id) x
        ON x.id=d.id''', ids)}


def stand(row, group, decision) -> tuple[str, str]:
    """(state code, text) of one row; the text names the date and whether it happened automatically."""
    action, moment = decision or ('', '')
    if row['superseded_by']:
        return ALL, 'Durch neuere Datei ersetzt'
    if group:
        return WAITING, 'Wartet auf Entscheid'
    if row['data_status'] == 'pending':
        return 'pending', 'Noch nicht übernommen'
    if not action:
        # Only a missing person who was inactive already is settled without a decision.
        return 'done', 'Bereits inaktiv; nichts zu entscheiden'
    when = f' am {date_label(moment)}' + (', automatisch' if action.startswith('auto_') else '')
    if row['data_status'] == 'applied' and row['followup_status'] == 'none':
        return 'applied', 'Übernommen' + when
    what = DONE_TEXTS.get(action)
    return 'done', 'Erledigt' + when + (f': {what}' if what else '')


def page(db, batch_id=None, *, q='', kind='', state=ALL, page=1) -> dict:
    """One page of rows with what changed and where each stands."""
    state = state if state in STATES else ALL
    kind = kind if kind in KINDS else ''
    base, params = query(batch_id, q=q, kind=kind, state=state)
    total = db.execute('SELECT COUNT(*)' + base, params).fetchone()[0]
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(1, min(page, pages))
    rows = [dict(r) for r in db.execute('SELECT *' + base + ' ORDER BY last_name,first_name,id DESC LIMIT ? OFFSET ?',
                                        [*params, PAGE_SIZE, (page - 1) * PAGE_SIZE])]
    for row in rows:
        row['before'], row['after'] = json.loads(row['before_json']), json.loads(row['after_json'])
    sap_views.enrich(rows)
    # The group on the decision page, as the page splits its rows.
    waiting = sap_overview.open_rows(db, [r['id'] for r in rows])
    groups = {r['id']: code for code, values in sap_overview.classify(db, waiting).items() for r in values}
    decisions = latest_decisions(db, [r['id'] for r in rows])
    for row in rows:
        row['group'] = groups.get(row['id'], '')
        row['state'], row['stand'] = stand(row, row['group'], decisions.get(row['id']))
        if row['category'] == 'missing':
            row['exit_dates'] = [date_label(e['exit_date']) if e.get('exit_date') else 'nicht bekannt'
                                 for e in row['before'].get('employments', [])]
        elif row['category'] == 'conflict':
            row['conflict'] = sap_overview.conflict_sentence(json.loads(row['issues_json'] or '[]'))
    return {'rows': rows, 'total': total, 'page': page, 'pages': pages,
            'filters': {'q': q, 'kind': kind, 'state': state}}


def files(db, limit=50) -> list[dict]:
    """The uploaded files, newest first, each with the result of its takeover in one line."""
    result = []
    for batch in db.execute('''SELECT b.*,COUNT(c.id) AS people,COALESCE(SUM(c.data_status='applied'),0) AS applied
            FROM hr_sap_batches b LEFT JOIN hr_sap_changes c ON c.batch_id=b.id
            GROUP BY b.id ORDER BY b.id DESC LIMIT ?''', (limit,)):
        view = sap_views.takeover_view(sap_staging.last_result(json.loads(batch['summary_json'])))
        line = view['headline'] if view else f"{sap_views.number(batch['applied'])} von {sap_views.people(batch['people'])} übernommen."
        result.append({'id': batch['id'], 'filename': batch['original_filename'], 'created_at': batch['created_at'],
                       'result': line})
    return result


# The findings of a file read in before the comparison existed, in words for HR.
ISSUE_TYPES = {'conflicting_duplicate': 'Widersprüchliche Datensätze', 'multiple_employment': 'Mehrere Anstellungen',
               'multiple_permissions': 'Mehrere Bewilligungen', 'exact_duplicate': 'Identische doppelte Zeile',
               'missing_person_number': 'Personalnummer fehlt', 'missing_manager': 'Führungskraft fehlt'}
SEVERITIES = {'blocking': 'Vor Verarbeitung klären', 'warning': 'Prüfhinweis', 'info': 'Information'}
ISSUE_STATES = {'open': 'Offen', 'resolved': 'Geklärt', 'ignored': 'Geprüft'}


def earlier_files(db) -> list[dict]:
    """Files read in before the comparison, newest first, each with its findings.

    Imports written by the comparison itself are left out: they are the files
    of the comparison. Only these earlier files carry findings of their own.
    """
    result = []
    for item in db.execute('''SELECT si.* FROM sap_imports si
            WHERE NOT EXISTS (SELECT 1 FROM hr_sap_changes c WHERE c.applied_import_id=si.id)
            ORDER BY si.imported_at DESC, si.id DESC'''):
        issues = []
        for issue in db.execute('''SELECT * FROM sap_import_issues WHERE sap_import_id=?
                ORDER BY CASE severity WHEN 'blocking' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END,
                         person_number, employment_assignment, id''', (item['id'],)):
            issue = dict(issue)
            issue['rows'] = ', '.join(str(n) for n in json.loads(issue['row_numbers_json'] or '[]'))
            issues.append(issue)
        result.append({**dict(item), 'issues': issues,
                       'open_blocking': sum(i['severity'] == 'blocking' and i['status'] == 'open' for i in issues)})
    return result
