# Quellinventar des Sammelbranches

Diese Liste dokumentiert die 35 ursprünglichen lokalen Quellspitzen. Sie ist keine fachliche Freigabe. Für die Datenschutzprüfung wurde der noch unveröffentlichte Sammelbranch zu einem einzelnen bereinigten Liefercommit auf dem historischen Develop-Snapshot zusammengefasst. Die Originalspitzen sind Herkunftsbelege, keine Vorfahren des veröffentlichten Liefercommits; sie bleiben in den bisherigen lokalen Fixbranches erhalten. Einzelne Änderungen wurden bei Konflikten integriert oder durch passende neuere Implementierungen ersetzt; maßgeblich ist der finale Baum und der Changelog.

## Grundlage

- Historischer Develop-Snapshot: `662aab36d9b3e293028b2fc09b6d0b10217a7820`.
- Robustheits-/Runner-/PLZ-/ARM-/externes-Volume-Basis: `9c32abd0248def8d458ce130f0e67877438aa091`.
- Vorhandene Integration: `bc138d04a1a4db3c5dbda5ddc8b582b0575c883a`; die unten aufgeführten 19 Quellcommits wurden dort inhaltlich konsolidiert. Sie sind nicht alle eigene Vorfahren: dieser ältere Integrationscommit ist kein Merge dieser Branches.

## 35 ausgewählte Quellspitzen

| Lokale Herkunftsref | Vollständiger SHA | Letzter Commit |
| --- | --- | --- |
| `origin/codex-sol/178-404-tolerance` | `55f58eb46eb51f118c9d3dfa7647b4506ff885b2` | test(import): cover aborted aria2 downloads and report blocked loopback |
| `origin/codex-sol/174-review-fixes` | `44b76329d9af1e9a12b6b96598de675ba13e20a3` | fix(review): validate active LoD2 schema before database changes |
| `origin/codex-sol/172-review-fixes` | `fd18761b65fd1805a5ca07de1d948a03ea3b19f9` | fix(review): support renamed LHD column in EnTiSe regression test |
| `origin/codex-sol/111-import-startup` | `d1329ae1281f04f39a4129f446c0d838d0a27d90` | fix(import): require explicit replacement on startup |
| `origin/codex-sol/168-import-modes` | `50962f124a659a13076d9e776bf5fd1579787920` | fix(review): document checkpoint limits and rebuilding derived data |
| `origin/codex-sol/101-port-bind` | `9e6ee5cd85e1c99f2ecc43f08ad4169b46f417a4` | feat(services): make published port bind address configurable |
| `origin/codex-sol/71-72-ci-test-mypy` | `3d18a6d0aab05ab4897018ee3de1ca70c5e6df91` | ci(types): check all Python subprojects with explicit package bases |
| `origin/codex-sol/73-bandit-low` | `6c20ed1de500c93ffc1d2405358dd0faf2985a5f` | fix(sunpot): wire environment generator to current importer config |
| `origin/codex-sol/75-utf8-check` | `e28ccecb493ff69660d91e9a42a58c6f8c749bd5` | fix(review): replace custom UTF-8 check with moreutils |
| `origin/codex-sol/103-postgres-queries` | `c51404eff455254b0b3abd4aa79d74230a9e375d` | test(postgres): include import and building suites in default discovery |
| `origin/codex-sol/108-boundary-clip` | `30db0db9c7d0e141f309fb6fa4b79c6a89cab343` | fix(import): buffer road boundaries for building connections |
| `origin/codex-sol/121-rename-pyinfdb` | `d3d474b57b88ac155d1bc3a0e36053befe32cdde` | docs(pyinfdb): export dotenv variables before quickstart |
| `origin/codex-sol/136-building-geometry` | `cf17e3be3ac93a9b923b27c9ab36a531630aaec7` | chore(infdb-import): add targeted checks for building geometry |
| `origin/codex-sol/137-rounding` | `97cf0766ca7007f72be78d99cb580ae985fa3378` | fix(outputs): round published building and heat attributes |
| `origin/codex-sol/148-tabula-central` | `769482a7c94f3dcae40d4e3b3a0ae7655ca1f626` | feat(basedata): provide a shared raw TABULA element catalogue |
| `origin/codex-sol/154-census-restructure` | `c6664e5f23491852ff16125d759f8d21c01faeda` | docs(infdb-import): fix host Census migration config path |
| `origin/codex-sol/67-census-views` | `6bb0a9c16bdc0f24329e156bbd8216da561208ce` | feat(infdb-import): add indexed census grid-cell views |
| `origin/codex-sol/159-census-regional` | `c1e65154cdb9a7235caf2fd76738664368f8358d` | feat(import): load Zensus 2022 municipality regional tables |
| `origin/codex-sol/161-open-mastr` | `48f73530adef759fe70454edaf1b0a9db5b537be` | perf(infdb-import): filter MaStR municipality rows in SQLite |
| `origin/codex-sol/84-dwd-loader` | `7c2538569968f777cf088ab6d0404146d6aa7a55` | fix(infdb-import): type DWD observation dictionary explicitly |
| `origin/codex-sol/166-db-roles` | `ef584da8ac191cda46e36a604c92c924420bf5e3` | feat(db): add optional FDW and tool login roles |
| `origin/codex-sol/167-pygeoapi-timeseries` | `994fba93c43ecc6b28066feeaecc0c6d00611d6d` | feat(pygeoapi): expose relational and Open-Meteo time series through views |
| `origin/codex-sol/19-sunpot` | `4b8f7f251a2a8475997423cdd40c735ae2e1c6cd` | docs(sunpot): correct startup paths and document custom XML migration |
| `origin/codex-sol/165-mcp-server` | `5c96b44db37df41706519730018229bd34d72c7c` | test(mcp): preserve loopback binding in the global port contract |
| `origin/codex-sol/15-address-normalization` | `c61c006dbdb0349bd97046724fa4743b2c9662b7` | fix(review): document the public address comparison helpers |
| `origin/codex-sol/171b-fdw-basedata-citydb` | `875e2658959a48a836f68f42bbbdcb4b41205195` | fix(fdw): namespace temporary inputs by logical schema |
| `origin/codex-sol/169-dependencies` | `5bd68e1477708ef327149c76d54f8d1adfa40147` | fix(import): finalize loaders and logging on validation errors |
| `origin/codex-sol/r4-db-secret-logs` | `e26484c01b38e93c79d84d554565f3119e0701ae` | fix(security): mask complete shellquoted database passwords |
| `origin/codex-sol/113-iso13790` | `c2456b92ef3815d87730d808377768cca2dc3889` | fix(review): account for ground boundary in ISO 13790 |
| `origin/codex-sol/156-heating-season` | `5277bddac845e0ef5087a52a8d2d1d5b031cbc76` | test(ro-heat): cover seasonal generator selection and streaming from main |
| `origin/codex-sol/158-ventilation-gains` | `5ad22874b797f95fbb5e859bb6802fa87e5ba84a` | fix(ro-heat): skip disabled heat balance processing |
| `origin/codex-sol/97-window-model` | `f8342ef52baaf4a9696e801730128c4ba460073f` | test(ro-heat): fail on broken installed EnTiSe imports |
| `origin/codex-sol/98-shared-walls` | `0a479d8ec243fea306e24819e59efa77dc02e41f` | fix(review): document shared walls on the published RO-Heat page |
| `origin/codex-sol/175-fdw-local` | `613e405f0fe0ab31cc0ca6cec52812b1f11db8cd` | fix(pyinfdb): type the pandas TEMP-session boundary explicitly |
| `origin/codex-sol/68-cd-pipeline` | `8f6873f6f253cb95c4fe1eadecf35eb3876ebc9c` | fix(ci): escape literal configuration paths in rsync filters |

## 19 bereits konsolidierte Quellcommits in bc138d04

| Vollständiger SHA | Zweck |
| --- | --- |
| `3c57beb638c22dca406d71f5c9e58319c1326dbb` | fix(import): create opendata schema independently of BKG |
| `bc69558756a1ef189b1869cc01a45a5ffc3d4e88` | fix(import): bootstrap the configured building output schema |
| `f7e8a2f556874c1396d126e6a55c5570b9017731` | fix(import): gate building derivation on active or existing LoD2 data |
| `12cf5ddb102064adb20c6e8eebc7b4ce092683a6` | fix(import): report failed and skipped loaders accurately |
| `c1dd0c9ac33d2d0a488265b0d1834d349e72d7e9` | fix(import): fail required source operations explicitly |
| `1fc36b62a53c915a11f8e2d85e390483ef7a9479` | fix(import): honor the configured FDW activation flag |
| `81a23d497a8e8bfce93479d17b8344706e9b33f7` | fix(import): abort when requested clip preparation fails |
| `b780587f44b7784a949fe8367a2f8a78f70b4f8f` | fix(import): wait for the configured local database |
| `e1e9c3e61e31cd5c573e982e44ddebf3fe6f2f86` | fix(import): keep manual imports independent and allow database initialization |
| `dc42e166b67dcea7cd3e2e48a803bbd2e2226b4f` | fix(import): fail Open-Meteo imports on incomplete database writes |
| `c74a5b5316f353d1d3167c2362d65cca58499fa9` | fix(import): budget weighted Open-Meteo calls and retries |
| `ecc8be79e65d67fd5c5642b30fa658c0fc8b6a55` | fix(import): refresh changed aria2 cache files without resuming stale data |
| `f18f1b5519cfca03b19bc8153b9631e8c77a1a0c` | fix(download): classify tile failures and cache each resource safely |
| `bb4b3e4c5740ed6fb670385f73514ac46762d907` | fix(download): reject unsafe local target names explicitly |
| `0eb24272965b1a9984871e7eb69d38e870005443` | fix(ro-heat): convert TABULA specific heat to SI units |
| `aaa06536e218ed66ccb03c0ecd9125c6588551fd` | fix(ro-heat): include the final day in annual calculations |
| `2776596fb44cddf719443a11fcde34e3e963daaa` | test(ro-heat): verify main passes full-year periods to all methods |
| `9d210faf311fcb81228a0ab3f51c834d9f49ebf7` | fix(ro-heat): publish EnTiSe annual demand for linear heat density |
| `73a182aae259b5853aa6b8d9211f78baa8d4080c` | fix(lhd): name the residential metric explicitly and migrate existing columns |

## Bewusste Abgrenzungen

- #171b ist der ausgewählte FDW-Ansatz. Die alternative #171-Implementierung wird nicht zusätzlich eingemischt.
- #156/156-result und #170-Test-/Implementierungsvarianten werden nicht als doppelte Funktionen übertragen.
- Alte Ausgangsbranches bzw. schon konsolidierte Kopien werden nicht nochmals cherry-picked. Neuere Review-Folgecommits der ausgewählten Spitzen bleiben Bestandteil ihrer Historie.
- #139/#140 liegen auf Analyse-/Basisstand ohne eigenen neuen Fix. #136 liefert Diagnose. Historische Fachthemen sind in der Inputmatrix, nicht als automatisch erledigte Features gelistet.
- Die vorhandenen eigenen Worktrees bleiben unverändert. Es werden keine weiteren Branches oder Tags gepusht.

Maschinenlesbar: [sources.json](sources.json). Der Diff gegenüber dem historischen Develop lässt sich mit `git diff 662aab36...HEAD` prüfen; vor Merge ist stattdessen das frisch abgeholte RWTH-Ziel maßgeblich.

Aktueller RWTH-develop beim Abgleich am 12.10.2026: `48e23020ef7b94628b36551f70e08cd870ca7c05`. Er enthält den historischen Snapshot `662aab36`; ein Merge braucht weiterhin den vollständigen Ziel-Diff und die technischen Abnahmen.
