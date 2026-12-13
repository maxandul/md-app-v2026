# Paket 5: Fallpflichten und Ausblick nach Probezeit entscheiden

Stand: 7. Dezember 2026. Basis: Paket 4 (`cdd529f`) auf
`feat/md-ruecklauf-zuordnung`. Arbeitszweig: `feat/md-fallpflichten-entscheidungen`.
Pakete 1 bis 5 bauen aufeinander auf und sind noch nicht in `main`.

## Ergebnis für HR

Beim Gesprächsteil steht neu **Benötigte Unterlagen entscheiden**. HR kann nur
diesen Rückblick oder Ausblick begründet entfallen lassen, ohne den ganzen
Dialog umzustellen. Eine Vorschau nennt den betroffenen Teil, den anderen
Gesprächsteil, vorhandene Dateien, Zustellungen und allfällige Sperrgründe.
Der Wegfall nimmt den Teil aus offenen Pflichten und Erinnerungen. Frühere
Dateien und bestätigte Zustellungen bleiben unverändert erhalten. Ein
Wegfallentscheid kann ausdrücklich durch eine Wiederaktivierung ersetzt werden.
Beide Entscheide bleiben mit Datum, Grund und handelnder Person protokolliert.

Ein solcher HR-Entscheid ist von einem im Rückblickformular ausdrücklich
angegebenen Gesprächsverzicht zu unterscheiden. Er erzeugt kein fiktives
Rücklaufdokument und keine Beurteilung. Die Berechnung der Verzichtsquote aus
Formularen wird dadurch nicht erweitert.

Bei bekanntem Austritt im ersten Halbjahr des Ausblickjahres zeigt der offene
reguläre Ausblick den Vorschlag **Ausblick fürs Folgejahr entfällt**. Dieser ist
auch aus der Personenprüfung im SAP-Abgleich direkt erreichbar. HR kann den
Wegfall nach Vorschau übernehmen oder den bestehenden Auftrag beibehalten und
bei Bedarf Zeitraum/Zuständigkeit anpassen. Die App streicht nichts allein
wegen des SAP-Datums. Der Rückblick bleibt ein eigener Auftrag.

Ein offener Outlook-Vorgang oder eine ungeklärte Erinnerung hält den Wegfall
zurück, bis der tatsächliche Stand geklärt ist. Bereits erhaltene oder ungeklärte
Rückläufe können nicht durch einen Wegfallentscheid verschwinden. Ein nach dem
Wegfall eingereichtes PDF wird zunächst zur Klärung gehalten. HR kann den Auftrag
auch bei diesem offenen Eingang wieder aktivieren und danach die Fachdaten
übernehmen. Die Wiederaktivierung selbst bestätigt keine PDF-Inhalte und
versendet keine Unterlagen.

## Probezeitrückblick eingegangen – über den Restjahr-Ausblick entscheiden

Für einen bereits übernommenen Probezeitrückblick mit lesbarem positivem
Anstellungsentscheid und mehr als sechs verbleibenden Monaten erscheint
**Ausblick fürs Restjahr nach Probezeit entscheiden** in der Arbeitsübersicht.
Die Grenze folgt der bestehenden Jahreslogik: Probezeitende vor dem 30. Juni;
der 30. Juni gehört zur Variante ohne zusätzlichen Restjahr-Ausblick. Der
vorgeschlagene Zeitraum beginnt am Tag nach dem Probezeitende und endet am
Jahresende, begrenzt durch einen bekannten früheren Austritt.

Der Einstieg ist ausserdem vom Probezeit-Gesprächsteil und über
**Gesprächsteile → Ausblick nach eingegangenem Probezeitrückblick entscheiden**
erreichbar. Die Liste ist seitenweise. Vor dem HR-Entscheid gibt es für diesen
Vorschlag keinen neuen Ausblickauftrag, keine Erinnerung und keinen Versand.
Die Abschlussübersicht weist offene Entscheide separat aus.

HR hat zwei Wege:

- **Nachfordern:** Führungskraft, Formular-OE, Zeitraum und Einreichefrist prüfen,
  Grund erfassen, Vorschau bestätigen. Danach entsteht genau ein eigener
  Restjahr-Ausblick vom Typ `probation_outlook`. Probezeitrückblick und
  Jahresdialog bleiben bestehen. Derselbe Weg führt direkt zu **Ausblick fürs
  Restjahr erstellen und zustellen** sowie zum Auftrag und Versandstand.
- **Für diesen Fall nicht verlangen:** Nur den Grund erfassen und die Vorschau
  bestätigen. Es entstehen weder ein Ausblickauftrag noch Dateien oder Mails.
  Der Entscheid bleibt am Probezeitfall sichtbar und kann später durch eine
  ausdrückliche Nachforderung ersetzt werden.

Ein vorhandener Ausblick derselben Anstellung mit Überschneidung im Restjahr
wird zum Weiterbearbeiten angeboten. Die App erzeugt dafür keinen zweiten
Auftrag. Ein bereits zur Prüfung vorliegendes Ausblick-PDF derselben Person und
desselben Jahres hält einen neuen Entscheid zurück. Bei einer Nachforderung
werden die vorhandenen Einzelzustellungswege verwendet: ein Ausblick als
Einzelanhang an die tatsächlich zuständige Führungskraft, mit Zeitraum und
Frist in der Begleitmail. Das Erstellen des Outlook-Entwurfs bestätigt keinen
Versand. Auch der zurückkommende Restjahr-Ausblick wird unter seinem wirklichen
Jahr für den Roboter bereitgestellt.

## Technik, Nachweise und Grenzen

- Additive Migration `011_case_requirements.sql`: fallbezogene Pflichtentscheide,
  Probezeit-Folgeentscheide und eine abgeleitete Sicht der möglichen
  Restjahr-Ausblicke. Bestehende Migrationen werden nicht verändert.
- Die vorhandenen Dokumentpflichten bleiben die massgebende Quelle. Wegfall und
  Wiederaktivierung ändern nur die gewählte Pflicht. Die Fallentscheide werden
  beim späteren Rücklauf oder SAP-Abgleich nicht durch den alten Gesamtumfang
  zurückgesetzt. Das ursprüngliche Pflichtmodell und frühere Zustellungen
  bleiben rekonstruierbar.
- Neue Vorschauen sind an Sitzung, Fall und Gesprächsteil gebunden und zeitlich
  begrenzt. Unmittelbar vor dem Speichern werden Stammdaten, Rückläufe,
  bestehende Aufträge und Versandstand erneut verglichen. Wiederholtes
  Bestätigen derselben Vorschau erzeugt keinen zweiten Vorgang.
- Die Restjahr-Anlage und der Folgeentscheid werden in derselben Transaktion
  gespeichert. Ein Fehler lässt keinen halben Auftrag zurück. Die explizite
  Teilzuständigkeit verändert nicht die aktuelle Berichtslinie aus SAP.
- Die neue Nachforderung ist unabhängig von einem früheren HR-Versand. Bei
  fehlendem oder negativem Anstellungsentscheid wird kein automatischer
  Restjahr-Vorschlag gezeigt. Solche abweichenden Fälle können weiterhin über
  die bestehende manuelle Fallarbeit geprüft werden.
- **Paketgrenze:** Auswahl und Speicherung von Versandetappen nach Bereichen und
  Führungskräften sind noch offen. Ebenso bleibt der gemeinsame Versand von
  Probezeitrückblick und Restjahr-Ausblick auf eine vorgängige Anfrage als
  eigener Arbeitsweg auszuarbeiten. Dieser Abschnitt betrifft den nachträglichen
  Entscheid nach einem eingegangenen Probezeitrückblick.
- Ein Wegfall verschickt keine Nachricht an die bereits informierte
  Führungskraft. Die Kontaktaufnahme erfolgt im üblichen HR-Kontakt. Eine
  gesondert protokollierte Wegfall-Mitteilung ist noch nicht umgesetzt.
- Nicht umgesetzt sind automatische Vorschläge für sämtliche Eintritts-,
  Austritts- und Übertrittskonstellationen. Die vorhandene Änderung je Teil mit
  Vorschau und Einzelzustellung bleibt erhalten. Aus einem SAP-Führungswechsel
  wird kein Übertrittsdatum oder Wechsel der Gesprächsverantwortung abgeleitet.
- Die Grenzen aus Paket 4 zu Formularprofilen, Bildscans, Freitextproblemen und
  SAP-Normalisierung bleiben bestehen.

## Prüfung und Übergabe

22 neue Prüfungen mit fiktiven Personen decken Wegfall nach bestätigtem Versand,
Erinnerungsauswahl, Wiederaktivierung, zwischenzeitlichen Rücklauf, SAP-Abgleich,
Sitzungsbindung/CSRF, veraltete Vorschauen und die beiden Probezeitentscheide ab.
Der vollständige Weg der Nachforderung wird bis zum einzelnen Outlook-Anhang
und zum korrekt benannten PDF-Rücklauf geprüft. Weitere Fälle prüfen einen
bestehenden überlappenden Ausblick, einen neu eintreffenden ungeklärten Ausblick,
fehlgeschlagene Anlage sowie Probezeit und Folgeauftrag in verschiedenen Jahren.

**Gesamtprüfung: 568 Tests und 81 Unterprüfungen erfolgreich** mit
`python scripts/run_tests_offline.py tests -q --tb=short`.
Auch `python -m compileall -q webapp` und `git diff --check` sind erfolgreich.

Eine visuelle Browserabnahme und die echte Windows-/Outlook-/S/MIME-/RPA-Abnahme
bleiben offen. Die lokale Chromium-Installation ist weiterhin unvollständig.
HTTP-Ansichten, gerenderte Formulare und der fiktive Outlook-Adapter wurden geprüft.

Nächstes Paket: **Versandetappen und verbleibende Fallführung**, siehe
[aktueller Einstieg](START_HIER_MD_App_2026.md).
