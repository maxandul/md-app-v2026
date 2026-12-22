# Seitenregeln

Gilt für jede Arbeitsseite. Bausteine: Klassen in `webapp/static/app.css` (Abschnitt «Page building blocks»),
Makros in `webapp/templates/_bausteine.html`. Musterseiten: `parts/detail.html`, `returns/detail.html`.

## 1. Reihenfolge
Pfad → Titel mit Stand-Etikett → Kopfangaben (3–5) → «Zu tun» → Inhaltsblöcke (höchstens drei offen)
→ «Weitere Aktionen» (eingeklappt) → «Verlauf und Details» (eingeklappt).

```html
<section class="page-top">
  <div class="page-title"><h1>Ausblick 2027 · Lena Meier</h1>{{ state_tag('Offen · Frist 31.01.2027') }}</div>
  {{ key_facts([('Führungskraft', 'Eva Sommer'), ('Zeitraum', '01.01.2027 bis 31.12.2027')]) }}
</section>
{% call todo() %}<div class="todo__item"><h3>Eingang zuerst klären</h3><p>…</p></div>{% endcall %}
{{ nothing_to_do('Gewartet wird auf das PDF von Eva Sommer bis 31.01.2027.') }}  {# wenn nichts zu tun ist #}
<section class="block"><h2>Unterlagen und Dokumente</h2>…</section>
{% call fold('Weitere Aktionen', 'weitere-aktionen', 'Zuständige Führungskraft ändern, …') %}
  {% call action('Zuständige Führungskraft ändern', 'Name oder Personalnummer suchen.', 'aendern') %}<form>…</form>{% endcall %}
  {{ action_link('Teil entfallen lassen', 'Nimmt nur diesen Teil aus den offenen Pflichten.', url) }}
{% endcall %}
{% call fold('Verlauf und Details', 'verlauf') %}…{% endcall %}
```
**Pfad** (Zeile über dem Titel, immer mit `page_path`, nie von Hand):
- Hauptseiten des Menüs (Heute, Durchlauf, Eingänge, Personen, Auswertung und Export, Hilfe, Einrichtung,
  Administration) haben keinen Pfad; Anmeldung, Passwort und Fehlerseite ebenso nicht.
- Jede andere Seite hat genau einen: `Bereich / [Zwischenseite /] Diese Seite`. Bereich ist der Menüpunkt, der auf
  der Seite hervorgehoben ist (`area_crumb(active_nav)`), nie frei gewählt. Zwischenseite nur, wenn man sie
  erreichen kann. Diese Seite: kurzer Name («Akte», «Versand»), nicht der ganze Titel mit Personennamen.
- Kennt die Seite eine Rücksprungadresse (`back`, gefilterte Liste), steht davor «← Zurück». Führt sie nur
  auf eine Stufe des Pfads, entfällt sie.
- Keine Zeile in Grossbuchstaben (`kicker`) über dem Titel. Was sie sagte, gehört ins Stand-Etikett oder in den ersten Satz.

```html
{{ page_path([area_crumb(active_nav), ('Vorjahresziele', url_for('goal_work.index')), ('Ziele prüfen', '')], back) }}
```

«Zu tun» erscheint nur, wenn hier etwas zu entscheiden oder zu erledigen ist; sonst genau eine Zeile «Nichts zu tun.»
mit dem, worauf gewartet wird. Stand-Etikett: `state_tag(text, tone)` mit `open`, `warning`, `done`, `muted`.

## 2. Je Block
- Der Titel sagt, was man hier tut oder sieht («Unterlagen und Dokumente»), keine Aufzählung von Fällen.
- Höchstens zwei Sätze Fliesstext. Erklärungen hinter «Mehr dazu»: `{% call more_info() %}<p>…</p>{% endcall %}`.
- Technische Angaben (Pfade, Prüfsummen, Herkunft einer Prüfung) nur unter «Verlauf und Details».

## 3. Drei Textstufen
- Wichtig: `{% call important() %}…{% endcall %}` (gelber Kasten) – nur wenn eine Handlung nötig ist oder etwas schiefgehen kann.
- Normal: gewöhnlicher Text.
- Detail: `<p class="detail-text">…</p>` (grau, kleiner).

## 4. Bearbeitbar oder Anzeige
- Eingabefelder nur für Bearbeitbares; Anzeige nie als Feld, sondern als Text oder `key_facts`.
- Beschriftung über dem Feld, mit Marke: `<label>Zeitraum von {{ mark() }}<input …></label>` → «(Pflicht)»,
  `{{ mark(false) }}` → «(freiwillig)».
- Je Block höchstens ein gefüllter Hauptknopf `button button--primary`; Nebenaktionen `button button--quiet`;
  reine Navigation als Link (`<a href>`), nicht als Knopf.

## 5. Erledigtes
Listen zeigen Offenes. Erledigtes eingeklappt mit Anzahl:
`<details class="more-info"><summary>3 erledigte anzeigen</summary>…</details>`.

## 6. Rückmeldung
- Nach jedem Klick eine Meldung (`flash(text, 'success'|'error'|'info')`); `base.html` zeigt sie oben mit
  «Erledigt», «Fehler» oder «Hinweis». Liegt die Meldung ausserhalb des sichtbaren Bereichs, bleibt sie unten rechts stehen.
- Ausnahme: Folgt auf den Klick sofort ein Hinweis mit eigener Handlung an der Stelle, an der HR weiterarbeitet
  (Bedenkzeit vor der Übernahme unter «Eingänge»: «Geklärt: …», «Jetzt übernehmen», «Zurücknehmen»), ersetzt er
  die Meldung. Sein erster Satz ist `role="status"`; zwei Meldungen für denselben Klick gibt es nicht.
- Eine Bestätigung vor dem Speichern nur dort, wo sie etwas zeigt, das HR vorher nicht sah (Vorschau mit Folgen).
  Ein Häkchen «geprüft» zusätzlich zur Vorschau gibt es nicht; wo sich ein Klick nicht zurücknehmen lässt,
  gibt eine kurze Bedenkzeit mit «Zurücknehmen» die Möglichkeit dazu.
- Beim Absenden sperrt `busy.js` den geklickten Knopf («Bitte warten …»). Lange Vorgänge erhalten einen Text:
  `<form method="post" data-busy="Das Postfach wird gelesen. Das kann eine Minute dauern.">`.
- Formulare, deren Antwort eine Datei ist (Download), erhalten `data-busy="off"`.
- Öffnet ein Link einen Anker in einem eingeklappten Teil (`#aendern`), klappt `page_open.js` ihn auf.

## 6a. Aussagen über den Stand
Eine Seite darf nichts behaupten, was nicht stimmt. Drei Regeln:
- **«Nichts zu tun»** steht nur, wenn wirklich nichts fehlt – weder ein Entscheid von HR noch ein
  Schritt der App, der noch aussteht (z. B. ein Versand an die neue Führungskraft).
- **Eine Zahl neben «offen», «zu tun» oder «zu entscheiden»** zählt nur, was HR in der App tun muss.
  Was auf eine Führungskraft wartet, heisst «wartet» oder «nachgefordert»; was nur im SAP lösbar ist,
  heisst «im SAP nachtragen». Beides steht getrennt und zählt nicht mit. Dieselbe Sache hat auf jeder
  Seite dieselbe Zahl.
- **Eine Ergebnis-Meldung** nennt, was als Nächstes ansteht, mit Link dorthin – oder sagt
  ausdrücklich, dass nichts ansteht. Sie nennt Knöpfe mit der Beschriftung, die auf der Seite steht.

## 7. Sprache
- Du-Form, kurze Sätze, HR-Wörter statt Systemwörter («Automatisch übernommen, nicht von HR gegengelesen»).
- Schweizer Schreibweise: kein ß, immer ss; Umlaute ä, ö, ü normal schreiben.
- Nicht «SAP-Export»: eingehend «Stammdaten-Datei aus SAP», ausgehend «SAP-Datei».
- Nicht «Fassung»: je nach Sinn «Version» oder «Dokument».
- «Scan» heisst nur das eingescannte Papier. Das Postfach wird «gelesen»; ein Lauf heisst «Durchgang».
- «Stammdaten-Abgleich» und «Stammdaten aus SAP», nicht «SAP-Abgleich» oder «SAP-Daten».
- Nicht «Stapel»: «Erinnerungen an N Führungskräfte», «Versand der Nachforderungen».
- Ein Anliegen oder ein Rückblick ist «erledigt»; «abgeschlossen» wird nur der Durchlauf.
- Weitere ersetzte Begriffe: `REPLACED` in `tests/test_terms.py`.

## 8. Kapitelleiste
«Auf dieser Seite» (`page_chapters.js`) erscheint nur auf Hilfe und Einrichtung (`data-chapters="on"`).
Arbeitsseiten werden stattdessen nach diesen Regeln kurz gehalten.
