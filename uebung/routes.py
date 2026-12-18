"""Übungsseiten unter ``/uebung`` (nur im Übungsmodus registriert)."""
from __future__ import annotations

from pathlib import Path

from flask import Blueprint, abort, current_app, render_template, send_file

from webapp.db import get_db

from . import bestand
from .stand import tasks

bp = Blueprint('uebung', __name__, url_prefix='/uebung', template_folder='templates',
               static_folder='static', static_url_path='/static')

# Die Aufgaben der Testperson, wörtlich (sie nennen absichtlich keine Menüpunkte).
TASKS = (
    ('Neue Personaldaten', 'Von der SAP-Stelle hast du eine neue Liste mit den Personaldaten erhalten: die Datei '
     '{datei} im Übungsordner. Bring die App auf den neuen Stand und erledige, was die App danach von dir wissen will.'),
    ('Unterlagen versenden', 'Einige Führungskräfte brauchen noch Unterlagen. Sende alles, was bereit ist. '
     'Notiere: Wer erhält nichts, und warum?'),
    ('Posteingang', 'Im HR-Postfach sind neue Mails von Führungskräften eingegangen. Hole sie in die App und '
     'erledige, was zu erledigen ist.'),
    ('Unvollständiger Rückblick', 'Bei einem Rückblick fehlt die Gesamtbeurteilung. Sorge dafür, dass die '
     'Führungskraft ihn vollständig nachreicht.'),
    ('Frist abgelaufen', 'Die Frist für die Rückblicke ist abgelaufen. Erinnere alle Führungskräfte, bei denen noch '
     'etwas fehlt.'),
    ('Auskunft am Telefon', 'Mira Steiner ruft an: «Ist mein Rückblick bei HR angekommen? Und wer führt meinen '
     'Ausblick?» Notiere deine Antwort.'),
    ('Neue Führungskraft', 'Jonas Weber hat das Team gewechselt. Den Ausblick führt neu Nora Frei statt Luca Winter. '
     'Stelle das um und sorge dafür, dass Nora Frei die Unterlagen erhält.'),
    ('Daten für SAP', 'Erstelle die Datei mit den Beurteilungen für SAP. Notiere: Wie viele Rückblicke sind drin, '
     'wie viele noch nicht, und weshalb?'),
)
NOTES = {1: True, 2: True, 6: True, 8: True}


def _directory() -> Path:
    return Path(current_app.config['PRACTICE_DIRECTORY'])


def _outlook():
    return current_app.config['OUTLOOK_STAND_IN']


def _sap_file() -> Path:
    return _directory() / bestand.NEW_SAP_FILE


@bp.get('')
def index():
    return render_template('uebung/index.html', directory=_directory(), sap_file=_sap_file(),
                           facts=current_app.config.get('PRACTICE_FACTS', {}))


@bp.get('/aufgaben')
def assignments():
    items = [(number, title, text) for number, (title, text) in enumerate(TASKS, 1)]
    return render_template('uebung/aufgaben.html', items=items, notes=NOTES, sap_name=bestand.NEW_SAP_FILE)


@bp.get('/beobachtungsbogen')
def observation():
    return render_template('uebung/beobachtungsbogen.html', titles=[title for title, _ in TASKS])


@bp.get('/postausgang')
def outbox():
    records = [record for record in _outlook().sent() if record['phase'] == 'uebung']
    earlier = [record for record in _outlook().sent() if record['phase'] != 'uebung']
    return render_template('uebung/postausgang.html', records=list(reversed(records)), earlier=earlier)


@bp.get('/stand')
def progress():
    facts = current_app.config['PRACTICE_FACTS']
    items = tasks(get_db(), _outlook(), facts, current_app.config['WORD_TEMPLATE_PATHS'])
    return render_template('uebung/stand.html', items=items, reached=sum(item.reached for item in items))


@bp.get('/datei')
def sap_file():
    path = _sap_file()
    if not path.is_file():
        abort(404)
    return send_file(path, as_attachment=True, download_name=bestand.NEW_SAP_FILE)
