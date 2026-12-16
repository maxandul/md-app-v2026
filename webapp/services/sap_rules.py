"""Rules for the automatic takeover of a SAP export: one verdict per person row.

The rules only read the values they are given. They never touch the database,
so the same functions serve the takeover and the tests.

A verdict says whether the row is taken over at once (``apply``) or waits for
a decision of HR (``hold``), whether a follow-up check of the conversations is
opened (``open``) or not (``none``), and why, always as fixed codes:

* ``conflict`` / ``missing`` / ``excluded`` hold the row.
* ``exited``: a person missing from the export is marked as left (``exit``)
  only when every active employment in the stock has an exit date in the past
  and the person has no open required conversation part, neither as employee
  nor as manager. Every other missing person is held.
* ``new``, ``unchanged`` and cosmetic changes are taken over without follow-up.
* A structural change (``sap_views.structural_change``) opens a follow-up only
  when the person has open required conversation parts as employee; the codes
  name the kind of change.
* ``manager_leaves`` opens a follow-up when a manager who still has open
  conversation parts leaves or becomes inactive: the documents wait with
  someone who is going.

Notices are counted only and never hold a row: ``no_manager`` marks an active
person who has no active responsible manager after the takeover; the next
cycle would silently plan no conversation for that person.
``manager_email_kept`` marks a row whose file empties the mail address of a
manager who still has open conversation parts: the row is taken over, but the
address in the stock is kept (``effective_after``).

``file_stop`` decides whether the whole file needs one confirmation before
anything is taken over.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .sap_views import structural_change


APPLY = 'apply'
HOLD = 'hold'
EXIT = 'exit'

FOLLOWUP_NONE = 'none'
FOLLOWUP_OPEN = 'open'

# Reasons to hold a row.
CONFLICT = 'conflict'
MISSING = 'missing'
EXCLUDED = 'excluded'

# Reason to mark a missing person as left without a decision.
EXITED = 'exited'

# Reasons for an open follow-up after a structural change.
MANAGER_CHANGED = 'manager_changed'
EXIT_OR_INACTIVE = 'exit_or_inactive'
DATES_CHANGED = 'dates_changed'
EMPLOYMENT_CHANGED = 'employment_changed'
MANAGER_LEAVES = 'manager_leaves'

# Notices; counted, never a reason to hold.
NO_MANAGER = 'no_manager'
MANAGER_EMAIL_KEPT = 'manager_email_kept'

# File stop: the file waits for one confirmation.
STOP_MISSING_COLUMNS = 'missing_columns'
STOP_MANY_MISSING = 'many_missing'
STOP_MANY_NEW = 'many_new'
STOP_MANY_EMAILS_REMOVED = 'many_emails_removed'

# Shares above which a file deviates too much from the stock (strictly greater).
MISSING_SHARE_LIMIT = 0.10        # missing people / active people in the stock
NEW_SHARE_LIMIT = 0.20            # new people / people in the file
EMAIL_REMOVED_SHARE_LIMIT = 0.05  # emptied mail addresses / people in the stock

HOLD_REASONS = (CONFLICT, MISSING, EXCLUDED)
FOLLOWUP_REASONS = (MANAGER_CHANGED, EXIT_OR_INACTIVE, DATES_CHANGED, EMPLOYMENT_CHANGED, MANAGER_LEAVES)
NOTICES = (NO_MANAGER, MANAGER_EMAIL_KEPT)
STOP_CODES = (STOP_MISSING_COLUMNS, STOP_MANY_MISSING, STOP_MANY_NEW, STOP_MANY_EMAILS_REMOVED)


@dataclass(frozen=True)
class PersonFacts:
    """What the rules need to know about a person beside the row itself.

    Open parts count only where they do not follow the master data by themselves:
    parts of a cycle without dispatch follow with the takeover (``cycle_follow``).
    """
    open_parts_as_employee: bool = False
    open_parts_as_manager: bool = False


@dataclass(frozen=True)
class Verdict:
    action: str
    followup: str
    reasons: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()


@dataclass(frozen=True)
class FileStop:
    codes: tuple[str, ...]
    numbers: dict


def judge(category: str, before: dict, after: dict, issues=(), facts: PersonFacts = PersonFacts(),
          known_people=frozenset(), today: str = '') -> Verdict:
    """The verdict for one row; ``known_people`` are the people active after the takeover."""
    if category == 'excluded':
        return Verdict(HOLD, FOLLOWUP_NONE, (EXCLUDED,))
    if category == 'missing' or not after:
        if category == 'missing' and has_left(before, today) and not (
                facts.open_parts_as_employee or facts.open_parts_as_manager):
            return Verdict(EXIT, FOLLOWUP_NONE, (EXITED,))
        return Verdict(HOLD, FOLLOWUP_NONE, (MISSING,))
    if category == 'conflict' or any(issue.get('blocking') for issue in issues):
        return Verdict(HOLD, FOLLOWUP_NONE, (CONFLICT,))
    notices = ()
    if category == 'changed' and email_removed(before, after) and facts.open_parts_as_manager:
        notices += (MANAGER_EMAIL_KEPT,)
    if without_manager(after, known_people):
        notices += (NO_MANAGER,)
    if category == 'changed' and structural_change(before, after):
        kinds = change_kinds(before, after)
        reasons = kinds if facts.open_parts_as_employee else ()
        if facts.open_parts_as_manager and EXIT_OR_INACTIVE in kinds:
            reasons += (MANAGER_LEAVES,)
        if reasons:
            return Verdict(APPLY, FOLLOWUP_OPEN, reasons, notices)
    return Verdict(APPLY, FOLLOWUP_NONE, (), notices)


def email_removed(before: dict, after: dict) -> bool:
    """The file empties a mail address that is filled in the stock."""
    if not before or not after:
        return False
    old = (before.get('person') or {}).get('email') or ''
    new = (after.get('person') or {}).get('email') or ''
    return bool(str(old).strip()) and not str(new).strip()


def effective_after(verdict: Verdict, before: dict, after: dict) -> dict:
    """The value to write: the file's value, with the stock's mail address where it is kept."""
    if MANAGER_EMAIL_KEPT not in verdict.notices:
        return after
    person = {**after['person'], 'email': before['person']['email']}
    return {**after, 'person': person}


def has_left(before: dict, today: str = '') -> bool:
    """An active person whose active employments in the stock all have an exit date in the past."""
    if not before or not before.get('active'):
        return False
    today = today or date.today().isoformat()
    employments = before.get('employments') or []
    current = [e for e in employments if e.get('active', 1)] or employments
    return bool(current) and all(e.get('exit_date') and str(e['exit_date'])[:10] < today for e in current)


def without_manager(after: dict, known_people) -> bool:
    """An active person whose employments name no manager who is active after the takeover."""
    if not after or not after.get('active'):
        return False
    employments = after.get('employments') or []
    active = [e for e in employments if e.get('active', 1)] or employments
    managers = {str(pn) for e in active for pn in e.get('managers') or []}
    return not managers & set(known_people)


def change_kinds(before: dict, after: dict) -> tuple[str, ...]:
    """The kinds of a structural change of the person's own employment, in a fixed order."""
    old = {e['assignment_number']: e for e in before.get('employments', [])}
    new = {e['assignment_number']: e for e in after.get('employments', [])}
    common = [a for a in old if a in new]
    kinds = set()
    if any(old[a].get('managers') != new[a].get('managers') for a in common):
        kinds.add(MANAGER_CHANGED)
    deactivated = (before.get('active') and not after.get('active')) or any(
        old[a].get('active') and not new[a].get('active') for a in common)
    exit_set = any(not old[a].get('exit_date') and new[a].get('exit_date') for a in common)
    if deactivated or exit_set:
        kinds.add(EXIT_OR_INACTIVE)
    if any(old[a].get(key) != new[a].get(key) for a in common
           for key in ('entry_date', 'probation_end')) or any(
           old[a].get('exit_date') and old[a].get('exit_date') != new[a].get('exit_date') for a in common):
        kinds.add(DATES_CHANGED)
    reactivated = (not before.get('active') and after.get('active')) or any(
        not old[a].get('active') and new[a].get('active') for a in common)
    # The employment degree alone concerns no document (``structural_change`` does not list it).
    if old.keys() != new.keys() or reactivated:
        kinds.add(EMPLOYMENT_CHANGED)
    order = (MANAGER_CHANGED, EXIT_OR_INACTIVE, DATES_CHANGED, EMPLOYMENT_CHANGED)
    return tuple(code for code in order if code in kinds) or (EMPLOYMENT_CHANGED,)


def file_stop(*, missing_columns=(), stock_people: int, active_stock_people: int, file_people: int,
              missing_people: int, new_people: int, emails_removed: int) -> FileStop | None:
    """``FileStop`` when the file needs one confirmation, else None.

    Missing columns always stop. The shares only count against a stock: a
    first import into an empty stock is never a strong deviation.
    """
    codes = []
    if missing_columns:
        codes.append(STOP_MISSING_COLUMNS)
    if stock_people:
        if missing_people > MISSING_SHARE_LIMIT * active_stock_people:
            codes.append(STOP_MANY_MISSING)
        if new_people > NEW_SHARE_LIMIT * file_people:
            codes.append(STOP_MANY_NEW)
        if emails_removed > EMAIL_REMOVED_SHARE_LIMIT * stock_people:
            codes.append(STOP_MANY_EMAILS_REMOVED)
    if not codes:
        return None
    numbers = dict(missing_columns=len(missing_columns), stock_people=stock_people,
                   active_stock_people=active_stock_people, file_people=file_people,
                   missing_people=missing_people, new_people=new_people, emails_removed=emails_removed)
    return FileStop(tuple(codes), numbers)
