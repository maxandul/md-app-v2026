"""Saving the page «Einrichtung»: sender, folders and templates, for the administration account only."""
import secrets

from flask import Blueprint, abort, current_app, flash, g, redirect, request, session, url_for

from .auth import ROLE_SYSTEM_ADMIN, audit, login_required
from .services import setup_settings as settings


bp = Blueprint('setup', __name__, url_prefix='/einrichtung')


def may_edit() -> bool:
    """Sender, folders and templates are changed by the administration account only."""
    return bool(current_app.config.get('AUTH_DISABLED') or (g.user and g.user['role'] == ROLE_SYSTEM_ADMIN))


@bp.before_request
@login_required
def protect():
    if g.user and g.user['password_temporary']:
        return redirect(url_for('auth.change_password'))
    if not may_edit():
        abort(403)
    token = session.get('goal_csrf', '')
    if not token or not secrets.compare_digest(request.form.get('csrf_token', ''), token):
        abort(400, 'Die Seite ist abgelaufen. Bitte neu laden.')
    return None


def _back(anchor):
    return redirect(url_for('main.setup_guide', _anchor=anchor))


@bp.post('/<any(sender, folders):section>')
def save_section(section):
    anchor = 'absender' if section == 'sender' else 'ordner'
    try:
        changes = settings.check_section(current_app.config, section, request.form)
        reachable = settings.save_section(current_app.config, section, changes)
    except settings.SetupError as exc:
        flash(str(exc), 'error')
        return _back(anchor)
    audit('setup_changed', 'setup', section)
    flash(settings.SECTION_DONE[section], 'success')
    if not reachable:
        flash('Der Personaldossier-Ausgang ist im Moment nicht erreichbar. Bitte Laufwerk und Schreibrecht mit der '
              'Systemadministration prüfen; Ablagen bleiben bis dahin offen.', 'error')
    return _back(anchor)


@bp.post('/vorlagen/<any(review, outlook, probation, reflection, feedback):kind>')
def upload_template(kind):
    upload = request.files.get('template')
    try:
        if not upload or not upload.filename:
            raise settings.SetupError('Bitte eine Word-Datei mit der Endung .docx auswählen.')
        data = upload.stream.read(settings.MAX_TEMPLATE_BYTES + 1)
        settings.check_template(kind, upload.filename, data)
        settings.save_template(current_app.config, current_app.instance_path, kind, data)
    except settings.SetupError as exc:
        flash(str(exc), 'error')
        return _back('vorlagen')
    audit('setup_changed', 'setup', 'templates', kind=kind, change='uploaded')
    flash(f'Vorlage «{settings.TEMPLATE_KINDS[kind]}» hinterlegt.', 'success')
    return _back('vorlagen')


@bp.post('/vorlagen/<any(reflection, feedback):kind>/mitgeliefert')
def bundled_template(kind):
    try:
        settings.use_bundled(current_app.config, current_app.instance_path, kind)
    except settings.SetupError as exc:
        flash(str(exc), 'error')
        return _back('vorlagen')
    audit('setup_changed', 'setup', 'templates', kind=kind, change='bundled')
    flash(f'Für «{settings.TEMPLATE_KINDS[kind]}» gilt wieder die mitgelieferte Vorlage.', 'success')
    return _back('vorlagen')
