# Paket 10: Auswertung und Gesamtbedienung

Stand: 7. Dezember 2026. Basis: Paket 9 (`33c6208`, Entwurfs-PR #36),
Arbeitszweig `feat/md-auswertung-gesamtbedienung`. Pakete 1 bis 10 bauen
aufeinander auf und sind noch nicht in `main`.

## Arbeitsweg und Auswahl

**Daten & Auswertung → Auswertungen** zeigt die fachlichen Ergebnisse mit
Durchlauf, Formular-OE und Dialogart als gemeinsamer Auswahl. Jede aktuelle
Dokumentfassung zählt einmal. Für den Rückblick gilt seine Formular-OE, für
den Ausblick dessen eigene Formular-OE. Die Auswahl kann dadurch von der heutigen
Anstellungs-OE abweichen. Auch frühere, ausschliesslich als Teilzuständigkeit
gespeicherte OEs sind auswählbar. Abgesagte Ereignisse und inaktive Fälle bleiben
ausgeschlossen.

Die gemeinsame Datengrundlage in `analytics_facts.py` liest Ereignisse,
Gesprächsteile, aktuelle Dokumente und Datumsherkünfte stapelweise. Sie fragt
nicht für jede einzelne Auswertungszeile erneut die Quelle ab. Die Daten bleiben
an die bestehende Anstellung, das Ereignis und den Gesprächsteil gebunden.
Vorhandene ältere Arbeitsmappendaten werden weiterverwendet, soweit die jeweilige
fachliche Angabe bekannt ist.

Die Formularübersicht zeigt höchstens 25 Angaben pro Seite. Die CSV-Datei enthält
die gesamte Auswahl. Durchlauf, Formular-OE und Dialogart werden in jedem CSV als
eigene Auswahlspalten mitgegeben. Personenbezogene HR-Klärungen und Kontaktaufnahme
liegen in einem eigenen Arbeitsbereich mit Filtern und 25 Anliegen pro Seite.
Dieser ist vom Start, Arbeitsvorrat und Datenbereich erreichbar. Kontaktstatus,
Notiz und die bisherigen operativen CSV-Ausgaben bleiben verfügbar. Ein Fallbesuch
bietet den Rückweg zur gefilterten Kontaktliste; nach einer Fachdatenkorrektur bleibt
dieser Rückweg erhalten. Externe Rücksprungziele werden verworfen.

## Kennzahlen mit fachlicher Bezugsmenge

- **Rücklauf:** erforderliche, weiterhin bestehende Gesprächsteile als Nenner;
  eindeutig eingegangene Teile als Zähler. Scan-Anforderungen bleiben separat.
  Ein Verzicht zählt als eigener Rücklaufstand und verlässt den Pflichtnenner.
  Ein HR-Wegfall wird nicht als eingereichtes Verzichtsformular ausgegeben.
  Feedbacks gehören nicht in die Quote. Unzugeordnete PDF-Eingänge werden separat
  und ausdrücklich über alle Durchläufe ausgewiesen.
- **Verzicht:** Anzahl Teile und Anzahl betroffener Fälle innerhalb der Auswahl;
  zwei nicht durchgeführte Teile desselben Falls zählen als ein Fall. Die nur
  vorgeschlagene Verzichtsquote wird nicht als bestätigte Fachkennzahl eingeführt.
- **A–E:** aktuelle gültige reguläre Rückblicke, je Rückblick einmal. Probezeit-
  entscheide und nicht durchgeführte Teile bleiben ausserhalb. Fehlende
  Gesamtbeurteilungen bei vorhandener Datengrundlage werden zusätzlich genannt.
- **Kompetenzhäufigkeiten:** pro Person und Kompetenz innerhalb der Auswahl
  einmal, getrennt nach aktueller Rückblickbeurteilung und Entwicklungsziel.
  Bekannte leere Angaben bleiben in der jeweiligen Bezugsmenge; übernommene
  Vorjahresziele erzeugen keine aktuelle Kompetenzbeurteilung. Personen mit einer
  teilweise unbekannten Grundlage werden aus der betreffenden vollständigen
  Personenauswertung ausgeschlossen.
- **Anzahl pro Person:** Leistungsziele und Entwicklungsziele werden jeweils
  addiert; beurteilte und für Entwicklungsziele verwendete Kompetenzen jeweils
  vereinigt. Mehrere Anstellungen derselben Personalnummer innerhalb der Auswahl
  werden zusammengefasst. Mittelwert, Minimum und Maximum nennen gültige Personen
  und unbekannte Grundlagen. Eine geprüfte leere Liste zählt als 0.
- **Gesprächswunsch:** Ja-Anteil unter gültigen Ja-/Nein-Antworten des Rückblicks;
  fehlende und unlesbare Antworten werden separat genannt.
- **Gesprächsmonat:** nur verwertbare tatsächliche Termine, getrennt nach Teil.
  Vorhandene Daten anderer Felder bleiben nutzbar, wenn das Gesprächsdatum fehlt.
- **Rückblick und Ausblick am selben Tag:** zusammengehörige Teile desselben
  Ereignisses mit zwei belegten Terminen. Zuordnung nach Rückblick-OE, auch bei
  abweichender Ausblick-OE. Einzelteile, Verzicht und Ersatzdaten zählen nicht
  als belegtes Paar. Die Seite nennt gültige Paare und Paare ohne zwei Termine.

Die konfigurierbare Mindestgruppengrösse gilt für personenbezogene Aggregate.
Entscheidend sind unterschiedliche Personen, nicht mehrere Fälle oder viele Texte
einer einzigen Person. Kompetenzauswertungen haben getrennte Bezugsgrössen und
Unterdrückung für Rückblick und Ausblick. Operative HR-Einzeldaten bleiben vom
aggregierten Ergebnis unterscheidbar.

## Tatsächliche gegenüber eingesetzten Gesprächsdaten

Beim Import eingesetzte Werte werden über `filled_fields` und den ursprünglichen
Word-PDF-Import erkannt. Sie erscheinen nicht als tatsächliche Gesprächsdaten,
weder in Monatsverteilung und Termin-CSV noch bei den Gesprächspaaren. Eine spätere
belegte Fachdatenkorrektur hat Vorrang vor dem früheren Ersatz. Ein allgemeines
Ereignisdatum wird nicht stillschweigend auf einen undatierten Ausblick übertragen.
Ungültige oder zukünftige Termine und Termine vor dem Beurteilungsjahr gehen nicht
in die Terminverteilung ein. Der SAP-Exportnachweis aus Paket 9 wird nicht in
Termindaten umgedeutet und schreibt keine Werte in die Analyse zurück.

## Wörter statt Zeichen

`text_metrics.py` zählt Unicode-Wörter; innere Bindestriche und Apostrophe bleiben
Bestandteil eines Wortes. Neue bestätigte Word-PDF-Importe speichern Wortanzahlen
im bestehenden JSON-Datensatz. Bereits vorhandene tatsächliche Texte können beim
Lesen ausgewertet werden. Historische reine Zeichenzahlen bleiben unbekannt und
werden nicht in Wörter umgerechnet. Bestehende Zeichenzahlen bleiben als Altdaten
erhalten; die Oberfläche und Formular-CSV verwenden Wortanzahlen.

Für Zieltexte zählen ausgefüllter Titel, Kriterien und Schritte. Statische
Vorlagenbezeichnungen, Kompetenznamen als Metadaten, reine Terminangaben und
übernommene Vorjahresziele gehören nicht in diese Wortkennzahl. Die drei
Textsichten **Leistungsziele**, **Entwicklungsziele** und **Kompetenzbeurteilungen**
zeigen lesbare Einträge, unbekannte Einträge/Grundlagen, Mittelwert, Minimum und
Maximum. Ein lesbarer leerer Text hat 0 Wörter. Die CSV-Ausgaben enthalten
Wortzahlen und keine Ziel- oder Beurteilungsfreitexte. Der eigene Kennzahlen-CSV
enthält auch Gesprächswunsch und Gesprächspaar-Auswertung.

## Prüfungen und Grenzen

18 neue synthetische Prüfungen decken getrennte Formular-OEs, alte OEs im Filter,
Ersatzdaten, spätere Datumskorrektur, ein undatiertes Ausblickformular,
Ja-/Nein-/Unbekannt-Bezug, Mehrfachanstellungen, bekannte Nullwerte, unbekannte
Teilgrundlagen, Datenschutz bei einer Person mit vielen Texten, Wortzählungen,
Korrekturfassungen, Probezeit, Verzicht, Kontaktstatus und sichere Rückwege ab.
Ein echter synthetischer Word-PDF-Bestätigungsweg belegt das Speichern der
Wortzahlen bei unverändertem Originaltext.

Der Grössencheck legt **1'105 fiktive Fälle mit 2'210 aktuellen Formularen** an.
Er prüft die vollständigen Kennzahlen, 2'210 Formular-CSV-Zeilen, 89 Formularseiten,
45 Kontaktseiten und die zweite Seite in Personen-/Teilliste, Jahresabschluss
und SAP-Vorschau. Eingänge und Start bleiben aufrufbar. Fremdschlüssel werden
abschliessend geprüft. Die Daten entstehen direkt im synthetischen Datenmodell;
dieser Check ist keine Messung von Postfachdurchsatz oder produktiver Windows-
und SAP-Latenz.

Die vollständige Offline-Regression ist mit **670 Tests und 101 Unterprüfungen**
erfolgreich (`python scripts/run_tests_offline.py tests -q --tb=short`). Alle
**11 JavaScript-Prüfungen**, Python-Kompilierung und `git diff --check` sind
ebenfalls erfolgreich. Die visuelle Browserprüfung bleibt offen, weil die
vorhandene Chromium-Installation keine ausführbare Browserdatei enthält.
Reale SAP-/Outlook-/S/MIME-/RPA-Abläufe benötigen die Abnahme am Arbeitsplatz.

Keine zusätzliche Migration: neue Wortzahlen verwenden bestehende JSON-Felder.
Die offenen Eingangsgrenzen der Vorpakete bleiben bestehen, insbesondere beliebige
Kopfvarianten, Bildscans und die vollständige Entkopplung unsicherer Freitextfelder
von einer automatischen Datenübernahme. Aus fehlender historischer Herkunft kann
kein belegtes Datum rekonstruiert werden. Die Folgearbeit ist deshalb die gezielte
Restabnahme und Priorisierung dieser Lücken; die gestapelten Pakete werden nicht
automatisch nach `main` zusammengeführt.

Einstieg: [aktuelle Übergabe](START_HIER_MD_App_2026.md).
