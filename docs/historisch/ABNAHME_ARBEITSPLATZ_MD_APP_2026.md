# MD-App 2026: Abnahme am Arbeitsplatz

Stand: 8. Dezember 2026. **Alle folgenden Abnahmen sind noch offen.**
Nur erfundene Personen, vereinbarte Testempfänger und eigene Testordner verwenden.
Die synthetischen Linux-Prüfungen stehen im [Releaseplan](RELEASEPLAN_MD_APP_2026.md).

## Prüfstand erfassen

| Angabe | Eintrag bei Durchführung |
|---|---|
| Geprüfter Branch und vollständiger Commit | Offen |
| Datum, Prüfer/in | Offen |
| Windows, Python, klassisches Outlook, Browser | Offen |
| Testpostfach, S/MIME-Testempfänger, MD-Testordner | Offen |
| Isolierter Dossier-/RPA-Testpfad und Zuständigkeit | Offen |
| SAP-Testziel und zuständige Person | Offen |
| Sicherungsstand und Wiederherstellungsnachweis | Offen |

Nach der beauftragten kumulierten Integration den neuen main-Stand mit Paket 11
verwenden. Den tatsächlichen Merge-Commit im Prüfprotokoll festhalten.
Abnahmebestand und Organisationskonfiguration getrennt von der laufenden App
halten. Vor jedem Schritt kontrollieren, welches Postfach und welcher Zielpfad
tatsächlich angezeigt werden. PDF-Automatik und Postfachzeitplan getrennt einstellen.

## Visuelle Bedienung

Je Zeile Ergebnis als «bestanden», «Befund» oder «nicht geprüft» protokollieren,
mit Datum, Prüfer/in und Nachweis. Die Tabellen sind ein Prüfauftrag, keine Abnahme.

| ID | Bedienweg mit fiktivem Fall | Erwartbares Ergebnis |
|---|---|---|
| V1 | Start → Durchlauf → Versandetappe; gemeinsame Führungskraft für OE A/B, nur A wählen | Auswahl, Empfänger und Teile verständlich; Vorschau nur A, B bleibt offen; bis fünf eindeutige Dateien einzeln, sonst ZIP |
| V2 | Mitarbeitende suchen → Probezeitunterlagen auf Anfrage | Eintritt/Probezeitende vorgeschlagen; Restjahrentscheid und gemeinsamer Empfänger sichtbar; Rückweg und gespeicherte Ausgabe auffindbar |
| V3 | Fall → Übertritt bzw. Zuständigkeit je Teil → neue Unterlage | Alte/neue Führungskraft und Formular-OE verständlich; keine zweite Rückblickpflicht; nur ausgewählten Teil erneut vorbereiten |
| V4 | Eingänge → Postfach → Scanlauf → Mail aufklappen; Filter/Seite wechseln und zurückkehren | Ergebnis je Anhang und Originalfundort sichtbar, Mailtext lesbar, Nachsicht fortsetzbar; keine Aufgabe allein aus Mailtext |
| V5 | Word-Rückblick → danach PDF desselben Falls | Zuerst «Nur Word … PDF ausstehend»; danach PDF erfüllt, keine doppelte Pflicht; Erinnerung trennt PDF und Scan |
| V6 | Rückblick D/E und gemeinsame unterschriebene PDF | Original öffnet, Vergleichswerte und Unterschriftenprüfung je Teil verständlich; SAP- und Ablagestand getrennt |
| V7 | Jahresabschluss → OE → Fälle mit Verzicht → Erinnerung | Offener Ausblick samt Frist/letzter Erinnerung bleibt sichtbar; Entwurf ändert kein bestätigtes Versanddatum |
| V8 | Feedbackübersicht → 8/8 und 5/8 → Freigabe → späterer Eingang | Sammelvorschau nur 8/8; 5/8 einzeln möglich; spätere Originale und Übergabeausgang verständlich |
| V9 | SAP-Vorschau → eine bereite und eine ungeklärte Zeile → Korrektur B auf C | Gründe je Zeile, Datumsherkunft und frühere Fassung sichtbar; nur bereite freigegebene Zeilen exportiert |
| V10 | Auswertungen → Formular-OE → zweite Seite/CSV; HR-Klärung öffnen und zurück | Filter bleiben verständlich; Null/unbekannt unterschieden; CSV enthält ganze Auswahl und keine Zieltexte; Rückweg zur gefilterten Kontaktliste |
| V11 | Geöffneten Vorgang verlassen, App neu starten, fortsetzen | Bestehende Ausgabe und bestätigte Zustände auffindbar; keine Behauptung «versendet» allein wegen Entwurf/Download |

In Edge oder Chrome bei üblicher Arbeitsplatzauflösung und zusätzlich mit
vergrösserter Darstellung prüfen: keine verdeckten Hauptaktionen, lesbare
Tabellen/Originale, erkennbare Auswahlzustände und Tastaturfokus. Browser,
Auflösung und Vergrösserung im Nachweis ergänzen. Ein HTTP-200 ersetzt das nicht.

## Externe Verarbeitung bis zum Ziel

| ID | Vorgang | Nachweis für «bestanden» |
|---|---|---|
| E1 | Word-Versand mit einem bzw. mehr als fünf Anhängen | Empfänger, Absender und Originaldateien in Outlook geprüft; tatsächliche Testzustellung und Öffnen/Bearbeiten beim Empfänger; Versandstand erst danach bestätigt |
| E2 | S/MIME-Rücklauf | Fiktives Formular am Testempfänger bearbeitet, als PDF S/MIME-verschlüsselt zurückgesendet; App liest Anhang; kein nur lokal erstelltes PDF als Ersatznachweis |
| E3 | Gemischte Mail: Probezeitrückblick + Ausblick + fremde Beilage | Eine Hinweismail mit richtigen Anhängen/Aufträgen, belegter Ablagestand, Original im MD-Testordner; regulärer Ausblick nur einmal verarbeitet |
| E4 | Keine MD-Anhangnamen; Rückholen einer bearbeiteten Mail | Erste Mail bleibt unberührt; bewusst zurückgeholtes Original bleibt nach erneutem Scan im Posteingang |
| E5 | Zustellung bzw. Verschieben gezielt unterbrechen | Tatsächlichen Outlook-Stand kontrollieren; nur fehlgeschlagenen Schritt wiederholen; keine zweite Hinweismail oder Doppelablage |
| E6 | RPA: reguläres PDF, geprüfter D/E-Scan, Feedbackbündel und Nachtrag | Dateien mit richtiger PN am Namensende; Abholung und tatsächliche Dossierablage durch zuständige Stelle bestätigt; Originale/Versionen erhalten |
| E7 | RPA-Übergabeausgang unbekannt | Tatsächliches Ziel prüfen; dokumentierte Auflösung vor Wiederholung; bereits abgeholte Dateien nicht erneut bereitstellen |
| E8 | SAP-Batch mit Teilperiode, Ersatzdatum und späterer Beurteilungskorrektur | Tatsächliche SAP-Testübernahme und Werte durch SAP-Verantwortliche geprüft; Korrektur einmal; Excel-Download allein genügt nicht |
| E9 | Arbeitsplatzbestand sichern, isolierte Kopie migrieren, Rückfall proben | Konfiguration/Vorlagen/Pfade erhalten, 14 Migrationen nach Upgrade; ursprünglicher Code und Datenstand gemeinsam wiederherstellbar; keine erneute externe Verarbeitung |

## Eingangsvarianten entscheiden

Zusätzlich I1–I5 im [Releaseplan](RELEASEPLAN_MD_APP_2026.md) prüfen. I1/I2 sind
in Paket 11 implementiert und synthetisch geprüft; hier folgt die Arbeitsplatzabnahme. Besonders:
gültige Pflichtdaten mit unlesbarem Zieltext, unlesbarer Periodenbeginn bei
lesbarem Ende, unbekannte Kopfzeile, Bildscan, zwei Personen im Sammelscan und
nur eine Unterschriftenseite. Ergebnis und manuellen Weg je Variante festhalten.
Ein fachlich bestätigtes Ziel, das noch nicht umgesetzt ist, bleibt als Abweichung
offen; eine manuelle Ausnahme braucht einen ausdrücklichen Entscheid zum Umfang.

## Befund und Freigabe

| Prüf-ID | Ergebnis | Beobachtung/Nachweis | Datum / Prüfer/in | Folgeaktion |
|---|---|---|---|---|
| Noch keine Arbeitsplatzprüfung durchgeführt | nicht geprüft | — | — | V1–V11, E1–E9 und I1–I5 durchführen |

Freigabe erst nach dokumentiertem Ergebnis und Klärung aller R1-Punkte. Festhalten:
freigegebener Commit, akzeptierte Restabweichungen, verantwortliche Personen,
Einführungstermin und Rückfallstand. Die Freigabe zum Commit/Push ist keine
Abnahme, keine Mergefreigabe und keine Bestätigung externer Verarbeitung.
