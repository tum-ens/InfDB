# Team-Übergabe nach dem Merge nach develop

Stand: 13.10.2026, Abschluss. Produktcode 4f514717 ist veröffentlicht. Finale Pipeline #941686: Test-/DB-/Ruff-/Hook-/Typ-/Docs-Jobs bestanden; Security Warning. Der vollständige LoD2-Leser-Test #3768118 scheitert an Runner-Speicherplatz und bleibt offen. Diese Notiz beschreibt die vorbereiteten Änderungen. Ein Merge nach develop und ein Versand an das Team wurden nicht ausgeführt. Die endgültigen CI-Ergebnisse stehen in GitLab; bekannte offene Befunde sind im Security-Review dokumentiert.

## Wo liegen welche Änderungen?

| Bereich | GitLab-Ziel | Inhalt |
| --- | --- | --- |
| Stack A, !157 | ci/uv-lock-proxmox-runner | Proxmox-CI, konsistente Locks, gemeinsame Lint-/Typ-/Hook-Reparaturen |
| Stack B, !158 | fix/plz-arcgis-layer-4 | PLZ-Layer 4, Prüfung vollständiger FeatureCollections und kompatible Verbraucherspalten |
| Stack C, !159 | fix/import-robustness | Import-Robustheit und Fehlerweitergabe |
| Stack D, !160 | fix/shared-import-volume | Gemeinsames externes Datenvolume, CI-Ressourcenbereinigung, geschützte BKG-/PLZ-/ZIP-Zugriffe und Shared-Cache-Test |
| Stack E, !161 | style/ruff-green | Ruff-Remix mit vorwärts übernommenen Stack-Fixes; Ruff bleibt verpflichtend |
| Zusätzliche konsolidierte Änderungen | codex/rebase-consolidated-fixes-2026-10-12 | Mixed-Use-/Bevölkerungs-Korrekturen, breitere echte Tests und Typprüfungen, Provider-/Metadata-/Sunpot-Reparaturen |

**Die Mixed-Use-Korrekturen sind nicht in !157–!161 enthalten.** Sie müssen über den konsolidierten Branch zusätzlich geprüft und integriert werden. Die Stack-MRs in der Reihenfolge A → B → C → D → E integrieren, ihre jeweilige Zielbranch prüfen und die individuellen Commits erhalten. Anschließend den konsolidierten Branch gegen den dann aktuellen develop-Stand vergleichen; Überschneidungen mit dem Stack sind beim Review zu berücksichtigen. Keine ungeprüfte automatische Übernahme des gesamten Unterschieds.

## Was sich für den Betrieb ändert

- GitLab ist die Testplattform; die Jobs verwenden den neuen Proxmox-Runner mit Tag infdb-proxmox. GitHub bleibt Spiegel.
- Paketdefinition und uv.lock müssen gemeinsam geändert werden. Der Pflichtjob import-lock erkennt Abweichungen. python-dotenv ist auf eine gepatchte Version angehoben.
- Zwei InfDB-Installationen dürfen fertig heruntergeladene und vorbereitete Daten aus demselben Volume in ihre eigenen Datenbanken importieren. Sie benötigen eigene Compose-Projektnamen und eigene Datenbankports, aber denselben IMPORT_DATA_VOLUME-Namen.
- **Gleichzeitige Downloads oder Cache-Aktualisierungen durch mehrere Instanzen unterstützen wir nicht.** Eine Instanz befüllt den Cache vollständig; erst danach beginnen die parallelen Leser. Vor einer Aktualisierung der gemeinsamen Daten die Leser beenden.
- external: true regelt Eigentümerschaft und Lebensdauer des Docker-Volumes. Es ersetzt keine Schreibsynchronisation. Das Entfernen einer Installation muss die gemeinsamen Daten erhalten.
- Der manuelle Job parallel-import befüllt ein eigenes Testvolume einmal, erstellt die Vorbereitungsdatenbank neu und startet zwei Importe gleichzeitig. Beide müssen erfolgreich sein; Tabellen müssen befüllt sein und gleiche Zeilenzahlen haben. Zusätzlich müssen die SHA-256-Prüfsummen der gemeinsamen Dateien unverändert bleiben. Gleiche Zeilenzahlen beweisen keine vollständige Gleichheit der Attribute und Geometrien.
- shared-import-volume prüft separat den Datenerhalt beim Entfernen einer Installation. CI-Cleanup entfernt ausschließlich die eigenen, exakt gelabelten Testressourcen. Produktionsvolumes wurden in dieser Sitzung nicht verändert.

## Was wir an Mixed Use geändert haben

1. **Bestehende Datenbanken erhalten die neuen Mixed-Spalten.** Vorher wurden vier Spalten nur beim Erstellen einer neuen Tabelle angelegt. Wiederholbare ALTER-Schritte funktionieren jetzt auch für das vorhandene Schema und löschen keine vorhandenen Daten.
2. **Der Ausschalter wirkt auch in der Zensus-Quotenstufe.** not-active wird berücksichtigt; die Stufe kann nicht mehr trotz deaktivierter Mixed-Verarbeitung Gebäude umklassifizieren.
3. **Die konfigurierte Auswahl nichtwohnlicher Indikatoren wirkt tatsächlich.** Entrypoint und SQL verwenden die validierte Auswahl. Eine leere Liste deaktiviert diese Ausschlüsse. Unbekannte Indikatoren und ungültige bzw. nichtendliche Zahlen werden vor der SQL-Ausführung abgelehnt.
4. **Die Bewohnerverteilung erhält bekannte Zellbevölkerungen exakt.** Größte-Reste-Verteilung ersetzt die künstliche Mindestbelegung. Eine Zelle mit 0, 1 oder 2 Personen kann dadurch keine zusätzlichen Bewohner erzeugen. Gleichstände werden deterministisch aufgelöst; ungeeignete Flächengewichte werden nicht verwendet.
5. **Fehlende Werte bleiben erkennbar.** Fehlende Bevölkerung wird nicht durch eine erfundene Mindestbelegung oder Nachbarbevölkerung ersetzt. Null Personen ergeben null Personen und null Haushalte. Fehlende oder nichtpositive Haushaltsgrößen verursachen keine Division durch null.
6. **Eine Zellbilanz macht ungelöste Fälle sichtbar.** Die temporäre Bilanz unterscheidet balanced, missing_population, no_eligible_residential_area und mismatch. Echte Summenabweichungen brechen die SQL-Verarbeitung ab. Fehlende Bevölkerung bzw. fehlende geeignete Wohnfläche werden ausgewiesen. Die Bilanz umfasst die vorbereiteten Zellen; eine vollständige Gemeindebilanz einschließlich vorher ausgeschlossener Quellzellen bleibt eine Folgeaufgabe.
7. **Quellen- und Entrypoint-Verträge sind korrigiert.** Optionale TABULA-Rohquellen werden über die richtigen Session-Views aufgelöst; Provider-/Schema-Verträge sind präzisiert und der Logger wird auch bei Fehlern geschlossen.

Das kann die Gebäudeausgaben und aggregierten Bewohner-/Haushaltszahlen nach einer Neuberechnung ändern. Alte fehlerhafte Mindestbelegungen dürfen nicht als Sollwerte für Regressionen dienen. Das Hinzufügen von Spalten allein berechnet bestehende Gebäudeausgaben nicht automatisch neu. Für den ersten Lauf nach dem Merge eine ausgewählte Gemeinde neu berechnen und Zellbilanzen sowie Ergebnisunterschiede kontrollieren.

**Nicht geändert oder fachlich bewiesen:** Die historische Mixed-Quote, Unknown-Promotion, Splitgrenzen und Klassifikationsannahmen wurden nicht als fachlich optimierte Produktionsdefaults ausgegeben. Grüne technische Tests messen keine Precision/Recall echter Mischnutzung. Direkte LoD2-Mixed-Codes, aktuelle Referenzdaten und Wohnflächenanteile müssen fachlich geprüft werden. Kadirs feature/silent-error-check wurde untersucht; das ältere Framework wurde nicht pauschal gemergt.

## Was Beneharo und Kadir wissen müssen

> Wir haben bei Mixed Use mehrere technische Fehler nachgewiesen und repariert: das Upgrade bestehender Tabellen, den Ausschalter der Quotenstufe, die konfigurierte Indikatorauswahl sowie die Bewohner-/Haushaltsverteilung. Die Verteilung erhält bekannte Zellbevölkerungen jetzt exakt; fehlende Daten bleiben als solche sichtbar. Eine SQL-Bilanz stoppt echte Summenabweichungen. Diese Änderungen liegen im konsolidierten Codex-Branch zusätzlich zum fünfteiligen CI-/Importer-Stack.
>
> Die Tests bestätigen diese technischen Eigenschaften, aber noch nicht die fachliche Treffergenauigkeit der Mixed-Klassifikation. Für Neuburg benötigen wir die vorhandenen Gebäudedaten und die früheren Street-View-Stichproben als nachvollziehbare Referenz. Bitte klären wir die Referenzfelder, die Definition echter Mischnutzung und die Qualität bzw. Aktualität der Labels. Danach bewerten wir unabhängige Testdaten mit Precision/Recall, Fehlern der Wohnflächenanteile und Auswirkungen auf Bewohner-/Wärmebedarfszuordnung.
>
> Als Betriebsmodus für die gemeinsame Datenablage vereinbaren wir zwei parallele Importe bereits vollständiger Dateien in getrennte Datenbanken. Die vollständige LoD2-Ende-zu-Ende-Abnahme bleibt wegen Runner-Speichermangel offen; sie ist noch nicht als erfolgreich nachgewiesen. Gleichzeitige Downloads bzw. Cache-Aktualisierungen durch mehrere Instanzen sind nicht Teil des Supportumfangs. Eine Instanz lädt zuerst vollständig; anschließend starten die Leser.

## Prüfung und nächste Schritte für das Team

- Den finalen GitLab-Lauf und die tatsächlichen Jobstatus lesen. Ein Gesamtstatus Passed mit nicht gestarteten manuellen Jobs ersetzt deren Abnahme nicht; Warning ist kein vollständiges Grün.
- Die dokumentierten Bandit-Befunde separat entscheiden. Der konsolidierte Scan bleibt auf LOW eingestellt; vorgeschlagene Ausnahmen sind nicht angewandt. Die Reviewliste enthält die konkreten Stellen und Begründungen.
- Nach Integration eine Gemeinde neu berechnen und die Summenerhaltung, ungelöste Zellen und Änderungen der Bewohner-/Haushaltsausgaben prüfen.
- Neuburg-Referenzen und Stichproben lokalisieren; Kalibrierungsdaten von unabhängigen Bewertungsdaten trennen. Stichproben auch Residential, NonResidential und Unknown umfassen lassen, damit falsch negative Mixed-Fälle sichtbar werden.
- Künftige Änderungen mit kleinen Fehler-Reproduktionen und fachlichen Invarianten absichern. Externe Quellen mit realistischen Vertrags-/Integrationstests prüfen. Fachliche Güte durch unabhängige Daten bewerten; mehr Testzeilen allein sind kein Qualitätsmaß.

Details und Literatur: MIXED-BUILDING-REPORT.md. Alle Arbeitsorte und Ursachen: SESSION-JOURNAL.md. Gesamte Reparaturliste: CHANGE-OVERVIEW.md. Security-Entscheidung: SECURITY-REVIEW.md.
