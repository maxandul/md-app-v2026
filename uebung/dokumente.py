"""Synthetische Vorlagen und Formulare für den Übungsbestand.

Die Fabriken stammen aus den Tests (``tests/``); sie brauchen nur die Pakete der App
(reportlab, pandas), kein pytest. Alle Inhalte sind erfunden.
"""
from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

from tests.e2_pdf_factory import form_pdf
from tests.hr_sandbox import complete_word_package
from tests.test_word_feedback import feedback_pdf
from tests.test_word_packages import synthetic_template

__all__ = ['form_pdf', 'feedback_pdf', 'write_templates']


def write_templates(directory: Path) -> dict:
    """Eigene Word-Vorlagen der Übung (Rückblick, Ausblick, Probezeit)."""
    directory.mkdir(parents=True, exist_ok=True)
    paths = {}
    for kind, prefix in (('review', 'rb'), ('outlook', 'ab'), ('probation', 'pz')):
        target = directory / f'{kind}.docx'
        synthetic_template(target, prefix)
        with ZipFile(target) as archive:
            xml = archive.read('word/document.xml')
        complete_word_package(target, xml)
        paths[kind] = str(target)
    return paths
