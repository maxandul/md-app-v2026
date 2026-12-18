"""Die Übungs-App: frischer Bestand in einem neuen Ordner, Outlook nur als Stellvertreter.

Keine produktive Einstellung wird gelesen: weder ``instance/organisation.json`` noch
``word_config.json``, die echte Datenbank, echte Vorlagen oder die Umgebungsvariablen
der Produktion. Jeder Start legt einen neuen Ordner an; ein bestehender wird nie geöffnet.
"""
from __future__ import annotations

from datetime import date, datetime
import json
from pathlib import Path
import secrets
from unittest.mock import patch

from flask import abort, request

from webapp import create_app
from webapp.organisation import DEFAULTS

from . import bestand
from .dateien import write_text
from .outlook import PracticeOutlook

HOST = '127.0.0.1'
PORT = 5055
LOCAL_ADDRESSES = ('127.0.0.1', '::1')
STATE_FILE = 'uebung.json'
SESSION_COOKIE = 'md_uebung_session'


def practice_root() -> Path:
    return Path(__file__).resolve().parents[1] / 'instance' / 'uebung'


def new_directory(root: Path | None = None, now: datetime | None = None) -> Path:
    """Ein neuer, noch nicht vorhandener Ordner je Start (Zeitstempel)."""
    root = Path(root or practice_root())
    stamp = (now or datetime.now()).strftime('%Y-%m-%d_%H%M%S')
    candidate = root / stamp
    number = 1
    while candidate.exists():
        number += 1
        candidate = root / f'{stamp}_{number}'
    return candidate


def settings(directory: Path, templates: dict, stand_in: PracticeOutlook) -> dict:
    values = dict(DEFAULTS)
    values.update({
        'HR_PRACTICE': True,
        'OUTLOOK_STAND_IN': stand_in,
        'PRACTICE_DIRECTORY': str(directory),
        'SECRET_KEY': secrets.token_hex(32),
        'AUTH_DISABLED': True,
        'HR_GOAL_WORKFLOW': True,
        'HR_RETURN_AUTOMATION': True,
        'SESSION_COOKIE_SECURE': False,
        # Cookies gelten je Rechnername, nicht je Port: ein eigener Name lässt die Sitzung der echten App in Ruhe.
        'SESSION_COOKIE_NAME': SESSION_COOKIE,
        'ANALYTICS_MIN_GROUP_SIZE': 5,
        'DATABASE': str(directory / 'uebung.sqlite3'),
        'STORAGE_ROOT': str(directory / 'ablage'),
        'BACKUP_ROOT': str(directory / 'sicherungen'),
        'DOSSIER_HANDOFF_ROOT': str(directory / 'personaldossier-ausgang'),
        'WORD_TEMPLATE_PATHS': templates,
        'HR_MAILBOX_EMAIL': bestand.HR_MAILBOX,
        'OUTLOOK_MAILBOX_NAME': 'HR-Übungspostfach',
        'OUTLOOK_TARGET_FOLDER': 'Mitarbeitenden-Dialog',
    })
    return values


def _isolate(app, directory: Path) -> None:
    """Was die Einrichtung schreiben könnte, zeigt in den Übungsordner, nie auf die Produktion."""
    app.config.update({
        '_ORG_CONFIG_PATH': str(directory / 'organisation.json'),
        '_ORG_CONFIG_LOADED': False,
        '_ORG_CONFIG_NOTICE': '',
        '_ORG_ENV_OVERRIDES': [],
        'WORD_CONFIG_PATH': str(directory / 'word_config.json'),
        'WORD_CONFIG_LOADED': False,
        'WORD_CONFIG_ERROR': '',
        'WORD_CONFIG_ENV_OVERRIDE': False,
    })


def create_practice_app(directory: Path, *, today: date | None = None, testing: bool = False):
    """Ordner anlegen (er darf nicht bestehen), Bestand aufbauen und die Übungs-App liefern."""
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=False)
    today = today or date.today()
    from .dokumente import write_templates
    templates = write_templates(directory / 'vorlagen')
    stand_in = PracticeOutlook(directory)
    config = settings(directory, templates, stand_in)
    if testing:
        config['TESTING'] = True
    # Die Organisationsdatei der Produktion wird nie gelesen.
    with patch('webapp.organisation.load_organisation', return_value=dict(DEFAULTS)):
        app = create_app(config, instance_path=str(directory))
    _isolate(app, directory)

    @app.before_request
    def only_this_device():
        if request.remote_addr not in LOCAL_ADDRESSES:
            abort(403, 'Die Übung ist nur auf diesem Gerät erreichbar.')

    from .routes import bp
    app.register_blueprint(bp)
    facts = bestand.build(app, stand_in, directory, today)
    facts.update(today=today.isoformat(), created=datetime.now().astimezone().isoformat(timespec='seconds'))
    write_text(directory / STATE_FILE, json.dumps(facts, ensure_ascii=False, indent=2))
    app.config['PRACTICE_FACTS'] = facts
    return app
