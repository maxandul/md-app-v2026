# Paket 11: Importlücken und Integration für die App-Abnahme

Stand: 8. Dezember 2026. Basis: Restabnahme/Releaseplanung `8e9cda8`, PR #39.
Arbeitszweig `feat/md-importluecken-release`. Der Nutzer beauftragt ausdrücklich:
beide Importlücken schliessen, testen, committen, pushen und anschliessend den
gesamten Stand nach main mergen, um mit seinem vorhandenen Durchlauf zu testen.
Das ist eine Mergefreigabe zur Arbeitsplatzabnahme, kein Nachweis einer bereits
abgeschlossenen visuellen oder externen Abnahme.

## I1: Unsichere Zusatztexte

Das validierte Formularprofil `word-md-2026-v3` trennt erkannte Textprobleme von
fachlichen Sperrgründen. Mehrfach gelesene Freitextfelder, nicht eindeutig
zugeordnete Fortsetzungen und erkennbare Ersatzzeichen führen zu Warnungen und
`unavailable_content` im bestehenden JSON-Nachweis. Betroffene Texte werden nicht
als verlässlich übernommene Inhalte gespeichert. Rohtext und unverändertes PDF
bleiben für eine Nachsicht erhalten.

Ein ansonsten eindeutiges Formular kann bei aktiver PDF-Automatik weiterlaufen:
Rücklaufstatus, SAP-Bereitschaft und gegebenenfalls Roboterbereitstellung bleiben
unabhängig von unlesbaren Auswertungstexten. D/E wartet weiterhin auf die
getrennte Unterschriftenprüfung. Die Rücklaufansicht nennt die Textwarnungen.

Ein eindeutig betroffenes Freitextfeld wird einzeln als unbekannt behandelt.
Bei einer nicht zuordenbaren Fortsetzung bleibt die grössere möglicherweise
betroffene Text-/Kompetenzgrundlage unbekannt. Die Auswertung weist sie nicht als
leere Antwort, null Kompetenzen oder null Wörter aus. Lesbare leere Felder bleiben
weiterhin echte Nullwerte. Bei unsicheren Ausblickzielen entsteht keine scheinbar
leere neue Zielquelle für spätere Vorlagen. Die Prüfung des Rücklauf-PDFs und die
Auswertung können daher unterschiedliche Vollständigkeit haben.

Widersprüche zur Durchführung, zur Nichtdurchführungsbegründung, zu Bewilligungen
oder zum gewünschten Gespräch bleiben Sperrgründe. Unsichere Inhalte bei einer
Nichtdurchführung werden zuerst manuell geklärt. Ein fehlendes Formularprofil,
fehlende Seiten, Bildscans und widersprüchliche Identitäten werden nicht durch
eine Textwarnung freigegeben.

## I2: Periodenfehler schon beim Import verarbeiten

Der Parser erhält Von- und Bis-Angaben unabhängig voneinander samt gedrucktem
Original. Ein unlesbarer Beginn verwirft nicht länger das lesbare Ende.
Für einen regulären Rückblick muss genau ein Beurteilungsjahr erkennbar sein;
auch ein lesbares Jahr in einem ungültigen Datum kann diese Grundlage liefern.
Verschiedene Jahre bzw. ein ganz unbekanntes Jahr bleiben zu klären. Weder das
heutige Datum noch ein beliebiger jüngster Durchlauf ersetzt das Beurteilungsjahr.

Für jede mögliche Anstellung wird die gültige Jahresperiode aus Eintritt und
Austritt bestimmt. Fehlende oder unlesbare Grenzen werden ergänzt, zu frühe bzw.
zu späte Grenzen begrenzt und vertauschte Grenzen auf die ganze zulässige Periode
gesetzt. Gültige Teilperioden bleiben erhalten. Erst ein eindeutig passender
Gesprächsteil und eine passende Führungskraft erlauben die automatische Übernahme.
Fehlende Anstellungsgrundlagen dürfen eine mögliche zweite Zuordnung nicht
scheinbar ausschliessen. Mehrere passende Teile, widersprechende Führungskräfte,
entfallene Aufträge und konkurrierende Rückläufe bleiben zur Klärung offen.

Auch ein Rücklauf ohne bisherigen Auftrag kann bei eindeutiger Anstellung und
belegter Führungslinie normalisiert werden. Er erzeugt nur den eingegangenen
Rückblick, keinen zusätzlichen Ausblick und keinen Versandauftrag.

Die übernommenen Werte werden gegen Jahr und Anstellung validiert. Änderungen
stehen in `period_normalization` und `filled_fields`, die Originalextraktion wird
nicht überschrieben. Die Rücklaufansicht zeigt Original und verwendeten Wert.
Der SAP-Export berücksichtigt diesen Herkunftsnachweis und erhält die ursprüngliche
fehlerhafte Angabe in seiner Zeilen-Evidenz. Eine spätere explizite Fachdatenkorrektur
hat Vorrang vor einem früher eingesetzten Wert. Eingesetzte Gesprächsdaten bleiben
wie bisher aus den tatsächlichen Terminverteilungen ausgeschlossen.

## Prüfungen

18 neue Prüfungen in `tests/test_import_gaps.py` verwenden vollständige synthetische
PDFs, darunter echte zusätzliche Textfelder und ein eingebettetes Unicode-Zeichen
für unlesbaren Text. Abgedeckt sind:

- Einzelne doppelte Freitextfelder und unbekannte Fortsetzungen, Wort-/Kompetenz-
  auswertung, unveränderte Originale, Rücklaufansicht und SAP-Bereitschaft.
- Unsichere Ausblickziele ohne künstliche Nullwerte oder neue leere Zielquelle.
- Unlesbarer Beginn bei lesbarem Ende, Teilperiode, Eintritt/Austritt, ungültiges
  Datum, fehlendes Ende und vertauschte Daten bis zur gespeicherten SAP-Zeile.
- D/E mit weiterhin nötigem Scan, Mehrdeutigkeit, fehlendes Jahr/Eintrittsdatum,
  fehlende Beurteilung, Identitäts- und Protokollwidersprüche.
- Konkurrierender offener Rücklauf trotz unterschiedlicher fehlerhafter
  Periodenangaben; keine Umgehung durch Normalisierung.
- Upload und anschliessender Postfacheingang ohne zweite Dokumentfassung oder
  erneute Roboterkopie; ausgeschaltete Automatik bleibt ausgeschaltet.
- Rücklauf ohne Versandauftrag mit genau einem neuen Rückblickteil.

Bestehende Zuordnungs-, Formular-, SAP-, Auswertungs-, Migrations- und
Wiederherstellungsprüfungen werden mit dem kumulierten Stand ausgeführt.
GitHub prüft zusätzlich Windows-Installation/Start, Word-ZIPs, JavaScript und die
synthetische Browserauswahl. Die tatsächlichen Ergebnisse und der getestete
Commit stehen im kumulierten Integrations-PR gegen main.

Keine neue Migration: Alle neuen Nachweise verwenden bestehende JSON-Felder.
Vorhandene Belege mit früherem Formularprofil werden nicht umgeschrieben oder
automatisch erneut verarbeitet. Die PDF-Automatik wird nicht ungefragt aktiviert.

## Nächster Schritt am Arbeitsplatz

Vor dem Update die bisherige App beenden und Programmstand, Datenbank, lokale
Konfiguration, eigene Word-Vorlagen und gespeicherte Originale sichern. Die neue
Version verwendet den bestehenden Durchlauf. Beim Start werden gegebenenfalls
die Migrationen 007–014 ergänzt; es gibt weiterhin insgesamt 14 Migrationen.
Vor dem ersten echten Scan/Versand den vorhandenen Fall- und Dokumentbestand
prüfen. Der [Arbeitsplatzplan](ABNAHME_ARBEITSPLATZ_MD_APP_2026.md) bleibt offen;
seine Eingangsvarianten I1/I2 sind nun implementierte Abnahmeszenarien.

Ein Rückfall stellt bisherigen Code und passenden Datenstand gemeinsam wieder
her. Bereits extern verarbeitete Mails, Roboterdateien und SAP-Zeilen werden
dadurch nicht zurückgenommen. Den tatsächlichen externen Stand vor einer
Wiederaufnahme abgleichen; Details im [Releaseplan](RELEASEPLAN_MD_APP_2026.md).
