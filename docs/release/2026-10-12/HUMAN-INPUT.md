# Menschlicher Input und offene Abnahmen

„Code integriert“ ist keine fachliche Issue-Abnahme. Die nachstehenden Entscheidungen und Daten sind im lokalen Stand nicht verbindlich bestätigt. Namen sind aus der historischen Vorbereitung übernommene Ansprechpartner, keine neue Aufgabenverteilung oder Kontaktaufnahme. Hier wurden keine Nachrichten versandt.

## Fachliche Vorarbeiten ohne bestätigten Abschluss

| Issue | Was vorliegt / Grenze | Benötigter Input bzw. Abnahmenachweis |
| --- | --- | --- |
| #4 Gebäude-RC | Historische Implementierung plus aktuelle Modell-/Einheitenfixes. Validierung bleibt offen. | Martin/Modellteam: Restumfang bestätigen; analytische Referenzen, TEASER-Vergleich, Neuburg-Messgrenzen, Flächen-/Wand-/Wärmebrückenmodell und Toleranzen freigeben. |
| #16 District Graph | Analyse/Vertragsvorbereitung; kein neuer vollständiger Graph-MVP in dieser Konsolidierung. | Netzwerkteam: zulässige Trassen, Eingänge, Barrieren/Brücken, CRS, Gebäude-IDs und Sollgraph liefern; Verbraucher und Verantwortliche festlegen. |
| #17 Census-Energieträger | Census-Schnittstelle vorbereitet; daraus folgt kein belastbarer Anschlussnachweis. | Semantik für Rohzeichen/Anteile, Aggregation auf Polygone, Referenzfälle und Energie-/Netz-Evidenzstufen bestätigen. |
| #23 Ontologie | Vorbereitete Metadaten-/Mappingfragen. | Maxim/Dominik/KIT/NEED-Semantikteam: autoritative Taxonomie mit Version/Lizenz, IRI/Namespace, Mappingprädikat, Verbraucherformat und Pflegeowner benennen. |
| #27 KWW-Technikkatalog | Feld-/Quelleninventar vorbereitet. | Laura/Markus/KWW: Version, Einheiten und Abfrageziel bestätigen; widersprüchliche PDF-/XLSX-Lizenzangaben und Attribution klären. |
| #29 TWA | Scope/Zielrepository nicht verbindlich entschieden. | Ralf/@krustagicmcl: Bedarf oder Wegfall bestätigen; Zielitem mit Owner und Rücklink; ggf. Zielversion, Queryvertrag und Testzugang liefern. |
| #54 Paket-/Generatorskripte | Historische Basiscommits vorhanden. | Minsheng: bisherigen Auftrag abnehmen; heutige Export-/Config-/Logging-Restpunkte einem konkreten Folgeitem zuweisen. |
| #123 OpenCloud-Datenpaket | Manifest-/Liefervertrag vorbereitet, keine neu verifizierte reale Paketlieferung. | Hussein/Quellverantwortliche: versionierte BY-/NRW-Regionalpakete, Größen, CRS, Rechte für CI-/Teamartefakte und Neuauflageprozess bestätigen. |
| #134 GAB-Daten | Datenanforderungen vorbereitet. | Kadir/Datengeber: freigegebene Lieferung, Schema/Einheiten, Zeit-/Raumbezug, positive und negative Referenzen sowie Rechte liefern. |
| #142 IDP SS26 | Historische Übergabeanalyse. | Patrick/Betreuer/Betrieb: Checklistenmatrix, dhmin/„tn views“/Changelog klären; offene Punkte übertragen und Übergabe bestätigen. |
| #151 Lizmap | Historischer Profil-/Startumbau vorhanden. | Deniz/Betrieb: Auftrag, Warnungsfall, aktiven Start/Neustart bestätigen; Initialisierung/Audit/Rollen/Deployment separat zuordnen. |
| #153 Stadtwerke Neuburg | Parser-/Mapping-/Messvertragsanalyse; kein neuer freigegebener Verbrauchsimport. | Datengeber/Fachteam: datierte Anschluss-/Messbelege, Zähler-/Absatzgrenzen, Sammelzähler, AGS/CRS, interne/öffentliche Rechte und Referenzgebäude liefern. |
| #162 web-urbs | Export-/Verbrauchervertrag vorbereitet. | Betreiber: Zielversion, verbindliche Vorlage, Einheiten/Zeitachse, Fehlerstatus, Lauf-/Ergebnisidentität, Testzugang und Betriebsowner festlegen. |
| #164 Mixed use | Grundfunktion bereits in Basis; Endbilanz und Fehlfälle nicht abgenommen. | Endstand-Zellbilanz, Restbevölkerung, heuristische Zuordnung, Upgrade-/Verbrauchergrenzen und Sollfälle bestätigen. Offen halten. |
| #176 Testing | Technische Helfer/Testinventar vorhanden; gesamter Betriebspfad fehlt. | Pflichtsuite, Fixture-Rechte, Runner/DB-Ressourcen und Zuständigkeiten festlegen; echten Wochenlauf, Erfolg/Fehler/Wiederherstellung und Zustellweg nachweisen. LRZ: GitLab-Absender an `need-ci@lists.lrz.de` bestätigen. |

Keines dieser 15 Items wird automatisch geschlossen. #4/#29/#54/#142/#151 sind mögliche historische Abschlusskandidaten nur nach ausdrücklicher Abnahme und konkreter Restübertragung. #164 bleibt auf Bilanz/Fehlfälle eingegrenzt offen.

## Entscheidungen für die integrierten Fixes

| Bereich | Noch zu bestätigen |
| --- | --- |
| Modelle #97/#98/#113/#156/#158/#179 | Referenzgebiet, Datensatzversion, Nachbarliste, Orientierung, Heizsaison, Lüftungs-/Gewinnparameter und Modellgüte/Toleranzen; Fenster aktuell nur 1R1C. |
| Datenquellen #84/#159/#161 | Gewünschte Quellen/Technologien, Snapshot-/CSV-Verträge, Lizenzen, Stations-/Gebietsabdeckung und Betrieb mit realen Daten. |
| Diagnose #136 und #139/#140 | Echte fehlerhafte Geometrien bzw. fehlende LHD-Ergebnisse reproduzieren; #136 enthält Diagnose, keine allgemeine Reparatur. #139/#140 haben keinen eigenen neuen Fixcommit. |
| Provider #169/#171b/#175 | Autoritative Provider/Abdeckung, Dataset-/ID-Verträge und zulässige fremde Daten; Performance ist kein belegter Produktionsbenchmark. |
| Betrieb #19/#68/#75/#101/#165/#166/#167 | Sunpot-Migration, Runner/VM-Bereitstellung, IPv6-Zugriff, Rollen-/ACL-/RLS-Abnahme, MCP-Policy und API-Version/Performance. |
| Git-Übergabe | Erreichbarkeit/DNS bzw. VPN zum RWTH-Git und gültiger SSH-Zugang. Vor Merge Zielbranch wählen und aktuellen Remote-Stand abgleichen. |

## Technische Nacharbeit ist keine Fachentscheidung

Fehlgeschlagene Gesamt-Tests, veraltete Mock-/AST-Fixtures, die vollständige Projektumgebung und DB-/End-to-End-Prüfungen müssen technisch bearbeitet werden. Sie sind im [Prüfbericht](VALIDATION.md) ausdrücklich offen; diese Matrix schiebt sie nicht als „menschlicher Input“ weg.
