# Paket 8: Jahresabschluss und Feedbacks

Stand: 7. Dezember 2026. Basis: Paket 7 (`4659105`, Draft-PR #34),
Arbeitszweig `feat/md-jahresabschluss-feedback`. Pakete 1 bis 8 bauen aufeinander
auf und sind noch nicht in `main`.

## Fallstand nach OE und Abschluss

**Start → Jahresabschluss und Feedbacks** bietet je Durchlauf den Fallstand nach
OE, die Feedbacksammlungen und den vorhandenen dokumentierten Kampagnenabschluss.
Diese Wege bleiben verknüpft, haben aber eigene fachliche Abschlüsse.

Der Fallstand verwendet die Formular-OE jedes Gesprächsteils. Die Sortierung
führt nach OE und Namen. Ein OE-Filter wählt die passenden Fälle aus; die anderen
Teile derselben Fälle bleiben mit ihrer eigenen OE und Zuständigkeit sichtbar.
Der Filter **Fälle mit Verzicht** bezieht sich auf ein eingereichtes Formular mit
ausdrücklicher Nichtdurchführung. Ein separater HR-Wegfallentscheid wird als
«Entfallen» gezeigt und erzeugt keinen fiktiven Formularverzicht.

Je Teil stehen Name der zuständigen Führungskraft, Zeitraum, Rücklaufstatus,
Original, Frist und letzte bestätigte Erinnerung zur Verfügung. Der offene
Ausblick bleibt neben einem durch Verzicht erledigten Rückblick sichtbar. Ein
Word-Eingang erfüllt keine PDF-Pflicht. Offene Unterschriftennachweise stehen
zusätzlich zum PDF-Stand. Die Zahlen zählen je erwarteter Pflicht einmal;
Feedbacks gehören nicht in diese Quote. Bei einem OE-Filter zählen die Zahlen
nur die zu dieser OE passenden Teile; die weiteren Teile sind ausdrücklich
gekennzeichnet. Fehlerhafte alte Zeiträume bleiben sichtbar und werden nicht
stillschweigend ersetzt.

Eine Einzelaktion führt zur Erinnerungsvorschau für genau den offenen Teil.
Die Sammelaktion berücksichtigt sämtliche passenden ausstehenden PDFs über alle
Seiten, nicht nur die aktuelle Tabellenansicht. Die Auswahl ist an Sitzung und
signierte, serverseitig geprüfte IDs gebunden. Die vorhandene Erinnerungsvorschau
prüft die Fälle nochmals und zeigt Empfänger, Inhalte und Ausschlüsse. Nach
Detailbesuch bzw. Vorschau führt der Rückweg zur ursprünglichen Ansicht samt
Filtern und Seite.

Bei einer ausdrücklich gewählten Erinnerung entscheidet HR auch vor der Frist
über den Zeitpunkt. Die Mail bezeichnet diese Unterlagen als ausstehend und
behauptet keine Überfälligkeit. Ein ungeprüftes Feedback oder eine andere nicht
zuordenbare Datei blockiert diese gezielte Auswahl nicht. Ein offener Rücklauf,
der zu einer ausgewählten Person und Dokumentart passt, muss zuerst geklärt
werden. Die bisherige allgemeine Überfälligkeitsliste bleibt als solcher Einstieg
bestehen. Ein Outlook-Entwurf ist weiterhin kein bestätigter Versand.

## Feedbacks während des Durchlaufs

Die Übersicht nennt je Führungskraft insgesamt eingegangene Originale, eine
ungefähre Personenzahl, den erwarteten Umfang, bereits gebündelte Eingänge und
neu zu bündelnde Originale. Die Erwartung orientiert sich an den direkten
Berichtslinien des SAP-Stands des Durchlaufs. Eine temporäre MD-Vertretung
begründet nicht automatisch eine Feedbackerwartung für die vertretende Person.
Diese Zahlen dienen HR zur Orientierung und erzeugen keine Nachforderung.

Erkennbare Mitarbeitendennamen werden innerhalb derselben Sammlung normalisiert
und als Personenschätzung einmal gezählt. Fehlende Namen zählen als eingegangene
Rückmeldung und können mitgebündelt werden. Verschiedene Originale mit demselben
Namen bleiben erhalten. Die vorhandene Import-Deduplizierung zählt identische
Bytes einmal, auch bei anderem Dateinamen. Die Anzeige weist ausdrücklich auf
die Grenzen bei Namensgleichheit und uneinheitlicher Beschriftung hin.

- **Alle vollständigen Feedbacks bündeln und ablegen** wählt Sammlungen mit neuen
  Originalen, deren Anzahl auf Vollständigkeit hindeutet. Die Vorschau zeigt die
  Führungskräfte und den Umfang. 8/8 wird aufgenommen, 5/8 sammelt weiter.
- **Feedbacks jetzt bündeln und ablegen** bei einer Führungskraft erlaubt auch
  eine unvollständige Sammlung. Nach der Ablage von fünf Originalen bleibt das
  sechste als neuer Eingang stehen. Die nächste Bündelung enthält nur dieses
  neue Original.
- Ungeklärte Feedbacks werden separat mit einem Link zur Eingangsprüfung gezeigt.
  Sie blockieren keine andere, eindeutig zugeordnete Sammlung. Eine Veränderung
  einer nicht ausgewählten Sammlung macht eine Einzelvorschau nicht veraltet.

## Feedbacksammlung für den gesamten Durchlauf abschliessen

HR begründet den eigenen Abschluss der Feedbacksammlung und prüft eine Vorschau.
Nach Bestätigung werden die jetzt zugeordneten neuen Rückmeldungen je Führungskraft
reserviert und gebündelt, auch bei lückenhaftem Rücklauf. Dieser Entscheid gilt
für den gesamten Durchlauf, einschliesslich bisher leerer Sammlungen. Er ist vom
Kampagnenabschluss unabhängig und schliesst keine offenen Gesprächsaufträge.

Ab dieser Freigabe werden später bestätigte bzw. eindeutig zugeordnete Feedbacks
einzeln für den Roboter bereitgestellt. Sie enthalten die unveränderten Bytes
des eingereichten Originals, ohne neues Deckblatt. Das gilt auch für eine
Führungskraft ohne frühere Feedbacks und während noch offene Abschlussbündel
bereitgestellt werden. Ein erneuter Import derselben Datei erzeugt keinen
zusätzlichen Nachtrag. Alle neuen Roboterdateinamen enden unmittelbar vor `.pdf`
auf die PN der beurteilten Führungskraft; der Nachtragzusatz steht davor.
Die ältere unterstützte Feedbackbündelung erhält dieselbe Namenskorrektur.
Bereits vorhandene Dateien werden weder umbenannt noch überschrieben.

## Unterbruch und tatsächliche Übergabe

Die additive Migration `013_feedback_closure.sql` speichert Freigabevorgänge,
den durchlaufbezogenen Abschluss und getrennte Übergaben. Alte Migrationen
bleiben unverändert. Originalzuordnung, Archiv-PDF und Reservierung der neuen
Eingänge werden vor einer Roboterkopie gespeichert. Jede Führungskraft hat einen
eigenen Übergabenachweis. Ein Vorbereitungsschritt kann keinen halben externen
Stapel veröffentlichen; nach gesicherter Reservierung läuft jede Bereitstellung
separat weiter. Fehler bei der Zusammenstellung nehmen die Datenbankänderungen
zurück und entfernen die in diesem Versuch erzeugten Archivdateien.

Die Zustände sind **offen**, **Übergabeausgang prüfen**, **bereitgestellt**,
**fehlgeschlagen** und **unklar**. Ein Prozess reserviert die Veröffentlichung
vor dem ersten sichtbaren Schreibzugriff. Die Kopie erscheint vollständig und
exklusiv im Ziel; vorhandene Dateien werden nicht überschrieben. Ein Absturz
nach möglicher Veröffentlichung oder ein Dateikonflikt verlangt eine Prüfung
am tatsächlichen Roboterstand. Eine fehlende Datei im Eingangsordner allein
belegt keine fehlende Übergabe, weil der Roboter sie abgeholt haben kann.

HR kann einen nachgewiesenen Übergang dokumentieren oder ausdrücklich bestätigen,
dass keine Bereitstellung/Übernahme stattgefunden hat und erneut versucht werden
darf. Ein laufender Prozess bleibt gesperrt. Diese Klärung ist mit handelnder
Person und Begründung protokolliert. Die Wiederaufnahme kopiert bereits bestätigte
Bereitstellungen nicht erneut, auch nach dem Abholen der Datei. Das Archiv bleibt
zum Download verfügbar. Der Nachweis belegt die lokale Bereitstellung bzw. die
explizite HR-Klärung, nicht automatisch eine tatsächliche Ablage im Personaldossier.

Offene Feedbackübergaben erscheinen in der Arbeitsliste, der Übergabeübersicht
und im Kampagnenabschluss. Die Abschlussvorschau berücksichtigt ihre Zustände;
eine zwischenzeitliche Änderung macht die alte Bestätigung veraltet. Gespeicherte
Bündel sind nicht pauschal als bereits bereitgestellt beschriftet. Ein abgelegter
Feedbackeingang wird nicht als ungebündelter Eingang erneut ausgewählt.

## Prüfungen und Grenzen

22 neue Prüfungen mit fiktiven Personen behandeln 8/8 gegenüber 5/8, fünf plus
einen späteren Eingang, fehlende bzw. gleiche Namen, Wiederholungen, leere
Sammlungen und globale Freigabe. Weitere Prüfungen decken einzelne spätere
Originale, HTTP-Zuordnung, unterbrochene Stapel, bereits abgeholte Dateien,
Dateikonflikte, beschädigte Archive, veränderte Originale, Sitzung/CSRF und
externe Klärung unter Prozesssperre ab. Der OE-Fall mit Verzicht erhält seinen
offenen Ausblick und die passende Erinnerungsaktion. Die seitenübergreifende
Auswahl wird mit 30 Gesprächsteilen über zwei Seiten bis zur Erinnerungsvorschau
geprüft; zukünftige Fristen und ein passender offener Rücklauf sind eigene Fälle.

Gesamtprüfung: **630 Tests und 92 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`. Alle **11 JavaScript-
Prüfungen**, Python-Kompilierung und `git diff --check` sind erfolgreich. Nach der
abschliessenden Absicherung bei einer bereits vorhandenen Zieldatei sind die
22 neuen Prüfungen nochmals erfolgreich ausgeführt.

HTTP-Seiten und synthetische PDF-/Dateisystemabläufe sind geprüft. Die visuelle
Browserabnahme bleibt offen; die lokale Chromium-Installation war bereits in den
Vorläuferpaketen unvollständig. Windows-/Outlook-/S/MIME- und die tatsächliche
Roboter-/Dossierübernahme brauchen weiterhin die Abnahme am Arbeitsplatz.

Die neue Jahresübersicht und die Feedbacksammlung berechnen ihren Umfang aus den
aktuellen Daten und zeigen die Fälle seitenweise. Ein Lasttest des gesamten
Arbeitswegs mit mehr als 1'000 Fällen bleibt für die Gesamtbedienung vorgesehen.
Die Personenschätzung ist keine namentliche Vollständigkeitsprüfung. Automatische
Zuordnung eines unklaren Feedbackjahrs wird nicht aus dem Gesprächsdatum erfunden;
HR bestätigt weiterhin den korrekten Durchlauf am Eingang.

Die bestehenden Grenzen zu Formularvarianten, Bildscans, bestimmten Freitexten,
Wegfall-Mitteilungen und fehlenden historischen Ereignisdaten bleiben bestehen.
**SAP-Export** folgt als eigenes Paket: Unabhängigkeit vom Ausblick/Scan,
zeilenweise Ausschlussgründe, Periodennormalisierung, Herkunft von Ersatzdaten und
Korrekturexporte. Auswertungskennzahlen bleiben dem anschliessenden Paket vorbehalten.

Folgeauftrag: [aktueller Einstieg](START_HIER_MD_App_2026.md).
