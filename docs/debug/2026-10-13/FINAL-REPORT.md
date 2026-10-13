# Abschlussbericht: InfDB, 13.10.2026

Die Sitzung ist mit committed und nach GitLab gepushtem Code abgeschlossen. Es wurden keine MRs nach develop gemergt und keine Nachrichten an Beneharo/Kadir versandt. Die Gesamtaufgabe „alles grün“ ist ausdrücklich noch nicht vollständig erreicht: zwei bekannte Punkte bleiben offen.

## Committed und veröffentlicht

| Bereich | Branch/Commit | Ergebnis |
| --- | --- | --- |
| !157 | ci/uv-lock-proxmox-runner, be3f6c1c | [#941579](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941579), Passed |
| !158 | fix/plz-arcgis-layer-4, f3e6ceee | [#941580](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941580), Passed |
| !159 | fix/import-robustness, 67d0aa4d | [#941582](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941582), Passed |
| !160 | fix/shared-import-volume, 7541fe32 | [#941679](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941679), automatische Jobs Passed |
| !161 | style/ruff-green, a1c69a24 | [#941680](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941680), Warning wegen manuellem Leser-Test; sämtliche automatischen Jobs inklusive Ruff Passed |
| konsolidierter Codex-Branch | codex/rebase-consolidated-fixes-2026-10-12, 4f514717 | [#941686](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941686), Warning ausschließlich wegen Security |

Der Stack enthält CI-, Lock-, Formatierungs-, Importer- und Shared-Volume-Fixes. Die zusätzlichen Mixed-Use-, Bevölkerungs-/Haushalts-, Provider-, Metadata-, Sunpot- und breiteren Test-/Typreparaturen liegen im konsolidierten Codex-Branch. Sie sind nicht in !157–!161 enthalten. Für den Codex-Branch wurde kein zusätzlicher MR erstellt; Branch und Dokumentation stehen bereits auf GitLab zur Verfügung.

## Finaler Testlauf

Der konsolidierte GitLab-Lauf #941686 wurde am 13.10.2026 um 21:54 CEST abgeschlossen. Der [Testreport](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941686/test_report) meldet 728 Testfälle, 0 failures und 0 errors. Diese Zahl bezeichnet die gemeldeten Fälle und ist keine Aussage, dass jeder bedingte Fall ohne Skip ausgeführt wurde. Die echten SQL-Regressionen haben einen eigenen bestandenen Pflichtjob.

Bestanden: import-lock, setup, test, database-regressions, shared-import-volume, lint, pre-commit-hook, type-check, pages und pages:deploy. Nicht bestanden: security, advisory. Der zusätzliche manuelle parallel-import-Job dieses konsolidierten Laufs wurde nicht gestartet, weil die gleichartige Abnahme im finalen Stack bereits am Speicherplatz scheiterte.

Zusätzliche Nachweise auf Proxmox: Root 387 bestanden, keine Skips im aktivierten Root-Aufruf; 17 Mixed- und 11 Heat/LHD/Jahres-SQL-Fälle bestanden; vier echte Dateirennen vorher fehlgeschlagen und danach bestanden, auch isoliert; 30 zuletzt betroffene Importer-Verträge bestanden. Der finale GitLab-Lauf prüft den gesamten Projektumfang erneut.

## Offener Punkt 1: Runner-Kapazität für zwei LoD2-Importe

Im finalen Leserjob [#3768118](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/jobs/3768118) war die einmalige Cache-Befüllung erfolgreich (exit 0). Nach Neustart der Vorbereitungsdatenbank liefen A und B gleichzeitig mit denselben vorbereiteten Dateien und eigenen Ports/DBs. Beide endeten mit exit 1. Das A-Log belegt PostgreSQL „could not extend file … No space left on device“ während des CityDB-/LoD2-Imports; danach geht die Datenbank in recovery mode. Der Tabellenvergleich und die abschließende Dateimanifest-Prüfung konnten nicht abgeschlossen werden.

Das ist ein nachgewiesenes Kapazitätsproblem, kein neuer Ruff-Fehler. Der physische Runner-Datenträger hat 100 GB; vor dem Lauf waren nur wenige GB frei. Die gemeinsame Paketablage und das gezielte CI-Cleanup haben Leaks/Doppelbelegung reduziert, reichen aber für diese zwei vollständigen LoD2-DB-Importe nicht aus. Der vollständige Leser-Ende-zu-Ende-Test bleibt offen. Ohne erfolgreichen Lauf geben wir keine abgeschlossene LoD2-Parallelabnahme an.

Vereinbarter Betriebsmodus: Eine Instanz lädt und bereitet die Daten vollständig vor; danach zwei parallele Leser in eigene DBs. **Parallele Downloads oder Cache-Aktualisierungen mehrerer Instanzen werden nicht unterstützt.** Der bestandene shared-import-volume-Test belegt den Volume-Datenerhalt; er ersetzt den vollständigen LoD2-Leser-Test nicht.

In dieser Abschlussphase wurden keine weiteren Kapazitätsumbauten begonnen. Das Test-Cleanup und der eigene isolierte Mixed-Diagnosecontainer wurden kontrolliert/bereinigt. Produktionsdaten und nicht zur Sitzung gehörende Volumes wurden nicht gelöscht. Als Folgeaufgabe braucht der Runner ausreichenden separaten Platz für beide Testdatenbanken oder ein entsprechend dimensioniertes Testsystem, anschließend denselben Leser-Test mit unveränderten Erfolgskriterien.

## Offener Punkt 2: konsolidierter Security-Scan

Der strenge Scan bleibt auf LOW eingestellt und findet 325 dokumentierte Befunde: 305 LOW und 20 MEDIUM, darunter 202 B101-Testassertionen; keine Analysefehler. Der vollständige Vorschlag mit Stellen und Begründungen steht in SECURITY-REVIEW.md. Vorgeschlagene Test-/regelbezogene Ausnahmen wurden nicht angewandt.

Die automatische Freigabeprüfung hat deren Umsetzung ohne ausdrückliche Zustimmung abgelehnt, weil Ausnahmen echte Befunde verdecken könnten. Deshalb bleibt der Security-Job rot und die Pipeline auf Warning. Die Medium-Profil-Prüfung des Stacks ist davon getrennt und besteht; sie bedeutet nicht, dass sämtliche LOW-Befunde beseitigt sind.

## Was wir bei Mixed Use geändert haben

- Neue Mixed-Spalten werden auch in bestehenden Tabellen ergänzt, ohne vorhandene Daten zu löschen.
- Die Quotenstufe respektiert not-active; die konfigurierte Indikatorauswahl wird tatsächlich verwendet und validiert.
- Größte-Reste-Verteilung erhält bekannte Zellbevölkerungen exakt, statt künstliche Mindestbelegungen zu erzeugen.
- Fehlende Bevölkerung bleibt unbekannt; null Personen ergeben null Personen/Haushalte; ungültige Haushaltsgrößen verursachen keine Division durch null.
- Eine SQL-Zellbilanz unterscheidet ausgeglichene, fehlende und unzuordenbare Fälle; echte Summenabweichungen brechen den Lauf ab.
- Optionale TABULA-/Provider-/Schema-Verträge und der Entrypoint sind korrigiert.

Die historischen Klassifikationsannahmen sind damit nicht als fachlich optimiert oder empirisch genauer bewiesen. Neuburg-Referenzen und frühere Street-View-Stichproben müssen weiterhin lokalisiert und unabhängig ausgewertet werden. Das Hinzufügen von Spalten berechnet bestehende Ergebnisse nicht automatisch neu. Die vollständige Gemeindebilanz einschließlich vorgelagert ausgeschlossener Quellzellen bleibt eine Folgeaufgabe.

## Übergabe und Arbeitsorte

TEAM-HANDOVER.md enthält den vorbereiteten Text für Beneharo/Kadir, die konkrete Branch-Aufteilung, die Integration nach dem Stack und die Betriebshinweise. MIXED-BUILDING-REPORT.md enthält Ursachen, fachliche Grenzen und Literatur. CHANGE-OVERVIEW.md beschreibt alle Reparaturgruppen; SESSION-JOURNAL.md hält die Arbeit chronologisch fest.

Code, Installationen, Docker und Tests: Proxmox unter /home/infdb-admin/infdb-ci-debug-2026-10-13. GitLab wurde in Chrome bedient. Mac: bereinigte Dokumentation, private temporäre Logs und Bare-Git-Transport; keine InfDB-Testausführung. GitHub bleibt Spiegel.

Der abschließende Dokumentationscommit ändert ausschließlich Berichte. Der geprüfte Produktcode ist 4f514717. Für diesen reinen Berichtscommit wird CI per [skip ci] nicht erneut ausgeführt; das ist kein grüner Teststatus und ersetzt den ausdrücklich verlinkten finalen Lauf #941686 nicht.
