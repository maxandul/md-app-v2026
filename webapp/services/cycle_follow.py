"""A cycle from which nothing was dispatched follows the current master data.

After master data are written (``sap_staging.apply_clear`` and the other
takeover paths), every following cycle is brought to what ``cycles.create_cycle``
would plan on the current stock, in the transaction of the caller:

* a different responsible manager: the conversation runs anew with the new
  manager (the earlier case is dropped, a case for the new manager is added
  or an earlier one of this cycle is taken up again);
* a person or employment no longer planned (left, inactive, no active
  manager): the conversation is dropped (case inactive, event cancelled);
* a new person or employment: a conversation is added with the suggested
  scope (``cycles._suggest_scope``);
* changed dates: suggested scope, reason and period follow.

Following cycle: not closed, and no package and no individual output of the
cycle is in Outlook or sent (``DISPATCHED``); prepared packages do not count,
they go stale over their source fingerprint anyway. Once anything of a cycle
was dispatched, the whole cycle keeps its conversations; changes there wait
for a decision as before.

Following employment: every case of the employment in the cycle is untouched,
that is, still as the opening of the cycle created it. Any trace of hand work,
return or dispatch on a case (``TOUCHED``) keeps all cases of that employment
as they are. ``preserved`` responsibilities (``sap_staging.preserve_parts``)
are no decision and are removed for following cases, so they read the stock.

Each case changed here gets an ``audit_log`` entry ``cycle_follow`` and each
cycle one entry ``cycle_followed`` with the numbers. Log messages hold ids and
counts only.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import logging

from . import cycles, deadlines
from .dialog_events import _bounded_period, _ensure_obligations, default_due_dates, sync_cycle_events

logger = logging.getLogger(__name__)

# Outlook steps that count as a dispatch of the cycle; ``prepared`` and ``cancelled`` do not.
DISPATCHED = ('processing', 'draft_created', 'failed', 'sent_confirmed')
LEGACY_DISPATCHED = ('draft_created', 'sent_confirmed', 'failed')

# Kinds of change of one employment, in the order of the sentence.
MANAGER = 'manager'
ADDED = 'added'
DROPPED = 'dropped'
UPDATED = 'updated'
KINDS = (MANAGER, ADDED, DROPPED, UPDATED)

FOLLOWING_CYCLES = f"""SELECT c.* FROM cycles c WHERE c.status<>'abgeschlossen'
    AND NOT EXISTS(SELECT 1 FROM word_dispatch_packages p JOIN word_mail_deliveries d ON d.package_id=p.id
        WHERE p.cycle_id=c.id AND d.status IN ({','.join('?' for _ in DISPATCHED)}))
    AND NOT EXISTS(SELECT 1 FROM word_person_corrections w JOIN dialog_cases x ON x.case_id=w.case_id
        WHERE x.cycle_id=c.id AND w.status IN ({','.join('?' for _ in DISPATCHED)}))
    AND NOT EXISTS(SELECT 1 FROM package_events pe JOIN mail_deliveries md ON md.package_event_id=pe.id
        WHERE pe.cycle_id=c.id AND md.status IN ({','.join('?' for _ in LEGACY_DISPATCHED)}))
    ORDER BY c.id"""

# Traces that make a case touched, each a query of case ids for one cycle (parameter: cycle id).
# ``cases``, ``events`` and ``obligations`` are the CTEs of ``TOUCHED_BASE``. A table that does not
# exist (an older schema) is left out by its name in the first position.
TOUCHED_BASE = """WITH cases AS (SELECT case_id,active FROM dialog_cases WHERE cycle_id=?),
    events AS (SELECT de.*,cases.active AS case_active FROM dialog_events de JOIN cases ON cases.case_id=de.legacy_case_id),
    obligations AS (SELECT o.*,events.legacy_case_id AS case_id FROM document_obligations o JOIN events ON events.id=o.dialog_event_id)
"""
TOUCHED = (
    # The case itself: status, scope, dates, rating, agreement or form data set by a return or by hand.
    ('dialog_cases', """SELECT dc.case_id FROM dialog_cases dc JOIN cases ON cases.case_id=dc.case_id
        WHERE dc.status<>'offen' OR dc.official_scope<>'' OR dc.dialog_date<>'' OR dc.period_start<>''
        OR dc.period_end<>'' OR dc.overall_rating_code<>'' OR dc.agreement<>'' OR COALESCE(dc.data_json,'') NOT IN ('','{}')"""),
    # A manual, workbook or other than annual event, a dialog date, or a state a return or HR set.
    ('dialog_events', """SELECT legacy_case_id FROM events WHERE source<>'rule' OR event_type<>'annual' OR dialog_date<>''
        OR status NOT IN ('open','planned','cancelled') OR (status='cancelled' AND case_active=1)"""),
    ('dialog_form_org_units', 'SELECT events.legacy_case_id FROM dialog_form_org_units f JOIN events ON events.id=f.dialog_event_id'),
    # A part received, waived, rejected or fulfilled.
    ('document_obligations', "SELECT case_id FROM obligations WHERE status<>'open' OR required<>1 OR fulfilled_document_id IS NOT NULL"),
    ('hr_part_responsibilities', """SELECT obligations.case_id FROM hr_part_responsibilities r
        JOIN obligations ON obligations.id=r.obligation_id WHERE r.origin<>'preserved'"""),
    ('hr_part_requirements', 'SELECT obligations.case_id FROM hr_part_requirements r JOIN obligations ON obligations.id=r.obligation_id'),
    # An individual deadline; a deadline for the whole cycle is none, nor one the app set with a later
    # dispatch: when all its drafts are discarded, the cycle follows again and nobody decided on the person.
    ('deadline_changes', f"""SELECT obligations.case_id FROM deadline_changes d JOIN obligations ON obligations.id=d.obligation_id
        WHERE d.scope<>'cycle' AND d.reason<>'{deadlines.FOLLOW_UP_REASON}'"""),
    ('reminder_obligations', 'SELECT obligations.case_id FROM reminder_obligations r JOIN obligations ON obligations.id=r.obligation_id'),
    ('hr_reminder_message_parts', """SELECT obligations.case_id FROM hr_reminder_message_parts r
        JOIN obligations ON obligations.id=r.obligation_id"""),
    ('hr_word_returns', 'SELECT obligations.case_id FROM hr_word_returns r JOIN obligations ON obligations.id=r.obligation_id'),
    # Returns, their review and processing.
    ('official_documents', 'SELECT d.case_id FROM official_documents d JOIN cases ON cases.case_id=d.case_id'),
    ('word_pdf_imports', 'SELECT i.case_id FROM word_pdf_imports i JOIN cases ON cases.case_id=i.case_id'),
    ('word_pdf_goal_versions', 'SELECT g.case_id FROM word_pdf_goal_versions g JOIN cases ON cases.case_id=g.case_id'),
    ('hr_return_rule_outcomes', 'SELECT r.case_id FROM hr_return_rule_outcomes r JOIN cases ON cases.case_id=r.case_id'),
    ('hr_return_rule_clarifications', 'SELECT r.case_id FROM hr_return_rule_clarifications r JOIN cases ON cases.case_id=r.case_id'),
    ('feedback_submissions', 'SELECT f.case_id FROM feedback_submissions f JOIN cases ON cases.case_id=f.case_id'),
    ('sap_export_rows', 'SELECT r.case_id FROM sap_export_rows r JOIN cases ON cases.case_id=r.case_id'),
    # Corrections, HR follow-ups and individual outputs, sent or not.
    ('case_corrections', 'SELECT c.case_id FROM case_corrections c JOIN cases ON cases.case_id=c.case_id'),
    ('hr_followups', 'SELECT f.case_id FROM hr_followups f JOIN cases ON cases.case_id=f.case_id'),
    ('word_change_decisions', 'SELECT w.case_id FROM word_change_decisions w JOIN cases ON cases.case_id=w.case_id'),
    ('word_person_corrections', 'SELECT w.case_id FROM word_person_corrections w JOIN cases ON cases.case_id=w.case_id'),
    # Goals and their documents, responsibility changes and other HR events of the case.
    ('hr_goal_events', 'SELECT g.case_id FROM hr_goal_events g JOIN cases ON cases.case_id=g.case_id'),
    ('hr_goal_decisions', 'SELECT g.case_id FROM hr_goal_decisions g JOIN cases ON cases.case_id=g.case_id'),
    ('hr_goal_outputs', 'SELECT g.case_id FROM hr_goal_outputs g JOIN cases ON cases.case_id=g.case_id'),
    # Probation decisions and requests that name the case.
    ('hr_probation_outlook_decisions', """SELECT cases.case_id FROM hr_probation_outlook_decisions p
        JOIN cases ON cases.case_id IN (p.case_id,p.target_case_id)"""),
    ('hr_probation_requests', """SELECT cases.case_id FROM hr_probation_requests p
        JOIN cases ON cases.case_id IN (p.source_case_id,p.review_case_id,p.outlook_case_id)"""),
)
# An explicit decision on a SAP follow-up of the person after the cycle was opened (for example
# «alles bei der bisherigen Führungskraft lassen») keeps the person's cases of that cycle.
DECIDED_PEOPLE = """SELECT DISTINCT c.person_number FROM hr_sap_decisions d JOIN hr_sap_changes c ON c.id=d.change_id
    WHERE d.action LIKE 'followup%' AND julianday(d.created_at)>=julianday(?)"""


@dataclass
class CycleResult:
    """What following changed in one cycle; numbers of employments per kind."""
    cycle_id: int
    label: str
    counts: dict = field(default_factory=lambda: dict.fromkeys(KINDS, 0))

    @property
    def changed(self) -> bool:
        return any(self.counts.values())

    def to_dict(self) -> dict:
        return {'cycle_id': self.cycle_id, 'label': self.label, **self.counts}


def tables(db) -> set:
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def following_cycles(db) -> list:
    """The cycles that follow the master data: not closed and nothing dispatched."""
    return db.execute(FOLLOWING_CYCLES, (*DISPATCHED, *DISPATCHED, *LEGACY_DISPATCHED)).fetchall()


def follows(db, cycle_id) -> bool:
    """Whether the cycle follows the master data by itself (not closed, nothing dispatched)."""
    return any(cycle['id'] == cycle_id for cycle in following_cycles(db))


def take_up(db, cycle, keys, *, now: str = '') -> list[str]:
    """Conversations for planned employments of a cycle that has none, in the open transaction.

    The cases are added exactly as following adds a new person (``follow_employment``
    on the current stock, then the events and the SAP lead); nothing else of the
    cycle changes. ``keys``: ``(person number, employment)``; a key no longer
    planned is left out. Returns the new case ids.
    """
    import_id = db.execute('SELECT MAX(id) FROM sap_imports').fetchone()[0]
    if import_id is None:
        return []
    now = now or datetime.now().astimezone().isoformat(timespec='seconds')
    lines = cycles.planned_lines(db, import_id)
    wanted = planned(lines, cycle['review_year'])
    line_counts = cycles.count_lines(lines)
    audits: list = []
    added = sorted(key for key in set(keys) if key in wanted)
    for key in added:
        follow_employment(db, cycle, [], wanted[key], ('', ''), line_counts, now, audits)
    if audits:
        sync_cycle_events(db, cycle['id'], commit=False)
        for key in added:
            settle_leading(db, cycle, key)
    return [case_id for case_id, _change in audits]


def touched_cases(db, cycle) -> set:
    """Case ids of the cycle with any trace of hand work, return or dispatch."""
    present = tables(db)
    parts = [sql for table, sql in TOUCHED if table in present]
    found = {r[0] for r in db.execute(TOUCHED_BASE + ' UNION '.join(parts), (cycle['id'],)) if r[0]}
    if 'hr_sap_decisions' in present:
        people = {r[0] for r in db.execute(DECIDED_PEOPLE, (cycle['created_at'],))}
        if people:
            found |= {r['case_id'] for r in db.execute('SELECT case_id,employee_pn FROM dialog_cases WHERE cycle_id=?',
                                                         (cycle['id'],)) if r['employee_pn'] in people}
    return found


def cycle_cases(db, cycle_id) -> list[dict]:
    """The cases of a cycle with their employment key and their annual event, if any."""
    return [dict(r) for r in db.execute('''SELECT dc.*,
            COALESCE(NULLIF(dc.employment_assignment,''),NULLIF(e.employment_assignment,''),'1') AS assignment,
            de.id AS event_db_id,de.status AS event_status,de.required_scope,de.source_reason,
            de.period_start AS event_period_start,de.period_end AS event_period_end,de.sap_leading,de.employment_id
        FROM dialog_cases dc JOIN employees e ON e.pn=dc.employee_pn
        LEFT JOIN dialog_events de ON de.legacy_case_id=dc.case_id AND de.event_type='annual' AND de.source='rule'
        WHERE dc.cycle_id=? ORDER BY dc.id''', (cycle_id,))]


def frozen_employments(cases, touched) -> set:
    """Employments with at least one touched case; none of their cases follows."""
    return {(c['employee_pn'], c['assignment']) for c in cases if c['case_id'] in touched}


def following_case_ids(db) -> set:
    """Case ids that follow the master data by themselves (read only)."""
    result = set()
    for cycle in following_cycles(db):
        cases = cycle_cases(db, cycle['id'])
        frozen = frozen_employments(cases, touched_cases(db, cycle))
        result |= {c['case_id'] for c in cases if (c['employee_pn'], c['assignment']) not in frozen}
    return result


def follow(db, *, user_id=None, now: str = '') -> list[dict]:
    """Let every following cycle follow the stock, in the open transaction; the changed cycles with numbers.

    Idempotent: a second run on the same stock changes nothing.
    """
    import_id = db.execute('SELECT MAX(id) FROM sap_imports').fetchone()[0]
    if import_id is None:
        return []
    now = now or datetime.now().astimezone().isoformat(timespec='seconds')
    lines = cycles.planned_lines(db, import_id)
    results = []
    for cycle in following_cycles(db):
        result = follow_cycle(db, cycle, import_id, lines, user_id=user_id, now=now)
        if result.changed:
            results.append(result.to_dict())
    return results


def follow_cycle(db, cycle, import_id, lines, *, user_id=None, now: str) -> CycleResult:
    result = CycleResult(cycle['id'], f"{cycle['review_year']}/{cycle['outlook_year']}")
    cases = cycle_cases(db, cycle['id'])
    frozen = frozen_employments(cases, touched_cases(db, cycle))
    free = [c for c in cases if (c['employee_pn'], c['assignment']) not in frozen]
    release_preserved(db, [c['event_db_id'] for c in free if c['event_db_id']])
    wanted = planned(lines, cycle['review_year'])
    existing: dict = {}
    for case in free:
        existing.setdefault((case['employee_pn'], case['assignment']), []).append(case)
    if cycle['sap_import_id'] != import_id:
        db.execute('UPDATE cycles SET sap_import_id=? WHERE id=?', (import_id, cycle['id']))
    dates = {r['pn']: (r['entry_date'], r['exit_date']) for r in db.execute('SELECT pn,entry_date,exit_date FROM employees')}
    line_counts = cycles.count_lines(lines)
    changed_keys, audits = set(), []
    for key in sorted((set(existing) | set(wanted)) - frozen):
        kind = follow_employment(db, cycle, existing.get(key, []), wanted.get(key, {}), dates.get(key[0], ('', '')),
                                 line_counts, now, audits)
        if kind:
            result.counts[kind] += 1
            changed_keys.add(key)
    if changed_keys:  # events for the added cases (and any kept case still without one)
        sync_cycle_events(db, cycle['id'], commit=False)
    for key in sorted(changed_keys):
        settle_leading(db, cycle, key)
    for case_id, change in audits:
        audit(db, user_id, 'cycle_follow', 'dialog_case', case_id, {'cycle_id': cycle['id'], 'change': change}, now)
    if result.changed:
        audit(db, user_id, 'cycle_followed', 'cycle', str(cycle['id']), {**result.counts, 'import_id': import_id}, now)
        logger.info('Cycle %s followed the master data: %s', cycle['id'],
                    ', '.join(f'{kind} {count}' for kind, count in result.counts.items()))
    return result


def planned(lines, review_year) -> dict:
    """(person, employment) -> {manager: line, scope, reason} as ``create_cycle`` would plan them."""
    result: dict = {}
    for line in lines:
        scope, reason = cycles._suggest_scope(line['exit_date'], line['probation_end'], review_year, line['entry_date'])
        result.setdefault((line['employee_pn'], line['employment_assignment']), {})[line['manager_pn']] = (line, scope, reason)
    return result


def follow_employment(db, cycle, cases, wanted, dates, line_counts, now, audits) -> str:
    """Bring the cases of one untouched employment to the plan; the kind of change, or ''."""
    before = {c['manager_pn'] for c in cases if c['active']}
    by_manager: dict = {}
    for case in cases:  # the active case first, should a manager have two
        if case['manager_pn'] not in by_manager or case['active']:
            by_manager[case['manager_pn']] = case
    updated = False
    for case in cases:
        if case['active'] and case['manager_pn'] not in wanted:
            drop(db, case, now)
            audits.append((case['case_id'], DROPPED))
    for manager, (line, scope, reason) in sorted(wanted.items()):
        case = by_manager.get(manager)
        if case is None:
            case_id = cycles.free_case_id(db, cycles.planned_case_id(cycle['review_year'], line, line_counts))
            db.execute('''INSERT INTO dialog_cases(case_id,cycle_id,employee_pn,employment_assignment,manager_pn,
                suggested_scope,suggestion_reason,status,data_json,active,updated_at) VALUES (?,?,?,?,?,?,?,'offen','',1,?)''',
                (case_id, cycle['id'], line['employee_pn'], line['employment_assignment'], manager, scope, reason, now))
            audits.append((case_id, ADDED))
            continue
        if not case['active']:
            db.execute('UPDATE dialog_cases SET active=1,updated_at=? WHERE id=?', (now, case['id']))
            audits.append((case['case_id'], 'reactivated'))
        if refresh(db, cycle, case, scope, reason, dates, now):
            updated = True
            if case['active']:
                audits.append((case['case_id'], UPDATED))
    after = set(wanted)
    if not before and after:
        return ADDED
    if before and not after:
        return DROPPED
    if before != after:
        return MANAGER
    return UPDATED if updated else ''


def drop(db, case, now):
    """The case is no longer planned: inactive, its event cancelled and no longer leading."""
    db.execute('UPDATE dialog_cases SET active=0,updated_at=? WHERE id=?', (now, case['id']))
    db.execute("UPDATE dialog_events SET status='cancelled',sap_leading=0,updated_at=? WHERE legacy_case_id=?",
               (now, case['case_id']))


def refresh(db, cycle, case, scope, reason, dates, now) -> bool:
    """Scope, reason, period and parts of a kept case as planned now; whether anything changed."""
    changed = False
    if (case['suggested_scope'], case['suggestion_reason']) != (scope, reason):
        db.execute('UPDATE dialog_cases SET suggested_scope=?,suggestion_reason=?,updated_at=? WHERE id=?',
                   (scope, reason, now, case['id']))
        changed = True
    if not case['event_db_id']:
        return changed  # sync_cycle_events creates the event of a case without one
    start, end = _bounded_period(cycle['review_year'], dates[0], dates[1])
    current = (case['required_scope'], case['source_reason'], case['event_period_start'], case['event_period_end'],
               case['event_status'])
    if current != (scope, reason, start, end, 'open'):
        leading = case['sap_leading'] if scope in ('full', 'review_only') else 0
        db.execute('''UPDATE dialog_events SET required_scope=?,source_reason=?,period_start=?,period_end=?,status='open',
            sap_leading=?,updated_at=? WHERE id=?''', (scope, reason, start, end, leading, now, case['event_db_id']))
        changed = True
    return parts(db, cycle, case, scope, now) or changed


def parts(db, cycle, case, scope, now) -> bool:
    """The required parts of the scope: missing ones are added, others removed (they carry no trace)."""
    expected = {'full': {'review', 'outlook'}, 'review_only': {'review'}, 'outlook_only': {'outlook'}, 'none': {'no_md'}}[scope]
    present = {r['document_kind']: r['id'] for r in db.execute(
        'SELECT id,document_kind FROM document_obligations WHERE dialog_event_id=?', (case['event_db_id'],))}
    surplus = [present[kind] for kind in present if kind not in expected]
    for obligation_id in surplus:
        db.execute('DELETE FROM document_obligations WHERE id=?', (obligation_id,))
    if expected - set(present):
        review_due, outlook_due = default_due_dates(cycle['review_year'])
        event_id = db.execute('SELECT event_id FROM dialog_events WHERE id=?', (case['event_db_id'],)).fetchone()[0]
        _ensure_obligations(db, event_db_id=case['event_db_id'], event_id=event_id, scope=scope,
                            review_due_date=cycle['review_due_date'] or review_due,
                            outlook_due_date=cycle['outlook_due_date'] or outlook_due, created_at=now)
    return bool(surplus) or bool(expected - set(present))


def release_preserved(db, event_ids):
    """Remove the frozen basis of following parts (``origin='preserved'``): they read the stock again."""
    for start in range(0, len(event_ids), 500):
        chunk = event_ids[start:start + 500]
        db.execute(f'''DELETE FROM hr_part_responsibilities WHERE origin='preserved' AND obligation_id IN
            (SELECT id FROM document_obligations WHERE dialog_event_id IN ({','.join('?' for _ in chunk)}))''', chunk)


def settle_leading(db, cycle, key):
    """At most one active review case of a changed employment leads for SAP.

    A single review leads, as ``sync_cycle_events`` plans it. Of several reviews none leads by
    itself; the one HR chose (``dialog_events.set_leading_sap_event``) keeps leading. Anything
    else of the employment stops leading.
    """
    rows = db.execute('''SELECT de.id,de.sap_leading,de.employment_id,dc.suggested_scope FROM dialog_cases dc
        JOIN employees e ON e.pn=dc.employee_pn JOIN dialog_events de ON de.legacy_case_id=dc.case_id
        WHERE dc.cycle_id=? AND dc.employee_pn=? AND dc.active=1 AND de.status<>'cancelled'
        AND COALESCE(NULLIF(dc.employment_assignment,''),NULLIF(e.employment_assignment,''),'1')=?
        ORDER BY dc.id''', (cycle['id'], key[0], key[1])).fetchall()
    reviews = [r for r in rows if r['suggested_scope'] in ('full', 'review_only')]
    chosen = next((r for r in reviews if r['sap_leading']), None)
    lead = reviews[0] if len(reviews) == 1 else chosen
    for row in rows:
        if row['sap_leading'] and (lead is None or row['id'] != lead['id']):
            db.execute('UPDATE dialog_events SET sap_leading=0 WHERE id=?', (row['id'],))
    if lead is not None and not lead['sap_leading'] and not db.execute(
            'SELECT 1 FROM dialog_events WHERE employment_id=? AND review_year=? AND sap_leading=1 AND id<>?',
            (lead['employment_id'], cycle['review_year'], lead['id'])).fetchone():
        db.execute('UPDATE dialog_events SET sap_leading=1 WHERE id=?', (lead['id'],))


def audit(db, user_id, action, object_type, object_id, details, now):
    db.execute('INSERT INTO audit_log(user_id,action,object_type,object_id,details_json,created_at) VALUES (?,?,?,?,?,?)',
               (user_id, action, object_type, object_id, json.dumps(details, sort_keys=True), now))


# --- Sentences -------------------------------------------------------------------------------------

def number(value) -> str:
    return f'{int(value):,}'.replace(',', "'")


def sentence(item: dict) -> str:
    """«Durchlauf 2025/2026 angepasst: 7 mit neuer Führungskraft, 3 neu, 2 entfallen.»"""
    texts = {MANAGER: 'mit neuer Führungskraft', ADDED: 'neu', DROPPED: 'entfallen', UPDATED: 'mit geänderten Angaben'}
    pieces = [f'{number(item[kind])} {texts[kind]}' for kind in KINDS if item.get(kind)]
    return f"Durchlauf {item['label']} angepasst: {', '.join(pieces)}." if pieces else ''


def settled_sentence(count) -> str:
    """«12 frühere Entscheide haben sich damit erledigt.»; '' for none."""
    if not count:
        return ''
    return f'{number(count)} {"früherer Entscheid hat" if count == 1 else "frühere Entscheide haben"} sich damit erledigt.'


def sentences(items) -> list[str]:
    return [text for text in (sentence(item) for item in items or ()) if text]
