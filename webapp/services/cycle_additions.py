"""New people for a cycle after its first dispatch: one proposal, one decision for all.

Before anything of a cycle is dispatched, the cycle follows the master data by
itself (``cycle_follow``): a new person gets a conversation with the next
upload. Afterwards it no longer follows. People and employments that the
opening of the cycle would plan on the current stock (``cycles.planned_lines``)
but that have no active conversation in the cycle are then proposed here, as
one number on the cycle page:

* ``proposal``  the people proposed now. Left out: people HR decided on in the
                SAP comparison after the cycle was opened (``DECIDED_PEOPLE``),
                people with an open decision there, and people HR declined
                for this cycle before.
* ``take_up``   «Alle N aufnehmen»: the conversations are created as following
                creates them (``cycle_follow.take_up``); their documents are
                then ready on the page «Versand» by themselves.
* ``decline``   «Nicht aufnehmen»: kept per person and employment, so the
                proposal does not come back, also after the next upload.

Both act only on the people HR saw (``keys``) that are still proposed. Each
decision is stored in ``hr_cycle_additions`` (migration 022) with user and
time; the audit entry holds the cycle and the number only, never names or
person numbers.
"""
from __future__ import annotations

from dataclasses import dataclass

from . import cycle_follow, return_decisions as decisions

ADDED = 'added'
DECLINED = 'declined'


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
    """Migration 022 is present."""
    try:
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name='hr_cycle_additions'").fetchone() is not None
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
        created = cycle_follow.take_up(db, cycle, chosen, now=stamp) if decision == ADDED else []
        for person, assignment in chosen:
            db.execute('''INSERT INTO hr_cycle_additions(cycle_id,person_number,assignment_number,decision,user_id,created_at)
                VALUES (?,?,?,?,?,?) ON CONFLICT(cycle_id,person_number,assignment_number) DO UPDATE SET
                decision=excluded.decision,user_id=excluded.user_id,created_at=excluded.created_at''',
                       (cycle_id, person, assignment, decision, user_id, stamp))
        for case_id in created:
            decisions._audit(db, user_id, 'cycle_addition', 'dialog_case', case_id, {'cycle_id': cycle_id}, stamp)
        decisions._audit(db, user_id, 'cycle_additions', 'cycle', cycle_id,
                         {'decision': decision, 'people': len(chosen), 'cases': len(created)}, stamp)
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
