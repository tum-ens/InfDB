# Zensus 2022 regional tables

The optional `zensus_2022_regional` loader imports municipality-level buildings
and dwellings from the [Destatis regional workbook](https://www.destatis.de/static/DE/zensus/gitterdaten/Regionaltabelle_Gebaeude_Wohnungen.xlsx).
This is a public XLSX download: no registration, API account, or environment
credentials are needed (anonymous HTTP 200 verified on 2026-10-03).
[Destatis describes the regional downloads](https://www.destatis.de/DE/Themen/Gesellschaft-Umwelt/Bevoelkerung/Zensus2022/Publikationen/publikationen-akkordeon-regionaltabellen.html)
as Excel workbooks with machine-readable tables. No GENESIS API is required.

To enable it, set `infdb-import.sources.zensus_2022_regional.status: active`
in `configs/config-infdb-import.yml`. The template defaults to `not-active`.
The existing `infdb-import.scope` selects AGS prefixes or SQL LIKE patterns,
for example `"09"`, `"09185149"`, or `["05119000", "09185149"]`.
Empty or unmatched scope is an error, rather than an implicit nationwide import.
The source URL, download directory, schema, and prefix are configurable.
Downloads use the importer's existing cache; remove the cached workbook to
fetch a revised publication. Restart the importer with `bash infdb.sh import`.

With the default schema and prefix, the separate output tables are:

- `opendata.zensus_2022_regional_gebaeude` from `CSV-Gebäude`;
- `opendata.zensus_2022_regional_wohnungen` from `CSV-Wohnungen`.

Only `Regionalebene = Gemeinde` is included. The original twelve-digit `_RS`
is retained as `_rs`. `gemeindeschluessel` is derived by removing positions
6–9 (the municipality association) from ARS; leading zeroes are retained.
See the [official ARS structure](https://www.destatis.de/DE/Themen/Laender-Regionen/Regionales/Gemeindeverzeichnis/_inhalt.html).
The workbook's dwellings explanation calls `_RS` AGS, but the actual data in
both machine sheets uses twelve-digit ARS for municipalities.

All original column names are lowercased; other spellings are preserved.
All values are stored as SQL `TEXT`, including `berichtszeitpunkt` (`20220515`),
counts, decimal values, and value-explaining symbols. This raw import preserves
`–` (exactly zero or changed to zero by the confidentiality procedure), `.` (unknown or confidential), and parenthesized values
(restricted reliability) instead of silently treating them as missing or zero.
The workbook's `Erläuterungen zur Methodik` and `Erläuterung zu CSV-Tabellen`
explain the measures and symbols. Numeric calculations must handle these
symbols explicitly before casting. No totals or percentages are recomputed.

The reporting date and regional boundaries are those of the census on
15 May 2022. No conversion to today's municipality boundaries, spatial clipping,
or geometry creation is performed. Both sheets are validated before database
writes; the two existing regional tables are then replaced together in a
transaction. This follows the importer's replacement model, so a later import
with another scope replaces the previously imported regional scope.
The grid census tables and their downstream views are independent.

Run the offline fixture tests from the repository root:

```sh
PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  /path/to/python -m unittest discover -s services/infdb-import/tests -v
```

The Python environment needs the importer dependencies, including `openpyxl`,
and the local `pyinfdb` source. The tests create their XLSX fixtures in the
system temporary directory; they do not contact Destatis or a database server.
