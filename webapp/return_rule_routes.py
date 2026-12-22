"""Return rules on the intake page: setting, evaluation and batch actions in short steps."""
from contextlib import ExitStack
from pathlib import Path
import secrets

from flask import Blueprint, abort, current_app, flash, g, redirect, request, session, url_for

from .auth import audit, login_required
from .db import get_db
from .services import return_clarifications as clarifications
from .services import return_decisions as decisions
from .services import return_overview as overview_service
from .services import return_requests as requests_service
from .services import return_runs as runs
from .services.outlook_lock import package_lock


bp = Blueprint('return_rules', __name__, url_prefix='/ruecklaeufe/regeln')

# Seconds one request may work on a batch before the page sends the next step.
DEFAULT_TIME_BUDGET = 15
RUN_SESSION_KEY = 'return_rules_run'
SETTLE_SESSION_KEY = 'return_rules_settle'
FILE_SESSION_KEY = 'return_rules_file'
REQUEST_SESSION_KEY = 'return_requests_batch'
# Text HR edited for a batch that was refused, shown again in the confirmation once.
REQUEST_TEXT_SESSION_KEY = 'return_requests_text'
# Set once by an answer that cleared an intake: the next view of the list counts down to the takeover.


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


def _back_to_line(import_id: int, anchor: str = '', **values):
    """Back to the same place of the list (selection, page), at the line of the intake (or at ``anchor``)."""
    group = request.form.get('ausgang', overview_service.EXCEPTIONS)
    if group != overview_service.EXCEPTIONS and group not in overview_service.GROUPS:
        group = overview_service.EXCEPTIONS
    page = request.form.get('rpage', 1, type=int) or 1
    return redirect(url_for('main.returns_overview', tab='documents', cycle_id='', ausgang=group, rpage=page,
                            _anchor=anchor or f'eingang-{import_id}', **values))


def _exclusive(stack: ExitStack) -> bool:
    """One batch action at a time (two windows, double click); False when another one runs."""
    try:
        stack.enter_context(package_lock(Path(current_app.config['DATABASE']).with_suffix('.return-rules')))
    except ValueError:
        flash('Eine Auswertung oder Übernahme läuft gerade in einem anderen Fenster. Bitte kurz warten.', 'info')
        return False
    return True


@bp.post('/stufe')
def set_mode():
    """Any HR account (hr_admin or system_admin) may change the setting; it is audited."""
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


def _advance(db, run_id):
    """One step of the run; the run afterwards (None when it is no longer the active one)."""
    run = runs.step(db, run_id, handoff_dir=_handoff_dir(), user_id=actor(), ocr=decisions.ocr_reader(),
                    backup_root=current_app.config['BACKUP_ROOT'], time_budget=_budget(), limit=_limit())
    if run is None:
        flash('Diese Übernahme ist bereits beendet oder wurde neu gestartet.', 'info')
    elif run['finished_at']:
        session[RUN_SESSION_KEY] = run['id']
        audit('return_rules_run_finished', 'hr_return_rule_runs', str(run['id']), counts=run['counts'],
              stop_code=run['stop_code'], backup=run['backup'])
    return run


def _step(db, run_id):
    _advance(db, run_id)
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


@bp.post('/ablegen')
def file_pending():
    """«Jetzt ablegen»: file what an interrupted intake process left in the dossier outbox, in steps.

    A click (and its continuation) also files the documents held back before migration 019; the
    continuation of an upload files only what the upload itself would.
    """
    db = get_db()
    counts = dict(session.get(FILE_SESSION_KEY) or {}) if request.form.get('continue') == '1' else {'by_hand': 1}
    by_hand = bool(counts.get('by_hand'))
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        if runs.active(db):
            flash('Eine Übernahme läuft gerade; sie legt die Dokumente am Ende selbst ab.', 'info')
            return _overview()
        result = decisions.file_pending(db, _handoff_dir(), actor(), time_budget=_budget(), by_hand=by_hand)
    for code in decisions.FILING_CODES + ('scan_required',):
        counts[code] = counts.get(code, 0) + result[code]
    # Only a file in the outbox is progress: a document that keeps failing ends the continuation.
    if result['remaining'] and not result['interrupted'] and result['staged']:
        session[FILE_SESSION_KEY] = counts
        return _overview(weiter='ablegen')
    session.pop(FILE_SESSION_KEY, None)
    counts['interrupted'] = int(result['interrupted'] and not result['technical'])
    counts['technical'] = int(result['technical'])
    flash('Ablage beendet. ' + ' '.join(overview_service.filing_result(counts)),
          'error' if result['interrupted'] else 'success')
    return _overview()


@bp.post('/klaeren/<int:import_id>')
def clarify(import_id):
    """One fact HR gives in the line of an exception. An answer that clears the intake takes it over at once."""
    db = get_db()
    if decisions.mode(db) == 'off' or not clarifications.available(db):
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')
    try:
        decision = clarifications.store(db, import_id, request.form.get('field', ''), request.form.get('value', ''),
                                        user_id=actor())
    except ValueError as exc:
        flash(str(exc), 'error')
        return _back_to_line(import_id)
    if decision.outcome != 'accepted':
        flash('Vorgemerkt. Bitte die nächste Frage in derselben Zeile beantworten.', 'success')
        return _back_to_line(import_id)
    subject = overview_service.clarified_subject_of(db, import_id)
    if subject is None:
        # Accepted, but an earlier attempt stopped it: it stays in the list with its reason.
        flash('Vorgemerkt. Der Eingang ist jetzt geklärt.', 'success')
        return _back_to_line(import_id)
    waiting = ('Vorgemerkt. Der Eingang ist jetzt geklärt und steht unter «Geklärt». {} '
               f'Danach übernimmst du ihn mit «{overview_service.clarified_button(db)}» oben auf der Seite.')
    with ExitStack() as stack:
        try:
            stack.enter_context(package_lock(Path(current_app.config['DATABASE']).with_suffix('.return-rules')))
        except ValueError:
            flash(waiting.format('In einem anderen Fenster läuft gerade eine Auswertung oder Übernahme.'), 'success')
            return _back_to_line(import_id)
        # Asked with the lock held: a new start would close a run another window began in between as replaced.
        if runs.active(db):
            flash(waiting.format('Eine Übernahme läuft gerade.'), 'success')
            return _back_to_line(import_id)
        run = _advance(db, runs.start(db, user_id=actor(), selection='clarified'))
    taken = overview_service.taken_over_text(run, subject) if run else ''
    if not taken or overview_service.clarified_subject_of(db, import_id) is not None:
        # Not finished in one step, or something was not taken over: «Ergebnis der Auswertung» goes on and says why.
        return _overview()
    # The short sentence replaces the result box of the run; HR goes on with the next line of the list.
    session.pop(RUN_SESSION_KEY, None)
    flash(taken, 'success')
    return _back_to_line(import_id, anchor='ausnahmen')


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
    flash('Angaben zurückgenommen. Die Frage steht wieder in der Zeile des Eingangs.' if removed
          else 'Es waren keine Angaben vorgemerkt.', 'success')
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
    if result.code in ('settled_duplicate', 'settled_not_md', 'settled_superseded'):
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


# --- Requests to managers («Nachfordern») ----------------------------------------------------


def _requests_open(db) -> None:
    if decisions.mode(db) == 'off' or not requests_service.available(db):
        abort(409, 'Die automatische Auswertung ist ausgeschaltet.')


def _sender() -> str:
    """The configured HR sender; ValueError with a text for HR when there is none."""
    from .services.mail_dispatch import configured_sender
    return configured_sender(current_app.config.get('HR_MAILBOX_EMAIL', ''))


@bp.post('/nachfordern/vorschau')
def request_preview():
    """The personalised mail of one manager with the text as edited (JSON for the preview)."""
    db = get_db()
    _requests_open(db)
    try:
        data = requests_service.preview(db, sender_email=_sender(),
                                        manager_pn=request.form.get('preview_manager_pn', '')[:20],
                                        subject_template=request.form.get('subject_template', ''),
                                        body_template=request.form.get('body_template', ''))
    except ValueError as exc:
        return {'error': str(exc)}, 400
    return {'subject': data['subject'], 'body_html': data['body_html']}


@bp.post('/nachfordern')
def request_start():
    """Start a batch: one mail per manager, sent at once or left as Outlook drafts."""
    db = get_db()
    _requests_open(db)
    subject = request.form.get('subject_template', '')
    body = request.form.get('body_template', '')
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        try:
            batch_id = requests_service.start(db, mode=request.form.get('mode', ''), sender_email=_sender(),
                                              subject_template=subject, body_template=body, user_id=actor())
        except ValueError as exc:
            flash(str(exc), 'error')
            session[REQUEST_TEXT_SESSION_KEY] = {'subject': subject[:requests_service.SUBJECT_LIMIT + 50],
                                                 'body': body[:requests_service.BODY_LIMIT + 50]}
            return _overview(nachfordern=1)
        return _request_step(db, batch_id)


@bp.post('/nachfordern/weiter')
def request_continue():
    db = get_db()
    _requests_open(db)
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _overview()
        return _request_step(db, request.form.get('batch_id', type=int))


def _request_step(db, batch_id):
    try:
        batch = requests_service.step(db, batch_id, user_id=actor(), time_budget=_budget(), limit=_limit())
    except ValueError:
        flash('Ein anderer Outlook-Vorgang läuft gerade. Bitte kurz warten und dann «Weiter» wählen.', 'info')
        return _overview()
    if batch is None:
        flash('Dieser Versand der Nachforderungen ist bereits beendet oder wurde neu gestartet.', 'info')
        return _overview()
    if batch['finished_at']:
        session[REQUEST_SESSION_KEY] = batch['id']
    return _overview()


@bp.post('/nachfordern/<int:import_id>/freigeben')
def request_release(import_id):
    """«Nochmals nachfordern lassen»: the request of this intake no longer counts."""
    db = get_db()
    _requests_open(db)
    if requests_service.release(db, import_id, user_id=actor()):
        flash('Wird beim nächsten Versand der Nachforderungen wieder nachgefordert.', 'success')
    else:
        flash('Für diesen Eingang gibt es keine gültige Nachforderung.', 'error')
    return _back_to_line(import_id)


@bp.post('/nachfordern/mail/<int:message_id>')
def request_resolve(message_id):
    """HR says what happened to an interrupted mail."""
    db = get_db()
    _requests_open(db)
    outcome = request.form.get('outcome', '')
    try:
        requests_service.resolve_unclear(db, message_id, outcome, user_id=actor())
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash('Als nachgefordert vermerkt.' if outcome == 'sent' else 'Wird beim nächsten Versand der Nachforderungen wieder nachgefordert.',
              'success')
    import_id = request.form.get('import_id', type=int)
    return _back_to_line(import_id) if import_id else _overview()


def _request_confirmation(db, data) -> dict | None:
    """What the confirmation of a request batch shows: plan, sender, text and the first preview."""
    plan = data.get('request_plan')
    if not plan or not plan['messages'] or request.args.get('nachfordern') != '1':
        return None
    text = session.pop(REQUEST_TEXT_SESSION_KEY, None) or {}
    confirm = {'plan': plan, 'subject': text.get('subject') or requests_service.DEFAULT_SUBJECT,
               'body': text.get('body') or requests_service.DEFAULT_BODY, 'sender': '', 'sender_error': '',
               'preview': None, 'preview_error': ''}
    try:
        confirm['sender'] = _sender()
    except ValueError as exc:
        confirm['sender_error'] = str(exc)
        return confirm
    group = plan['groups'][0]
    try:
        subject, body_html = requests_service.compose(group, group['items'], sender_email=confirm['sender'],
                                                      subject_template=confirm['subject'],
                                                      body_template=confirm['body'])
        confirm['preview'] = {'subject': subject, 'body_html': body_html}
    except ValueError as exc:
        confirm['preview_error'] = str(exc)
    return confirm


def page_state(db) -> dict:
    """What the documents tab of the intake page needs of the return rules."""
    try:
        group = request.args.get('ausgang', overview_service.EXCEPTIONS)
        search = {'import_id': request.args.get('suche', type=int), 'q': request.args.get('q', '')[:100]}
        data = overview_service.overview(db, group=group, page=request.args.get('rpage', 1, type=int),
                                         search=search if search['import_id'] else None)
    except ValueError as exc:
        abort(400, str(exc))
    state = {'rules': data, 'rules_confirm': False, 'rules_continue': '', 'rules_result': None,
             'rules_settle_result': None, 'rules_list': False, 'rules_request_confirm': None,
             'rules_request_result': None, 'rules_unfiled': None}
    if data is None:
        # Stage «Aus»: only the line of what is still to file, as long as there is something.
        unfiled = decisions.pending_count(db, by_hand=True) if decisions.available(db) else 0
        if unfiled and not runs.active(db):
            state['rules_unfiled'] = {'unfiled': unfiled, 'text': overview_service.unfiled_text(unfiled)}
            if request.args.get('weiter', '') == 'ablegen':
                state['rules_continue'] = 'ablegen'
        return state
    # The list replaces the table of open checks only in its default view; a search or
    # another state still shows the table with the history.
    state['rules_list'] = request.args.get('pdf_status', 'pending') == 'pending' and not request.args.get('pdf_q')
    state['rules_confirm'] = request.args.get('bestaetigen') == '1' and bool(data['ready'])
    weiter = request.args.get('weiter', '')
    if (weiter == 'auswerten' and data['unevaluated']) or (weiter == 'erledigen' and data['settleable']) or \
            (weiter == 'neu-auswerten' and data['refresh_pending']) or (weiter == 'ablegen' and data['unfiled']):
        state['rules_continue'] = weiter
    finished = runs.get(db, session.pop(RUN_SESSION_KEY, None))
    if finished and finished['finished_at']:
        state['rules_result'] = overview_service.run_result(finished)
    settled = session.pop('return_rules_settled', None)
    if settled is not None:
        state['rules_settle_result'] = overview_service.settle_result(settled)
    state['rules_request_confirm'] = _request_confirmation(db, data)
    finished_batch = requests_service.get(db, session.pop(REQUEST_SESSION_KEY, None))
    if finished_batch and finished_batch['finished_at']:
        state['rules_request_result'] = requests_service.result_lines(finished_batch)
    return state
