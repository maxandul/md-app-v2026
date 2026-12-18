"""Dateien des Übungsordners schreiben, auch wenn der Ordner synchronisiert oder überwacht wird.

Liegt die App in einem synchronisierten Ordner (OneDrive, Netzlaufwerk) oder prüft ein
Virenscanner jede neue Datei, ist eine eben geschriebene Datei unter Windows kurz gesperrt;
der nächste Zugriff scheitert dann mit ``OSError`` (oft «Invalid argument»). Darum schreibt
die Übung jede Datei genau einmal und versucht es bei einem solchen Fehler kurz danach erneut.
"""
from __future__ import annotations

from pathlib import Path
import time

ATTEMPTS = 6
PAUSE = 0.5


def patiently(action):
    """``action()`` ausführen; bei ``OSError`` nach einer kurzen Pause erneut, zuletzt mit dem Fehler."""
    attempts, pause = ATTEMPTS, PAUSE
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except FileNotFoundError:
            raise
        except OSError:
            if attempt == attempts:
                raise
            time.sleep(pause)


def write_bytes(path: Path, content: bytes) -> None:
    patiently(lambda: Path(path).write_bytes(content))


def write_text(path: Path, text: str) -> None:
    write_bytes(path, text.encode('utf-8'))


def read_bytes(path: Path) -> bytes:
    return patiently(lambda: Path(path).read_bytes())


def read_text(path: Path) -> str:
    return read_bytes(path).decode('utf-8')
