# Paket 1: Postfachscan bis zum lesbaren Ergebnis

Stand: 6. Dezember 2026. Ausgangspunkt `397adca`, Arbeitszweig
`feat/md-ruecklauf-scanprotokoll`. Nächster Auftrag:
[Einstieg für die Umsetzung](START_HIER_MD_App_2026.md).

## Sichtbares Ergebnis

Unter **Eingänge → Postfach** steht nach dem Scan **Mailtexte dieses Scans**.
Absender, Zeitpunkt, Betreff, Text, Originalfundort und der aktuelle Stand jedes
Anhangs sind zusammen erreichbar. Der neueste Scan wird zuerst gezeigt; frühere
Scans und ihre Fehler bleiben auffindbar. Die Liste lädt 25 Nachrichten je Seite
und bietet jeweils bis zu 50 Scanläufe zur Auswahl, mit Zugang zu älteren Läufen.
«Bis hier gelesen» merkt Scan, Seite und Nachrichtenanker im Browser. Das ist
eine Lesehilfe, keine Bestätigung fachlicher Bearbeitung.

Die Aufnahme hängt ausschliesslich an tatsächlichen Anhangnamen mit Rückblick,
Ausblick, Feedback oder Probezeit. Schreibweisen mit Grossbuchstaben, Umlaut,
Umschreibung oder Trennzeichen werden erkannt. Probezeit hat Vorrang, zählt aber
nur einmal. Betreff, Mailtext und Inhalt einer neutral benannten PDF lösen keine
Aufnahme aus. Ein neutral benannter Anhang einer aufgenommenen Mail wird als
weiterer Anhang geführt. Auch ein identischer Dateiinhalt darf ihm nicht den
Bearbeitungsstand eines MD-Dokuments zuweisen.

Der Outlook-Adapter liest die Namen zuerst. Bei nicht relevanten Mails lädt er
keine Anhanginhalte und liest keinen Nachrichtentext. Sicher als eingebettet
erkennbare Signaturbilder (Bilddatei, Hidden-Marker und Content-ID) werden
ausgenommen. Bei unsicherer Einbettung bleibt die Datei eine Beilage.

Mailtexte werden für die Nachsicht gespeichert. Erkennbare, separat stehende
Anreden und kurze, eindeutig erkennbare Signaturen werden nur in der Vorschau
ausgeblendet; der vollständige Text bleibt aufklappbar. Unsichere Grenzen und
zitierte Threads bleiben lesbar. Nicht lesbare Texte verweisen auf das Original.
Der Text wird als Text mit HTML-Escaping dargestellt. Er erzeugt weder eine
Klärungsaufgabe noch eine Erinnerung oder Friständerung.

## Wiederaufnahme und Datenbestand

Die additive Migration 007 ergänzt Scanprotokolle, die Zuordnung der Nachrichten
zu Scans und Textkopien. Frühere Fälle, Versandstände und Originale werden nicht
umgeschrieben. Alte Mails erhalten keine erfundenen Texte oder Scanbezüge.

Ein unterbrochener Scan behält bereits gesicherte Anhänge und Texte. Der erneute
Versuch verarbeitet die offenen Schritte. War nur das Verschieben fehlgeschlagen,
wird nur das Verschieben wiederholt. Nach erfolgreichem Verschieben wird eine
bewusst zurückgeholte Nachricht anhand der vorhandenen EntryID oder Internet-
Message-ID als bekannt erkannt und im Posteingang belassen. Der zuletzt im Scan
beobachtete Originalfundort ist in der Leseliste sichtbar.

## Abgrenzung für die Fortsetzung

Dieses Paket ist ein abgeschlossener Teil des ersten Rücklauf-Arbeitswegs.
Die automatische Weiterleitung ist noch nicht implementiert. Gemischte Mails
und Probezeitmails bleiben mit konkretem Hinweis zur manuellen Weiterbearbeitung
im Posteingang. Auch gesicherte, noch ungeklärte PDF-Eingänge werden bislang
nicht automatisch verschoben. Deren Verschiebung nach belegter Weitergabe gehört
in das Folgepaket.

Die bestehende PDF-Fachlogik einschliesslich der bisherigen Zuordnungs- und
Unterschriftenregeln wird weiterverwendet. Ihre weitergehenden Zieländerungen,
der aktuelle Word-Rückblick mit PDF-Nachforderung, gemeinsame Scans,
SAP-Änderungen und Feedbackabschluss sind noch offen.

Textbereinigung, eine zentrale Aufbewahrungsregel sowie eine direkte Aktion zum
Öffnen der Originalmail in Outlook sind noch nicht umgesetzt. Der Fundort mit
Absender, Betreff und Zeitpunkt dient aktuell zum Wiederfinden.

## Prüfung

- Neue Regressionen prüfen Dateinamen, Aufnahmegrenze, Signaturlogo,
  Nachrichtentext, HTML-Escaping, ursprüngliche Fristen, fremde PDF-Anhänge,
  unlesbaren Text, Scanfehler, Abbruch, Verschiebewiederholung und zurückgeholte
  Originale. Die Leseliste wird mit 1'001 Nachrichten und älteren Scanläufen
  geprüft.
- Bestehende Tests wurden nur dort fachlich angepasst, wo sie die frühere
  Aufnahme neutral benannter Anhänge oder die globale Sperre wegen des Mailtexts
  verlangten. Migrationszählungen berücksichtigen die zusätzliche Migration.
- Offline-Gesamtprüfung: **504 Tests und 78 Unterprüfungen erfolgreich**.
- `node --check webapp/static/mail_scan.js` und `git diff --check` erfolgreich.
- Die Oberfläche wurde über HTTP-/Templateprüfungen mit synthetischen Eingängen
  geprüft, einschliesslich Textexposition, Escaping, Dateistand und Seitennavigation.
  Eine visuelle Browserprüfung konnte hier nicht abgeschlossen werden: Der
  Cloud-Browser erreicht den lokalen Testserver nicht, die lokale Chromium-
  Installation ist unvollständig und der Browserdownload wurde verweigert.
  Die visuelle Prüfung und das tatsächliche Merken der Leseposition im Browser
  bleiben als Abnahme offen.
- Echte Outlook-/RPA-/SAP-Integration bleibt am Windows-Arbeitsplatz zu prüfen.
