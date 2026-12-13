# Paket 7: Probezeitunterlagen auf Anfrage und Fallführung

Stand: 7. Dezember 2026. Basis: Paket 6 auf `feat/md-versandetappen`.
Der freigegebene lokale Commit `6c16e96` wurde über die GitHub-Anbindung als
`bc28e1c` veröffentlicht. Der Dateibaum ist identisch:
`d3833265204e3256ba9b532d9e5942a707bbc637`. Draft-PR #33 betrifft nur Paket 6.
Arbeitszweig für dieses Paket: `feat/md-probezeitanfrage`.
Pakete 1 bis 7 bauen aufeinander auf und sind noch nicht in `main`.

## Arbeitsweg für HR

Aus der Personensicht beim offenen Ausblick oder aus einem Gesprächsteil führt
**Probezeitunterlagen auf Anfrage vorbereiten** in einen eigenen Vorgang. Das
Öffnen erzeugt weder Aufträge noch Dateien oder Erinnerungen. HR hält die Anfrage
der Führungskraft mit Datum und Begründung fest, prüft die gewählte Anstellung,
den Empfänger und die Formular-OE sowie die Fristen.

Der Vorschlag für den Probezeitrückblick reicht vom Eintritt bis zum Probezeitende
in dieser Anstellung. Bei Probezeitende vor dem 30. Juni wird ein Ausblick fürs
Restjahr vorgeschlagen, sofern nach dem Probezeitende noch Anstellungszeit im
selben Jahr verbleibt. Der Vorschlag beginnt am Folgetag des Probezeitendes und
endet am Jahresende oder am früheren Austritt. HR kann den Ausblick ausdrücklich
nicht verlangen oder begründet abweichend mitgeben. Der Zeitraum bleibt innerhalb
der Anstellung, nach dem Probezeitende und im selben Restjahr. Fehlende Daten
verlangen eine konkrete Eingabe. Anfragedatum und Einreichefristen werden geprüft.

Die Vorschau zeigt genau die beiden vorgesehenen Teile oder nur den
Probezeitrückblick, die Zeiträume, Fristen, Formular-OE und den gemeinsamen
Empfänger. Bestehende Jahresaufträge bleiben separat sichtbar und unverändert.
Wenn ein Jahresauftrag nach geänderten Stammdaten zeitlich nicht mehr auflösbar
ist, wird dies ausdrücklich angezeigt. Die Probezeitanfrage schreibt diesen
Altauftrag nicht um und kann trotzdem die eindeutig ausgewählten neuen Teile
vorbereiten.

Nach bestätigter Vorschau entstehen die passenden Aufträge und genau ein
Versandpaket in derselben Transaktion. Die gespeicherte Ergebnisansicht führt
zu den Unterlagen und zur gemeinsamen Outlook-Nachricht. Sie verwendet den
bestehenden Versandweg mit Verschlüsselungsprüfung, eigenem Versandstand und
Wiederaufnahme. Die Begleitmail nennt Namen, beide Zeiträume und die jeweilige
Einreichefrist. Die übliche Schwelle für Einzelanhänge und ZIP gilt weiterhin;
Reflexion und Feedback werden nach den bestehenden Zuordnungsregeln beigefügt.
Ein Outlook-Entwurf bestätigt noch keinen tatsächlichen Versand.

## Bestehende Fälle, Entscheide und Wiederaufnahme

- Ein passender, noch unbearbeiteter Probezeit- oder Restjahr-Auftrag wird
  weiterverwendet. Empfänger, Formular-OE, Zeitraum und Frist müssen passen.
  Abweichende oder mehrere bestehende Aufträge führen zur konkreten Fallprüfung.
- Bereits erzeugte, offene oder versendete Unterlagen werden nicht durch neue
  blanke Dateien ersetzt. HR öffnet den vorhandenen Versand. Ein eingegangener
  oder ungeklärter Rücklauf verlangt die Eingangsbearbeitung; der nachträgliche
  Restjahr-Entscheid aus Paket 5 bleibt ein eigener Arbeitsweg.
- Der Jahresdialog und der ursprüngliche Fall behalten ihre Daten, Aufträge,
  Dokumente und Versandnachweise. Eine neue Gesprächsverantwortung verändert
  die aktuelle Berichtslinie nicht. Bei unterschiedlichem Jahresbezug erhält
  der Probezeitvorgang den Durchlauf des tatsächlichen Probezeit-Endjahrs.
- Wiederholtes Bestätigen derselben Vorschau liefert den vorhandenen Vorgang.
  Eine spätere Anfrage für dieselbe Probezeit führt zur gespeicherten Anfrage.
  Auch ein anderer Ausgangsfall derselben Anstellung erzeugt keinen Doppelauftrag.
- Nach dem Verwerfen einer unbenutzten Ausgabe oder dem geprüften Abbruch eines
  Outlook-Entwurfs kann HR die vorhandenen Aufträge erneut gemeinsam bereitstellen.
  Die Vorschau prüft ihre aktuellen Werte. Frühere Dateien und Vorgänge bleiben
  erhalten; es entstehen keine weiteren Gesprächsteile. Zwischenzeitliche
  Rückläufe, anderweitige Reservierungen oder getrennte Empfänger blockieren
  eine unpassende gemeinsame Neubereitstellung.
- Ein bei der Anfrage ausdrücklich nicht verlangter Restjahr-Ausblick erzeugt
  nach Eingang des Probezeitrückblicks keine neue automatische Entscheidungsaufgabe.
  Nach dem Eingang kann HR trotzdem bewusst eine spätere Nachforderung nach
  Paket 5 auslösen. Ein bereits mitgegebener Ausblick wird dort als bestehender
  Auftrag erkannt.

## Verbleibende Fallführung und Technik

Die Fallansicht zeigt bekannte Eintritts-, Probezeit- und Austrittsdaten und
führt zu den vorhandenen Teiländerungen und Pflichtentscheiden. Bei einem
Übertritt muss HR das wirksame Datum und die Verantwortung bestätigen. Der
Rückblick kann bei der bisherigen Führungskraft bleiben, während ausschliesslich
der Ausblick zur neuen Führungskraft wechselt. Der Einzelversand enthält dann
genau den neuen Ausblick und genau einen Empfänger. Ein neuer SAP-Stichtag liefert
kein erfundenes Übertrittsdatum und überschreibt keine bestätigte Teilzuständigkeit.
Der bestehende Wegfallvorschlag bei Austritt im ersten Halbjahr des Folgejahrs
bleibt eine ausdrückliche Entscheidung und verändert beim Lesen keine Pflicht.

Die additive Migration `012_probation_requests.sql` speichert Anfrage,
zugehörige Gesprächsteile, Paket und Begründung und erweitert die abgeleitete
Restjahr-Vorschlagsansicht um den bereits getroffenen Anfrageentscheid. Frühere
Migrationen und ihre Prüfsummen bleiben unverändert. Anfrage und Neubereitstellung
werden protokolliert. Die Vorschau ist signiert, eine Stunde gültig und an Sitzung
und Fall bzw. Anfrage gebunden. Vor dem Schreiben werden Stammdaten, bestehende
Aufträge, Eingänge, Versandstände und Vorlagen erneut geprüft. Erzeugung und
Speicherung verwenden die gemeinsame Prozesssperre und eine Datenbanktransaktion.
Ein Fehler entfernt die unvollständigen Dateien und nimmt alle neuen Aufträge
zurück. Die Etappenerzeugung aus Paket 6 verwendet denselben Dateischreibweg.

## Prüfung und Grenzen

24 neue Prüfungen mit fiktiven Personen behandeln den gemeinsamen Versand mit
Fristen und Einzelanhängen, nur Probezeitrückblick, Juni-Grenze und HR-Abweichung,
fehlende Daten, Austritt, vorhandene Aufträge, Jahreswechsel und eigenes
Probezeit-Endjahr. Weitere Prüffälle decken PDF-Rücklauf und anschliessenden
Ausblickentscheid, den bewussten Wegfall, erneuten SAP-Import, bestätigte
Teilzuständigkeiten, Wiederholung, CSRF und Sitzung, geänderte Vorlagen,
Transaktionsrücknahme sowie Neubereitstellung nach verworfener Zustellung ab.
Der Übertritt wird bis zur einzelnen Ausblickdatei an die neue Führungskraft
geprüft; der Rückblick bleibt unverändert bei der bisherigen Führungskraft.

Gesamtprüfung: **608 Tests und 92 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`. Alle **11 JavaScript-
Prüfungen**, `python -m compileall -q webapp` und `git diff --check` sind erfolgreich.
Die gerenderten HTTP-Seiten und der Outlook-Testadapter sind geprüft. Die visuelle
Browserabnahme bleibt offen, weil die eigentliche lokale Chromium-Binärdatei fehlt.
Auch echte Windows-/Outlook-/S/MIME-/RPA-Abnahme bleibt am Arbeitsplatz erforderlich.
Die isolierte Übungs-App wurde nicht für diese neuen Endpunkte freigeschaltet.

**Grenzen:** Der Einstieg verwendet einen bestehenden aktiven Fall als eindeutigen
Anstellungsbezug. Für eine Anstellung ohne Fall bleibt die vorhandene manuelle
Ereignisanlage verfügbar. Ein ungeklärter oder zeitlich widersprüchlicher
Probezeitauftrag wird zuerst geklärt. Die allgemeine Korrektur eines bereits
ungültigen alten Jahreszeitraums ist kein neuer Automatismus dieses Pakets.
Vorschläge für sämtliche Austritts-/Eintrittskonstellationen werden nicht aus
unzureichenden historischen Daten abgeleitet. Eine gesondert protokollierte
Wegfall-Mitteilung an eine bereits informierte Führungskraft bleibt offen;
HR klärt dies im bestehenden Kontakt. Die Grenzen zu Bildscans, Freitext,
SAP-Normalisierung und Auswertung bleiben bei den Folgepaketen.

Nächstes Paket: **Jahresabschluss und Feedbacks**, siehe
[aktueller Einstieg](START_HIER_MD_App_2026.md).
