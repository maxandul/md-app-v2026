# MD-App v2026

Lokale HR-Anwendung für Mitarbeitenden-Dialoge mit Word-Vorlagen und PDF-Rücklauf.
Die App hat eine einzige Oberfläche, ohne Umschalter oder zusätzliche Starter.

Aktueller Stand, Zielbild und Plan: [Stand und Plan](docs/STAND_UND_PLAN.md).
Das ist der einzige Einstieg für die Weiterarbeit. Kurzer Überblick: [STATUS.md](STATUS.md).

## Start unter Windows

1. Das ZIP von `main` vollständig entpacken.
2. Einmalig **INSTALL_MD.bat** ausführen. Voraussetzung: Python 3.11 oder neuer.
3. **MD-Web.bat** starten und <http://127.0.0.1:5050/arbeit> öffnen.
4. Beim ersten Start ein Administrationskonto anlegen und die Einrichtung abschliessen.

**Node.js und npm sind für Installation und Betrieb nicht erforderlich.** Die
fertigen CSS- und JavaScript-Dateien liegen unter [`webapp/static`](webapp/static)
im Repository und sind im ZIP bereits enthalten. Es gibt keinen zusätzlichen
Build-Schritt und keinen Download von Oberflächen-Dateien beim Start.

[START_HIER.txt](START_HIER.txt) enthält die kurze Anleitung;
[Einrichtung und Betrieb](docs/START_NEUE_HR_VERSION.md) erklärt Installation,
Einrichtung, SAP-Import, Sicherung und Updates. Das Konsolenfenster muss während
der Arbeit geöffnet bleiben. Zum Beenden Strg+C drücken.

Beide Windows-Dateien verwenden eine vorhandene `.venv`, andernfalls das
installierte Python. `python run_web.py` startet dieselbe neue Oberfläche.
Die PDF-Automatik bleibt standardmässig aus; HR bestätigt die ausgelesenen Daten.

**Übung für den Bedientest:** `MD-Uebung.bat` (unter Linux `python run_uebung.py`)
baut bei jedem Start unter `instance/uebung/<Zeitstempel>/` einen frischen Bestand mit
erfundenen Personen auf und öffnet <http://127.0.0.1:5055/uebung>. Outlook bleibt dabei
gesperrt (`HR_PRACTICE`); Mails landen nur im Übungs-Postausgang. Code: Paket `uebung/`.
Ablauf und Auswertung: [docs/BEDIENTEST.md](docs/BEDIENTEST.md).

## Arbeitsablauf

- Menü: **Heute**, **Durchlauf**, **Eingänge**, **Personen**, **Auswertung und Export**; die Suche in der Kopfzeile findet Personen nach Name oder Personalnummer.
- SAP-Export unter **Durchlauf → Stammdaten** hochladen; Eindeutiges wird übernommen.
- Im SAP-Abgleich lassen sich alle passenden Einträge eines Exports über sämtliche Seiten auswählen. Die gemeinsame Prüfung erlaubt danach einzelne Ausschlüsse oder «Alles abwählen»; bereits übernommene Einträge und Konflikte bleiben ausgenommen.
- Durchläufe und unterjährige Dialoge planen; Verantwortung, Zeitraum und OE je Rückblick oder Ausblick festlegen.
- Vorjahresziele direkt prüfen und versionieren; passende Rückblicke erzeugen und den Versand nachhalten.
- Personalisierte Word-Dateien als Pakete bereitstellen; Outlook-Entwurf und tatsächlichen Versand getrennt dokumentieren.
- Eingehende PDFs am Original prüfen, zuordnen und übernehmen. Beim regulären Rückblick sind Zeitraum (innerhalb Jahr und Anstellung) und Gesamtbeurteilung Pflichtinhalte; leere Zusatzfelder und kurze oder leere Prüfnotizen sind zulässig. Ein fehlendes Gesprächsdatum wird mit dem Tagesdatum ergänzt. Ein Rückblick mit D/E trägt den Vermerk «Scan erforderlich», bis der unterschriebene Scan vorliegt.
- Feedback je Führungskraft und Jahr sammeln; Ablage im Personaldossier und SAP-Export getrennt nachhalten.
- Offene Aufgaben über alle Jahre unter **Heute** und **Personen** bearbeiten.

Die bisherige HTML-Arbeitsmappe mit START-/Update-Dateien, Demo und Generator ist
entfernt. Erhalten bleiben benötigte Word-/PDF-Importformate, Vorjahresziele,
Originale, Datenmigrationen und Prüfnachweise. Fachregeln und bisherige
Implementierungsnachweise stehen in der [Dokumentation](docs/README.md).

## Lokaler Betrieb

Die Anwendung bindet an `127.0.0.1:5050` und verlangt ein persönliches Konto.
Netzwerkbetrieb auf mehreren HR-Geräten braucht eine passende Authentisierung,
TLS und geklärte Betriebsverantwortung. Keine Personaldaten ungeschützt freigeben.

Lokale Daten und Einstellungen liegen unter `instance`. Absender, Postfach,
Personaldossier-Ausgang und Word-Vorlagen richtet das Administrationskonto unter
**Einrichtung** ein; die App speichert sie dort (`organisation.json`,
`word_config.json`, Ordner `vorlagen`). Diese Dateien gehören nicht ins öffentliche
Repository. Backups enthalten Personaldaten und sind entsprechend zu schützen.

Word, klassisches Outlook/S-MIME und die externe Dossier-/SAP-Verarbeitung beim
ersten echten Vorgang auf dem vorgesehenen Gerät kontrollieren. Lokal
bereitgestellt bedeutet noch nicht extern verarbeitet.

## Entwicklung und Prüfungen

Die folgenden Befehle sind für die Entwicklung, nicht für die Installation der
App. Die JavaScript-Tests mit Node laufen auch automatisch auf GitHub; auf dem
Arbeitsplatz muss Node dafür nicht installiert werden.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/run_tests_offline.py tests -q --tb=short
node --test tests/test_action_position.cjs tests/test_dispatch_download.cjs tests/test_goal_import.cjs tests/test_bulk_selection.cjs
```

Für lokale Entwicklung: `.\.venv\Scripts\python.exe run_web.py --dev`.
Die Tests verwenden synthetische Daten; historische Datenbank-Fixtures prüfen
Migration und unterstützte Altformate. `tests/test_end_to_end_walkthrough.py`
spielt den Hauptweg einer frischen Installation über die echten Seiten durch. Die neue App benötigt keinen Umschalter.
Der CI-Lauf prüft `main`, `feat/hr-*` und `feat/md-*` sowie PRs gegen diese Branches
ohne Netzwerkzugriff im Testprozess; ein manueller Start ist ebenfalls möglich.

Die sechs anonymisierten Originaldateien der E2-Prüfung werden nicht mitgeliefert:
`python scripts/validate_e2_samples.py --input-dir "C:\Pfad\zu\Testdateien"`.
