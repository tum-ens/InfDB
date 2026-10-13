# Änderungsübersicht der Sitzung vom 13.10.2026

## Ergebnis und Grenzen

Die Stack-Stufen !157–!159 sind vollständig in GitLab abgenommen. Die automatischen Jobs des D/E-Zwischenstandes bestanden ebenfalls; der finale Supportvertrag liegt in D 7541fe32 und E a1c69a24. Die finale E-Pipeline #941680 einschließlich manuell gestartetem Leserjob #3768118 ist die maßgebliche Abschlussprüfung. Ihr Ergebnis wird in GitLab und im Abschlussbericht kontrolliert, nicht vorweggenommen.

Der konsolidierte Branch enthält die zusätzlichen Mixed-Use-, Metadata-, Sunpot-, Test- und Typreparaturen. Diese Änderungen sind nicht Bestandteil von !157–!161. Auf Proxmox bestehen 387 Root-Tests, die vorher separat ausgeführten 28 echten SQL-Regressionen und die zuletzt betroffenen 30 Importer-Verträge. Dessen strenger Security-Scan hat 325 dokumentierte Befunde (202 davon Testassertionen); vorgeschlagene Ausnahmen sind nicht angewandt. Vollständiges Security-Grün bleibt offen.

TEAM-HANDOVER.md erklärt die Branch-Aufteilung, die konkreten Mixed-Änderungen, deren Auswirkungen nach Neuberechnung und den Nachrichtentext für das Team.

## Wo wurde gearbeitet?

- Code, Paketinstallation, Docker, Reproduktionen und Tests: `infdb-gitlab-runner`, Proxmox, unter `/home/infdb-admin/infdb-ci-debug-2026-10-13`.
- Diagnosecheckout: `rebase`; vollständige Originalhistorie für Veröffentlichung: `publish/rebase`.
- Einzelne Stack-Stufen: `publish/stack-a` bis `publish/stack-d`; Remix: `publish/stack`.
- Mac: Journal, Bericht und Bare-Git-Transport. Keine InfDB-Tests und keine produktiven Codeausführungen auf dem Mac.
- GitLab: Browserprüfung und Retries in Chrome; Veröffentlichung als reguläre Fast-forward-Pushes. Kein Force-Push und kein Merge in develop.
- GitHub: Spiegel; keine zusätzliche GitHub-Testpipeline aufgebaut.
- Bestehende Datenbanken und Importdaten blieben unverändert. DB-Tests verwendeten eigene isolierte Container. An Beneharo oder Kadir wurde keine Nachricht versandt.

## Gemeinsame Reparaturen für alle Stack-Stufen

### Abhängigkeiten und Lockfiles

Die Paketdefinitionen und die tatsächlich eingecheckten Locks müssen dieselben Anforderungen enthalten. `python-dotenv` wurde auf `>=1.2.2,<2` angehoben; die geprüfte Auflösung verwendet 1.2.4. Damit wird das zuvor gefundene Dotenv-Symlink-Problem aus CVE-2026-28684 durch die gepatchte Abhängigkeit behandelt.

Bei der Übertragung von E nach A hatte ich zunächst das Lockfile, aber nicht die entsprechende Dotenv-Zeile im Importer-Manifest übernommen. Die neue !157-Pipeline #941570 erkannte das korrekt im Pflichtjob `import-lock`. Ich habe genau die fehlende Manifeständerung ergänzt, den Lock aus der tatsächlichen Stage-Konfiguration prüfen lassen und anschließend alle fünf Importer-Lockchecks im identischen CI-Container bestanden. Der Check wurde nicht abgeschwächt.

Die vorhandene SQLAlchemy-Begrenzung unter 2.1, der psycopg2-Treiber, die PLZ-Layer-Änderung und die Volume-Regeln wurden erhalten. Es wurden keine späteren Feature-Stufen rückwärts in A übernommen.

### Ruff, Formatierung und Hooks

- Ungenutzte Importe bereinigt und öffentliche PyInfDB-Reexports vollständig in `__all__` aufgeführt.
- Importreihenfolge, überlange Zeilen und Python-Formatierung korrigiert.
- Tatsächlich optionale `host`-/`config_path`-Parameter und Rückgabewerte richtig annotiert.
- Den fehlerhaften DataFrame-Zugriff bei der U-Wert-Berechnung korrigiert; Regression im Heat-Testumfang.
- PostgREST-PathLike-Verarbeitung über `os.fspath` korrigiert.
- Die vorhandene UTF-16LE-Test-README mit gleichem Inhalt nach UTF-8 konvertiert; CRLF-Dateien normalisiert.
- Whitespace und fehlende Zeilenenden durch die bereits bestehenden Hooks korrigiert. Deshalb umfasst der gemeinsame A-Commit 314 Dateien; der große Anteil sind mechanische Normalisierungen.
- Der UTF-8-Hook hat einen Python-Fallback für Runner ohne `isutf8`; eine absichtlich ungültig kodierte Datei bleibt eine echte Negativprüfung.
- Compose mit `!reset` erhält eine eigene YAML-Syntaxprüfung; normales YAML behält die reguläre Prüfung.

Die Hooks wurden zuletzt in den vollständigen Originalhistorien-Checkouts ausgeführt. Das war nötig, weil der erste Diagnose-Snapshot durch Ignore-Regeln einzelne tatsächlich getrackte Alias-/Compose-Dateien nicht im Index hatte. Ein Snapshot-Hooklauf allein genügte daher nicht als Nachweis.

### Sichere Import-Kommandos

PLZ-Downloads akzeptieren HTTP/HTTPS und verwenden ein Timeout. Die vorhandene ArcGIS-Regenerations-/FeatureCollection-Prüfung aus !158 bleibt erhalten. Raster-Nacharbeiten mit psql verwenden Argumentlisten; die notwendige raster2pgsql-Pipeline verwendet explizites Bash-`pipefail`. Dadurch wird ein fehlgeschlagener Produzent nicht durch ein erfolgreiches psql am Ende der Pipeline verdeckt.

### Stack und GitLab-Transport

Ich habe die gemeinsamen Korrekturen von A über B, C und D nach E vorwärts gemergt. Konflikte wurden so gelöst, dass jede Stufe ihre ursprünglichen Feature-Änderungen behält. Danach wurden die jeweiligen Checks auf Proxmox ausgeführt, die Commits als Git-Bundles transportiert und die vorhandenen GitLab-Branches regulär aktualisiert.

## Warum die Artefakt-Retries nötig waren

Der neuere manuelle Paralleltest #3767546 hat eine andere Ursache als die älteren HTTP-500-Uploads: PostgreSQL und der Artefaktprozess meldeten vollen Runner-Speicher. Beide Ziel-DB-Ports waren getrennt; das gemeinsame Test-Importvolume blieb leer. Der Lauf belegt daher kein Dateirennen. Eindeutig disposable CI-Ressourcen und reproduzierbare Diagnose-Caches wurden bereinigt; 4,2 GB sind wieder frei. Die CI-Cleanup-Regression scheitert am alten direkten Compose-Aufruf und besteht mit dem umgebungsinitialisierenden InfDB-Wrapper. Die neue reale Parallel-Abnahme ist noch offen.

Der zweite reale Versuch #3767672 erreicht bereits Importarbeiten, scheitert aber ebenfalls an vollem Speicher. Seine Artefakte werden erfolgreich hochgeladen. Die Testdatenbanken werden mit dem ersten Fix entfernt, die beendeten Importcontainer bleiben zurück. Jeder enthält rund 976 MB eigenen uv-Paketcache. Der anschließende Ressourcenfix entfernt alle Container über die exakten CI-Projektlabels und verwendet für die Testkopien einen gemeinsamen jobeigenen Paketcache mit getrennten, hardlinked venv-a/venv-b. Datenvolume, Quellenauswahl, Scope, zwei Prozesse und Vergleichskriterien bleiben unverändert. Zwei gezielte Tests einschließlich echter Compose-Syntaxprüfung bestehen; neue D/E-Commits a2ca73f/bc854039. Die reale Abnahme steht noch aus.

Die ursprünglichen Root-Testjobs hatten 18 bestandene Tests und zehn vorhandene bedingte Skips. Erst der JUnit-/Artefakt-Upload scheiterte mit HTTP 500 am GitLab-Endpunkt. Wiederholungen bestanden einschließlich Upload; die nachfolgenden Lintstufen wurden dadurch überhaupt ausgeführt. Die interne Ursache des HTTP 500 ist ohne GitLab-Serverlogs nicht nachgewiesen.

Das Problem war somit für diese Jobs ein Uploadfehler nach dem Testlauf. Die danach sichtbaren Lint-, Typ- und Dependencyfehler waren zusätzliche echte Aufgaben und wurden separat repariert.

## Zusätzliche Reparaturen des konsolidierten Branches

### Mixed Use: echte Verarbeitungsfehler

1. **Upgrade bestehender Datenbanken:** Vier neue Mixed-Felder wurden zuvor nur bei einer neuen Tabelle angelegt. Wiederholbare ALTER-Schritte ergänzen sie auch im Altschema, ohne vorhandene Daten zu löschen.
2. **Ausschalter:** Die Zensus-Quotenstufe beachtete `not-active` nicht. Sie respektiert jetzt denselben Ausschalter wie die vorherige Promotion.
3. **Indikatorauswahl:** Die konfigurierte Ausschlussliste hatte keine Wirkung. Entrypoint und SQL reichen die validierte Auswahl jetzt durch; eine leere Liste deaktiviert diese Ausschlüsse.
4. **Konfigurationsprüfung:** Unbekannte Indikatoren, ungültige Anteile, negative Entfernungen und nichtendliche Zahlen werden vor den SQL-Schritten abgelehnt.
5. **Bewohnerverteilung:** Die frühere Mindestbelegung erzeugte bei einer Zellbevölkerung von 0, 1 oder 2 bereits zusätzliche Personen. Größte-Reste-Verteilung erhält die bekannte Zellbevölkerung exakt und deterministisch.
6. **Unbekannte Werte:** Fehlende Bevölkerung bleibt unbekannt; null Personen ergeben null Personen und null Haushalte. Eine fehlende/nichtpositive Haushaltsgröße verursacht keine Division durch null.
7. **Zellbilanz:** Eine temporäre Bilanz weist Summenabweichungen und Zellen ohne geeignete Wohnfläche aus. Ein echter Summenfehler bricht den SQL-Lauf ab. Die Bilanz umfasst die vorbereiteten Zellen; eine vollständige Gemeindebilanz muss zusätzlich die vorgelagert ausgeschlossenen Quellzellen ausweisen.
8. **Entrypoint/Quellen:** Optionale TABULA-Rohquellen werden richtig als Session-Views aufgelöst; der Logger wird auch bei Fehlern geschlossen. Provider-/Schema-Verträge wurden präzisiert.

Die Fehler sind durch identische Vorher-/Nachher-Tests nachgewiesen. Die ersten vier DB-Fälle ergaben vorher 2 Fehler/2 Erfolge; die erweiterte Gruppe vor den zusätzlichen Korrekturen 8 Fehler/7 Erfolge. Der korrigierte Stand besteht die aktuellen 17 Mixed-DB-Fälle.

### Reale Projektumgebungen statt zufälliger Root-Abhängigkeiten

`tests/ci/run_tests.sh` führt jedes Projekt in seiner passenden Umgebung aus; Projekte mit eigener Paketdefinition verwenden gelockte Docker-Umgebungen. MCP muss seine SDK-Tests tatsächlich ausführen. `run_db_tests.sh` führt die echten Mixed-/Heat-/LHD-SQL-Fälle in isolierten PostGIS-Containern aus. Die Compose-CLI-Prüfung wird ausdrücklich aktiviert.

`run_mypy.sh` trennt Projekte mit gleichnamigen `src`, `main` und `utils`. Für gelockte Projekte verwendet es deren wirkliche Abhängigkeiten und benötigte Prüfpakete. Negative Tests erkennen weiterhin falsche Typen und fehlende lokale Imports. Keine zusätzlichen globalen Import-Ignores wurden eingeführt; wenige regelgenaue Import-Anmerkungen betreffen nachweislich untypisierte Drittanbieter.

### Weitere echte Produkt- und Fixturefehler

- Importer-Orchestrierung: aussagekräftige Abschluss-/Failure-Statuslogs wiederhergestellt; Fehlerweitergabe bleibt erhalten.
- Importer-Verträge: fehlende Dateien explizit behandeln; tatsächliche Rückgabetypen/EPSG-Werte prüfen; HTML-Attributtypen validieren.
- Openmeteo: parametrisierte InfDB-Query-Rückgaben verwenden, statt pandas mit einer nicht unterstützten DBAPI-Verbindung zu betreiben.
- Wetterdienst: aktuelle InfDB-Konfigurations-/Worker-Logger-Aufrufe verwenden.
- Metadata: zwei Schleifen entpackten vier Werte in drei Variablen; CLI übergab den erforderlichen Logger nicht. Drei neue Regressionen zeigen den Fehler vorher und bestehen am Fix.
- Sunpot: alte `src.core`-Imports durch die öffentliche InfdbConfig-API ersetzt, Initialisierung beim tatsächlichen Importauftrag und erforderliche Compose-Umgebungswerte ergänzt. Zwölf gezielte Tests bestehen. Der komplette Docker-/Funktionsumbau bleibt Folgeaufgabe.
- Fixtures: Paketpfade, ModuleSpec-/Loader-Guards, tatsächliche Funktions-Namespaces, Logger-/Transport-Doubles und aktuelle EnTiSe-/LHD-Parameter angepasst. Echte aria2-, SDK- und Datenbankprüfungen wurden ausgeführt.

## Verifikation des konsolidierten Veröffentlichungsstands auf Proxmox

| Prüfung | Ergebnis |
| --- | --- |
| Root | 387 bestanden, keine Skips, 27 DB-/E2E-Fälle außerhalb dieses Aufrufs |
| DB-Rollen | 9 bestanden |
| Importer | 152 bestanden, einschließlich echter aria2-Transporte |
| MCP | 35 bestanden, SDK erforderlich |
| API-Konfiguration | 4 bestanden |
| Buildings | 1 bestanden |
| Heat | 115 bestanden; sechs bedingte DB-Skips separat ausgeführt |
| LHD | vier bedingte DB-Skips im allgemeinen Aufruf; echte SQL-Prüfung separat |
| Sunpot-Compose | 3 bestanden |
| Echter DB-Pflichtjob | 17 Mixed + 11 Heat/LHD/Jahres-Fälle bestanden, keine Skips |
| Mypy | Root und sämtliche gefundenen Projekte bestanden |
| Ruff/Hooks/Docs | bestanden |
| LOW-Bandit | dokumentierte Befunde, keine Analysefehler; Freigabe offen |

Belege auf Runner: `consolidated-original-final.log` für die ursprünglichen vollständigen Suites/DB-Prüfungen; `consolidated-resources-root.log` für die 383 Root-Fälle nach den CI-Ressourcenfixes; `consolidated-docs-second.log`, `bandit-publish-current.json`. Rohlogs werden nicht als Bericht veröffentlicht.

## Was noch getrennt beurteilt werden muss

Technisch grüne Tests beweisen nicht die Genauigkeit der Mixed-Klassifikation. Für Neuburg und weitere Gemeinden braucht es eine unabhängige Referenzstichprobe, nachvollziehbare Labels, getrennte Kalibrierungs-/Testdaten und Unsicherheitsintervalle. Zu bewerten sind Precision/Recall echter Mischnutzung, Fehler des Wohnflächenanteils, räumliche Bevölkerungszuordnung und Nachfrageauswirkungen.

Die 2011-Quote, Unknown-Promotion, Splitgrenzen und direkte LoD2-Mixed-Codes bleiben fachliche Bewertungsfragen. `feature/silent-error-check` wurde untersucht und im Debug-Report eingeordnet; das Framework wurde nicht pauschal gemergt. Severity error muss für ein CI-Gate einen Fehlerstatus auslösen, und nicht ausführbare Checks brauchen einen eigenen Ergebnisstatus.

Das chronologische Journal und der Mixed-Building-Report enthalten die einzelnen Schritte, Quellen, Grenzen und den vorbereiteten Nachrichtentext für Beneharo/Kadir. Die Security-Reviewliste dokumentiert den konkreten noch nicht angewandten Vorschlag.

## Ergänzung: Parallelimport und gemeinsame Dateiablage

Nach dem Ressourcenfix zeigt Lauf #3767860 erstmals konkrete Dateirennen: BKG-Downloads und ZIP-Entpacken schreiben gleichzeitig dieselben Ziele; PLZ nutzt einen kollidierenden `.part`-Pfad. Die Folgen sind fehlende Downloadteile, beschädigte ZIP-/GeoPackage-Inhalte und fehlende BKG-Tabellen.

`shared_files.py` schützt je Datei den Cachecheck und Download. Neue Daten werden privat auf demselben Volume geschrieben und erst nach Erfolg atomar veröffentlicht. ZIP-Leser warten auf vollständiges Entpacken; Dateigrößen verhindern das Überspringen bekannter Teilfiles. Die Sperren betreffen gemeinsame Dateiressourcen. Zwei Importprozesse und ihre getrennten Datenbanken bleiben parallel. `external: true` schützt die Volume-Lebensdauer; es übernimmt keine Schreibsynchronisation.

Vier neue Mehrprozess-Tests scheitern am alten Stand und bestehen mit dem Fix. Stack D/E bestehen je 24 Root-Tests, Ruff, Hooks und den bestehenden Medium-Security-Scan. Neue Commits: D `72312fb8`, E `7801abba`. Der konsolidierte Root-Lauf besteht 387 Tests. Die echte neue GitLab-Parallelabnahme steht noch aus.

## Final vereinbarter Shared-Volume-Support

Eine Instanz befüllt und bereitet den Cache vollständig vor. Danach dürfen zwei eigene InfDB-Installationen gleichzeitig dieselben fertigen Dateien lesen/importieren. Parallele Downloads oder Cache-Aktualisierungen durch mehrere Instanzen werden nicht unterstützt. Der finale Test erstellt nach Vorbereitung frische DBs, startet beide Importe gleichzeitig und verlangt neben Exitcodes/Tabellenzählungen unveränderte SHA-256-Dateimanifeste. Der ausschließliche gemeinsame Lesezugriff wird damit zusätzlich auf Inhaltebene geprüft.

## Tatsächliches Abschlussresultat

Produktcode 4f514717 ist auf GitLab veröffentlicht. Der konsolidierte Lauf #941686 ist abgeschlossen: 728 gemeldete Testfälle, 0 failures, 0 errors; alle automatischen Jobs außer Security bestanden. Gesamtstatus Warning. D #941679 besteht die automatischen Jobs. E #941680 hat zusätzlich den fehlgeschlagenen manuellen Leserjob #3768118: Cache-Vorbereitung exit 0, anschließend A/B exit 1 wegen PostgreSQL/LoD2 „No space left on device“. Der abschließende Vergleich wurde nicht erreicht; die vollständige Leser-Abnahme bleibt offen. Keine weiteren Umbauten wurden begonnen. Alle Einzelheiten und die offenen Folgepunkte stehen in FINAL-REPORT.md.
