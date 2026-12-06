# MD-App 2026: Einstieg für die nächste Umsetzungsetappe

Stand: 6. Dezember 2026. Verbindliche Fachgrundlage:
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
Alle Remote-Branches wurden beim Start aufgelistet. Der Arbeitszweig dieses
Pakets ist `feat/md-ruecklauf-scanprotokoll`.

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

## Nächstes Paket: Weitergabe ans HR-Postfach und Probezeit

Lies zuerst Abschnitt 5, insbesondere «Postfachscan – vom Dateinamen bis zur
Übergabe», sowie die Prüffälle in Abschnitt 9 der Fachgrundlage.

1. Genau eine belegte Weiterleitung je Originalmail für Probezeitunterlagen und
   weitere Anhänge vorbereiten. Je Datei Auftrag, Ablagestand und Verantwortung
   nennen. Bevorzugt nur die zu bearbeitenden Anhänge übermitteln. Versand,
   ungewisser Ausgang und anschliessendes Verschieben sind getrennte Schritte.
2. Probezeitentscheid Ja **und** Nein als gültig behandeln. Vor Weiterleitung
   erforderliche RPA-Übergabe prüfen. Widerspruch zwischen Name und PN im
   Probezeitrückblick vollständig ans Postfach abgeben. Andere Zuordnungsfälle,
   fehlende Entscheide und technische Ablagefehler bleiben in der App.
3. Ein gesicherter Klärungsfall darf nach belegter nötiger Weitergabe verschoben
   werden. Aktuell hält Paket 1 ungeklärte oder gemischte Mails weiterhin im
   Posteingang. Die sichtbaren Hinweise sind bewusst ein Zwischenstand.
4. Wiederholungen dürfen weder zweite Weiterleitungen noch RPA-Kopien erzeugen.
   Vorhandene Zustände und ältere Originale erhalten. Mailtexte werden nicht
   fachlich interpretiert.

## Danach folgende Pakete

| Paket | Vollständiger Arbeitsweg |
|---|---|
| Aktueller Word-Rückblick, PDF und Erinnerung | Word nur als Eingangsvorläufer zuordnen, PDF unabhängig von Kanal/Reihenfolge führend, Fallstand und persönliche Nachforderung; historische Word-Ausblicke als eigene Zielquelle erhalten. |
| Rücklaufzuordnung und Nachweise | Intranet-Fälle, Formularidentität, historische Zuständigkeit, Verzicht, gemeinsame Scans derselben Person und Sammelscans verschiedener Personen. |
| Fallarbeit, Stammdaten und Versand | Fall suchen, Zuständigkeit/Zeitraum ändern, Folgen sehen, richtige Fassung versenden; Stichtagsabgleich und Versandetappen. |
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
- Rücklauf: `return_automation.py`, `return_review.py`, `word_pdf_imports.py`.
- Neue additive Datenmigration: `webapp/migrations/007_mail_scans.sql`.
- Regressionen: `tests/test_mail_scans.py`, `tests/test_outlook_read.py`;
  bestehende Rücklauf- und Migrationsprüfungen weiterverwenden.
- Gesamtprüfung: `python scripts/run_tests_offline.py tests -q --tb=short`.

Outlook-COM, S/MIME, echte Postfachverschiebung und der produktive RPA-Ordner
brauchen weiterhin die Abnahme am Windows-Arbeitsplatz. Der Offline-Test und die
synthetische Browserprüfung sind kein Beleg für diese Integrationen.

## Startnachricht bei Agentenwechsel

> Arbeite im Repository maxandul/md-app-v2026. Lies docs/START_HIER_MD_App_2026.md,
> docs/UMSETZUNG_01_POSTFACHSCAN.md und die relevanten Abschnitte von
> docs/MD_App_2026_Grundlagen.md. Prüfe den aktuellen Branch und PR-Stand.
> Paket 1 ist der Scan mit Mailtexten und Wiederaufnahme. Setze als nächstes das
> Paket «Weitergabe ans HR-Postfach und Probezeit» um. Arbeite wieder bis zu einem
> getesteten, dokumentierten Haltepunkt.
