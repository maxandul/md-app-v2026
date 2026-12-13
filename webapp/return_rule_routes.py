"""Return rules on the intake page: setting, evaluation and batch actions in short steps."""
from contextlib import ExitStack
from pathlib import Path
import secrets

from flask import Blueprint, abort, current_app, flash, g, redirect, request, session, url_for

from .auth import audit, login_required, system_admin_required
from .db import get_db
from .services import return_clarifications as clarifications
from .services import return_decisions as decisions
from .services import return_overview as overview_service
from .services import return_runs as runs
from .services.outlook_lock import package_lock


bp = Blueprint('return_rules', __name__, url_prefix='/ruecklaeufe/regeln')

# Seconds one request may work on a batch before the page sends the next step.
DEFAULT_TIME_BUDGET = 15
RUN_SESSION_KEY = 'return_rules_run'
SETTLE_SESSION_KEY = 'return_rules_settle'


@bp.before_request
@login_required
def protect():
    if not current_app.config.get('HR_GOAL_WORKFLOW'):
        abort(404)
    if g.user and g.user['password_temporary']:
        return redirect(url_for('auth.change_password'))
    session.setdefault('goal_csrf', secrets.token_urlsafe(32))
    if request.method == 'POST' and not secrets.compare_digest(request.form.get('csrf_token', ''), session['goal_csrf']):
        abort(400, 'Die Seite ist abgelaufen. Bitte neu laden.')
    return None


def actor():
    return g.user['id'] if g.user else None


def _budget():
    return current_app.config.get('RETURN_RULES_TIME_BUDGET', DEFAULT_TIME_BUDGET)


def _limit():
    return current_app.config.get('RETURN_RULES_BATCH_LIMIT')


def _overview(**values):
    return redirect(url_for('main.returns_overview', tab='documents', cycle_id='', _anchor='ergebnis', **values))


def _back_to_line(import_id: int, **values):
    """Back to the same place of the list (selection, page), at the line of the intake."""
    group = request.form.get('ausgang', overview_service.EXCEPTIONS)
    if group != overview_service.EXCEPTIONS and group not in overview_service.GROUPS:
        group = overview_service.EXCEPTIONS
    page = request.form.get('rpage', 1, type=int) or 1
    return redirect(url_for('main.returns_overview', tab='documents', cycle_id='', ausgang=group, rpage=page,
                            _anchor=f'eingang-{import_id}', **values))


def _exclusive(stack: ExitStack) -> bool:
    """One batch action at a time (two windows, double click); False when another one runs."""
    try:
        stack.enter_context(package_lock(Path(current_app.config['DATABASE']).with_suffix('.return-rules')))
    except ValueError:
        flash('Eine Auswertung oder Übernahme läuft gerade in einem anderen Fenster. Bitte kurz warten.', 'info')
        return False
    return True


@bp.post('/stufe')
@system_admin_required
def set_mode():
    value = request.form.get('mode', '')
    db = get_db()
    try:
        previous = decisions.mode(db)
        decisions.set_mode(db, value, user_id=actor())
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('main.setup_guide', _anchor='ruecklaeufe-regeln'))
    label = overview_service.MODE_TEXTS[value][0]
    flash(f'Rückläufe automatisch auswerten: «{label}» gespeichert.', 'success')
    if previous == 'off' and value != 'off' and decisions.unevaluated_count(db):
        flash(overview_service.unevaluated_notice(decisions.unevaluated_count(db)), 'info')
    return redirect(url_for('main.setup_guide', _anchor='ruecklaeufe-regeln'))


@bp.post('/auswerten')
def evaluate():
    db = get_db()
    if decisions.mode(db) == 'off':
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        result = decisions.evaluate_pending(db, ocr=decisions.ocr_reader(), limit=_limit(), time_budget=_budget())
    if result['remaining'] and result['evaluated']:
        return _overview(weiter='auswerten')
    if result['remaining']:
        flash('Einige Eingänge liessen sich nicht auswerten. Bitte später nochmals versuchen.', 'error')
    else:
        flash('Alle offenen Eingänge sind ausgewertet.', 'success')
    return _overview()


@bp.post('/uebernehmen')
def apply_start():
    db = get_db()
    if decisions.mode(db) == 'off' or not runs.available(db):
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')
    selection = 'clarified' if request.form.get('auswahl') == 'geklaert' else 'plain'
    if selection == 'clarified' and not clarifications.available(db):
        abort(409, 'Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        run_id = runs.start(db, user_id=actor(), selection=selection)
        return _step(db, run_id)


@bp.post('/uebernehmen/weiter')
def apply_continue():
    db = get_db()
    if not runs.available(db):
        abort(409)
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        return _step(db, request.form.get('run_id', type=int))


def _step(db, run_id):
    run = runs.step(db, run_id, handoff_dir=_handoff_dir(), user_id=actor(), ocr=decisions.ocr_reader(),
                    backup_root=current_app.config['BACKUP_ROOT'], time_budget=_budget(), limit=_limit())
    if run is None:
        flash('Diese Übernahme ist bereits beendet oder wurde neu gestartet.', 'info')
        return _overview()
    if run['finished_at']:
        session[RUN_SESSION_KEY] = run['id']
        audit('return_rules_run_finished', 'hr_return_rule_runs', str(run['id']), counts=run['counts'],
              stop_code=run['stop_code'], backup=run['backup'])
    return _overview()


def _handoff_dir():
    path = Path(current_app.config['DOSSIER_HANDOFF_ROOT'])
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return path


@bp.post('/erledigen')
def settle():
    db = get_db()
    if decisions.mode(db) == 'off':
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')
    counts = dict(session.get(SETTLE_SESSION_KEY) or {}) if request.form.get('continue') == '1' else {}
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        result = decisions.settle_all(db, user_id=actor(), time_budget=_budget(), limit=_limit())
    for code, count in result['counts'].items():
        counts[code] = counts.get(code, 0) + count
    if result['remaining'] and result['counts']:
        session[SETTLE_SESSION_KEY] = counts
        return _overview(weiter='erledigen')
    session.pop(SETTLE_SESSION_KEY, None)
    session['return_rules_settled'] = counts
    return _overview()


@bp.post('/klaeren/<int:import_id>')
def clarify(import_id):
    """Note one fact HR gives in the line of an exception (nothing is taken over)."""
    db = get_db()
    if decisions.mode(db) == 'off' or not clarifications.available(db):
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')
    try:
        decision = clarifications.store(db, import_id, request.form.get('field', ''), request.form.get('value', ''),
                                        user_id=actor())
    except ValueError as exc:
        flash(str(exc), 'error')
        return _back_to_line(import_id)
    if decision.outcome == 'accepted':
        flash('Vorgemerkt. Der Eingang ist jetzt geklärt und steht unter «Geklärt». '
              'Übernommen wird er mit «geklärte übernehmen».', 'success')
    else:
        flash('Vorgemerkt. Bitte die nächste Frage in derselben Zeile beantworten.', 'success')
    return _back_to_line(import_id)


@bp.post('/klaeren/<int:import_id>/zuruecknehmen')
def clarify_undo(import_id):
    db = get_db()
    if not clarifications.available(db):
        abort(409)
    try:
        removed = clarifications.clear(db, import_id, user_id=actor())
    except ValueError as exc:
        flash(str(exc), 'error')
        return _back_to_line(import_id)
    flash('Angaben zurückgenommen.' if removed else 'Es waren keine Angaben vorgemerkt.', 'success')
    return _back_to_line(import_id)


@bp.post('/erledigen/<int:import_id>')
def settle_one(import_id):
    """Close one intake from its line: a duplicate, or a document without MD form."""
    db = get_db()
    if decisions.mode(db) == 'off':
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')
    kind = request.form.get('kind', '')
    if kind == 'duplicate':
        result = decisions.settle(db, import_id, user_id=actor(), by_hr=True)
    elif kind == 'not_md':
        result = decisions.settle_not_md(db, import_id, user_id=actor())
    else:
        abort(400)
    if result.code in ('settled_duplicate', 'settled_not_md'):
        flash(decisions.SETTLE_CODES[result.code] + '.', 'success')
    else:
        flash(f'Nicht erledigt: {result.text}.', 'error')
    return _back_to_line(import_id)


@bp.post('/neu-auswerten')
def refresh():
    """Decide the open intakes again from their stored analysis (after a master data import)."""
    db = get_db()
    if decisions.mode(db) == 'off':
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        result = decisions.refresh_open(db, time_budget=_budget(), limit=_limit())
    if result['remaining']:
        return _overview(weiter='neu-auswerten')
    flash('Alle offenen Eingänge sind neu ausgewertet.' if not result['failed']
          else 'Einige Eingänge liessen sich nicht neu auswerten. Bitte später nochmals versuchen.',
          'success' if not result['failed'] else 'error')
    return _overview()


def page_state(db) -> dict:
    """What the documents tab of the intake page needs of the return rules."""
    try:
        group = request.args.get('ausgang', overview_service.EXCEPTIONS)
        search = {'import_id': request.args.get('suche', type=int), 'q': request.args.get('q', '')[:100]}
        data = overview_service.overview(db, group=group, page=request.args.get('rpage', 1, type=int),
                                         search=search if search['import_id'] else None)
    except ValueError as exc:
        abort(400, str(exc))
    state = {'rules': data, 'rules_confirm': False, 'rules_confirm_clarified': False, 'rules_continue': '',
             'rules_result': None,
             'rules_settle_result': None, 'rules_list': False}
    if data is None:
        return state
    # The list replaces the table of open checks only in its default view; a search or
    # another state still shows the table with the history.
    state['rules_list'] = request.args.get('pdf_status', 'pending') == 'pending' and not request.args.get('pdf_q')
    state['rules_confirm'] = request.args.get('bestaetigen') == '1' and bool(data['ready'])
    state['rules_confirm_clarified'] = request.args.get('bestaetigen') == 'geklaert' and bool(data['clarified'])
    weiter = request.args.get('weiter', '')
    if (weiter == 'auswerten' and data['unevaluated']) or (weiter == 'erledigen' and data['settleable']) or \
            (weiter == 'neu-auswerten' and data['refresh_pending']):
        state['rules_continue'] = weiter
    finished = runs.get(db, session.pop(RUN_SESSION_KEY, None))
    if finished and finished['finished_at']:
        state['rules_result'] = overview_service.run_result(finished)
    settled = session.pop('return_rules_settled', None)
    if settled is not None:
        state['rules_settle_result'] = overview_service.settle_result(settled)
    return state
