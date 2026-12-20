"""Where a review or outlook stands for the manager responsible today, in the words of the pages.

Two questions the part page and the file of a person answer the same way:

* ``dispatch_states``: does the part still wait for the dispatch to the manager
  responsible today (after a change of manager, a new person, before the first
  dispatch)? Decided by the page «Versand» itself (``dispatch_runs.plan``): a
  part it would send now is pending, a part it holds back is pending with the
  reason it names there. Nothing else is checked here, so the pages never tell
  a different story than «Versand».
* ``cycle_parts``: the parts of a person in the running cycle, one entry per
  conversation, with the date a document came in, for the plain line on top of
  the file.

Reads only.
"""
from __future__ import annotations

from . import cycle_follow, dispatch_runs, dispatch_summary, hr_views


def dispatch_states(db, parts) -> dict:
    """Obligation id -> ``{'held': words or '', 'reason': code or '', 'outside': bool, 'after_first': bool}`` for the parts «Versand» still has to send.

    ``parts``: dicts with ``obligation_id`` and ``cycle_id`` (``part_responsibilities.resolve``).
    A part covered for the manager responsible today (sent, in Outlook, returned) is missing
    from the result. ``held``: the reason of «Versand» (``dispatch_runs.HELD``) when it holds
    the part back; ``outside``: that reason is resolved in SAP only (``dispatch_runs.OUTSIDE``), so it is
    no task for HR in the app. ``after_first``: something of the cycle was dispatched already,
    so the part goes with the next «Nachversand».
    """
    wanted: dict = {}
    for part in parts:
        if part and part.get('obligation_id') and part.get('cycle_id'):
            wanted.setdefault(part['cycle_id'], set()).add(part['obligation_id'])
    if not wanted or not dispatch_runs.available(db):
        return {}
    result = {}
    for cycle_id, ids in wanted.items():
        plan = dispatch_runs.plan(db, cycle_id)
        after_first = not cycle_follow.follows(db, cycle_id)
        for group in plan['groups']:
            for part in group['parts']:
                if part['obligation_id'] in ids:
                    result[part['obligation_id']] = {'held': '', 'reason': '', 'outside': False, 'after_first': after_first}
        for part in plan['held']:
            if part['obligation_id'] in ids:
                result[part['obligation_id']] = {'held': dispatch_runs.HELD[part['reason']], 'reason': part['reason'],
                                                 'outside': part['reason'] in dispatch_runs.OUTSIDE,
                                                 'after_first': after_first}
    return result


def dispatch_state(db, part) -> dict | None:
    """``dispatch_states`` of one part, or None when nothing is left to send for it."""
    if not part or not part.get('active', True) or not part.get('required', True):
        return None
    return dispatch_states(db, [part]).get(part.get('obligation_id'))


def _received(db, row) -> str:
    """When the document fulfilling the part (else its current document) came in, or ''."""
    found = db.execute('''SELECT received_at FROM official_documents WHERE id=? OR (is_current=1 AND document_obligation_id=?)
        ORDER BY id=? DESC,id DESC LIMIT 1''', (row['fulfilled_document_id'], row['id'], row['fulfilled_document_id'])).fetchone()
    return found[0] if found else ''


def _all_parts(db, pn) -> list:
    """Every part of a person, newest first: ``hr_views.parts`` reads in pages, so all of them are read."""
    rows, number = [], 1
    while True:
        result = hr_views.parts(db, person=pn, state='all', page_size=100, page_number=number, newest=True)
        rows.extend(result['rows'])
        if number >= result['pages']:
            return rows
        number += 1


def cycle_parts(db, pn) -> dict | None:
    """The parts of a person in the running cycle, per conversation; None without any.

    The running cycle is the one the cycle page opens (``dispatch_summary.current_cycle``);
    a person without a part there gets the newest cycle with a part of theirs. Returns
    ``{'label': '2026/2027', 'conversations': [[row, ...], ...]}``, each row as
    ``hr_views.parts`` reads it plus ``received_at`` and ``dispatch`` (``dispatch_states``).
    Reviews come before outlooks.
    """
    rows = [row for row in _all_parts(db, pn) if row['case_id'] and row['cycle_id']]
    if not rows:
        return None
    current = dispatch_summary.current_cycle(db)
    cycle_id = current['id'] if current and any(row['cycle_id'] == current['id'] for row in rows) else rows[0]['cycle_id']
    rows = [row for row in rows if row['cycle_id'] == cycle_id]
    states = dispatch_states(db, [row['part'] for row in rows if row['part']])
    conversations: dict = {}
    for row in sorted(rows, key=lambda row: (row['case_id'], row['document_kind'] != 'review')):
        row['received_at'] = _received(db, row)
        row['dispatch'] = states.get(row['part']['obligation_id']) if row['part'] else None
        conversations.setdefault(row['case_id'], []).append(row)
    cycle = db.execute('SELECT review_year,outlook_year FROM cycles WHERE id=?', (cycle_id,)).fetchone()
    return {'label': f"{cycle['review_year']}/{cycle['outlook_year']}", 'conversations': list(conversations.values())}
