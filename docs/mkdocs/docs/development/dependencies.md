# Explizite Daten- und Tool-Abhängigkeiten (#169)

Stand der Bestandsaufnahme: `662aab36d9b3e293028b2fc09b6d0b10217a7820`.
Alle `Datei:Zeile`-Belege beziehen sich auf diesen Stand und auf ausführbaren
Code, sofern nicht ausdrücklich als Konfiguration oder Kommentar bezeichnet.
Die folgende Bestandsaufnahme und der umfassende Entwurf stammen aus dem ersten
Dokumentationsschritt. Der inzwischen implementierte Runtime-Teil und seine
Grenzen stehen im Abschnitt **Runtime-Stand nach Review 4** am Ende.

## Nachgewiesene Ursache

Es fehlt ein gemeinsamer Vertrag zwischen Produzenten und Verbrauchern.
`infdb.sh:69` startet über Compose den Import, prüft aber keine Datenrelationen.
`services/infdb-import/main.py:120` ruft BKG vor einer festen Liste von
Loader-Prozessen auf; `services/infdb-import/main.py:145` startet diese je nach
Multiprocessing-Schalter parallel oder seriell. Nach allen `join()`-Aufrufen
werden die flachen LOD2-Tabellen erzeugt (`services/infdb-import/main.py:163`).
Abhängigkeiten sind damit teilweise durch Reihenfolge erfüllt, aber weder
deklariert noch auf nutzbare Ergebnisse geprüft.

Auch ein erfolgreicher Prozess ist kein Nachweis vollständiger Daten:
BKG fängt Fehler ab und kehrt zurück (`services/infdb-import/src/bkg.py:217`);
inaktive Quellen kehren ebenfalls zurück. Fehler bei der LOD2-Ableitung werden
nur geloggt (`services/infdb-import/src/utils.py:1053`), fehlgeschlagene
Loader am Importende nur zusammengefasst (`services/infdb-import/main.py:176`).
Ein Exitcode oder eine vorhandene, aber leere Tabelle genügt deshalb nicht.

Tools verwenden ein gemeinsames `input_schema`, einzelne konfigurierbare
Relationen oder fest codierte Schemas. Compose kennt bereits einige
`service_completed_successfully`-Kanten, beispielsweise Gebäude → RO-Heat
(`tools/ro-heat/compose.yml:18`) und RO-Heat/Wege → LHD
(`tools/linear-heat-density/compose.yml:19`). Diese Kanten prüfen weder
Spalten noch Gebiet, Zeitraum oder gewählte Rechenmethode. Einzelaufrufe
umgehen sie ausdrücklich mit `--no-deps` (`tools/tools.sh:77`).

### Unterschiede zum Issue-Text, die der Entwurf berücksichtigen muss

- BKG erzeugt `grid_cells` aus `sources.bkg.geogitter.resolutions`, unabhängig
  von Open-Meteo (`services/infdb-import/src/bkg.py:212`). Open-Meteo liest
  Gemeindezentroide aus `opendata.bkg_vg5000_gem`
  (`services/infdb-import/src/openmeteo.py:259`) und erzeugt keine Grid-Zellen.
  Der gegenteilige Open-Meteo-Docstring im Loader ist veraltet.
- `openmeteo.grid_resolution` steht im Template
  (`configs/config-infdb-import.yml.template:678`), wird aber im Loader nicht
  ausgewertet. Im untersuchten Template ist Open-Meteo **active**
  (`configs/config-infdb-import.yml.template:668`); die im Issue beschriebene
  inaktive Beispielkonfiguration ist nicht dieser Dateistand.
- Gebäude-Basedata liest kein TABULA. TABULA ist ein direkter RO-Heat-Eingang
  (`tools/ro-heat/sql/02_get_tabula_elements.sql:12`). Es darf keine zusätzliche
  Pflichtkante TABULA → Gebäude eingeführt werden.
- Die konfigurierte Zensus-Gebäudetypauflösung ist hier `1km`
  (`tools/infdb-basedata-buildings/configs/config-infdb-basedata-buildings.yml:17`).
  Trotzdem liest Mixed-Use zusätzlich fest die **100m**-Gebäudetyprelation
  (`tools/infdb-basedata-buildings/sql/buildings_sql/06_z_fill_mixed_use.sql:356`),
  auch bei deaktivierter Mixed-Use-Promotion: Der Status begrenzt die
  Kandidaten im Kandidatenfilter, nicht die Ausführung dieser SELECT-Abfrage.
- Die untersuchte FDW-Funktion importiert ausschließlich in das konfigurierte
  `local_schema` (`services/infdb-import/src/infdb_fdw_setup.py:83`), standardmäßig
  `opendata_fdw` (`configs/config-infdb-import.yml.template:53`). Eine automatische
  Veröffentlichung FDW-exklusiver Tabellen in `opendata` ist hier nicht vorhanden.
  Die lokalen Loader werden durch FDW nicht pauschal übersprungen.
- Zusätzlich stimmt der FDW-Aktivierungspfad nicht überein:
  `services/infdb-import/main.py:94` verwendet `if_active("fdw")`, das
  `sources.fdw.status` liest (`services/infdb-import/src/utils.py:138`);
  das Template und `setup_fdw()` verwenden dagegen `infdb-import.fdw`
  (`services/infdb-import/src/infdb_fdw_setup.py:27`). Ein fehlender Pfad ergibt
  `None` (`src/infdb_package/pyinfdb/config.py:115`). Nur `fdw.status` im
  Template auf `active` zu setzen aktiviert diesen Aufruf daher noch nicht.
  Das ist ein eigener Integrationspunkt für #175, kein hier implementierter Fix.

## Änderung und Begründung

### 1. Heutige Produzenten und Importabhängigkeiten

Die Namen in der Tabelle sind die Standardnamen dieses Standes. Wo der Code
Layer entdeckt oder Namen aus Konfiguration zusammensetzt, ist die tatsächliche
Namensregel angegeben. Es handelt sich nicht um eine Zusage, dass alle diese
Relationen in einer konkreten Datenbank bereits existieren.

Für die geographisch geschnittenen Quellen gilt dieselbe indirekte Kante:
`import_layers(scope=True)` → `get_clip_geometry()` → `get_envelop()` /
`fetch_scope_ags_from_db()` → **`opendata.bkg_vg5000_gem`**.
Belege: `services/infdb-import/src/utils.py:704`,
`services/infdb-import/src/utils.py:940`,
`services/infdb-import/src/utils.py:542`,
`services/infdb-import/src/utils.py:479`.
`opendata.scope` ist dabei ein zusätzliches materialisiertes Ergebnis,
keine von diesen Funktionen gelesene Eingangsrelation.

| Produzent / Aufgabe | Heutige DB-Eingänge | Heutige Ergebnisse und Codebeleg |
| --- | --- | --- |
| BKG-Grenzimport | Keine fachliche DB-Relation; GeoPackages von extern | `opendata.bkg_vg5000_{gem,krs,lan,li,rbz,sta,vwg}` und `bkg_nuts250_{n1,n2,n3}`. Import ohne Scope-Clipping: `services/infdb-import/src/bkg.py:198`, `services/infdb-import/src/bkg.py:209`; Layer/Präfix: `configs/config-infdb-import.yml.template:150`. |
| Scope-Auflösung / BKG-Grid | `opendata.bkg_vg5000_gem` und konfigurierte AGS-Muster | `opendata.scope` durch `services/infdb-import/src/utils.py:523`; `opendata.grid_cells` durch `services/infdb-import/src/bkg.py:44`, Füllung über den Grid-INSERT. Grid ruft Scope-Materialisierung und Gebietsabfrage auf (`services/infdb-import/src/bkg.py:63`). Auflösungen im Template: `configs/config-infdb-import.yml.template:168`. |
| LOD2-Rohimport | Scope/BKG für gekachelte NRW-, Bayern- und BW-Downloads | CityGML → CityDB-CLI, `services/infdb-import/src/lod2.py:122`; Scope bei `services/infdb-import/src/lod2.py:262`. Der separate Bergstraße-URL-Zweig benötigt diese Geometrie nicht (`services/infdb-import/src/lod2.py:293`). Nicht direkt `building_view` oder `building_surface`: `services/infdb-import/src/lod2.py:431`. |
| LOD2-Ableitung nach Rohimport | `citydb.feature`, `property`, `geometry_data`, `address` | `building_helpers.*`, `opendata.building_view`, `opendata.building_surface`. Ablauf: `services/infdb-import/src/utils.py:1029`. Quellen: `services/infdb-import/sql/building_helpers.sql:27`, `services/infdb-import/sql/building_helpers.sql:128`, `services/infdb-import/sql/building_view.sql:49`, `services/infdb-import/sql/building_surface.sql:49`. Teils unqualifizierte Namen über `search_path`; die DB-Initialisierung setzt ihn auf CityDB (`services/infdb-db/3dcitydb-5.1.0/postgresql/sql-scripts/create-db.sql:58`). Trotz Namens sind `building_view` und `building_surface` normale Tabellen. |
| Basemap | BKG über Scope-Clipping | `opendata.basemap_<konfigurierter Layer>`; im Template `siedlungsflaeche`, `verkehrslinie`. Quelldatei-Layer heißen `<Layer>_bdlm`, Ziel ohne diesen Zusatz (`services/infdb-import/src/basemap.py:52`). |
| PLZ | BKG über Scope-Clipping | `opendata.postcodes_germany` (`services/infdb-import/src/plz.py:57`). |
| Zensus | BKG über CSV-Clipping | `opendata.<prefix>_<year>_<resolution>_<dataset.table_name>` (`services/infdb-import/src/census2022.py:160`); aktivierte Datensätze und Auflösungen bestimmen die Menge. Clipping ist explizit aktiv (`services/infdb-import/src/census2022.py:178`, `services/infdb-import/src/utils.py:870`). |
| TABULA | Keine fachliche DB-Relation; zwei externe JSON-Dateien | `opendata.tabula_type_elements`, `tabula_layers`, `tabula_materials` (`services/infdb-import/src/tabula.py:120`). |
| Open-Meteo | BKG/AGS-Auflösung, direkt `opendata.bkg_vg5000_gem` | `<schema>.<prefix>_ts_metadata` und `<schema>.openmeteo_ts_data`, standardmäßig `opendata.openmeteo_ts_metadata` / `openmeteo_ts_data` (`services/infdb-import/src/openmeteo.py:43`, `services/infdb-import/src/openmeteo.py:57`, `services/infdb-import/src/openmeteo.py:91`). Metadaten-Präfix ist konfigurierbar, Datentabellenname fest. Zeitraum aus `timing` (`services/infdb-import/src/openmeteo.py:111`). |
| OSM | Persistente Rohdaten in `osm.*` aus pgosm-flex; BKG zum Clipping | `opendata.osm_<entdeckte staging-Tabelle>`; räumliche Tabellen geschnitten, andere kopiert. Staging-Prüfung/Import: `services/infdb-import/src/osm.py:193`; Scope: `services/infdb-import/src/osm.py:207`; Namensregel: `services/infdb-import/src/osm.py:244`. Für Gebäude relevant: `osm_building_polygon`, `osm_poi_point`, `osm_poi_polygon`. |
| OpenData Bavaria: DGM1 | BKG/Scope über LOD2-Kachel-Helfer | `opendata.gelaendemodell_1m` plus persistente COG/VRT-Dateien; Ziel aus Quell-Schema und Dataset-Tabellenname, **ohne** `bavaria`-Präfix (`services/infdb-import/src/opendata_bavaria.py:406`, `services/infdb-import/src/opendata_bavaria.py:444`, `services/infdb-import/src/opendata_bavaria.py:572`). Out-of-DB-Raster benötigen lesbare Dateien, nicht nur Tabellen-Metadaten (`services/infdb-import/src/opendata_bavaria.py:680`). |
| OpenData Bavaria: Tatsächliche Nutzung | BKG/Scope | `opendata.tatsaechliche_nutzung` plus dynamische Views `<table>_<normalisierte nutzart>`. Dieser Zweig verwendet Dataset-Schema oder Standard `opendata` (`services/infdb-import/src/opendata_bavaria.py:748`); Scope-Prüfung, Import und Views: `services/infdb-import/src/opendata_bavaria.py:780`, `services/infdb-import/src/opendata_bavaria.py:808`, `services/infdb-import/src/opendata_bavaria.py:829`. |
| KWP NRW | BKG über Scope-Clipping | `opendata.kwp_nrw_<dataset.table_name>`; bei mehreren Layern zusätzlich `_<layer>`; `_Energietraeger_OpenData` wird entfernt (`services/infdb-import/src/kwp_nrw.py:100`, `services/infdb-import/src/kwp_nrw.py:112`). |
| KWP NRW Oberhausen | BKG über Scope-Clipping | `opendata.kwp_nrw_oberhausen_<konfigurierter Layer>` (`services/infdb-import/src/kwp_nrw_oberhausen.py:69`). |
| Gebäude Neuburg / NRW OpenCloud / Wärmeatlas Bensheim | BKG über Scope-Clipping | Konfiguriertes Schema, im Template `need_intern`; `<prefix>_<layer>` bei gesetztem Präfix, sonst `<layer>`. Belege: `services/infdb-import/src/gebaeude_neuburg.py:59`, `services/infdb-import/src/nrw_opencloud.py:60`, `services/infdb-import/src/waermeatlas_hessen_bensheim.py:59`; gemeinsame Namensregel `services/infdb-import/src/utils.py:695`. Neuburg/NRW haben im Template keinen Präfix. |
| DWD-GeoPackage | Nur bei `sources.dwd.scope=true` BKG; im Template `false` | `need_intern.dwd_<entdeckter GPKG-Layer>` (`services/infdb-import/src/dwd.py:53`, `services/infdb-import/src/dwd.py:68`, `configs/config-infdb-import.yml.template:779`). Keine belegte Kante DWD → RO-Heat. |
| NEED-Schema-Dump | Externes Quellschema bzw. gecachter Dump, keine lokale fachliche Eingangsrelation | Wiederherstellung der im Dump enthaltenen Relationen, standardmäßig Schema `need`; keine deklarierte Liste/Umbenennung (`services/infdb-import/src/need.py:47`, `services/infdb-import/src/need.py:57`). Noch kein verifizierter Ersatzprovider für einzelne OpenData-Verträge. |
| FDW-Setup | Remote-DB/Schema, Verbindung und Berechtigungen | Foreign Tables in `opendata_fdw.*`, Namen aus Remote-Schema (`services/infdb-import/src/infdb_fdw_setup.py:83`). Metadatenimport bestätigt weder Remote-Erreichbarkeit für spätere Abfragen noch Inhalt/Abdeckung. #171 würde zusätzliche CityDB-/Basedata-Provider ergänzen. |
| Changelog-Initialisierung | Keine fachliche Eingangsrelation | `public.changelog` und `public.fn_begin_changelog` (`services/infdb-import/sql/changelog.sql:2`, `services/infdb-import/sql/changelog.sql:12`), aufgerufen durch `services/infdb-import/main.py:118`. Infrastrukturpflicht der schreibenden Tool-SQLs. |

`package.load` und `wetterdienst.load` sind in `services/infdb-import/main.py:77`
und `services/infdb-import/main.py:139` auskommentiert. Sie gehören nicht in
den aktuellen ausführbaren Importgraphen. Für dynamische Layer müssen zukünftige
Manifeste nach Konfigurationsauflösung bzw. Layer-Discovery konkrete Outputs
registrieren; ein Wildcard-Output darf keine einzelne Pflichtrelation bestätigen.

### 2. Heutige Tool-Verträge

`I` bedeutet hier das konfigurierte Eingabeschema (Standard `opendata`),
`B` das Basedata-Ausgabeschema (Standard `basedata`). Ein `LEFT JOIN` macht
fehlende **Zeilen** tolerierbar, aber nicht die fehlende **Relation**.

| Tool / Eingänge | Produzent | Beleg / heutige Verbindlichkeit |
| --- | --- | --- |
| Gebäude: `I.building_view` | LOD2-Ableitung | Pflicht, `tools/infdb-basedata-buildings/sql/buildings_sql/02_fill_id_object_id_building_use.sql:28`. |
| Gebäude: `I.building_surface`, `citydb.feature`, `citydb.property` | LOD2-Ableitung + Roh-CityDB | Pflichtrelationen für Flächen; Roh-CityDB trotz flacher Eingänge, `tools/infdb-basedata-buildings/sql/buildings_sql/04_a_fill_building_surface.sql:27`. Fehlende `Flaeche`-Attribute können durch Geometrieberechnung ersetzt werden, die direkten JOIN-Relationen nicht. |
| Gebäude: `I.grid_cells`, `I.bkg_vg5000_gem` | BKG | Pflicht. Schon `LIKE` braucht Grid, `tools/infdb-basedata-buildings/sql/buildings_sql/01_create_temp_tables.sql:20`; Füllung/AGS-Filter `tools/infdb-basedata-buildings/sql/buildings_sql/06_prepare_grid.sql:21`. Grid-Namen `DE_Grid_ETRS89_LAEA_100m` / `1km` werden in den beiden Grid-INSERTs ausgewählt. |
| Gebäude: `I.zensus_2022_100m_bevoelkerungszahl`, `I.zensus_2022_100m_durchschn_haushaltsgroesse`, `I.zensus_2022_100m_gebaeude_baujahr_mikrozensus` | Zensus | Pflichtrelationen, `tools/infdb-basedata-buildings/sql/buildings_sql/06_prepare_grid.sql:58`, `tools/infdb-basedata-buildings/sql/buildings_sql/06_prepare_grid.sql:66`, `tools/infdb-basedata-buildings/sql/buildings_sql/06_prepare_grid.sql:80`. |
| Gebäude: `I.zensus_2022_<census_building_type_resolution>_gebaeude_typ_groesse` **und** `I.zensus_2022_100m_gebaeude_typ_groesse` | Zensus | Beide Pflicht; bei `100m` dieselbe Anforderung deduplizieren. Dynamischer Zugriff `tools/infdb-basedata-buildings/sql/buildings_sql/06_prepare_grid.sql:97`; fester Zugriff `tools/infdb-basedata-buildings/sql/buildings_sql/06_z_fill_mixed_use.sql:356`. |
| Gebäude: `I.postcodes_germany` | PLZ | Pflicht, `tools/infdb-basedata-buildings/sql/buildings_sql/10_assign_postcode_to_buildings.sql:16`. |
| Gebäude: `I.openmeteo_ts_metadata` | Open-Meteo | Pflicht, `tools/infdb-basedata-buildings/sql/buildings_sql/11_create_building_to_grid.sql:27`. Noch kein Bedarf an `openmeteo_ts_data` in diesem Tool. Der Grid-Mapping-Block ist auskommentiert; keine aktive Produktion von `bld2grid` zusagen. |
| Gebäude: `I.osm_building_polygon`; gemeinsam `I.osm_poi_point` / `I.osm_poi_polygon`; `I.basemap_siedlungsflaeche`; `I.basemap_verkehrslinie` | OSM / Basemap | Bereits optional: `to_regclass`-Prüfungen und Rückkehr ohne Evidenz in `tools/infdb-basedata-buildings/sql/buildings_sql/06_z_fill_mixed_use.sql:154`, `tools/infdb-basedata-buildings/sql/buildings_sql/06_z_fill_mixed_use.sql:202`, `tools/infdb-basedata-buildings/sql/buildings_sql/06_z_fill_mixed_use.sql:242`, `tools/infdb-basedata-buildings/sql/buildings_sql/06_z_fill_mixed_use.sql:291`. POI nur als Paar verwendbar. |
| Wege: `I.basemap_verkehrslinie`, `I.bkg_vg5000_gem`, `I.postcodes_germany` | Basemap, BKG, PLZ | Pflicht, `tools/infdb-basedata-ways/sql/00_a_create_temp_table.sql:22`, `tools/infdb-basedata-ways/sql/08_assign_postcodes.sql:20`. |
| Wege: `B.buildings`, `citydb.property`, `citydb.address` | Gebäude-Basedata / Roh-CityDB | Pflicht, `tools/infdb-basedata-ways/sql/01_a_building_address.sql:89`. Adress-SQL läuft ohne Bedingung; `use_address_information=false` schaltet erst den späteren Direktabgleich ab (`tools/infdb-basedata-ways/sql/01_b_assign_buildings_to_ways.sql:36`). `B.buildings` ist **schreibender** Eingang: `address_street_id` / `assigned_way_id`, `tools/infdb-basedata-ways/sql/01_a_building_address.sql:121`, `tools/infdb-basedata-ways/sql/01_b_assign_buildings_to_ways.sql:61`. |
| RO-Heat, alle Methoden: `<input.schema>.buildings`, fest `basedata.building_surface_area`, fest `opendata.tabula_type_elements/layers/materials` | Gebäude-Basedata / TABULA | Pflicht. `tools/ro-heat/sql/01_get_building_surface_data.sql:4`, `tools/ro-heat/sql/01_get_building_surface_data.sql:31`, `tools/ro-heat/sql/02_get_tabula_elements.sql:12`. `input.schema` überschreibt nicht alle Zugriffe. |
| RO-Heat intern: fest `basedata.bld2ts`, `basedata.buildings`, `opendata.openmeteo_ts_data`, `opendata.openmeteo_ts_metadata` | Gebäude-Basedata / Open-Meteo | Pflicht, `tools/ro-heat/sql/03_heat-demand-r.sql:18`; Name `openmeteo_hourly_temperature_2m` wird im WHERE-Block gefiltert. `debug_demand` liest ebenfalls fest `basedata.buildings` (`tools/ro-heat/sql/00_initialization.sql:112`). |
| RO-Heat EnTiSe (`1R0C`, `1R1C`): fest `basedata.bld2ts`, `basedata.buildings`, `opendata.openmeteo_ts_data` | Gebäude-Basedata / Open-Meteo | Pflicht, `tools/ro-heat/main.py:177`, `tools/ro-heat/src/timedata.py:42`, `tools/ro-heat/src/timedata.py:62`. Der aktive EnTiSe-Lesepfad liest Metadaten nicht direkt; deren IDs/Namen bleiben Teil des Kohärenzvertrags mit `bld2ts`. |
| buildings-to-street: konfiguriert `opendata.basemap_verkehrslinie`, `basedata.buildings` | Basemap / Gebäude-Basedata | Pflicht, `tools/buildings-to-street/configs/config-buildings-to-street.yml:26`, `tools/buildings-to-street/sql/01_buildings_to_street.sql:24`. Produziert eigene Mapping-Relation, verändert nicht `basedata.buildings.assigned_way_id`. |
| LHD: konfiguriert `basedata.buildings` mit `assigned_way_id`, `basedata.ways_per_junction`, `ro_heat.annual_heating_demand` mit kWh-Spalte | Wege (Gebäudezuordnung + Straßen) / RO-Heat **intern** | Pflicht, `tools/linear-heat-density/configs/config-linear-heat-density.yml:27`, `tools/linear-heat-density/sql/01_calc_linear_heat_density.sql:17`, `tools/linear-heat-density/sql/01_calc_linear_heat_density.sql:27`. Das Standard-LHD liest nicht die Ausgabe des separaten buildings-to-street-Tools. |

Die persistenten Ergebnisse sind:

| Aufgabe | Ergebnis / Codebeleg |
| --- | --- |
| Gebäude-Basedata | `B.buildings`, `B.building_surface_area`, `B.buildings_grid_100m`, `B.buildings_grid_1km`, `B.bld2ts`; Füllung `tools/infdb-basedata-buildings/sql/buildings_sql/15_flush_temp_tables.sql:14`, `tools/infdb-basedata-buildings/sql/buildings_sql/15_flush_temp_tables.sql:27`, `tools/infdb-basedata-buildings/sql/buildings_sql/15_flush_temp_tables.sql:33`, `tools/infdb-basedata-buildings/sql/buildings_sql/15_flush_temp_tables.sql:67`, `tools/infdb-basedata-buildings/sql/buildings_sql/15_flush_temp_tables.sql:110`. |
| Wege-Basedata | `B.ways_per_junction`, `B.ways_per_connection`, `B.connection_lines`, `B.nodes_per_junction`, `B.nodes_per_connection`, zusätzlich aktualisierte Gebäude-Zuordnung. DDL `tools/infdb-basedata-ways/sql/00_b_initalization.sql:306`, `tools/infdb-basedata-ways/sql/00_b_initalization.sql:344`, `tools/infdb-basedata-ways/sql/00_b_initalization.sql:382`, `tools/infdb-basedata-ways/sql/00_b_initalization.sql:432`, `tools/infdb-basedata-ways/sql/00_b_initalization.sql:482`. |
| RO-Heat | `<output.schema>.buildings_refurbished_status`, `buildings_rc`; intern `annual_heating_demand` / View `debug_demand`, EnTiSe `entise_summary` und bei `store_timeseries=true` konfigurierte `entise_ts_metadata` / `entise_ts_data`. `tools/ro-heat/sql/00_initialization.sql:52`, `tools/ro-heat/sql/00_initialization.sql:69`, `tools/ro-heat/sql/00_initialization.sql:77`, `tools/ro-heat/sql/00_initialization.sql:115`, `tools/ro-heat/main.py:220`. |
| buildings-to-street / LHD | `buildings_to_street.buildings_to_streets` bzw. `linear_heat_density.linear_heat_density`, Namen konfigurierbar; `tools/buildings-to-street/configs/config-buildings-to-street.yml:36`, `tools/linear-heat-density/configs/config-linear-heat-density.yml:42`. |

**Weitere vorhandene Tool-Verzeichnisse:** `infdb-metadata` liest den
`information_schema`-Katalog (Schemas, Tabellen, Spalten, Schlüssel), keine
Pflicht-BKG-/Gebäudedaten; Einstieg `tools/infdb-metadata/main.py:29`, aktive
Abfragen `tools/infdb-metadata/src/infdb_metadata.py:284`,
`tools/infdb-metadata/src/infdb_metadata.py:296`,
`tools/infdb-metadata/src/infdb_metadata.py:136`,
`tools/infdb-metadata/src/infdb_metadata.py:329`.
JSON/YAML/RDF sind Dateiergebnisse (`tools/infdb-metadata/src/infdb_metadata.py:648`);
RDF-Tooling ist optional (`tools/infdb-metadata/src/infdb_metadata.py:663`).

`pylovo-generation` übergibt `INFDB_SOURCE_SCHEMA=basedata`,
`TARGET_SCHEMA=pylovo` und AGS an externe CLI-Einstiegspunkte
(`tools/pylovo-generation/main.py:30`, `tools/pylovo-generation/main.py:52`).
Compose fordert Gebäude und Wege (`tools/pylovo-generation/compose.yml:16`).
Der eigentliche Tabellenvertrag liegt im nicht ausgecheckten Submodul
`tools/pylovo-generation/src/pylovo` (Gitlink `32f153939b5adb3b77e2734daa0decb05c1bfcf0`,
registriert in `.gitmodules:1`). Deshalb hier keine erfundene Tabellenliste:
vor Aufnahme in den Resolver muss genau dieser Paketstand lokal auditiert werden.

`sunpot` ist eine gesonderte Legacy-Pipeline: Berechnung in CityDB v4 durch
externe Container, danach Export **aller** `sunpot`-Tabellen und CSV-Import
als `sunpot.<Dateiname>` nach v5 (`tools/sunpot/exporter.py:26`,
`tools/sunpot/importer.py:18`). Die Berechnung selbst liegt nicht im Repo;
keine behauptete Abhängigkeit von den aktuellen Basedata-Tabellen.
`_framework` ist ein Beispiel, dessen aktive Demos noch
`opendata.building_lod2` lesen (`tools/_framework/main.py:52`,
`tools/_framework/src/demo.py:58`), eine von der aktuellen LOD2-Ableitung
nicht erzeugte Relation. Das Template erhält keinen produktiven Providervertrag.

### 3. Vorgeschlagenes maschinenlesbares Modell

Ein versioniertes **logisches Relationsregister** und ein Manifest pro Aufgabe
(`services/infdb-import/dependencies/<task>.json`, `tools/<tool>/dependencies.json`)
beschreiben denselben Vertrag. JSON ist hier als prüfbarer Entwurf gewählt;
es benötigt für statische Prüfung nur die Python-Standardbibliothek. YAML mit
demselben Datenmodell wäre eine spätere Formatentscheidung, keine andere Semantik.
Diese Pfade/Dateien und die folgende API sind noch nicht implementiert.

Die Schichten sind getrennt:

| Objekt | Verbindliche Bedeutung im vorgeschlagenen Format v1 |
| --- | --- |
| Relationsvertrag | Stabile ID, z. B. `bkg.municipalities`, `bkg.grid_cells`, `lod2.building_surface`, `census.2022.building_type.100m`, `basedata.buildings`, `weather.openmeteo.metadata`; erforderliche Spalten/Typen/Einheiten, räumlicher und zeitlicher Schlüssel, Probe-ID. Kein physisches Schema in der ID. |
| Provider | Eindeutige ID, physisches Schema/Tabelle oder expliziter Konfigurationspfad, `storage=local/foreign`, `origin=imported/derived`, Produzenten-Aufgabe, Vertragsversion, Datenstand/Kohärenzgruppe. Ein lokal berechnetes Ergebnis ist zugleich `local` und `derived`; diese Kategorien sind keine alternativen Prioritätsstufen. |
| Aufgabe | `id`, `kind=import/derive/tool`, Aktivierung über bestehenden Konfigurationspfad, `requires`, `optional_groups`, `produces`, `mutates`, Infrastruktur-`capabilities`. Direkte Relationen, nicht bloß vorgeschaltete Toolnamen. |
| Input | Relations-ID, `access=read/read_write`, Anforderungen an Scope/Zeit/Parameter und Bindungsgruppe. Konfigurierbare Varianten sind strukturierte Selektoren, keine frei ausgewerteten Python-/SQL-Ausdrücke. |
| Optionalgruppe | Zusammen erforderliche Eingänge für eine benannte Funktion, z. B. beide POI-Relationen. Standardzugriff ist `read`, Standard-Scope `request`; abweichende Anforderungen stehen explizit im Vertrag. Fehlende Eingänge erzeugen `feature_skipped`, nicht `task_failed`. Optionalität nur übernehmen, wenn der ausführbare Verbraucher tatsächlich damit umgehen kann. |
| Readiness-Beleg | Laufzeitdaten: `missing/loading/ready/failed/stale/unknown`, erfolgreich abgeschlossener Lauf, vollständige AGS/Geometrieabdeckung, Auflösungen, Zeitintervalle/Variablen, Vertrags-/Konfigurationshash, ausgewählte Input-Generationen. Nicht aus statischen Manifestaussagen ableiten. |
| Schreibeffekte | Neue Outputs und bestehende `mutates` getrennt. Ein `read_write`-Input muss lokal schreibbar sein; Foreign Tables werden in v1 nicht verändert. Materialisierung ist eine explizite zusätzliche Aufgabe. |

Ein **gekürztes Providerregister** für den gleichen logischen BKG-Vertrag:

```json
{
  "version": 1,
  "provider_order": ["local", "fdw"],
  "relations": [{
    "id": "bkg.municipalities",
    "contract_version": 1,
    "required_columns": {"ags": "text", "geom": "geometry"},
    "probe": "municipality_coverage",
    "providers": [
      {"id": "bkg.local", "priority_class": "local", "storage": "local",
       "origin": "imported", "schema": "opendata", "table": "bkg_vg5000_gem",
       "producer": "import.bkg.boundaries"},
      {"id": "bkg.fdw", "priority_class": "fdw", "storage": "foreign",
       "origin": "imported", "schema": "opendata_fdw", "table": "bkg_vg5000_gem",
       "producer": "import.fdw.opendata"}
    ]
  }]
}
```

Die tatsächliche Schema-/Tabellenkonfiguration ersetzt diese Standardwerte beim
Registrieren eines Providers. Vertrags-Typen bezeichnen kompatible Typfamilien;
beispielsweise darf `ags` in einem kompatiblen Provider auch `varchar` sein.
`priority_class` ist konfigurierbar; gleicher Rang wird stabil nach Provider-ID
aufgelöst. Priorität wirkt **erst nach** Eignungsprüfung. Ein schneller, aber
unvollständiger oder veralteter lokaler Provider verdrängt keinen geeigneten FDW.

Ein **Input-/Output-Entwurf für Gebäude**, wobei das zentrale
Register die anderen Relationsverträge aus obiger Bestandsaufnahme ergänzt:

```json
{
  "version": 1,
  "id": "tool.infdb-basedata-buildings",
  "kind": "tool",
  "capabilities": ["postgres", "postgis", "changelog_write"],
  "requires": [
    {"relation": "bkg.municipalities", "access": "read", "scope": "request"},
    {"relation": "bkg.grid_cells", "access": "read", "scope": "request",
     "resolutions": ["100m", "1km"]},
    {"relation": "lod2.building_view", "access": "read", "scope": "request",
     "binding_group": "citydb_snapshot"},
    {"relation": "lod2.building_surface", "access": "read", "scope": "request",
     "binding_group": "citydb_snapshot"},
    {"relation": "citydb.feature", "access": "read", "scope": "request",
     "binding_group": "citydb_snapshot"},
    {"relation": "citydb.property", "access": "read", "scope": "request",
     "binding_group": "citydb_snapshot"},
    {"relation": "census.2022.population.100m", "access": "read", "scope": "request"},
    {"relation": "census.2022.household_size.100m", "access": "read", "scope": "request"},
    {"relation": "census.2022.construction_year.100m", "access": "read", "scope": "request"},
    {"relation": "census.2022.building_type.100m", "access": "read", "scope": "request"},
    {"relation_family": "census.2022.building_type", "access": "read", "scope": "request",
     "selector": {"config": "infdb-basedata-buildings.data.census_building_type_resolution",
                  "allowed": ["100m", "1km"]}},
    {"relation": "postal.germany", "access": "read", "scope": "request"},
    {"relation": "weather.openmeteo.metadata", "access": "read",
     "binding_group": "weather_catalog", "scope": "weather_support"}
  ],
  "optional_groups": [
    {"feature": "mixed_use.osm_buildings", "relations": ["osm.building_polygon"]},
    {"feature": "mixed_use.business_poi", "relations": ["osm.poi_point", "osm.poi_polygon"]},
    {"feature": "mixed_use.settlement", "relations": ["basemap.settlement"]},
    {"feature": "mixed_use.pedestrian", "relations": ["basemap.ways"]}
  ],
  "produces": ["basedata.buildings", "basedata.building_surface_area",
               "basedata.buildings_grid.100m", "basedata.buildings_grid.1km",
               "basedata.bld2ts"],
  "mutates": []
}
```

`request` ist eine vor Ausführung festgelegte Menge konkreter AGS, mit
Simulationzeitraum und erforderlichen Auflösungen als weiteren Parametern.
`relation_family` plus Selektor bildet die ID durch Anhängen der gewählten Auflösung; doppelte resultierende Inputs werden dedupliziert.
AGS bleiben Strings mit führenden Nullen. Präfixe/LIKE-Muster werden zunächst
über `bkg.municipalities` aufgelöst; nicht über eine andere Gemeinde-Datenquelle
still umgedeutet. BKG-Rohimport benötigt selbst keinen aufgelösten Scope und
bricht daher den sonst entstehenden Bootstrap-Zyklus.
`weather_support` erhält in der ersten Migration den heutigen Kandidatenraum:
die aktuelle Zuordnung sucht den nächsten Metadatenpunkt ohne räumliche
Einschränkung (`tools/infdb-basedata-buildings/sql/buildings_sql/11_create_building_to_grid.sql:29`).
Ein AGS-Filter oder eine Entfernungsgrenze wäre eine eigene fachliche Änderung.

Für weitere Manifeste gelten insbesondere diese Ergänzungen: Wege deklariert
`basedata.buildings` als `read_write` und `mutates` die beiden Zuordnungsfelder;
RO-Heat deklariert Wetterzeitraum/Variable, TABULA und methodenabhängige Outputs;
LHD verlangt den logischen Vertrag `heat.annual_heating_demand_kwh` und die
fertige Wegezuordnung. `entise_summary` mit Wh erfüllt diesen Vertrag nicht
automatisch. Ein Einheiten-/Summary-Adapter wäre ein eigener Produzent.
BKG wird in Grenzimport, Scope-Auflösung und Grid-Ableitung getrennt; FDW kann
somit Grenzimport ersetzen, ohne lokale Grid-Ableitung unmöglich zu machen.

### 4. Auflösung: Coverage, Readiness und gemeinsame Datenstände

1. **Statisch prüfen:** Version/IDs, bekannte Relationsverträge/Probe-IDs,
   vollständige Selektoren und Outputvarianten, doppelte Produzenten,
   unerfüllbare Schreibanforderungen und Zyklen validieren. Alternative Provider
   sind Auswahlmöglichkeiten, keine Pflichtkanten zu allen Produzenten.
2. **Bootstrap und Bestand:** DB-Verfügbarkeit/Capabilities prüfen; FDW-Setup
   nur bei expliziter Aktivierung, dann Katalog erfassen. Für Scope-Auflösung
   geeignete BKG-Grenzen aus Bestand auswählen oder den aktivierten Grenzimport
   planen. Bei fehlendem Scope-Provider einen eindeutigen Fehler ausgeben.
3. **Eignung pro Vertrag prüfen:** Existenz inkl. Views/Foreign Tables,
   SELECT-Recht, erforderliche Spalten/Typen, SRID/Geometrie, Scope, Auflösung,
   Variable und Zeitraum. Zusätzlich Abschlussbeleg des Imports/Derivationslaufs
   auswerten. Registry/Coverage kann später in lokalem Schema `infdb_meta`
   persistiert werden; Status `ready` erst nach erfolgreichen Ergebnisproben.
4. **Provider pro Scope-Anteil wählen:** Default lokal vor FDW. Hat lokal nur
   A und FDW A+B, liest A lokal und B aus FDW, auch bei einer Anfrage A+B.
   Niemals ausschließlich `to_regclass('opendata.<name>')` entscheiden lassen.
   Unbekannte Coverage gilt als `unknown`; keine vollständige regionale
   Versorgung aus irgendeiner vorhandenen Zeile ableiten. Für Altbestände ist
   ein expliziter Coverage-Nachweis nötig.
5. **Komposition begrenzen:** Kombination nur bei definiertem stabilen
   fachlichen Schlüssel, räumlicher Ownership-Regel und kompatiblen Datenständen.
   Überlappende Datensätze werden als vollständige Datensätze nach
   `(Providerpriorität, Provider-ID)` gewählt, nicht feldweise gemischt.
   `grid_cells.id` ist ein brauchbarer Kandidat; Basemap-`ogc_fid` ist ein
   importlokaler Schlüssel, `building_view.objectid` bei Gebäudeteilen nicht
   eindeutig (`services/infdb-import/sql/building_view.sql:14`). Für solche
   Verträge zunächst einen Provider für die gesamte verlangte Abdeckung wählen
   oder mit `composition_unsupported` abbrechen. Das begrenzt den ersten
   Resolver, bis #175 die jeweilige Merge-/Ownership-Regel implementiert hat.
6. **Kohärenz gemeinsam prüfen:** `bld2ts.ts_metadata_id` muss genau zu dem
   Wetterkatalog gehören, dessen Daten gelesen werden. Gleichnamige lokale und
   entfernte Metadaten mit SERIAL-IDs sind nicht austauschbar. LOD2-`feature_id`
   muss ebenso zur gewählten CityDB gehören; `property.val_feature_id` /
   `val_address_id` verlangen denselben Rohdatenstand. `binding_group` bindet
   daher mehrere Inputs an kompatible, aufgezeichnete Generationen. Fehlt dieser
   Beleg, ist die Gruppe unerfüllt, selbst wenn jede einzelne Tabelle existiert.
7. **Plan einfrieren und ausführen:** Gewählte Provider/Generationen, fehlende
   Inputs, geplante Produzenten und übersprungene Funktionen protokollieren.
   Fehlende Pflichtinputs blockieren nur ihre abhängigen Aufgaben. Unabhängige
   Aufgaben dürfen fertig werden; der Gesamtaufruf liefert bei einem blockierten
   oder fehlgeschlagenen angeforderten Ziel einen Fehlerstatus.

Die konkreten Proben sind im Register benannte, begrenzte Python-/SQL-Checks,
nicht beliebiger SQL-Text aus Nutzerkonfiguration. Katalogprüfung allein erzeugt
keinen `ready`-Status. Beispielsweise:

| Vertrag | Zusätzliche Probe / Abdeckungsnachweis |
| --- | --- |
| BKG/Scope | Für jeden angefragten AGS eindeutige, nicht leere Geometrie mit passendem SRID; Auflösung von Mustern darf nicht still die leere Menge als Erfolg melden. |
| BKG-Grid | Angeforderte Grid-Auflösungen und Zellabdeckung des relevanten Gebäudegebiets prüfen; vorhandene 100km-Zellen erfüllen keinen 100m-Vertrag. |
| Zensus/PLZ/OSM | Importbeleg pro Gebiet und Quelle; Schlüssel/Spalten/Geometrie prüfen. Zensus enthält Unterdrückungen und echte Nullbestände: nicht für jedes Gebäude eine Zeile verlangen. OSM/POI kann legitim leer sein; dann reduzierte Funktion explizit melden. |
| LOD2/Derived Basedata | Erfolgreiche Input-Generation + ausgeführte Ableitung; Scope und erwartete Geometrien prüfen. Fehlende oder leere Gebäude können fachlich legitim sein, müssen aber von fehlendem Import unterscheidbar bleiben. |
| Wetter | Für jede referenzierte Serien-ID die erwartete Variable/Einheit sowie alle benötigten stündlichen Zeitpunkte ohne Duplikate/NULL prüfen; `MIN/MAX(time)` allein entdeckt keine Lücken. Zeitraum explizit halb offen, Zeitzonenvertrag festlegen. |
| DGM1 | PostgreSQL kann die referenzierten COG-Dateien lesen, wie der vorhandene Raster-Lesetest; reine Existenz der Rastertabelle reicht nicht. |
| FDW | Begrenzte tatsächliche Remote-Abfrage mit Timeout, plus Coverage-/Generationsbeleg. `IMPORT FOREIGN SCHEMA` ist kein fachlicher Importabschluss. Bei fehlender Remote-Coverage-Metadatenquelle zunächst manuell belegte Abdeckung, kein automatisches Vollständigkeitsversprechen. |

Readiness gehört zu `(Relation, Provider, Generation, Scope, Parameter)`.
Ein Status für München darf nicht den Lauf für ganz Bayern freigeben.
Ein abgeschlossenes leeres Ergebnis braucht einen expliziten `allow_empty`-Vertrag;
bei ungeklärter Leere konservativ blockieren. Input-Änderungen invalidieren
abgeleitete Outputs und `bld2ts`; keine persistente Zuordnung gegen einen neu
nummerierten Wetterkatalog weiterverwenden.

### 5. Einbindung in Import, infdb.sh und Tools

Die Auflösung gehört in eine gemeinsame Python-Komponente unter `pyinfdb`,
mit einem reinen Planner und austauschbaren Probe-/Ausführungsadaptern. Shell
und Compose sind Aufrufer, keine zweite unabhängige Abhängigkeitslogik.

**Geplante Schnittstelle:** `infdb.sh import --plan` würde ein rein lesendes
Planungsprogramm im Importkontext aufrufen; `--check-dependencies` würde nur
prüfen und bei unerfüllten Pflichten ungleich null beenden. Diese Optionen
existieren heute nicht. Sie dürfen nicht ungefiltert als heutige Compose-Argumente
weitergereicht werden. Ein normaler Import führt nach späterer Aktivierung den
gleichen Plan aus. Download/Import werden getrennte Aufgaben, falls der Download
selbst keine Scope-Relation braucht; so können beispielsweise TABULA und der
OSM-Rohimport früher starten als ihre spätere fachliche Verarbeitung.

`main.py` ersetzt dann die feste Prozessliste durch bereite Aufgaben in
topologischer Reihenfolge. Eine deaktivierte Quelle ist kein impliziter Auftrag,
sie wieder zu aktivieren oder herunterzuladen; nutzbare Bestands-/FDW-Daten dürfen
sie trotzdem ersetzen. Ist kein geeigneter aktivierter Produzent verfügbar,
lautet die Diagnose z. B.:

```text
tool.infdb-basedata-buildings: blocked
input: weather.openmeteo.metadata
local: missing opendata.openmeteo_ts_metadata
fdw: not configured
producer import.openmeteo: disabled
action: enable the producer or configure a compatible provider
```

Protokolle zeigen ebenso den ausgewählten Provider, abgedeckte AGS,
Input-Generation und `feature_skipped` für optionale Eingänge. Passwörter oder
vollständige Verbindungsstrings gehören nicht in diese Diagnose.

Ein schematischer Plan für die Standard-LHD-Pipeline:

```text
BKG-Grenzen (lokal oder FDW) -> Scope -> BKG-Grid
Scope -> LOD2-Rohimport -> LOD2-Ableitung
Scope -> Zensus / PLZ / Basemap / Open-Meteo
TABULA                         OSM -> optionale Mixed-Use-Evidenz
LOD2 + CityDB + Grid + Zensus + PLZ + Wettermetadaten -> Gebäude
Gebäude + CityDB-Adressen + Basemap + BKG + PLZ -> Wege + Gebäudezuordnung
Gebäude + Oberflächen + TABULA + bld2ts + Wetterdaten -> RO-Heat intern
Wege/Gebäudezuordnung + Jahresbedarf in kWh -> LHD
```

Der Datengraph erlaubt Gebäude-RO-Heat und Wege teilweise unabhängig; der erste
Scheduler verwendet jedoch konservative Schreib-/Lese-Sperren pro Relation
und AGS, weil Wege Gebäude verändert. Verschiedene AGS können parallel laufen,
sofern auch gemeinsame DDL/Initialisierung koordiniert wird. Import-Reset,
FDW-Schema-Neuanlage und `building_helpers`-Neuanlage benötigen exklusive
Sperren. Der heutige Import löscht `opendata` und beendet andere DB-Sessions
(`services/infdb-import/main.py:104`); er kann deshalb noch nicht gefahrlos
parallel mit konsumierenden Tools geplant werden. Ein Planner darf vorhandene
Provider, die der geplante Reset löscht, nicht als zukünftige Inputs zählen.
V1 plant diesen Reset als exklusive Invalidierung; seine Entfernung ist separat.
Workerzahl begrenzen, einschließlich innerer Pools; keine unbeschränkte
Multiprocessing-Freigabe aus dem Graphen ableiten.

Tools bekommen denselben Preflight auch bei `tools.sh -t` und direktem
Python-Aufruf. Bestehende Compose-Kanten bleiben während der Migration erhalten.
`infdb.sh start` startet Infrastruktur; Datenproduktion erfolgt weiterhin im
ausdrücklichen Import-/Tool-Aufruf. DB-Service-Readiness aus #163 und fachliche
Daten-Readiness aus #169 sind unterschiedliche Prüfungen.

### 6. Übergang von festen Schemas zu aufgelösten Inputs

Ein Resolver allein genügt nicht: Das aktuelle Gebäude-SQL kann nicht
`building_surface` aus einem Schema und Grid/Wetter aus einem anderen lesen.
Es benötigt pro Input gebundene, sicher quotierte Relationsreferenzen statt eines
einzigen `input_schema`; RO-Heat benötigt dasselbe für seine festen Schemas.
Für reine Lesepfade kann alternativ ein pro Lauf isoliertes Bindungsschema mit
Views auf die ausgewählten Provider dienen. Views/Tabellen für Kombinationen
müssen Scope-Filter, Ownership und Provenienz erhalten; **keine** globalen
Fallback-Views in `opendata`.

Ein `--plan` erzeugt keine Bindungsviews. Erst die Ausführung bindet Inputs;
sie ändert keine Quelldaten. Optionales Fehlverhalten bleibt sichtbar:
die vorhandenen Mixed-Use-Prüfungen müssen den gebundenen Relationsnamen prüfen,
sonst würde z. B. eine FDW-POI-Relation fälschlich als fehlend gelten.
Schreibpfade (Wege → Gebäude) erhalten ausschließlich lokale Ziele.
Für #171 ist daher ein FDW-Basedata-Provider als RO-Heat-Lesequelle möglich,
als Wege-Schreibquelle zunächst unzulässig. Kopieren/Materialisieren samt
Coverage-/Generationsbeleg ist ein eigener, sichtbarer Plan-Schritt.
Roh-CityDB wird bis zur geprüften FK-/Snapshot-Bindung nicht aus mehreren
Providern zusammengeführt.

### 7. Migration in kleinen Schritten

1. **Dieser Commit:** belegte Inventur, Modell, Integrationsstellen und
   Prüfmatrix; keinerlei Runtime-Verhaltensänderung. Ein Regex-Validator, der
   nur einen Tabellennamen irgendwo im Code findet, würde die aufgeführten
   Schema-, Optionalitäts- und ID-Kohärenzfehler nicht erkennen und wird deshalb
   nicht als scheinbare Vollständigkeitsprüfung hinzugefügt.
2. **Deklarationen ohne Ausführung:** Relationsregister und Manifeste für
   BKG/Scope/Grid, LOD2-Rohimport/Ableitung, Zensus/PLZ/TABULA/Open-Meteo/OSM
   sowie Gebäude, Wege, RO-Heat und LHD. Alle aktiven SQL-Dateien und Python-
   Lesepfade einschließlich Varianten gegen Verträge auditieren; `16_`-SQL wird
   vom Gebäude-Einstieg derzeit ausgeschlossen
   (`tools/infdb-basedata-buildings/main.py:78`). Reine Manifestvalidierung in
   CI, noch keine Provider-Umschaltung; übrige dynamische Quellen ergänzen.
3. **Read-only Preflight/Plan:** lokaler Bestand, zunächst nur genau die heute
   adressierten Schemas. Fehler/fehlende Coverage zunächst als Bericht, mit
   explizitem striktem Check. Abschluss-/Coverage-Belege für neue Imports
   erzeugen; Altbestände nur mit belegten Annahmen aufnehmen. FDW-Aktivierungspfad
   mit #175 korrigieren, tatsächliche Remote-Proben ergänzen.
4. **Gebundene Lesepfade + #175:** pro Relation aufgelöste Referenzen;
   lokale/FDW-Abdeckung, Kohärenzgruppen und Merge-Regeln implementieren und
   testen. Lokale Datensätze ohne FDW-Pendant bleiben nutzbar. Erst danach
   `local-first` außerhalb identischer voller Abdeckung freischalten.
5. **Planbasierte Ausführung:** feste Importliste ablösen, Fehler-/Skip-Status
   weitergeben und nach Ausführung Ergebnisse validieren. Sperren/Invalidierung
   integrieren; strict Preflight in Tools aktivieren. Optionalität für Wetter
   oder Grid nur nach eigener SQL-Änderung und aktualisiertem Vertrag.
6. **#171 / Spezialtools:** zusätzliche Basedata-/CityDB-FDW-Verträge,
   Materialisierungsstrategie; Pylovo-Submodul und Sunpot-Pakete mit konkretem
   Versionsstand auditieren. Erst dann diese Tools als vollständig geprüft
   deklarieren.

## Prüfung

Dieser Dokumentationsschritt braucht keinen DB-/Docker-/Netzwerktest. Die
Bestandsaufnahme wurde durch Lesen der Einstiegspunkte, Konfigurationen und
umgebenden SQL-/Python-Blöcke erstellt, nicht aus dem Issue übernommen.
Lokale Prüfung von Belegpfaden/-zeilen, JSON-Syntax/Beispielstruktur,
Whitespace und Patch-Reproduktion wird im Review-Protokoll dokumentiert.
Ein Dokumentationscheck ist kein Test des noch nicht implementierten Resolvers.

Für die spätere Implementierung muss die folgende **fachliche Testmatrix**
erfüllt werden. Der reine Planner kann mit In-Memory-Katalog, Probe- und
Coverage-Fixtures ohne DB/Netzwerk getestet werden. PostgreSQL/PostGIS-/FDW-
Integration wird separat benötigt; ihre Semantik ist nicht durch SQLite bewiesen.

| Fall | Erwartetes Ergebnis |
| --- | --- |
| Nur lokal, vollständig | Heute passende Inputs bleiben lokal; konsistenter Graph/Plan ohne FDW. |
| Nur FDW, vollständig | Reiner Leser verwendet FDW; notwendige lokale Ableitungen bleiben planbar. Wege erhält keine Foreign-Table als Schreibinput. |
| Lokal A, FDW A+B, Anfrage A/B/A+B | A lokal, B FDW; A+B kombiniert bei freigegebenem Merge-Vertrag. Ein inkompatibler/fehlender Merge-Vertrag liefert Diagnose bzw. einen vollständigen Einzelprovider. |
| Überlappende Daten / wechselnde Katalog-Reihenfolge | Identische deterministische Auswahl, keine doppelten logischen Zeilen oder feldweise vermischten Datensätze. |
| Existierende leere/unvollständige Tabelle | Kein pauschales `ready`; valide abgeschlossene Leere nur bei explizitem Vertrag. Fehlender AGS oder falsche Grid-Auflösung blockiert. |
| BKG aus FDW, lokales Grid/Open-Meteo | Scope/Download erhält denselben logischen BKG-Input; keine feste `opendata`-Annahme. |
| Fehlende Wettermetadaten / Grid | Gebäude vor SQL-Start blockiert; kein unbemerkter Wechsel zu optional. |
| Gemischte SERIAL-/CityDB-IDs | Individuell existierende Tabellen mit inkompatiblen Generationen blockieren die Bindungsgruppe. |
| Fehlende optionale POI-Teilrelation | POI-Funktion als Gruppe übersprungen; übriger Lauf funktioniert. Pflicht-Zensus bleibt Pflicht auch bei Mixed-Use aus. |
| Wetter mit Jahresgrenzen/Lücken/Duplikaten | Exakter Zeit-/Variablenvertrag, Lücken trotz korrektem MIN/MAX erkannt; Ergebnisse anderer Simulationjahre erfüllen den Input nicht. |
| RO-Heat EnTiSe mit Standard-LHD | Kein Provider für kWh-Jahresbedarf ohne expliziten Adapter; verständliche Varianten-/Einheitendiagnose. |
| Fehler/Deaktivierung/Zyklus/Reset | Abhängige Aufgabe startet nicht; unabhängige Aufgaben können abschließen, Zielaufruf scheitert. Kein automatisches Aktivieren, kein Verwenden eines vom Reset gelöschten Inputs. |

## Offene Punkte / Grenzen

Konservativ entschieden wurde: Dokumentation statt neuer Runtime-Manifeste;
heutige Pflichtinputs bleiben Pflicht; deaktivierte Quellen werden nicht
automatisch aktiviert; unbekannte Coverage/Kohärenz genügt nicht; Schreiben
über FDW ist ausgeschlossen. Diese Entscheidungen vermeiden Änderungen an
Rechenergebnissen durch einen bloßen Infrastrukturentwurf.

Das zuständige Fachteam sollte folgende fachliche Fragen vor den entsprechenden Migrationsschritten
entscheiden:

1. Soll Wetterzuordnung für Gebäude optional werden? Falls ja: Welche Outputs
   und Funktionen fehlen dann? Grid-Optionalität muss unabhängig davon entschieden
   werden; beide sind heute Pflicht.
2. Soll die Zuordnung weiter den nächsten Punkt des gesamten vorhandenen
   Wetterkatalogs wählen oder einen regional/zeitlich begrenzten Kandidatenraum?
   Wie werden mehrere Variablen und zulässige Entfernungen behandelt?
3. Welche Datenstände gelten als kompatibel, und wer liefert vollständige
   Coverage-/Generationsbelege für Remote- und Altbestände? Welche Verträge
   erlauben legitim leere Ergebnisse?
4. Welche stabilen fachlichen Schlüssel/Ownership-Regeln tragen die
   Kombination räumlich überlappender LOD2-/Basemap-/Zensus-Provider? Bis dahin
   bleibt Komposition für diese Verträge eingeschränkt.
5. Soll LHD beide RO-Heat-Methoden unterstützen? Dann benötigt EnTiSe einen
   expliziten kWh-Jahresbedarf-Adapter; reine Compose-Reihenfolge reicht nicht.
6. Soll der heutige destruktive Import-Reset künftig optional werden? Der erste
   Scheduler muss ihn bis dahin exklusiv planen und alle betroffenen Ergebnisse
   invalidieren.

Nicht nachgewiesen sind tatsächlicher DB-Inhalt, Laufzeitfehler eines konkreten
Nutzerlaufs, Remote-Abdeckung und interne Pylovo-/Sunpot-Verträge. Die Kriterien
von #169 sind mit diesem ersten Schritt **noch nicht umgesetzt**; das Dokument
präzisiert ihre nachfolgende Umsetzung und die Abstimmung mit #175/#171.


## Runtime-Stand nach Review 4

Für R1-169-S1 ist jetzt ein begrenzter Runtime-Teil implementiert. Die darüber
beschriebenen umfassenden JSON-Manifeste, Coverage-/Generationsbelege und der
allgemeine Workflow-Planer bleiben Entwurf. Die obige Testmatrix ist weiterhin
keine Aussage, dass alle Fälle implementiert oder gegen PostgreSQL geprüft sind.

### Gemeinsames ausführbares Modell

`pyinfdb.dependencies.Input` beschreibt logischen Namen, physische Standardrelation,
benötigte Spalten, Pflicht/Optionalität, Zeilenpflicht, Schreibbedarf und einfache
Scope-/Werte-/Zeitfensterprüfungen. `preflight()` löst diese Verträge über denselben DB-Client
für lokale Tabellen, Foreign Tables und abgeleitete Tabellen/Views auf. Jede
gewählte Relation wird mit Providerart geloggt; fehlen Pflichtinputs, enthält
`DependencyError` Aufgabe, logischen Input, versuchte Provider und Ablehnungsgrund.
Der Preflight schreibt keine Tabellen oder Views und kopiert keine FDW-Daten.

Die Prüfung liest den PostgreSQL-Katalog und führt `SELECT EXISTS` auf dem
gewählten Provider aus. Existenz allein reicht nicht: benötigte Spalten müssen
vorliegen, Pflichtrelationen nutzbare Zeilen enthalten, konfigurierte Non-NULL-
Spalten belegt sein. Bei AGS-Spalten muss **jedes** angeforderte Muster mindestens
eine passende nutzbare Zeile liefern. Die Grid-Prüfung fordert sowohl den
100m- als auch den 1km-Namen. CityDB-Adressrelationen dürfen leer sein, müssen
aber als Relation mit den gelesenen Spalten vorhanden sein. RO-Heat fordert
Wetterzeilen mit nichtleeren Werten im konfigurierten Simulationsjahr; Bestände
ausschließlich außerhalb dieses Jahres genügen nicht.

Das ist ein Mindestnachweis von Nutzbarkeit, **kein** Nachweis vollständiger
Gebietsabdeckung, gültiger Geometrien/SRIDs, kompatibler IDs, passender Einheiten,
abgeschlossener Imports oder lückenloser Wetterjahre. Ein AGS-Präfix mit einer
Gemeinde beweist nicht, dass alle Gemeinden dieses Präfixes verfügbar sind.

### Tatsächliche Aufrufe und Providerbindung

- Gebäude-Basedata, Wege-Basedata, RO-Heat, buildings-to-street und LHD prüfen
  ihre deklarierten Inputs vor dem ersten schreibenden SQL-Aufruf. Die Deklarationen
  stehen zentral in `pyinfdb.tool_dependencies.tool_inputs()`. Sie erfassen die
  belegten Relationskanten und zentrale Spalten; eine vollständige SQL-Typ- und
  Spaltenvalidierung ist damit noch nicht zugesagt.
- buildings-to-street bindet Straßen und Gebäude tatsächlich an die aufgelösten
  Schema-/Relationsparameter. Für OpenData gilt standardmäßig die Reihenfolge
  konfiguriertes Schema `opendata`, danach `opendata_fdw`; fehlt oder scheitert
  der erste nutzbare Provider, wird der nächste geprüft. Andere Standardschemas
  erhalten keinen erfundenen FDW-Namen. Explizite Providerlisten können lokale,
  FDW- oder abgeleitete Schemas in beliebiger Priorität angeben.
- Die komplexen Pipelines bleiben an die Schemas gebunden, die ihre SQLs lesen.
  Eine abweichende Providerliste wird vor Ausführung abgelehnt. Das vermeidet
  eine erfolgreiche Prüfung eines Providers, der anschließend gar nicht gelesen
  würde. Foreign Tables im tatsächlich konfigurierten Leseschema werden geprüft;
  Wege akzeptiert `buildings` als Schreibinput ausschließlich als lokale Tabelle.
- Die optionalen OSM-/Basemap-Evidenzblöcke in Gebäude-Basedata bekommen echte
  SQL-Flags. Fehlende, leere oder spalteninkompatible optionale Quellen deaktivieren
  nur den jeweiligen Block; POI wird als Paar deaktiviert. Grid und Wettermetadaten
  bleiben Pflicht. Die Berechnungsformeln werden nicht geändert.

Beispiel für eine explizite Priorität in `config-buildings-to-street.yml`:

```yaml
buildings-to-street:
  dependencies:
    providers:
      streets: [opendata, opendata_fdw]
      buildings: [basedata, reviewed_basedata]
```

Die Listeneinträge sind **Schemas**, die Relation und Spalten kommen weiter aus
`data.streets` bzw. `data.buildings`. `reviewed_basedata` ist ein Beispielname;
der Anwender muss die Kompatibilität zu seinem Straßenbestand bestätigen.
Der Resolver erzeugt keine Provider und aktiviert keine Quellen.

### Importreihenfolge

BKG bleibt die erste synchrone Aufgabe. Danach werden nur aktive Quellen gestartet.
Die Scope-Verbraucher sind explizit deklariert. DWD verwendet wie sein Loader
bei fehlendem/null `sources.dwd.scope` den Default `true`; explizites `false`
deaktiviert das Scope-Gate. Bei LOD2 benötigen aktive NRW-/Bayern-/BW-Unterquellen
BKG-Geometrie, der direkte Hesse-Bergstraße-Zweig dagegen nicht.
Preflight und Loader verwenden dieselbe Scope-Normalisierung: ein String ist ein
einzelnes AGS-/LIKE-Muster; mehrere Präfixe werden als YAML-Liste angegeben
(`scope: ['05', '09']`). Ein Komma-String wird nicht aufgeteilt.
Jeder Scope-Verbraucher prüft BKG/AGS vor Prozessstart und erneut im Worker vor
Download/Import. Ein blockierter Verbraucher startet nicht; unabhängige aktive
Quellen können abschließen. `multiproccesing.max_cores` begrenzt die gleichzeitig
laufenden Loader durch Batches; ohne Multiprocessing läuft jeweils einer.
Auch bei Konfigurationsfehlern (etwa einer ungültigen Providerliste) werden
bereits gestartete Loader im `finally` gejoint und geschlossen; erst danach
stoppt der zentrale Logger. Der ursprüngliche Fehler wird weitergegeben.

LOD2-Ableitung startet nach erfolgreichem aktivem Rohimport oder mit nutzbarem
vorhandenem CityDB-Bestand bei inaktiver LOD2-Quelle, stets nach Prüfung der
CityDB-Relationen. Ein fehlgeschlagener aktiver Rohimport blockiert die Ableitung. Die erzeugten flachen Relationen werden anschließend auf
nutzbare Zeilen geprüft. BKG- und Ableitungsfehler werden weitergeworfen;
blockierte/fehlgeschlagene aktive Loader erzeugen einen Fehlerstatus des Imports.
Nicht alle Loader garantieren bereits vollständige Output-/Fehlerverträge.
Das konfigurierte LOD2-Ausgabeschema wird separat vor Ableitungs-DDL geprüft:
Es muss bereits existieren, auch bei Hesse-only ohne BKG. Ein fehlendes Schema
ist ein eigener Fehler und wird nicht durch eine fremde BKG-Pflicht ersetzt.

Der bestehende Clean-Reset bleibt erhalten. G4 (`clean` gegenüber vorhandenem
BKG-Bestand) wird hier **nicht entschieden**. Import-Scope liest weiterhin
`opendata.bkg_vg5000_gem`; FDW-BKG-Bindung und #175 müssen abgestimmt werden.

### Weiterhin offen

Die Runtime-Kriterien von #169 sind teilweise umgesetzt, das Gesamtfinding bleibt
für den übrigen Featureumfang offen: vollständige Coverage-/Generationsverträge,
zeitliche Wetterprüfung, Bindung aller komplexen SQLs je Relation, ein gemeinsamer
Importer-/Tool-DAG mit Zyklusprüfung und Invalidierung sowie Pylovo-/Sunpot-Verträge.
Live-PostgreSQL/PostGIS-/FDW-Integration ist zusätzlich erforderlich; die
Offline-Tests prüfen den Katalogpfad mit Doubles und Zeilenabfragen mit SQLite,
nicht die Semantik von postgres_fdw oder PostGIS.

**Offene Frage für das Fachteam:** Welche Coverage-/Generationsbelege erlauben die
Kombination lokaler und entfernter CityDB-/LOD2-/Wetterbestände, und welche
fachlichen Leerbestände sind zulässig? Bis dahin keine automatische Kombination
oder Aufweichung der Pflichtinputs. #163-vs-D-`cmd_import` und #165-Limits werden
hier ebenfalls nicht entschieden.
