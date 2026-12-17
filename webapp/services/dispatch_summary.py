"""The dispatch of the current cycle in a few numbers, for «Heute», the task list and the cycle page.

At most three facts, each from the page its line links to: what the page
«Versand» would send now and what it holds back (``dispatch_runs.counts``), and
the new people proposed on the cycle page (``cycle_additions``). Once anything
of the cycle was dispatched (it no longer follows the master data by itself),
the dispatch is a «Nachversand». Nothing is stored.
"""
from __future__ import annotations

from . import cycle_additions, cycle_follow, dispatch_runs

CLOSED = 'abgeschlossen'


def current_cycle(db):
    """The cycle the cycle page opens by default: the latest one not closed, else None."""
    return db.execute(f"SELECT * FROM cycles WHERE status<>'{CLOSED}' ORDER BY review_year DESC,id DESC LIMIT 1").fetchone()


def summary(db) -> dict | None:
    """Numbers of the current cycle, or None without an open cycle (``for_cycle``)."""
    return for_cycle(db, current_cycle(db))


def for_cycle(db, cycle) -> dict | None:
    """Numbers of one cycle, or None without a cycle or before migration 021.

    ``after_first``: something of the cycle was dispatched already; ``managers``
    and ``documents`` ready, ``held`` held back, ``new_people`` proposed.
    """
    if cycle is None or not dispatch_runs.available(db):
        return None
    numbers = dispatch_runs.counts(db, cycle['id'])
    after_first = not cycle_follow.follows(db, cycle['id'])
    return {'cycle_id': cycle['id'], 'review_year': cycle['review_year'],
            'label': f"{cycle['review_year']}/{cycle['outlook_year']}",
            'after_first': after_first, **numbers,
            'new_people': cycle_additions.count(db, cycle['id']) if after_first else 0}


def ready_text(facts: dict) -> str:
    """«Versand: 3 Führungskräfte, 15 Unterlagen bereit» (after the first dispatch «Nachversand: …»)."""
    from .return_overview import number
    managers, documents = facts['managers'], facts['documents']
    return (f"{'Nachversand' if facts['after_first'] else 'Versand'}: {number(managers)} "
            f"{'Führungskraft' if managers == 1 else 'Führungskräfte'}, {number(documents)} "
            f"{'Unterlage' if documents == 1 else 'Unterlagen'} bereit")


def held_text(facts: dict) -> str:
    """«2 Unterlagen angehalten»."""
    from .return_overview import number
    return f"{number(facts['held'])} {'Unterlage' if facts['held'] == 1 else 'Unterlagen'} angehalten"


def people_text(facts: dict) -> str:
    """«4 neue Personen für den Durchlauf»."""
    from .return_overview import number
    people = facts['new_people']
    return f"{number(people)} {'neue Person' if people == 1 else 'neue Personen'} für den Durchlauf"
