# Übergabe: gemeinsamer Fixstand für RWTH, 12.10.2026

**Branch:** `codex/consolidated-fixes-2026-10-12`
**Ziel:** `git@git-ce.rwth-aachen.de:need/NEED-infdb.git`
**Status:** konsolidierter und datenschutzgeprüfter Reviewbranch. Keine Produktionsfreigabe; die Gesamt-Testsuite ist noch nicht grün. SSH-Anmeldung zu RWTH funktioniert inzwischen; aktueller Remote-develop ist `48e23020`.

## Was vorbereitet wurde

- Eigenständiger Checkout `rwth-release`, ohne die bisherigen Arbeitsbranches oder Worktrees zu verändern.
- Vorhandener Integrationsstand `bc138d04` auf Robustheits-/Volume-Basis `9c32abd0` plus **35 ausgewählte aktuelle Quellspitzen**. Die finalen Änderungen liegen in genau einem Zielbranch und einem bereinigten Liefercommit. Die vorherigen lokalen Arbeits-/Mergecommits werden nicht zusätzlich veröffentlicht.
- Zusätzliche Korrekturen für die Schnittstellen zwischen Importmodi, optionalen Downloads, Census-Publikation, FDW, Abhängigkeitsprüfung und Wärmemodellen.
- Ausführlicher [Changelog](../../../CHANGELOG.md), exaktes [Quellinventar](SOURCES.md), [Migrationshinweise](MIGRATION.md), [offener menschlicher Input](HUMAN-INPUT.md) und [Prüfbericht mit technischen Restarbeiten](VALIDATION.md). Die zusätzliche [Datenschutzprüfung](PRIVACY-REVIEW.md) beschreibt Bereinigungen und den bereits bestehenden historischen Tokenfund.
- Vorformulierter [Merge-Request-Text](MERGE-REQUEST.md). Es wurde kein MR angelegt und keine Nachricht an andere versandt.

Die Branchbezeichnungen sind lokale Herkunftsangaben. Die heutigen Remote-Spitzen der Quellbranches wurden nicht verifiziert; der RWTH-develop wurde abgeholt. Alte Reviews sind historische Hinweise, keine Freigabe dieses kombinierten Baums. Weder Issueschließungen noch Änderungen produktiver Daten oder Rollen wurden vorgenommen.

## Genau einen Branch pushen

Aus dem neuen Repository:

```bash
bash scripts/push-review-to-rwth.sh
```

Das Skript prüft Branch, sauberen Arbeitsbaum und RWTH-Ziel und pusht ausschließlich `HEAD:refs/heads/codex/consolidated-fixes-2026-10-12`. Es deaktiviert automatische Tag-Mitnahme und Mirror-Push, verwendet keinen Force-Push und verändert weder `main` noch `develop`. DNS/VPN/Zugriff müssen funktionieren. Wenn der Remote-Branch inzwischen anders weiterentwickelt wurde, wird ein nicht vorspulbarer Push abgelehnt.

Alternativ aus dem übergeordneten Arbeitsverzeichnis:

```bash
git -C rwth-release -c push.followTags=false -c remote.origin.mirror=false push -u origin HEAD:refs/heads/codex/consolidated-fixes-2026-10-12
```

## Vor Übernahme in develop

RWTH-develop wurde am 12.10.2026 als `48e23020` abgeholt. Vor einer Übernahme erneut `git fetch origin develop` ausführen und den tatsächlichen Zielstand vergleichen. Der Ausgangssnapshot ist alt; diese Vorbereitung behauptet keine Konfliktfreiheit mit dem aktuellen Remote. Eine spätere Integration braucht einen vollständigen Lauf in den vorgesehenen Projektumgebungen und einen kleinen durchgängigen CityDB→Basedata→RO-Heat→LHD-Datenlauf. Die offenen technischen Punkte stehen im Prüfbericht; die Fach-/Betriebsentscheidungen separat in der Inputmatrix.

Die vier bestehenden Submodule bleiben auf ihren getrackten Commit-IDs; ihre Repositories/Inhalte sind nicht im Bundle enthalten und benötigen bei Verwendung den normalen Submodule-Zugriff.

Ein inkrementelles Git-Bundle wird außerhalb dieses Repositories im lokalen Übergabeverzeichnis bereitgestellt. Es enthält nur die Zielbranch-Ref und die neuen bereinigten Änderungen, keine separaten Quellbranch-Refs oder bereits auf RWTH vorhandenen Altbestände. Der historische Basissnapshot muss im empfangenden RWTH-Clone vorhanden sein. `git bundle verify <Datei>` prüft es; zum Übernehmen in einen anderen Clone: `git fetch <Datei> refs/heads/codex/consolidated-fixes-2026-10-12:refs/heads/codex/consolidated-fixes-2026-10-12`.
