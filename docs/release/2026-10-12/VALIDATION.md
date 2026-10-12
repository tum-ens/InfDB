# Prüfbericht und technische Restarbeiten

**Prüfdatum: 12.10.2026. Ergebnis: gezielte Offline-Prüfungen grün, Gesamtstand nicht grün.** Fehlgeschlagene Tests werden nicht als pauschal erledigt erklärt. Keine Produktions-/Fachfreigabe. Maschinenlesbare Zusammenfassungen und fehlgeschlagene Testnamen: [test-results.json](test-results.json).

## Umgebung und Aussagegrenzen

Python 3.12.14 auf macOS ARM, temporäre lokale QA-venv außerhalb des Repositories. Verfügbare kompatible Pakete wurden aus dem vorhandenen uv-Cache und einer vorhandenen Weather-QA-Umgebung gelesen; der Cache wurde nicht geändert. Das ist **kein vollständig aus den Projekt-Lockfiles installierter CI-Lauf**. Unter anderem fehlen chardet, geoalchemy2, pySmartDL und EnTiSe. Die Arbeitsumgebung verbietet das Binden lokaler Serverports. Beim ersten Lauf konnte sie den RWTH-Git-Host nicht auflösen; nach Zugriff außerhalb dieser Beschränkung und Laden des vorhandenen SSH-Schlüssels funktioniert die Anmeldung, der Remote-develop wurde abgeholt. Es wurden keine Paketdownloads, produktiven Datenbankverbindungen oder Deploymentläufe vorgenommen.

## Erfolgreiche gezielte Prüfungen

| Prüfung | Ergebnis | Belegter Umfang |
| --- | --- | --- |
| Kombinierte Schnittstellen, Dependencies, Source Resolution/Namespaces/Views, DB-Redaction, Adressnormalisierung, DWD-CDC, CI-Test-/Mypy-/Bandit-Helfer, Ports | **116 bestanden, 1 übersprungen; 94 Subtests bestanden** | Neuer Katalogpfad, optional404→LoD2, strenge fehlende/ZIP-Prüfung, Preflight auf derselben owning connection, lokale Schreibziele, Konfiguration vor Zugriff; außerdem bestehende reine Modulverträge. |
| TABULA-Katalog/Rohfallback und Einheiten, ISO-Parameter, gemeinsame Wände, Wärmebilanz/SQL, Heizsaison/SQL, Jahresintervalle, Fensterberechnung | **85 bestanden; 84 Subtests bestanden** | Reale Berechnungsfunktionen; SQL-SELECTs mit SQLite statt PostgreSQL-DDL. Jahres-/Schaltjahresfälle und Ausgabepräzision. |
| RPC-Ergebnisse, Downloadderivate/ZIP/COG, Census-Tabellen und Zell-SQL | **33 bestanden; 9 Subtests bestanden** | Reale Produktionsfunktionen mit kontrolliertem RPC-/GDAL-Transport, keine externen Downloads oder Datenbank. Fatal-/404-Trennung, Cacheinvalidierung, aktualisierte Derivate und Census-Geometrie-/Publikationsfunktionen. |
| Deployment-Skript mit isolierten Befehls-/Dateisystem-Fixtures | **19 bestanden; 55 Subtests bestanden** | Ziel-/Branchregeln, getrennte Pfade, Config-Erhalt und Volume-/Sync-Vertrag; kein VM-Deployment. |
| Syntax und Struktur | **bestanden** | 175 getrackte Python-Dateien plus neuer Regressionstest unter Python 3.12; 15 pyproject-TOMLs; CI-YAML und Import-Template ohne doppelte Keys; Bash-Syntax für Wrapper, Deploy, Push, Test-/Mypy-Helfer; `git diff --check`. |
| Root-Lockfile | **bestanden** | `uv lock --check --offline`, 123 Pakete aufgelöst. Keine tatsächliche Installation aller Service-/Toolumgebungen. |
| Herkunft | **bestanden** | Vor der Datenschutzbereinigung waren alle 35 ausgewählten Quellspitzen Vorfahren des konsolidierten Standes. Der finale Liefercommit übernimmt den bereinigten Baum und dokumentiert ihre Herkunft; Originalhistorien werden nicht neu veröffentlicht. |

Der einzelne übersprungene fokussierte Test ist in der bestehenden Testsuite bedingt übersprungen. Die erfolgreichen Läufe werden nicht zu einer vollständig grünen Gesamtsuite hochgerechnet.

## Breite Läufe und echte offene Punkte

| Lauf | Ergebnis | Einordnung |
| --- | --- | --- |
| Root: `pytest tests -m 'not integration and not e2e'` | **90 fehlgeschlagen, 263 bestanden, 2 übersprungen, 10 abgewählt, 13 Fehler; 228 Subtests bestanden** | Viele Einzelbranch-Mocks/AST-Namespaces sind mit neuen Loaders, Imports, Checkpoints, Source Views und Prozess-Context-Managern inkompatibel. Zusätzlich bestehen Erwartungskonflikte zu DWD-Default, Identifierübergabe, SQL-Platzhaltern/Spalten und Ausgabepräzision. Fehlfälle vollständig neu bewerten; nicht alle sind nachweislich reine Fixturefehler. |
| RO-Heat gesamtes `tests` | **46 fehlgeschlagen, 97 bestanden, 8 übersprungen; 95 Subtests bestanden** | Insbesondere tatsächliche main-/EnTiSe-/ISO-/Fenster-/Season-Adapterfixtures und Jahres-/Upsert-SQL. Ältere pyinfdb-Stubs sind keine Pakete oder enthalten neue Dependency-Imports/Konstanten nicht. Fehlende SQL-Formatparameter und alte Ausgabeerwartungen bleiben. Vollständiger kombinierter main→Generator→Storage-Pfad ist noch nicht nachgewiesen. |
| Importer gesamtes `tests` | **3 Collection-Fehler; Lauf abgebrochen** | Boundary-Tests stubben pyinfdb ohne benötigte Submodule; regionale Census-Tests benötigen chardet, Open-MaStR geoalchemy2. Weitere Fehler können erst nach erfolgreicher Collection beurteilt werden. |
| Echter aria2-/HTTP-/Mehrprozesslauf | **13 Fälle durch PermissionError beim lokalen Server-Bind blockiert** | aria2c ist vorhanden, lokale Serverports sind hier verboten. Die Tests wurden erhalten, nicht mit Fake-Erfolg ersetzt. Die RPC-Offline-Tests ersetzen diesen Nachweis nicht. |
| PostgreSQL/PostGIS/CityDB/FDW/E2E | **nicht ausgeführt** | Reale Views, Rollen, Migrationen, Locks, Querypläne, ID-Kompatibilität und Durchlauf müssen auf einer wegwerfbaren Testinstanz mit passenden Versionen geprüft werden. |
| GitLab-CI, Mypy/Ruff/Security komplett, MkDocs | **nicht vollständig ausgeführt** | Kein grüner Pipeline-/Security-/Dokubuild-Nachweis. Übernommene advisory-Jobs bleiben advisory. Root-Testumgebung allein installiert nicht alle Service-/Toolabhängigkeiten. |

Die ersten gezielten Downloadläufe fanden außerdem inkompatible alte Logparser-/Bash-/psql-Fixtures. Diese wurden auf die beibehaltene RPC- und pipefail-/ON_ERROR_STOP-Implementierung angepasst. Reale Transport-/Mehrprozessfälle bleiben in `test_aria2_cache.py`. SQL-Einzeltests wurden mit den kombinierten Schema-/Season-/Rundungsparametern ergänzt; erwartete finale Werte sind explizit auf zwei Dezimalstellen geprüft.

## Technische Arbeit vor einem Merge/Release

1. **Gesamtsuite reparieren und wiederholen.** Neue Module in Importfixtures registrieren, pyinfdb-Submodule/Redaction/SourceSchema sauber isolieren, realistische DB-/Context-Manager-/Prozessdoubles verwenden. Anschließend jede verbliebene Abweichung als Produktfehler oder bewusst geänderten Vertrag bewerten; Assertions nicht bloß lockern. Fehlerlisten stehen im JSON.
2. **Projektumgebungen reproduzierbar aufsetzen.** Importer-Containerpfad für pyinfdb beachten; Root-, Import-, MCP- und RO-Heat-Abhängigkeiten installieren/prüfen. Die projektweise CI-Ausführung muss die nötige jeweilige Umgebung verwenden. Der bestandene Root-Lockcheck beweist keine Konsistenz aller Projekt-Locks.
3. **Kombinierten Import prüfen.** Aktive/inaktive LoD2-Konfiguration, nur TABULA, vorhandene/leere/partielle CityDB, clean/update/resume/remove, vollständige/fehlerhafte Checkpoints, BKG lokal/FDW, Wiederholung und gleichzeitige Läufe. Direkt-GML und ZIP sowie gemischte404/500 mit tatsächlichem aria2 prüfen.
4. **Echte DB-Schnittstellen prüfen.** Census-Stable-Views nach wiederholter Publikation und privatem Cleanup; parallele Veröffentlichung/Abhängigkeiten; TABULA zentral ohne Rohquellen und FDW-Fallback; Basedata-/Wetter-/CityDB-TEMP-Views auf derselben Sitzung; lokale Writes, Providergruppen und ID-Zuordnung. Readerrollen samt Alt-ACL/RLS testen.
5. **Wärme-/LHD-Verbraucherpfad prüfen.** main für jede unterstützte Methode, Optionen einzeln/kombiniert/aus, keine doppelten gain-/vent-Spalten, alle Generator-/Storage-Verträge und Kalendertage. Jahreswerte und LHD-Migration mit PostgreSQL einschließlich zwei vorhandener Spalten, abhängigen Views und Wiederholung testen.
6. **Betrieb und Remote prüfen.** Der aktuelle develop ist abgeholt, die SSH-Anmeldung funktioniert. Ziel-Diff/CI bewerten. Runner-/VM-/IPv6-/Sunpot-/MCP-/API-Abnahme und Fachvalidierung gemäß Inputmatrix folgen separat.

## Reproduzierbare Befehle im vorgesehenen Umfeld

Nach Installation der passenden Umgebungen vom Repository-Root aus:

```bash
uv sync --locked --group test
source .venv/bin/activate
bash tests/ci/run_tests.sh
bash tests/ci/run_mypy.sh
uv lock --check
```

Die Importer-Lockprüfung ist wegen ihres `/workspaces/infdb_package`-Pfads im CI-Container vorgesehen. MCP braucht zusätzlich seine eigene gelockte Umgebung und `INFDB_MCP_REQUIRE_SDK_TESTS=1`. Für lokale gezielte Checks entsprechen die Testdateien den Gruppen oben; komplette Projektprüfungen jeweils aus dem betreffenden Service-/Toolverzeichnis starten. Die lokalen QA-Logs liegen außerhalb des Push-Repositories; Dateinamen sind im JSON angegeben. Deren temporäre Cache-venv ist kein Teil der Auslieferung.

## Zusätzliche Datenschutzbereinigung

Siehe [PRIVACY-REVIEW.md](PRIVACY-REVIEW.md). Die Tests oben stammen aus dem kombinierten Integrationsstand vor der Bereinigung von Beispiel-/Metadatendateien. Sunpot-Credential-Tests wurden mit den neuen Templates erneut ausgeführt. Modell-/Importberechnungen wurden durch diese Datenschutzbereinigung nicht geändert.
