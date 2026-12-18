# HR-Betreuung vom Erststart bis zum Folgejahr

Stand: 9. Oktober 2026 · Word-/PDF-Ablauf auf `plan-b-word-pdf`.

## Wo beginne ich?

Server starten und mit dem persönlichen Konto anmelden. Bei der ersten Einrichtung
ein Administrationskonto anlegen. Unter **Einrichtung** steht oben, was noch fehlt.
Absender, Outlook-Postfach, Personaldossier-Ausgang und Word-Vorlagen trägt das
Administrationskonto dort ein; die Änderung gilt sofort, ohne Neustart. Die Stufen
der Rückläufe-Automatik ändert jedes HR-Konto. Die Einrichtung ersetzt keinen Test
von Word, klassischem Outlook, S/MIME oder Dossierablage. Bei vergessenem Passwort
ein temporäres Passwort beim Administrationskonto anfordern.

Der Serverlink steht unter Administration. Ein geprüfter Rechner-/DNS-Name kann
unter **Einrichtung → Ordner und Adresse** als «Adresse der App» hinterlegt werden; die IT muss
Namensauflösung und Zugriffe einrichten. Die Angabe allein macht den Server nicht
im Netzwerk erreichbar.

## Postfach und Ablage prüfen

Unter «Absender, Postfach und Personaldossier-Ausgang» (auf Eingänge und Administration)
stehen die geltenden Werte; geändert werden sie unter **Einrichtung**. Die App
speichert sie im Ordner `instance`; diese Dateien bearbeitet niemand von Hand.
Was der Betrieb über Umgebungsvariablen vorgibt, ist dort gesperrt.

Die Unterlagen für jede Führungskraft enthalten eine Reflexionsvorlage und eine Feedbackvorlage
zur Weiterleitung an Mitarbeitende. Das Feedback enthält bereits Name und
Personalnummer der Führungskraft. `NameMA` im Dateinamen ersetzen die Mitarbeitenden.

Die Word-Unterlagen werden direkt auf dem Server gespeichert; Outlook greift darauf zu.
Outlook erhält bis zu fünf Word-Dateien mit unterschiedlichen Namen als einzelne
Anhänge. Bei mehr Dateien oder gleichen Dateinamen erhält Outlook das ZIP. Ein
Download ist eine zusätzliche Kopie des gespeicherten ZIP. ZIP-Dateien nicht in den
Personaldossier-Ausgang kopieren: Hier legt die App die geprüften Rücklauf-PDFs automatisch
ab. Ohne eigenen Personaldossier-Ausgang verwendet die App `instance/data/dossier_ready`.

## Welche Arbeit ist als Nächstes nötig?

**Heute** zeigt, was zu entscheiden ist, worauf wir warten und was bereit ist.
**Durchlauf** zeigt fünf Schritte mit Stand und Hauptaktion: Stammdaten, Gespräche
planen, Versenden, Rückläufe, SAP und Abschluss.

Unter Durchlauf → Stammdaten eine vollständige freigegebene Stammdaten-Datei aus SAP hochladen. Eine
Teilliste kann fehlende Zuordnungen in offenen Durchläufen deaktivieren. Konflikte
an der SAP-Quelle klären und neu importieren. Das Rückblickjahr bezeichnet das
beurteilte Jahr; der Ausblick gilt für das Folgejahr. Nach Eröffnung Fälle, Umfang,
Führungslinien und Fristen prüfen. Die Phase des Durchlaufs führt die App selbst:
«Vorbereitung», ab dem ersten Versand «Versand», ab dem ersten Rücklauf «Rücklauf».
Sie löst nichts aus und muss nicht gesetzt werden.

## Rückblick Probezeit ergänzen

Öffne unter **Personen** (oder über die Suche in der Kopfzeile) die Akte der Person und wähle unter
den Rückblicken und Ausblicken **Rückblick Probezeit erfassen**. Die App schlägt Eintritt und Probezeitende der
gewählten Anstellung als Zeitraum vor. Prüfe die Daten, die zuständige Führungskraft
und die Rücklauffrist. Der bisherige Ausblick bleibt als eigener Auftrag bestehen.
Nach dem Speichern führt **Word-Vorlage für den Probezeitrückblick erstellen**
zu den Unterlagen für die Führungskraft. Erstelle dort einen Outlook-Entwurf
und bestätige den Versand nach dem Versenden in Outlook.

## Wie bearbeite ich Rückläufe und Unterbrechungen?

PDFs einlesen und am Original prüfen. **Prüfentwurf speichern** sichert auch
unvollständige Eingaben und die gewählte Zuordnung; es übernimmt keine Fachdaten.
Beim Verlassen ungespeicherter Änderungen warnt der Browser. Wenn jemand dieselbe
Prüfung inzwischen geändert hat, wird eine veraltete Speicherung abgelehnt.

**Begründet zurückstellen** ist für falsche oder nicht weiter zu bearbeitende
Eingänge vorgesehen. Benötigte ungeklärte Rückläufe offen lassen. Zurückgestellte
Dateien bleiben mit Original und Begründung über den Warteschlangenfilter auffindbar
und lassen sich wieder öffnen. Suche und Seitennavigation erschliessen die gesamte
Warteschlange.

Eine Sichtprüfung der Unterschriften durch HR gibt es nicht. Übernommene Rückblicke
und Ausblicke gehen von selbst in den Personaldossier-Ausgang. Eingang, Stand und
Original findest du in der Akte der Person: Rückblick oder Ausblick öffnen, Abschnitt
«Dokumente». Bereits eingegangene
Dokumente werden wegen einer noch offenen HR-Prüfung nicht nochmals angefordert.
Solange ungeprüfte PDFs im Eingang liegen, pausieren Erinnerungsentwürfe. Fehlende
Unterlagen, beanstandete Rückläufe und nötige Scans bleiben mögliche Erinnerungsfälle.

## Was mache ich bei Sonderfällen?

| Situation | Weiteres Vorgehen |
|---|---|
| Ereignis ohne Durchlauf | Unter Durchlauf → «Ereignisse» einem offenen Durchlauf desselben Rückblickjahres zuordnen. |
| Manuelle Fehlanlage | Ohne gespeicherte offizielle Dokumente begründet aufheben. Der Vorgang bleibt nachvollziehbar; seine Pflichten werden aufgehoben. |
| Bereits vorhandener Fall derselben Person, Anstellung und Führungslinie | Bestehenden Fall prüfen. Eine doppelte Fehlanlage aufheben; fachlich unterschiedliche Gespräche durch die zuständige Stelle klären lassen. Das Datenmodell unterstützt derzeit nur einen solchen Fall pro Durchlauf. |
| Verspäteter Rücklauf nach Austritt/Wechsel | Inaktiven Fall wählen und historische Zuordnung begründen. Dadurch wird er nicht wieder zum Versand aktiviert. Geschlossenen Durchlauf vorher wieder öffnen. |
| Alte Vorjahresziele | Unter Durchlauf → Vorjahresziele frühere DOCX-Ausblicke mit Vorschau importieren oder PDF-Ausblick unter Rückläufe als Vorjahresziele nachreichen. |
| Mehrere Vorjahresziele | Unter Durchlauf → Vorjahresziele → «Vorjahresziele und Quellen klären» anhand von PN, Anstellung und Zieljahr vergleichen und eine Quelle begründet wählen. Keine automatische Zusammenführung. Ändern sich Quellen, Auswahl neu prüfen. |
| Unterbrochener Outlook-Vorgang | Outlook auf tatsächlichen Versand/Entwurf prüfen und alte Serverprozesse beenden. Unter Versand den Vorgang als versendet oder nicht versendet und bereinigt klären. Eine Betriebssystemsperre verhindert die Freigabe eines noch laufenden Vorgangs. |
| Ablage-/Dateifehler | Netzwerk, Ordner und Rechte mit Systemadministration prüfen. Gespeicherten Status und Zielordner vor Wiederholung vergleichen. Fehlerreferenz und Zeitpunkt mitteilen. |
| Bereits abgelegtes Dokument korrigieren | Mit Dossier- und gegebenenfalls SAP-Verantwortlichen klären; abgelegte Belege werden nicht automatisch ersetzt. |

## Wie schliesse ich ab und beginne erneut?

SAP-Datei erstellen und tatsächlichen SAP-Import separat kontrollieren. Der
Export erfordert weiterhin den vollständigen führenden Fall, gegebenenfalls
einschliesslich Ausblick. «Im Personaldossier-Ausgang abgelegt» bestätigt die lokale Ablage,
nicht die Verarbeitung im Personaldossier.

Unter **Durchlauf** im Schritt 5 **Durchlauf abschliessen** wählen (in jeder Phase
möglich); **Wieder öffnen** steht danach am selben Ort. Sie zeigt offene Pflichten,
Unterschriften, Word-Versandvorgänge, noch nicht exportierte vollständige Rückblicke
sowie globale ungeprüfte PDFs und Ereignisse ohne Durchlauf. Externe Verarbeitung
prüfen. Verbleibende Aufgaben mit Begründung und zuständiger Person dokumentieren;
die Übersicht wird beim Abschluss gespeichert. Spätere Nachbearbeitung erfolgt
nach Wiederöffnung. Alte Restfälle regelmässig über die Durchlaufauswahl prüfen.

Der Folgejahreslink schlägt das nächste Rückblickjahr vor. Vor der Eröffnung einen
aktuellen vollständigen SAP-Stand bereitstellen; Fristen, Vorlagen und Vorjahresziele
erneut prüfen. Bereits erzeugte Word-Ausgaben werden bei späteren Änderungen nicht
nachträglich verändert.

## Umfang der Prüfung

Die gesamte automatisierte Suite umfasst 123 erfolgreiche Tests (Stand 10. Oktober 2026). HTTP- und Diensttests decken die neuen Arbeitswege, Parallelbearbeitung,
Warteschlangen über 100 Dateien, Quellenänderungen, Aufhebung/Zuordnung, Nachzügler,
Erinnerungen, Abschluss und unterbrochene Vorgänge mit synthetischen Daten ab.
Outlook wird in diesen Tests simuliert; es werden keine echten Nachrichten versendet.
Visuelle Browserbedienung sowie Windows/Word, S/MIME, DNS/Netzwerk, Verarbeitung im Personaldossier und tatsächlicher
SAP-Import brauchen weiterhin den [Bürotest](BUEROTEST.md). Eine Garantie für alle
organisatorischen Sonderfälle lässt sich daraus nicht ableiten.
