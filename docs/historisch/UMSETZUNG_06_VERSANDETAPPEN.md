# Paket 6: Versandetappen nach Gesprächsteilen

Stand: 7. Dezember 2026. Basis: Paket 5 (`b11bc38`) auf
`feat/md-fallpflichten-entscheidungen`. Arbeitszweig: `feat/md-versandetappen`.
Pakete 1 bis 6 bauen aufeinander auf und sind noch nicht in `main`.

## Ergebnis für HR

Unter **Word-Versand → Versandetappe zusammenstellen** wählt HR Bereiche und
zusätzlich einzelne ganze Führungslinien. Für die Bereichsauswahl zählt die
Formular-OE des jeweiligen Gesprächsteils, einschliesslich der dazu gespeicherten
manuellen Zuständigkeit. Untergeordnete OEs mit Leerzeichen oder Schrägstrich
werden eingeschlossen; eine übergeordnete OE kann als Text ergänzt werden.
Eine zusätzliche Führungskraft nimmt ihre ganze verbleibende Führungslinie auf.
Ausgeschlossene Führungskräfte werden aus der gesamten Auswahl entfernt.

Die Vorschau zeigt Namen, Empfänger, Art, Formular-OE, Zeitraum und Frist je Teil.
Überlappende Bereiche und doppelte Führungskräfte ergeben je Empfänger genau ein
Paket; jedes ausgewählte Formular wird einmal aufgenommen. Die bestehenden
Reflexions- und Feedbackbeilagen bleiben nach den bisherigen Fachregeln erhalten.

Bei einer gemeinsamen Führungskraft für A und B erzeugt die Auswahl A nur die
Formulare aus A. B bleibt für die nächste Etappe verfügbar. Dies gilt auch für
unterschiedliche Teile desselben Falls. Vorbereitete, in Outlook offene und
bestätigt versendete Ausgaben werden übersprungen und mit ihrem Stand angezeigt.
Auch Einzelausgaben und bereits eingegangene Unterlagen werden berücksichtigt.
Fachlich geänderte oder bereits bearbeitete Unterlagen korrigiert HR weiterhin
am einzelnen Fall; eine neue Sammelauswahl erzeugt dafür keine blanke Ersatzdatei.

Nach dem Vorbereiten führt derselbe Weg zu den gespeicherten Ausgaben und zu
Outlook. Eine weitere Etappe verdrängt die ältere Etappe derselben Führungskraft
nicht. Offene Entwürfe lassen sich weiterbearbeiten, bestätigen oder nach
Prüfung in Outlook verwerfen. Ein ungewisser oder fehlgeschlagener Versand bleibt
bis zur Klärung reserviert. Ein unbenutztes Paket lässt sich einzeln verwerfen;
nur seine Unterlagen werden dadurch wieder verfügbar.

Die Nachrichtenvorschau kann die konkrete Ausgabe auswählen. Der Einzelweg
übergibt deren ID automatisch. Die Standardmail für eine Etappe nennt genau die
enthaltenen Dateien; bei einem eigenen Mailtext wird die Dateiliste ergänzt.
Die bisherige Schwelle für Einzelanhänge bzw. ZIP bleibt wirksam. Erzeugen und
Outlook-Entwurf sind weiterhin kein bestätigter Versand.

## Umsetzung und Beständigkeit

- Die Auswahl wird im bestehenden Manifest mit `stage_key` und `selected_parts`
  gespeichert. Es gibt keine neue Migration und keine Änderung alter Migrationen.
- Vorschauen sind signiert, sitzungs- und durchlaufgebunden sowie eine Stunde gültig.
  Auswahl, Stammdaten, Pflichten, Dateien/Vorlagen und Versandstände werden vor der
  Erzeugung erneut geprüft. Wiederholtes Bestätigen erzeugt keine zweite Etappe.
- Erzeugung und Reservierung sind durch eine Prozesssperre und eine unmittelbare
  Datenbanktransaktion geschützt. Bei einem Fehler wird die ganze Etappe
  zurückgerollt und ihre unvollständige Dateiausgabe entfernt. Nach einem Abbruch
  während der Outlook-Übergabe gelten die bestehenden getrennten Nachweise.
- Aktuelle Ausgabe und letzter Versand werden je Etappe geführt. Versandübersicht,
  Fallkorrekturen, Wiederzustellung und Arbeitsübersicht erhalten ältere offene
  Etappen. Eine Änderung eines nicht ausgewählten Teils macht das Paket nicht allein
  deswegen veraltet. Eine Änderung der ausgewählten Grundlagen blockiert den Versand.
- Der frühere Weg zum Neuerzeugen ganzer Führungslinien bleibt für den Erstversand
  verfügbar. Nach Beginn von Etappen verweist er für diese Führungskraft auf die
  Etappenauswahl bzw. Einzelkorrektur. Die frühere Bereichsauswahl führt zur neuen
  Etappenauswahl und wählt keine ganze gemeinsame Führungslinie mehr aus.

## Prüfung und Paketgrenze

16 neue Prüfungen mit fiktiven Personen decken Bereich A/B, Überschneidungen,
Empfängerausschluss, unterschiedliche Formular-OEs desselben Falls, Wiederaufnahme,
Verwerfen, fehlgeschlagenen Versand, veraltete Vorschauen, sitzungsfremde Vorschauen,
CSRF, ganze Transaktionsrücknahme und exakte Nachrichtenvorschauen ab.
Die gerenderten HTTP-Seiten und der Outlook-Testadapter sind geprüft.

Gesamtprüfung: **584 Tests und 81 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`. Zusätzlich sind alle
11 JavaScript-Prüfungen, die Python-Kompilierung und `git diff --check` erfolgreich.
Nach der abschliessenden gemeinsamen Sperre für alte und neue Sammelerzeugung
sind die 39 betroffenen Versand- und Etappentests nochmals erfolgreich ausgeführt.

Visuelle Browserabnahme bleibt offen: `/usr/bin/chromium` existiert, die eigentliche
Chromium-Binärdatei fehlt. Auch echte Windows-/Outlook-/S/MIME-/RPA-Abnahme bleibt
am Arbeitsplatz erforderlich. Die vorhandene Test-App mit ihrer eigenen
Endpunktfreigabe wurde für diese Etappe nicht erweitert.

**Bewusster Haltepunkt:** Dieses Paket schliesst den Versandweg ab. Der ursprünglich
zusammengefasste Folgeauftrag wird geteilt: gemeinsame Probezeitunterlagen auf
vorgängige Anfrage und die übrigen Eintritts-/Austritts-/Übertrittsvorschläge bilden
das nächste Paket. Diese Funktionen werden hier nicht als erledigt ausgewiesen.
Nachträgliche Restjahr-Entscheide aus Paket 5 bleiben unverändert separat.

Offen bleiben ausserdem die in Paket 4 und 5 dokumentierten Grenzen sowie
Jahresabschluss/Feedback, SAP-Normalisierung und Auswertung. Ein Lasttest des
Gesamtablaufs mit mehr als 1'000 Fällen gehört weiterhin zur Gesamtbedienung.

Folgeauftrag: [aktueller Einstieg](START_HIER_MD_App_2026.md).
