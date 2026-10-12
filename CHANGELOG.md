# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased] — konsolidierter RWTH-Reviewstand vom 12.10.2026

Zielbranch: `codex/consolidated-fixes-2026-10-12`. Dieser Stand bündelt die bisherigen lokalen Fixes und 35 ausgewählte Quellspitzen als einen bereinigten Liefercommit. **Die Gesamt-Testsuite ist noch nicht grün; dies ist ein Reviewstand, keine Produktionsfreigabe.** [Übergabe und Push](docs/release/2026-10-12/README.md), [Herkunft je Branch/Commit](docs/release/2026-10-12/SOURCES.md), [Prüfergebnisse/technische Restarbeiten](docs/release/2026-10-12/VALIDATION.md) und [menschlicher Input](docs/release/2026-10-12/HUMAN-INPUT.md) gehören zu diesem Changelog.

### Import, Start und Fehlerverhalten

- **#111/#163:** Automatischer Import bleibt durch `INFDB_IMPORT_REPLACE=true` geschützt. Ohne Opt-in wird nicht importiert. Lokale Datenbankbereitschaft/Healthcheck und konfigurierbare Anlaufzeit verhindern einen zu frühen Start. Manueller Import verwendet `run --rm --no-deps`, bewahrt den Exitstatus und startet keine zusätzlichen Dienste implizit.
- **#168:** Modi `clean`, `update`, `resume` und Quellenentfernung; persistente Checkpoints mit Konfigurationshash und Ausgabeninventar, exklusiver Advisory-Lock sowie registrierte Cleanup- und Vollständigkeitsprüfungen. Erfolgreiches `SystemExit(0)` älterer Loader wird unterstützt; `False` und Fehler gelten als Fehlschlag.
- **#155/#173:** Pflichtdownloads, Clipdateien, GDAL-/psql-/CityDB-Schritte und unvollständige Open-Meteo-Schreibvorgänge melden Fehler. Parent sammelt Worker-Ergebnisse, wartet gestartete Prozesse ab und beendet sich bei fehlgeschlagenen Quellen ungleich null. Import-/Tool-Wrapper reichen Fehler an CI/Skripte weiter.
- **#174:** `opendata` entsteht unabhängig von BKG. Konfiguriertes LoD2-Ausgabeschema wird validiert und kanonisiert; Ableitung setzt aktive oder tatsächlich geeignete bestehende CityDB-Daten voraus. LoD2-Ableitung/Outputprüfung muss vor einem vollständigen Checkpoint erfolgreich sein. Die kombinierte Konfigurationsprüfung erfolgt vor Datenbanksitzung bzw. Zustandsschreiboperationen.
- **#169 in Kombination mit #168/#175:** Aktive, räumlich begrenzte Quellen prüfen ihre tatsächlichen Grenzdaten. `clean` mit inaktivem BKG und ohne FDW-Grenzen wird vor dem Löschen abgewiesen. Quellenregistrierung verwendet exakt die YAML-Schlüssel für regionale Census-, Open-MaStR- und DWD-CDC-Loader.
- **#155 Clip-Lücke:** Angeforderter Scope ohne Geometrie bricht nun ab; es entsteht kein unbeabsichtigter ungeclippter Import. **#108:** Rand-/Scope-Clipverfahren und Tests für räumliche Grenzen integriert.
- Vorhandene Robustheitsfixes bleiben erhalten: `update` löscht keine fremden Quelltabellen, Importlayers überschreibt jedes Ziel einmal; einzelne Quellen sind weiterhin nicht vollständig atomar. Der interne DWD-Loader bleibt wegen seiner Tokenpflicht standardmäßig aus.

### Downloads, Cache und neue Datenquellen

- **#178:** Downloadzielnamen werden vor Dateizugriff geprüft; unsichere Pfade, Steuerzeichen und Namenskollisionen werden abgewiesen. aria2-RPC bewertet jede Ressource einzeln, mit verifizierten Cachemetadaten, kanonischen Dateinamen, bedingten Requests und Directory-Lock für konkurrierende Jobs.
- Nur ausdrücklich optionale Randtiles tolerieren nachgewiesene HTTP404. Erfolgreiche Dateien bleiben nutzbar, alte fehlende Dateien und encoded-name-Aliase werden entfernt; HTTP403/5xx, unbekannte Fehler und erforderliche Fehlstellen bleiben fatal. Die Menge bestätigter fehlender URLs wird an LoD2 weitergegeben; alle anderen fehlenden/ungeeigneten Dateien und ZIPs ohne GML führen zum Fehler.
- LoD2 repariert ungültige direkte GML-Dateien mit Einzelverbindungsdownloads. Erneuerte ZIPs überschreiben bereits extrahierte Mitglieder und importieren nur die aktuell enthaltenen Dateien. DGM1-COGs werden anhand von Quell-/Ausgabestempeln und Inhalt geprüft und bei Änderung atomar erneuert; raster2pgsql-Pipelines erhalten `pipefail` und psql-Fehlerprüfung.
- **#128:** Open-Meteo-Budget berücksichtigt Standort-, Zeitraum-/Variablengewicht und tatsächliche Wiederholungsversuche. Cachetreffer verbrauchen kein Netzwerkbudget; unvollständige Antworten und Datenbankschreibfehler werden nicht als Erfolg ausgegeben.
- **#84:** Eigenständiger öffentlicher DWD-CDC-Stations-/Zeitreihenloader mit Konfiguration, Lade-/Parsingvertrag und Dokumentation. Er ersetzt den bisherigen internen Cloud-DWD-Loader nicht.
- **#159:** Konfigurierbarer regionaler Census-Import mit Quellen-/CSV-Verträgen, AGS-/Snapshotbezug und Fehlerprüfungen.
- **#161:** Open-MaStR-Import für konfigurierte Technologien/Gebiete inklusive Auswahl-, Validierungs- und Datenbankpfad. Reale Snapshots, Lizenz und große Datenläufe sind noch abzunehmen.
- Vorhandene **PLZ-Korrektur:** ArcGIS-Layer `PLZ_Gemeinde_Kreis`, Mapping `postal_code → plz` und Prüfung auf vollständige GeoJSON-Ausgabe. Nicht mehr gelieferte alte Attribute bleiben leer. **OSM/ARM:** amd64-Emulation für pgosm-flex und passende Docker-CLI-Architektur.

### Census und stabile Datenbankschnittstellen

- **#154:** Zensus-2022-Kategorien werden über private Ladetabellen validiert und in stabile öffentliche Kompatibilitätstabellen publiziert; Tabellenidentität/Abhängigkeiten bleiben bei Wiederholung erhalten. Private Ladetabellen werden ohne zerstörerisches CASCADE bereinigt.
- **#67:** Materialisierte Zell-Views für Census-Auflösungen mit korrekten Grenzen, CRS-Transformation und räumlichen Indizes. Im kombinierten Loader werden sie erst nach erfolgreicher Publikation aus der stabilen öffentlichen Tabelle aufgebaut/aktualisiert und referenzieren keine private Ladetabelle.
- **#148:** Zentraler TABULA-Katalog bewahrt Layer, Gebäudetypen und Rohwerte und kann ohne ursprüngliche Rohquellen gelesen werden. RO-Heat bevorzugt den Katalog; der Legacy-Fallback nutzt die aufgelösten FDW-Rohquellen auf derselben Sitzung. Abhängigkeitsprüfung verlangt bei vorhandenem zentralen Katalog keine gelöschten Rohquellen.
- **#103:** Query-/Index- und Bulk-Load-Verbesserungen samt Bestands-/Importhinweisen und Statistikpflege. Reale PostgreSQL-Pläne/Bestandsmigration sind separat zu prüfen.
- **#136:** Geometriediagnose für Gebäude und reproduzierbare Diagnoseanweisungen. Dies behauptet keine allgemeine Reparatur fehlerhafter Realgeometrien. **#139/#140:** historische Analyse ohne eigenen neuen Fixcommit; fehlende reale LHD-Ergebnisse bleiben zu untersuchen.

### Python-Paket, Quellenauflösung und Adressen

- **#121:** Umbenennung und durchgängige Nutzung von `pyinfdb`, angepasste Imports, API-Beispiele und Projektdokumentation; keine absichtliche Versionsanhebung.
- **#171b/#175:** Konfigurierbare lokale/FDW-Quellen mit bestätigter AGS-Abdeckung, gemeinsamen Providergruppen und konsistenten IDs. Verbraucher in Import, Basedata, RO-Heat und Straßenzuordnung lesen über verbindungslokale TEMP-Views; unterschiedliche logische Schemas erhalten kollisionsfreie Namen. Alternative #171 wird nicht zusätzlich integriert.
- FDW-Setup übernimmt PostGIS-Pushdownoptionen sowie Transaktion/Rollback und prüft Konfiguration vor Zugriff. Bereitstellung und reale FDW-Pläne sind noch offen; temporäre Quellen sind keine dauerhaft materialisierte CityDB.
- **#169:** Gemeinsame Relation-/Spalten-/Zeitraum-/Scope-Verträge und frühe Abhängigkeitsprüfungen. In der Konsolidierung prüfen sie dieselben ausgewählten TEMP-Views auf der owning connection. Schreibziele werden weiterhin lokal geprüft. Alte harte Schemaannahmen und doppelte Identifierquotierung in der Straßenübergabe wurden korrigiert.
- **#15:** Unicode-/Straßenadressnormalisierung, deterministische Matching-Schlüssel und Anschluss an Gebäude-/Straßenpfade. Ways nutzt bereits exportierte Straßenattribute und benötigt dafür keine zweite lokale CityDB-Adressverknüpfung.

### Wärmebedarf und lineare Wärmedichte

- **#179:** Spezifische TABULA-Wärmekapazität wird einmal von kJ/(kg K) nach J/(kg K) konvertiert; alle TABULA-Adapter interpretieren Rohdaten konsistent. Explizite SI-Eingaben bleiben mit `specific_heat_unit="J"` möglich. Bestehende RC-/Jahres-/LHD-Ergebnisse müssen neu berechnet werden, nicht pauschal skaliert.
- **#170:** Volle Kalenderjahre mit exklusivem Folgejahresbeginn, einschließlich 31.12. und Schaltjahren. EnTiSe- und interner SQL-Pfad verwenden dasselbe Intervall.
- **#172:** EnTiSe-Jahresbedarf und Spitzenlast werden für LHD gemeinsam mit dem internen Ansatz publiziert, mit Wh→kWh-Konvertierung und Spitze in W; Wiederholung aktualisiert vorhandene Ergebnisse.
- **#138:** Eindeutige LHD-Ausgabe `linear_heat_density_residential` in kWh/(m a), einschließlich Bestandsumbenennung ohne Relationenverlust. Gleichzeitiges Vorhandensein alter/neuer Spalte ist ein expliziter Migrationskonflikt.
- **#113:** ISO-13790-`5R1C`-Modell mit Parametern, EnTiSe-Anbindung und Materialeinheiten. **#156:** deaktivierbare bzw. kalender-/temperaturabhängige Heizsaison mit Masken vor Jahresspeicherung/Aggregation.
- **#158:** Optionales Lüftungs-/interne-Gewinne-Modell für die unterstützten Ansätze. Deaktivierte Optionen erzeugen keine neuen Koeffizienten-/Staging-Schritte. Die konsolidierte Übergabe weist Werte per ID zu und erzeugt keine `_x/_y`-Spaltenduplikate; im ISO-Pfad ersetzt aktive Lüftung `H_ve`.
- **#97:** Fenster-/Solarmodell im 1R1C-Hauptpfad mit expliziter Orientierung und benötigtem Wetter. Fremde Wetter-/Oberflächenquellen werden über dieselbe aufgelöste Sitzung gelesen. Andere Methoden werden bei aktivem Fenstermodell ausdrücklich abgewiesen.
- **#98:** Gemeinsame Wände mit Teilkontakt, konfigurierbaren Nachbarquellen, geeigneten Nachbarflächen/Normalen und Behandlung leerer Ergebnisse; Modellannahmen und Nachbarliste benötigen Fachabnahme.
- **#137:** Zentral festgelegte Ausgabepräzision von zwei Dezimalstellen für Basedata, RO-Heat und LHD. Aktiver und inaktiver interner Wärmebilanzpfad kombinieren Quellenauflösung, Heizsaison und Rundung nach Aggregation.

### Dienste, Sicherheit, CI und Deployment

- **#165:** Optionaler MCP-Server mit Read-only-Datenbank-/SQL-Policy, Ergebnis-/Bytegrenzen, Sperr-/SDK-Prüfungen, Compose-Integration und Handbuch. Aktuelle SDK-Vertragstests sind in CI ausdrücklich vorgesehen.
- **#167:** Pygeoapi-Zeitreihenprovider mit Konfiguration und API-Vertrag. ID-Lookup-/Queryperformance braucht reale Datenprüfung.
- **#166:** Rollen-/Rechteinitialisierung mit getrennten Lesern/Tools, kontrollierter Wiederholung und Prüfungen vorhandener Rollen. Alt-ACLs, Eigentum und RLS werden hier nicht automatisch als sicher erklärt.
- **#101:** Loopback-Port-Bindings für interne Dienste; externer Zugriff und IPv6 werden installationsbezogen abgenommen. **#19:** Sunpot-Anbindung, sichere Zugangsdatenübergabe und Hinweise für eigene XML-Konfiguration.
- **#73 und Review-Fixes:** Bandit erfasst getrackte Python-Dateien einschließlich niedriger Schwere; Shell-/Passwortpfade wurden gehärtet. Zentrale Maskierung schützt Datenbankpasswörter in Meldungen, Handlern, Driverfehlern und externen Prozessfehlern. B608 sowie Security-/Lint-Jobs bleiben gemäß übernommenem CI-Stand advisory; kein vollständiger Security-Freigabenachweis.
- **#71/#72:** Zentrale Test-/Mypy-Helfer, projektweise Testausführung zur Vermeidung gleichnamiger `src`-Packages und erweiterte Testdiscovery. Alte Einzelbranch-Fixtures sind im Gesamtstand teilweise noch anzupassen; fehlgeschlagene Tests werden nicht ausgeblendet.
- **#75:** UTF-8-Hook; Git und `isutf8` müssen auf dem Runner bereitstehen. Unprivilegierte Jobs installieren keine Systempakete.
- **#68:** CD nur für `main`/`develop` bei push/web, serialisierte Zielumgebung, getrennte persistente Deploymentpfade, Schutz vorhandener Konfiguration und ausdrücklich manuelle Volume-Löschung. Der Sammelbranch deployt nicht automatisch.
- Bestehende **Lock-/Runner-/Volume-Arbeit** bleibt erhalten: Python 3.12, `uv.lock`, SQLAlchemy `<2.1`, expliziter psycopg2-Treiber, Proxmox-Runner sowie externes konfigurierbares gemeinsames `IMPORT_DATA_VOLUME`.
- Identische Logo-Dateien mit nur unterschiedlicher Großschreibung wurden auf den bereits referenzierten Namen `logo_infdb_text.png` vereinheitlicht; frische Checkouts auf macOS kollidieren dadurch nicht mehr.
- Bestehende Repository-Metadaten `SECURITY.md`, Changelog und JOSS-Zitat bleiben erhalten. Pylovo-Dokumentation weist auf nicht deterministische Netzgenerierung in v0.8.0 hin.

### Datenschutzbereinigung vor der Übergabe

- Ein bereits historisch getrackter GitLab-Token wird aus der aktuellen Sunpot-Umgebung entfernt. `.env` und das private Sunpot-YAML werden nicht mehr getrackt; leere Templates und Ignore-Regeln trennen lokale Credentials von Beispielen. Der ausstellende Account muss den alten Token widerrufen; die bestehende RWTH-Historie bleibt erhalten.
- Gespeicherte Notebook-Ausgaben und Ausführungszähler sowie lokale Zotero-Dateipfade, persönliche Arbeitsnotizen und ein konkreter Registry-Benutzer werden entfernt bzw. durch rollenbezogene Angaben/Beispiele ersetzt.
- Die bisher unveröffentlichten Arbeits-/Mergecommits werden zu einem Liefercommit zusammengefasst. Originalquellen bleiben lokal dokumentiert; die neue Git-Sicherung enthält nur die inkrementellen bereinigten Änderungen. [Prüfbericht](docs/release/2026-10-12/PRIVACY-REVIEW.md).

### Übergabe und offene Grenzen

- Ein Zielbranch, exaktes Quellinventar, ausführliche Migration/Input-/Testmatrix, MR-Entwurf und Skript für einen Push ohne Force/Mirror/Tag-Mitnahme.
- Neue kombinierte Regressionstests prüfen optionales404 mit strenger Vollständigkeit, FDW-Preflight auf derselben Sitzung, lokale Schreibziele, Konfigurationsprüfung vor Zugriff und beide TABULA-Katalogpfade. Veraltete Logparser-Tests wurden an den erhaltenen RPC-Vertrag angepasst; tatsächliche HTTP-/Mehrprozessprüfungen bleiben separat erhalten.
- Keine produktive Daten-/Rollenmigration, kein durchgängiger Realgebiets-/Physics-/FDW-Lauf und keine automatische Issueschließung. Die Gesamt-Tests und offene technische Nacharbeit sind im Prüfbericht ausgewiesen. 15 historische Fachthemen besitzen eine separate menschliche Inputmatrix.

## [4.1.4] - 2026-06-09

- Release archived on Zenodo: https://doi.org/10.5281/zenodo.20609117
- Described in the JOSS paper: Buchenberg et al., (2026). InfDB: An Open Source Energy and Infrastructure Data Ecosystem for Modeling and Planning. *Journal of Open Source Software*, 11(122), 10458. https://doi.org/10.21105/joss.10458

For changes prior to this file's introduction, see the [commit history](https://github.com/tum-ens/InfDB/commits/).
