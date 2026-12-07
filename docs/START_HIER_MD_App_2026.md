# MD-App 2026: Einstieg für die nächste Umsetzungsetappe

Stand: 7. Dezember 2026. Verbindliche Fachgrundlage:
[Arbeitsabläufe und Fachregeln](MD_App_2026_Grundlagen.md).
Die Kennzeichnungen «Bestätigt», «Bestand» und «Vorschlag» bleiben massgebend.
Frühere UX-Konzepte dokumentieren die Vorgeschichte. Bei Abweichungen gilt die
bestätigte Vorgabe der neuen Fachgrundlage.

## Arbeitsweise und Paketgrenzen

Der Nutzer beauftragt die Umsetzung in ausreichend grossen, zusammenhängenden
Paketen mit klaren Haltepunkten für einen Agentenwechsel. Pro Paket den
Arbeitsweg implementieren, passende Tests und Bedienprüfung durchführen,
Änderungen in einem eigenen Branch sichern und diese Übergabe aktualisieren.
Nicht den gesamten Umbau in einem Durchgang abarbeiten. Keine echten HR-Daten
für Entwicklung oder automatisierte Tests verwenden.

Ausgangsstand: `main` auf `397adca24b86da8c52165b496e62c12ccb25c104`.
Alle Remote-Branches wurden beim Start aufgelistet. Paket 1 liegt auf `feat/md-ruecklauf-scanprotokoll` (Commit `7341f9c`,
Draft-PR #29). Paket 2 baut darauf auf; aktueller Arbeitszweig:
`feat/md-postfach-weitergabe-probezeit` (Commit `99a70b7`). Paket 3 baut darauf auf,
Arbeitszweig: `feat/md-word-rueckblick-pdf` (Commit `8e74532`). Paket 4 baut darauf auf,
Arbeitszweig: `feat/md-ruecklauf-zuordnung` (Commit `cdd529f`). Paket 5 baut darauf auf,
Arbeitszweig: `feat/md-fallpflichten-entscheidungen` (Commit `b11bc38`). Paket 6 baut darauf auf,
Arbeitszweig: `feat/md-versandetappen`. Alle sechs Pakete sind noch nicht in `main`.

## Paket 1: Postfachaufnahme, Scanergebnis und Mailtexte

Umgesetzt sind der Einstieg über **Eingänge → Postfach**, die Aufnahme nur bei
passenden Anhangnamen, Mailtexte je Scan, aktuelle Ergebnisse je Anhang,
Wiederaufnahme einer unterbrochenen Verarbeitung sowie die Wiederholung allein
des fehlgeschlagenen Verschiebens. Der Text erzeugt keine Aufgabe oder
Friständerung. Eine bewusst zurückgeholte Originalmail bleibt im Posteingang.
Lesepositionen lassen sich im verwendeten Browser merken. Die Leseliste ist
seitenweise und frühere Scanläufe sind auffindbar.

Technische und fachliche Grenzen sowie die Abnahme stehen im
[Paketbericht](UMSETZUNG_01_POSTFACHSCAN.md).

## Paket 2: Weitergabe ans HR-Postfach und Probezeit

Umgesetzt ist genau eine protokollierte Hinweismail je Originalmail mit
Probezeitunterlagen bzw. weiteren Anhängen. Sie enthält nur die zu bearbeitenden
Originalanhänge, den Auftrag und den belegten RPA-Stand je Datei. Ein eindeutig
ausgefülltes Ja und ein Nein sind gültige Probezeitentscheide. Ein fehlender
Entscheid hält die automatische Ablage zurück, nicht den externen Auftrag.
Bei erkanntem Widerspruch zwischen Formularname und Personalnummer wird der
Probezeiteingang nach belegter Weitergabe vollständig an die Postfachbetreuung
abgegeben. Reguläre Rückblicke und andere Klärungen bleiben in der App.

Nach gesichertem Eingang und nötiger Weitergabe kann das Original verschoben
werden, während die Dokumentprüfung weiterläuft. Unterbruch, Weiterleitung,
Roboterübergabe und Verschieben haben getrennte Nachweise. Eine ungewisse
Send-Übergabe wird vor einer Wiederholung in Outlook geklärt. Auch eine manuelle
Weitergabe ist mit bestätigtem Outlook-Stand und Notiz dokumentierbar.

Details, Grenzen und Abnahme: [Paketbericht](UMSETZUNG_02_POSTFACH_WEITERGABE.md).
Die PDF-Automatik bleibt über die bestehende Konfiguration aktivierbar; dieses
Paket schaltet sie nicht ungefragt ein. Bei ausgeschalteter PDF-Automatik nennt
die Hinweismail die noch offene Dokumentprüfung.

## Paket 3: Word-Rückblick, PDF und Erinnerung

Umgesetzt sind Word-Eingänge aus Postfach und Upload, die eindeutige Zuordnung
oder begründete manuelle Klärung, der Filter «Nur Word eingegangen – PDF
ausstehend», die Anzeige je Gesprächsteil und im Abschluss sowie persönliche
Erinnerungen mit getrennten PDF- und Scan-Nachforderungen. Ein zugeordnetes PDF
beendet die PDF-Nachforderung unabhängig von Reihenfolge und Kanal.
Word erzeugt keine offiziellen Rücklaufdaten, SAP-Zeilen oder Roboterkopien.
Historische Word-Ausblicke bleiben Zielquellen.

Details und Grenzen: [Paketbericht](UMSETZUNG_03_WORD_RUECKBLICK_PDF.md).

## Paket 4: Rücklaufzuordnung und Nachweise

Umgesetzt sind die Zuordnung bei mehreren Anstellungen mit genau einem
passenden Teil, eindeutige Rückblicke ohne Auftrag, Verzicht samt Ablageweg,
begründete Entscheide bei früherer Führungskraft, der Vergleich bei
Formularwidersprüchen und die Verwendung einer ganzen PDF als gemeinsamer
Nachweis mit getrennter Unterschriftenprüfung. Ein falscher Dateiname allein
blockiert ein eindeutiges Formular nicht. Erkennbare Sammelscans verschiedener
Personen werden zum manuellen Trennen zurückgehalten.

Details, Prüfung und verbleibende Grenzen:
[Paketbericht](UMSETZUNG_04_RUECKLAUFZUORDNUNG.md).

## Paket 5: Fallpflichten und Restjahr-Ausblick entscheiden

Umgesetzt sind der begründete Wegfall und die Wiederaktivierung einzelner
Gesprächsteile, der Austrittsvorschlag beim offenen Folgejahr-Ausblick und die
Nachforderung bzw. der Wegfall des Restjahr-Ausblicks nach eingegangenem
Probezeitrückblick. Vorschau, Verlauf, SAP-Abgleich und späterer Rücklauf erhalten
den Fallentscheid. Die Nachforderung führt bis zur Einzelzustellung und zum
Rücklauf unter dem richtigen Jahr. Vor dem Probezeit-Folgeentscheid gibt es
keine neue Ausblickpflicht oder Erinnerung.

Details und bewusste Paketgrenzen:
[Paketbericht](UMSETZUNG_05_FALLPFLICHTEN.md).
Die grössere Etappe «Fallarbeit, Stammdaten und Versand» wurde in diesen
abgeschlossenen Fallentscheidungsweg und das folgende Versandpaket geteilt.

## Paket 6: Versandetappen nach Gesprächsteilen

Umgesetzt ist **Word-Versand → Versandetappe zusammenstellen**. Bereiche und
zusätzliche ganze Führungslinien werden vereinigt; HR kann Empfänger herausnehmen.
Die Vorschau zeigt die konkreten Gesprächsteile je Empfänger. Nur deren Formulare
werden erzeugt. Vorbereitete, offene und bestätigt versendete Unterlagen bleiben
reserviert und werden bei überlappender Auswahl übersprungen. Jede Etappe bleibt
als eigener Versandvorgang sichtbar und kann unabhängig fortgesetzt werden.
Die Nachrichtenvorschau kann eine konkrete Ausgabe wählen.

Details und Grenzen: [Paketbericht](UMSETZUNG_06_VERSANDETAPPEN.md).
Der Versandweg bildet einen eigenen getesteten Haltepunkt. Die gemeinsame
Probezeitanfrage und weitere Fallvorschläge sind ausdrücklich noch offen.

## Nächstes Paket: Probezeitanfrage und verbleibende Fallführung

1. Abschnitte 3, 4 und 9 der Fachgrundlage sowie Paketberichte 5 und 6 lesen.
2. Anfrage vor Probezeitende: Rückblick und gegebenenfalls Restjahr-Ausblick in
   einem HR-geprüften Vorgang und einer Mail vorbereiten. Der in Paket 5
   umgesetzte Folgeentscheid nach einem eingegangenen Rückblick bleibt separat.
3. Verbleibende Fallführung anhand der bestätigten Eintritts-, Austritts- und
   Übertrittsbeispiele prüfen. Nicht automatisch aus einem SAP-Wechsel ein
   Ereignisdatum oder eine neue Rückblickverantwortung ableiten.
4. Bekannte Grenze aus Paket 5: eine protokollierte Wegfall-Mitteilung an eine
   bereits informierte Führungskraft fehlt weiterhin. Bei Aufnahme dieses Wegs
   bestehende Dateien, bestätigte Zustellungen und Nachweise erhalten.
5. Danach wieder einen getesteten Haltepunkt schaffen und Übergabe aktualisieren.

Die Grenzen aus Paket 4 bleiben offen: unbekannte Kopfvarianten, beliebige
Bildscans, vollständige Trennung auswertungsbezogener Freitextprobleme von der
Datenübernahme sowie SAP-Normalisierung und Ersatzdaten. Vor einer Erweiterung
der Automatik neue fiktive Varianten mit den bestätigten Fachregeln prüfen.

## Danach folgende Pakete

| Paket | Vollständiger Arbeitsweg |
|---|---|
| Probezeitanfrage und verbleibende Fallführung | Probezeitunterlagen auf Anfrage gemeinsam vorbereiten; bestätigte Eintritts-, Austritts- und Übertrittsfälle prüfen. |
| Jahresabschluss und Feedbacks | Rücklaufstand je Gesprächsteil/OE, Filter, Sammelaktionen, Bündelungen, Abschluss und Nachträge. |
| SAP | Rückblick unabhängig von Ausblick/Scan exportieren, zeilenweise Ausschlussgründe, Korrekturen, Periodennormalisierung, belegte Ersatzdaten. |
| Auswertung und Gesamtbedienung | OE des Gesprächsteils, korrekte Bezugsgrössen, Wörter statt Zeichen, echte Gesprächsdaten, Test mit mehr als 1'000 Fällen. |

Die Paketgrössen dürfen anhand der tatsächlichen Abhängigkeiten angepasst
werden. Offene Funktionen nie als erledigt darstellen.

## Einstieg in Code und Tests

- Postfach: `webapp/adapters/outlook.py`, `webapp/services/mail_intake.py`,
  `mail_content.py`, `mail_scans.py`, `mail_schedule.py`.
- Oberfläche: `webapp/templates/intake/_scan.html`, `_mail.html`, `index.html`,
  `webapp/static/mail_scan.js`, `webapp/routes.py`.
- Fallentscheide: `case_decision_routes.py`, `case_requirements.py`,
  `case_decisions/*.html`; Tests in `tests/test_case_requirements.py`.
- Rücklauf: `return_automation.py`, `return_assignment.py`, `return_review.py`,
  `word_pdf_imports.py`; Regressionen in `tests/test_return_assignment.py`.
- Versandetappen: `webapp/services/dispatch_stages.py`, `dispatch_stage_routes.py`,
  `shipping/stage.html`; Tests in `tests/test_dispatch_stages.py`. Auswahl und
  Etappenkennung im Manifest; keine neue Migration.
- Additive Migrationen: `007_mail_scans.sql` bis `011_case_requirements.sql`.
- Weitergabe: `webapp/services/mail_forwards.py`, `intake/_forward.html`,
  `intake/external_probation.html`; Namensabgleich in `return_identity.py`.
- Regressionen: `tests/test_mail_scans.py`, `tests/test_outlook_read.py`,
  `tests/test_mail_forwards.py`, `tests/test_outlook_forward.py`;
  bestehende Rücklauf- und Migrationsprüfungen weiterverwenden.
- Gesamtprüfung: `python scripts/run_tests_offline.py tests -q --tb=short`.

Outlook-COM, S/MIME, echte Postfachverschiebung und der produktive RPA-Ordner
brauchen weiterhin die Abnahme am Windows-Arbeitsplatz. Der Offline-Test und die
synthetische Browserprüfung sind kein Beleg für diese Integrationen.

## Startnachricht bei Agentenwechsel

> Arbeite im Repository maxandul/md-app-v2026 auf feat/md-versandetappen.
> Lies docs/START_HIER_MD_App_2026.md und docs/UMSETZUNG_06_VERSANDETAPPEN.md
> sowie die Fachgrundlage und Paketbericht 5. Pakete 1 bis 6 bauen aufeinander auf
> und sind noch nicht in main. Prüfe Branch- und PR-Stand. Setze als nächstes
> «Probezeitanfrage und verbleibende Fallführung» bis zu einem getesteten Haltepunkt um.
