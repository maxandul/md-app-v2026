"""Values the administration account changes on the page «Einrichtung».

The two JSON files in the instance folder stay the storage. This module keeps three
steps apart: reading for the page, checking input, and saving. Saving writes the file
atomically and updates ``app.config`` in the same step, so no restart is needed. Values
an environment variable dictates are shown but never written or overwritten.
Messages are for HR; audit entries and log lines carry no values, paths or file names.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile, ZipFile, is_zipfile

from webapp.organisation import DEFAULTS, LABELS, default_path, locked_keys, validate_entered, validate_organisation
from .word_packages import load_word_config, preparation_templates
from .word_templates import WordTemplate, render_feedback_form, render_word_form

log = logging.getLogger(__name__)

# One process, several threads (Waitress): one save at a time keeps every file whole.
_LOCK = threading.Lock()

LOCKED_TEXT = 'Vom Betrieb vorgegeben.'
WRITE_FAILED = ('Nicht gespeichert: Die App darf hier nicht schreiben. Bitte die Systemadministration '
                'um Schreibrecht für den Ordner der App bitten und danach erneut speichern.')
UNREADABLE = ('Nicht gespeichert: Die gespeicherte Einrichtung ist nicht lesbar. '
              'Bitte die Systemadministration beiziehen.')

# Section → fields in page order; each field has its own form name (no key in the page).
SECTIONS = {
    'sender': ('HR_MAILBOX_EMAIL', 'OUTLOOK_MAILBOX_NAME', 'OUTLOOK_TARGET_FOLDER'),
    'folders': ('DOSSIER_HANDOFF_ROOT', 'PUBLIC_BASE_URL'),
}
SECTION_DONE = {'sender': 'Absender und Outlook gespeichert.', 'folders': 'Ordner und Adresse gespeichert.'}
FIELDS = {
    'HR_MAILBOX_EMAIL': ('sender_email', 'Von dieser Adresse verschickt die App die Unterlagen an die Führungskräfte.'),
    'OUTLOOK_MAILBOX_NAME': ('mailbox', 'So heisst das Postfach links in der Ordnerliste von Outlook. '
                             'Dort liest die App die eingehenden Formulare.'),
    'OUTLOOK_TARGET_FOLDER': ('done_folder', 'Fertig verarbeitete Mails verschiebt die App in diesen Outlook-Ordner. '
                              'Leer lassen für «Mitarbeitenden-Dialog».'),
    'DOSSIER_HANDOFF_ROOT': ('handoff_folder', 'Hierhin legt die App geprüfte Rückläufe für die Ablage im Personaldossier. '
                             'Vollständiger Pfad mit Laufwerk oder Netzwerkpfad.'),
    'PUBLIC_BASE_URL': ('app_address', 'Mit dieser Adresse öffnen andere HR-Arbeitsplätze die App. '
                        'Leer lassen, wenn nur an diesem Computer gearbeitet wird.'),
}

TEMPLATE_KINDS = {
    'review': 'Rückblick',
    'outlook': 'Ausblick',
    'probation': 'Rückblick auf die Probezeit',
    'reflection': 'Vorbereitung Reflexion',
    'feedback': 'Vorbereitung Feedback',
}
OPTIONAL_KINDS = ('reflection', 'feedback')
TEMPLATE_FOLDER = 'vorlagen'
MAX_TEMPLATE_BYTES = 10 * 1024 * 1024


class SetupError(ValueError):
    """A refusal in HR language; nothing was changed."""


# --- Reading --------------------------------------------------------------------------

def default_handoff_root(config) -> str:
    """The app's own hand-over folder, used when no folder is set."""
    return str(Path(config['STORAGE_ROOT']) / 'dossier_ready')


def locked(config) -> set:
    return locked_keys(config.get('_ORG_ENV_OVERRIDES') or [])


def fields(config, section) -> list[dict]:
    """The fields of one section with their current value, for the form or for reading."""
    blocked = locked(config)
    rows = []
    for key in SECTIONS[section]:
        name, help_text = FIELDS[key]
        value = config.get(key) or ''
        if key == 'DOSSIER_HANDOFF_ROOT' and value == default_handoff_root(config):
            value = ''
        rows.append({'name': name, 'label': LABELS[key], 'help': help_text, 'value': value,
                     'locked': key in blocked})
    return rows


def template_rows(config) -> list[dict]:
    """One line per template kind: label, state and whether HR's own file is in use."""
    paths = config.get('WORD_TEMPLATE_PATHS') or {}
    bundled = preparation_templates(paths)
    rows = []
    for kind, label in TEMPLATE_KINDS.items():
        own = paths.get(kind)
        path = Path(own) if own else bundled.get(kind)
        present = bool(path and path.is_file())
        if own and present:
            state = 'Hinterlegt, Stand ' + datetime.fromtimestamp(path.stat().st_mtime).strftime('%d.%m.%Y')
        elif not own and kind in OPTIONAL_KINDS and present:
            state = 'Mitgelieferte Vorlage'
        else:
            state = 'Fehlt'
        rows.append({'kind': kind, 'label': label, 'state': state, 'ready': present,
                     'optional': kind in OPTIONAL_KINDS, 'own': bool(own)})
    return rows


def word_notices(config) -> list[dict]:
    """Sentences about the list of templates itself: given by operations or damaged."""
    notices = []
    if config.get('WORD_CONFIG_ENV_OVERRIDE'):
        notices.append({'error': False, 'text': 'Wo die Liste der Vorlagen liegt, ist vom Betrieb vorgegeben; '
                        'Änderungen hier werden dort gespeichert.'})
    if config.get('WORD_CONFIG_ERROR'):
        notices.append({'error': True, 'text': 'Die Liste der Vorlagen ist beschädigt und wird nicht verwendet; '
                        'beim nächsten Hochladen wird sie neu geschrieben, gültige Einträge bleiben und die alte '
                        'Datei wird als Kopie daneben gesichert.'})
    return notices


def page(config, checks, *, can_edit: bool) -> dict:
    """Everything the page «Einrichtung» shows apart from the automation block."""
    missing = [(name, hint) for name, ready, hint in checks if not ready]
    return {'can_edit': can_edit, 'missing': missing, 'checks': checks,
            'sender': fields(config, 'sender'), 'folders': fields(config, 'folders'),
            'default_folder': default_handoff_root(config),
            'folder_unreachable': bool(config.get('DOSSIER_HANDOFF_STARTUP_ERROR')),
            'templates': template_rows(config), 'word_notices': word_notices(config),
            'locked_text': LOCKED_TEXT}


# --- Checking -------------------------------------------------------------------------

def check_section(config, section: str, form) -> dict:
    """The changes a form asks for, checked like a file at start and for typing slips; locked keys are left out."""
    if section not in SECTIONS:
        raise SetupError('Unbekannter Abschnitt.')
    blocked = locked(config)
    changes = {key: form.get(FIELDS[key][0], '').strip() for key in SECTIONS[section] if key not in blocked}
    if 'OUTLOOK_TARGET_FOLDER' in changes and not changes['OUTLOOK_TARGET_FOLDER']:
        changes['OUTLOOK_TARGET_FOLDER'] = DEFAULTS['OUTLOOK_TARGET_FOLDER']
    candidate = {key: config.get(key) or '' for key in DEFAULTS} | changes
    try:
        validate_entered(changes)
        validate_organisation(candidate)
    except ValueError as exc:
        raise SetupError(str(exc)) from exc
    return changes


def check_template(kind: str, filename: str, data: bytes) -> None:
    """Refuse anything but a Word document the app can fill for this kind."""
    if kind not in TEMPLATE_KINDS:
        raise SetupError('Unbekannte Vorlagenart.')
    name = filename or ''
    if not name or any(sep in name for sep in '/\\') or '..' in name or not name.lower().endswith('.docx'):
        raise SetupError('Bitte eine Word-Datei mit der Endung .docx auswählen.')
    if len(data) > MAX_TEMPLATE_BYTES:
        raise SetupError(f'Die Datei ist zu gross; erlaubt sind höchstens {MAX_TEMPLATE_BYTES // (1024 * 1024)} MB.')
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'vorlage.docx'
        path.write_bytes(data)
        if not is_zipfile(path):
            raise SetupError('Die Datei ist kein Word-Dokument.')
        try:
            with ZipFile(path) as archive:
                if 'word/document.xml' not in archive.namelist():
                    raise SetupError('Die Datei ist kein Word-Dokument.')
        except BadZipFile as exc:
            raise SetupError('Die Datei ist kein Word-Dokument.') from exc
        _trial(kind, path)


def _trial(kind: str, path: Path) -> None:
    """Fill the template as the app does when it prepares documents (same checks, same messages)."""
    label = TEMPLATE_KINDS[kind]
    try:
        if kind in ('review', 'outlook', 'probation'):
            render_word_form(path, kind=kind, fields={})
        elif kind == 'feedback':
            render_feedback_form(path, manager_name='', manager_pn='')
        else:
            WordTemplate(path)
    except ValueError as exc:
        reason = str(exc).replace('vorlage.docx', 'diese Datei')
        raise SetupError(f'Die Datei passt nicht als Vorlage «{label}»: {reason}') from exc


# --- Saving ---------------------------------------------------------------------------

def save_section(config, section: str, changes: dict) -> bool:
    """Write the checked changes and use them at once; returns False if the folder is unreachable."""
    with _LOCK:
        path = Path(config.get('_ORG_CONFIG_PATH') or default_path())
        stored = _read_organisation(path)
        stored.update(changes)
        _write_json(path, stored)
        config['_ORG_CONFIG_PATH'] = str(path)
        config['_ORG_CONFIG_LOADED'] = True
        for key, value in changes.items():
            config[key] = (value or default_handoff_root(config)) if key == 'DOSSIER_HANDOFF_ROOT' else value
        if 'DOSSIER_HANDOFF_ROOT' in changes:
            return prepare_handoff(config)
    return True


def prepare_handoff(config) -> bool:
    """Create the hand-over folder as the start does; an unreachable drive is noted, not fatal."""
    try:
        Path(config['DOSSIER_HANDOFF_ROOT']).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        config['DOSSIER_HANDOFF_STARTUP_ERROR'] = str(exc)
        return False
    config['DOSSIER_HANDOFF_STARTUP_ERROR'] = ''
    return True


def save_template(config, instance_path, kind: str, data: bytes) -> None:
    """Store a checked template under its fixed name and enter it in the list of templates."""
    with _LOCK:
        config_path = Path(config['WORD_CONFIG_PATH'])
        content, damaged = _read_word_config(config_path)
        folder = Path(instance_path) / TEMPLATE_FOLDER
        target = folder / f'{kind}.docx'
        previous = _snapshot(config_path)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            staged = _stage(folder, data)
        except OSError as exc:
            raise _write_failed(exc) from exc
        try:
            if damaged:
                _keep_copy(config_path)
            content['templates'][kind] = _entry(config_path, target)
            _write_json(config_path, content)
            try:
                os.replace(staged, target)
            except OSError as exc:
                _restore(config_path, previous)
                raise _write_failed(exc) from exc
        finally:
            staged.unlink(missing_ok=True)
        _use_word_config(config, config_path)


def use_bundled(config, instance_path, kind: str) -> None:
    """Go back to the template shipped with the app for an optional kind."""
    if kind not in OPTIONAL_KINDS:
        raise SetupError('Für diese Vorlage gibt es keine mitgelieferte Fassung.')
    with _LOCK:
        config_path = Path(config['WORD_CONFIG_PATH'])
        content, damaged = _read_word_config(config_path)
        if kind in content['templates'] or damaged:
            if damaged:
                _keep_copy(config_path)
            content['templates'].pop(kind, None)
            _write_json(config_path, content)
        _use_word_config(config, config_path)
        own = Path(instance_path) / TEMPLATE_FOLDER / f'{kind}.docx'
        try:
            own.unlink(missing_ok=True)
        except OSError:
            pass


def _read_organisation(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        content = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise SetupError(UNREADABLE) from exc
    if not isinstance(content, dict):
        raise SetupError(UNREADABLE)
    return content


def _read_word_config(path: Path) -> tuple[dict, bool]:
    """The list of templates and whether it was damaged; valid entries and other content stay."""
    if not path.exists():
        return {'templates': {}}, False
    try:
        content = json.loads(path.read_text(encoding='utf-8-sig'))
    except ValueError:
        return {'templates': {}}, True
    except OSError as exc:
        raise _write_failed(exc) from exc
    if not isinstance(content, dict):
        return {'templates': {}}, True
    templates = content.get('templates')
    templates = templates if isinstance(templates, dict) else {}
    kept = {kind: value for kind, value in templates.items() if kind in TEMPLATE_KINDS and isinstance(value, str)}
    damaged = kept != content.get('templates')
    content['templates'] = kept
    return content, damaged


def _entry(config_path: Path, target: Path) -> str:
    """Relative to the list when the template lies beside it, so a moved instance keeps working."""
    try:
        return target.relative_to(config_path.parent).as_posix()
    except ValueError:
        return str(target)


def _use_word_config(config, path: Path) -> None:
    config['WORD_TEMPLATE_PATHS'] = load_word_config(path)
    config['WORD_CONFIG_LOADED'] = path.is_file()
    config['WORD_CONFIG_ERROR'] = ''


def _write_json(path: Path, content: dict) -> None:
    text = json.dumps(content, ensure_ascii=False, indent=2) + '\n'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = _stage(path.parent, text.encode('utf-8'))
        try:
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    except OSError as exc:
        raise _write_failed(exc) from exc


def _stage(folder: Path, data: bytes) -> Path:
    """A complete temporary file in the target folder, ready for an atomic replace."""
    handle, name = tempfile.mkstemp(dir=folder, prefix='.md-', suffix='.tmp')
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def _snapshot(path: Path):
    try:
        return path.read_bytes() if path.exists() else None
    except OSError as exc:
        raise _write_failed(exc) from exc


def _restore(path: Path, previous) -> None:
    try:
        if previous is None:
            path.unlink(missing_ok=True)
        else:
            staged = _stage(path.parent, previous)
            os.replace(staged, path)
    except OSError as exc:
        log.error('Einrichtung: Vorlagenliste nicht zurückgesetzt (%s).', type(exc).__name__)


def _keep_copy(path: Path) -> None:
    """Keep the unreadable list beside it before writing a new one."""
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    try:
        shutil.copy2(path, path.with_name(f'{path.stem}.kopie-{stamp}{path.suffix}'))
    except OSError as exc:
        raise _write_failed(exc) from exc


def _write_failed(exc: OSError) -> SetupError:
    log.warning('Einrichtung nicht gespeichert (%s).', type(exc).__name__)
    return SetupError(WRITE_FAILED)
