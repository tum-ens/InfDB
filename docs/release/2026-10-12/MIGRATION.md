# Migration und Betrieb

Dieser Branch stellt Code bereit. Es wurden keine Bestandsdaten migriert, Datenquellen aktiviert, Rollen eingerichtet oder produktive Dienste neu gestartet.

## Import und Datenhaltung (#111, #163, #168, #174, #178)

Der automatische Import benötigt weiterhin `INFDB_IMPORT_REPLACE=true`. `update` bewahrt fremde Quelltabellen; einzelne Loader können ihre eigenen Ausgaben vor einem vollständigen Neuladen entfernen. Das ist keine globale atomare Austauschgarantie. `clean` setzt Importausgaben/Checkpoints zurück und kann Daten löschen sowie andere Datenbanksitzungen beenden. Daher zuerst auf einer gesicherten Testinstanz prüfen. `resume` überspringt nur vollständige Checkpoints mit passender Konfiguration. `remove` entfernt registrierte Quellausgaben; alte, nicht inventarisierte Tabellen müssen separat bewertet werden.

Bestehende `.env` und `configs/config-infdb-import.yml` werden nicht automatisch auf neue Templates umgestellt. Importmodus, aktive Quellen, Ausgabe-Schema und neue Quellschlüssel bewusst übernehmen. Die Schlüssel heißen `zensus_2022_regional`, `dwd-cdc` und `openmastr`; der bisherige interne `dwd` bleibt wegen Tokenpflicht standardmäßig deaktiviert. LoD2 benötigt einen einfachen gültigen Schema-Identifier. `clean` mit räumlich begrenzten aktiven Quellen braucht aktive BKG-Grenzen oder passende FDW-Grenzen.

`IMPORT_DATA_VOLUME` bleibt extern und kann zwischen Installationen geteilt werden. `infdb.sh` legt es bei Bedarf an. Das Entfernen einer Installation löscht dieses externe Volume nicht. Alte Downloaddateien ohne verifizierte Cachemetadaten werden erneut geladen; bei optionalem, bestätigtem HTTP404 werden veraltete Dateien entfernt. HTTP403/5xx und nicht nachgewiesene Lücken bleiben Fehler. ZIP-Inhalte und abhängige Raster-COGs werden erneuert; direkte GML-Dateien behalten XML-Reparaturprüfung. Ein vollständiger semantischer ZIP-CityGML-Test steht aus.

PLZ: Template auf den aktuellen ArcGIS-Layer `PLZ_Gemeinde_Kreis` mit `postal_code → plz` abgleichen. Die früheren Attribute `einwohner`, `qkm`, `note` liefert dieser Layer nicht; die vorhandenen Zielspalten bleiben leer. OSM auf ARM verwendet amd64-Emulation; deren Verfügbarkeit und Ressourcenbedarf im Betrieb prüfen.

## Modelle, Jahreswerte und Verbraucher (#113, #137, #138, #148, #156, #158, #170, #172, #179)

TABULA-Rohwerte für spezifische Wärmekapazität werden als kJ/(kg K) interpretiert und einmal im Adapter nach J/(kg K) konvertiert. Bereits in SI vorliegende Werte benötigen explizit `specific_heat_unit="J"`. Material-, RC- und abgeleitete Jahres-/LHD-Ergebnisse für denselben Datenbestand neu berechnen. **Gespeicherte C-Werte nicht pauschal mit 1000 multiplizieren**: der gesamte Widerstands-/Kapazitätsaufbau muss konsistent neu erzeugt werden.

Jahresintervalle sind halb offen: 01.01. des Jahres bis exklusiv 01.01. des Folgejahres, einschließlich des gesamten 31.12. und Schaltjahren. Jahresbedarf wird gemeinsam für EnTiSe und den internen Ansatz publiziert; Wh→kWh und Spitzenleistung in W beachten. Ausgabepräzision beträgt zwei Dezimalstellen; Rundung erfolgt bei Veröffentlichung/Aggregation, nicht an Materialeingaben.

LHD heißt jetzt `linear_heat_density_residential` und beschreibt den modellierten Wohnbedarf in kWh/(m a). Die Initialisierung benennt die alte Spalte um und bewahrt die Relation/abhängige Views. Sind alter und neuer Name bereits gleichzeitig vorhanden, stoppt die Migration: fachlich abgleichen, bevor fortgesetzt wird. Externe Abfragen, Lizmap, API und Exporte auf den neuen Namen prüfen.

Neue Optionen gezielt aktivieren. `window_model` ist aktuell auf `1R1C` begrenzt; LoD2- oder kardinale Orientierung und Wetterabdeckung festlegen. ISO-`5R1C`, Heizsaison, Lüftung/interne Gewinne und gemeinsame Wände brauchen Parameter- und Referenzabnahme. Im ISO-Pfad ersetzt aktive optionale Lüftung `H_ve`; sie wird nicht zusätzlich als zweiter Verlustterm aufaddiert. Fachlich bestätigen, dass dies die gewünschte Modellwahl ist.

Der zentrale TABULA-Katalog behält Rohwerte. RO-Heat bevorzugt ihn; bei fehlendem Katalog nutzt es die auf derselben Verbindung aufgelösten Rohquellen. Alte Datenbanken auf Katalog-/Layer-Schema und tatsächliche Einheiten prüfen.

## Census und Provider (#67, #154, #159, #169, #171b, #175)

Zensus-2022 wird über private Ladetabellen in stabile öffentliche Kompatibilitätstabellen publiziert. Zell-Materialized-Views referenzieren diese stabilen Tabellen; private Tabellen können ohne CASCADE entfernt werden. Bestehende abhängige Views und parallele Veröffentlichung mit realem PostgreSQL prüfen. Der regionale Loader braucht die expliziten Quellen-/Formatverträge; lokale CSVs, Version, Lizenz und AGS-Abdeckung dokumentieren.

FDW-Resolver-Konfiguration muss lokale/fremde Abdeckung, Gruppen und ID-Zuordnung ausdrücklich bestätigen. TEMP-Views leben nur auf ihrer owning connection; Abhängigkeiten und SQL-Verbraucher nutzen genau diese Sitzung. Schreibziele bleiben lokale Tabellen. Cross-Provider-Zeitreihen-IDs, CityDB-Roh-IDs und Oberflächen müssen demselben Dataset-/Versionsvertrag entsprechen; gleiche Tabellennamen belegen keine passende Abdeckung. PostgreSQL/PostGIS-Versionen, Typen und Pushdown mit EXPLAIN auf der owning connection prüfen.

## Sicherheit und Dienste (#19, #68, #75, #101, #165, #166, #167)

Datenbankpasswörter werden in Logmeldungen, Handlern und Fehlern maskiert. Sunpot liest benötigte DB-Zugangsdaten aus der Umgebung; eigene XML-Konfiguration an den neuen Mountpfad anpassen. Keine echten Zugangsdaten in den MR schreiben.

Neue Rollen erst nach Prüfung vorhandener Mitgliedschaften, Besitzer, Alt-ACLs, Default Privileges und RLS einrichten. Port-Bindings auf Loopback reduzieren keine bereits bestehenden DB-Rechte; externe Zugriffe über vorgesehene Reverse-Proxy-/VPN-Wege abnehmen, IPv6 separat prüfen. MCP ist ein expliziter Dienst und braucht passende DB-Policy/Zugriffskontrolle. Pygeoapi-Zeitreihen auf Versions-/ID-Vertrag und reales Query-Verhalten prüfen.

CD läuft nur für `main`/`develop` bei push/web. Der Reviewbranch löst kein Deployment aus. Ziel-VMs brauchen provisionierte `.env`, bestehende Konfiguration, Runner-Tags, Docker/rsync sowie den festgelegten Deploymentpfad. Vorhandene Configdateien werden beim Sync bewahrt. Volume-Löschung ist eine explizite manuelle Option. Git und `isutf8`/moreutils auf dem CI-Host bereitstellen; der unprivilegierte Job installiert keine Systempakete.
