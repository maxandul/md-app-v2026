"""«Versand»: everything ready of a cycle, prepared and sent with one confirmation.

The page of a cycle shows what is ready, what is held back and why, and starts
a dispatch run (``services.dispatch_runs``). The earlier composition of a stage
(POST to the same address, then the dispatch page) stays reachable for now.
"""
from contextlib import ExitStack
import io
import secrets
from pathlib import Path

from itsdangerous import URLSafeTimedSerializer, BadSignature
from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, session,
                   url_for)

from .db import get_db
from .goal_routes import actor, protect
from .services import dispatch_runs as runs
from .services import dispatch_stages as service
from .services.dispatch_views import LABELS
from .services.intake_views import date_label
from .services.outlook_lock import LockBusyError, package_lock

bp = Blueprint('dispatch_stages', __name__, url_prefix='/arbeit/versandetappen')
bp.before_request(protect)

# Seconds one request may work on a run before the page sends the next step.
DEFAULT_TIME_BUDGET = 15
RESULT_SESSION_KEY = 'dispatch_run_result'
# Text HR edited for a run that was refused, shown again once.
TEXT_SESSION_KEY = 'dispatch_run_text'


def signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='md-dispatch-stage')


def _paths():
    return current_app.config['WORD_TEMPLATE_PATHS']


def _output_dir() -> Path:
    return Path(current_app.config['STORAGE_ROOT']) / 'word_dispatch'


def _budget():
    return current_app.config.get('DISPATCH_RUN_TIME_BUDGET', DEFAULT_TIME_BUDGET)


def _step_limit():
    return current_app.config.get('DISPATCH_RUN_LIMIT')


def _limit_from(values) -> dict:
    return runs.scope(values.getlist('org_unit'), values.getlist('manager_pn'))


def _sender() -> str:
    """The configured HR sender; ValueError with a text for HR when there is none."""
    from .services.mail_dispatch import configured_sender
    return configured_sender(current_app.config.get('HR_MAILBOX_EMAIL', ''))


def _no_outlook_in_test() -> None:
    if current_app.config.get('HR_REVIEW_SANDBOX'):
        abort(403, 'HR-Test: Outlook-Zugriff bleibt gesperrt.')


def _available(db) -> None:
    if not runs.available(db):
        abort(409, 'Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')


def _cycle(db, cycle_id):
    if not db.execute('SELECT 1 FROM cycles WHERE id=?', (cycle_id,)).fetchone():
        abort(404)


def _page(cycle_id, **values):
    return redirect(url_for('dispatch_stages.index', cycle_id=cycle_id, **values))


def _exclusive(stack: ExitStack) -> bool:
    """One run action at a time (two windows, double click); False when another one runs."""
    try:
        stack.enter_context(package_lock(Path(current_app.config['DATABASE']).with_suffix('.dispatch-runs')))
    except ValueError:
        flash('Der Versand wird gerade in einem anderen Fenster bearbeitet. Bitte kurz warten.', 'info')
        return False
    return True


@bp.get('')
def entry():
    """«Versand» in the navigation: the cycle of a run going on, else the chosen or latest cycle."""
    db = get_db()
    running = runs.active(db)
    if running:
        return _page(running['cycle_id'])
    chosen = request.args.get('cycle_id', type=int) or session.get('active_cycle_id')
    row = db.execute('SELECT id FROM cycles WHERE id=?', (chosen,)).fetchone() if chosen else None
    row = row or db.execute('SELECT id FROM cycles ORDER BY review_year DESC,id DESC LIMIT 1').fetchone()
    if row:
        return _page(row['id'])
    flash('Es gibt noch keinen Durchlauf. Bitte zuerst einen Durchlauf eröffnen.', 'info')
    return redirect(url_for('hr.cycle_plan'))


@bp.route('/<int:cycle_id>', methods=['GET', 'POST'])
def index(cycle_id):
    db = get_db()
    _cycle(db, cycle_id)
    if request.method == 'POST':
        return _compose_stage(db, cycle_id)
    cycles = db.execute('SELECT id,review_year,outlook_year FROM cycles ORDER BY review_year DESC,id DESC').fetchall()
    running = runs.active(db)
    if running and running['cycle_id'] != cycle_id:
        return _page(running['cycle_id'])
    finished = runs.get(db, session.pop(RESULT_SESSION_KEY, None))
    state = {'cycles': cycles, 'cycle_id': cycle_id, 'available': runs.available(db), 'running': running,
             'running_text': runs.progress_text(running) if running else '',
             'pause_text': runs.pause_text(running) if running else '',
             'waiting': request.args.get('warten') == '1',
             'result': runs.result_lines(finished) if finished and finished['finished_at'] else None,
             'unclear': runs.unclear(db, cycle_id), 'unclear_text': runs.UNCLEAR_TEXT,
             'drafts': runs.drafts(db, cycle_id), 'elsewhere': 0, 'confirm': None,
             'sap_import_id': db.execute('SELECT sap_import_id FROM cycles WHERE id=?', (cycle_id,)).fetchone()[0]}
    if state['available']:
        state['elsewhere'] = runs.open_elsewhere(db, cycle_id)
        if not running:
            state['confirm'] = _confirmation(db, cycle_id)
    return render_template('shipping/run.html', active_nav='dispatch', **state)


def _confirmation(db, cycle_id) -> dict:
    """What the page shows before a run: plan, limit, sender, text and the global obstacle, if any."""
    from .services.word_dispatch import DEFAULT_WORD_BODY, DEFAULT_WORD_SUBJECT
    text = session.pop(TEXT_SESSION_KEY, None) or {}
    limit = _limit_from(request.args)
    plan = runs.plan(db, cycle_id, limit=limit)
    confirm = {'plan': plan, 'limit': limit, 'limited': bool(limit['org_units'] or limit['manager_pns']),
               'subject': text.get('subject') or DEFAULT_WORD_SUBJECT, 'body': text.get('body') or DEFAULT_WORD_BODY,
               'sender': '', 'problem': runs.obstacles(plan, _paths()),
               'request_key': secrets.token_urlsafe(24), 'placeholders': runs.PLACEHOLDERS}
    try:
        confirm['sender'] = _sender()
    except ValueError as exc:
        confirm['problem'] = confirm['problem'] or str(exc)
    return confirm


@bp.post('/<int:cycle_id>/vorschau')
def preview(cycle_id):
    """The mail one manager would get, with the text as edited (JSON for the preview)."""
    db = get_db()
    _cycle(db, cycle_id)
    _available(db)
    try:
        data = runs.preview(db, cycle_id, template_paths=_paths(), work_dir=_output_dir(), sender_email=_sender(),
                            manager_pn=request.form.get('preview_manager_pn', '')[:20],
                            subject_template=request.form.get('subject_template', ''),
                            body_template=request.form.get('body_template', ''), limit=_limit_from(request.form))
    except (ValueError, OSError) as exc:
        return {'error': str(exc) or 'Vorschau nicht möglich.'}, 400
    return {'subject': data['subject'], 'body_html': data['body_html'],
            'recipient': data['manager_name'] + ' · ' + data['recipient']}


@bp.get('/<int:cycle_id>/beispiel')
def sample(cycle_id):
    """A sample package for one manager to look at; it is not registered and not sent."""
    db = get_db()
    _cycle(db, cycle_id)
    _available(db)
    try:
        made = runs.sample(db, cycle_id, template_paths=_paths(), work_dir=_output_dir(),
                           manager_pn=request.args.get('beispiel', '')[:20], limit=_limit_from(request.args))
    except (ValueError, OSError) as exc:
        flash(str(exc) or 'Beispiel nicht möglich.', 'error')
        return _page(cycle_id)
    from .auth import audit
    audit('dispatch_sample_downloaded', 'cycle', str(cycle_id), documents=len(made['manifest']['documents']))
    get_db().commit()
    return send_file(io.BytesIO(made['content']), as_attachment=True, download_name='Beispiel_' + made['filename'],
                     mimetype='application/zip')


@bp.post('/<int:cycle_id>/start')
def start(cycle_id):
    """Start a run: everything ready, sent at once or left as Outlook drafts."""
    db = get_db()
    _cycle(db, cycle_id)
    _available(db)
    _no_outlook_in_test()
    subject = request.form.get('subject_template', '')
    body = request.form.get('body_template', '')
    limit = _limit_from(request.form)
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _page(cycle_id, org_unit=limit['org_units'], manager_pn=limit['manager_pns'])
        try:
            run_id = runs.start(db, cycle_id, mode=request.form.get('mode', ''), sender_email=_sender(),
                                request_key=request.form.get('request_key', ''), template_paths=_paths(),
                                subject_template=subject, body_template=body, limit=limit, user_id=actor())
        except ValueError as exc:
            flash(str(exc), 'error')
            session[TEXT_SESSION_KEY] = {'subject': subject[:runs.SUBJECT_LIMIT + 50],
                                         'body': body[:runs.BODY_LIMIT + 50]}
            return _page(cycle_id, org_unit=limit['org_units'], manager_pn=limit['manager_pns'])
        return _step(db, run_id, cycle_id)


@bp.post('/<int:cycle_id>/weiter')
def proceed(cycle_id):
    """Go on with the run, or try again those not sent («Weiter», «Erneut versuchen»)."""
    db = get_db()
    _available(db)
    _no_outlook_in_test()
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _page(cycle_id)
        return _step(db, request.form.get('run_id', type=int), cycle_id)


def _step(db, run_id, cycle_id):
    try:
        run = runs.step(db, run_id, template_paths=_paths(), output_dir=_output_dir(), user_id=actor(),
                        time_budget=_budget(), limit=_step_limit())
    except LockBusyError:
        flash('Ein anderer Outlook-Vorgang läuft gerade. Der Versand macht in einigen Sekunden von selbst weiter.',
              'info')
        return _page(cycle_id, warten=1)
    if run is None:
        flash('Dieser Versand ist bereits beendet.', 'info')
        return _page(cycle_id)
    if run['finished_at']:
        session[RESULT_SESSION_KEY] = run['id']
    return _page(run['cycle_id'])


@bp.post('/<int:cycle_id>/beenden')
def end(cycle_id):
    db = get_db()
    _available(db)
    run_id = request.form.get('run_id', type=int)
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _page(cycle_id)
        try:
            ended = runs.end(db, run_id, user_id=actor())
        except LockBusyError:
            flash('Ein anderer Outlook-Vorgang läuft gerade. Bitte kurz warten und nochmals versuchen.', 'info')
            return _page(cycle_id)
    if ended:
        session[RESULT_SESSION_KEY] = run_id
    else:
        flash('Dieser Versand ist bereits beendet.', 'info')
    return _page(cycle_id)


@bp.post('/<int:cycle_id>/klaeren')
def resolve(cycle_id):
    """HR says what happened to interrupted mails, for all chosen at once."""
    db = get_db()
    _available(db)
    outcome = request.form.get('outcome', '')
    ids = [int(value) for value in request.form.getlist('item_id') if value.isdigit()]
    try:
        count = runs.resolve_unclear(db, ids, outcome, user_id=actor())
    except LockBusyError:
        flash('Ein anderer Outlook-Vorgang läuft gerade. Bitte kurz warten und nochmals versuchen.', 'info')
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash(f'{count} als gesendet vermerkt.' if outcome == 'sent'
              else f'{count} als nicht gesendet vermerkt; beim nächsten Versand wieder dabei.', 'success')
    return _page(cycle_id)


@bp.post('/<int:cycle_id>/entwuerfe')
def settle_drafts(cycle_id):
    """All drafts shown: sent in Outlook, or discarded."""
    db = get_db()
    _cycle(db, cycle_id)
    _available(db)
    outcome = request.form.get('outcome', '')
    ids = [int(value) for value in request.form.getlist('package_id') if value.isdigit()]
    try:
        count = runs.settle_drafts(db, cycle_id, ids, outcome, user_id=actor())
    except LockBusyError:
        flash('Ein anderer Outlook-Vorgang läuft gerade. Bitte kurz warten und nochmals versuchen.', 'info')
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash(f'{count} {"Entwurf" if count == 1 else "Entwürfe"} als versendet vermerkt.' if outcome == 'sent'
              else f'{count} {"Entwurf" if count == 1 else "Entwürfe"} als verworfen vermerkt; '
                   'die Unterlagen sind wieder bereit.', 'success')
    return _page(cycle_id)


# --- Earlier composition of a stage (reached by POST only; removed in a later step) -------------


def _compose_stage(db, cycle_id):
    paths = _paths()
    preview = None
    token = ''
    session.setdefault('dispatch_stage_owner', secrets.token_urlsafe(32))
    proposal = dict(org_units=request.values.getlist('org_unit'), manager_pns=request.form.getlist('manager_pn'),
                    exclude_managers=request.form.getlist('exclude_manager'))
    try:
        if request.form.get('action') == 'prepare':
            saved = signer().loads(request.form.get('stage_token', ''), max_age=3600)
            if saved['owner'] != session['dispatch_stage_owner'] or saved['cycle_id'] != cycle_id:
                raise ValueError('Die Vorschau gehört zu einer anderen Sitzung oder einem anderen Durchlauf.')
            batch, ids = service.prepare(db, cycle_id, expected=saved['fingerprint'], template_paths=paths,
                                         output_dir=_output_dir(), **saved['proposal'])
            from .auth import audit
            audit('dispatch_stage_prepared', 'cycle', str(cycle_id), package_ids=ids)
            flash(f'{len(ids)} Versandpaket(e) vorbereitet. Jetzt Outlook-Entwürfe erstellen und den Versand bestätigen.',
                  'success')
            return redirect(url_for('main.dispatch', cycle_id=cycle_id, word_batch=batch.parent.name))
        preview = service.plan(db, cycle_id, template_paths=paths, **proposal)
        token = signer().dumps(dict(owner=session['dispatch_stage_owner'], cycle_id=cycle_id, proposal=proposal,
                                    fingerprint=preview['fingerprint']))
    except (ValueError, LookupError, OSError, BadSignature, KeyError, TypeError) as exc:
        db.rollback()
        flash(str(exc) or 'Vorschau abgelaufen. Bitte erneut prüfen.', 'error')
    rows = service.inventory(db, cycle_id, on_error=lambda _row, _error: None)
    managers = {p['manager_pn']: p['manager_name'] for p in rows}
    return render_template('shipping/stage.html', active_nav='dispatch', cycle_id=cycle_id, proposal=proposal,
                           preview=preview, stage_token=token, date_label=date_label,
                           status_labels={**LABELS, 'received': 'Unterlage bereits eingegangen'},
                           units=sorted({p['form_org_unit'] for p in rows if p['form_org_unit']}), managers=managers,
                           csrf_token=session['goal_csrf'])
