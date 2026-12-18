"""«Erinnern»: one page to remind every manager with overdue documents of a cycle in one batch."""
from contextlib import ExitStack
from pathlib import Path
import secrets

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for

from .db import get_db
from .goal_routes import actor, protect
from .services import reminder_batches as service
from .services.outlook_lock import LockBusyError, package_lock


bp = Blueprint('reminder_batches', __name__, url_prefix='/arbeit/erinnern')
bp.before_request(protect)

# Seconds one request may work on a batch before the page sends the next step.
DEFAULT_TIME_BUDGET = 15
RESULT_SESSION_KEY = 'reminder_batch_result'
# Text HR edited for a batch that was refused, shown again in the confirmation once.
TEXT_SESSION_KEY = 'reminder_batch_text'


def _budget():
    return current_app.config.get('REMINDER_BATCH_TIME_BUDGET', DEFAULT_TIME_BUDGET)


def _limit():
    return current_app.config.get('REMINDER_BATCH_LIMIT')


def _cycle_id():
    return request.values.get('cycle_id', type=int)


def _page(cycle_id=None, **values):
    return redirect(url_for('reminder_batches.index', cycle_id=cycle_id or '', **values))


def _exclusive(stack: ExitStack) -> bool:
    """One batch action at a time (two windows, double click); False when another one runs."""
    try:
        stack.enter_context(package_lock(Path(current_app.config['DATABASE']).with_suffix('.reminders')))
    except ValueError:
        flash('Der Versand der Erinnerungen wird gerade in einem anderen Fenster bearbeitet. Bitte kurz warten.', 'info')
        return False
    return True


def _available(db) -> None:
    if not service.available(db):
        abort(409, 'Die Datenbank kennt diese Funktion noch nicht. Bitte die App einmal neu starten.')


def _no_outlook_in_test() -> None:
    if current_app.config.get('HR_REVIEW_SANDBOX'):
        abort(403, 'HR-Test: Outlook-Zugriff bleibt gesperrt.')


def _sender() -> str:
    """The configured HR sender; ValueError with a text for HR when there is none."""
    from .services.mail_dispatch import configured_sender
    return configured_sender(current_app.config.get('HR_MAILBOX_EMAIL', ''))


@bp.get('')
def index():
    db = get_db()
    cycles = db.execute('SELECT id,review_year,outlook_year FROM cycles ORDER BY review_year DESC,id DESC').fetchall()
    running = service.active(db)
    cycle_id = running['cycle_id'] if running else _cycle_id()
    if cycle_id is None and cycles:
        cycle_id = cycles[0]['id']
    if cycle_id is not None and not any(cycle['id'] == cycle_id for cycle in cycles):
        abort(404)
    finished = service.get(db, session.pop(RESULT_SESSION_KEY, None))
    state = {'cycles': cycles, 'cycle_id': cycle_id, 'available': service.available(db), 'running': running,
             'running_text': service.progress_text(running) if running else '',
             'pause_text': service.PAUSE_CODES.get(running['pause_code'], '') if running else '',
             'waiting': request.args.get('warten') == '1',
             'result': service.result_lines(finished) if finished and finished['finished_at'] else None,
             'unclear': service.unclear(db), 'unclear_text': service.UNCLEAR_TEXT,
             'legacy': service.legacy_open(db, cycle_id) if service.available(db) else [],
             'confirm': None, 'sent': _sent(db, cycle_id)}
    if state['available'] and not running and cycle_id is not None:
        state['confirm'] = _confirmation(db, cycle_id)
    return render_template('reminders/batch.html', active_nav='dialogs', **state)


def _sent(db, cycle_id) -> list[dict]:
    """Reminders of the cycle sent or left as drafts, newest first, for the folded part «Bereits erinnert»."""
    if cycle_id is None or not service.available(db):
        return []
    return [dict(row) for row in db.execute('''SELECT m.id,m.status,m.created_at,
            COALESCE(NULLIF(TRIM(COALESCE(e.first_name,'')||' '||COALESCE(e.last_name,'')),''),'Führungskraft ohne Namen')
                AS manager_name,
            (SELECT COUNT(*) FROM hr_reminder_message_parts p WHERE p.message_id=m.id) AS documents
        FROM hr_reminder_messages m JOIN hr_reminder_batches b ON b.id=m.batch_id
        LEFT JOIN employees e ON e.pn=m.manager_pn
        WHERE b.cycle_id=? AND m.status IN ('sent_confirmed','draft_created')
        ORDER BY m.created_at DESC,m.id DESC''', (cycle_id,))]


def _confirmation(db, cycle_id) -> dict:
    """What the confirmation of a batch shows: plan, sender, text, gap and the first preview."""
    text = session.pop(TEXT_SESSION_KEY, None) or {}
    value = request.args.get('abstand', text.get('gap', ''))[:10]
    gap_error = ''
    try:
        days = service.gap(value)
    except ValueError as exc:
        days, gap_error = service.DEFAULT_GAP_DAYS, str(exc)
    plan = service.plan(db, cycle_id, gap_days=days)
    confirm = {'plan': plan, 'subject': text.get('subject') or service.DEFAULT_SUBJECT,
               'body': text.get('body') or service.DEFAULT_BODY, 'gap': value or str(days), 'gap_error': gap_error,
               'sender': '', 'sender_error': '', 'preview': None, 'preview_error': '',
               'request_key': secrets.token_urlsafe(24), 'placeholders': service.PLACEHOLDERS}
    try:
        confirm['sender'] = _sender()
    except ValueError as exc:
        confirm['sender_error'] = str(exc)
        return confirm
    if plan['groups']:
        group = plan['groups'][0]
        try:
            subject, body_html = service.compose(group, group['parts'], sender_email=confirm['sender'],
                                                 subject_template=confirm['subject'], body_template=confirm['body'])
            confirm['preview'] = {'subject': subject, 'body_html': body_html}
        except ValueError as exc:
            confirm['preview_error'] = str(exc)
    return confirm


@bp.post('/vorschau')
def preview():
    """The personalised mail of one manager with the text as edited (JSON for the preview)."""
    db = get_db()
    _available(db)
    try:
        data = service.preview(db, _cycle_id(), sender_email=_sender(),
                               manager_pn=request.form.get('preview_manager_pn', '')[:20],
                               subject_template=request.form.get('subject_template', ''),
                               body_template=request.form.get('body_template', ''),
                               gap_days=service.gap(request.form.get('gap_days', '')))
    except ValueError as exc:
        return {'error': str(exc)}, 400
    return {'subject': data['subject'], 'body_html': data['body_html']}


@bp.post('/start')
def start():
    """Start a batch: one mail per manager, sent at once or left as Outlook drafts."""
    db = get_db()
    _available(db)
    _no_outlook_in_test()
    cycle_id = _cycle_id()
    subject = request.form.get('subject_template', '')
    body = request.form.get('body_template', '')
    days = request.form.get('gap_days', '')
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _page(cycle_id)
        try:
            batch_id = service.start(db, cycle_id, mode=request.form.get('mode', ''), sender_email=_sender(),
                                     request_key=request.form.get('request_key', ''), subject_template=subject,
                                     body_template=body, gap_days=days, user_id=actor())
        except ValueError as exc:
            flash(str(exc), 'error')
            session[TEXT_SESSION_KEY] = {'subject': subject[:service.SUBJECT_LIMIT + 50],
                                         'body': body[:service.BODY_LIMIT + 50], 'gap': days[:10]}
            return _page(cycle_id)
        return _step(db, batch_id)


@bp.post('/weiter')
def proceed():
    db = get_db()
    _available(db)
    _no_outlook_in_test()
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _page(_cycle_id())
        return _step(db, request.form.get('batch_id', type=int))


def _step(db, batch_id):
    try:
        batch = service.step(db, batch_id, user_id=actor(), time_budget=_budget(), limit=_limit())
    except LockBusyError:
        flash('Ein anderer Outlook-Vorgang läuft gerade. Der Versand der Erinnerungen macht in einigen Sekunden von selbst weiter.',
              'info')
        return _page(warten=1)
    if batch is None:
        flash('Dieser Versand der Erinnerungen ist bereits beendet.', 'info')
        return _page(_cycle_id())
    if batch['finished_at']:
        session[RESULT_SESSION_KEY] = batch['id']
    return _page(batch['cycle_id'])


@bp.post('/beenden')
def end():
    db = get_db()
    _available(db)
    batch_id = request.form.get('batch_id', type=int)
    with ExitStack() as stack:
        if not _exclusive(stack):
            return _page(_cycle_id())
        try:
            ended = service.end(db, batch_id, user_id=actor())
        except LockBusyError:
            flash('Ein anderer Outlook-Vorgang läuft gerade. Bitte kurz warten und nochmals versuchen.', 'info')
            return _page(_cycle_id())
    if ended:
        session[RESULT_SESSION_KEY] = batch_id
    else:
        flash('Dieser Versand der Erinnerungen ist bereits beendet.', 'info')
    return _page(_cycle_id())


@bp.post('/klaeren')
def resolve():
    """HR says what happened to interrupted mails, for all chosen at once."""
    db = get_db()
    _available(db)
    outcome = request.form.get('outcome', '')
    ids = [int(value) for value in request.form.getlist('message_id') if value.isdigit()]
    try:
        count = service.resolve_unclear(db, ids, outcome, user_id=actor())
    except LockBusyError:
        flash('Ein anderer Outlook-Vorgang läuft gerade. Bitte kurz warten und nochmals versuchen.', 'info')
    except ValueError as exc:
        flash(str(exc), 'error')
    else:
        flash(f'{count} als erinnert vermerkt.' if outcome == 'sent'
              else f'{count} als nicht gesendet vermerkt; beim nächsten Versand der Erinnerungen wieder dabei.', 'success')
    return _page(_cycle_id())


@bp.post('/altbestand')
def settle_legacy():
    """Settle the open reminders of the earlier single way together."""
    db = get_db()
    _available(db)
    cycle_id = _cycle_id()
    try:
        result = service.settle_legacy(db, cycle_id, reason=request.form.get('reason', ''),
                                       checked=request.form.get('checked') == 'yes', user_id=actor())
    except LockBusyError:
        flash('Ein anderer Outlook-Vorgang läuft gerade. Bitte kurz warten und nochmals versuchen.', 'info')
        return _page(cycle_id)
    except ValueError as exc:
        flash(str(exc), 'error')
        return _page(cycle_id)
    lines = []
    if result['sent_confirmed']:
        lines.append(f"{result['sent_confirmed']} als gesendet bestätigt.")
    if result['cancelled']:
        lines.append(f"{result['cancelled']} verworfen.")
    if result['failed']:
        lines.append(f"{result['failed']} liessen sich nicht klären; bitte einzeln beim Rückblick oder Ausblick.")
    flash(' '.join(lines) or 'Es gab keine offenen früheren Erinnerungen.', 'error' if result['failed'] else 'success')
    return _page(cycle_id)
