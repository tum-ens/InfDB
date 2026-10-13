# Einstieg für morgen, 14.10.2026

## Sicherer Ausgangspunkt

- Eigenständiger Branch: codex/mixed-use-fixes-2026-10-13.
- Mixed-Codecommit: 63f88fc28598c5fa96437eac6ea2a63a57cc7b8d.
- Direkter Parent: develop 48e23020ef7b94628b36551f70e08cd870ca7c05,
  unmittelbar vor dem Commit nochmals live auf GitLab bestätigt.
- Neun Dateien im Featurecommit: fünf Produktdateien, drei Testdateien
  einschließlich DB-Testwrapper und eine Beschreibung für den morgigen MR.
- Es wurde heute kein Mixed-MR erstellt und nichts nach develop gemergt.
- Der konsolidierte Branch bleibt als historischer Referenzstand erhalten.
  Für Mixed Use ist jetzt der separate Branch der vorgesehene Review-Pfad.

## Morgen zuerst

1. Aktuelles GitLab develop und die Stack-MRs !157–!161 prüfen.
   Die CI-/Importer-Fixes liegen im Stack, nicht im Mixed-Branch.
2. Wenn develop inzwischen weitergelaufen ist, den Mixed-Branch vor dem MR
   darauf aktualisieren und Konflikte gezielt prüfen. Die heutige Basis ist
   korrekt; die morgige Basis muss neu festgestellt werden.
3. Den Proxmox-CI-Stand aus dem Stack berücksichtigen: unverändertes develop
   enthält noch infdb-feature/docker/python als Default-Tags.
   Der heutige Vorbereitungs-Push nutzt ci.skip. Das ist kein grüner CI-Lauf.
4. Fokussierte Mixed-Tests nach einem Rebase erneut laufen lassen und den MR
   gegen aktuelles develop erstellen. MR-Text steht in MIXED-USE-BRANCH.md.
   Den GitLab-Lauf für den MR ausdrücklich auf Proxmox prüfen.
5. Dem Team kurz die Änderung der Bewohner-/Haushaltswerte erklären und eine
   Gemeinde nach dem Merge neu berechnen. Eine Schemaerweiterung allein
   berechnet die vorhandenen Ausgaben nicht automatisch neu.

## Was tatsächlich geändert und geprüft wurde

- Bestehende Gebäudetabellen bekommen die vier Mixed-Spalten wiederholbar,
  ohne Verlust vorhandener Daten.
- Der Ausschalter gilt auch für die historische Quotenstufe.
- Konfigurierte Indikatorlisten erreichen die SQL-Verarbeitung; unbekannte
  Namen und ungültige/nichtendliche Parameter scheitern vor Datenbankarbeit.
- Größte-Reste-Verteilung erhält bekannte Zellbevölkerungen exakt.
  Null bleibt null und fehlende Bevölkerung bleibt unbekannt.
- Null Personen ergeben null Haushalte; fehlende/nichtpositive Haushaltsgrößen
  ergeben eine unbekannte Schätzung statt Division durch null.
- Die Zellbilanz weist unzuordenbare Fälle aus und stoppt echte Summenfehler.
- Der Entrypoint bleibt mit der vorhandenen develop-API kompatibel.

Auf Proxmox bestehen 29 Tests: 17 echte PostGIS-Regressionen und
12 Konfigurations-/Entrypoint-Fälle. Dieselben SQL-Fälle ergeben gegen die
ursprüngliche develop-SQL 12 Fehler und 5 Erfolge. Ruff, Formatierung,
fokussierte Hooks und Mypy für den Entrypoint bestanden.

Testaufruf nach Aktivierung der Python-3.12-Testumgebung:

    bash tools/infdb-basedata-buildings/tests/run_mixed_use_tests.sh -q

Arbeitscheckout auf Proxmox:

    /home/infdb-admin/infdb-ci-debug-2026-10-13/publish/mixed-use

Nachweise im übergeordneten Sitzungsordner:
mixed-use-develop-baseline-final.log, mixed-use-isolated-final.log,
mixed-use-types.log und mixed-use-scoped-hooks.log. Der letzte Hooklauf hat
vorhandene Whitespace-Stellen im geänderten Initialisierungs-SQL korrigiert;
der wiederholte Hooklauf vor dem Commit bestand.

## Was nicht in diesen MR gehört

Die allgemeine Provider-/Source-View-Integration, Ausgabepräzision, Metadata,
Sunpot, Heat, Dependency-Updates, Shared-Volume-/Importer-Ressourcenfixes und
der allgemeine CI-Umbau gehören zum bisherigen Stack bzw. Referenzstand.
Diese Änderungen sind nicht Teil des kleinen Mixed-Branches.

Die historische Quote, Unknown-Promotion und die fachlichen Flächenaufteilungen
wurden nicht als empirisch genauer kalibriert. Die technische Zellbilanz ist
noch keine vollständige Gemeindebilanz einschließlich vorgelagert
ausgeschlossener Zellen.

## Offene Punkte aus der übrigen Sitzung

- Der finale konsolidierte Lauf #941686 meldet 728 Testfälle,
  0 failures und 0 errors. Test-/DB-/Ruff-/Hook-/Typ-/Docs-Jobs bestanden;
  Gesamtstatus Warning wegen Security.
- Der strenge Security-Scan enthält 325 dokumentierte Befunde,
  darunter 202 Testassertionen. Vorgeschlagene zusätzliche Ausnahmen
  wurden nicht freigegeben und nicht angewandt. Das morgen separat
  beurteilen; nicht durch diesen Mixed-MR umgehen.
- Zwei parallele vollständige LoD2-Importe scheiterten im Leserjob #3768118
  an PostgreSQL No space left on device. Die einmalige Cache-Befüllung
  bestand, der abschließende Vergleich wurde nicht erreicht.
  Kapazität und erneute vollständige Leser-Abnahme sind Infrastrukturarbeit.
- Betriebsvereinbarung: eine Instanz lädt zuerst vollständig; anschließend
  parallele Leser. Parallele Downloads/Cache-Updates mehrerer Instanzen
  werden nicht unterstützt. Eine erfolgreiche vollständige LoD2-Leser-Abnahme
  ist damit noch nicht behauptet.
- Für die fachliche Mixed-Güte Neuburg-Referenzdaten und frühere Street-View-
  Stichproben lokalisieren. Unabhängige Bewertungsdaten benötigen klare Labels,
  Precision/Recall, Flächenanteilsfehler und Auswirkungen auf Bevölkerungs-/
  Wärmebedarfszuordnung. Das ist eine eigene Folgeaufgabe.

## Nachrichtentext für Beneharo/Kadir

Wir haben technische Mixed-Use-Fehler in einen eigenen Branch auf aktuellem
develop isoliert. Korrigiert sind das Schema-Upgrade, der Ausschalter der
Quotenstufe, die konfigurierte Indikatorauswahl und die Bewohner-/Haushalts-
verteilung. Bekannte Zellbevölkerungen werden exakt erhalten; fehlende Daten
bleiben sichtbar. Eine SQL-Bilanz stoppt echte Summenabweichungen.
29 fokussierte Tests bestehen auf Proxmox. Die allgemeinen CI-/Importer-Fixes
bleiben im Stack. Die Klassifikationsannahmen wurden nicht empirisch neu
kalibriert; für Neuburg brauchen wir weiterhin eine unabhängige Referenz.

Dieser Text ist vorbereitet; es wurde keine Nachricht versandt.
