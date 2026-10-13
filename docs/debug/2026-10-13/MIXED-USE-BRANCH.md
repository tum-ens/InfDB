# Separater Mixed-Use-Branch für den MR am 14.10.2026

Branch: codex/mixed-use-fixes-2026-10-13
Basis: aktuelles GitLab develop, 48e23020ef7b94628b36551f70e08cd870ca7c05.
Arbeitsort: /home/infdb-admin/infdb-ci-debug-2026-10-13/publish/mixed-use auf Proxmox.
Referenz der bisherigen Gesamtsitzung: konsolidierter Produktcode 4f514717,
Abschlussdokumentation 24eec6cf. Die Referenzhistorie bleibt erhalten; der neue
Branch ist der eigenständige Review-Pfad für die Mixed-Use-Korrekturen.

## Enthaltener Umfang

- Mixed-Spalten auch in bestehenden Gebäudetabellen unter dem vorhandenen
  Initialisierungslock ergänzen, ohne vorhandene Daten zu löschen.
- not-active auch in der historischen Zensus-Quotenstufe respektieren.
- Die konfigurierte Liste nichtwohnlicher Indikatoren tatsächlich verwenden.
  Unbekannte Namen, ungültige Anteile/Entfernungen und nichtendliche Werte vor
  Datenbankarbeit ablehnen; eine leere Liste deaktiviert diese Ausschlüsse.
- Bewohner nach Wohnvolumen mittels größter Reste verteilen, sodass bekannte
  Zellbevölkerungen exakt erhalten bleiben. Null bleibt null, unbekannt bleibt
  unbekannt; keine künstliche Mindestbelegung oder geliehene Nachbarbevölkerung.
- Haushalte bei null Personen auf null setzen; fehlende/nichtpositive
  Haushaltsgrößen ergeben eine unbekannte Schätzung statt Division durch null.
- Eine temporäre Zellbilanz ausweisen; echte Summenabweichungen stoppen den Lauf.
  Die Bilanz umfasst vorbereitete Zellen, keine vollständige Gemeindebilanz.
- Den vorhandenen develop-Entrypoint weiterverwenden; bei Konfigurationsfehlern
  schließt er den Logger und führt keine Datenbankarbeit aus.

Die allgemeinen Provider-/Source-View-APIs, Ausgabepräzisions-, Importer-, Heat-,
Sunpot-, Dependency-, Shared-Volume- und CI-Umbauten sind nicht übernommen.
Die optionalen Quellen werden wie in develop anhand tatsächlich vorhandener
Tabellen geprüft. Klassifikationsquoten, Unknown-Promotion und die fachlichen
Splitannahmen werden nicht neu kalibriert. Technisch grüne Tests belegen keine
empirische Treffergenauigkeit der Mixed-Klassifikation.

## Prüfung auf Proxmox

Die 17 echten SQL-Regressionen ergeben gegen die originale develop-SQL:
12 fehlgeschlagen, 5 bestanden. Gegen den isolierten Fixstand bestehen alle
17 SQL-Fälle und 12 Konfigurations-/Entrypoint-Fälle: insgesamt 29 bestanden.

Die SQL-Fixtures sind an develop angepasst: nicht verfügbare Evidenz wird durch
fehlende Tabellen dargestellt, ohne die zusätzlichen konsolidierten
Source-View-Verfügbarkeitsparameter vorauszusetzen. Frühere Fixtures aus dem
konsolidierten Stand wurden deshalb vor der maßgeblichen Baseline-Prüfung
entsprechend isoliert.

Ruff und Formatierung der geänderten Python-Dateien bestanden. Mypy prüft den
Entrypoint gegen das aktuelle develop-Paket: keine Befunde. Die fokussierten
Pre-commit-Hooks der geänderten Dateien bestehen ebenfalls. Der Testwrapper nutzt
einen eigenen kurzlebigen PostGIS-Container ohne Netzwerk/Hostport und mit
tmpfs-Daten. Es wurden keine produktiven Datenbanken verwendet.

Nach Aktivierung einer Python-3.12-Testumgebung mit den Root-Testabhängigkeiten:

    bash tools/infdb-basedata-buildings/tests/run_mixed_use_tests.sh -q

Die zusätzliche Variable INFDB_MIXED_SQL_BASELINE liest SQL aus HEAD. Für die
Vorher-Prüfung stand HEAD noch auf develop; nach dem Fixcommit ist HEAD der
Fixstand. Die protokollierten Baseline-Logs bleiben im Sitzungsordner erhalten.

## CI und MR-Vorbereitung morgen

Die CI-Datei ist unverändert aus aktuellem develop übernommen. Ihre Default-Tags
infdb-feature/docker/python wählen Proxmox noch nicht explizit über infdb-proxmox aus;
die Umstellung liegt in !157 des CI-Stacks. Der Vorbereitungsbranch wird deshalb
mit der GitLab-Pushoption ci.skip veröffentlicht, damit kein nicht autorisierter
Alt-Runner-Lauf startet. Das ist kein Passed-Status. Die oben genannten Prüfungen
wurden tatsächlich auf Proxmox ausgeführt.

Sobald der CI-Stack in develop integriert ist, diesen Branch auf den dann aktuellen
develop-Stand setzen, die fokussierten Regressionen erneut ausführen und für den
MR die vollständige GitLab-Prüfung auf Proxmox laufen lassen. Heute wurde kein
MR erstellt und nichts nach develop gemergt.

Den alten konsolidierten Branch als Referenz behandeln. Weitere daraus geplante
Änderungen separat gegen das dann aktuelle develop prüfen, damit diese
Mixed-Änderungen nicht doppelt in parallelen MRs integriert werden.

## Vorbereiteter MR-Text

Titel: fix: preserve census population and validate mixed-use processing

Problem: Auf bestehendem Schema fehlen Mixed-Spalten; die deaktivierte
Quotenstufe kann dennoch umklassifizieren; konfigurierte Ausschlüsse werden
ignoriert. Mindestbelegung/Einzelrundung kann Bewohner erzeugen, und eine
Haushaltsgröße von null bricht die SQL-Verarbeitung ab.

Änderung: Wiederholbares Schema-Upgrade, wirksamer Status-/Indikatorvertrag und
validierte Parameter vor SQL. Größte-Reste-Verteilung erhält bekannte
Zellbevölkerungen exakt; fehlende Daten werden nicht geschätzt. Eine Zellbilanz
stoppt echte Summenfehler und weist nicht zuordenbare Fälle aus.

Validierung: 29 gezielte Tests auf dem Proxmox-Runner bestanden, darunter
17 echte PostgreSQL/PostGIS-Regressionen. Gegen ursprüngliches develop schlagen
12 dieser SQL-Fälle fehl. Geändertes Python besteht Ruff/Formatierung; der
Entrypoint besteht Mypy.

Grenzen: Keine empirische Neuburg-Kalibrierung, keine Änderung der historischen
Klassifikationsdefaults, keine vollständige Bilanz vorgelagert ausgeschlossener
Gemeindezellen. Geänderte Bewohner-/Haushaltswerte entstehen bei Neuberechnung;
das Spaltenupgrade allein berechnet vorhandene Ergebnisse nicht neu.
