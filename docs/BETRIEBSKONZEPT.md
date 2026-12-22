# Betriebskonzept MD-App v2026

**Stand:** 9. Oktober 2026
**Status:** Technischer Entwurf; vor dem Produktivbetrieb durch Fachverantwortung,
Applikationsverantwortung und Informationssicherheit freizugeben.

## 1. Geltungsbereich und Betriebsmodell

Die MD-App ist eine lokale Übergangslösung für besonders schützenswerte
Personaldaten. Sie läuft auf einem verwalteten Windows-HR-Gerät und bindet standardmässig an
`127.0.0.1`. Eine Freigabe im Netzwerk, gemeinsamer Mehrplatzbetrieb oder das
Ablegen in einem nicht genehmigten Cloud-Speicher ist nicht Bestandteil dieses
Betriebsmodells.

Die produktive App verwendet das über das AFI Service Portal bereitgestellte
System-Python ohne virtuelle Umgebung. Die festgelegten Pakete werden einmalig
für das aktuelle Windows-Konto installiert. Sie kann parallel zum ABW-Tool auf
demselben Gerät betrieben werden. Beide Anwendungen müssen unterschiedliche
Ports sowie vollständig getrennte Daten-, Konfigurations- und Logverzeichnisse
verwenden; der Standardstarter verwendet `127.0.0.1:5050`. Ein vor Ort abweichend eingerichteter Netzwerkbetrieb ist separat zu dokumentieren.

Die Anwendung umfasst die SQLite-Datenbank, alle Dateien unter `instance/data`,
den konfigurierten Dossier-Übergabeordner sowie lokale Backups. Outlook und die
nachgelagerte Dossier-RPA bleiben eigenständige Systeme.

## 2. Rollen und Verantwortungen

| Rolle | Verantwortung |
|---|---|
| HR-Administration | SAP-Import, Durchläufe, Versand, Rückläufe, Freigaben und fachliche Kontrollen |
| HR-Systemadministration | Konten, Backup/Restore, Auditkontrolle, technische Konfiguration und Störungsbehebung |
| Applikationsverantwortung | Releases, Tests, Wiederanlauf und Pflege dieser Dokumentation |
| Fachverantwortung | Freigabe von Prozess, Aufbewahrung, Löschung und Berechtigungen |
| Informationssicherheit/Datenschutz | Freigabe der Schutzmassnahmen und Behandlung von Vorfällen |

Konten sind personengebunden. Systemadministrationsrechte werden nur für die
oben genannten Aufgaben vergeben. Geteilte Konten sind nicht zulässig.

## 3. Technische Ablage und Schutz

Standardmässig liegen Datenbank, Prozessdateien und Backups unter `instance/`.
Abweichende Verzeichnisse werden über die vorgesehenen Umgebungsvariablen
konfiguriert. Das Windows-Gerät und jedes externe Backup-Medium müssen
vollverschlüsselt, verwaltet und durch restriktive NTFS-Berechtigungen geschützt
sein. Backups besitzen denselben Schutzbedarf wie die Originaldaten.

Folgende Inhalte dürfen nie in Git gelangen: produktive Datenbank, Stammdaten-Dateien aus SAP, erstellte SAP-Dateien,
Word-Vorlagen, Word-Ausgaben, Rückläufe, PDFs, Dossier-Dateien, Backups und Schlüssel. Die
vorhandene `.gitignore` ist nur eine zusätzliche Schutzschicht und ersetzt keine
Zugriffskontrolle.

## 4. Backup

Die Systemadministration erstellt in der Administrationsansicht ein vollständiges
ZIP-Backup. Es enthält:

- eine konsistente SQLite-Kopie über die SQLite-Backup-API,
- sämtliche Prozessdateien im Storage-Verzeichnis,
- den Dossier-Übergabeordner, sofern er ausserhalb des Storage-Verzeichnisses liegt,
- ein Manifest mit Dateigrössen und SHA-256-Prüfsummen.

Empfohlener, noch freizugebender Rhythmus: an jedem Arbeitstag mit Änderungen
sowie unmittelbar vor Importen, Releases oder administrativen Eingriffen. Eine
Kopie soll auf einem getrennten, genehmigten und verschlüsselten Medium liegen.
Der Download im Browser gilt erst nach kontrollierter Ablage auf diesem Medium als
erfolgreiche Datensicherung.

Die App erstellt zusätzlich von selbst eine Sicherung vor jedem Sammelschritt (Übernahme
von Rückläufen, Übernahme einer Stammdaten-Datei, Entscheide im Abgleich, Wiederherstellung).
Im Ordner der Sicherungen bleiben die neusten 30; ältere löscht die App, sobald eine neue
entsteht (`MD_BACKUP_KEEP`, mindestens 3). Diese Sicherungen liegen auf demselben Gerät
wie die App: Sie erlauben, einen Sammelschritt rückgängig zu machen, und ersetzen die Kopie
auf dem getrennten Medium nicht.

## 5. Restore und Wiederanlauf

Ein Restore darf nur durch die HR-Systemadministration und möglichst im
Vier-Augen-Prinzip erfolgen.

1. Anwendung für weitere Bearbeitung sperren und Ursache dokumentieren.
2. Gewünschtes Backup anhand Datum und Herkunft identifizieren.
3. In der Administrationsansicht das ZIP wählen und `WIEDERHERSTELLEN` bestätigen.
4. Die Anwendung erzeugt zuerst ein Sicherheitsbackup des aktuellen Zustands.
5. Archivpfade, Vollständigkeit, Prüfsummen, SQLite-Integrität und erwartete
   Tabellen werden geprüft.
6. Datenbank und Dateien werden ersetzt; bei einem technischen Fehler wird auf
   den vorherigen Zustand zurückgerollt.
7. Nach dem Restore neu anmelden und Stichproben für SAP-Datenstand, offenen
   Durchlauf, Rückläufe und Dossier-Übergabe durchführen.
8. Ergebnis und verwendetes Backup im Audit und im Betriebsjournal festhalten.

Ein Restore-Test mit einer separaten Testkopie ist mindestens quartalsweise sowie
nach Änderungen der Ablagestruktur durchzuführen. Ein Backup gilt erst nach einem
erfolgreichen Restore-Test als nachgewiesen wiederherstellbar.

## 6. Audit und Überwachung

Die Administrationsansicht zeigt die letzten 200 Audit-Einträge mit Zeitpunkt,
Konto, Aktion, Objekt und strukturierten Details. Protokolliert werden insbesondere
Anmeldung, fehlgeschlagene beziehungsweise begrenzte Anmeldeversuche,
Benutzerverwaltung, SAP-Import, Durchlauferöffnung, Word-Ausgaben, Rückläufe,
Korrekturen, Dokumentersetzungen, Exporte, Backup und Restore.

Passwörter, eingegebene E-Mail-Adressen fehlgeschlagener Anmeldungen und
Dateiinhalte werden nicht im Audit gespeichert. Die Systemadministration prüft das
Audit nach Störungen, vor und nach Restores sowie regelmässig auf unerwartete
administrative Aktionen.

## 7. Aufbewahrung und Löschung

Für produktive Personaldaten ist noch eine verbindliche Aufbewahrungs- und
Löschregel durch die Fachverantwortung und den Datenschutz festzulegen. Bis zu
dieser Freigabe löscht die Anwendung weder Falldaten noch Backups automatisch.
Das verhindert unkontrollierten Datenverlust, ist aber keine zulässige dauerhafte
Aufbewahrungsregel.

Vor Produktivstart sind mindestens festzulegen:

- Frist je SAP-Import, Arbeitsmappe, Rücklauf, offiziellem Dokument und Audit,
- Backup-Rotation und Zahl der getrennten Generationen,
- Verantwortliche Person und Nachweis der periodischen Löschung,
- Vorgehen bei Austritt, Rechtsstreit, Sperrfrist oder Akteneinsicht.

## 8. Störung und Sicherheitsvorfall

Bei Verdacht auf Datenabfluss, Malware, Verlust des Geräts oder unberechtigten
Zugriff wird die Bearbeitung gestoppt, das Gerät gemäss interner Vorgabe isoliert
und die zuständige Informationssicherheits-/Datenschutzstelle beigezogen. Audit,
Backup und betroffene Dateien werden beweissicher erhalten; es erfolgen keine
eigenmächtigen Bereinigungen.

Vorgeschlagene, noch freizugebende Ziele sind ein maximaler Datenverlust von einem
Arbeitstag (RPO) und ein Wiederanlauf innerhalb von vier Arbeitsstunden (RTO).

## 9. Freigabecheckliste vor Produktivbetrieb

- [ ] Rollen und namentliche Verantwortungen genehmigt
- [ ] verwaltetes und vollverschlüsseltes Windows-Gerät bestätigt
- [ ] produktive Verzeichnisse und NTFS-Berechtigungen geprüft
- [ ] S/MIME-Ablauf mit produktivem Outlook und Zertifikat nachgewiesen
- [ ] getrenntes verschlüsseltes Backup-Medium festgelegt
- [ ] vollständiger Backup-/Restore-Test protokolliert
- [ ] RPO, RTO, Backup-Rotation, Aufbewahrung und Löschung freigegeben
- [ ] Incident- und Stellvertretungsweg bekannt
- [ ] keine echten Personaldaten im Git-Repository vorhanden

## Zugriffslink und lokale Konfiguration

Administration zeigt Rechnername, vom Starter gemeldete Bindung und Port sowie
die optionale Adresse der App (unter **Einrichtung → Ordner und Adresse**). Ein DNS-Name vermeidet einen IP-Link, sofern die
Namensauflösung von den HR-PCs funktioniert und bei IP-Wechsel aktualisiert wird.
Die tatsächliche Netzwerkfreigabe, TLS und Betriebsverantwortung sind vor Ort zu
dokumentieren. Die Linkeinstellung ändert keine Netzwerkfreigaben.

Die Einrichtung (`instance/organisation.json`, `instance/word_config.json`) und die
Word-Vorlagen (`instance/vorlagen/`) sind zusätzlich zum Prozessbackup zu sichern. Die
historische Oberfläche bleibt standardmässig mit `LEGACY_WORKBOOKS: "disabled"`
ausgeblendet. Aktueller Abnahmelauf: [Bürotest](BUEROTEST.md).


## Eigenständige HR-Betreuung

In der App stehen **Hilfe → Einrichtung**, die **vollständige Arbeitsliste** und
konkrete Hinweise zur Fehlerbehebung zur Verfügung. PDF-Prüfungen lassen sich als
Entwurf speichern, begründet zurückstellen und wieder öffnen. Die Warteschlange
ist durchsuchbar und in Seiten unterteilt; parallele Änderungen werden erkannt.
Eingegangene Dokumente lösen keine Nachforderung wegen offener HR-Prüfung aus.
Ungeprüfte PDF-Eingänge pausieren die Erstellung von Erinnerungen.

Unter **Stammdaten** können frühere DOCX-Ausblicke mit Vorschau importiert und
konkurrierende Zielquellen begründet ausgewählt werden. Ereignisse ohne Durchlauf
können zugeordnet, Fehlanlagen ohne Belege aufgehoben und verspätete Rückläufe
inaktiven Fällen begründet zugeordnet werden. Vor Bearbeitung geschlossener
Durchläufe diese wieder öffnen. Unterbrochene Outlook-Vorgänge dürfen erst nach
Prüfung in Outlook und Beendigung alter Serverprozesse geklärt werden.

Der Jahresabschluss verlangt eine Prüfung der externen Verarbeitung; offene
Aufgaben benötigen eine Restfallbegründung und eine verantwortliche Person.
Der Folgejahreslink bereitet das nächste Rückblickjahr vor. Die neuen Tabellen
werden beim App-Start ergänzt; bestehende Fachdaten bleiben erhalten.

Bedienung, Grenzen und Zuständigkeiten: [HR_BETREUUNG.md](HR_BETREUUNG.md).
Die Anwendung bestätigt weder SAP-Import noch Dossier-RPA-Verarbeitung automatisch.
