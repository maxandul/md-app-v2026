"""The decisions of one group of SAP exceptions, carried out in one transaction.

Input per row: change id, revision, the chosen decision (a code of
``sap_overview.CHOICES``) and, for a manager change, the basis token of the
suggestion that was shown. A row that changed since the page was shown is left
out and counted as stale; the rest is carried out. A part that is locked
(``part_changes.plan`` blockers) is not moved; its row stays open and the
attempt is recorded with the blocker codes.

An exit may waive the person's open review and outlook parts (``left_waive``,
``waive``) with the decision of a part's own page (``case_requirements``),
for every part in the transaction of the decision, or for none: one part that
cannot be waived now leaves the row open with the reason. An exit of a person
with open parts settles the follow-up ``exit_or_inactive`` of that decision in
the same step; it is recorded in the decision (``settled``).

After a decision that wrote master data, new people the running cycle proposes
are taken up by themselves (``sap_staging.after_master_data``).

Reasons are fixed texts; ``hr_sap_decisions.details_json`` holds the decision
code. The result holds numbers only.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import hashlib
import logging

from . import case_requirements, cycle_follow, part_changes, part_responsibilities
from . import sap_overview as overview, sap_rules
from . import sap_staging as staging
from .outlook_lock import serialized_goal_delivery

logger = logging.getLogger(__name__)

MANAGER_REASON = 'Führungswechsel laut SAP'
REASONS = {
    (overview.CONFLICT, overview.KEEP): 'Bisherigen Stand behalten: Widerspruch in der Datei',
    (overview.MISSING, overview.LEFT): 'Als ausgetreten vermerkt: fehlt in der Datei',
    (overview.MISSING, overview.LEFT_WAIVE): 'Als ausgetreten vermerkt: fehlt in der Datei; offene Unterlagen entfallen',
    (overview.MISSING, overview.STAY): 'Aktiv gelassen: fehlt in der Datei',
    (overview.MANAGER_CHANGE, overview.SUGGEST): 'Führungswechsel: Vorschlag übernommen',
    (overview.MANAGER_CHANGE, overview.ALL_NEW): 'Führungswechsel: alle offenen Teile an die neue Führungskraft',
    (overview.MANAGER_CHANGE, overview.KEEP): 'Führungswechsel: alles bei der bisherigen Führungskraft gelassen',
    (overview.MANAGER_CHANGE, overview.SEEN): 'Führungswechsel ohne Vorschlag: Gespräche bleiben, wie sie sind',
    (overview.OTHER_CHANGES, overview.SEEN): 'Gespräche bleiben, wie sie sind',
    (overview.OTHER_CHANGES, overview.WAIVE): 'Austritt: offene Unterlagen entfallen',
    (overview.EARLIER, overview.ARCHIVE): 'Frühere Gesprächsfolge als geprüft abgelegt',
}
LEFT_KEEP_REASON = 'Als ausgetreten vermerkt: fehlt in der Datei; offene Unterlagen bleiben'
BLOCKED_REASON = 'Führungswechsel: gesperrter Rückblick oder Ausblick nicht geändert'
EXIT_BLOCKED = 'exit_blocked'
EXIT_BLOCKED_REASON = 'Austritt: gesperrter Rückblick oder Ausblick, nichts geändert'
# The reason each waived part carries on its own page.
WAIVE_REASON = 'Austritt laut Stammdaten-Abgleich: offene Unterlage entfällt'
# Audit action per group decision.
ACTIONS = {
    (overview.CONFLICT, overview.KEEP): 'conflict_keep',
    (overview.MISSING, overview.LEFT): 'missing_left',
    (overview.MISSING, overview.LEFT_WAIVE): 'missing_left',
    (overview.MISSING, overview.STAY): 'missing_stay',
    (overview.MANAGER_CHANGE, overview.SUGGEST): 'followup_manager',
    (overview.MANAGER_CHANGE, overview.ALL_NEW): 'followup_manager',
    (overview.MANAGER_CHANGE, overview.KEEP): 'followup_manager',
    (overview.MANAGER_CHANGE, overview.SEEN): 'followup_seen',
    (overview.OTHER_CHANGES, overview.SEEN): 'followup_seen',
    (overview.OTHER_CHANGES, overview.WAIVE): 'followup_waived',
    (overview.EARLIER, overview.ARCHIVE): 'followup_archived',
}
# Decisions that may write master data or responsibilities: a backup comes first.
WRITING = {(overview.MISSING, overview.LEFT), (overview.MISSING, overview.LEFT_WAIVE),
           (overview.MANAGER_CHANGE, overview.SUGGEST), (overview.MANAGER_CHANGE, overview.ALL_NEW),
           (overview.OTHER_CHANGES, overview.WAIVE)}
# Decisions that write master data: the cycles that follow the stock follow in the same transaction.
MASTER_DATA = {(overview.MISSING, overview.LEFT), (overview.MISSING, overview.LEFT_WAIVE)}


@dataclass(frozen=True)
class Entry:
    change_id: int
    revision: int
    choice: str
    basis: str = ''


@dataclass(frozen=True)
class ActionResult:
    decided: int = 0
    stale: int = 0
    blocked: int = 0
    waiting: int = 0
    wrote: bool = False  # master data or responsibilities changed
    follow: tuple = ()   # per changed cycle: id, label and numbers (``cycle_follow.follow``)
    settled: int = 0     # earlier follow-ups closed because the cycles followed
    exited: int = 0      # people marked as left
    waived: int = 0      # open parts waived with an exit
    added: tuple = ()    # new people taken up by the app (``cycle_additions.take_up_by_app``)


def writes(group: str, entries) -> bool:
    """Whether the decisions may change master data or responsibilities."""
    return any((group, e.choice) in WRITING for e in entries)


def check(group: str, entries) -> None:
    if group not in {g for g, _ in ACTIONS}:
        raise ValueError('Unbekannte Gruppe.')
    allowed = set(overview.CHOICES[group]) | set(overview.EXIT_CHOICES.get(group, ())) | {overview.WAIT}
    if group == overview.MANAGER_CHANGE:
        allowed |= set(overview.NO_SUGGESTION_CHOICES)
    if not entries:
        raise ValueError('Keine Entscheide gewählt.')
    if any(e.choice not in allowed for e in entries):
        raise ValueError('Unbekannter Entscheid.')


def record(db, row, group, choice, user_id, details, *, action=None, reason=None):
    staging.decision(db, row, action or ACTIONS[(group, choice)], reason or REASONS[(group, choice)], user_id,
                     {'decision': choice, 'group': group, **details})


def close_followup(db, change_id):
    db.execute("UPDATE hr_sap_changes SET followup_status='done',revision=revision+1 WHERE id=?", (change_id,))


def retain(db, change_id):
    db.execute("UPDATE hr_sap_changes SET data_status='retained',revision=revision+1 WHERE id=?", (change_id,))


def waive_parts(db, row, parts, user_id) -> tuple[dict, int]:
    """Waive the open parts of an exit, all or none; returns ({obligation id: blocker codes}, number waived).

    Each part goes through the decision of its own page («Nur diesen Teil entfallen lassen»,
    ``case_requirements``): same preconditions, same record. While one part cannot be
    waived, nothing is written.
    """
    today = date.today().isoformat()

    def plan(part):
        return case_requirements.plan(db, part['case_id'], part['kind'], action='waive', reason=WAIVE_REASON,
                                      effective_date=today)
    blocked = {}
    for part in parts:
        try:
            blockers = plan(part)['blockers']
        except ValueError:
            blockers = [overview.NOT_POSSIBLE]
        if blockers:
            blocked[part['obligation_id']] = list(part['codes']) or [overview.NOT_POSSIBLE]
    if blocked:
        return blocked, 0
    for part in parts:
        # Planned again right before: the preview of a part also covers the other part of its case.
        key = hashlib.sha256(f"sap-exit:{row['id']}:{row['revision']}:{part['obligation_id']}".encode()).hexdigest()
        case_requirements.write(db, part['case_id'], part['kind'], action='waive', reason=WAIVE_REASON,
                                effective_date=today, expected=plan(part)['fingerprint'], request_key=key, user_id=user_id)
    return {}, len(parts)


def record_blocked(db, row, group, choice, user_id, blocked):
    record(db, row, group, choice, user_id, {'blocked': blocked}, action=EXIT_BLOCKED, reason=EXIT_BLOCKED_REASON)


def decide_missing(db, row, shown, choice, user_id, facts) -> tuple[str, int]:
    """``left``: inactive (``sap_staging.mark_inactive``); ``left_waive`` waives the open parts first.

    With open parts on the row (``shown``), either exit settles the follow-up ``exit_or_inactive``;
    without, a follow-up opens as before when the person has open parts. ``stay``: retained.
    Returns the outcome and the number of parts waived.
    """
    pn = row['person_number']
    current = staging.snapshot(db, pn)
    if not current or not current.get('active') or staging.encode(current) != row['before_json']:
        return 'stale', 0
    if choice not in shown['choices']:
        return 'stale', 0
    if choice == overview.STAY:
        retain(db, row['id'])
        record(db, row, overview.MISSING, choice, user_id, {})
        return 'decided', 0
    waived = 0
    if choice == overview.LEFT_WAIVE:
        blocked, waived = waive_parts(db, row, shown['parts'], user_id)
        if blocked:
            record_blocked(db, row, overview.MISSING, choice, user_id, blocked)
            return 'blocked', 0
    employees, managers = facts
    settled = (sap_rules.EXIT_OR_INACTIVE,) if shown['parts'] else ()
    reasons = ((sap_rules.EXIT_OR_INACTIVE,) if pn in employees and not settled else ()) + \
              ((sap_rules.MANAGER_LEAVES,) if pn in managers else ())
    before, after = staging.mark_inactive(db, pn, user_id, staging.stamp())
    followup = sap_rules.FOLLOWUP_OPEN if reasons else sap_rules.FOLLOWUP_NONE
    staging.settle_change(db, row, None, followup)
    reason = LEFT_KEEP_REASON if choice == overview.LEFT and shown['parts'] else None
    record(db, row, overview.MISSING, choice, user_id, {'before': before, 'after': after, 'followup': followup,
                                                        'reasons': list(reasons), 'settled': list(settled),
                                                        'waived': waived, 'exit_date_inferred': False}, reason=reason)
    return 'wrote', waived


def decide_other(db, row, shown, choice, user_id) -> tuple[str, int]:
    """``seen`` closes the follow-up; ``waive`` (an exit that came with the file) waives the open parts first."""
    if choice not in shown['choices']:
        return 'stale', 0
    waived = 0
    if choice == overview.WAIVE:
        blocked, waived = waive_parts(db, row, shown['parts'], user_id)
        if blocked:
            record_blocked(db, row, overview.OTHER_CHANGES, choice, user_id, blocked)
            return 'blocked', 0
    close_followup(db, row['id'])
    record(db, row, overview.OTHER_CHANGES, choice, user_id, {'waived': waived} if waived else {})
    return ('wrote' if waived else 'decided'), waived


def move_part(db, part, target, user_id):
    """Move one part to ``target`` over the existing responsibility write; returns (blocker codes, event id)."""
    kind = part['document_kind']
    try:
        current = part_responsibilities.resolve(db, part['case_id'], kind)
        preview = part_changes.plan(db, part['case_id'], kind=kind, manager_pn=target,
                                    form_org_source=current['form_org_source'], period_start=current['period_start'],
                                    period_end=current['period_end'], expected_revision=current['responsibility_revision'],
                                    reason=MANAGER_REASON)
    except ValueError:
        return (overview.NOT_POSSIBLE,), None
    if preview['blocker_codes']:
        return tuple(preview['blocker_codes']), None
    event_id = part_responsibilities.write_assignment(
        db, part['case_id'], kind=kind, manager_pn=target, form_org_source=current['form_org_source'],
        period_start=current['period_start'], period_end=current['period_end'],
        expected_revision=current['responsibility_revision'], reason=MANAGER_REASON, user_id=user_id)
    return (), event_id


def decide_manager(db, row, shown, entry, user_id):
    """Move the parts of one manager change as decided; ``shown`` is its row as the page builds it now.

    A row without a suggestion only offers ``seen``: it closes the follow-up and moves nothing.
    """
    if shown['basis'] != entry.basis or entry.choice not in shown['choices']:
        return 'stale'
    if entry.choice == overview.SEEN:
        close_followup(db, row['id'])
        record(db, row, overview.MANAGER_CHANGE, entry.choice, user_id, {'new_manager': ''})
        return 'decided'
    facts = shown['facts']
    targets = overview.manager_targets(facts['parts'], shown['new_manager'], facts['active'], entry.choice)
    changes, blocked = [], {}
    for part in facts['parts']:
        target = targets.get(part['obligation_id'])
        if not target:
            continue
        codes, event_id = move_part(db, part, target, user_id)
        if codes:
            blocked[part['obligation_id']] = list(codes)
        else:
            changes.append({'obligation_id': part['obligation_id'], 'kind': part['document_kind'],
                            'from': part['manager_pn'], 'to': target, 'event_id': event_id})
    details = {'new_manager': shown['new_manager'], 'changes': changes}
    if blocked:
        record(db, row, overview.MANAGER_CHANGE, entry.choice, user_id, {**details, 'blocked': blocked},
               action='followup_blocked', reason=BLOCKED_REASON)
        return 'blocked_wrote' if changes else 'blocked'
    close_followup(db, row['id'])
    record(db, row, overview.MANAGER_CHANGE, entry.choice, user_id, details)
    return 'wrote' if changes else 'decided'


@serialized_goal_delivery
def decide(db, group: str, entries, *, user_id=None) -> ActionResult:
    """Carry out the decisions of one group in one transaction; stale rows are skipped and counted."""
    check(group, entries)
    db.execute('BEGIN IMMEDIATE')
    try:
        ids = [e.change_id for e in entries if e.choice != overview.WAIT]
        current = {r['id']: r for r in overview.classify(db, overview.open_rows(db, ids))[group]} if ids else {}
        facts = staging.part_facts(db) if group == overview.MISSING else None
        # The rows as the page builds them now, read once before any part moves.
        shown = {r['change_id']: r for r in shown_rows(db, group, list(current.values()))} if current else {}
        counts = {'decided': 0, 'stale': 0, 'blocked': 0, 'waiting': 0}
        wrote = master = False
        exited = waived = 0
        for entry in entries:
            if entry.choice == overview.WAIT:
                counts['waiting'] += 1
                continue
            row = current.pop(entry.change_id, None)  # a row posted twice counts once
            if not row or row['revision'] != entry.revision:
                counts['stale'] += 1
                continue
            if group == overview.CONFLICT:
                retain(db, row['id'])
                record(db, row, group, entry.choice, user_id, {})
                outcome = 'decided'
            elif group == overview.MISSING:
                outcome, done = decide_missing(db, row, shown[row['id']], entry.choice, user_id, facts)
                exited += outcome == 'wrote'
                waived += done
            elif group == overview.MANAGER_CHANGE:
                outcome = decide_manager(db, row, shown[row['id']], entry, user_id)
            elif group == overview.OTHER_CHANGES:
                outcome, done = decide_other(db, row, shown[row['id']], entry.choice, user_id)
                waived += done
            else:
                close_followup(db, row['id'])
                record(db, row, group, entry.choice, user_id, {})
                outcome = 'decided'
            wrote |= outcome in ('wrote', 'blocked_wrote')
            master |= outcome == 'wrote' and (group, entry.choice) in MASTER_DATA
            counts['stale' if outcome == 'stale' else 'blocked' if outcome.startswith('blocked') else 'decided'] += 1
        followed, settled, added = staging.after_master_data(db, user_id) if master else ((), 0, ())
        db.commit()
    except Exception:
        db.rollback()
        raise
    logger.info('SAP decisions: group %s, %s decided, %s stale, %s blocked, %s parts waived', group, counts['decided'],
                counts['stale'], counts['blocked'], waived)
    return ActionResult(wrote=wrote, follow=tuple(followed), settled=settled, exited=exited, waived=waived,
                        added=tuple(added), **counts)


def shown_rows(db, group, rows):
    """The rows of a group as the page builds them now, for the groups whose choices depend on the row."""
    if group == overview.MANAGER_CHANGE:
        return overview.manager_rows(db, rows)
    if group == overview.MISSING:
        return overview.missing_rows(db, rows, overview.open_counts(db))
    if group == overview.OTHER_CHANGES:
        return overview.other_rows(db, rows, ({}, {}))
    return []


def exit_sentence(exited: int, waived: int) -> str:
    """«1 Person als ausgetreten vermerkt, 2 offene Unterlagen entfallen.»; '' for neither."""
    pieces = []
    if exited:
        pieces.append(f"{overview.number(exited)} {'Person' if exited == 1 else 'Personen'} als ausgetreten vermerkt")
    if waived:
        pieces.append(f"{overview.number(waived)} {'offene Unterlage entfällt' if waived == 1 else 'offene Unterlagen entfallen'}")
    return ', '.join(pieces) + '.' if pieces else ''


def message(result: ActionResult) -> str:
    """«12 Entscheide übernommen, 1 inzwischen geändert und noch offen.»"""
    pieces = [f"{overview.number(result.decided)} {'Entscheid' if result.decided == 1 else 'Entscheide'} übernommen"]
    if result.stale:
        pieces.append(f'{overview.number(result.stale)} inzwischen geändert und noch offen')
    if result.blocked:
        pieces.append(f'{overview.number(result.blocked)} gesperrt und noch offen')
    texts = [', '.join(pieces) + '.', exit_sentence(result.exited, result.waived), *cycle_follow.sentences(result.follow),
             cycle_follow.settled_sentence(result.settled)]
    return ' '.join(text for text in texts if text)


def entries_from(form, group: str) -> list[Entry]:
    """Entries from the posted rows: ``row`` = «id:revision», ``choice_<id>`` and ``basis_<id>``."""
    result = []
    for value in form.getlist('row'):
        change_id, revision = (int(v) for v in value.split(':'))
        choice = form.get(f'choice_{change_id}', '') if group != overview.EARLIER else overview.ARCHIVE
        result.append(Entry(change_id, revision, choice, form.get(f'basis_{change_id}', '')))
    return result

