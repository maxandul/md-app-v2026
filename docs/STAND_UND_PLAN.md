# MD-App: Stand und Plan

Stand: 13. Dezember 2026, geprüft auf `main` (`d90524c`).
Dieses Dokument ist als **einziger Einstieg** für die Weiterarbeit gedacht. Es ersetzt
`STATUS.md`, `docs/START_HIER_MD_App_2026.md` und `docs/RELEASEPLAN_MD_APP_2026.md`
als Standanzeige, sobald Phase 0 erledigt ist. Die Fachregeln bleiben in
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
- **Die Abnahme am Arbeitsplatz ist offen.** Die Punkte A1–A3 aus dem bisherigen
  Releaseplan (Bedienung, Outlook/S-MIME/SAP/RPA, echter Altbestand) sind nie
  durchgeführt worden. Die letzten vier PRs sind Einzelkorrekturen aus genau solchen
  Praxistests. Dort liegen die noch unbekannten Fehler.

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

### 3.3 Messbare Ziele

| Kennzahl | Heute | Ziel |
|---|---|---|
| Seiten (GET) | 87 | rund 40 |
| Fester Oberflächentext | rund 16'000 Wörter | höchstens 6'000 |
| Felder für einen eindeutigen PDF-Rücklauf | 132 sichtbar | 0 (automatisch) bzw. eine Bestätigung |
| Aufgaben auf «Heute» nach Versand an 1'100 Personen | über 2'000 | nur echte Entscheide |
| Bedientest: Aufgaben ohne Hilfe gelöst | nicht gemessen | 8 von 8 |

## 4. Plan

Grundsatz: **Fachlogik, Datenbank und Tests bleiben. Erneuert wird die Oberfläche,
Bereich für Bereich.** Bis Phase 3 abgeschlossen ist, kommen keine neuen Fachfunktionen dazu.

### Phase 0 – Stabilisieren

- [ ] Die zwei roten Tests beheben (Übungs-App mit vollständigen SAP-Spalten).
- [ ] Branch-Schutz: Merge nach `main` nur bei grüner CI.
- [ ] Den A-bis-Z-Durchgang als automatischen Browsertest in die CI aufnehmen.
- [ ] Startdatei für die Übungs-App mit erfundenen Daten bereitstellen.
- [ ] Dokumentation bereinigen: dieses Dokument als Einstieg, `STATUS.md` und README
      richtigstellen, Paket- und Etappenberichte nach `docs/historisch/` verschieben.
- [ ] Erledigte Remote-Branches nach Prüfung löschen.

### Phase 1 – Praxistest am Arbeitsplatz

- [ ] Kurzes Prüfprotokoll mit zwölf Schritten durchführen (Windows, Outlook, S/MIME,
      echte Vorlagen, echte PDFs, SAP-Export, Roboterordner). Je Schritt: geht oder
      geht nicht, mit Meldung.
- [ ] Ergebnis als Fehlerliste (GitHub-Issues) festhalten.

Diese Phase kann nur am Arbeitsplatz erfolgen. Sie läuft parallel zu Phase 0.

### Phase 2 – Funktionsfehler beheben

- [ ] Fehler aus Phase 1 nach Schwere beheben, je Fehler ein Test.
- [ ] Befunde aus 2.4: Datumsformat, berechnete Durchlauf-Phase, falsche Links,
      Mailvorschau ohne Absender, Erstimport ohne Einzel-Folgeprüfung.

### Phase 3 – Oberfläche nach Aufgaben neu ordnen

Fünf Scheiben. Jede ist für sich lauffähig, entfernt die abgelösten Seiten im
selben PR (alte Adressen leiten um) und erweitert den Browsertest.

- [ ] **S1 Gerüst:** Navigation, Seite «Heute», Suche in der Kopfzeile, Datums- und
      Begriffsgrundlage, Seitenregeln als gemeinsame Bausteine.
- [ ] **S2 Durchlauf:** Schritte mit berechnetem Stand, Stammdaten, ein einziger Versandweg.
- [ ] **S3 Eingänge:** Automatik für eindeutige Rückläufe einschaltbar, Ausnahmeliste,
      kompakte Prüfung mit aufklappbaren Details.
- [ ] **S4 Personen:** eine Akte je Person, eine Gesprächsliste mit gespeicherten Sichten.
- [ ] **S5 Abschluss:** SAP-Datei, Feedbacks, Auswertung, Einrichtung in der Oberfläche.

### Phase 4 – Bedientest

- [ ] Zwei bis drei HR-Personen ohne Vorwissen lösen acht Aufgaben ohne Hilfe.
- [ ] Die häufigsten Hürden beheben, Test wiederholen.

### Phase 5 – Betrieb

- [ ] Kurzanleitung: eine Seite je Aufgabe.
- [ ] Sicherung, Update und Rückfall als feste Abläufe.
- [ ] Code-Pflege in eigenen Commits: Formatierer, `routes.py` aufteilen, toten Schalter entfernen.

## 5. Arbeitsweise

- Dieses Dokument ist der einzige Stand. Jeder PR hakt hier ab. Keine weiteren Paketberichte.
- Kein Merge bei roter CI.
- Während Phase 3 entfernt jeder PR mindestens so viele Seiten und Wörter, wie er hinzufügt.
- Praxisfehler kommen auf die Fehlerliste und werden gebündelt behoben. Sofort
  korrigiert wird nur, was die Arbeit blockiert.

## 6. Alternativen

| Variante | Vorteil | Nachteil |
|---|---|---|
| **A – Oberfläche in Scheiben erneuern (empfohlen)** | Fachlogik und 700 Tests bleiben; nach jeder Scheibe benutzbar | Mehrere Wochen Disziplin ohne neue Funktionen |
| B – Nur aufräumen (Texte kürzen, Navigation straffen) | In wenigen Tagen sichtbar | Doppelte Seiten bleiben; «ohne Hilfe bedienbar» wird nicht erreicht |
| C – Neu schreiben | Sauberer Start | Fachregeln und Tests gehen verloren; hohes Risiko, nicht empfohlen |

## 7. Offene Entscheide

1. Welche konkreten Fehler sind in den eigenen Tests aufgetreten, vor allem unter
   Windows mit Outlook und echten Daten?
2. Funktionsstopp und Variante A bestätigen?
3. Kernumfang festlegen. Vorschlag für den Kern: Durchlauf mit Stammdaten und Versand,
   Rückläufe, Erinnern, SAP-Datei, Person bearbeiten. Vorschlag für «später, vorerst
   unter Weitere Funktionen»: Auswertungen, Feedback-Bündelung, Postfach-Automatik,
   Sonderwege der Vorjahresziele.
