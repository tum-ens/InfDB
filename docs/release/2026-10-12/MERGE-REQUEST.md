# Vorschlag für den Merge Request

## Titel

Konsolidierte Import-, Daten-, FDW-, Modell- und Betriebsfixes mit vollständiger Übergabe

## Beschreibung

Der bisherige Fixstand war auf viele lokale Branches verteilt. Dieser Branch bündelt die vorhandene Robustheits-/Volume-Integration und 35 ausgewählte Quellspitzen als einen bereinigten Liefercommit, damit genau ein Reviewbranch nach RWTH übertragen und gemeinsam geprüft werden kann.

Enthalten sind robuste Importstarts/Fehlerstatus und Checkpoint-Modi, sichere per-resource Downloads, stabile Census-Publikation, neue optionale Datenquellen, pyinfdb und lokale/FDW-Quellenauflösung, Adressnormalisierung, korrigierte TABULA-Einheiten/volle Kalenderjahre/Jahres-LHD sowie optionale Wärme-/Fenster-/ISO-Modelle und Dienste-/CI-/Deploymentfixes. Die Zusammenführung schließt insbesondere optionale404 gegen Vollständigkeitsprüfung, private Census-Tabellen gegen materialisierte Views, FDW gegen Preflight und zentrale TABULA-Kataloge gegen Rohquellen-Fallback.

Ausführlicher Umfang: [CHANGELOG.md](../../../CHANGELOG.md). [Quellspitzen](SOURCES.md), [Migration](MIGRATION.md), [Fach-/Betriebsinput](HUMAN-INPUT.md), [Testbelege und technische Restarbeiten](VALIDATION.md).

**Reviewstand, noch nicht merge-/releasefreigegeben.** Die gezielten Prüfungen bestanden mit 116/85/33/19 Tests in getrennten Gruppen. Die breiten Root-/RO-Heat-Läufe bleiben rot, der Import-Gesamtlauf scheitert bei der Collection. Die QA-Umgebung entspricht nicht vollständig den Projekt-Locks; lokale Ports und RWTH-DNS waren beim ursprünglichen QA-Lauf nicht verfügbar; inzwischen funktioniert SSH und der aktuelle develop wurde abgeholt. Reale PostgreSQL/CityDB/FDW- sowie durchgängige Modell-/LHD-Läufe und der aktuelle Remote-Abgleich fehlen.

Bestehende Daten müssen für Material-/Jahres-/LHD-Korrekturen konsistent neu berechnet werden. `linear_heat_density_residential`, Konfigurationen, Provider-/ID-Abdeckung und Betriebsrollen benötigen Abnahme. Es wurden keine Produktionsdaten migriert und keine Issues automatisch geschlossen. 15 historische Fachthemen haben eine explizite Inputmatrix. Deployment greift nur für main/develop, nicht für diesen Reviewbranch.

## Zielbranch

Vorgeschlagen: `develop`, nach Abgleich mit dem aktuellen RWTH-Zielstand. Der hier verwendete historische Develop-Snapshot ist kein Nachweis des heutigen Remote-Zustands.

## Datenschutzprüfung

Lokale Literaturpfade, persönliche Randnotizen, Notebook-Ausgaben und ein konkreter Registry-Benutzer wurden aus dem aktuellen Stand entfernt. Sunpot-Credentialdateien werden durch leere Templates ersetzt und bleiben lokal ignoriert. Ein schon auf RWTH vorhandener Tokenfund muss vom ausstellenden Konto widerrufen werden; alte Projektgeschichte wurde nicht umgeschrieben. Der Liefercommit veröffentlicht keine zusätzlichen Arbeits-/Mergehistorien. Details: [PRIVACY-REVIEW.md](PRIVACY-REVIEW.md).
