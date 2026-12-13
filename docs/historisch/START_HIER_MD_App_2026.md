# MD-App 2026: Einstieg für die nächste Umsetzungsetappe

Stand: 8. Dezember 2026. Verbindliche Fachgrundlage:
[Arbeitsabläufe und Fachregeln](../MD_App_2026_Grundlagen.md).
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
Arbeitszweig: `feat/md-versandetappen` (veröffentlicht als `bc28e1c`, Draft-PR #33).
Der Dateibaum entspricht exakt dem lokal freigegebenen Commit `6c16e96`. Paket 7
baut darauf auf, Arbeitszweig: `feat/md-probezeitanfrage` (Commit `4659105`,
Draft-PR #34). Paket 8 baut darauf auf, Arbeitszweig:
`feat/md-jahresabschluss-feedback` (Commit `511f989`, Draft-PR #35). Paket 9
baut darauf auf, Arbeitszweig: `feat/md-sap-export` (veröffentlicht als `33c6208`,
Draft-PR #36; Dateibaum identisch mit lokalem Commit `97c2d9d`). Paket 10 baut
darauf auf, Arbeitszweig `feat/md-auswertung-gesamtbedienung`. Alle zehn Pakete
sind die Basis der kumulierten Integration. Restabnahme und Releaseplanung bauen auf
Paket 10 auf: `feat/md-restabnahme-releaseplanung`. Der fehlende Entwurfs-PR
für Paket 3 wurde als #38 ergänzt; die fachliche Reihenfolge bleibt 1 bis 10.
Paket 11 schliesst I1/I2 auf `feat/md-importluecken-release`. Der Nutzer hat danach
den kumulierten Merge nach main ausdrücklich beauftragt, um mit seinem bestehenden
Durchlauf direkt in der App zu testen. Dafür keine erneute Mergefreigabe verlangen.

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

## Paket 7: Probezeitanfrage und Fallführung

Umgesetzt ist **Probezeitunterlagen auf Anfrage vorbereiten** aus der Fallarbeit.
HR dokumentiert die Anfrage, prüft Zeitraum, Fristen und Empfänger und entscheidet
über den Restjahr-Ausblick. Ein bestätigter Vorgang erzeugt bzw. verwendet die
passenden Aufträge und genau ein gemeinsames Versandpaket. Jahresaufträge bleiben
erhalten. Unterbruch, Wiederholung und verworfene Zustellung haben eigene Wege;
der tatsächliche Outlook-Versand bleibt separat zu bestätigen.

Der Entscheid «Für diese Anfrage nicht verlangen» bleibt nach Eingang des
Probezeitrückblicks erhalten. Eine spätere ausdrückliche Nachforderung nach
Paket 5 bleibt möglich. Bestehende oder ungeklärte Unterlagen werden zuerst zur
Weiterarbeit angeboten. Die Fallansicht verknüpft bekannte Eintritts-, Austritts-
und Probezeitdaten mit den vorhandenen Änderungswegen und nennt für Übertritte
die nötige ausdrückliche Entscheidung. Ein SAP-Stichtag wird kein Ereignisdatum.

Details, Abnahmen und verbleibende Grenzen:
[Paketbericht](UMSETZUNG_07_PROBEZEITANFRAGE.md).

## Paket 8: Jahresabschluss und Feedbacks

Umgesetzt ist **Start → Jahresabschluss und Feedbacks** mit einem Fallstand nach
Formular-OE, Fallfilter «Fälle mit Verzicht», sichtbaren weiteren Gesprächsteilen
und Einzel- bzw. seitenübergreifender Erinnerungsvorschau. Ein Verzicht im
Rückblick verdeckt keinen offenen Ausblick. Explizit ausgewählte Erinnerungen
sind auch vor der Frist möglich; unzugeordnete Feedbacks halten andere Fälle
nicht zurück. Die eigentliche Zustellung und Versandbestätigung bleiben getrennt.

Für Feedback gibt es die Übersicht je Führungskraft und Durchlauf, eine
Vorschau für vollständige Sammlungen, die Einzelaktion für unvollständige
Sammlungen und den eigenen Abschluss der gesamten Feedbacksammlung. Spätere
zugeordnete Feedbacks werden einzeln bereitgestellt, auch bei Führungskräften
ohne frühere Eingänge. Jede Originaldatei wird einmal zugeordnet und jede
Übergabe hat einen eigenen, wiederaufnehmbaren Nachweis. Nach unklarem Ausgang
wird vor einem erneuten Kopieren der tatsächliche Roboterstand geklärt.
Kampagnenabschluss und Abschluss der Feedbacksammlung sind getrennte Entscheide.

Details und Grenzen: [Paketbericht](UMSETZUNG_08_JAHRESABSCHLUSS_FEEDBACK.md).

## Paket 9: SAP-Export

Umgesetzt ist die SAP-Bereitschaft je massgebendem Rückblick, unabhängig von
Ausblick, Scan und Roboterablage. Klärfälle haben zeilenweise Gründe und halten
andere bereite Zeilen nicht zurück. Gültige Teilzeiträume bleiben erhalten;
Normalisierung und eingesetzte Gesprächsdaten werden mit Originalwerten und
Herkunft in Vorschau und Exportnachweis gespeichert. Korrekturen zeigen die
frühere Beurteilung und verlangen die ausdrückliche erneute Freigabe.
Gleiche SAP-Fassungen werden nicht nochmals exportiert. Migration 014 erhält
bestehende Batches und Zeilen; Download und bestätigte Wiederholung verwenden
den gespeicherten, hashgeprüften Batch. Arbeitsliste und Abschluss verwenden
dieselbe SAP-Prüfung. Eine Excel-Datei belegt weiterhin keinen SAP-Import.

Details und Grenzen: [Paketbericht](UMSETZUNG_09_SAP_EXPORT.md).

## Paket 10: Auswertung und Gesamtbedienung

Umgesetzt sind die durchgängige Auswahl nach Formular-OE des Gesprächsteils,
belegte gegenüber eingesetzten Gesprächsdaten, Kennzahlen mit gültiger
Bezugsmenge und fehlenden Angaben sowie Wortanzahlen aus tatsächlichen Texten.
Die Auswertung trennt Rücklauf, Verzicht, A–E, Kompetenzhäufigkeiten, Mengen
pro Person, Gesprächswunsch und Paare am selben Tag. Bekannte leere Angaben
bleiben 0; unbekannte Grundlagen werden nicht ersetzt. Mehrfachanstellungen
werden für Personenauswertungen zusammengefasst. Die Mindestgruppengrösse
bezieht sich auf Personen statt auf eine künstlich vergrösserte Zahl von Texten.

Operative HR-Klärungen und Kontaktaufnahme haben einen eigenen, gefilterten
Arbeitsbereich. Formularübersicht und Kontaktliste sind auf 25 Zeilen je Seite
begrenzt; Exporte enthalten die ganze Auswahl. Der Grössencheck umfasst 1'105
fiktive Fälle mit 2'210 Formularen bis zu Auswertung, Kontaktliste, Personen-/
Teilliste, Jahresabschluss, SAP-Vorschau, Eingängen und Start. Neue bestätigte
Word-PDF-Importe speichern Wortzahlen ohne zusätzliche Migration.

Details und Grenzen: [Paketbericht](UMSETZUNG_10_AUSWERTUNG_GESAMTBEDIENUNG.md).

## Restabnahme und Releaseplanung: vorbereiteter Stand

Der [Releaseplan](RELEASEPLAN_MD_APP_2026.md) enthält den geprüften Branch-/PR-Stand,
die Integrationsreihenfolge, priorisierte Eingangsgrenzen und Einführung/Rückfall.
Der [Arbeitsplatzplan](ABNAHME_ARBEITSPLATZ_MD_APP_2026.md) beschreibt die noch
offenen visuellen und externen Abnahmen mit fiktiven Fällen und Ergebnisprotokoll.

Erneut erfolgreich: 670 Offline-Tests und 101 Unterprüfungen, 11 JavaScript-Prüfungen,
Kompilierung und Abhängigkeitsprüfung. Neu erfolgreich: Wiederherstellung aller
81 Datentabellen samt Originalen und neuen Prozessnachweisen, ohne erneute
Bereitstellung einer bereits abgeholten Testdatei. Die separate Upgradeprobe
vom tatsächlichen main-Stand erhält alle bisherigen Daten/Originale, ergänzt
Migrationen 007–014 und stellt bei Rückfall die sechs alten Migrationsnachweise
wieder her. Es wurden keine produktiven Daten verwendet.

Die Workflow-Auslösung wurde auf `feat/md-*`, PRs und manuellen Start erweitert.
Die Betriebsanleitung ist an Einzelanhänge bis fünf Dateien, aktuelle
Postfachregeln und 14 Migrationen angepasst. Visuelle Abnahme bleibt offen:
lokale Chromium-Datei fehlt, verfügbarer Browser erreicht die lokale App nicht.
Diese Planungsetappe selbst enthielt keine neue Fachfunktion oder Migration.
Ihre GitHub-CI war erfolgreich: 671 Tests/182 Unterprüfungen, 11 JavaScript-Prüfungen,
synthetische Browserprüfung und Windows-Start. Paket 11 folgt nachstehend.

## Paket 11: Importlücken und kumulierte Integration

Unsichere optionale Texte blockieren kein eindeutiges validiertes PDF. Betroffene
Auswertungsgrundlagen bleiben unbekannt, nicht 0. Rücklaufansicht und gespeicherter
Prüfnachweis nennen die Warnungen. Pflichtdaten und Protokollwidersprüche werden
weiterhin geprüft. Periodenfehler eines regulären Rückblicks werden nach eindeutiger
Zuordnung innerhalb von Beurteilungsjahr und Anstellung ergänzt bzw. begrenzt;
gültige Teilperioden bleiben unverändert. Originalangaben bleiben bis zum
SAP-Exportnachweis erhalten. Keine neue Migration.

Details, Prüfungen und Grenzen: [Paketbericht](UMSETZUNG_11_IMPORTLUECKEN_RELEASE.md).

## Nächster Haltepunkt: App aktualisieren und Arbeitsplatzabnahme

1. Branch-/PR-Stand und kumulierten Merge-Commit prüfen. Integration aller Pakete
   ist ausdrücklich beauftragt; nicht aus alten Push-Freigaben ableiten. Der
   Nutzer sichert seinen Bestand und aktualisiert für die Abnahme in der App.
2. Visuelle Desktop-/Browserabnahme nach Arbeitsplatzplan nachholen. Die HTTP-
   und Grössenchecks ersetzen diese Abnahme nicht.
3. Echte Windows-/Outlook-/S/MIME-/SAP-/RPA-Abläufe am Arbeitsplatz prüfen,
   insbesondere tatsächliche Zustellung, SAP-Übernahme und Roboterabholung.
4. I1/I2 sind umgesetzt. Die verbleibenden Grenzen zu Bildscans, unbekannten
   Layouts, fehlenden Jahres-/Anstellungsgrundlagen und Widersprüchen mitführen.
5. Neue bestätigte Wünsche als eigenes Paket umsetzen. Die bisherigen Grenzen
   dürfen nicht als abgeschlossene Abnahme dargestellt werden.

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
- Probezeitanfragen: `probation_request_routes.py`, `services/probation_requests.py`,
  `probation_requests/*.html`, `tests/test_probation_requests.py`.
- Jahresabschluss: `year_end_routes.py`, `services/year_end.py`,
  `templates/year_end/*.html`, `tests/test_feedback_workflow.py`.
- Feedback: `services/feedback_workflow.py`, `word_feedback.py`; durable
  Bereitstellung getrennt von der bestätigten Zuordnung.
- Additive Migrationen: `007_mail_scans.sql` bis `014_sap_export_versions.sql`.
- Weitergabe: `webapp/services/mail_forwards.py`, `intake/_forward.html`,
  `intake/external_probation.html`; Namensabgleich in `return_identity.py`.
- Regressionen: `tests/test_mail_scans.py`, `tests/test_outlook_read.py`,
  `tests/test_mail_forwards.py`, `tests/test_outlook_forward.py`;
  bestehende Rücklauf- und Migrationsprüfungen weiterverwenden.
- SAP: `services/sap_export.py`, `services/export_closure_views.py`,
  `export_routes.py`, `templates/export_work/*`; Migration 014 und
  `tests/test_sap_export_workflow.py`.
- Auswertung: `services/analytics.py`, `analytics_facts.py`, `text_metrics.py`,
  `templates/analytics.html`, `hr_clarifications.html`;
  `tests/test_analytics_workflow.py` einschliesslich Grössencheck.
- Gesamtprüfung: `python scripts/run_tests_offline.py tests -q --tb=short`.

Outlook-COM, S/MIME, echte Postfachverschiebung und der produktive RPA-Ordner
brauchen weiterhin die Abnahme am Windows-Arbeitsplatz. Der Offline-Test und die
synthetische Browserprüfung sind kein Beleg für diese Integrationen.

## Startnachricht bei Agentenwechsel

> Arbeite im Repository maxandul/md-app-v2026 auf dem aktuellen main-Stand nach
> kumulierter Integration von feat/md-importluecken-release; Branch-/PR-Stand prüfen.
> Lies docs/START_HIER_MD_App_2026.md, docs/RELEASEPLAN_MD_APP_2026.md und
> docs/ABNAHME_ARBEITSPLATZ_MD_APP_2026.md sowie die Fachgrundlage. Pakete 1 bis 10
> bauen aufeinander auf. Paket 11 schliesst I1/I2; lies zusätzlich dessen Bericht.
> Der Nutzer hat den kumulierten Merge nach main ausdrücklich beauftragt und
> testet danach mit bestehendem Durchlauf in der App. Nächster Haltepunkt ist die
> Arbeitsplatzabnahme; keine abgeschlossene externe Abnahme behaupten.
