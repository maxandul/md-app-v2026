"""The open exceptions of the SAP comparison, in groups with a suggestion per row.

Read live over all exports: rows not superseded by a newer comparison. A few
set queries serve the whole page; nothing is evaluated per person. Groups,
decisions and blocker codes are fixed codes; the sentences of a row are built
here from the facts, so the page and the actions (``sap_actions``) see the
same suggestion.

Groups, in page order:

* ``conflict``: contradictions in the file (pending). Suggestion ``keep``.
* ``missing``: active people missing from the file (pending). Suggestion
  ``left``; ``stay`` when the file was a partial export (``many_missing``).
  A person with open review or outlook parts gets one decision with three
  choices: left with the parts kept (``left``), left with the parts waived
  (``left_waive``), or still active (``stay``). Either exit settles the
  follow-up ``exit_or_inactive`` of that decision (``sap_actions``).
* ``manager_change``: open follow-up with ``manager_changed``. Suggestion
  ``suggest``: the outlook goes to the new manager, the review stays with the
  previous one unless that one is no longer active. Without one clear active
  new manager there is no suggestion: the row stays open (``wait``) or HR
  closes it with ``seen`` after changing the parts on their own page.
* ``other_changes``: open follow-up with another rule code. Suggestion ``seen``;
  an exit that came with the file (``exit_or_inactive``) also offers ``waive``.
* ``earlier``: open follow-ups from before the automatic takeover (no code).
* ``no_manager``: notice only, live from the stock.
"""
from __future__ import annotations

import hashlib
import json

from . import part_delivery, sap_rules
from .intake_views import date_label
from .sap_staging import OPEN_PART
from .sap_views import issue_text, number

CONFLICT = 'conflict'
MISSING = 'missing'
MANAGER_CHANGE = 'manager_change'
OTHER_CHANGES = 'other_changes'
EARLIER = 'earlier'
NO_MANAGER = 'no_manager'
GROUPS = (CONFLICT, MISSING, MANAGER_CHANGE, OTHER_CHANGES, EARLIER, NO_MANAGER)

# Decisions.
KEEP = 'keep'
WAIT = 'wait'
LEFT = 'left'
LEFT_WAIVE = 'left_waive'
STAY = 'stay'
SUGGEST = 'suggest'
ALL_NEW = 'all_new'
SEEN = 'seen'
WAIVE = 'waive'
ARCHIVE = 'archive'

CHOICES = {
    CONFLICT: (KEEP, WAIT),
    MISSING: (LEFT, STAY),
    MANAGER_CHANGE: (SUGGEST, ALL_NEW, KEEP),
    OTHER_CHANGES: (SEEN, WAIT),
    EARLIER: (ARCHIVE,),
    NO_MANAGER: (),
}
# A manager change without a suggestion: nothing moves here; the parts are changed on their own page.
NO_SUGGESTION_CHOICES = (WAIT, SEEN)
# An exit of a person with open review or outlook parts: the parts stay, or they are waived.
EXIT_CHOICES = {MISSING: (LEFT, LEFT_WAIVE, STAY), OTHER_CHANGES: (SEEN, WAIVE, WAIT)}
CHOICE_TEXTS = {
    CONFLICT: {KEEP: 'Bisherigen Stand behalten', WAIT: 'Offen lassen'},
    MISSING: {LEFT: 'Als ausgetreten vermerken', STAY: 'Aktiv lassen'},
    MANAGER_CHANGE: {SUGGEST: 'Wie vorgeschlagen', ALL_NEW: 'Beide an die neue Führungskraft',
                     KEEP: 'Alles bei der bisherigen lassen', WAIT: 'Offen lassen',
                     SEEN: 'Gespräche bleiben, wie sie sind'},
    OTHER_CHANGES: {SEEN: 'Gespräche bleiben, wie sie sind', WAIVE: 'Offene Unterlagen entfallen lassen',
                    WAIT: 'Offen lassen'},
    EARLIER: {ARCHIVE: 'Als geprüft ablegen'},
}
# The words of a missing person with open parts: the exit and what happens to the parts in one choice.
EXIT_TEXTS = {LEFT: 'Ausgetreten – offene Unterlagen bleiben', LEFT_WAIVE: 'Ausgetreten – offene Unterlagen entfallen lassen',
              STAY: 'Aktiv lassen'}
TITLES = {
    CONFLICT: 'Widersprüche in der Datei',
    MISSING: 'Fehlen in der Datei',
    MANAGER_CHANGE: 'Führungswechsel bei offenen Unterlagen',
    OTHER_CHANGES: 'Weitere Änderungen bei offenen Unterlagen',
    EARLIER: 'Frühere Gesprächsfolgen',
    NO_MANAGER: 'Ohne zuständige Führungskraft',
}
# Who does what: SAP is corrected there; until then the stored values stay (the suggested decision).
CONFLICT_NOTE = ('Bis zur Korrektur im SAP bleibt der bisherige Stand; das hältst du mit «Bisherigen Stand behalten» fest. '
                 'Korrigiere die Angabe im SAP; mit der nächsten Datei erledigt sich der Eintrag von selbst.')
ROW_LIMIT = 200
OPEN_DETAILS_LIMIT = 10  # a group with at most this many rows is shown open

# Why a manager change has no suggestion.
SEVERAL_EMPLOYMENTS = 'several_employments'
MANAGER_UNCLEAR = 'manager_unclear'
MANAGER_INACTIVE = 'manager_inactive'
NO_SUGGESTION_TEXTS = {
    SEVERAL_EMPLOYMENTS: 'Mehrere Anstellungen: kein Vorschlag möglich. Zuständigkeit bei Bedarf je Teil ändern.',
    MANAGER_UNCLEAR: 'Neue Führungskraft nicht eindeutig: kein Vorschlag möglich. Zuständigkeit bei Bedarf je Teil ändern.',
    MANAGER_INACTIVE: 'Neue Führungskraft ist nicht aktiv im Bestand. Sobald sie mit einer Datei kommt, erscheint hier ein Vorschlag.',
}

# Why a part cannot be moved (``part_changes.plan`` codes, plus one for a refused plan).
NOT_POSSIBLE = 'not_possible'
BLOCKER_TEXTS = {
    'not_active': 'Teil ist nicht mehr vorgesehen.',
    'return_present': 'Rücklauf liegt vor oder Eingang ungeklärt.',
    'outlook_open': 'Outlook-Vorgang offen.',
    'reminder_open': 'Erinnerung in Arbeit.',
    'reminder_mail': 'Erinnerung in Arbeit.',
    NOT_POSSIBLE: 'Änderung zurzeit nicht möglich.',
}

FOLLOWUP_CODES = (sap_rules.MANAGER_CHANGED, sap_rules.EXIT_OR_INACTIVE, sap_rules.DATES_CHANGED,
                  sap_rules.EMPLOYMENT_CHANGED, sap_rules.MANAGER_LEAVES)
RETURNED = ('received', 'review', 'scan_pending')
# Parts an exit may waive: still outstanding, no return received or asked for again.
WAIVABLE = ('open',)
OUTLOOK_OPEN = ('processing', 'draft_created', 'failed')
FIELD_LABELS = {'entry_date': 'Eintritt', 'exit_date': 'Austritt', 'probation_end': 'Probezeitende',
                'employment_degree': 'BG', 'active': 'Anstellung'}


# --- Pure rules of a row ---------------------------------------------------------------------------

def part_label(kind: str, event_type: str) -> str:
    if kind == 'outlook':
        return 'Ausblick'
    return 'Probezeit-Rückblick' if event_type == 'probation_review' else 'Rückblick'


def part_year_label(part) -> str:
    """«Rückblick 2026», «Ausblick 2027»; without a year where the part belongs to no cycle."""
    label = part_label(part['document_kind'], part['event_type'])
    year = part.get('outlook_year') if part['document_kind'] == 'outlook' else part.get('review_year')
    return f'{label} {year}' if year else label


def parts_sentence(parts) -> str:
    """«2 offene Unterlagen: Rückblick 2026, Ausblick 2027»."""
    count = len(parts)
    return (f"{number(count)} {'offene Unterlage' if count == 1 else 'offene Unterlagen'}: "
            + ', '.join(p['label'] for p in parts))


def blocker_texts(codes) -> list:
    return list(dict.fromkeys(BLOCKER_TEXTS.get(c, BLOCKER_TEXTS[NOT_POSSIBLE]) for c in codes))


def manager_targets(parts, new_manager: str, active_people, choice: str) -> dict:
    """Obligation id -> new manager for every open part the decision moves.

    ``suggest``: the outlook goes to the new manager; the review stays with the
    previous manager while that one is active, else it goes to the new one too.
    ``all_new`` moves every part, ``keep`` none.
    """
    if choice == KEEP or not new_manager:
        return {}
    targets = {}
    for part in parts:
        if part['manager_pn'] == new_manager:
            continue
        moves = choice == ALL_NEW or part['document_kind'] == 'outlook' or part['manager_pn'] not in active_people
        if moves:
            targets[part['obligation_id']] = new_manager
    return targets


def proposal_sentence(parts, targets: dict, names: dict) -> str:
    """«Rückblick bleibt bei A, Ausblick neu an B»."""
    pieces = []
    for part in parts:
        label = part_label(part['document_kind'], part['event_type'])
        target = targets.get(part['obligation_id'])
        if target:
            pieces.append(f'{label} neu an {names.get(target, target)}')
        else:
            pieces.append(f"{label} bleibt bei {names.get(part['manager_pn'], part['manager_pn'])}")
    return ', '.join(pieces) if pieces else 'Keine offenen Rückblicke oder Ausblicke mehr'


def basis(new_manager: str, parts, targets: dict) -> str:
    """A short token over what the suggestion of a manager change rests on: parts, revisions, suggestion."""
    value = [new_manager, sorted((p['obligation_id'], p['manager_pn'], p['responsibility_revision']) for p in parts),
             sorted(targets.items())]
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()[:16]


def value_text(key: str, value) -> str:
    if key == 'active':
        return 'aktiv' if value else 'inaktiv'
    if value in (None, ''):
        return 'leer'
    if key == 'employment_degree':
        return f'{value} %'
    return date_label(value)


def change_sentence(before: dict, after: dict, codes=()) -> str:
    """What changed in one sentence, old → new; only the structural fields of the codes."""
    pieces = []
    if not after:
        pieces.append('Fehlte in der Datei; als ausgetreten vermerkt')
        after = {'active': 0, 'employments': []}
        before = {}
    if before.get('active') and not after.get('active'):
        pieces.append('Person neu inaktiv')
    elif not before.get('active') and after.get('active'):
        pieces.append('Person wieder aktiv')
    old = {e['assignment_number']: e for e in before.get('employments', [])}
    new = {e['assignment_number']: e for e in after.get('employments', [])}
    several = len(new) > 1
    for assignment in new:
        if assignment not in old:
            pieces.append(f'Anstellung {assignment} neu')
            continue
        prefix = f'Ans. {assignment}: ' if several else ''
        for key in ('exit_date', 'entry_date', 'probation_end', 'employment_degree', 'active'):
            left, right = old[assignment].get(key), new[assignment].get(key)
            if (left or '') != (right or '') and not (key == 'active' and bool(left) == bool(right)):
                pieces.append(f'{prefix}{FIELD_LABELS[key]} {value_text(key, left)} → {value_text(key, right)}')
    if sap_rules.MANAGER_LEAVES in codes:
        pieces.append('ist Führungskraft mit offenen Unterlagen')
    return '; '.join(pieces) + '.' if pieces else 'Änderung der Anstellung.'


def conflict_sentence(issues) -> str:
    """The contradictions with their values and Excel rows; stored issues without values keep their text."""
    texts = list(dict.fromkeys(issue_text(i) for i in issues if i.get('blocking')))
    return '; '.join(texts) + '.' if texts else 'Widersprüchliche Angaben in der Datei.'


def exit_date_of(before: dict) -> str:
    employments = before.get('employments') or []
    current = [e for e in employments if e.get('active', 1)] or employments
    dates = sorted(str(e['exit_date'])[:10] for e in current if e.get('exit_date'))
    return dates[-1] if dates else ''


def missing_suggestion(partial: bool) -> str:
    return STAY if partial else LEFT


# --- Loading ---------------------------------------------------------------------------------------

# The rows HR decides on: one condition for the page (``open_rows``) and for the counts of other pages.
OPEN_FILTER = """superseded_by IS NULL
    AND ((data_status='pending' AND category='conflict')
      OR (data_status='pending' AND category='missing' AND json_extract(before_json,'$.active')=1)
      OR followup_status='open')"""
OPEN_ROWS = """SELECT id,batch_id,person_number,first_name,last_name,before_json,after_json,issues_json,
    category,data_status,followup_status,revision FROM hr_sap_changes WHERE """ + OPEN_FILTER
# Active people whose employments name no active manager in the stock.
WITHOUT_MANAGER = """employees e
    WHERE e.active=1 AND EXISTS(SELECT 1 FROM employment_assignments x WHERE x.person_number=e.pn)
    AND NOT EXISTS(SELECT 1 FROM employment_assignments ea
        JOIN reporting_lines rl ON rl.sap_import_id=ea.last_import_id AND rl.employee_pn=ea.person_number
            AND rl.employment_assignment=ea.assignment_number
        JOIN employees m ON m.pn=rl.manager_pn AND m.active=1
        WHERE ea.person_number=e.pn AND (ea.active=1 OR NOT EXISTS(
            SELECT 1 FROM employment_assignments y WHERE y.person_number=e.pn AND y.active=1)))"""


def placeholders(values) -> str:
    return ','.join('?' for _ in values)


def open_rows(db, change_ids=None):
    sql = OPEN_ROWS
    params = []
    if change_ids is not None:
        ids = sorted({int(i) for i in change_ids})
        if not ids:
            return []
        sql += f' AND id IN ({placeholders(ids)})'
        params = ids
    return [dict(r) for r in db.execute(sql + ' ORDER BY last_name,first_name,id', params)]


def followup_codes(db, change_ids) -> dict:
    """Change id -> the rule codes of its latest decision that names codes."""
    ids = sorted(change_ids)
    if not ids:
        return {}
    result = {}
    for chunk in range(0, len(ids), 500):
        part = ids[chunk:chunk + 500]
        for row in db.execute(f'''SELECT d.change_id,json_extract(d.details_json,'$.reasons') FROM hr_sap_decisions d
                JOIN (SELECT change_id,MAX(id) AS id FROM hr_sap_decisions WHERE change_id IN ({placeholders(part)})
                      AND json_extract(details_json,'$.reasons') IS NOT NULL GROUP BY change_id) x ON x.id=d.id''', part):
            result[row[0]] = tuple(c for c in json.loads(row[1] or '[]') if c in FOLLOWUP_CODES)
    return result


# Decisions that left their row open because a part was locked: a manager change, an exit that waives parts.
BLOCKED_ACTIONS = ('followup_blocked', 'exit_blocked')


def blocked_attempts(db, change_ids) -> dict:
    """Change id -> {obligation id: codes} of the latest blocked attempt (``BLOCKED_ACTIONS``)."""
    ids = sorted(change_ids)
    if not ids:
        return {}
    result = {}
    for row in db.execute(f'''SELECT d.change_id,d.details_json FROM hr_sap_decisions d
            JOIN (SELECT change_id,MAX(id) AS id FROM hr_sap_decisions WHERE change_id IN ({placeholders(ids)})
                  GROUP BY change_id) x ON x.id=d.id WHERE d.action IN ({placeholders(BLOCKED_ACTIONS)})''',
                          [*ids, *BLOCKED_ACTIONS]):
        result[row[0]] = {int(k): tuple(v) for k, v in (json.loads(row[1]).get('blocked') or {}).items()}
    return result


def open_counts(db) -> tuple[dict, dict]:
    """Open required parts per person, as employee and as manager (``sap_staging.OPEN_PART``)."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_resolved_obligations'").fetchone():
        return {}, {}
    employee = dict(db.execute('SELECT o.employee_pn,COUNT(*) FROM hr_resolved_obligations o WHERE '
                               + OPEN_PART + ' GROUP BY o.employee_pn').fetchall())
    manager = dict(db.execute('SELECT o.manager_pn,COUNT(*) FROM hr_resolved_obligations o WHERE '
                              + OPEN_PART + ' GROUP BY o.manager_pn').fetchall())
    return employee, manager


def people(db) -> tuple[dict, set]:
    names, active = {}, set()
    for row in db.execute('SELECT pn,first_name,last_name,active FROM employees'):
        names[row['pn']] = f"{row['first_name']} {row['last_name']}".strip() or row['pn']
        if row['active']:
            active.add(row['pn'])
    return names, active


def partial_batches(db, batch_ids) -> set:
    """Exports taken over only with (or still waiting for) the confirmation of many missing people."""
    ids = sorted(batch_ids)
    if not ids:
        return set()
    result = set()
    for row in db.execute(f'SELECT id,summary_json FROM hr_sap_batches WHERE id IN ({placeholders(ids)})', ids):
        auto = json.loads(row['summary_json']).get('auto') or {}
        if sap_rules.STOP_MANY_MISSING in (auto.get('stop') or ()):
            result.add(row['id'])
    return result


def open_parts(db, pns) -> dict:
    """Person -> open required review and outlook parts as employee."""
    pns = sorted(pns)
    if not pns or not db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_resolved_obligations'").fetchone():
        return {}
    result = {}
    for row in db.execute(f'''SELECT o.id AS obligation_id,o.case_id,o.document_kind,o.event_type,o.manager_pn,o.status,
            o.responsibility_revision,o.employee_pn,c.review_year,c.outlook_year
            FROM hr_resolved_obligations o LEFT JOIN cycles c ON c.id=o.cycle_id WHERE {OPEN_PART}
            AND o.document_kind IN ('review','outlook') AND o.employee_pn IN ({placeholders(pns)})
            ORDER BY o.employee_pn,o.document_kind DESC,o.id''', pns):
        result.setdefault(row['employee_pn'], []).append(dict(row))
    return result


def employments(db, pns) -> dict:
    """Person -> active employments (all if none is active) with their managers in the stock."""
    pns = sorted(pns)
    if not pns:
        return {}
    found = {}
    for row in db.execute(f'''SELECT ea.person_number,ea.assignment_number,ea.active,rl.manager_pn
            FROM employment_assignments ea LEFT JOIN reporting_lines rl ON rl.sap_import_id=ea.last_import_id
            AND rl.employee_pn=ea.person_number AND rl.employment_assignment=ea.assignment_number
            WHERE ea.person_number IN ({placeholders(pns)}) ORDER BY ea.person_number,ea.assignment_number''', pns):
        item = found.setdefault(row['person_number'], {}).setdefault(row['assignment_number'],
                                                                      {'active': row['active'], 'managers': []})
        if row['manager_pn']:
            item['managers'].append(row['manager_pn'])
    result = {}
    for pn, items in found.items():
        values = list(items.values())
        result[pn] = [e for e in values if e['active']] or values
    return result


def waivable_parts(db, pns) -> dict:
    """Person -> open review and outlook parts as employee that an exit can waive.

    Only parts still outstanding (``WAIVABLE``): nothing received or asked for again. Parts of a
    cycle that follows the master data are left out: the takeover drops them by itself
    (``cycle_follow``), so there is nothing to decide about them.
    """
    found = open_parts(db, pns)
    if not found:
        return {}
    from .cycle_follow import following_case_ids
    following = following_case_ids(db)
    result = {}
    for pn, parts in found.items():
        kept = [p for p in parts if p['status'] in WAIVABLE and p['case_id'] not in following]
        if kept:
            result[pn] = kept
    return result


def exit_parts(db, rows) -> dict:
    """Change id -> the parts an exit of the row's person can waive, with label and live blocker codes.

    ``codes`` are the reasons a part cannot be waived now, as for a manager change: live
    from Outlook and reminders, plus those of the row's latest blocked attempt.
    """
    parts_of = waivable_parts(db, {r['person_number'] for r in rows})
    if not parts_of:
        return {}
    every = [p for values in parts_of.values() for p in values]
    outputs = dispatch_states(db, {p['case_id'] for p in every})
    reminders = reminder_blocks(db, {p['obligation_id'] for p in every})
    attempts = blocked_attempts(db, [r['id'] for r in rows])
    result = {}
    for r in rows:
        recorded = attempts.get(r['id'], {})
        shown = []
        for part in parts_of.get(r['person_number'], []):
            held = outputs.get((part['case_id'], part['document_kind']), [])
            codes = tuple(dict.fromkeys(live_blockers(part, held, reminders) + recorded.get(part['obligation_id'], ())))
            shown.append({'obligation_id': part['obligation_id'], 'case_id': part['case_id'],
                          'kind': part['document_kind'], 'label': part_year_label(part),
                          'codes': codes, 'blocked': blocker_texts(codes)})
        if shown:
            result[r['id']] = shown
    return result


def new_manager_of(items, active_people) -> tuple[str, str]:
    """The one new manager of a person, or ('', reason code)."""
    if len(items or []) != 1:
        return '', SEVERAL_EMPLOYMENTS
    managers = sorted(set(items[0]['managers']))
    if len(managers) != 1:
        return '', MANAGER_UNCLEAR
    if managers[0] not in active_people:
        return '', MANAGER_INACTIVE
    return managers[0], ''


def dispatch_states(db, case_ids) -> dict:
    """(case id, kind) -> list of (status, moment, manager) of the outputs that hold the part."""
    wanted = set(case_ids)
    if not wanted:
        return {}
    result = {}
    query = '''SELECT json_extract(j.value,'$.case_id') AS case_id,json_extract(j.value,'$.kind') AS kind,
            COALESCE(d.status,CASE WHEN p.discarded_at<>'' THEN 'cancelled' ELSE 'prepared' END) AS status,
            COALESCE(d.updated_at,p.created_at) AS moment,p.manager_pn AS manager_pn
        FROM word_dispatch_packages p JOIN json_each(p.manifest_json,'$.documents') j
        LEFT JOIN word_mail_deliveries d ON d.package_id=p.id
        UNION ALL SELECT json_extract(j.value,'$.case_id'),json_extract(j.value,'$.kind'),p.status,p.updated_at,
            json_extract(p.manifest_json,'$.manager_pn')
        FROM word_person_corrections p JOIN json_each(p.manifest_json,'$.documents') j'''
    for row in db.execute(query):
        if row['case_id'] not in wanted:
            continue
        kind = 'review' if row['kind'] == 'probation' else row['kind']
        result.setdefault((row['case_id'], kind), []).append((row['status'], row['moment'] or '', row['manager_pn']))
    return result


def reminder_blocks(db, obligation_ids) -> set:
    """Obligations with a reminder in work or with an unclear outcome."""
    ids = sorted(obligation_ids)
    if not ids:
        return set()
    resolved = "AND NOT EXISTS(SELECT 1 FROM hr_reminder_resolutions rr WHERE rr.reminder_id=r.id)" if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='hr_reminder_resolutions'").fetchone() else ''
    found = {r[0] for r in db.execute(f'''SELECT ro.obligation_id FROM reminders r JOIN reminder_obligations ro ON ro.reminder_id=r.id
        WHERE ro.obligation_id IN ({placeholders(ids)}) AND r.status IN ('prepared','draft_created','failed') {resolved}''', ids)}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='hr_reminder_message_parts'").fetchone():
        found |= {r[0] for r in db.execute(f'''SELECT p.obligation_id FROM hr_reminder_messages m
            JOIN hr_reminder_message_parts p ON p.message_id=m.id
            WHERE p.obligation_id IN ({placeholders(ids)}) AND m.status='processing' ''', ids)}
    return found


def part_state(part, outputs) -> tuple[str, str, str]:
    """(state text, sent-to manager, moment) of one part in a few words."""
    if part['status'] in RETURNED:
        return 'Rücklauf da', '', ''
    sent = sorted((m, who) for status, m, who in outputs if status == 'sent_confirmed')
    if any(status in OUTLOOK_OPEN for status, _, _ in outputs):
        return 'Versand in Arbeit', '', ''
    if sent:
        moment, who = sent[-1]
        return f'versendet am {date_label(moment)}', who, moment
    return 'noch nicht versendet', '', ''


def live_blockers(part, outputs, reminders) -> tuple[str, ...]:
    codes = []
    if part['status'] in RETURNED:
        codes.append('return_present')
    if any(status in OUTLOOK_OPEN for status, _, _ in outputs):
        codes.append('outlook_open')
    if part['obligation_id'] in reminders:
        codes.append('reminder_open')
    return tuple(codes)


# --- Groups ----------------------------------------------------------------------------------------

def group(code, rows, *, total=None, note=''):
    total = len(rows) if total is None else total
    shown = rows[:ROW_LIMIT]
    return {'code': code, 'title': TITLES[code], 'total': total, 'rows': shown, 'note': note,
            'choices': [(c, CHOICE_TEXTS.get(code, {}).get(c, c)) for c in CHOICES[code]],
            'texts': CHOICE_TEXTS.get(code, {}),
            'open': total <= OPEN_DETAILS_LIMIT, 'decidable': sum(1 for r in shown if r.get('choices')),
            'more': max(0, total - len(shown))}


def classify(db, rows):
    """Split the open rows into their groups; follow-ups by their rule codes."""
    followups = [r['id'] for r in rows if r['followup_status'] == 'open']
    codes = followup_codes(db, followups)
    split = {code: [] for code in GROUPS}
    for row in rows:
        if row['data_status'] == 'pending' and row['category'] == 'conflict':
            split[CONFLICT].append(row)
        elif row['data_status'] == 'pending' and row['category'] == 'missing':
            split[MISSING].append(row)
        elif row['followup_status'] == 'open':
            row['codes'] = codes.get(row['id'], ())
            if sap_rules.MANAGER_CHANGED in row['codes']:
                split[MANAGER_CHANGE].append(row)
            elif row['codes']:
                split[OTHER_CHANGES].append(row)
            else:
                split[EARLIER].append(row)
    return split


def name_of(row) -> str:
    return f"{row['first_name']} {row['last_name']}".strip() or row['person_number']


def conflict_rows(rows):
    return [{'change_id': r['id'], 'revision': r['revision'], 'person_number': r['person_number'], 'name': name_of(r),
             'text': conflict_sentence(json.loads(r['issues_json'])), 'choices': CHOICES[CONFLICT], 'suggestion': KEEP,
             'basis': ''} for r in rows]


def exit_fields(group, parts) -> dict:
    """Choices and words of a row whose exit can waive ``parts``; the plain group choices without parts."""
    if not parts:
        return {'parts': [], 'parts_text': '', 'choices': CHOICES[group], 'texts': None}
    return {'parts': parts, 'parts_text': parts_sentence(parts), 'choices': EXIT_CHOICES[group],
            'texts': EXIT_TEXTS if group == MISSING else None}


def missing_rows(db, rows, counts):
    employee, manager = counts
    partial = partial_batches(db, {r['batch_id'] for r in rows})
    parts = exit_parts(db, rows)
    result = []
    for r in rows:
        before = json.loads(r['before_json'])
        pn = r['person_number']
        result.append({'change_id': r['id'], 'revision': r['revision'], 'person_number': pn, 'name': name_of(r),
                       'exit_date': exit_date_of(before), 'open_employee': employee.get(pn, 0),
                       'open_manager': manager.get(pn, 0), 'partial': r['batch_id'] in partial,
                       'suggestion': missing_suggestion(r['batch_id'] in partial), 'basis': '',
                       **exit_fields(MISSING, parts.get(r['id']))})
    return result


def manager_rows(db, rows):
    """Rows of the manager change group with their suggestion; few set queries for all rows."""
    names, active = people(db)
    pns = {r['person_number'] for r in rows}
    parts_of = open_parts(db, pns)
    jobs = employments(db, pns)
    case_ids = {p['case_id'] for values in parts_of.values() for p in values}
    outputs = dispatch_states(db, case_ids)
    delivered = part_delivery.outputs(db, case_ids=case_ids)
    reminders = reminder_blocks(db, {p['obligation_id'] for values in parts_of.values() for p in values})
    attempts = blocked_attempts(db, [r['id'] for r in rows])
    result = []
    for r in rows:
        pn = r['person_number']
        before, after = json.loads(r['before_json']), json.loads(r['after_json'])
        parts = parts_of.get(pn, [])
        new_manager, missing_reason = new_manager_of(jobs.get(pn), active)
        targets = manager_targets(parts, new_manager, active, SUGGEST)
        old = sorted({m for e in before.get('employments', []) for m in e.get('managers', [])})
        new = sorted({m for e in after.get('employments', []) for m in e.get('managers', [])})
        recorded = attempts.get(r['id'], {})
        shown_parts, hints = [], []
        for part in parts:
            held = outputs.get((part['case_id'], part['document_kind']), [])
            state, sent_to, _ = part_state(part, held)
            codes = tuple(dict.fromkeys(live_blockers(part, held, reminders) + recorded.get(part['obligation_id'], ())))
            target = targets.get(part['obligation_id'])
            movable = bool(new_manager) and part['manager_pn'] != new_manager
            shown_parts.append({'label': part_label(part['document_kind'], part['event_type']), 'state': state,
                                'case_id': part['case_id'], 'kind': part['document_kind'], 'moves': bool(target),
                                'blocked': blocker_texts(codes) if movable else []})
            # Sent to the earlier manager only: the dispatch stage offers it to the new one.
            held_for = delivered.get((part['case_id'], part['document_kind']), [])
            if target and sent_to and sent_to != target \
                    and part_delivery.covering(held_for, target, part['status']) is None:
                label = part_label(part['document_kind'], part['event_type'])
                hints.append(f'{label} wurde bereits an {names.get(sent_to, sent_to)} versendet; '
                             f'für {names.get(target, target)} steht er danach wieder zum Versand bereit.')
        others = [c for c in r['codes'] if c != sap_rules.MANAGER_CHANGED]
        result.append({
            'change_id': r['id'], 'revision': r['revision'], 'person_number': pn, 'name': name_of(r),
            'old_managers': [names.get(m, m) for m in old], 'new_managers': [names.get(m, m) for m in new],
            'new_manager': new_manager, 'parts': shown_parts, 'hints': hints,
            'text': proposal_sentence(parts, targets, names) if new_manager else NO_SUGGESTION_TEXTS[missing_reason],
            'also': change_sentence(before, after, others) if others else '',
            'choices': CHOICES[MANAGER_CHANGE] if new_manager else NO_SUGGESTION_CHOICES,
            'suggestion': SUGGEST if new_manager else WAIT,
            'basis': basis(new_manager, parts, targets),
            'facts': {'parts': parts, 'active': active},
        })
    return result


def other_rows(db, rows, counts):
    """Rows of the other changes; an exit that came with the file can also waive the open parts."""
    employee, manager = counts
    parts = exit_parts(db, [r for r in rows if sap_rules.EXIT_OR_INACTIVE in r['codes']])
    return [{'change_id': r['id'], 'revision': r['revision'], 'person_number': r['person_number'], 'name': name_of(r),
             'text': change_sentence(json.loads(r['before_json']), json.loads(r['after_json']), r['codes']),
             'open_employee': employee.get(r['person_number'], 0), 'open_manager': manager.get(r['person_number'], 0),
             'suggestion': SEEN, 'basis': '', **exit_fields(OTHER_CHANGES, parts.get(r['id']))} for r in rows]


def earlier_rows(rows):
    return [{'change_id': r['id'], 'revision': r['revision'], 'person_number': r['person_number'], 'name': name_of(r),
             'choices': CHOICES[EARLIER], 'suggestion': ARCHIVE, 'basis': ''} for r in rows]


def without_manager(db):
    """Active people whose employments name no active manager in the stock (notice only)."""
    found = [dict(r) for r in db.execute('SELECT e.pn,e.first_name,e.last_name FROM ' + WITHOUT_MANAGER
                                         + ' ORDER BY e.last_name,e.first_name,e.pn')]
    shown = found[:ROW_LIMIT]
    names, _ = people(db) if shown else ({}, set())
    jobs = employments(db, {r['pn'] for r in shown})
    rows = [{'person_number': r['pn'], 'name': f"{r['first_name']} {r['last_name']}".strip() or r['pn'],
             'named': [names.get(m, f'PN {m} (nicht im Bestand)') for m in
                       sorted({m for e in jobs.get(r['pn'], []) for m in e['managers']})],
             'choices': ()} for r in shown]
    return rows, len(found)


def overview(db) -> dict:
    """All groups of the page; only groups with rows are listed in ``groups``."""
    split = classify(db, open_rows(db))
    counts = open_counts(db) if split[MISSING] or split[OTHER_CHANGES] else ({}, {})
    missing = missing_rows(db, split[MISSING][:ROW_LIMIT], counts)
    groups = [
        group(CONFLICT, conflict_rows(split[CONFLICT][:ROW_LIMIT]), total=len(split[CONFLICT]),
              note=CONFLICT_NOTE),
        group(MISSING, missing, total=len(split[MISSING]),
              note='Die Datei war ein Teilauszug; deshalb ist «Aktiv lassen» vorgeschlagen.'
              if any(r['partial'] for r in missing) else ''),
        group(MANAGER_CHANGE, manager_rows(db, split[MANAGER_CHANGE][:ROW_LIMIT]), total=len(split[MANAGER_CHANGE])),
        group(OTHER_CHANGES, other_rows(db, split[OTHER_CHANGES][:ROW_LIMIT], counts), total=len(split[OTHER_CHANGES])),
    ]
    earlier = earlier_rows(split[EARLIER])
    if earlier:
        value = group(EARLIER, [], total=len(earlier),
                      note=f"{number(len(earlier))} {'Gesprächsfolge stammt' if len(earlier) == 1 else 'Gesprächsfolgen stammen'} "
                           'aus der Zeit vor der automatischen Übernahme und nennen keinen Grund.')
        value['all'] = earlier
        groups.append(value)
    missing_manager, total = without_manager(db)
    groups.append(group(NO_MANAGER, missing_manager, total=total,
                        note='Bitte im SAP nachtragen. Solange die Angabe fehlt, erhält die Person im nächsten Durchlauf kein Gespräch.'))
    shown = [g for g in groups if g['total']]
    return {'groups': shown, 'decisions': sum(g['total'] for g in shown if g['code'] != NO_MANAGER)}


# --- Counts for other pages ------------------------------------------------------------------------

# The last uploaded export, if its takeover waits for the one confirmation (``sap_staging.apply_clear``)
# and none of its rows was taken over or replaced since: the file the page shows with its confirm button.
WAITING_BATCH = """SELECT b.id FROM hr_sap_batches b WHERE b.id=(SELECT MAX(id) FROM hr_sap_batches)
    AND json_extract(b.summary_json,'$.auto.outcome')='stopped'
    AND EXISTS(SELECT 1 FROM hr_sap_changes c WHERE c.batch_id=b.id AND c.superseded_by IS NULL AND c.data_status='pending')"""


def counts(db) -> dict:
    """Rows per group as ``overview`` splits them, without building rows.

    ``decisions`` sums every group but the notice ``no_manager``; ``waiting``
    is the id of an export that waits for its confirmation, else None.
    """
    light = 'SELECT id,data_status,category,followup_status FROM hr_sap_changes WHERE ' + OPEN_FILTER
    split = classify(db, [dict(r) for r in db.execute(light)])
    groups = {code: len(split[code]) for code in GROUPS}
    groups[NO_MANAGER] = db.execute('SELECT COUNT(*) FROM ' + WITHOUT_MANAGER).fetchone()[0]
    waiting = db.execute(WAITING_BATCH).fetchone()
    return {'groups': groups, 'decisions': sum(n for code, n in groups.items() if code != NO_MANAGER),
            'no_manager': groups[NO_MANAGER], 'waiting': waiting[0] if waiting else None}
