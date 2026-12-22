"""Long batch actions of the return rules, in short steps a request can finish.

A run of «Alle eindeutigen übernehmen» first evaluates what is not evaluated
yet (the rules between returns need every open intake), then takes over the
ready accepted intakes. Each step stops after a time budget; the page sends
the next step. The run is kept on the server (``hr_return_rule_runs``,
migration 016) so that all steps of a run share exactly one backup: the
first step that takes something over makes it, the later ones only check
that the file is still there. A run ends when nothing is left, when a step
makes no progress, or 30 minutes after its last step.

After the last takeover the documents taken over are filed in the dossier
outbox (``return_decisions.file_pending``), in further steps when needed;
only then the run is done. The phase stays ``apply`` meanwhile (the table
knows no other one): a step whose takeover finds nothing left files.

A run takes over one selection (``hr_return_rule_run_selections``,
migration 017): the intakes accepted without facts of HR (``plain``, the
default) or those HR clarified in the list (``clarified``).

A run of clarified intakes follows each answer of HR by itself, so there are
many small ones. Such a run shares the backup of the run before when that
backup is younger than ``BACKUP_REUSE`` and still there, instead of packing
the whole storage again for one document. A ``plain`` run always makes its own.

Only codes and counts are stored. Nothing here raises to the caller for a
failing intake; the codes of ``return_decisions`` say what happened.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from functools import partial
import json
from pathlib import Path
import time

from . import return_decisions as decisions

RUN_TIMEOUT = timedelta(minutes=30)
# How old the backup of an earlier run may be for a run of clarified intakes to share it.
BACKUP_REUSE = timedelta(minutes=15)
# Results that are no attempt of their own: the intake is tried again later in the run.
UNCOUNTED = ('others_unevaluated', 'decision_changed', 'scan_attach_deferred')

STOP_CODES = {
    '': '',
    'backup_failed': 'Die Datensicherung konnte nicht erstellt werden. Es wurde nichts übernommen.',
    'backup_missing': 'Die Datensicherung dieses Laufs fehlt. Bitte den Lauf neu starten.',
    'evaluation_stuck': 'Einige Eingänge liessen sich nicht auswerten. Es wurde nichts übernommen.',
    'no_progress': 'Die Übernahme kam nicht weiter und wurde angehalten.',
    'expired': 'Der Lauf wurde unterbrochen, weil er länger als 30 Minuten nicht weiterlief.',
    'replaced': 'Ein neuerer Lauf wurde gestartet.',
    'switched_off': 'Die automatische Auswertung wurde ausgeschaltet. Die Übernahme wurde angehalten.',
    'outbox_unreachable': 'Der Personaldossier-Ausgang war nicht erreichbar. Die übernommenen Dokumente werden '
                          'mit «Jetzt ablegen» oder beim nächsten Einlesen abgelegt.',
    'filing_failed': 'Die Ablage im Personaldossier-Ausgang ist technisch fehlgeschlagen. Die übernommenen '
                     'Dokumente werden mit «Jetzt ablegen» oder beim nächsten Einlesen abgelegt.',
}
# Handoff codes of a takeover that are no result yet: filed at the end of the run.
UNFILED = ('pending',)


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


def recent_backup(db, run_id: int, backup_root) -> str:
    """Name of the newest backup an earlier run made, when its file is younger than ``BACKUP_REUSE``; else ''.

    The age is the one of the file itself, so a backup shared several times never counts as newer than it is.
    """
    if backup_root is None:
        return ''
    row = db.execute("SELECT backup FROM hr_return_rule_runs WHERE id<>? AND backup<>'' ORDER BY id DESC LIMIT 1",
                     (run_id,)).fetchone()
    if not row:
        return ''
    try:
        made = datetime.fromtimestamp((Path(backup_root) / row['backup']).stat().st_mtime).astimezone()
    except OSError:
        return ''
    return row['backup'] if timedelta(0) <= _now() - made <= BACKUP_REUSE else ''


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
    started = time.monotonic()
    run = active(db)
    if not run or run['id'] != run_id:
        return None
    stop = partial(_stop, db, run_id, handoff_dir=handoff_dir, user_id=user_id, time_budget=time_budget)
    if decisions.mode(db) == 'off':
        # Switched off between two steps: nothing more is taken over.
        return stop('switched_off')
    if run['phase'] == 'evaluate':
        if decisions.unevaluated_count(db):
            result = decisions.evaluate_pending(db, ocr=ocr, limit=limit, time_budget=time_budget)
            if not result['evaluated']:
                return stop('evaluation_stuck')
            _update(db, run_id)
            if result['remaining']:
                return get(db, run_id)
        total = sum(1 for entry in decisions.resolved_decisions(db)
                    if decisions.ready_for_takeover(entry) and decisions.in_selection(entry, run['selection']))
        # Counted on top of what the run did already (it may return here after a late intake).
        _update(db, run_id, phase='apply', total=run['processed'] + total)
        run = get(db, run_id)
    shared = '' if run['backup'] or run['selection'] != 'clarified' else recent_backup(db, run_id, backup_root)
    if run['backup'] or shared:
        name = run['backup'] or shared
        if run['backup'] and backup_root is not None and not (Path(backup_root) / name).is_file():
            return stop('backup_missing')

        def batch_backup(_db):
            return name
    else:
        batch_backup = backup
    result = decisions.apply_all_accepted(db, handoff_dir=handoff_dir, user_id=user_id, limit=limit,
                                          backup=batch_backup, time_budget=time_budget, only_ready=True,
                                          selection=run['selection'])
    if 'backup_failed' in result.counts:
        return stop('backup_failed')
    # Stored first: a step can take intakes over and then meet a new, unevaluated one.
    handoffs = {code: count for code, count in result.handoff_counts.items() if code not in UNFILED}
    values = {'counts_json': json.dumps(_merge(run['counts'], result.counts), sort_keys=True),
              'handoff_json': json.dumps(_merge(run['handoffs'], handoffs), sort_keys=True)}
    if result.backup and not run['backup']:
        values['backup'] = result.backup
    _update(db, run_id, **values)
    if 'others_unevaluated' in result.counts:
        # Something arrived in between: evaluate it first, then go on.
        _update(db, run_id, phase='evaluate')
        return get(db, run_id)
    if result.remaining:
        # A scan that only waits for a busy lock is no progress: it must not keep the run going.
        moved = any(code != 'scan_attach_deferred' for code in result.counts)
        return get(db, run_id) if moved else stop('no_progress')
    left = None if time_budget is None else time_budget - (time.monotonic() - started)
    if result.counts and left is not None and left <= 0:
        # This step took over the last intakes and used its time; the next one files them.
        return get(db, run_id)
    return _file(db, run_id, handoff_dir=handoff_dir, user_id=user_id,
                 time_budget=None if left is None else max(left, 0))


def _stop(db, run_id: int, stop_code: str, *, handoff_dir, user_id, time_budget) -> dict | None:
    """End the run early, but first file what its earlier steps took over (one pass).

    What one pass does not reach stays «pending»: the list shows it with
    «Jetzt ablegen», and the next intake process files it.
    """
    filing = decisions.file_pending(db, handoff_dir, user_id, time_budget=time_budget)
    _count_filing(db, run_id, filing)
    _finish(db, run_id, stop_code)
    return get(db, run_id)


def _count_filing(db, run_id: int, filing: dict) -> dict:
    counts = {code: filing[code] for code in decisions.FILING_CODES + ('scan_required',) if filing.get(code)}
    if counts:
        _update(db, run_id, handoff_json=json.dumps(_merge(get(db, run_id)['handoffs'], counts), sort_keys=True))
    return counts


def _file(db, run_id: int, *, handoff_dir, user_id, time_budget) -> dict | None:
    """File what waits for the dossier outbox; the run is done when nothing is left.

    Only the time budget limits a step here (``limit`` counts intakes taken over).
    """
    filing = decisions.file_pending(db, handoff_dir, user_id, time_budget=time_budget)
    _count_filing(db, run_id, filing)
    if filing['interrupted']:
        _finish(db, run_id, 'filing_failed' if filing['technical'] else 'outbox_unreachable')
    elif not filing['remaining']:
        _finish(db, run_id)
    elif not filing['staged']:
        # Only a file in the outbox is progress: a document that keeps failing must not keep
        # the run going for ever. It stays in the line «Jetzt ablegen» and on its own page.
        _finish(db, run_id, 'no_progress')
    return get(db, run_id)
