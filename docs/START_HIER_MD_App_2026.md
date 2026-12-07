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
Alle Remote-Branches wurden beim Start aufgelistet. Paket 1 liegt auf `feat/md-ruecklauf-scanprotokoll` (Commit `7341f9c`,
Draft-PR #29). Paket 2 baut darauf auf; aktueller Arbeitszweig:
`feat/md-postfach-weitergabe-probezeit`. Beide Pakete sind noch nicht in `main`.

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

## Nächstes Paket: Aktueller Word-Rückblick, PDF und Erinnerung

1. Lies die Abschnitte 4, 5 und 9 der Fachgrundlage. Aktuellen Word-Rückblick als
   Vorläufer führen: «Nur Word eingegangen – PDF ausstehend». Das Word erfüllt
   keinen PDF-Rücklauf und darf nicht in den historischen Zieleingang geraten.
2. Mit zugeordnetem PDF endet die PDF-Nachforderung unabhängig von Reihenfolge
   und Eingangskanal. Ergänzendes Word erzeugt keinen zweiten Fall, keine
   zweite SAP-Zeile und keine weitere Roboterkopie.
3. Fallübersicht und persönliche Erinnerungsentwürfe müssen ausdrücklich das
   fehlende PDF verlangen und den Word-Eingang bestätigen. Bereits eingegangene
   Rückblicke werden nur noch wegen tatsächlich fehlender Scans erinnert.
4. Historische Word-Ausblicke bleiben als Vorjahreszielquellen nutzbar. Am Ende
   dieses Pakets wieder einen getesteten, dokumentierten Haltepunkt schaffen.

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
- Additive Migrationen: `007_mail_scans.sql` und `008_mail_forwards.sql`.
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

> Arbeite im Repository maxandul/md-app-v2026 auf dem aktuellen Zweig
> feat/md-postfach-weitergabe-probezeit. Lies docs/START_HIER_MD_App_2026.md und
> docs/UMSETZUNG_02_POSTFACH_WEITERGABE.md sowie die Fachgrundlage. Paket 1 und 2
> sind aufeinander aufgebaut und noch nicht in main. Prüfe Branch- und PR-Stand.
> Setze als nächstes «Aktueller Word-Rückblick, PDF und Erinnerung» um. Arbeite
> wieder bis zu einem getesteten, dokumentierten Haltepunkt.
