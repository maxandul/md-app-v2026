"""Long batch actions of the return rules, in short steps a request can finish.

A run of «Alle eindeutigen übernehmen» first evaluates what is not evaluated
yet (the rules between returns need every open intake), then takes over the
ready accepted intakes. Each step stops after a time budget; the page sends
the next step. The run is kept on the server (``hr_return_rule_runs``,
migration 016) so that all steps of a run share exactly one backup: the
first step that takes something over makes it, the later ones only check
that the file is still there. A run ends when nothing is left, when a step
makes no progress, or 30 minutes after its last step.

A run takes over one selection (``hr_return_rule_run_selections``,
migration 017): the intakes accepted without facts of HR (``plain``, the
default) or those HR clarified in the list (``clarified``).

Only codes and counts are stored. Nothing here raises to the caller for a
failing intake; the codes of ``return_decisions`` say what happened.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path

from . import return_decisions as decisions

RUN_TIMEOUT = timedelta(minutes=30)
# Results that are no attempt of their own: the intake is tried again later in the run.
UNCOUNTED = ('others_unevaluated', 'decision_changed')

STOP_CODES = {
    '': '',
    'backup_failed': 'Die Datensicherung konnte nicht erstellt werden. Es wurde nichts übernommen.',
    'backup_missing': 'Die Datensicherung dieses Laufs fehlt. Bitte den Lauf neu starten.',
    'evaluation_stuck': 'Einige Eingänge liessen sich nicht auswerten. Es wurde nichts übernommen.',
    'no_progress': 'Die Übernahme kam nicht weiter und wurde angehalten.',
    'expired': 'Der Lauf wurde unterbrochen, weil er länger als 30 Minuten nicht weiterlief.',
    'replaced': 'Ein neuerer Lauf wurde gestartet.',
    'switched_off': 'Die automatische Auswertung wurde ausgeschaltet. Die Übernahme wurde angehalten.',
}


def available(db) -> bool:
    """Migrations 015 and 016 are present."""
    if not decisions.available(db):
        return False
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hr_return_rule_runs'").fetchone() \
        is not None


def _now() -> datetime:
    return datetime.now().astimezone()


def _stamp(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec='seconds')


def _selections(db) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                      "AND name='hr_return_rule_run_selections'").fetchone() is not None


def _selection(db, run_id) -> str:
    if not _selections(db):
        return 'plain'
    row = db.execute('SELECT selection FROM hr_return_rule_run_selections WHERE run_id=?', (run_id,)).fetchone()
    return row['selection'] if row else 'plain'


def _row(row, selection='plain') -> dict:
    value = dict(row)
    value['selection'] = selection
    value['counts'] = json.loads(value.pop('counts_json') or '{}')
    value['handoffs'] = json.loads(value.pop('handoff_json') or '{}')
    value['processed'] = sum(count for code, count in value['counts'].items() if code not in UNCOUNTED)
    value['applied'] = value['counts'].get('applied', 0)
    return value


def get(db, run_id) -> dict | None:
    if run_id is None or not available(db):
        return None
    row = db.execute('SELECT * FROM hr_return_rule_runs WHERE id=?', (run_id,)).fetchone()
    return _row(row, _selection(db, row['id'])) if row else None


def active(db) -> dict | None:
    """The run still going on, if any; a run idle for longer than the timeout is closed."""
    if not available(db):
        return None
    row = db.execute("SELECT * FROM hr_return_rule_runs WHERE finished_at='' ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    try:
        idle = _now() - datetime.fromisoformat(row['updated_at'])
    except (TypeError, ValueError):
        idle = RUN_TIMEOUT
    if idle >= RUN_TIMEOUT:
        _finish(db, row['id'], 'expired')
        return None
    return _row(row, _selection(db, row['id']))


def _finish(db, run_id: int, stop_code: str = '') -> None:
    with db:
        db.execute("UPDATE hr_return_rule_runs SET phase='done',stop_code=?,finished_at=?,updated_at=? "
                   "WHERE id=? AND finished_at=''", (stop_code, _stamp(), _stamp(), run_id))


def _update(db, run_id: int, **values) -> None:
    values['updated_at'] = _stamp()
    names = ','.join(f'{name}=?' for name in values)
    with db:
        db.execute(f'UPDATE hr_return_rule_runs SET {names} WHERE id=?', (*values.values(), run_id))


def start(db, *, user_id=None, selection: str = 'plain') -> int:
    """A new run; one still going on is closed (a new start always makes a new backup).

    ``selection``: ``plain`` or ``clarified`` (needs migration 017).
    """
    if selection not in decisions.SELECTIONS or (selection != 'plain' and not _selections(db)):
        raise ValueError('Unbekannte Auswahl für die Übernahme.')
    current = active(db)
    if current:
        _finish(db, current['id'], 'replaced')
    stamp = _stamp()
    with db:
        cursor = db.execute('''INSERT INTO hr_return_rule_runs(user_id,phase,started_at,updated_at)
            VALUES (?,'evaluate',?,?)''', (user_id, stamp, stamp))
        if _selections(db):
            db.execute('INSERT INTO hr_return_rule_run_selections(run_id,selection) VALUES (?,?)',
                       (cursor.lastrowid, selection))
        decisions._audit(db, user_id, 'return_rules_run_started', 'hr_return_rule_runs', cursor.lastrowid,
                         {'selection': selection}, stamp)
    return cursor.lastrowid


def _merge(target: dict, counts: dict) -> dict:
    merged = dict(target)
    for code, count in counts.items():
        merged[code] = merged.get(code, 0) + count
    return merged


def step(db, run_id: int, *, handoff_dir=None, user_id=None, ocr=None, backup=None, backup_root=None,
         time_budget=None, limit=None) -> dict | None:
    """One step of the active run ``run_id``; returns the run afterwards, or None.

    None when ``run_id`` is not the active run (finished, expired or replaced
    by a newer start): nothing is done then. ``backup`` makes the backup of
    the run (default: the app's own, see ``return_decisions``);
    ``backup_root`` is where later steps look for it.
    """
    run = active(db)
    if not run or run['id'] != run_id:
        return None
    if decisions.mode(db) == 'off':
        # Switched off between two steps: nothing more is taken over.
        _finish(db, run_id, 'switched_off')
        return get(db, run_id)
    if run['phase'] == 'evaluate':
        if decisions.unevaluated_count(db):
            result = decisions.evaluate_pending(db, ocr=ocr, limit=limit, time_budget=time_budget)
            if not result['evaluated']:
                _finish(db, run_id, 'evaluation_stuck')
                return get(db, run_id)
            _update(db, run_id)
            if result['remaining']:
                return get(db, run_id)
        total = sum(1 for entry in decisions.resolved_decisions(db)
                    if decisions.ready_for_takeover(entry) and decisions.in_selection(entry, run['selection']))
        # Counted on top of what the run did already (it may return here after a late intake).
        _update(db, run_id, phase='apply', total=run['processed'] + total)
        run = get(db, run_id)
    if run['backup']:
        name = run['backup']
        if backup_root is not None and not (Path(backup_root) / name).is_file():
            _finish(db, run_id, 'backup_missing')
            return get(db, run_id)

        def batch_backup(_db):
            return name
    else:
        batch_backup = backup
    result = decisions.apply_all_accepted(db, handoff_dir=handoff_dir, user_id=user_id, limit=limit,
                                          backup=batch_backup, time_budget=time_budget, only_ready=True,
                                          selection=run['selection'])
    if 'backup_failed' in result.counts:
        _finish(db, run_id, 'backup_failed')
        return get(db, run_id)
    # Stored first: a step can take intakes over and then meet a new, unevaluated one.
    values = {'counts_json': json.dumps(_merge(run['counts'], result.counts), sort_keys=True),
              'handoff_json': json.dumps(_merge(run['handoffs'], result.handoff_counts), sort_keys=True)}
    if result.backup and not run['backup']:
        values['backup'] = result.backup
    _update(db, run_id, **values)
    if 'others_unevaluated' in result.counts:
        # Something arrived in between: evaluate it first, then go on.
        _update(db, run_id, phase='evaluate')
        return get(db, run_id)
    if not result.remaining:
        _finish(db, run_id)
    elif not result.counts:
        _finish(db, run_id, 'no_progress')
    return get(db, run_id)
