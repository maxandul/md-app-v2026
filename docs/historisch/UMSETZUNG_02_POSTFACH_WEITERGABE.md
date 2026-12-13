# Paket 2: Weitergabe ans HR-Postfach und Probezeit

Stand: 6. Dezember 2026. Ausgangspunkt: Paket 1, Commit `7341f9c` auf
`feat/md-ruecklauf-scanprotokoll` (Draft-PR #29). Dieses Paket liegt auf
`feat/md-postfach-weitergabe-probezeit` und ist für die Prüfung gegen den
Paket-1-Zweig vorgesehen. Beide Pakete sind noch nicht in `main`.
Aktueller Folgeauftrag: [Einstieg für die Umsetzung](START_HIER_MD_App_2026.md).

## Ergebnis für die Bedienung

Nach dem Scan sind Mailablage und Dokumentprüfung voneinander unabhängig.
Ein gesichertes PDF darf zur fachlichen Prüfung offen bleiben, während die
Originalmail nach der nötigen Weitergabe in den MD-Ordner verschoben wird.
Der Nachrichtentext bleibt in der Leseliste. Er löst keine Aufgabe aus und
verändert keine Frist.

Für Probezeitunterlagen und weitere Beilagen erstellt die App pro Originalmail
eine Hinweismail ans konfigurierte HR-Postfach. Die Weiterleitung enthält nur
die betreffenden Originalanhänge. Reguläre MD-Anhänge und eingebettete Logos
werden entfernt. Absender, Originalbetreff und Eingangszeit stehen im Hinweis.
Jede Probezeitdatei erhält ihren eigenen Auftrag und den tatsächlich belegten
Stand der Roboterübergabe. Die anderen Beilagen erhalten einen Prüfauftrag.

Die automatische PDF-Verarbeitung akzeptiert Ja und Nein beim Anstellungsentscheid.
Ein fehlender oder nicht eindeutig lesbarer Entscheid verhindert die automatische
Roboterübergabe. Der externe Probezeitauftrag wird dennoch übermittelt. Bei
unklarer bzw. unterbrochener Roboterübergabe behauptet die Mail keine Ablage.
Der vorhandene Nachweis einer identischen Datei wird wiederverwendet.

Ein im Formular erkannter Widerspruch zwischen Mitarbeitendenname und PN wird
vor der automatischen Datenübernahme blockiert. Bei einem Probezeitrückblick
werden Formular, konkrete Angaben und alle weiteren Befunde an die
Postfachbetreuung übergeben. Erst nach belegter Weitergabe wird dieser Eingang
aus den offenen PDF-Aufgaben genommen. Es entsteht kein zugeordneter Fall und
keine Dossierkopie. Die App bietet anschliessend eine lesbare Abschlussansicht
und einen eigenen Verlaufsfilter «Ans HR-Postfach übergeben»; ein Wiederöffnen
oder Bestätigen als regulärer Rücklauf ist gesperrt. Eine erneut hochgeladene
identische Datei findet denselben abgeschlossenen Eingang wieder.
Beim regulären Rückblick bleibt der Widerspruch zur Entscheidung in der App.

## Unterbruch und Wiederaufnahme

Die additive Migration `008_mail_forwards.sql` speichert Hinweismail,
Anhangmanifest, Versandreservierung und externe Probezeitübergaben. Bestehende
Originale und Nachweise werden erhalten; ältere Datenbanken bleiben über die
bisherigen Dienste lesbar. Der normale App-Start installiert die neue Migration.

| Stand | Fortsetzung |
|---|---|
| Fehler sicher vor `Send` | Hinweis und Original bleiben sichtbar. «Weitergabe erneut versuchen» startet einen neuen Scan und verwendet die gesicherten Dokumente weiter. |
| Versandaufruf begonnen, Ausgang unklar; oder Abbruch vor Datenbankabschluss | Die gespeicherte Reservierung verhindert einen zweiten Versand. HR prüft in Outlook, dokumentiert das Ergebnis und bestätigt entweder die Übergabe oder die sicher nicht erfolgte Übergabe. |
| Manuelle Weitergabe in Outlook | HR bestätigt alle genannten Aufträge und Anhänge mit einer Notiz und dem geprüften Outlook-Stand. Erst dann kann das Original verschoben werden. |
| Hinweismail übergeben, Verschieben fehlgeschlagen | Nur das Verschieben wird wiederholt. Keine erneute Hinweismail, PDF-Übernahme oder Roboterkopie. |
| Bereits verschobenes Original bewusst zurückgeholt | Bleibt gemäss Paket 1 im Posteingang. |

Im Postfach und bei den Mailtexten stehen Versandstand, gespeicherter Hinweis
und die passenden Aktionen. Die Bestätigung prüft den CSRF-Wert und verwendet
dieselbe Postfachsperre wie der Scan. Während einer reservierten externen
Probezeitweitergabe ist die konkurrierende PDF-Bestätigung gesperrt.
Outlook wird vor dem Weiterleiten nochmals auf Namen und Prüfsummen der
Originalanhänge geprüft. Eine eigene MAPI-Eigenschaft und ein Internetheader
kennzeichnen die erzeugte Hinweismail, damit sie nicht wieder aufgenommen wird.
Die Übernahme durch Outlook ist kein Zustellnachweis und kein Nachweis der
abgeschlossenen Ablage im Personaldossier.

## Konfiguration und bewusste Paketgrenzen

- Die Zieladresse der Hinweismail ist `HR_MAILBOX_EMAIL`; `OUTLOOK_MAILBOX_NAME`
  bestimmt das zu lesende Postfach. Eine fehlende Adresse ergibt einen sichtbaren
  Fehler vor dem Versand. Die Weiterleitung wird S/MIME-markiert und vor dem
  Versand auf das gespeicherte Verschlüsselungsflag geprüft.
- Die bestehende PDF-Automatik bleibt standardmässig ausgeschaltet. Mit
  `HR_RETURN_AUTOMATION` aktiv führt der vorhandene validierte Import auch die
  Probezeitablage aus. Ohne Automatik nennt der Hinweis die offene Dokumentprüfung.
- Der neue Namensvergleich verwendet zuverlässig gelesene, beschriftete
  `Name: … PN:`-Angaben. Er prüft keinen OCR-Text als bestätigte Identität.
  Weitere Kopfvarianten und allgemeinere Identitätsauflösung gehören zum
  folgenden Paket zur Rücklaufzuordnung.
- Die bestehende konservative Automatik verlangt weiterhin eine Anstellung,
  einen passenden offenen Fall, passende Führungskraft und genaue Perioden.
  Die Lockerung für eindeutig auflösbare Mehrfachanstellungen, historische
  Zuständigkeiten und Intranet-Fälle ist noch offen. Solche Fälle bleiben in
  der App; die Hinweismail benennt den Grund.
- Aktueller Word-Rückblick mit PDF-Nachforderung, gemeinsame Scans,
  Erinnerungsanpassungen, SAP-Regeln und Feedbackabschluss sind nicht Teil
  dieses Pakets. Die Fachgrundlage bleibt dafür massgebend.

## Prüfung und noch nötige Abnahme

Die Offline-Prüfung deckt reguläre Dokumente plus Beilage, mehrere
Probezeitdateien mit unterschiedlichen Ablageständen, gültiges Ja und Nein,
fehlenden Entscheid, Name/PN-Widerspruch bei Probezeit und regulärem Rückblick,
fehlgeschlagene und manuell übernommene Weitergabe, ungewissen Versand,
Abbruch nach Outlook-Übergabe, Verschiebefehler, wiederholten Scan und erneuten
Upload derselben Datei ab. Originalzahl, offene PDF-Aufgaben, Roboterkopien,
Weiterleitungsaufrufe und HTTP-Ansichten werden dabei gemeinsam geprüft.
Die COM-Vertragsprüfungen prüfen Anhangselektion, Unverändertheit des Originals,
Prüfsummen, Verschlüsselungsmarkierung, Scan-Ausschluss und Fehler vor/nach Send.

Gesamtprüfung: **521 Tests und 80 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`. Nach der zusätzlichen
Aktion zur dokumentierten manuellen Weitergabe wurden deren Regression und
die betroffenen Weitergabe-/COM-Tests erneut geprüft: **19 Tests und zwei
Unterprüfungen erfolgreich**. `python -m compileall -q webapp` und
`git diff --check` sind ebenfalls erfolgreich.

Die Bedienwege sind mit fiktiven Daten über Flask-HTTP und gerenderte Templates
geprüft. Eine visuelle Browserabnahme bleibt offen: Das vorhandene
Chromium-Startskript verweist auf eine fehlende Browserdatei; auch der
Playwright-Browsercache enthält keine Installation. Paket 1 dokumentiert die
fehlende Erreichbarkeit des lokalen Servers aus dem Cloud-Browser.

Am Windows-Arbeitsplatz weiterhin separat prüfen: tatsächliches `Forward()`
mit S/MIME-Originalen, Erhalt der ausgewählten Anhänge, Berechtigungen im
HR-Postfach, Send-/Empfangsverhalten und Marker-Erhalt nach Transport,
Verschieben sowie produktiver RPA-Ordner. Kein Offline-Test ersetzt diese
Integrationsabnahme. Vor einem Einsatz müssen die nicht standardmässigen
Kopfvarianten der verwendeten echten Formulare mit fiktiven Daten geprüft werden.
