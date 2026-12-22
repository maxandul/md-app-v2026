"""New people for a cycle after its first dispatch: taken up by the app, or one decision for all.

Before anything of a cycle is dispatched, the cycle follows the master data by
itself (``cycle_follow``): a new person gets a conversation with the next
upload. Afterwards it no longer follows. People and employments that the
opening of the cycle would plan on the current stock (``cycles.planned_lines``)
but that have no active conversation in the cycle are then proposed here.
The proposal is the definition of a clear new person: after master data are
written, the running cycle takes them up by itself (``take_up_by_app``).
What is left is shown as one number on the cycle page:

* ``proposal``  the people proposed now. Left out: people HR decided on in the
                SAP comparison after the cycle was opened (``DECIDED_PEOPLE``),
                people with an open decision there, and people HR declined
                for this cycle before.
* ``take_up``   «Alle N aufnehmen»: the conversations are created as following
                creates them (``cycle_follow.take_up``); their documents are
                then ready on the page «Versand» by themselves.
* ``decline``   «Nicht aufnehmen»: kept per person and employment, so the
                proposal does not come back, also after the next upload.
* ``take_up_by_app``  the same as ``take_up`` for everybody proposed for the
                running cycle, in the transaction of the master data takeover.
* ``withdraw``  «Doch nicht aufnehmen» for one person the app took up, as long
                as nothing happened to the conversation: it is dropped as a
                following cycle drops one, and kept as declined.

Both act only on the people HR saw (``keys``) that are still proposed. Each
decision is stored in ``hr_cycle_additions`` (migration 022) with user and
time; a take-up by the app is marked ``by_app`` (migration 024) and has no
user, and so are its audit entries. The audit entries hold the cycle and the
number only, never names or person numbers.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging

from . import cycle_follow, return_decisions as decisions
from .outlook_lock import serialized_goal_delivery

logger = logging.getLogger(__name__)

ADDED = 'added'
DECLINED = 'declined'
# Outputs of a conversation that do not count as dispatched (``cycle_follow.DISPATCHED``).
NOT_DISPATCHED = ('prepared', 'cancelled')


@dataclass(frozen=True)
class Candidate:
    """A person and employment proposed for the cycle, with the manager the opening would choose."""
    person_number: str
    assignment: str
    name: str
    manager_pn: str
    manager_name: str

    @property
    def key(self) -> str:
        return f'{self.person_number}|{self.assignment}'


def available(db) -> bool:
    """Migrations 022 and 024 are present."""
    try:
        return db.execute("SELECT 1 FROM pragma_table_info('hr_cycle_additions') WHERE name='by_app'").fetchone() is not None
    except Exception:
        return False


def parse_keys(values) -> set[tuple[str, str]]:
    """``person|employment`` values of the form, as keys; anything else is ignored."""
    keys = set()
    for value in values:
        person, _sep, assignment = str(value).partition('|')
        if person.strip() and assignment.strip():
            keys.add((person.strip(), assignment.strip()))
    return keys


def _cycle(db, cycle_id):
    return db.execute('SELECT * FROM cycles WHERE id=?', (cycle_id,)).fetchone()


def _held_people(db, cycle) -> set[str]:
    """People HR decided on in the SAP comparison since the opening, or with a decision still open there."""
    from . import sap_overview, sap_staging
    if not sap_staging.available(db):
        return set()
    people = {row[0] for row in db.execute(cycle_follow.DECIDED_PEOPLE, (cycle['created_at'],))}
    people |= {row[0] for row in db.execute(
        'SELECT DISTINCT person_number FROM hr_sap_changes WHERE ' + sap_overview.OPEN_FILTER)}
    return people


def _declined(db, cycle_id) -> set[tuple[str, str]]:
    if not available(db):
        return set()
    return {(row[0], row[1]) for row in db.execute(
        'SELECT person_number,assignment_number FROM hr_cycle_additions WHERE cycle_id=? AND decision=?',
        (cycle_id, DECLINED))}


def proposal(db, cycle_id) -> list[Candidate]:
    """The people proposed for the cycle now, by name; empty while the cycle follows by itself. Reads only."""
    cycle = _cycle(db, cycle_id)
    if cycle is None or cycle['status'] == 'abgeschlossen' or not available(db):
        return []
    if cycle_follow.follows(db, cycle_id):
        return []
    import_id = db.execute('SELECT MAX(id) FROM sap_imports').fetchone()[0]
    if import_id is None:
        return []
    from . import cycles
    wanted = cycle_follow.planned(cycles.planned_lines(db, import_id), cycle['review_year'])
    present = {(case['employee_pn'], case['assignment']) for case in cycle_follow.cycle_cases(db, cycle_id)
               if case['active']}
    held = _held_people(db, cycle)
    declined = _declined(db, cycle_id)
    keys = [key for key in wanted if key not in present and key[0] not in held and key not in declined]
    if not keys:
        return []
    names = {row['pn']: f"{row['first_name'] or ''} {row['last_name'] or ''}".strip()
             for row in db.execute('SELECT pn,first_name,last_name FROM employees')}
    result = []
    for person, assignment in keys:
        manager = sorted(wanted[(person, assignment)])[0]
        result.append(Candidate(person, assignment, names.get(person) or 'Person ohne Namen', manager,
                                names.get(manager) or 'Führungskraft ohne Namen'))
    return sorted(result, key=lambda item: (item.name, item.person_number, item.assignment))


def count(db, cycle_id) -> int:
    """How many people are proposed for the cycle now."""
    return len(proposal(db, cycle_id))


def _store(db, cycle, chosen, decision: str, *, user_id, stamp, by_app=False) -> int:
    """Carry out ``decision`` for the keys ``chosen`` in the open transaction; the number of new cases.

    ``by_app``: the app took them up (no user); the audit entries say so.
    """
    created = cycle_follow.take_up(db, cycle, chosen, now=stamp) if decision == ADDED else []
    for person, assignment in chosen:
        db.execute('''INSERT INTO hr_cycle_additions(cycle_id,person_number,assignment_number,decision,user_id,created_at,by_app)
            VALUES (?,?,?,?,?,?,?) ON CONFLICT(cycle_id,person_number,assignment_number) DO UPDATE SET
            decision=excluded.decision,user_id=excluded.user_id,created_at=excluded.created_at,by_app=excluded.by_app''',
                   (cycle['id'], person, assignment, decision, user_id, stamp, int(by_app)))
    marker = {'by_app': True} if by_app else {}
    for case_id in created:
        decisions._audit(db, user_id, 'cycle_addition', 'dialog_case', case_id, {'cycle_id': cycle['id'], **marker}, stamp)
    decisions._audit(db, user_id, 'cycle_additions', 'cycle', cycle['id'],
                     {'decision': decision, 'people': len(chosen), 'cases': len(created), **marker}, stamp)
    return len(created)


def _decide(db, cycle_id, keys, decision: str, *, user_id=None) -> int:
    """Store ``decision`` for the people HR saw that are still proposed; the number. Raises ValueError."""
    if not available(db):
        raise ValueError('Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    shown = parse_keys(keys)
    stamp = decisions.now()
    try:
        db.execute('BEGIN IMMEDIATE')
        cycle = _cycle(db, cycle_id)
        current = {(item.person_number, item.assignment) for item in proposal(db, cycle_id)}
        chosen = sorted(current & shown)
        if cycle is None or not chosen:
            raise ValueError('Es ist niemand mehr vorgeschlagen. Bitte die Seite neu laden.')
        _store(db, cycle, chosen, decision, user_id=user_id, stamp=stamp)
        db.commit()
    except Exception:
        # Nothing of a decision that did not go through stays behind, whatever stopped it.
        decisions._rollback(db)
        raise
    return len(chosen)


def take_up(db, cycle_id, keys, *, user_id=None) -> int:
    """«Alle N aufnehmen»: conversations for the people shown that are still proposed. Raises ValueError."""
    return _decide(db, cycle_id, keys, ADDED, user_id=user_id)


def decline(db, cycle_id, keys, *, user_id=None) -> int:
    """«Nicht aufnehmen»: the people shown are no longer proposed for this cycle. Raises ValueError."""
    return _decide(db, cycle_id, keys, DECLINED, user_id=user_id)


# --- Taken up by the app ---------------------------------------------------------------------------

AUTO_SAVEPOINT = 'cycle_additions_by_app'


def running_cycle(db):
    """The cycle new people go into: the one the cycle page opens by default (``dispatch_summary``)."""
    from .dispatch_summary import current_cycle
    return current_cycle(db)


def take_up_by_app(db) -> list[dict]:
    """Take up everybody proposed for the running cycle, in the open transaction of a master data takeover.

    The same as «Alle N aufnehmen» (``_store``), without a user. Runs in a savepoint: should it
    fail, the master data stay taken over, nothing of the take-up remains and the people stay
    proposed on the cycle page. Returns ``[{cycle_id, label, people}]`` when anybody was taken up.
    """
    if not available(db):
        return []
    cycle = running_cycle(db)
    if cycle is None:
        return []
    db.execute(f'SAVEPOINT {AUTO_SAVEPOINT}')
    try:
        chosen = sorted((item.person_number, item.assignment) for item in proposal(db, cycle['id']))
        if chosen:
            _store(db, cycle, chosen, ADDED, user_id=None, stamp=decisions.now(), by_app=True)
        db.execute(f'RELEASE SAVEPOINT {AUTO_SAVEPOINT}')
    except Exception as exc:
        db.execute(f'ROLLBACK TO SAVEPOINT {AUTO_SAVEPOINT}')
        db.execute(f'RELEASE SAVEPOINT {AUTO_SAVEPOINT}')
        logger.warning('Cycle %s: new people not taken up by the app (%s); they stay proposed',
                       cycle['id'], type(exc).__name__)
        return []
    if not chosen:
        return []
    logger.info('Cycle %s: %s new people taken up by the app', cycle['id'], len(chosen))
    return [{'cycle_id': cycle['id'], 'label': f"{cycle['review_year']}/{cycle['outlook_year']}", 'people': len(chosen)}]


def added_sentence(count: int) -> str:
    """«2 neue Personen in den laufenden Durchlauf aufgenommen. Ihre Unterlagen stehen beim Versand bereit.»"""
    from .return_overview import number
    return (f"{number(count)} {'neue Person' if count == 1 else 'neue Personen'} in den laufenden Durchlauf "
            'aufgenommen. Ihre Unterlagen stehen beim Versand bereit.')


def _untouched(case_ids, touched, outputs) -> bool:
    """Nothing happened to the conversations yet: no trace (``cycle_follow.TOUCHED``) and nothing dispatched.

    ``touched``: ``cycle_follow.touched_cases`` of the cycle; ``outputs``: ``sap_overview.dispatch_states``.
    """
    return not (case_ids & touched) and all(
        status in NOT_DISPATCHED for (case_id, _kind), values in outputs.items() if case_id in case_ids
        for status, _moment, _manager in values)


def by_app(db, cycle_id) -> list[dict]:
    """The people the app took up in this cycle and that are still in it, with whether HR can withdraw them.

    Only for a cycle that is not closed. Each: key, name, manager name, the date, the person's
    file, and ``withdrawable`` while nothing happened to the conversation.
    """
    cycle = _cycle(db, cycle_id)
    if cycle is None or cycle['status'] == 'abgeschlossen' or not available(db):
        return []
    rows = db.execute('''SELECT a.person_number,a.assignment_number,a.created_at,e.first_name,e.last_name
        FROM hr_cycle_additions a LEFT JOIN employees e ON e.pn=a.person_number
        WHERE a.cycle_id=? AND a.decision=? AND a.by_app=1 ORDER BY e.last_name,e.first_name,a.person_number''',
                      (cycle_id, ADDED)).fetchall()
    if not rows:
        return []
    cases: dict = {}
    for case in cycle_follow.cycle_cases(db, cycle_id):
        if case['active']:
            cases.setdefault((case['employee_pn'], case['assignment']), []).append(case)
    touched = cycle_follow.touched_cases(db, cycle)
    from .sap_overview import dispatch_states
    states = dispatch_states(db, {c['case_id'] for values in cases.values() for c in values})
    names = {row['pn']: f"{row['first_name'] or ''} {row['last_name'] or ''}".strip()
             for row in db.execute('SELECT pn,first_name,last_name FROM employees')}
    result = []
    for row in rows:
        mine = cases.get((row['person_number'], row['assignment_number']), [])
        if not mine:
            continue
        result.append({'key': f"{row['person_number']}|{row['assignment_number']}", 'person_number': row['person_number'],
                       'name': f"{row['first_name'] or ''} {row['last_name'] or ''}".strip() or 'Person ohne Namen',
                       'manager_name': ', '.join(sorted(names.get(c['manager_pn']) or 'Führungskraft ohne Namen' for c in mine)),
                       'created_at': row['created_at'],
                       'withdrawable': _untouched({c['case_id'] for c in mine}, touched, states)})
    return result


@serialized_goal_delivery
def withdraw(db, cycle_id, key, *, user_id=None) -> str:
    """«Doch nicht aufnehmen»: drop the conversations of one person the app took up; the person's name.

    Only while nothing happened to them (``_untouched``). The conversations are dropped as a
    following cycle drops one (``cycle_follow.drop``), and the person is kept as declined so the
    app does not take them up again. Raises ValueError.
    """
    keys = parse_keys([key])
    if not available(db) or len(keys) != 1:
        raise ValueError('Diese Person ist nicht von der App aufgenommen. Bitte die Seite neu laden.')
    person, assignment = keys.pop()
    stamp = decisions.now()
    try:
        db.execute('BEGIN IMMEDIATE')
        cycle = _cycle(db, cycle_id)
        added = db.execute('''SELECT 1 FROM hr_cycle_additions WHERE cycle_id=? AND person_number=? AND assignment_number=?
            AND decision=? AND by_app=1''', (cycle_id, person, assignment, ADDED)).fetchone()
        if cycle is None or cycle['status'] == 'abgeschlossen' or not added:
            raise ValueError('Diese Person ist nicht von der App aufgenommen. Bitte die Seite neu laden.')
        cases = [case for case in cycle_follow.cycle_cases(db, cycle_id)
                 if case['active'] and (case['employee_pn'], case['assignment']) == (person, assignment)]
        from .sap_overview import dispatch_states
        case_ids = {case['case_id'] for case in cases}
        if not _untouched(case_ids, cycle_follow.touched_cases(db, cycle), dispatch_states(db, case_ids)):
            raise ValueError('Am Gespräch ist schon etwas geschehen. Öffne die Akte der Person und entscheide dort.')
        for case in cases:
            cycle_follow.drop(db, case, stamp)
            decisions._audit(db, user_id, 'cycle_addition_withdrawn', 'dialog_case', case['case_id'],
                             {'cycle_id': cycle_id}, stamp)
        db.execute('''UPDATE hr_cycle_additions SET decision=?,user_id=?,created_at=?,by_app=0
            WHERE cycle_id=? AND person_number=? AND assignment_number=?''',
                   (DECLINED, user_id, stamp, cycle_id, person, assignment))
        decisions._audit(db, user_id, 'cycle_additions', 'cycle', cycle_id,
                         {'decision': 'withdrawn', 'people': 1, 'cases': len(cases)}, stamp)
        name = db.execute('SELECT first_name,last_name FROM employees WHERE pn=?', (person,)).fetchone()
        db.commit()
    except Exception:
        decisions._rollback(db)
        raise
    return f'{name[0] or ""} {name[1] or ""}'.strip() if name else 'Die Person'
