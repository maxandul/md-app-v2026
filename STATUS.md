# Stand der MD-App

Stand: 13. Dezember 2026.

- Alle bisherigen Pakete sind in `main` zusammengeführt. Es gibt eine Oberfläche;
  Installation über `INSTALL_MD.bat`, täglicher Start über `MD-Web.bat`.
- Am Arbeitsplatz läuft der Hauptweg: SAP-Import, Durchlauf, Word-Pakete,
  Outlook-Versand, PDF-Rücklauf, Dossierablage, SAP-Datei und Abschluss.
- Das Hauptproblem ist der Handaufwand: Heute verlangt jeder Schritt eine
  Einzelprüfung. Bis die Oberfläche nach Plan erneuert ist, kommen keine neuen
  Fachfunktionen dazu.
- Phase 0 «Stabilisieren» ist bis auf den Branch-Schutz erledigt: grüne Testsuite,
  ein automatischer A-bis-Z-Durchgang (`tests/test_end_to_end_walkthrough.py`) und
  eine bereinigte Dokumentation. Als Nächstes folgt Phase 1 «Rückläufe ohne
  Einzelprüfung», beginnend mit dem Trockenlauf.

Befund, Zielbild, Phasen und Entscheide stehen ausschliesslich in
[Stand und Plan](docs/STAND_UND_PLAN.md). Dieses Dokument ist der einzige Einstieg
für die Weiterarbeit. Die Fachregeln stehen in der
[Fachgrundlage](docs/MD_App_2026_Grundlagen.md), Installation und Betrieb in
[Einrichtung und Betrieb](docs/START_NEUE_HR_VERSION.md). Frühere Paket- und
Etappenberichte liegen unter [`docs/historisch/`](docs/historisch/).
