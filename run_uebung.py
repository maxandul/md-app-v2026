"""Startet die Übungs-App für den Bedientest: frischer Bestand, nur erfundene Personen, kein Outlook.

Jeder Start legt unter ``instance/uebung/`` einen neuen Ordner an (Datenbank, Ablage,
Personaldossier-Ausgang, Sicherungen, Vorlagen, Übungs-Postausgang und -Posteingang).
Die App ist nur auf diesem Gerät erreichbar (127.0.0.1, Port 5055).
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from threading import Thread


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5055)
    parser.add_argument("--ordner", default="", help="Übergeordneter Ordner für die Übungsordner (Standard: instance/uebung).")
    parser.add_argument("--open-browser", action="store_true", help="Nach dem Start den Browser öffnen.")
    parser.add_argument("--nur-aufbauen", action="store_true",
                        help="Nur den Übungsbestand aufbauen und ohne Server beenden (Startprüfung).")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    # Letzte Sperre schon vor dem ersten Import: kein Weg dieses Prozesses erreicht Outlook.
    os.environ["HR_PRACTICE"] = "1"
    print("Baue den Übungsbestand auf (erfundene Personen) ...", flush=True)
    try:
        from uebung.app import HOST, create_practice_app, new_directory
        directory = new_directory(Path(args.ordner) if args.ordner else None)
        app = create_practice_app(directory)
    except Exception as exc:  # pragma: no cover - Meldung für den Arbeitsplatz
        print(f"Die Übung konnte nicht vorbereitet werden: {type(exc).__name__}: {exc}", flush=True)
        if isinstance(exc, OSError):
            print("Ein Ordner oder eine Datei liess sich nicht schreiben. Oft hält ein Virenscanner eine frisch "
                  "geschriebene Datei kurz fest: Dann die Übung einfach nochmals starten. Liegt die App in einem "
                  "synchronisierten Ordner (OneDrive, Netzlaufwerk), die Übung mit einem lokalen Ordner starten, "
                  "zum Beispiel: MD-Uebung.bat --ordner C:\\Temp\\md-uebung", flush=True)
        return 1
    print(f"Übungsordner: {directory}", flush=True)
    if args.nur_aufbauen:
        print("Übungsbestand aufgebaut. Startprüfung beendet.", flush=True)
        return 0
    from waitress import create_server
    try:
        server = create_server(app, host=HOST, port=args.port, threads=4)
    except OSError as exc:
        print(f"Server konnte nicht auf {HOST}:{args.port} gestartet werden: {exc}", flush=True)
        return 1
    url = f"http://{HOST}:{getattr(server, 'effective_port', args.port)}/uebung"
    print(f"Übungs-App läuft auf {url}", flush=True)
    print("Dieses Fenster offen lassen. Strg+C beendet die Übung.", flush=True)
    if args.open_browser:
        from run_web import open_browser
        Thread(target=open_browser, args=(url,), daemon=True).start()
    try:
        server.run()
    except KeyboardInterrupt:
        print("\nÜbung wird beendet.", flush=True)
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
