# Paket 9: SAP-Export nach Rückblick und Fassung

Stand: 7. Dezember 2026. Basis: Paket 8 (`511f989`, Entwurfs-PR #35),
Arbeitszweig `feat/md-sap-export`. Pakete 1 bis 9 bauen aufeinander auf und
sind noch nicht in `main`.

## Arbeitsweg

**Daten für SAP exportieren → Durchlauf → Personen und Exportumfang prüfen**
verwendet eine gemeinsame fachliche Prüfung je Rückblick. Derselbe Stand gilt
für den Excel-Collector, die Vorschau, die Arbeitsliste, das Cockpit und den
Kampagnenabschluss. Filter und Seiten begrenzen nur die Anzeige; der ausdrücklich
bestätigte Batch enthält alle als bereit ausgewiesenen Zeilen des Durchlaufs.

Ein eindeutig zugeordneter, SAP-führender Rückblick kann unmittelbar exportiert
werden. Der Gesamtfall muss dafür nicht vollständig sein. Fehlender Ausblick,
Unterschriftenscan oder eine offene Roboterübergabe halten die Zeile nicht zurück.
Ihre Pflichten bleiben unverändert. Ein Verzicht, Probezeitunterlagen und ein
Word-Eingang allein liefern keine reguläre SAP-Beurteilung. Bereits vollständig
übernommene ältere Arbeitsmappendaten bleiben unterstützt.

Fehlende Beurteilung, unbestimmtes führendes Ereignis, fehlender Eintritt oder
fehlende Überschneidung zwischen Anstellung und Beurteilungsjahr erscheinen pro
Zeile. Die übrigen bereiten Zeilen können exportiert werden. Das führende Ereignis
wird je Anstellung **und Jahr** geprüft; ein Rückblick aus einem anderen Jahr
trifft keine Entscheidung für das ausgewählte Jahr.

## Exportwerte und Herkunft

Massgebend sind das Jahr des Ereignisses und die dazu verknüpfte Anstellung.
Eintritt und Austritt dieser Anstellung haben Vorrang vor heutigen Personendaten.
Die inklusive Untergrenze ist das Maximum von Jahresbeginn und Eintritt,
die Obergrenze das Minimum von Jahresende und Austritt. Gültige Teilzeiträume
bleiben erhalten. Unlesbare oder leere Endpunkte werden ersetzt, Werte ausserhalb
der Grenzen begrenzt und vertauschte Werte auf die ganze zulässige Periode gesetzt.
Die Fall- und Originaldaten werden dadurch nicht verändert.

Ein plausibles Gesprächsdatum bleibt erhalten. Bei einem Altjahresrückblick ohne
plausibles Datum hat das belegte ursprüngliche Maileingangsdatum Vorrang. Bei
einem Word-PDF aus einem Ordner gilt dessen erster gespeicherter Importzeitpunkt.
Schon beim Import eingesetzte aktuelle Daten werden anhand von `filled_fields`
als Ersatz erkannt. Für aktuelle Rückblicke gilt als Ersatz das aktuelle Datum.
Zeitstempel mit Zeitzone werden für das Datum in Europe/Zurich ausgewertet.
Bereits exportierte Ersatzdaten bleiben für dieselbe Quelle auch nach dem
Jahreswechsel stabil. Ein nachträglich fachlich korrigiertes Datum hat Vorrang.

Vorschau und gespeicherte Exportzeile enthalten Originalzeitraum, ursprüngliches
Gesprächsdatum, Datumsherkunft, Anstellungsgrenzen, Beurteilungsjahr und Quellhash.
Der Batch speichert diese Angaben unveränderlich in `evidence_json`. Die Anzeige
unterscheidet Formular-/Korrekturdatum, aktuelles Ersatzdatum, ursprünglichen
Eingang und ersten Import. Ersatzdaten werden ausdrücklich nicht als belegte
Gesprächstermine bezeichnet. Historische Altdaten ohne belegten Eingang/Import
und ohne Gesprächsdatum bleiben mit genau diesem Klärungsgrund zurückgestellt.

## Korrekturen und Wiederaufnahme

Die additive Migration `014_sap_export_versions.sql` ersetzt die bisherige
Einmaligkeit pro Ereignis durch Einmaligkeit pro Ereignis und SAP-Fassung.
Sie erhält alle alten Zeilen- und Batch-IDs, Werte und Dateinachweise.
Neue Zeilen speichern die Ableitung und bei einer Korrektur den Verweis auf
die vorherige Exportzeile. Alte Migrationen bleiben unverändert. Der Umbau
läuft mit exklusiver Schreibtransaktion, anschliessender Fremdschlüsselprüfung
und Wiederherstellung der Fremdschlüsselüberwachung.

Die Fassung wird aus den tatsächlichen SAP-Werten bestimmt. Dieselbe Beurteilung
mit unveränderten SAP-Werten erzeugt auch bei neuem PDF-Layout oder späterem
Unterschriftennachweis keinen zweiten Export. Historische Exportzeilen werden
auch anhand ihrer gespeicherten Werte erkannt. Eine fachlich geänderte Fassung
erscheint als **Korrektur für Massenupload bereit**. HR sieht bisherige und neue
Beurteilung sowie den früheren Batch. Für die erneute Übermittlung ist eine
eigene Bestätigung erforderlich, auch beim direkten Serviceaufruf.

Die bestätigte Vorschau ist an Sitzung, Durchlauf und Datenstand gebunden.
Wiederholung derselben Bestätigung führt zum gespeicherten Batch. Eine neue
Fassung oder geänderte Grundlage verlangt eine neue Vorschau. Datei und Zeilen
werden gemeinsam abgesichert: Excel wird zuerst unter temporärem Namen erzeugt;
bei einem Datenbankfehler werden Zeilen und fertige Datei entfernt. Ein Absturz
nach Dateiablage vor dem Datenbank-Commit kann eine nicht registrierte Datei
hinterlassen; sie erscheint nicht als exportierter Batch und wird nicht zum
Nachweis einer Übermittlung. Ein registrierter Batch wird mit Hashprüfung erneut
heruntergeladen. Die App bestätigt damit weder einen SAP-Import noch dessen Erfolg.

## Prüfung und Grenzen

22 neue synthetische Prüfungen behandeln die unabhängige SAP-Bereitschaft,
Teilbatches mit Klärfällen, alle Periodenvarianten, Anstellungsdaten, historische
Eingänge und erste Importe, plausible und ersetzte Daten, den Jahreswechsel,
B→C-Korrekturen, unveränderte Fassungen, zwei Jahre derselben Anstellung,
typisierte Excel-Zellen, gespeicherte Herkunft und Arbeitslisten-/Abschlusszahlen.
Migration mit vorhandenen Exporten, Neustart und transaktionale Dateibereinigung
bei Datenbankfehler werden ebenfalls geprüft. Die vorhandenen Sitzungs-,
CSRF-, Wiederholungs- und Manipulationsprüfungen bleiben erhalten.

Gesamtprüfung: **652 Tests und 100 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`. Alle **11 JavaScript-
Prüfungen**, Python-Kompilierung und `git diff --check` sind erfolgreich. Nach
der abschliessenden Korrektur für vertauschte Datumswerte ausserhalb der
Jahresgrenzen wurden die **22 SAP-Prüfungen und 9 Unterprüfungen** nochmals
erfolgreich ausgeführt. Die lokale Chromium-Installation
enthält weiterhin keine ausführbare Browserdatei. Daher bleibt die visuelle
Bedienabnahme offen. Der tatsächliche Import der erzeugten Datei in SAP und
Windows-/Outlook-/S/MIME-/RPA-Integrationen benötigen die Abnahme am Arbeitsplatz.

Die Exportnormalisierung erweitert nicht die automatische Annahme beliebiger
Formularvarianten. Unbekannte Kopfvarianten, Bildscans und die noch offenen
Freitext-/Importgrenzen der Vorpakete bleiben bestehen. Der Ausschluss bereits
beim Import ersetzter Gesprächsdaten aus allen Analysen folgt im nächsten Paket;
die neue SAP-Ableitung schreibt Ersatzdaten nicht in die Fall-/Analysedaten zurück.
Ein Lasttest der gesamten Bedienung mit mehr als 1'000 Fällen bleibt ebenfalls
beim Folgepaket **Auswertung und Gesamtbedienung**.

Einstieg: [aktuelle Übergabe](START_HIER_MD_App_2026.md).
