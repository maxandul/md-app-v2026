# Paket 3: Word-Rückblick, PDF und Erinnerung

Stand: 7. Dezember 2026. Basis: Paket 2 (`99a70b7`) auf
`feat/md-postfach-weitergabe-probezeit`. Dieses Paket liegt auf
`feat/md-word-rueckblick-pdf`. Die Pakete sind noch nicht in `main`.

## Ergebnis für HR

Unter **Eingänge → PDFs oder Word-Rückblicke hinzufügen** lassen sich auch
Word-Rückblicke einlesen. Dieselbe Verarbeitung wird im Postfachscan verwendet.
Word wird als Original gesichert und bei eindeutiger Person, Anstellung,
Zeitraum und Anlass einem bestehenden Rückblick zugeordnet. Der Dateiname
bestimmt keine Person. Mehrdeutige oder widersprüchliche Angaben verlangen eine
begründete manuelle Zuordnung unter **Word-Rückblicke**; der Eingang bleibt
dort mit Original und erkannten Angaben auffindbar. Die Auswahl zeigt Namen,
OE, Anstellung, Zeitraum und verantwortliche Führungskraft.

Der Filter **Nur Word eingegangen – PDF ausstehend** in der Gesprächsübersicht
führt direkt zur Sammelauswahl für Erinnerungen. Personenübersichten und
Gesprächsaufträge zeigen denselben Stand. Die Abschlussübersicht weist diese
fehlenden PDFs und Word-Eingänge ohne Zuordnung gesondert aus. Ein neuer
Word-Eingang verändert die Grundlage einer bereits geöffneten Abschlussprüfung.

Die persönliche Erinnerungsmail bestätigt die vorhandene Word-Datei und verlangt
ausdrücklich das fehlende Rückblick-PDF. Fehlende Rückblicke, Ausblicke und
unterschriebene Scans stehen in eigenen Abschnitten. Ein bereits übernommener
Rückblick wird nur wegen des tatsächlich fehlenden Scans erinnert. Das Datum
der letzten bestätigten Erinnerung steht je Gesprächsteil in der Übersicht;
die Erstellung eines Entwurfs aktualisiert es nicht.

Ein zugeordnetes PDF beendet die PDF-Nachforderung. Word zuerst, PDF zuerst,
beide gemeinsam sowie Wiederholungen über den anderen Eingangskanal ergeben
denselben Stand. Identische Word-Originale werden anhand ihrer Prüfsumme einmal
gesichert. Zusätzliche Word-Dateien erzeugen keine offiziellen Dokumente,
SAP-Zeilen oder Roboterkopien. Word kann den PDF-Rücklauf nicht bestätigen und
ändert keine Rücklaufpflicht. Alte Word-Ausblicke bleiben über den bestehenden
Zielworkflow verwendbar. Rückblicke werden dort abgewiesen bzw. beim Upload
als Word-Vorläufer zum Eingang geleitet.

## Technik und Grenzen

- Additive Migration `009_word_returns.sql`: Original, Prüfsumme, erkannte
  Angaben, Zuordnung und Entscheidungsnotiz. Frühere Migrationen bleiben
  unverändert. Ein Neustart erhält die Originale und Zuordnung.
- Unterstützt werden `.docx` und `.docm`; Makros werden nicht ausgeführt.
  Erkennung und Datumszuordnung verwenden die vorhandenen Formularparser und
  die getaggten Word-Felder. Unbekannte oder unlesbare Angaben sind kein
  Anlass für eine automatische Zuordnung.
- Manuelle Zuordnung verlangt CSRF und eine Begründung, wird protokolliert und
  kann eine inzwischen erfolgte Zuordnung nicht überschreiben. Originale lassen
  sich über die geschützten Eingangsseiten herunterladen.
- Ein Intranet-Rückblick ohne bestehenden Auftrag erhält in diesem Paket noch
  keinen neuen Fall. Er bleibt zur Zuordnung offen; die fachliche Erweiterung
  ist Aufgabe des nächsten Pakets.
- Bereits vor diesem Paket als Zielquelle gespeicherte Altbestände werden
  nicht ungeprüft gelöscht oder umgebucht.
- Die bisherige Auswahl überfälliger Pflichten und der Umgang mit offenen
  PDF-Prüfungen bleiben bestehen. Eine allgemeinere Lockerung dieser Regeln
  gehört zur Rücklaufzuordnung. Outlook und PDF-Automatik behalten ihre
  bisherige Konfiguration.

## Prüfung und Übergabe

Synthetische Tests prüfen beide Eingangswege, Word/PDF-Reihenfolgen, Wiederholung,
offene Zuordnungen und CSRF, die echte getaggte Rückblickvorlage, die persönliche
PDF-Nachforderung, anschliessende Scan-Nachforderung und alte Word-Ausblicke.
Die bestehenden Prüfungen für Migration, Versand, Rücklauf, Abschluss und
Zielnachreichung sind Teil der Gesamtprüfung.

Ergebnis: **529 Tests und 82 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`.
Auch `python -m compileall -q webapp` und `git diff --check` sind erfolgreich.

Eine visuelle Browserabnahme ist offen: Der vorhandene Chromium-Starter
verweist auf die fehlende Datei `/usr/lib/chromium/chromium`. Flask-HTTP und die
gerenderten Templates wurden mit fiktiven Personen geprüft. Echte Word-Formulare,
Windows-/Outlook-COM, S/MIME und RPA sind weiterhin am Arbeitsplatz abzunehmen.

Nächster Arbeitsweg: **Rücklaufzuordnung und Nachweise**, siehe
[Einstieg und Folgeauftrag](START_HIER_MD_App_2026.md).
