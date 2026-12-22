# MD-App: Stand und Plan

Stand: 13. Dezember 2026, geprüft auf `main` (`d90524c`).
Dieses Dokument ist der **einzige Einstieg** für die Weiterarbeit. Die früheren
Standanzeigen `START_HIER_MD_App_2026.md` und `RELEASEPLAN_MD_APP_2026.md` liegen seit
Phase 0 unter `docs/historisch/`; `STATUS.md` verweist nur noch hierher. Abschnitt 2
hält den Befund vom 13. Dezember fest, der Fortschritt steht in Abschnitt 4.
Die Fachregeln bleiben in
[MD_App_2026_Grundlagen.md](MD_App_2026_Grundlagen.md).

## 1. Wie geprüft wurde

- Gesamte Testsuite unter Python 3.11 mit den fixierten Abhängigkeiten ausgeführt.
- Synthetische Übungs-App gestartet und alle per Link erreichbaren Seiten gecrawlt
  (160 Seitenaufrufe, je Seite Fehler, Textmenge, Links, Buttons, Felder gemessen).
- Frische Installation als neue HR-Person von A bis Z durchgespielt: Konto, SAP-Import,
  Durchlauf, Word-Pakete, Outlook-Entwurf, Versandbestätigung, PDF-Rücklauf,
  Dossierbereitstellung, SAP-Datei, Abschluss.
- **Nicht prüfbar in dieser Umgebung:** Windows, echtes Outlook und S/MIME, echte
  Word-Vorlagen, echte PDFs und Scans, echter SAP-Export, überwachter Roboterordner.
  Outlook war durch eine Attrappe ersetzt.

## 2. Befund

### 2.1 Umfang

| Kennzahl | Wert |
|---|---|
| Python-Code `webapp` | 95 Dateien, rund 19'500 Zeilen |
| Seiten (GET) / Aktionen (nur POST) | 87 / 62 |
| Templates | 98 |
| Datenbanktabellen / Migrationen | 82 / 14 |
| Tests | 723 Python, 11 JavaScript |
| Dokumentation | 46 Dateien, rund 7'700 Zeilen |
| Commits / PRs / Remote-Branches | 141 / 44 / 47 |

### 2.2 Funktion

- **Der Hauptweg läuft technisch von A bis Z durch.** Kein Serverfehler und kein
  JavaScript-Fehler auf 160 Seitenaufrufen. 721 von 723 Tests bestehen.
- **Die CI auf `main` ist seit dem 10. Dezember rot** (drei Merges in Folge, PR #42–#44).
  Ursache: PR #43 verlangt vollständige SAP-Spalten; die synthetische Übungs-App
  (`tests/hr_sandbox.py`) liefert sie nicht. Zwei Tests schlagen fehl, und die
  Übungs-App lässt sich nicht mehr starten.
- **Rückmeldung des Auftraggebers (13.12.):** Am Arbeitsplatz funktioniert alles.
  Das Problem ist der Handaufwand: Jeder Schritt verlangt heute eine Einzelprüfung
  und Bestätigung. Bei über 2'000 eingehenden Dokumenten je Durchlauf ist das nicht leistbar.

### 2.3 Warum der Überblick verloren ging

1. **Drei Oberflächen-Generationen bestehen nebeneinander.** Das ursprüngliche Cockpit
   (`/?view=cycles`, `/dialoge`, `/cycles/…`, `/sap-export`), der Aufgabeneinstieg
   (`/start`, `/arbeit…`) und die Pakete 1–11 (Versandetappen, Jahresabschluss,
   Fallentscheide, Probezeitanfragen). Jedes Paket hat Seiten ergänzt, keines hat
   Seiten ersetzt.
2. **Dasselbe Objekt hat mehrere Seiten.** Eine Person bzw. ein Fall hat fünf
   Detailansichten. Offene Rückblicke und Ausblicke stehen in sechs verschiedenen
   Listen. Der SAP-Export hat drei Einstiege, der Versand zwei konkurrierende Wege
   auf derselben Seite.
3. **Die Dokumentation widerspricht sich.** `STATUS.md` nennt die Pakete «noch nicht
   in `main`», das README spricht von «Etappen A–F», `docs/README.md` bezeichnet das
   UX-Konzept als «noch keine implementierte Oberfläche». Pro Paket kam ein Bericht dazu.
4. **Korrekturen werden einzeln und sofort gemergt**, auch bei roter CI.

### 2.4 Bedienung

Das visuelle Design ist sauber und einheitlich. Das Problem liegt in Struktur,
Textmenge und Dichte.

| Beobachtung | Messwert / Beispiel |
|---|---|
| Aufgabenliste trennt nicht zwischen «HR muss handeln» und «wir warten» | Nach dem Versand an 5 Personen: 12 Aufgaben, davon 10 «Ausstehenden Gesprächsteil bearbeiten». Bei 1'100 Personen wären es über 2'000. |
| Erstimport erzeugt je Person eine offene «Gesprächsfolge» | 7 von 7 Personen, jede einzeln mit Begründung abzuschliessen |
| PDF-Prüfung ist ein einziges Grossformular | 132 Felder, 25 Buttons, rund 9'400 Pixel hoch. Bei sauber gelesenem PDF nötig: ein Häkchen ganz unten. |
| PDF-Automatik für eindeutige Rückläufe | Vorhanden, aber standardmässig aus und nur über eine Umgebungsvariable schaltbar |
| Gesprächsübersicht | 9 Filterfelder, 5 Auswahl-Buttons, 2 Aktionsbereiche, 3 Links je Zeile |
| Einrichtung | Nur über JSON-Dateien und Neustart. Nach der Kontoerstellung kein Hinweis, dass Vorlagen und Stammdaten fehlen. Serverpfade und JSON-Hinweise stehen auf der Versandseite. |
| Durchlauf-Phase wird von Hand gesetzt | Nach Versand, Rücklauf und SAP-Datei steht der Durchlauf weiter auf «Phase 1 von 4: Vorbereitung» |
| Datumsformate gemischt | `31.01.2027`, `2027-01-31` und `2026-12-13T10:11:43+00:00` (UTC) nebeneinander; kein gemeinsamer Formatfilter |
| Fachsprache des Datenmodells in der Oberfläche | «Gesprächsteil» 64×, «Ausgabe» 65×, «Formular-OE» 35×, «Batch» 25×, «Zielquelle» 21× |
| Textmenge | Rund 16'000 Wörter fester Oberflächentext; viele Seiten erklären dauerhaft, was eine Aktion *nicht* tut |
| Kleinere Fehler | Abschluss: «Für SAP bereite Rückblicke» verlinkt auf «Versandvorgänge prüfen». Mailvorschau zeigt `[](mailto:)` ohne Absender. «Start» bleibt im Arbeitsvorrat markiert. Hilfe bietet Entwicklerdokumente zum Download an. |

### 2.5 Code

- `webapp/routes.py` hat 2'268 Zeilen und 80 Routen.
- Sehr dichter Stil: 450 Zeilen mit mehreren Anweisungen (`;`), 626 Zeilen über
  160 Zeichen, Template-Zeilen bis 2'590 Zeichen. Änderungen sind für Menschen kaum
  prüfbar.
- Schalter `HR_GOAL_WORKFLOW` ist im Betrieb immer an, wird aber 34-mal abgefragt;
  die alte Navigation in `base.html` ist toter Code.

## 3. Zielbild

Eine HR-Person, die bei der Entwicklung nicht dabei war, erledigt jede Aufgabe ohne Hilfe.

### 3.0 Leitprinzip: Die App arbeitet, HR entscheidet nur Ausnahmen

Alles läuft ohne Einzelprüfung durch. HR sieht nur, was nicht zuordenbar oder
widersprüchlich ist. Der Rest steht in einer Ergebnistabelle, die bei Bedarf
geprüft und angepasst werden kann.

**Rückläufe.** Für jedes eingehende Dokument gibt es genau drei Ausgänge:

| Ausgang | Bedingung | Was passiert |
|---|---|---|
| **Angenommen** | Eindeutig zuordenbar. Beim Rückblick liegt die Gesamtbeurteilung vor, beim Probezeitrückblick der Entscheid zur Weiterbeschäftigung, oder es wurde ausdrücklich verzichtet. | Daten übernehmen, Ablage im Personaldossier, für die SAP-Datei vormerken. Keine Handlung von HR. |
| **Nachfordern** | Eindeutig zuordenbar, aber Gesamtbeurteilung bzw. Entscheid fehlt | Kommt auf die Nachforderungsliste. Je Führungskraft eine gemeinsame Mail, als Stapel versendbar. |
| **Zuordnen** | Nicht eindeutig zuordenbar oder widersprüchlich | Ausnahme für HR mit den möglichen Personen zur Auswahl |

- Beurteilungszeitraum und Gesprächsdatum werden ohne Rückfrage auf gültige Werte gesetzt.
- Alle übrigen Formularangaben sind Zusatz. Was sich nicht auslesen lässt, bleibt leer
  und hält nichts auf.
- Annahme für Ausblick und Feedback: Die eindeutige Zuordnung genügt.

**PDF und Scan desselben Rückblicks.** Die Reihenfolge des Eingangs spielt keine Rolle.
Ein lesbarer Scan erfüllt den Rücklauf allein, auch bei A bis C.

| Eingang | Rücklauf | Übergabe an den Roboter |
|---|---|---|
| Nur PDF | erfüllt | PDF |
| Nur Scan, lesbar | erfüllt | Scan |
| Nur Scan, nicht lesbar | HR liest A–E am Original ab (ein Feld) | Scan, nach der Eingabe |
| Zuerst PDF, später Scan | erfüllt mit dem PDF | PDF, danach der Scan zusätzlich |
| Zuerst Scan, später PDF | erfüllt mit dem Scan | nur der Scan; das PDF wird nicht übergeben |
| Beides im selben Einlesevorgang | erfüllt | nur der Scan |

- Über die Übergabe wird am Ende des Einlesevorgangs entschieden, nicht je Datei. So
  geht bei gleichzeitigem Eingang nur der Scan an den Roboter.
- Ist der Scan nicht lesbar und liegt ein PDF vor oder trifft es noch ein, liefert das PDF die Daten.
- Bei D oder E wird «Scan erforderlich» vermerkt, bis ein Scan vorliegt. Fehlt er nach
  der Frist, wird er mit der Erinnerung nachgefordert. Eine Sichtprüfung der
  Unterschriften durch HR entfällt.
- Weichen PDF und Scan in der Gesamtbeurteilung voneinander ab, ist das ein Widerspruch
  und damit eine Ausnahme.

**Stammdaten und Versand.** Gleiche Regel: Alles Eindeutige wird ohne Einzelprüfung
übernommen bzw. versendet. Angehalten wird nur, was nicht zuordenbar oder widersprüchlich
ist, zum Beispiel eine Führungskraft ohne Mailadresse oder ein Wechsel, der bereits
versendete Unterlagen betrifft.

**Darstellung.** Jede Seite hat höchstens drei Zonen in fester Reihenfolge:

1. **Zu tun** – nur sichtbar, wenn etwas zu tun ist. Ein Satz zum Problem, das Dokument,
   höchstens drei Buttons.
2. **Stand** – Zahlen und Tabelle.
3. **Mehr dazu** – Erklärungen, standardmässig zugeklappt.

**Abstand zum heutigen Code.** Die Automatik für Rückläufe besteht
(`webapp/services/return_automation.py`), ist aber ausgeschaltet und hält deutlich mehr
an als verlangt: nicht validiertes Formularlayout, nicht eindeutig lesbares
Beurteilungsjahr, Gesprächsdatum vor dem Zeitraum, unklare Zusatzinhalte. Fehlende Pflichtangaben gehen heute an HR zur Prüfung statt in
eine Nachforderung. 28 Templates verlangen ein Bestätigungs-Häkchen.

### 3.1 Navigation nach Aufgaben

| Bereich | Inhalt | Ersetzt |
|---|---|---|
| **Heute** | Drei Zähler: «Das musst du entscheiden», «Wir warten auf Führungskräfte» (mit Erinnern), «Zuletzt erledigt». Dazu der Fortschritt des laufenden Durchlaufs. | `/start`, `/arbeit`, `/?view=cycles` |
| **Durchlauf** | Fünf Schritte mit berechnetem Stand und je einer Hauptaktion: Stammdaten, Gespräche planen, Versenden, Rückläufe, SAP und Abschluss | `/durchlauf`, `/cycles/…`, `/dialoge`, `/versand`, Versandetappen, Abschluss-Seiten |
| **Eingänge** | Postfach oder Upload. Ergebnis in drei Gruppen: erledigt, wartet, zu entscheiden. Formular nur für Ausnahmen. | `/ruecklaeufe`, `/word-pdf-imports/…`, `/word-returns`, `/arbeit/ruecklaeufe/…` |
| **Personen** | Eine Akte je Person mit allen Rückblicken und Ausblicken, Verlauf und Aktionen | `/mitarbeitende/…`, Falldetail, Gesprächsteil-Detail, Word-Korrektur, Führungskräfte-Seiten |
| **Auswertung und Export** | SAP-Datei, Feedbacks, Kennzahlen | `/daten`, `/sap-export`, `/abschluss-export/…`, `/auswertungen` |
| Einrichtung, Hilfe | Vorlagen, Absender, Ordner und Automatik in der Oberfläche einstellbar | JSON-Dateien, Hinweise auf Arbeitsseiten |

In der Kopfzeile jeder Seite: Suche nach Person oder Führungskraft.

### 3.2 Regeln für jede Seite

- Eine Hauptaktion je Seite. Höchstens sieben sichtbare Felder, der Rest aufklappbar.
- Einleitung höchstens ein Satz. Warnungen nur, wenn der Fall eintritt.
- Bestätigungs-Häkchen nur bei Aktionen mit Aussenwirkung: Versand, SAP-Datei, Dossierablage.
- Datum immer `TT.MM.JJJJ`, Uhrzeit immer lokal.
- Begriffe aus HR-Sicht, höchstens zwölf feste Begriffe:

| Heute | Neu |
|---|---|
| Gesprächsteil, Gesprächsauftrag | «Rückblick» bzw. «Ausblick» |
| Formular-OE | OE |
| Ausgabe, Paket, Versandvorgang | Unterlagen |
| Batch | SAP-Datei |
| Bereitstellung, Übergabe, Roboter, RPA | Ablage im Personaldossier |
| Zielquelle, Zielnachreichung | Vorjahresziele |
| Folgearbeit, Folgeprüfung, Klärung | Zu entscheiden |
| SAP-Export (Datei aus SAP, die HR hochlädt) | Stammdaten-Datei aus SAP, kurz Stammdaten-Datei |
| SAP-Export (Datei mit den Beurteilungen für SAP) | SAP-Datei; Seite «SAP-Datei erstellen» |
| Fassung | Version (dasselbe Dokument kam mehrfach) bzw. Dokument |

### 3.3 Messbare Ziele

| Kennzahl | Heute | Ziel |
|---|---|---|
| Seiten (GET) | 87 | rund 40 |
| Fester Oberflächentext | rund 16'000 Wörter | höchstens 6'000 |
| Handlungen für einen eindeutigen Rücklauf | Prüfen, Häkchen, Übernehmen, Bereitstellen | keine |
| Anteil Rückläufe ohne Handlung von HR | 0 % (Automatik aus) | nach Trockenlauf festlegen |
| Aufgaben auf «Heute» nach Versand an 1'100 Personen | über 2'000 | nur echte Entscheide |
| Bedientest: Aufgaben ohne Hilfe gelöst | nicht gemessen | 8 von 8 |

## 4. Plan

Grundsatz: **Fachlogik, Datenbank und Tests bleiben. Erneuert wird die Oberfläche,
Bereich für Bereich.** Bis Phase 5 abgeschlossen ist, kommen keine neuen Fachfunktionen
dazu. Variante A und der Kernumfang sind am 13.12. bestätigt.

Die Reihenfolge folgt dem Handaufwand: zuerst die Rückläufe, weil sie im laufenden
Durchlauf jetzt eintreffen.

### Phase 0 – Stabilisieren

- [x] Die zwei roten Tests beheben (Übungs-App mit vollständigen SAP-Spalten).
      Suite: 724 von 724 Python-Tests und 11 von 11 JavaScript-Tests bestehen.
- [ ] Branch-Schutz: Merge nach `main` nur bei grüner CI. Muss der Repo-Inhaber in
      GitHub einstellen (Settings → Branches → Ruleset für `main`, Pflicht-Checks
      `python` und `windows-startup`), sobald `main` wieder grün ist.
- [x] Den A-bis-Z-Durchgang als automatischen Test in die CI aufnehmen:
      `tests/test_end_to_end_walkthrough.py` folgt den echten Seiten und Formularen
      von der Kontoerstellung bis zum Jahresabschluss. Er läuft ohne echten Browser,
      damit er im netzwerkisolierten CI-Lauf ohne neue Abhängigkeit mitläuft;
      JavaScript-Verhalten prüft er deshalb nicht.
- [x] Dokumentation bereinigen: dieses Dokument als Einstieg, `STATUS.md` und README
      richtiggestellt, 37 Paket-, Etappen-, Prüf- und Konzeptberichte nach
      `docs/historisch/` verschoben. Die von der Hilfeseite ausgelieferten Dokumente
      bleiben bis Phase 5 an ihrem Ort.

### Phase 1 – Rückläufe ohne Einzelprüfung

- [x] **Trockenlauf bauen:** `MD-Trockenlauf.bat` wertet die bereits eingegangenen
      Dokumente nach den neuen Regeln aus, ohne etwas zu ändern. Die Regeln stehen in
      `webapp/services/return_rules.py` und werden für die Automatik wiederverwendet.
- [x] **Trockenlauf am Arbeitsplatz ausgeführt** und die Zusammenfassung ausgewertet
      (mehrere Läufe im Dezember 2026; Ergebnisse und Entscheide weiter unten).
- [x] **Kern ohne Oberfläche:** Der Einlesevorgang berechnet je PDF den Entscheid nach
      den neuen Regeln (`webapp/services/return_decisions.py`), speichert ihn
      (`hr_return_rule_outcomes`, Migration 015) und übernimmt «Angenommen» ohne
      Einzelprüfung über dieselben Wege wie die Prüfung von Hand. Scans ohne lesbaren
      Text werden einmal mit der Windows-Texterkennung gelesen (zeilenweise, R5 vor R2,
      Lesung nach Position). Zeitraum und Gesprächsdatum werden normalisiert und die
      Anpassung im Eingang festgehalten. Dubletten und Dokumente ohne MD-Formular können
      wie von Hand erledigt werden. Vor einer Sammelübernahme wird eine Datensicherung
      erstellt.
- [x] **Einstellung** «Aus / Vorschlag / Automatik» in der Datenbank, mit Protokolleintrag.
      **Standard: Aus** – bis die Oberfläche steht, bleibt der Einlesevorgang wie bisher.
      «Vorschlag» berechnet und speichert nur; «Automatik» übernimmt Angenommene sofort
      und ersetzt dann die bisherige Automatik.
- [x] Noch nicht automatisch (fester Grund, HR entscheidet wie bisher): Eingänge mit
      Prüfentwurf, zurückgestellte Eingänge, Gesprächsteile mit bereits übernommener
      Fassung derselben Dateiart, und PDF/Scan-Paare, die nicht eindeutig sind (siehe
      unten). D/E werden übernommen und wie A–C abgelegt.
- [x] **Oberfläche (Lieferung 2a):** In der Einrichtung der Abschnitt «Rückläufe
      automatisch auswerten» mit den Stufen Aus / Vorschlag / Automatik (ändern kann
      jedes HR-Konto) und der Prüfpunkt «Texterkennung für Scans».
      `INSTALL_MD.bat` installiert die Texterkennung mit, ohne bei einem Fehler
      abzubrechen. Unter «Eingänge» steht bei Vorschlag und Automatik oben das «Ergebnis
      der Auswertung» mit den Zahlen je Ausgang, dem Knopf «Alle N eindeutigen
      übernehmen» (mit Bestätigung und genau einer Datensicherung je Lauf), «Dubletten
      und Dokumente ohne MD-Formular erledigen» und «Jetzt auswerten» für den Bestand.
      Darunter nur die Ausnahmen, je mit Grund und Link zur bestehenden Prüfung; die
      eindeutigen auf Wunsch. Lange Läufe arbeiten in Schritten von rund 15 Sekunden
      und setzen von selbst fort (`webapp/services/return_runs.py`, Migration 016).
- [x] **Ohne Auswertung keine Übernahme:** Solange offene Eingänge keinen aktuellen
      Entscheid haben (kein Entscheid, andere Datei oder ältere Regelfassung), übernimmt
      das Programm nichts (`others_unevaluated`); die Regeln zwischen den Eingängen
      brauchen alle. Ein Eingang in der Stufe Automatik wertet einen kleinen Rest selbst
      aus; die Sammelübernahme wertet zuerst aus.
- [x] **Erneut gesendete Kopie nach der Übernahme:** Ein Eingang mit gleichem Inhalt
      wie ein bereits übernommenes Dokument desselben Gesprächsteils gilt als Dublette
      (nicht als «weitere Fassung») und lässt sich mit dem Sammelknopf erledigen.
      Voraussetzung: Das übernommene Dokument wurde von den Regeln ausgewertet.
- [x] **Ausnahmen in der Zeile lösen (Lieferung 2b):** Jede Ausnahme in der Prüfliste
      zeigt eine kurze Frage mit Knöpfen (Beurteilung A–E, Ja/Nein, durchgeführt/nicht,
      Person bestätigen oder suchen, Gesprächsteil oder Anstellung wählen, «Kein
      MD-Dokument», «Als Dublette erledigen») sowie «Original öffnen» und «Alle Angaben».
      Eine Wahl wird nur vorgemerkt («geklärt», Migration 017,
      `webapp/services/return_clarifications.py`) und mit denselben Regeln neu
      ausgewertet; übernommen wird mit «N geklärte übernehmen» (eigener Lauf,
      eine Datensicherung, Herkunft «von Hand», Benutzer der Klärung, Begründung «In der
      Prüfliste geklärt: …»), seit Paket 2 sofort nach der klärenden Antwort. Die Automatik
      der Stufen übernimmt Geklärte nie ohne Antwort von HR. Eine
      Klärung zu einer anderen Datei oder älteren Regelfassung gilt nicht mehr.
- [x] **Neu auswerten nach Stammdaten-Import:** Nach einem abgeschlossenen
      Stammdaten-Import werden offene Eingänge aus der gespeicherten Analyse neu
      ausgewertet (ohne Datei, ohne Texterkennung, in Schritten); ein Fehler bricht den
      Import nie ab. Der Rest lässt sich mit «Neu auswerten» fortsetzen.
- [ ] Noch nicht in der Zeile: Beurteilungen widersprechen sich zwischen PDF und Scan
      (`rating_conflict`, weiter über «Alle Angaben»), weitere Fassung, Ersetzen einer
      übernommenen Fassung, Datei- und Rückmeldefehler.
- [x] **Leeres Feld im digitalen Formular (Lieferung 2c):** Fehlen Gesamtbeurteilung
      oder Entscheid in einem digital ausgefüllten Formular, stellt die Prüfliste keine
      Frage; der Eingang geht auf die Nachforderungsliste. Knöpfe bleiben bei nicht
      erkennbarer Beurteilung und bei Scans.
- [x] **Nachforderungsliste (Lieferung 2c):** «N Nachforderungen an M Führungskräfte
      vorbereiten» zeigt auf derselben Seite je Führungskraft eine verschlüsselte Mail
      mit allen ihren Unterlagen; Betreff und Text lassen sich je Stapel bearbeiten
      (Platzhalter `{greeting}`, `{liste}`, `{sender_email}`, Vorschau je Person).
      «Jetzt senden» oder «Als Entwürfe in Outlook ablegen». Empfänger: Führungskraft
      des Gesprächsteils, bei abweichender Führungskraft auf dem digitalen Formular
      diese; ohne Mailadresse oder bestimmbare Führungskraft ausgeschlossen (mit Grund).
      Nachgeforderte Eingänge stehen unter «Nachgefordert» mit Vermerk und werden nicht
      erneut angefordert («Nochmals nachfordern lassen» gibt sie frei). Ein unterbrochener
      Versand zeigt «Ausgang unklar – bitte in Outlook prüfen». Migration 018,
      `webapp/services/return_requests.py`. Nachgeforderte Eingänge pausieren die
      Erinnerungen nicht mehr.
- [x] **Unvollständige Fassung erledigt sich selbst:** Wird eine spätere vollständige
      Fassung desselben Gesprächsteils übernommen (Sammelübernahme, Automatik, geklärte
      übernehmen), wird die frühere unvollständige zurückgestellt («Erledigt: vollständige
      Fassung übernommen»). Sind beide offen, wird die unvollständige nicht nachgefordert.
- [x] Stufe «Rückläufe automatisch auswerten» ändern kann jedes HR-Konto.
- [x] **PDF/Scan-Paare ohne HR** (Regelfassung 2026-12-15.1, `return_decisions._pair_plan`):
      Liegen PDF und Scan zum selben Gesprächsteil vor, ist das PDF das Dokument und der
      Scan hängt als Nachweis daran; am Ende des Einlesevorgangs geht nur der Scan in den
      Ausgang. Beide offen: PDF übernehmen, Scan anhängen (fehlt dem einen die Beurteilung
      oder ist sie nicht lesbar, kommt sie vom anderen). Scan nach übernommenem PDF:
      anhängen, ein bereits abgelegtes PDF bleibt. PDF nach übernommenem Scan: erledigt
      («nicht nötig»), nicht übergeben, Angaben unverändert. Ergebniscodes
      `settled_scan_attached` / `settled_pdf_beside_scan`, Protokolleintrag, Zeile in der
      Zusammenfassung des Laufs. Stufe «Vorschlag»: Hinweis in der Liste, Übernahme mit
      dem Sammelknopf. Ein Abbruch zwischen Übernahme und Anhängen wird am Ende des
      nächsten Einlesevorgangs vor der Ablage nachgeholt. Lässt sich der Scan nicht anhängen
      und bleibt als Ausnahme offen, wartet das PDF (nicht allein in den Ausgang); mit
      «Jetzt ablegen» oder sobald der Scan zurückgestellt ist, geht es hinaus. Von Hand bleiben: abweichende
      Beurteilung (`rating_conflict`), Verzicht auf einer Seite, weitere Fassung oder
      zweiter Scan, Angaben von HR oder Prüfentwurf, Dokument mit offener externer Klärung.
- [ ] Offen beim Auftraggeber: Sollen bei «PDF nach übernommenem Scan» Inhalte aus dem
      PDF nachgetragen werden? Heute nicht; entschieden in
      `return_decisions._close_pdf_beside_scan`.
- [ ] Stufe «Automatik» entscheidet je Datei beim Eintreffen: Kommt im selben
      Einlesevorgang zuerst ein lesbarer Scan, wird er das Dokument und das PDF danach
      erledigt (Ablage richtig: nur der Scan; Inhalte des PDF fehlen). Scans ohne lesbare
      Person bilden kein Paar.
- [ ] Automatik standardmässig an: Die Oberfläche steht; die Vorgabe bleibt «Aus», bis die
      Abnahme mit echten Daten am Arbeitsplatz vorliegt (Entscheid des Auftraggebers).
- [x] Ergebnis je Einlesevorgang mit Korrekturmöglichkeit je Zeile: umgesetzt als «Ergebnis
      der Auswertung» mit Prüfliste unter «Eingänge».
- [x] Ausnahmen als kurze Zeilen mit Grund und Entscheid statt als Grossformular. Das
      bisherige Formular bleibt als «Alle Angaben» erreichbar.
- [x] Nachforderungsliste mit einer Sammelmail je Führungskraft.
- [x] Bei D/E «Scan erforderlich» vermerken statt Unterschriften prüfen; das PDF wird
      trotzdem abgelegt. PDF und Scan eines Dokuments sind zwei getrennte Übergaben, jede
      höchstens einmal (Migration 019): fällig ist der Scan, sobald einer vorliegt, sonst
      das PDF; ein bereits abgelegtes PDF bleibt, der Scan folgt zusätzlich. Ein unklarer
      Übergabestand wird je Datei geklärt. Nachträgliches D/E und ein Scan nach der Ablage
      öffnen keine externe Klärung mehr. Dokumente, die bisher wegen der
      Unterschriftenprüfung nicht abgelegt wurden, werden am Ende des nächsten
      Einlesevorgangs von selbst abgelegt (Entscheid Auftraggeber; umschaltbar mit
      `FILE_BACKLOG_AUTOMATICALLY`). Die Zeile
      mit dem Knopf bleibt auch bei Stufe «Aus» sichtbar, solange etwas aussteht.
- [x] Rest der Tabelle in 3.0: Paare im selben Einlesevorgang und Scan vor PDF (siehe
      «PDF/Scan-Paare ohne HR»).
- [x] Ablage im Personaldossier am Ende des Einlesevorgangs, ohne Button je Dokument:
      Übernehmen legt nicht mehr je Datei ab; das Ergebnis steht auf «Ablage ausstehend».
      `return_decisions.file_pending` legt am Ende des Uploads, des Postfachscans und des
      Laufs der Prüfliste ab (in Schritten mit Zeitbudget). Ist der Ausgang vor dem
      Kopieren nicht erreichbar, bleibt das Dokument ausstehend und wird später abgelegt;
      ein unklarer Übergabestand wird wie bisher nie wiederholt. Ein unterbrochener
      Vorgang zeigt in der Prüfliste «N übernommene Dokumente sind noch nicht im
      Personaldossier-Ausgang» mit «Jetzt ablegen»; der nächste Einlesevorgang holt sie
      ebenfalls nach.

**Trockenlauf im Detail.** Ein Skript mit Startdatei für Windows liest die vorhandene
Datenbank und die gespeicherten Originale nur lesend. Es ordnet jeden bisherigen Eingang
nach den neuen Regeln einem Ausgang zu und schreibt eine Zusammenfassung: Anzahl je
Dokumentart, je Ausgang und je Grund, dazu den Anteil lesbarer und nicht lesbarer Scans.
Die Zusammenfassung enthält keine Namen, Personalnummern oder Dateinamen.

Start: `MD-Trockenlauf.bat` doppelklicken; die App darf geöffnet bleiben. Das Ergebnis
liegt in `instance/trockenlauf/`. Weitergegeben wird nur
`Trockenlauf_Zusammenfassung_<Zeitstempel>.txt`; die Datei
`Trockenlauf_Details_NUR_LOKAL_<Zeitstempel>.csv` enthält Dateinamen und bleibt lokal.
Die wichtigste Zahl ist der Vergleich mit den bisherigen Handentscheiden: wie oft der
Trockenlauf denselben Gesprächsteil wählt wie HR und wie oft einen anderen.

**Offene Regelfragen, die der Trockenlauf mit Zahlen beantwortet:**

- *Andere Führungskraft:* entschieden, siehe «Entscheide zum Kern» unten.
- *Beurteilung nicht erkannt:* Findet das Programm das Beurteilungsfeld in einem
  digitalen PDF nicht, gilt das heute als «Nachfordern» (`rating_not_recognized`).
  Ist die Zahl hoch, liegt es am Formularlayout und nicht an den Führungskräften;
  dann darf daraus keine Nachforderung werden.
- *Scans:* Ein Scan gilt nur als lesbar, wenn Personalnummer und gedruckter Name zur
  selben Person passen und die Beurteilung im Text steht. Die Erkennung ist nur mit
  erfundenen Scans geprüft; der Anteil «Scan nicht lesbar» zeigt, ob das reicht.
- *Gesprächsteil neu anlegen:* Ein Rückblick ohne bestehenden Gesprächsteil gilt als
  angenommen, wenn genau eine Anstellung passt.

**Ergebnis des ersten Trockenlaufs (13. Dezember 2026, kleine Stichprobe, zur Hälfte
Feedback).**

- Digitale PDFs: 96 % ohne Handlung angenommen. Keine Nachforderung wegen nicht
  erkannter Beurteilung, kein Fall «andere Führungskraft». Die beiden als möglicherweise
  zu streng markierten Regeln kosten in der Stichprobe nichts.
- Vergleich mit den Handentscheiden: gleicher Gesprächsteil und gleiche Beurteilung in
  allen verglichenen Fällen, keine Fehlzuordnung. Die Vergleichsbasis ist mit sechs
  Fällen zu klein für eine belastbare Aussage.
- Scans: praktisch nie angenommen (2 %). Vier von fünf Scans haben gar keine Textebene.
- Probezeitrückblicke über den Jahreswechsel fielen wegen einer Lücke in der Regel
  immer auf «Zuordnen»; das ist behoben.

**Folgerung.** Phase 1 startet für digitale PDFs wie geplant. Für Scans gilt:

- Die Führungskräfte scannen an beliebigen Geräten; eine Umstellung der Scanner ist
  nicht möglich. Im echten Durchlauf wird ein deutlich kleinerer Scan-Anteil erwartet
  als in der Stichprobe.
- Gewählter Weg: lokale Texterkennung mit der in Windows eingebauten OCR
  (`webapp/adapters/windows_ocr.py`, Pakete in `requirements-ocr.txt`). Sie läuft
  offline. Die App braucht die Pakete nicht, solange die Texterkennung nur gemessen wird.
- [x] **OCR-Messung am Arbeitsplatz** (ausgeführt, Ergebnis unten): `MD-Trockenlauf-OCR.bat` liest die Scans ohne
      verwertbaren Text mit Windows-OCR, wendet dieselben Regeln an und berichtet in
      Abschnitt 11 der Zusammenfassung nur Zahlen. Der Code ist unter Windows noch nie
      gelaufen; ein eingebauter Selbsttest zeigt, ob die Erkennung überhaupt arbeitet.
- [x] Nach der Messung entschieden: Die Texterkennung ist im Einlesevorgang eingebaut
      (Scans ohne lesbaren Text werden einmal gelesen). Ein maschinenlesbarer Code auf dem
      Formular wurde nicht umgesetzt. Handschriftliche Angaben liest die Texterkennung nicht.

**Ergebnis der OCR-Messung (13. Dezember 2026).** Die Windows-Texterkennung arbeitet am
Arbeitsplatz ohne Abbruch und liest jeden Scan (0,6 Sekunden je Seite). Angenommen werden
trotzdem kaum mehr Scans, weil die Auswertung des erkannten Texts nicht greift: Die
Personalnummer wird im Text nicht gefunden, oder der Formulartitel wird nicht erkannt.
Die Dateinamen der Scans nennen dagegen fast immer genau eine Person aus dem Bestand.

**Entscheide dazu.**

- *Zuordnung von Scans:* Vertretbar ist die Regel «Der Dateiname nennt genau eine Person
  aus dem Bestand, und Vor- und Familienname dieser Person stehen im erkannten Text».
  Sie ist in `webapp/services/return_candidates.py` als R2 übernahmebereit angelegt und
  wird vorerst nur gemessen.
- *Probezeitrückblick:* Der Zeitraum auf dem Formular wird für die Zuordnung ignoriert.
  Massgebend sind Personalnummer und Name; die Anstellung bestimmt die vorgesetzte
  Person. Fehlt sie, muss die Person genau eine in Frage kommende Anstellung haben;
  passt sie zu keiner Anstellung, ist es ein Widerspruch («Zuordnen»). Der Zeitraum
  eines neu anzulegenden Gesprächsteils kommt aus dem Bestand: Eintritt bis Ende der
  Probezeit, bei einem früheren Austritt bis zum Austrittsdatum (das ist der Fall
  «Weiterbeschäftigung nein»). Die Regel steht in `return_rules.probation_period`;
  der schreibende Pfad in Phase 1 muss denselben Zeitraum verwenden, sonst weist das
  Anlegen des Gesprächsteils den Eingang ab.
- *Feedback:* Zwei Feedback-Eingänge gelten nur als Dublette, wenn es dieselbe Datei
  ist. Mehrere Mitarbeitende geben derselben Führungskraft Feedback, auch mit gleichen
  Antworten.
- [x] **Dritte Messung am Arbeitsplatz** (`MD-Trockenlauf-OCR.bat`): zeigt in den
      Abschnitten 12 bis 15, wie viele Scans mit R2 angenommen wären, woran die übrigen
      scheitern und wie die Texterkennung die Zeilen anordnet (maskiertes Textgerüst
      ohne Inhalte).

**Ergebnis der dritten Messung.** Die Texterkennung liest alle 48 Scans (311 Seiten,
0,6 Sekunden je Seite, je mindestens 1000 Zeichen). R2 ist bei 34 von 38 Rückblick- und
Ausblick-Scans eindeutig. Angenommen wären mit R2 trotzdem nur 14 von 49 Scans: 25
scheitern an der nicht gelesenen Beurteilung. Ursache ist die Reihenfolge der erkannten
Zeilen: Die Texterkennung liefert das Formular spaltenweise. Beschriftungen und Werte des
Kopfs stehen in getrennten Zeilen, nach «Der Gesamteindruck ist:» folgt die nächste
Überschrift statt des Beurteilungsworts, beim Probezeitrückblick fehlt Ja/Nein in der
Zeile der Frage, und bei 13 Scans stehen oben die Zeilen des Briefkopfs statt des Titels.
Jedes Formular enthält zudem eine Zeile mit der Dateinamen-Vorgabe («Rückblick …
Personalnummer»), die die Dokumentart nennt.
Die Führungskräfte füllen die Formulare am Bildschirm aus und drucken sie dann; die
Beurteilung steht also gedruckt auf dem Scan und ist für die Texterkennung lesbar.

- [x] **Vierte Messung: zeilenweiser Text nach Position** (`MD-Trockenlauf-OCR.bat`). Aus
      den Wortpositionen derselben Lesung setzt `webapp/services/ocr_layout.py` die
      Zeilen über die ganze Seitenbreite zusammen. Die Abschnitte 16 bis 18 vergleichen
      beide Textfassungen nach strengen Regeln und mit R2, zeigen, wo die Beurteilung auf
      der Seite steht, und die maskierten Zeilen, die weiterhin nicht gelesen werden.

**Ergebnis der vierten Messung (13. Dezember 2026).** Die Wortpositionen kommen am
Arbeitsplatz an (310 von 311 Seiten, die übrige ist leer). Mit zeilenweisem Text, R2 und
der Lesung nach Position würden 39 von 49 Scans ohne Handlung angenommen (ohne
Texterkennung 1, mit Texterkennung und strengen Regeln 11, zusätzlich mit R2 14). Kein
Scan fällt schlechter aus als vorher.

- Beurteilung: Bei 26 von 27 Rückblick-Scans steht genau ein Beurteilungswort rechts von
  «Der Gesamteindruck ist», und es ist das einzige auf der Seite. Beim 27. steht der
  Platzhalter des Auswahlfelds («Bitte wählen.»): Dort wurde nichts ausgewählt.
- Probezeit: Bei allen 4 Scans steht Ja oder Nein rechts der Frage.
- Dokumentart: bei 36 von 37 Scans aus dem Formulartitel. Die Dateinamen-Vorgabe wird
  nur bei 3 Scans erkannt und nicht gebraucht.
- Kopf: Bei 16 Scans steht die Zeile als «Name: … Nummer» ohne die Beschriftung «PN:»;
  die Person wird dort über R2 bestimmt.
- Übrig bleiben 10 Scans: 6 «Zuordnen» (3 Ausblicke ohne passenden offenen
  Gesprächsteil, 2 mit Personalnummer nur im Dateinamen, 1 Rückblick ohne passenden
  Gesprächsteil), 1 «Nachfordern», 3 «Scan nicht lesbar».
- Die gelesenen Beurteilungen konnten mit keinem digitalen PDF und keinem Handentscheid
  verglichen werden (keine Paare in der Stichprobe). Eine Stichprobe von Hand anhand der
  lokalen Detailliste bestätigt die nach Position gelesenen Beurteilungen: 5 von 5
  stimmen.

**Folgerung.** Zeilenweiser Text, R2 und die Lesung nach Position werden zur geltenden
Regel für Scans und in den Einlesevorgang eingebaut. Der Platzhalter «Bitte wählen.»
zählt als fehlende Beurteilung («Nachfordern»), nicht als unlesbarer Scan; beim
Probezeitrückblick ebenso als fehlender Entscheid. Zusätzlich gilt R5: Eine Zeile, die mit
«Name:» beginnt (nicht «Name VG:»), genau eine Personalnummer aus dem Bestand und den
Familiennamen dieser Person enthält, bestimmt die Person; R5 gilt vor R2. Nennen R5 und R2
verschiedene Personen, ist die Person nicht eindeutig.

**Entscheide zum Kern.**

- *Andere Führungskraft:* Hat die Person für die Dokumentart (und, wo lesbar, das Jahr)
  genau einen offenen Gesprächsteil und kommt keine weitere Anstellung in Frage, wird
  dieser Teil genommen, gleich wer eingereicht hat. Der Entscheid trägt dann den Hinweis
  «Eingereicht von einer anderen Führungskraft als im Bestand» (`manager_differs`); die
  Übernahme vermerkt dazu eine feste Begründung. «Zuordnen» (`manager_mismatch`) bleibt
  nur, wo die Führungskraft zwischen mehreren Teilen oder Anstellungen entscheiden muss
  und zu keinem passt. Beim Probezeitrückblick bestimmt sie weiterhin die Anstellung,
  wenn es mehrere gibt.
- *Ausblick:* Das Jahr auf dem Formular ist nebensächlich. Findet ein Ausblick im
  gelesenen Jahr keinen offenen Gesprächsteil, wird in allen Jahren gesucht; gibt es genau
  einen offenen Ausblick der Person, wird dieser genommen. Einen neuen Gesprächsteil für
  einen Ausblick legt die Automatik weiterhin nicht an.
- *Noch nicht umgesetzt:* Rückblick und Ausblick in einer Datei gelten für beide
  Gesprächsteile (kommt kaum vor; später). In der Prüfliste wird eine Wahl in der Zeile
  nur vorgemerkt («geklärt») und mit einem Sammelknopf übernommen.

### Phase 2 – Erinnern und SAP-Datei

- [x] Seite «Heute»: «Zu entscheiden» getrennt von «Wir warten auf Führungskräfte», dazu «Bereit»
      (Zahlen mit Links; Einzelliste nur noch für Aufgaben, die eine Entscheidung brauchen).
- [x] Erinnerungen als Stapel für alle Ausstehenden, eine Mail je Führungskraft (Seite «Erinnern»;
      alte Einzelwege noch erreichbar, aber nicht mehr verlinkt).
- [x] SAP-Datei aus allen bereiten Rückblicken mit einer Bestätigung für die ganze Datei
      (Korrekturen namentlich mit bisherigem und neuem Wert, ein Knopf, keine Häkchen).

### Phase 3 – Stammdaten ohne Einzelprüfung

- [x] Upload übernimmt alles Eindeutige sofort. Erstimport ohne Folgeprüfung je Person.
      Vorher eine Sicherung; fehlen Spalten oder weicht die Datei stark vom Bestand ab,
      braucht es eine Bestätigung für die ganze Datei.
- [x] Angehalten werden nur Widersprüche und Änderungen mit Wirkung auf offene oder
      versendete Unterlagen, je mit Standardvorschlag: Gruppen auf einer Seite, Vorschlag je
      Zeile vorausgewählt, ein Knopf je Gruppe. Fehlende Personen werden nur bei vergangenem
      Austrittsdatum ohne offene Gesprächsteile von selbst als ausgetreten vermerkt.
- [x] «Heute», Aufgabenliste, Durchlaufseite und Hilfe zählen Entscheide statt Dateien.
      Die Durchlaufseite warnt, wie viele aktive Personen ohne zuständige Führungskraft
      kein Gespräch erhalten würden.
- [x] Nach einer Neuzuordnung steht ein bereits versendeter Gesprächsteil für die neue
      Führungskraft wieder zum Versand bereit; erinnert wird sie erst nach bestätigtem
      Versand an sie.
- [x] Ein Durchlauf, aus dem noch nichts versendet wurde, folgt dem neuen SAP-Stand
      (nur Gespräche ohne Versand, Rücklauf oder Handentscheid).
- [x] Alte Handwege des Abgleichs aus der Oberfläche entfernt: Auswahl mit Übernahme, Bestätigung
      fehlender Personen und Einzelentscheid mit Begründung. «Verlauf und Suche» ist reine Auskunft,
      die Personenseite zeigt nur Vorher/Nachher und den Verlauf. Ein Führungswechsel ohne Vorschlag
      wird in seiner Gruppe entschieden («Gespräche bleiben, wie sie sind» oder offen lassen).
- [x] Service-Reste der alten Handwege entfernt (`sap_staging.apply`, `deactivate_missing`, `resolve`,
      `changes`, `change_query`, `context_token`, `impacts`, `planning_views.sap_progress`); die Tests,
      die sie noch als Gerüst benutzten, laufen über Upload und Gruppenentscheid.

### Phase 4 – Versand ohne Einzelprüfung

- [x] Ein Versandweg (Seite «Versand» je Durchlauf): standardmässig alles Bereite, eine Bestätigung,
      dann je Führungskraft Unterlagen erstellen und direkt senden, schrittweise mit Fortschritt.
      Der Versand gilt damit als dokumentiert (`word_dispatch_packages`, `word_mail_deliveries`).
      Eingrenzen nach Bereich oder Führungskraft ist zugeklappt möglich, ein Beispiel (Mail oder Paket)
      freiwillig. Outlook-Entwürfe als Option mit einer Sammelbestätigung («versendet» oder «verworfen»).
      Nicht Gesendetes mit «Erneut versuchen» ohne Häkchen (neue Unterlagen, nie doppelt); unklarer
      Ausgang als eigene Liste «In Outlook nachsehen».
- [x] Angehalten werden nur einzelne Unterlagen: ohne zuständige Führungskraft, ohne Mailadresse der
      Führungskraft, mit offenem Widerspruch in den Stammdaten (Person oder Führungskraft), mit offenem
      Entscheid im Stammdaten-Abgleich (Widerspruch in der Datei, fehlende Person, Führungswechsel) und,
      wo ein Versand aktualisierter Rückblicke in Outlook offen ist, der betroffene Rückblick. Sie stehen mit
      Grund und Link in einer kurzen Liste und gehen nach der Korrektur von selbst mit. Global halten nur
      fehlende Word-Vorlagen, fehlende Absenderadresse und ein laufender anderer Outlook-Vorgang an.
- [x] Nur noch ein Versandweg (Scheibe 3a): Die alte Versandseite (`/versand?view=regular`,
      `dispatch.html`), die Etappen-Zusammenstellung (POST auf die Seite «Versand», `shipping/stage.html`)
      und alle Handwege des alten Wegs sind entfernt: Einzelpaket und Sammel-ZIP erzeugen, Sammelmail
      (`/cycles/<id>/word-mail`, `/word-mail-preview`), `/word-packages/<id>/changes`, `/discard`,
      `/confirm-sent`, `/discard-draft`, `/resolve-interrupted`. `/versand` ohne Ansicht und mit
      `view=regular` leiten auf «Versand» um; `view=overview` bleibt als reine Auskunft
      («Versandstände und Verlauf»). Die Paketseite `/versand/pakete/<id>` dient nur noch
      Probezeit-Anfragen und aktualisierten Rückblicken; ein reguläres Paket leitet auf «Versand» um.
      Gespeicherte Pakete bleiben über `/word-packages/<id>/download` abrufbar.
- [x] Service-Reste des alten Wegs entfernt (Scheibe 3b): `word_dispatch.prepare_word_batch`,
      `dispatch_stages.prepare`, die Auswahl nach Bereich und Führungskraft in `dispatch_stages.plan`
      (es plant nur noch gewählte Unterlagen, `obligation_ids`), das Modul `dispatch_changes`
      (`changes_for_package`, `resolve_change`) und die nicht mehr gelesenen Felder von
      `word_dispatch_candidates` samt Abfrage der Entscheide. Eine noch nicht versendete Ausgabe auf
      veralteter Grundlage bleibt gesperrt wie bisher. Bewusst geblieben: Outlook-Entwurf, Bestätigen,
      Verwerfen und Klären je Paket (`dispatch_word_packages` usw.), weil die Paketseite sie für
      Probezeit-Anfragen und Wiederzustellungen braucht; die Tabelle `word_change_decisions` mit ihren
      Daten. Tests, die ein Paket nur als Gerüst brauchten, erzeugen es über `tests/dispatch_packages.py`
      (`plan` und `write_packages`).
- [x] «Versand» übernimmt die offenen Vorgänge der alten Seite (`dispatch_runs`): ein offener Entwurf
      steht unter «Entwürfe in Outlook» und wird mit den anderen bestätigt oder verworfen; ein
      unterbrochener (`processing`) oder fehlgeschlagener (`failed`) Versand steht unter «In Outlook
      nachsehen», weil die alte Seite vor einer Wiederholung den Blick in Outlook verlangte. Ein nur
      erzeugtes, nie an Outlook übergebenes Paket hält nichts mehr zurück: seine Unterlagen sind bereit, und
      der Versandlauf verwirft es beim Start in derselben Transaktion (Audit: Anzahl). Nie doppelt: Solange
      ein Entwurf oder ein unklarer Ausgang offen ist, geht an diese Führungskraft nichts.
- [x] Alle verbliebenen Versandwege halten die Sperre der Testumgebung ein (Versandlauf, Paketseite,
      Einzelkorrektur, Zielversand, Erinnern); zusätzlich weist der Outlook-Adapter in der Testumgebung
      jede Nachricht ab.
- [x] Nachversand (Scheibe 2): Nach dem ersten Versand lösen nur eine neue zuständige Führungskraft und
      eine neue Person bzw. ein neuer Gesprächsteil etwas aus; andere Änderungen (Funktion, OE,
      Beschäftigungsgrad …) nicht. Was die heute zuständige Führungskraft noch nie erhalten hat, ist auf
      «Versand» von selbst bereit («Nachversand», eine Bestätigung für alle).
- [x] Neue Personen nach dem ersten Versand als Vorschlag (`webapp/services/cycle_additions.py`,
      Migration 022): Personen und Anstellungen, die die Eröffnung des Durchlaufs auf dem heutigen Bestand
      planen würde, die aber kein aktives Gespräch im Durchlauf haben, stehen auf der Durchlaufseite als
      eine Zahl mit aufklappbaren Namen und den Knöpfen «Alle N in den Durchlauf aufnehmen» und «Nicht
      aufnehmen». Aufnehmen legt die Gespräche an wie das Folgen eines unberührten Durchlaufs
      (`cycle_follow.take_up`); danach sind ihre Unterlagen auf «Versand» bereit. «Nicht aufnehmen» gilt
      je Person und Anstellung und bleibt gemerkt, auch nach dem nächsten Upload (`hr_cycle_additions`).
      Seit Paket 2 nimmt die App die Vorgeschlagenen nach geschriebenen Stammdaten selbst auf; die Knöpfe
      bleiben für das, was sie nicht aufnehmen konnte.
      Nicht vorgeschlagen werden Personen, über die HR im Abgleich nach der Eröffnung entschieden hat, und
      Personen mit offenem Entscheid im Abgleich. Ein unberührter Durchlauf folgt weiter von selbst.
- [x] Erinnert wird nur, was versendet wurde (`part_delivery.delivered`): ein überfälliger Teil kommt
      in die Erinnerung, wenn er zurückkam oder eine Ausgabe dafür an die heute zuständige Führungskraft
      als versendet bestätigt ist (reguläres Paket, Versandlauf, Einzelkorrektur, Nachversand,
      Probezeit-Anfrage). Entwurf, offener oder unklarer Outlook-Schritt und Versand nur an eine frühere
      Führungskraft zählen nicht. Die Erinnerungsseite nennt nie Versendetes in einer Zeile mit Link zum
      Versand. Die frühere Ausnahme «an die heutige Führungskraft noch nicht versendet» ist darin aufgegangen.
- [x] «Heute», Aufgabenliste und Durchlaufseite zählen den Versand des aktuellen Durchlaufs
      (`dispatch_summary`, `dispatch_runs.counts` mit denselben Regeln wie `plan` in einer Abfrage):
      «Versand: N Führungskräfte, M Unterlagen bereit» (nach dem ersten Versand «Nachversand: …»),
      «K Unterlagen angehalten» und «N neue Personen für den Durchlauf», je nur wenn > 0. «Angefangene
      Versände fortsetzen» deckt auch einen laufenden oder angehaltenen Versandlauf ab und führt auf
      «Versand». Messung mit 2'500 Personen und 50 neuen Personen nach dem ersten Versand: «Heute» rund
      0,2 Sekunden (vorher rund 0,13 Sekunden; `plan` allein bräuchte 0,3 Sekunden).
- [x] «Änderungen seit dieser Ausgabe» ist aus der Oberfläche entfernt (Route, Vorlage, Zähler). Eine
      versendete Ausgabe braucht nach einer Änderung keinen Entscheid mehr; aktualisierte Rückblicke gehen
      über «Aktualisierte Rückblicke». Die Tabelle `word_change_decisions` bleibt mit ihren Daten erhalten.
      «Angefangene Versände fortsetzen» zählt nur noch Pakete mit Outlook-Schritt, Probezeit-Anfragen und
      aktualisierte Rückblicke.
- [x] «Heute» zählt unter «Wir warten auf Führungskräfte» nur Rückblicke und Ausblicke, die der heute
      zuständigen Führungskraft als versendet bestätigt sind oder zurückkamen (`part_delivery.delivered`,
      SQL-Funktion `hr_part_delivered` in `hr_views`); die Aufgabenliste «Gesprächsteil», Zustand
      «wartet», zählt gleich, auch in alten Jahren. Messung mit 2'500 Personen: «Heute» rund 0,2 Sekunden
      wie vorher.
- [ ] Bekannte Grenze: Ausgaben des früheren PDF-Versands (`package_events`/`mail_deliveries`, wird nicht
      mehr geschrieben) kennt `part_delivery` nicht. Ein Durchlauf, der nur so versendet wurde, gälte als
      nie versendet.
- [ ] Offen: Die alten Einzel-Erinnerungswege (`reminders.py`) prüfen die neue Regel nicht; sie sind
      nicht mehr verlinkt und fallen mit Phase 5 weg.

### Phase 5 – Oberfläche ordnen

- [x] Scheibe 1: Menü Heute · Durchlauf · Eingänge · Personen · Auswertung und Export, Hilfe und
      Einrichtung rechts; keine Unternavigation. «Durchlauf» zeigt fünf Schritte mit Stand aus den
      Zahlen von «Heute» und je einer Hauptaktion. «Heute» ohne «Weitere Aufgaben», dafür eine Zeile
      für aktualisierte Rückblicke. Suche nach Name oder Personalnummer in der Kopfzeile; ein Treffer
      öffnet die Person. «Passwort ändern» in der Kopfzeile; wer es von sich aus ändert, gibt das
      bisherige Passwort ein.
- [x] Scheibe 2: Eine Personenliste für Mitarbeitende und Führungskräfte (Filter «Nur Führungskräfte»,
      Spalte «Team»). Eine Akte je Person: Kopf mit Anstellungen, alle Rückblicke und Ausblicke mit
      «Öffnen» und höchstens drei weiteren Aktionen, «Team» für Zuständige, die letzten Eingänge und
      auf Wunsch der Verlauf. `/fuehrungskraefte` und `/fuehrungskraefte/<pn>` leiten um.
- [x] Scheibe 3: Alte Fall-, Führungslinien- und Durchlaufseiten abgelöst. Die Fallseite, die Seite
      der Führungslinie, die Seite des Durchlaufs und das alte Cockpit sind entfernt; ihre Adressen
      leiten in die Akte der Person, zum Abschnitt «Team» bzw. zum Durchlauf. Die Dokumente eines
      Rückblicks oder Ausblicks (Eingang, Stand, Original, Rücklauf) stehen auf seiner Seite unter
      «Dokumente». Die Phase des Durchlaufs leitet die App aus Versand und Rücklauf ab
      (`cycles.cycle_phase`); gespeichert wird nur offen oder abgeschlossen. «Durchlauf abschliessen»
      und «Wieder öffnen» stehen im Schritt 5 des Durchlaufs; der Abschluss ist aus jeder offenen
      Phase möglich, die Bedingungen sind unverändert. Entfernt sind die Handkorrektur der Fachdaten,
      das Ersetzen eines PDFs am Fall, die Unterschriftenbestätigung und der Scan-Upload am Fall; die
      Frist wird nur noch für den ganzen Durchlauf oder über die Auswahl in der Gesprächsübersicht
      angepasst. Die Begründung bei Zuständigkeit, Zeitraum und zusätzlichem Gespräch ist freiwillig.
      «Unterlagen neu erstellen» ist eine Aktion der Akte, je offenem Rückblick oder Ausblick in dessen Zeile; eine bereits laufende Einzelausgabe bleibt
      aus Versandübersicht, Auswirkungen einer Änderung und Wiederzustellung direkt erreichbar.
      Nach der Übernahme eines Rücklaufs werden Gesamtbeurteilung und Einigkeit nur noch über eine
      neue Fassung des PDFs geändert.
- [x] Scheibe 4: Datum und Uhrzeit einheitlich. Ein Datum steht als TT.MM.JJJJ, ein Zeitpunkt als
      TT.MM.JJJJ HH:MM (Ortszeit Zürich), ein Zeitraum als «TT.MM.JJJJ – TT.MM.JJJJ»
      (`webapp/formatting.py`, Jinja-Filter `datum`, `zeitpunkt`, `zeitraum`). Formularwerte, Adressen,
      Exporte und gespeicherte Daten bleiben ISO. Ein Test geht über alle verlinkten Seiten und lässt
      kein ISO-Datum im sichtbaren Text zu.
- [x] Scheibe 5: Verwaiste Routen und tote Reste entfernt. Sechs Adressen, auf die keine Seite mehr
      verwies (alte Einzel-Erinnerung, PDF-Vorschau, alter PDF- und SAP-Upload), antworten nicht mehr;
      dazu ungenutzte Funktionen, eine Vorlage und CSS-Klassen der abgelösten Seiten. Zweige ohne den
      Schalter `HR_GOAL_WORKFLOW` bleiben bis Phase 7.
- [x] Scheibe 6: Begriffe vereinheitlicht (Tabelle in 3.2). In der Oberfläche heisst es durchgehend
      «Rückblick» bzw. «Ausblick», «OE», «Unterlagen», «SAP-Datei», «Ablage im Personaldossier»
      («Im Personaldossier-Ausgang abgelegt», Ordner «Personaldossier-Ausgang»), «Vorjahresziele»,
      «Durchlauf» und «Gespräch». Ein Test (`tests/test_terms.py`) geht über alle verlinkten Seiten und
      lässt die abgelösten Wörter im sichtbaren Text nicht mehr zu. Unverändert bleiben: die Mailtexte
      an Führungskräfte, die Spaltenköpfe der CSV-Exporte, Adressen (z. B. `/zielquellen`) und alles
      bereits Gespeicherte – frühere Abschlüsse und Verlaufseinträge zeigen die damaligen Wörter.
      «Klärung» bleibt als Tätigkeit stehen (HR-Klärungen, externe Klärung). Die Anleitungen
      `HR_BETREUUNG.md` und `BUEROTEST.md` verwenden dieselben Begriffe; technische und historische
      Dokumente nicht.
- [x] Scheibe «Einrichtung in der Oberfläche»: Absender, Outlook-Postfach, Outlook-Ordner für erledigte
      Mails, Übergabeordner, Adresse der App und Word-Vorlagen (Hochladen mit derselben Prüfung wie bei
      der Erzeugung; «Mitgelieferte Vorlage verwenden» für Reflexion und Feedback) ändert das
      Administrationskonto unter «Einrichtung»; die Stufen der Automatik weiterhin jedes HR-Konto. Wirkt
      sofort, ohne Neustart. Die JSON-Dateien bleiben die Ablage und werden atomar geschrieben; Vorgaben
      aus Umgebungsvariablen sind gesperrt. Oben «Stand» nur mit dem, was fehlt. Hinweise in der App
      nennen keine Dateien und Schlüssel mehr (`webapp/services/setup_settings.py`, `webapp/setup_routes.py`).

- [x] Scheibe 7: Doppelte Seiten zusammengelegt.
      - Feedback: ein Ort je Durchlauf (Durchlauf → Feedbacks, mit Auswahl des Durchlaufs) und ein Weg
        zu bündeln, immer mit Vorschau. Die Liste über alle Jahre und die Auswahlseite «Jahresabschluss
        und Feedbacks» entfallen; die Seite je Führungskraft zeigt nur noch Originale und gespeicherte
        Bündel.
      - SAP-Export: eine Seite. Sie öffnet den aktuellen Durchlauf (neuester offener, sonst neuester),
        zeigt, was in die nächste SAP-Datei kommt, und darunter die erstellten Dateien.
      - Stammdaten: nur noch der Stammdaten-Abgleich. Dateien aus der Zeit vor dem Abgleich stehen
        dort zugeklappt unter «Verlauf der Dateien», samt ihren Auffälligkeiten (ein offener
        Widerspruch darin hält weiterhin Unterlagen im Versand an).
      - «Ereignisse und Fristen» heisst «Ereignisse» und zeigt in der Vorgabe nur, was einen Entscheid
        braucht (Ereignis ohne Durchlauf; mehrere Rückblicke einer Anstellung ohne Auswahl für SAP).
        Die Fristen des ganzen Durchlaufs stehen beim Durchlauf, Schritt 2 «Fristen ändern»; das zweite
        «Durchlauf eröffnen» und die zweite Liste der Durchläufe entfallen.
      - Alte Adressen leiten an den neuen Ort. Die Vorgabe des Durchlaufs kommt aus einer Funktion
        (`cycles.default_cycle`). Seiten, die nur ohne den Schalter `HR_GOAL_WORKFLOW` erscheinen
        (`master_data.html`, `import_detail.html`, `sap_exports.html`, `worklist.html`), bleiben bis
        Phase 7.

Damit ist Phase 5 umgesetzt. Offen bleibt die Abnahme am Arbeitsplatz.

Jede Phase ersetzt ihre bisherigen Seiten im selben PR und erweitert den Browsertest.

### Phase 6 – Bedientest

- [x] Vorbereitung: Übungsmodus (`MD-Uebung.bat`, Paket `uebung/`) mit erfundenem Bestand, acht
  Aufgaben, Beobachtungsbogen, Übungs-Postausgang und «Stand der Aufgaben»; Leitfaden für die
  Moderation in [BEDIENTEST.md](BEDIENTEST.md). Im Übungsmodus erreicht kein Weg Outlook
  (Sperre im Adapter).
- [x] Beim eigenen Durchspielen behoben: Ein Rücklauf mit einer Personalnummer, die nicht im Bestand
  ist, lässt sich in der Prüfliste zuordnen. Steht der Name genau einer Person in der Kopfzeile,
  schlägt die Zeile sie zur Bestätigung vor; sonst bietet sie die Personensuche an.
- [x] Aus der Vorbereitung behoben: Wer erst nach dem Rückblickjahr eintritt, erhielt im Durchlauf
  auch einen Rückblick, der sich nicht erstellen liess und im Versand hängen blieb («nicht eindeutig
  verknüpft»). Neu ist für diese Personen nur der Ausblick vorgesehen.
- [x] Erste Rückmeldung aus dem Übungsmodus (Seiten schwer zu erfassen, Erledigtes bleibt stehen,
  unklare Begriffe, keine Rückmeldung nach einem Klick), erste Scheibe:
  - Seitenregeln in [SEITENREGELN.md](SEITENREGELN.md) mit Bausteinen (`_bausteine.html`, neue
    Klassen in `app.css`); angewendet auf zwei Musterseiten: Rückblick/Ausblick eines Gesprächs und
    eingegangenes Dokument.
  - Rückmeldung: Meldungen nach Klick zuoberst und je Art unterscheidbar; beim Absenden wird der
    Knopf gesperrt («Bitte warten …»), lange Vorgänge nennen, was läuft (`busy.js`).
  - Begriffe: «Stammdaten-Datei aus SAP» (eingehend) und «SAP-Datei» (ausgehend); «Version»,
    «Dokument» oder «Unterlagen» je nach Sinn (Tabelle 3.2, Begriffswächter).
  - Erledigtes: Im Postfach stehen verarbeitete Mails ohne Entscheid eingeklappt; die HR-Klärungen
    zeigen nur offene Anliegen, Erledigtes eingeklappt.
- [x] Seitenregeln auf alle übrigen Seiten angewendet (Heute, Durchlauf, Stammdaten-Abgleich,
  Gesprächsübersicht, Versand, Erinnern, Vorjahresziele, Eingänge mit «Alle Angaben» und Postfach,
  Akte und Personenliste, Auswertung und Export, SAP-Datei, Abschluss, Feedbacks, Einrichtung,
  Administration, Hilfe, Anmeldung, Übungsseiten). Jede Seite beginnt mit Titel und Stand, nennt
  unter «Zu tun» höchstens das, was HR jetzt entscheidet, und klappt Erledigtes, weitere Aktionen
  und den Verlauf ein. Die Hilfe ist nach Aufgaben geordnet (je Aufgabe ein Satz und die Schritte).
  - Vereinheitlichte Wörter: «Stammdaten-Abgleich» und «Stammdaten aus SAP» statt «SAP-Abgleich» und
    «SAP-Daten»; «Postfach jetzt lesen» und «Durchgang» statt «Scan» fürs Postfach («Scan» bleibt
    dem eingescannten Papier vorbehalten); «Erinnerungen an N Führungskräfte» und «Versand der
    Nachforderungen» statt «Stapel»; «Unterlagen Nr. N» statt «Ausgabe»; Kontaktstatus «Erledigt»
    statt «Abgeschlossen». Der Begriffswächter kennt «SAP-Abgleich», «Stapel» und «Postfachscan».
  - Bewusst geblieben: «Personaldossier-Ausgang» heisst der Ordner, in den die App Kopien legt;
    «Ablage im Personaldossier» heisst der Vorgang. Die Hilfe erklärt den Unterschied.
- [x] Unabhängige Durchsicht vor dem Bedientest: Zwei getrennte Agenten ohne Kenntnis dieses Plans
  und der Seitenregeln haben den Übungsmodus durchgespielt (einer als HR-Person mit Zielprüfung, einer
  nach den Heuristiken von Nielsen und den Grundlagen der Zugänglichkeit). Urteil beider: Ziel
  teilweise erreicht. Eindeutiges läuft durch und die Sammelschritte kosten zwei bis vier Handgriffe;
  aber mehrere Seiten sagten etwas Falsches über den Stand. Die Befunde sind in vier Pakete geordnet.
- [x] Paket 1 «Der gezeigte Stand stimmt» (nur Anzeige, Texte, Zähler; keine Fachregel geändert).
  Regel dazu: [SEITENREGELN.md](SEITENREGELN.md), Abschnitt 6a.
  - Gesprächsteil und Akte: Hat die heute zuständige Führungskraft die Unterlagen noch nicht, steht
    «Unterlagen noch nicht versandt» mit «Zum Versand» statt «Nichts zu tun» (z. B. nach einem
    Führungswechsel). Entschieden wird das von der Versandplanung selbst (`part_standing.py`).
    Ist der Versand nur im SAP lösbar angehalten, steht ein Hinweis «Im SAP nachtragen».
  - Akte: oben je Gespräch des laufenden Durchlaufs eine Zeile in Klartext («Rückblick 2026:
    eingegangen am …, abgeschlossen · Ausblick 2027: offen bei …, Frist …»). Die Ansicht «Alle» zeigt
    alle Zeilen; die Vorgabe heisst «Offene, Erledigte eingeklappt».
  - Eingänge: Die Meldung nach «Postfach jetzt lesen» nennt, was aus dem Durchgang wurde und was HR
    braucht, mit Link. Die Reiter zählen nur, was HR tun muss («N offen»); Nachgefordertes und
    fehlende Scans heissen «nachgefordert» und «wartet auf Scan». Das Postfach zeigt den Lesestand
    statt «0 offen». Der Hinweis zum Übernehmen nennt den Knopf erst, wenn es ihn gibt.
  - «Heute»: Unter «Zu entscheiden» steht nur, was HR in der App lösen kann. Was nur im SAP lösbar
    ist, steht darunter als «Im SAP nachtragen»; eine unvollständige Feedbacksammlung wartet.
    «Heute» und «Durchlauf» nennen dieselbe Zahl; die offenen Teile sind aufgeschlüsselt.
  - Stammdaten-Abgleich: Ein Widerspruch zeigt die widersprüchlichen Werte mit der Zeile der Datei
    (in `issues_json`, kein Schemawechsel).
  - SAP-Datei: «Bleibt vorerst draussen» ist nach Gründen aufgeteilt (nachgefordert, eingegangen,
    ausgetreten, noch nicht zurück); Personen mit nur einem Ausblick zählen nicht mehr mit. Über dem
    Knopf steht, wie viele Rückblicke ein Ersatzdatum tragen. Die Datumsregel selbst ist unverändert.
  - Abschluss: Sind Punkte offen, stehen sie zuerst; abgeschlossen wird dann mit dem Nebenknopf
    «Trotzdem abschliessen». Der Link «Anderes Rückblickjahr» heisst «Neuen Durchlauf eröffnen».
  - Hilfe: kein Aufruf mehr, jeden Eingang einzeln zu öffnen. Kontrast: Rahmen von Feldern und
    Nebenknöpfen sowie der Fokusring liegen über 3:1; kleinste Schrift in Arbeitstabellen 13 px.
  - Übungsbestand: Die erfundenen Formulare tragen ein plausibles Gesprächsdatum; genau eines trägt
    bewusst ein falsches, damit der Hinweis zum Ersatzdatum zu sehen ist.
  - Bekannte Grenzen: Die Seite «Durchlauf abschliessen» zählt weiter alles Unfertige, auch
    Nachgefordertes («Ungeprüfte PDFs») und fehlende Scans («Offene Ablagen»). Die Akte fragt neu die
    Versandplanung ab (gemessen bei 1'000 Personen und 2'000 Unterlagen: rund 0,15 Sekunden).
- [x] Paket 2 «Weniger Handgriffe» (Verhalten geändert, Entscheid des Auftraggebers liegt vor):
  - Zuordnen mit einem Klick: Klärt eine Antwort in der Prüfliste den Eingang («Ja, ist …», Beurteilung,
    Gesprächsteil), übernimmt die App ihn sofort (eigener Lauf der geklärten Rückläufe wie mit dem
    Knopf). Die Meldung lautet «Übernommen: Rückblick 2026 von …», und die Liste bleibt stehen für die
    nächste Frage. Eine Bedenkzeit gibt es nicht (Entscheid des Auftraggebers: bei vielen Eingängen
    hält sie auf). Die Zwischenseite «Ja, geklärte übernehmen» entfällt. «N geklärte übernehmen» und
    «Zurücknehmen» bleiben für Antworten, die nicht sofort übernommen werden konnten (laufende
    Übernahme, anderes Fenster, Datensicherung fehlgeschlagen). Eine Übernahme lässt sich nicht
    zurücknehmen.
  - Datensicherung bei vielen kleinen Übernahmen: Ein Lauf geklärter Rückläufe teilt die Sicherung
    des vorherigen Laufs, wenn deren Datei höchstens 15 Minuten alt ist (`return_runs.BACKUP_REUSE`).
    Ein Lauf der eindeutigen Rückläufe erstellt immer eine eigene.
  - Austritt in einem Entscheid: In «Fehlen in der Datei» steht je Person, was offen ist, und der
    Entscheid «Ausgetreten – offene Unterlagen bleiben» (Vorschlag) oder «… entfallen» in derselben
    Auswahl; der Nachfolge-Entscheid «Austritt» entfällt. «Entfallen» geht je Teil über den Entscheid
    der Teilseite (`case_requirements`), für alle Teile oder für keinen. Dasselbe für Austritte, die
    mit der Datei kommen.
  - Führungskraft über ein Suchfeld: «Zuständige Führungskraft ändern» hat ein Feld (Name oder
    Personalnummer). Ein Treffer führt direkt zur Vorschau, mehrere zu einer kurzen Liste. Die Vorschau
    nennt die Änderung in einem Satz und die Folge für den Versand; das Häkchen entfällt (signierte
    Vorschau, Revision und Fingerabdruck bleiben). Zeitraum, Begründung und OE stehen unter «Mehr».
  - Neue Personen: Nach geschriebenen Stammdaten nimmt der laufende Durchlauf die Personen, die er
    vorschlägt (`cycle_additions.proposal`), selbst auf (`take_up_by_app`, Migration 024). Die Meldung
    nennt die Zahl; unter «Durchlauf» steht die Liste «Von der App aufgenommen» mit «Doch nicht
    aufnehmen», solange am Gespräch nichts geschehen ist. Versandt wird weiterhin erst durch HR.
  - «Neu auswerten» steht eingeklappt unter «Weitere Aktionen». Die App wertet offene Eingänge selbst
    neu aus: nach dem Stammdaten-Abgleich und neu auch nach einer geänderten Zuständigkeit, einem
    Entscheid «entfällt» und einem zusätzlichen Gespräch (`return_decisions.after_change_in_app`).
  - Postfach-Automatik: in neuen Datenbanken eingeschaltet; Migration 023 schaltet eine bestehende
    einmalig ein, ausser der Schalter wurde schon von Hand bedient. Im Übungsmodus bleibt sie aus.
    Ein fehlgeschlagenes Lesen steht am Reiter «Postfach» und als Zeile auf «Heute».
  - Aufbewahrung: Die App behält die neusten 30 Datensicherungen und löscht ältere, sobald eine neue
    entsteht (`operations.prune_backups`, Einstellung `MD_BACKUP_KEEP`, mindestens 3).
  - Bekannte Grenzen: Die Wiederherstellung lehnt Sicherungen über 2 GB ab. Eine falsche
    Antwort in der Prüfliste ist sofort übernommen und nur über ein korrigiertes Dokument zu berichtigen.
    Die Automatik liest nur, wenn App und Outlook auf dem Server-PC laufen.
- [x] Paket 3 «Fachliche Regeln», vom Auftraggeber entschieden: Beim Nachversand erhalten Unterlagen mit
  abgelaufener oder weniger als 14 Tage entfernter Frist eine eigene Frist (Versandtag plus 14 Tage, vor
  dem Senden änderbar); sie gilt für Mail und Erinnerungen. Dieselbe Regel (`services/deadlines.py`) gilt
  auch für den ersten Versand, für einzeln neu erstellte Unterlagen und für die Wiederzustellung, dort ohne
  Eingabefeld; die Mail nennt je Unterlage die geltende Frist. Probezeit-Anfragen und der Versand der
  Vorjahresziele behalten ihre eigenen Fristen. Ein Erinnerungs-Entwurf in Outlook zählt
  weiterhin als Erinnerung; die Meldung sagt, dass er dort noch zu senden ist. Ein fehlendes oder
  unplausibles Gesprächsdatum in der SAP-Datei wird weiterhin ersetzt und hält nichts an.
- [ ] Paket 4 «Einheitlichkeit» (nach dem Bedientest): ein Wort je Sache, ein Ort für Meldungen, eine
  Form der Bestätigung vor Massenmails, Auswahl in der Gesprächsübersicht, deutsche Platzhalter in
  der Nachrichtenvorlage, Entwickler-Dokumente aus der Hilfe.
- [ ] Zwei bis drei HR-Personen ohne Vorwissen lösen acht Aufgaben ohne Hilfe.
- [ ] Die häufigsten Hürden beheben, Test wiederholen.

### Phase 7 – Betrieb

- [ ] Kurzanleitung: eine Seite je Aufgabe.
- [ ] Sicherung, Update und Rückfall als feste Abläufe.
- [ ] Code-Pflege in eigenen Commits: Formatierer, `routes.py` aufteilen, toten Schalter entfernen.

## 5. Arbeitsweise

- Dieses Dokument ist der einzige Stand. Jeder PR hakt hier ab. Keine weiteren Paketberichte.
- Kein Merge bei roter CI.
- Jeder PR entfernt mindestens so viele Seiten und Wörter, wie er hinzufügt.
- Jede Phase wird am Arbeitsplatz mit echten Daten abgenommen, bevor die nächste beginnt.

## 6. Alternativen

| Variante | Vorteil | Nachteil |
|---|---|---|
| **A – Oberfläche in Scheiben erneuern (gewählt)** | Fachlogik und Tests bleiben; nach jeder Phase benutzbar | Mehrere Wochen ohne neue Funktionen |
| B – Nur aufräumen (Texte kürzen, Navigation straffen) | In wenigen Tagen sichtbar | Doppelte Seiten bleiben; «ohne Hilfe bedienbar» wird nicht erreicht |
| C – Neu schreiben | Sauberer Start | Fachregeln und Tests gehen verloren; hohes Risiko, nicht empfohlen |

## 7. Entscheide

Entschieden am 13.12.:

1. Variante A, Funktionsstopp und Kernumfang.
2. Die Sichtprüfung der Unterschriften bei D/E entfällt. Es genügt der Vermerk
   «Scan erforderlich» und die Nachforderung nach der Frist.
3. Bei einem nicht lesbaren Scan ohne PDF liest HR die Beurteilung am Original ab.
4. Direktversand je Etappe mit einer Bestätigung.

Entschieden am 17.12.:

1. Hauptmenü: Heute · Durchlauf · Eingänge · Personen · Auswertung und Export. «Versand» ist ein
   Schritt im Durchlauf; «Gespräche» geht in «Durchlauf» und «Personen» auf.
2. Vorjahresziele, Feedbacks, aktualisierte Rückblicke und Ablage im Personaldossier sind keine
   Menüpunkte: eine Zeile auf «Heute», sobald etwas zu tun ist, und ein Link beim Schritt im
   Durchlauf bzw. unter «Auswertung und Export».
3. Suche in der Kopfzeile nach Name oder Personalnummer; ein eindeutiger Treffer öffnet die Person.
4. Einrichtung: Absender, Ordner und Vorlagen ändert nur das Administrationskonto; Stufen der
   Automatik jedes HR-Konto.
5. Die Phase des Durchlaufs führt die App selbst (ohne Versand «Vorbereitung», ab dem ersten Versand
   «Versand», ab dem ersten Rücklauf «Rücklauf»). Der Abschluss bleibt ein bewusster Schritt mit
   Bestätigung; «wieder öffnen» bleibt.
6. Die Handkorrektur der Fachdaten eines Falls entfällt.
7. Die Begründung ist freiwillig, wenn Zuständigkeit oder Zeitraum geändert oder ein zusätzliches
   Gespräch erfasst wird.
8. Unterlagen einzeln neu erstellen und senden bleibt als Ausnahme, nur noch als Aktion in der Akte.

Annahmen, bis sie korrigiert werden:

- Für Ausblick und Feedback genügt die eindeutige Zuordnung.
- «Scan erforderlich» bei D/E gilt wie in der Fachgrundlage für Rückblick und Ausblick
  derselben Person.
- Ein PDF wird sofort bei Eingang übergeben, auch bei D/E. Der Scan folgt zusätzlich.
