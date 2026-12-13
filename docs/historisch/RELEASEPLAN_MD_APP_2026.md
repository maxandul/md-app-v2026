# Restabnahme und Releaseplanung MD-App 2026

Stand: 8. Dezember 2026. **Technische Regression erfolgreich; Produktivfreigabe offen.**
Dieser Haltepunkt bereitet eine überprüfbare Einführung vor. Die visuelle und die
externe Abnahme bleiben ausdrücklich offen. Die Importlücken I1/I2 sind in
[Paket 11](UMSETZUNG_11_IMPORTLUECKEN_RELEASE.md) geschlossen. Der Nutzer hat den
kumulierten Merge nach erfolgreichen Tests ausdrücklich beauftragt, damit er
danach mit seinem vorhandenen Durchlauf in der App testen kann. Dieser Auftrag
ersetzt keine dokumentierte Arbeitsplatzabnahme. Massgebend sind die [Fachgrundlage](../MD_App_2026_Grundlagen.md)
und die folgenden belegten Grenzen.

## Geprüfter Umfang und Integration

Vor der beauftragten Integration steht `main` auf
`397adca24b86da8c52165b496e62c12ccb25c104`. Die Pakete bauen linear aufeinander auf.
Paket 10 liegt auf `23474fe4c4eee8454d2de9b3003272d4a0994277`, Restabnahme und
Releaseplanung auf `8e9cda8` (PR #39). Paket 11 baut darauf auf:
`feat/md-importluecken-release`. Sein kumulierter PR gegen main ist der
Integrationsnachweis; den tatsächlichen Merge-Commit vor dem Update prüfen.

| Paket | Branch | Entwurfs-PR | Basis |
|---|---|---|---|
| 1 Postfachscan | `feat/md-ruecklauf-scanprotokoll` | #29 | main |
| 2 Weitergabe | `feat/md-postfach-weitergabe-probezeit` | #30 | Paket 1 |
| 3 Word/PDF | `feat/md-word-rueckblick-pdf` | #38 | Paket 2 |
| 4 Zuordnung | `feat/md-ruecklauf-zuordnung` | #31 | Paket 3 |
| 5 Fallpflichten | `feat/md-fallpflichten-entscheidungen` | #32 | Paket 4 |
| 6 Versandetappen | `feat/md-versandetappen` | #33 | Paket 5 |
| 7 Probezeitanfrage | `feat/md-probezeitanfrage` | #34 | Paket 6 |
| 8 Abschluss/Feedback | `feat/md-jahresabschluss-feedback` | #35 | Paket 7 |
| 9 SAP | `feat/md-sap-export` | #36 | Paket 8 |
| 10 Auswertung | `feat/md-auswertung-gesamtbedienung` | #37 | Paket 9 |

Für Paket 3 fehlte beim Start ein PR. #38 ergänzt die Kette mit dem unveränderten
bereits vorhandenen Commit `8e74532`. Die höhere PR-Nummer ändert die fachliche
Reihenfolge nicht. Kein PR wurde in dieser Etappe zusammengeführt.

**Beauftragte Integration zur App-Abnahme:** Einen kumulierten PR vom
abschliessend geprüften Release-Branch nach `main` erstellen und mit Merge-Commit
integrieren. So ist kein manuelles Neuaufbauen der zehn Pakete erforderlich.
Die Paket-PRs dienen bis dahin als einzelne Prüfnachweise. Vor einer späteren
Bereinigung ihren tatsächlichen Integrationsstand prüfen. Alternativ ist eine
Integration in Paketreihenfolge möglich; dabei die Basis der Folge-PRs jeweils
prüfen. Keine blinde Reihenfolge nach PR-Nummern und keine isolierte Integration
von Paket 10. Der Merge ist ausdrücklich freigegeben; ein Release-Tag und eine
als abgeschlossen bezeichnete Produktiveinführung sind damit nicht beauftragt.

## Technische Nachweise dieser Etappe

| Prüfung | Ergebnis und Aussagegrenze |
|---|---|
| Gesamte Offline-Regression auf Paket 10 | 670 Tests und 101 Unterprüfungen erfolgreich; synthetische Daten, kein Netzwerk/Outlook im Testprozess |
| Neue Wiederherstellungsprüfung | 1 Test und 81 Tabellen-Unterprüfungen erfolgreich; alle Tabellen und gespeicherten Dateien nach Wiederherstellung und erneutem Migrationslauf unverändert |
| JavaScript | Alle 11 Prüfungen erfolgreich |
| Python und Abhängigkeiten | Kompilierung erfolgreich; `pip check` ohne Konflikte |
| Syntax/Änderungen | `git diff --check` erfolgreich |
| Upgrade vom tatsächlichen main-Schema | Synthetische Übungs-App unter `397adca` angelegt, danach mit Paket 10 geöffnet: 6 → 14 Migrationen; bestehende Daten und Originale erhalten; Details unten |
| Visuelle Desktopabnahme | Offen: lokale Chromium-Binärdatei fehlt; verfügbarer Browser erreicht die lokale Test-App nicht (`ERR_CONNECTION_REFUSED`) |
| Windows, Outlook, S/MIME, SAP, RPA | Offen; Testadapter und Linux-Prüfungen belegen diese Systeme nicht |

Die neue Prüfung `tests/test_release_recovery.py` legt Scanbeleg mit Mailtext,
Fallentscheid, Feedbackfreigabe samt bestätigter lokaler Bereitstellung und einen
SAP-Batch an. Die fiktive Roboterdatei wird vor der Sicherung als bereits abgeholt
entfernt. Anschliessend werden Daten und Original verändert, die Sicherung an
denselben Pfaden zurückgespielt und die Migration erneut ausgeführt. Alle
81 Datentabellen sowie die gespeicherten Dateien stimmen mit dem Sicherungsstand
überein. Wiederaufnahme erzeugt keine zweite Feedbackdatei; SAP bleibt exportiert.
Das ist kein Nachweis für einen produktiven Roboter und keinen SAP-Import.

Die zusätzliche Upgradeprobe verwendet einen getrennten Checkout des echten
main-Commits und dessen `tests.hr_sandbox.create_review_app` mit erfundenen Personen.
Vor dem Upgrade wurden Tabellen und Dateihashes erfasst und eine Systemsicherung
erstellt. Nach dem Öffnen mit dem neuen Code bleiben die bisherigen 68
Datentabellen in ihren alten Spalten erhalten; der Migrationsnachweis wächst von
6 auf 14 Einträge. Alle 12 gespeicherten Originaldateien bleiben unverändert;
Integrität und Fremdschlüssel sind gültig, ein zweiter Migrationslauf ist stabil.
Die anschliessende Rücksicherung stellt alle 69 bisherigen Tabellen einschliesslich
der sechs Migrationsnachweise und alle 12 Dateien wieder her. Diese Probe ersetzt
die Sicherung und Wiederherstellungsprobe des tatsächlichen Arbeitsplatzbestands nicht.

### GitHub-Prüfungen

Die bisherige Workflow-Auslösung umfasst nur `main` und `feat/hr-*`. Für den
Paket-10-Commit gibt es beim Abgleich keinen Push-Workflow-Lauf. Diese Etappe
ergänzt `feat/md-*`, PRs gegen die Arbeitsbranches bzw. `main` sowie den manuellen
Start. Der neue Push muss den Workflow erstmals auslösen. Ein grüner lokaler
Lauf ersetzt keinen erfolgreichen GitHub-Lauf; dessen Ergebnis gesondert prüfen.
Die Windows-Startprüfung in CI belegt weiterhin keine Outlook-/S/MIME-Verarbeitung.

## Offene Abnahme und Eingangsgrenzen

Die Prioritäten sind Vorschläge für den Releaseentscheid, keine bereits erteilte
Abnahme. **R1** hält die vollständige Fachfreigabe zurück. **R2** kann nach einem
ausdrücklichen Entscheid mit benanntem manuellen Weg später folgen.

| ID | Priorität | Konkrete Lücke | Nächster Nachweis bzw. Entscheid |
|---|---|---|---|
| A1 | R1 | Visuelle Bedienung des kumulierten Stands ungeprüft | Desktopwege und Wiederaufnahme nach [Arbeitsplatzplan](ABNAHME_ARBEITSPLATZ_MD_APP_2026.md) durchführen |
| A2 | R1 | Reale Zustellung, Verschiebung, Verschlüsselung und Abholung ungeprüft | Outlook-/S/MIME-/SAP-/RPA-Nachweise je Vorgang erfassen |
| A3 | R1 | Produktiver Altbestand noch nicht migriert/wiederhergestellt | Geschützte Kopie des tatsächlichen Bestands mit isolierten Zielpfaden prüfen, Sicherung und Rückfall belegen |
| I1 | erledigt in Paket 11 | Unsichere Zusatztexte von fachlichen Sperrgründen getrennt | Echte synthetische PDFs: Rücklauf, SAP und Ablage laufen; betroffene Text-/Kompetenzgrundlagen bleiben unbekannt statt 0 |
| I2 | erledigt in Paket 11 | Periodenfehler bei eindeutigem Jahr und Anstellungsbezug verarbeitet | Echte synthetische PDFs: unlesbarer Beginn, Teilperiode, Jahresgrenzen und vertauschte Daten; Originalangaben bis in SAP-Nachweis erhalten |
| I3 | R2 | Unbekannte Kopf-/Layoutvarianten und Namensgleichheit | Beispiel ohne PN bzw. mit geänderter Kopfzeile; manuell am Original zuordnen. Automatik nicht als allgemein freigegeben bezeichnen |
| I4 | R2 | Reine Bildscans und Sammelscans ohne lesbare Kopfzeilen | Bild-PDF und zwei Personen in einer Datei prüfen; vollständige Sichtprüfung und manuelles Trennen. Keine zuverlässige OCR-Automatik zugesagt |
| I5 | R2 | Nur letzte Unterschriftenseite ist kein vollständiger Nachweis | Vollständigen Scan nachfordern; SAP bleibt vom Scan unabhängig |
| F1 | R2 | Wegfall-Mitteilung nach bereits versendeter Pflicht nicht eigenständig protokolliert | Bestehenden HR-Kontakt verwenden; ausdrücklicher Entscheid, ob eigener App-Auftrag benötigt wird |

I1/I2 sind durch Implementierung und Regression in Paket 11 erledigt. Unbekannte
Jahre, Identitätswidersprüche, fehlende Beurteilungen und konkurrierende Fassungen
bleiben bewusst zur Klärung offen. Bildscans und unbekannte Layouts werden dadurch
nicht als generell automatisch auswertbar freigegeben.

## Ablauf bis zur Einführung

1. Den zu prüfenden Commit festhalten und offene R1-Punkte beheben oder einen
   ausdrücklich begrenzten Einsatz mit manuellen Wegen entscheiden. Keine
   stillschweigende Akzeptanz der Abweichungen aus einer Push-Freigabe ableiten.
2. Visuelle und externe Abnahme mit dem [Arbeitsplatzplan](ABNAHME_ARBEITSPLATZ_MD_APP_2026.md)
   durchführen. Befunde mit Commit, Prüfer/in, Datum und Nachweis festhalten.
   Bei Codekorrekturen betroffene Prüfungen wiederholen; bei geändertem
   Gesamtkandidaten die vollständige Regression und CI erneut ausführen.
3. Geschützte Bestandskopie mit isolierten Pfaden prüfen. Kein kopierter
   produktiver RPA-Pfad und kein aktiver Scan in der Abnahmeumgebung.
4. Den ausdrücklich beauftragten kumulierten PR gegen den dann aktuellen
   main-Stand prüfen und nach erfolgreicher Regression und CI integrieren.
   Bei Änderungen an main Abgleich und erforderliche Regression wiederholen.
   Die Arbeitsplatzabnahme erfolgt anschliessend durch den Nutzer in der App.
5. Freigegebenen Commit/Tag und Paketdatei festhalten, Einführungstermin und
   zuständige Person für den ersten Durchlauf bestimmen. Erst dann installieren.

### Einführung und Rückfall am Arbeitsplatz

Postfachautomatik pausieren, offene Outlook-/Feedbackübergaben klären und den
Stand externer Verarbeitung festhalten. App beenden; Systemsicherung plus lokale
Konfiguration, Secret, eigene Word-Vorlagen und bisherigen Code sichern. Nur den
freigegebenen Programmstand einspielen, bestehende `instance`-Dateien behalten.
Die acht neuen Migrationen 007–014 werden beim Start zusätzlich angewendet.
14 Migrationsnachweise, Startseite, Originalzugriff und Fall-/Exportnachweise
prüfen. Automatik erst nach erfolgreicher Erstprüfung wieder aktivieren.

Bei falscher Zuordnung, Datenverlust oder ungeklärter externer Doppelverarbeitung
den betroffenen Weg stoppen und den Befund sichern. Ein Rückfall stellt **Code und
passenden Datenstand gemeinsam** wieder her. Die Datenbank enthält absolute
Dateipfade; dieselben Pfade verwenden bzw. eine gesondert geprüfte Pfadumstellung
vornehmen. Nicht nur alten Code auf die bereits migrierte Datenbank setzen.

Vor jeder Rücksicherung den überwachten Roboterordner pausieren. Eine Sicherung
kann Dateien enthalten, die nach dem Sicherungszeitpunkt bereits abgeholt wurden.
Diese Dateien nicht ungeprüft erneut veröffentlichen. Ebenso können Mails bereits
zugestellt/verschoben und SAP-Zeilen bereits übernommen sein. Tatsächlichen
Outlook-/SAP-/RPA-Stand abgleichen und Zustände dokumentieren, bevor App oder
Automatik wieder arbeiten. Ein Backup macht externe Verarbeitung nicht rückgängig.

## Nächster Haltepunkt

**App aktualisieren und Arbeitsplatzabnahme.** I1/I2 sind geschlossen. Vor dem
Update App stoppen und bestehenden Code, Datenbank, Konfiguration sowie eigene
Dateien sichern. Bestehenden Datenbestand weiterverwenden, nicht neu anlegen.
Die automatische Anpassung ergänzt die Migrationen 007–014; Paket 11 fügt keine
weitere Migration hinzu. Danach Durchlauf, Originale und offene Vorgänge prüfen.
