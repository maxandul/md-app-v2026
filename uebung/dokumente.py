"""Synthetische Vorlagen und Formulare für den Übungsbestand.

Die Fabriken stammen aus den Tests (``tests/``); sie brauchen nur die Pakete der App
(reportlab, pandas), kein pytest. Alle Inhalte sind erfunden.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from tests.e2_pdf_factory import form_pdf
from tests.hr_sandbox import complete_word_package
from tests.test_word_feedback import feedback_pdf
from tests.test_word_packages import synthetic_template

from .dateien import write_bytes

__all__ = ['form_pdf', 'feedback_pdf', 'pdf_bytes', 'write_templates']


def write_templates(directory: Path) -> dict:
    """Eigene Word-Vorlagen der Übung (Rückblick, Ausblick, Probezeit).

    Jede Vorlage entsteht im Arbeitsspeicher und wird genau einmal geschrieben: Eine eben
    geschriebene Datei gleich wieder zu öffnen, scheitert in synchronisierten Ordnern.
    """
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for kind, prefix in (('review', 'rb'), ('outlook', 'ab'), ('probation', 'pz')):
        draft = BytesIO()
        synthetic_template(draft, prefix)
        with ZipFile(draft) as archive:
            xml = archive.read('word/document.xml')
        package = BytesIO()
        complete_word_package(package, xml)
        target = directory / f'{kind}.docx'
        write_bytes(target, package.getvalue())
        paths[kind] = str(target)
    return paths


def pdf_bytes(build) -> bytes:
    """Ein PDF der Fabriken als Bytes: ``build(path)`` schreibt es in einen lokalen Zwischenordner."""
    with TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        target = Path(temporary) / 'formular.pdf'
        build(target)
        return target.read_bytes()
