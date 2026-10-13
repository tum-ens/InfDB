# Mixed Building: Debug-Report für Beneharo und Kadir

Stand: 13.10.2026, Abschlussprüfung. Ausgangsbasis: codex/rebase-consolidated-fixes-2026-10-12 (a4b0b6eb), auf develop (48e23020). Code und Tests auf dem Proxmox-Runner. Die konsolidierten Fixes sind im vollständigen Originalhistorien-Checkout `publish/rebase` zur Veröffentlichung vorbereitet. Der Remix bestand mit 9ba5f878 in [Pipeline #941493](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941493). Alle fünf Stack-Stufen erhalten nun dieselben gemeinsamen Korrekturen durch Vorwärtsmerges; ihre neuen GitLab-Ergebnisse werden separat kontrolliert. Die offene Security-Freigabe steht im Abschnitt „Security-Abnahme vor Veröffentlichung“.

## Fachliches Ziel und Entwicklung der MRs

[Issue #164](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/work_items/164) beschreibt drei Probleme: zu viele Bewohner in rein als Residential geführten Gebäuden, fehlende Bewohner/Haushalte in gewerblich klassifizierten Gebäuden mit Wohnungen und überschätzte gewerbliche Lasten durch die Verwendung sämtlicher Geschossflächen. Die geforderte Lösung soll die bekannte Zensusbevölkerung umverteilen. Nachträglich zusätzliche Haushalte anzunehmen würde dagegen doppelt zählen.

Die Akzeptanzkriterien umfassen getrennte Wohn-/Nichtwohnflächen, die Berücksichtigung des Wohnanteils bei der Bewohnerverteilung, einen Summenabgleich je Zensuszelle sowie die explizite Kennzeichnung von Zellen ohne geeignete Wohnfläche.

| Stand | Ansatz | Fachliche Annahmen |
| --- | --- | --- |
| [MR !151](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/merge_requests/151), gemergt 28.08.2026 | Gewichtete OSM-/Adress-/Flächensignale; Zensus-2022-anderergebaeudetyp als Obergrenze; separate Rettung bei fehlendem Residential-Gebäude | Indirekte Hinweise und konfigurierte Schwellen; ein Wohnanteil ist noch kein Beweis für gemischte Nutzung |
| [MR !154](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/merge_requests/154), gemergt 07.10.2026 | Unknown mit mindestens zwei Geschossen wird grundsätzlich Mixed; lokal validierte Ausschlussregeln; Zensus-2011-Quote ergänzt Residential/Commercial | Fehlende Klassifizierung wird als mögliche Mischnutzung interpretiert; 2011 dient als historische Zielanzahl |

Im Review von !154 erklärt Kadir die 1-%-Schwelle ausdrücklich als eigene Annahme. Beneharo fordert deren Dokumentation und Kalibrierbarkeit; eine automatisch optimierte Schwelle wurde dort nicht verlangt. Weitere besprochene Korrekturen waren reproduzierbare Auswahl über md5(objectid), zusätzliche OSM-Ausschlüsse sowie ein Gebäudetyp für Mixed, damit RO-Heat diese Gebäude verarbeitet. Diese Punkte sind im heutigen SQL enthalten.

Die MR-Beschreibungen berichten mehr erfasste Bevölkerung beziehungsweise mehr Mixed-Gebäude. Diese Zahlen stammen aus den damaligen Autorenläufen. Sie wurden heute nicht mit denselben kommunalen Daten reproduziert und belegen für sich keine korrekte Gebäudeklassifizierung.

## Nachgewiesene Verarbeitungsfehler und Korrekturen

### Bestehende Gebäudetabellen werden nicht migriert

00_initalization.sql definiert die Mixed-Use-Spalten nur im CREATE TABLE IF NOT EXISTS. PostgreSQL verändert dadurch keine bereits vorhandene Tabelle. Der Initialisierungsguard prüft außerdem die Gebäudetabelle und eine Helperfunktion, nicht die neuen Spalten.

01_create_temp_tables.sql kopiert anschließend die bestehende Struktur mit LIKE ... INCLUDING ALL. Damit fehlen auch in temp_buildings residential_floor_area, nonresidential_floor_area, mix_rule und mix_exclusion_reason. Das Mixed-Use-SQL und die nachgeschalteten Occupants-/Households-/Flush-Schritte benötigen diese Felder. Eine Neuinstallation und das Upgrade einer bestehenden Installation verhalten sich deshalb unterschiedlich.

**Korrektur:** Die vier Spalten mit ALTER TABLE ... ADD COLUMN IF NOT EXISTS ergänzen, außerhalb des Blocks nur für neue Ressourcen und unter dem bestehenden Initialisierungslock. Bestandsdaten müssen dafür nicht gelöscht werden.

**Realer Nachweis:** Auf PostgreSQL 17.11/PostGIS 3.6.4 das vollständige Init-Skript ausführen, eine Gebäudezeile einfügen, die vier Spalten wie in einem Altschema entfernen und die Initialisierung zweimal wiederholen. Ursprünglicher Code: 0 neue Spalten; korrigierter Code: 4 Spalten. Die Bestandszeile bleibt in beiden Fällen vorhanden.

### Der Ausschalter gilt nicht für die Zensus-Quote

STEP 3 beachtet mu_status = active. STEP 4 prüft bisher nur die Verfügbarkeit von zensus_2011_100m_gebaeude_art. Auch bei deaktivierter Mixed-Use-Konfiguration kann die Quote deshalb Residential/Commercial nach Mixed ändern.

**Korrektur:** STEP 4 beendet sich ebenfalls, wenn mu_status nicht active ist. Der Single-Use-Flächensplit bleibt verfügbar.

**Realer Nachweis:** Eine 100-m-Testzelle enthält Unknown, Residential, Commercial und ein eingeschossiges Unknown-Gebäude; Zensus-Quote 2. Bei not-active verändert der Ausgangscode dennoch Residential nach Mixed. Der korrigierte Code erhält alle vier Klassifikationen.

### Die konfigurierte Indikatorliste hat keine Wirkung

`non_residential_indicators` steht im ausgelieferten YAML, wurde aber weder vom Entrypoint weitergegeben noch vom SQL ausgewertet. Alle fest eingebauten Indikatoren konnten deshalb unabhängig von der Liste wirken.

**Korrektur:** Unterstützte Namen validieren und als explizite Auswahl an das SQL weitergeben. Eine leere Liste deaktiviert die Ausschlüsse; ein unbekannter Name wird vor den SQL-Schritten abgelehnt. Ohne Listenschlüssel bleibt aus Kompatibilitätsgründen die bisherige vollständige Auswahl bestehen. Auch nichtendliche Zahlen, ungültige Flächenanteile und negative Entfernungen werden vor den SQL-Schritten abgefangen.

**Realer Nachweis:** OSM bezeichnet das Unknown-Testgebäude als Büro; das Residential-Referenzgebäude trägt dieses Signal nicht. Mit ausgewähltem `osm_nonresidential` bleibt es Unknown. Mit leerer Auswahl wird es Mixed. Vor dem Fix blieb es trotz leerer Auswahl Unknown.

### Einzelrundung erzeugt zusätzliche Bewohner

`GREATEST(ROUND(...), 1)` erzwingt pro geeignetem Gebäude mindestens eine Person. In einer Zelle mit drei geeigneten Gebäuden entstehen daher bei Quellbevölkerung 0, 1 oder 2 jeweils drei Personen. Bei fehlendem Zensuswert erzeugt PostgreSQLs `GREATEST` ebenfalls den Mindestwert, statt die Zuordnung unbekannt zu lassen.

**Korrektur:** Größte-Reste-Verteilung mit numerischen Anteilen: zunächst ganzzahlige Abrundung, dann Vergabe der verbleibenden Personen an die größten Nachkommarestwerte. Objektkennung und ID entscheiden Gleichstände reproduzierbar. Nur bekannte, nichtnegative Zellbevölkerung und nutzbares Wohnvolumen werden verteilt. Null bleibt null Personen; fehlende Bevölkerung bleibt unbekannt.

Die temporäre Tabelle `temp_building_population_balance` enthält Quellbevölkerung, zugeordnete Bevölkerung, geeignete Gebäudezahl und Status je vorbereiteter Zelle. Ein echter Summenfehler löst eine SQL-Exception aus. Zellen ohne geeignete Wohnfläche werden mit ihrer unzugeordneten Bevölkerung als NOTICE gemeldet. Der frühere Nachbarzellenblock konnte Gebäude ohne eigene Gewichtszeile nicht zuordnen; fremde Zellbevölkerung wird nicht zusätzlich verteilt.

### Haushalte entstehen in leeren Gebäuden und null Haushaltsgröße bricht SQL ab

Die frühere Mindestwertregel erzeugt auch bei null Bewohnern mindestens einen Haushalt. Bei `durchschnhhgroesse = 0` bricht die Division den Lauf ab.

**Korrektur:** Null Bewohner ergeben null Haushalte. Bei fehlender oder nichtpositiver Haushaltsgröße bleibt die Schätzung für bewohnte Gebäude NULL. Ein alter, kopierter Nachbarzellenblock berechnete Bewohner statt Haushalte und aktualisierte keine Gebäude; entfernt. Eine Ersatzschätzung aus Nachbarzellen braucht eine ausdrücklich definierte fachliche Regel.

## Weitere Integrationsbefunde

- Der Building-Entrypoint erstellt über 00_tabula_elements.sql einen TABULA-Katalog, löste aber dessen Rohquellen nicht zusammen mit den übrigen Session-Views auf. tabula_type_elements, tabula_layers und tabula_materials wurden als optionale Quellen aufgenommen, mit allen tatsächlich gelesenen Spalten. Die im Building-SQL vorhandene Möglichkeit, ohne TABULA fortzufahren, bleibt erhalten; RO-Heat hat eigene verpflichtende TABULA-Verträge.
- Der Building-Entrypoint schloss den Logger nur bei Erfolg. Die Bereinigung steht jetzt in finally; Konfigurations-, Preflight- und SQL-Fehler werden weiterhin propagiert.
- Die ursprüngliche rote Remix-Pipeline hatte erfolgreiche Python-Tests. Erst der Artefakt-Upload scheiterte mit HTTP 500 vom GitLab-Endpunkt. Der erneute Testjob heute bestand einschließlich Upload. Die interne Serverursache ist ohne GitLab-Serverlogs unbekannt.
- Die konsolidierte Rebase-Pipeline wird zunächst durch das veraltete Importer-Lockfile blockiert. Dieses wurde auf dem Runner in den tatsächlichen Containerpfaden aktualisiert; Gesamt-CI-Verifikation folgt.

## Tatsächlich ausgeführte Prüfungen

Testdatei: tests/integration/test_mixed_use_postgis.py. Eigener Container infdb-ci-debug-mixed-20261013, Datenbank mixed_ci, kein Netzwerk, kein Hostport, keine bestehenden Datenvolumes.

| Fall | Ausgangscode | Korrigierter Code |
| --- | --- | --- |
| Fehlende optionale Evidenz; Flächenanteile summieren sich zur Bruttofläche | bestanden | bestanden |
| Deaktivierte Promotion trotz verfügbarer Zensus-Quote | fehlgeschlagen | bestanden |
| Aktive Quote: Auswahl wiederholbar, eingeschossiges Gebäude unverändert | bestanden | bestanden |
| Altschema zweimal upgraden und Bestandsdaten behalten | fehlgeschlagen | bestanden |

Für den Vorher-Lauf lesen dieselben Tests den unveränderten Ausgangscode aus dem Runner-Snapshot (INFDB_MIXED_SQL_BASELINE=1). Belege: mixed-postgis-before.log und mixed-postgis-second.log/.xml.

Erweiterung nach MR-/Issue-Review: Vor den neuen Korrekturen **8 fehlgeschlagen, 7 bestanden** (`mixed-domain-before.log/.xml`). Danach **60 bestanden** einschließlich Entrypoint-/Consumer-/Credential-Regressionen (`mixed-domain-after.log/.xml`). Nach Ergänzung der expliziten Zellberichte besteht der echte DB-CI-Aufruf **17 Mixed-Use-Fälle und 11 Heat/LHD/Jahres-Fälle**, ohne Skips (`db-domain-final.log` und `test-results/*.xml`).

Aktuelle Root-CI-Suite auf dem Runner: **387 bestanden, keine Skips, 27 abgewählt** (`shared-files-consolidated-root-final.log`; vorher vollständige Suites in `release-all-suites-second.log`). Die Compose-CLI-Integration ist ausdrücklich aktiviert; der Scanner-Scope-Test läuft und besteht. Die 27 DB-/E2E-Fälle sind außerhalb des Root-Unit-Aufrufs; die echten DB-Regressionen laufen im separaten Pflichtjob. Abschließender GitLab-Lauf des konsolidierten Branches folgt.

Importer **152 bestanden**, einschließlich echter aria2-Transporte; MCP **35 bestanden** mit erforderlichem SDK; Heat **115 bestanden, 6 bedingte SQL-Skips** im gelockten Container. Dazu DB-Rollen 9, API-Konfiguration 4, Buildings 1 und Sunpot-Compose 3. LHD im gewöhnlichen Suite-Aufruf hat vier bedingte DB-Skips. Die DB-Fälle wurden im separaten echten DB-CI-Aufruf ausgeführt: **17 Mixed-Use-Fälle und 11 Heat/LHD/Jahres-Fälle**, ohne Skips (`db-domain-final.log`). Die Heat-Prüfungen decken Wh→kWh, U-Werte, Methodenwechsel einschließlich Nullnachfrage, Rollback mit erhaltenem Staging sowie normalen und Schaltjahrzeitraum ab.

Der DB-CI-Aufruf verwendet die offizielle Basis postgis/postgis:17-3.5, ohne Netzwerk/Hostport/persistentes Volume. Der oben beschriebene Vorher-Nachher-Nachweis der Mixed-Use-Fehler stammt zusätzlich aus der InfDB-DB-Basis mit PostgreSQL 17.11/PostGIS 3.6.4. GitLab-Anbindung unter dem vorhandenen Tag infdb-proxmox; keine Tests im GitHub-Spiegel ergänzt. Ein grüner Gesamt-GitLab-Lauf wird vor Veröffentlichung und dessen Ergebnis noch nicht behauptet.

## Fachliche Grenzen zur weiteren Abstimmung

Diese Punkte sind aus dem Code abgeleitet; die beiden bestätigten Fehler oben sind davon getrennt:

1. Die Zensus-2011-Quote wird als Untergrenze für aktuelle gemischte Nutzung verwendet. Bau-, Abriss- und Nutzungsänderungen seit 2011 können diese Annahme verletzen. Eine erfüllte Quote beweist noch keine richtige Gebäudeauswahl.
2. Exklusionssignale werden gegen mehrgeschossige lokale Residential-Gebäude validiert. Ohne ausreichend große Referenzpopulation ist die False-Positive-Rate nicht belastbar. Der Randfall braucht eine festgelegte fachliche Regel.
3. Explizite LOD2-Mixed-Funktionscodes werden in der bestehenden Klassifikationsfunktion teilweise als Residential geführt. Eine direkte Mixed-Klassifikation muss getrennt von Unknown-Promotion und Quotenrettung bewertet werden.
4. Der Flächensplit folgt Geschossannahmen und Clamp. RO-Heat verwendet weiterhin die Gebäude-Gesamtflächen mit einem Wohngebäudetyp. Eine nach Nutzungen getrennte Wärmebilanz ist dadurch nicht nachgewiesen; die fachliche Bedeutung der LHD-Nachfrage muss entsprechend klar sein.
5. Die neue Zuordnung erhält bekannte Quellbevölkerung je zuordenbarer Zelle. Ob sie diese Personen den richtigen Gebäuden zuordnet, muss unabhängig geprüft werden. Haushalte werden aus einer durchschnittlichen Haushaltsgröße geschätzt; daraus folgt kein exakt bekannter ganzzahliger Haushaltstotalwert je Zelle.
6. Die 17 DB-Regressionsfälle verwenden synthetische Geometrien. Ein Gemeinde-Durchlauf mit echten optionalen Evidenzquellen, RO-Heat und LHD bleibt zusätzlich nötig. `06_prepare_grid.sql` lässt Zellen ohne LoD2-Gebäude bereits aus; der neue temporäre Bilanzbericht erfasst nur die vorbereiteten Zellen. Ein vollständiger Gemeindereport muss auch diese vorher ausgeschlossenen Quellzellen mitzählen.

## Objektive Bewertung der fachlichen Güte

Mehr Mixed-Gebäude und höhere Bevölkerungsabdeckung sind Diagnosewerte, keine Genauigkeitsmaße. Ein Verfahren kann sämtliche Unknown-Gebäude zu Mixed machen und dadurch die Abdeckung verbessern, obwohl viele davon reine Wohngebäude, Büros oder Hallen sind.

| Kriterium | Messung | Geeignete Referenz |
| --- | --- | --- |
| Technische Flächenbilanz | Nichtnegative Anteile; Wohnfläche + Nichtwohnfläche = Bruttofläche innerhalb numerischer Toleranz | Eingangsgeometrie, Geschosszahl und konfigurierte Modellannahme |
| Bevölkerungsbilanz | Exakte Summe je zuordenbarer Zelle; unzugeordnete Bevölkerung und Zellen separat ausweisen | Derselbe Zensusstand und sämtliche Quellzellen der Gemeinde |
| Echte Mischnutzung | Precision = korrekt erkannte Mixed / alle als Mixed erkannten; Recall = erkannte echte Mixed / alle echten Mixed; vollständige Verwechslungsmatrix | Unabhängig geprüfte Gebäude mit getrennten Klassen Residential, Nonresidential und Mixed |
| Tatsächlicher Wohnanteil | Mittlerer absoluter Fehler in m² und im Anteil; zusätzlich gesamter Flächenbias | Kommunales Register beziehungsweise nachvollziehbare Wohn-/Gewerbeflächen |
| Räumliche Personenverteilung | Abweichung je Gebäude oder unabhängigem Teilgebiet; korrekte Gesamtsumme allein genügt nicht | Verfügbare, rechtmäßig nutzbare und vom Modell unabhängige Belegungsdaten |
| Nachgeschaltete Nachfrage | Fehler von Jahresbedarf und Spitzenlast; Wohn-/Gewerbeanteile separat prüfen | Unabhängige Messungen mit vergleichbaren Zeiträumen und Nutzungen |
| Robustheit | Fehler und Abdeckung je Gemeinde, Datenanbieter und Evidenzverfügbarkeit; Änderungen bei Schwellen-/Split-/Quotenvarianten | Vorab festgelegte Testgemeinden und unveränderte Eingangsdaten |

Precision und Recall sind [übliche Klassifikationsmetriken](https://scikit-learn.org/stable/modules/model_evaluation.html#precision-recall-and-f-measures). Für die konkrete Anwendung sollten beide Aufgaben getrennt bewertet werden: **hat ein Gebäude überhaupt Wohnraum?** und **hat es zugleich relevante nichtwohnliche Nutzung?** Die aktuelle Unknown-Promotion vermischt diese Aussagen.

Empfohlener Vergleich: kein Mixed-Use-Fix, !151, !154 und die heutige Korrektur auf denselben Datenständen. Referenzgebäude aus mehreren Gemeinden und Datenanbietern erfassen; Innenstädte, Wohngebiete, Gewerbegebiete, Einrichtungen und Unknown-Funktionscodes berücksichtigen. Kalibrierungs- und Prüfdaten nach Gemeinde trennen, damit dieselben lokalen Eigenheiten nicht zugleich zum Einstellen und Bewerten dienen. Ergebnisse pro Gemeinde sowie als Gesamtsumme mit Stichprobenumfang und Unsicherheit berichten. Eine gezielt ausgewogene Stichprobe muss für eine Aussage über den Gesamtbestand entsprechend ihrer Ziehung gewichtet werden.

Zielgrenzen für Precision, Recall, Flächenfehler und Nachfragefehler sind mit Beneharo/Kadir anhand der Anwendungen festzulegen. Eine beliebige Prozentvorgabe wäre kein objektiver Qualitätsstandard. Die heutigen synthetischen Tests beweisen die Korrektur konkreter Verarbeitungsfehler; sie liefern noch keine gemessene Precision oder Recall auf echten Gemeinden.

## Vorschläge für die nächste fachliche Iteration

1. Explizite gemischte Quellcodes vor indirekten Indizien auswerten und ihre Herkunft erhalten. Die [AdV-Codeliste](https://www.adv-online.de/AdV-Produkte/Liegenschaftskataster/Inhalte/240821_GDB_DLKM_712_AdV_public1819.pdf?imgUid=2b760099-5f50-9191-5dd8-f761533daed3&isDownload=true&uBasVariant=11111111-1111-1111-1111-111111111111) enthält unter anderem 1100, 1120/1123 und 1130/1131 für gemischt genutzte Gebäude mit Wohnen. Die aktuelle Initialisierungsfunktion führt diese als Residential. Die Auswahl dieser Quelle kann besser begründet werden als eine reine Hashauswahl; der genaue Flächenanteil bleibt dabei unbekannt. Eingeschossige oder horizontal gemischte Nutzung braucht eine eigene Splitregel.
2. Unknown als fehlende Information behandeln. Wohnraum-Eignung, echte Mixed-Klassifikation und geschätzten Flächensplit als getrennte Aussagen mit Herkunft/Unsicherheit führen. Fehlendes OSM ist kein positiver Nachweis gemischter Nutzung.
3. Die Zensus-2011-Zahl als historische Vergleichsgröße prüfen, nicht als bewiesene aktuelle Untergrenze darstellen. [Sonstige Gebäude mit Wohnraum](https://www.statistikportal.de/sites/default/files/2017-07/Zensus_2011_GWZ.pdf) sind überwiegend nichtwohnlich genutzte Gebäude mit Wohnungen; Wohnheime werden separat geführt. Hinzu kommen Zeitunterschiede und unterschiedliche Gebäudeabgrenzungen. Die verpflichtende Auffüllung aktueller Residential/Commercial-Gebäude braucht deshalb eine Sensitivitätsprüfung mit und ohne diese Quote.
4. Kleine oder fehlende Residential-Referenzbestände ausdrücklich als unsichere Validierung behandeln. Ein globales 1-%-Verhältnis beweist bei wenigen Referenzgebäuden keine zuverlässige Ausschlussregel; auch ein seltenes Flag kann im relevanten Teilgebiet systematisch falsch sein.
5. Die Splitannahme anhand unabhängiger Wohn-/Gewerbeflächen kalibrieren. Ein erzwungener Bereich von 20–80 % ist ein Modellparameter und kein gemessener Anteil. Keine automatische Anpassung anhand derselben Zensus-Quote, gegen die später die Güte behauptet wird.

Diese fachlichen Modelländerungen sind bisher Vorschläge, keine stillschweigend geänderten Produktionsdefaults. Heute implementiert und getestet wurden die belegten Konfigurations-, Migrations- und Verteilungsfehler.

## Neuburg und Street View als reproduzierbare Referenz

Simon berichtet vorhandene Neuburg-Daten und frühere manuelle Street-View-Stichproben. Der heutige Importer enthält `gebaeude_neuburg.py`; das Konfigurationstemplate benennt Schema `need_intern` und Layer `gebaeudedaten_neuburg`, mit Defaultstatus `not-active`. Das belegt die Integration, noch nicht den Inhalt, Aktualitätsstand oder geladenen Bestand der kommunalen Referenz. Import- und Notebookhistorie von Neuburg sind in Git vorhanden.

Eine [deutsche Vergleichsstudie für Ahrweiler](https://nhess.copernicus.org/articles/26/4785/2026/nhess-26-4785-2026.html#section2) verwendet 844 manuell bewertete Gebäude und kombiniert Luft-/Straßenbilder, weitere Informationen und Ortsbesichtigungen. Sie vergleicht mehrere Gebäudenutzungsmodelle mittels Precision, Recall und F1. Ihre Kategorien und ihr Zweck unterscheiden sich von InfDB; übertragbar ist das unabhängige Prüfdesign, nicht ein bestimmter Genauigkeitswert.

[Olofsson et al.](https://research.wur.nl/en/publications/good-practices-for-estimating-area-and-assessing-accuracy-of-land/) beschreiben für Kartenbewertungen ein probabilistisches Stichprobendesign, zeitlich/räumlich passende Referenzen, einheitliche Bewertungsregeln, zur Stichprobenziehung passende Auswertung und Unsicherheitsangaben. Für InfDB schlage ich daraus folgenden Ablauf vor:

1. **Referenz klären und verknüpfen:** Neuburg-Felder für tatsächliche Nutzung, Wohnungen und gegebenenfalls Flächen feststellen. LoD2 und kommunales Register auf dieselbe Gebäudeeinheit bringen; Gebäudeteile, mehrere Adressen, Umbauten und fehlende Gegenstücke separat erfassen. Eine unpassende Zuordnung darf nicht als Klassifikationsfehler gezählt werden.
2. **Zwei Aussagen bewerten:** Hat das Gebäude Wohnraum? Hat es zugleich eine andere Nutzung? Daraus Residential, Nonresidential oder Mixed ableiten. Kleine Nebennutzungen vorab definieren. Die Sicherheit der Referenz separat führen; unbekannt ist kein negativer Nachweis. Wohnflächenanteile nur gegen tatsächlich vorhandene Flächendaten bewerten, nicht aus einem Straßenbild als genaue Messung behandeln.
3. **Zufällige Auswahl aus definierten Gruppen:** Unknown-Promotion, ausgeschlossene Unknown, Quotenpromotion aus Residential/Commercial und unveränderte Gebäude einbeziehen; Stadtzentrum, Wohn-, Gewerbe- und institutionelle Bereiche berücksichtigen. Auch vermeintlich reine Gebäude kontrollieren, damit übersehene Mixed-Gebäude messbar werden. Seltene Gruppen können häufiger gezogen werden; ihre Ziehungswahrscheinlichkeit muss für Aussagen über den Gesamtbestand berücksichtigt werden.
4. **Einheitlich und unabhängig prüfen:** Bilddatum, genaue Gebäudezuordnung, erkennbare Wohn-/Nichtwohnmerkmale, Prüfer und Unsicherheit dokumentieren. Referenzbewertung möglichst ohne Anzeige der Modellentscheidung durchführen. Eine Teilmenge durch zwei Personen unabhängig bewerten; Abweichungen klären und die Übereinstimmung berichten. Alte, verdeckte oder nicht eindeutig interpretierbare Aufnahmen als unsicher behandeln.
5. **Varianten auf unveränderten Prüfdaten vergleichen:** Ausgangszustand, !151, !154 und heutige Fehlerkorrekturen mit denselben Geometrien/Zensusständen ausführen. Ausschlüsse und 2011-Quote zusätzlich einzeln abstellen, um ihren Beitrag zu messen. Berichten: Verwechslungsmatrix, Mixed-Precision/Recall, Wohnraum-Erkennung, nicht bewertbare Fälle, Flächenfehler und Bevölkerungsbilanzen. Neuburg-Erkenntnisse, die schon zur Entwicklung benutzt wurden, sind Kalibrierung; ein abschließender Nachweis braucht neue Prüffälle beziehungsweise eine weitere Gemeinde.
6. **Fachliche Schwellen aus Fehlerkosten wählen:** Falsche Wohnanteile in einer Halle und übersehene Wohnungen über einem Laden wirken unterschiedlich auf Strom/Wärme. Zielwerte mit Beneharo/Kadir vor der Variantenwahl festlegen. Stichprobenumfang anhand gewünschter Unsicherheit und erwarteter Mixed-Häufigkeit planen; eine pauschale Zahl geprüfter Gebäude garantiert keine belastbare Aussage.

Für eine bessere Klassifizierung ist außerdem eine [DLR-betreute Masterarbeit von 2025](https://elib.dlr.de/216726/) relevant: Sie hält Hinweise aus Kataster, OSM-Gebäuden und Landnutzung als mehrere Nutzungsanteile zusammen, statt jedes Gebäude in eine einzige Klasse zu zwingen. Das ist ein geeigneter Vergleichsansatz für InfDB; ihre Plausibilitätsprüfungen in Berlin beweisen noch keine Genauigkeit für Neuburg.

Bildbasierte Automatisierung sollte zunächst Prüfhinweise liefern. Eine [Studie zur Gebäudefunktion aus Straßenansichten](https://arxiv.org/abs/2202.07315) zeigt, dass die Qualität automatischer OSM-Referenzlabels die Ergebnisse stark begrenzen kann und menschlich validierte Labels die Bewertung verändern. Eine KI-Auswertung derselben Bilder ersetzt deshalb keine unabhängige Referenzprüfung.

### Nachricht an Beneharo und Kadir

Entwurf, noch nicht versendet:

> Ich habe Issue #164 und MRs !151/!154 geprüft. Ziel ist, bekannte Zensusbewohner auf reine Wohngebäude und Wohnanteile gemischter Gebäude umzuverteilen und die nichtwohnliche Fläche getrennt zu führen. Auf dem Proxmox-Runner sind fehlende Mixed-Spalten beim Upgrade, der unvollständige Ausschalter und die wirkungslose Indikatorliste reproduziert und korrigiert. Zusätzliche echte DB-Tests zeigen außerdem erfundene Bewohner/Haushalte bei null oder fehlender Zellbevölkerung sowie Division durch null bei der Haushaltsgröße. Die neue Verteilung erhält die bekannte Zellbevölkerung und weist nicht zuordenbare Zellen aus. 17 Mixed-Use-DB-Regressionsfälle bestehen. Für die fachliche Freigabe brauchen wir eine unabhängige Gebäude-/Flächenstichprobe: Precision/Recall für echte Mischnutzung, Flächenfehler und Nachfrageauswirkungen. Höhere Abdeckung allein reicht nicht. Bitte lasst uns insbesondere die 2011-Quote, Unknown als Mixed und die Splitannahmen anhand mehrerer Gemeinden bewerten.

## Entwicklung und Codequalität

Für Fehler zuerst einen gezielten Test schreiben, der mit dem Ausgangscode scheitert; dann denselben Test am Fix bestehen lassen. Für SQL sowohl Neuinstallation als auch Upgrade, Wiederholung und reale PostgreSQL-Ausführung prüfen. Fachliche Regeln mit Beispielen, Herkunft und tolerierten Abweichungen beschreiben, bevor Tests sie als richtig festschreiben. Kleine MRs und getrennte mechanische Formatierungsänderungen erleichtern die Prüfung. GitLab bleibt der Ausführungsort; echte Datenbankregressionen sind verpflichtend, Modellbenchmarks ergänzen sie. Mehr Tests sind hilfreich, wenn sie Fehler erkennen können und auf unabhängigen Erwartungen beruhen; reine Bestätigung der eigenen Implementierung erhöht die fachliche Sicherheit nicht.

Simon hat die minimale Sunpot-Reparatur ausdrücklich autorisiert: alte src.core-Imports ersetzt, öffentliche InfdbConfig-API verwendet und die benötigten Compose-Umgebungswerte weitergegeben. Zwölf gezielte Tests bestehen; die beiden neuen API-Regressionsfälle sind zusätzlich in den 387 Root-Tests enthalten. Die vollständige Docker-/Funktionsmigration bleibt Folgeaufgabe. Alle konsolidierten Mypy-Prüfungen bestehen; die Security-Abnahme ist noch offen.

## Einordnung von feature/silent-error-check

Auf Simons Hinweis den [Branch von Kadir](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/tree/feature/silent-error-check?ref_type=heads) gelesen: **2ccbed4c**, Prototyp vom 01.10.2026, neun neue/geänderte Dateien relativ zum gemeinsamen Ausgangsstand **662aab36**. Der aktuelle konsolidierte Stand enthält dieses Framework noch nicht.

Der Ansatz passt zum Problem: kleine schreibgeschützte, AGS-bezogene SQL-Checks nach dem Building-Lauf; Header mit Name, Severity, Threshold und Owner; Dokumentation aus denselben SQL-Dateien. Der vorhandene Check `floor_area_range` gehört Kadir und markiert NULL, nichtpositive Werte sowie Werte über 100000 m².

Drei Grenzen sind im aktuellen Code sichtbar:

1. `severity: error` verändert nur den Log-Level. `run_checks` liefert Ergebnisse zurück; der Building-Entrypoint wertet sie nicht als Exit-Fehler aus. Ein Logeintrag `FAIL` ergibt deshalb weiterhin einen erfolgreichen Prozessstatus.
2. SQL-/Formatierungsfehler werden geloggt und per `continue` übersprungen. Der gescheiterte Check fehlt dann sogar in der Ergebnisliste; der Abschluss kann `0 passed, 0 flagged` melden. Das ist für einen Diagnoseprototyp beschrieben, taugt aber noch nicht als CI-Nachweis korrekter Daten.
3. Der Flächenbereichscheck prüft weder den Mixed-Use-Status noch die Wohn-/Gewerbeanteile. Die beiden bestätigten Fehler dieser Sitzung können durch ihn allein nicht ausgeschlossen werden.

Für die Fortsetzung sollten die vorhandenen DB-Regressionsfälle in zusätzliche Qualitätschecks übersetzt werden: benötigte Schemafelder nach einem Upgrade, gültige und vollständige Wohn-/Gewerbesplits, Summenabgleich mit der berechneten Bruttogeschossfläche und Bilanz der Bewohner/Haushalte je Zensuszelle. Die fachlichen Toleranzen und die Severity gehören in Kadir/Beneharos Checkdefinitionen. Ein Fehlerstatus für `severity: error` sowie ein expliziter Ergebnisstatus für nicht ausführbare Checks müssen dabei getrennt von rein informativen Warnungen definiert werden.

Der Prototyp wird **nicht pauschal gemergt**: seine ältere Basis enthält unter anderem die damalige Entfernung von `external: true` beim Importvolume. Die heutigen Shared-Volume-Fixes müssen erhalten bleiben. Bisher ist der Branch gelesen und in diesen Report einbezogen; sein Framework wurde noch nicht in den heutigen Code übernommen.

## Orte und Nachvollziehbarkeit

Änderungen und Ausführung: `/home/infdb-admin/infdb-ci-debug-2026-10-13` auf `infdb-gitlab-runner`. `rebase` dient der Diagnose; `publish/rebase` enthält die Originalhistorie und den konkreten Veröffentlichungsstand. Die Stack-Stufen liegen unter `publish/stack-a` bis `stack-d`, der Remix unter `publish/stack`. Logs und nummerierte Schrittdateien liegen daneben. Der Mac enthält Journal, Report und Bare-Git-Transport; dort wurden keine InfDB-Tests ausgeführt.

Kein Versand an Beneharo/Kadir, kein Merge in develop und keine Änderung vorhandener Datenbanken. Vorwärtsmerges verbinden nur die autorisierten Stack-Stufen. Der Bericht wird mit den GitLab-Abnahmeergebnissen ergänzt.

## Security-Abnahme vor Veröffentlichung

Der konsolidierte Branch prüft weiterhin ab LOW. Der aktuelle vollständige Scan enthält 325 Befunde (305 LOW, 20 MEDIUM), darunter 202 B101-Meldungen über Assertions in Tests; keine Scan-Analysefehler. Die konkreten Stellen stehen in SECURITY-REVIEW.md. Bandit dokumentiert dafür eine auf Testdateien beschränkte `assert_used.skips`-Konfiguration: https://bandit.readthedocs.io/en/latest/plugins/b101_assert_used.html.

Konkreter Vorschlag zur Freigabe: ausschließlich B101 für Pfade unter `tests` ausnehmen; alle anderen Regeln prüfen dieselben Testdateien weiter. Einzelne, geprüfte Meldungen über synthetische Testpasswörter, feste lokale CLI-Kommandos und das Ausführen eingecheckter AST-Testteile erhalten jeweils eine regelgenaue Begründung. Neun LOW-Produktionsmeldungen zu festen argv werden separat begründet. Ein Negativtest muss weiterhin Produktions-Assertions und unsicheres `exec(input())` in einer Testdatei erkennen.

Risiko: Eine unzutreffende Ausnahme könnte einen echten Security-Befund verdecken. Die automatische Freigabe hat die Umsetzung deshalb vor Ausführung abgelehnt; derzeit ist sie nicht angewandt. Vollständiges LOW-Grün ist bis zur expliziten Zustimmung beziehungsweise einer Korrektur ohne Ausnahmen offen.

Die fünf Stack-Stufen behalten ihr bisheriges Medium-Bandit-Profil mit der bestehenden B608-Ausnahme. Dort bestehen die Jobs mit null Medium-/High-Befunden; verbleibende LOW-Befunde sind damit ausdrücklich nicht als behoben behauptet. Der konsolidierte Branch hat den strengeren LOW-Schwellwert.

## GitLab-Abnahme und Ablage

| MR/Branch | Commit | Abnahme zum Dokumentationszeitpunkt |
| --- | --- | --- |
| !157 | be3f6c1c | [#941579](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941579), vollständig Passed |
| !158 | f3e6ceee | [#941580](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941580), vollständig Passed |
| !159 | 67d0aa4d | [#941582](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941582), vollständig Passed |
| !160 | 7541fe32 | finaler Shared-Cache-Supportumfang committed; neue Pipeline prüfen |
| !161 | a1c69a24 | finaler [Lauf #941680](https://git-ce.rwth-aachen.de/need/NEED-infdb/-/pipelines/941680), manueller Leserjob #3768118 gestartet |
| konsolidierter Codex-Branch | Ausgang a4b0b6eb | zusätzliche Mixed-/Projektfixes; Abschlusscommit und GitLab-Abnahme folgen; Security-Befunde offen |

Die Mixed-Korrekturen liegen im konsolidierten Codex-Branch, nicht im fünfteiligen Stack. Der Stack enthält die CI-/Importer-/Shared-Volume-Fixes. TEAM-HANDOVER.md beschreibt die konkrete Teamkommunikation und die zusätzliche Integration des konsolidierten Branches nach dem Stack.

Die ersten beiden kalten Parallelversuche scheiterten am vollen Runner-Speicher. Nach gezielter CI-Bereinigung und geteiltem Paketcache belegen die Logs des dritten Laufs echte BKG-/PLZ-/ZIP-Dateirennen. Vier Mehrprozess-Regressionen scheiterten vorher und bestehen am Fix. Der vollständige konsolidierte Root-Lauf besteht 387 Tests; die 28 echten SQL-Regressionen wurden vorher separat ausgeführt. Die letzten Utility-Verträge bestehen mit 30 gezielten Importer-Tests. Frühere vollständige Suites und aktuelle fokussierte Nachprüfungen stehen im Journal.

**Vereinbarter Supportumfang:** Eine Instanz lädt und bereitet die gemeinsamen Daten vollständig vor. Anschließend dürfen zwei Instanzen dieselben Dateien gleichzeitig in eigene Datenbanken/Ports importieren. Parallele Downloads oder Cache-Aktualisierungen mehrerer Instanzen werden nicht unterstützt. Der finale manuelle Test prüft zusätzlich unveränderte SHA-256-Dateimanifeste. Equal row counts allein beweisen keine Gleichheit aller Attribute/Geometrien.

## Tatsächliches Abschlussresultat

Produktcode 4f514717 ist auf GitLab veröffentlicht. Der konsolidierte Lauf #941686 ist abgeschlossen: 728 gemeldete Testfälle, 0 failures, 0 errors; alle automatischen Jobs außer Security bestanden. Gesamtstatus Warning. D #941679 besteht die automatischen Jobs. E #941680 hat zusätzlich den fehlgeschlagenen manuellen Leserjob #3768118: Cache-Vorbereitung exit 0, anschließend A/B exit 1 wegen PostgreSQL/LoD2 „No space left on device“. Der abschließende Vergleich wurde nicht erreicht; die vollständige Leser-Abnahme bleibt offen. Keine weiteren Umbauten wurden begonnen. Alle Einzelheiten und die offenen Folgepunkte stehen in FINAL-REPORT.md.
