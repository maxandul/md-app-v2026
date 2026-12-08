# Paket 4: Rücklaufzuordnung und gemeinsame Nachweise

Stand: 7. Dezember 2026. Basis: Paket 3 (`8e74532`) auf
`feat/md-word-rueckblick-pdf`. Arbeitszweig: `feat/md-ruecklauf-zuordnung`.
Die Pakete 1 bis 4 sind noch nicht in `main`.

## Ergebnis für HR

Ein eindeutig erkanntes PDF wird anhand des Formulars und der vorhandenen
Gesprächsteile zugeordnet. Mehrere gespeicherte Anstellungen allein verhindern
die Übernahme nicht mehr, wenn genau ein Gesprächsteil zu Zeitraum und
Führungskraft passt. Ein abweichender Dateiname wird protokolliert und angezeigt,
verhindert aber die Verarbeitung eines eindeutigen Formulars nicht. Eine
fehlende PN kann aus einem eindeutig passenden, beschrifteten vollständigen
Formularnamen ergänzt werden. Die Herkunft dieser Ergänzung bleibt gespeichert.
Ein alleiniger Dateinamenhinweis erfüllt die automatische Identitätsprüfung nicht.

Ein regulärer Intranet-Rückblick ohne bestehenden Auftrag kann einen Fall
anlegen, wenn Person, Anstellung, im Zeitraum bekannte Führungskraft und Zeitraum
eindeutig sind. Angelegt wird ausschliesslich der eingegangene Rückblick.
Auch ein historisches Jahr ist möglich. Es entstehen weder ein Versandnachweis
noch ein zusätzlicher Ausblickauftrag. Anlage und Datenübernahme erfolgen in
derselben Transaktion; eine fehlgeschlagene Prüfung lässt keinen leeren Fall
zurück. Der Rückblick wird als SAP-führend markiert, wenn für Anstellung und Jahr
noch kein führendes Ereignis besteht. Eine fallbezogene Führungslinie verändert
die aktuelle Berichtslinie nicht. D/E bleibt nach der Datenübernahme zur
Unterschriftenprüfung offen. Ein Probezeitrückblick wird bei eindeutigem
Zeitraum und bekannter Anstellung/Führungskraft ebenfalls ohne Versandnachweis
angenommen. Bei einer Neuanlage müssen Eintritt und Probezeitende aus den
Stammdaten genau zum Formular passen; der ordentliche Rückblick bleibt separat.

Ein ausdrückliches «nicht durchgeführt» im eindeutigen regulären Rückblick wird
automatisch als Verzicht übernommen. Datum, Beurteilung oder aktuelle
Einschätzungen dürfen dieser Erklärung nicht widersprechen. Das Original wird
über denselben protokollierten Ablageweg bereitgestellt. Eine Störung der Ablage
lässt den Verzicht erhalten und erscheint als offene Bereitstellung. Der andere
Gesprächsteil bleibt unverändert; für den Verzicht entsteht keine SAP-Beurteilung
und keine Erinnerung an einen fehlenden Rückblick. Bereits früher gespeicherte
Verzichte werden durch die Migration nicht ungeprüft neu zur Ablage freigegeben.

Bei einer abweichenden Führungskraft bleibt das Original zunächst offen.
Die PDF-Prüfung zeigt die Führungskraft im Formular und die aktuelle Zuständigkeit
je Gesprächsteil mit Namen. HR kann die eingereichte Fassung am Original prüfen
und mit Begründung übernehmen. Alternativ hält **Aktuelle Fassung weiter erwarten**
den Auftrag offen. Der Eingang bleibt mit Original, Entscheid und Begründung im
PDF- und Fallverlauf; er wird nicht abgelegt. Ein Name/PN-Widerspruch im Formular
bleibt eine Klärung und verlangt eine begründete Zuordnung. Eine Vergleichstabelle
zeigt die Formularangaben und die dazu gefundenen Personen. Die externe
Sonderbehandlung für widersprüchliche Probezeitrückblicke bleibt erhalten.

Enthält eine PDF erkennbare Mitarbeitenden-Personalnummern verschiedener Personen,
bleibt sie als Sammelscan offen. Die App bietet den Weg zum erneuten Upload der
manuell getrennten Einzel-PDFs. Weder Fachdatenübernahme noch Verwendung als
Unterschriftennachweis ist für diesen Sammelscan erlaubt. Andere Dateien des
Imports werden weiterverarbeitet. Nach der Trennung kann HR den Sammelscan mit
einer Notiz zurückstellen; das Original bleibt erhalten.

Ein gemeinsames PDF mit Rückblick und Ausblick derselben Person kann einem
bereits übernommenen Teil als Nachweis zugeordnet werden. Bei erkennbarer PN
bietet die PDF-Prüfung die vorhandenen Teile an; die Zuordnung bestätigt HR am
Original. Anschliessend steht dort **Gemeinsamen Scan auch dem Ausblick/Rückblick
zuordnen** zur Verfügung. Die ganze PDF bleibt aus beiden Teilen zugänglich.
Beide Zuordnungen verwenden dieselbe Prüfsumme; jede Unterschriftenprüfung
bleibt eigenständig. Die Bestätigung beim Rückblick bestätigt nicht den Ausblick.
Es werden weder Fachdaten nochmals importiert noch zusätzliche SAP-Zeilen erzeugt.

## Technik und Paketgrenzen

- `return_assignment.py` löst die automatische Gesprächsteilzuordnung und legt
  nötigenfalls ausschliesslich den eingegangenen Teil an. Kein Ausweichen auf
  einen neuen Fall bei konkurrierenden, aufgehobenen oder abweichend datierten
  bestehenden Teilen desselben Jahres.
- Additive Migration `010_return_waivers.sql` erweitert den abgeleiteten
  Rücklaufstatus um die Ablage neuer administrativer Nachweise. Ältere
  Migrationen bleiben unverändert; die Neustarttests prüfen zehn Migrationen.
- Die bestehenden Formularprofile bleiben Voraussetzung für die Automatik.
  Unbekannte Layouts, Bildscans ohne belastbare Daten, unlesbare Pflichtfelder
  und unklare Perioden bleiben manuell zu prüfen. Die umfassende Trennung von
  Pflichtdaten und nur für die Auswertung benötigtem Freitext sowie die
  Normalisierung unlesbarer Perioden sind weiterhin offen.
- Fehlende PN wird nur bei genau einem zuverlässig gedruckten vollständigen
  Namen aufgelöst. Namensgleichheit und unbekannte Kopfvarianten bleiben offen.
  Ein Bildscan wird nicht durch OCR als automatisch bestätigte Identität behandelt.
- Sammelscanerkennung verwendet beschriftete Mitarbeitenden-PNs; beliebige
  Bildscans ohne lesbare Kopfzeilen sind nicht automatisch erkennbar. Die
  Sichtprüfung der vollständigen Unterlagen bleibt erforderlich.
- Das gemeinsame Original ist an beide Nachweise gebunden. Die bestehenden
  Ablagevorgänge bleiben je Teil getrennt; das Paket erfindet keinen gemeinsamen
  Roboterauftrag oder Nachweis einer tatsächlichen Dossierablage.
- Bestehende Rückblicke verhindern automatische Ersatzfassungen. Korrigierte
  Dokumente bleiben im bisherigen manuellen Versionsweg.
- Der Entscheid über einen zusätzlichen Ausblick nach einem unerwartet
  eingereichten Probezeitrückblick gehört zur folgenden Fallarbeit. Dieses
  Paket erzeugt dafür keine automatische Erinnerung oder Zustellung.
- SAP-Ersatzdatum, Periodennormalisierung und Rückblickexport unabhängig vom
  Ausblick sind unverändert Aufgabe des SAP-Pakets.

## Prüfung und Übergabe

Die synthetischen Prüfungen decken eindeutige und mehrdeutige Anstellungen,
Intranet-Fallanlage, Transaktionsrücknahme, D/E, Verzicht samt fehlgeschlagener
Ablage, fehlende Beurteilung, Name/PN-Widerspruch, eindeutigen Namen ohne PN,
abweichenden Dateinamen, beide Entscheidungen bei früherer Führungskraft,
Sammelscan, gemeinsamen Nachweis und separate Unterschriftenentscheidungen ab.
Wiederholungen werden über Upload und Postfach geprüft. HTTP-Ansichten und
CSRF-Schutz sind enthalten. Vorhandene Migrationen, Originale und Neustart werden
mit der gesamten Testsuite geprüft.

**Gesamtprüfung: 546 Tests und 81 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`.
Auch `python -m compileall -q webapp` und `git diff --check` sind erfolgreich.

Eine visuelle Browserabnahme bleibt offen: `/usr/bin/chromium` verweist auf die
fehlende Datei `/usr/lib/chromium/chromium`. Die gerenderten HTTP-Seiten wurden
mit fiktiven Daten geprüft. Echte Word-/PDF-Kopfvarianten, Windows-/Outlook-COM,
S/MIME und RPA bleiben am Arbeitsplatz abzunehmen.

Nächster Arbeitsweg: **Fallarbeit, Stammdaten und Versand**, siehe
[Einstieg für die nächste Etappe](START_HIER_MD_App_2026.md). Die oben genannten
Grenzen als offene Aufgaben mitführen, nicht als abgeschlossene Fachregeln werten.
