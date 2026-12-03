Provider Resolver
=================

Overview
--------
The provider resolver enables scope-aware selection of data providers for logical relations. It ensures local data (opendata) is preferred where it covers the requested AGS (municipality codes) and FDW data (opendata_fdw) is used to fill gaps.

API
---
- resolve_providers(relation: str, scope: dict, candidate_schemas: list[str], db_client) -> dict

Returned plan keys:
- relation: original logical relation
- scope: supplied scope
- mode: 'legacy'|'single'|'combined'
- decisions: list of {schema, provider, covers}
- per_ags: mapping AGS -> chosen schema (or None)

Precedence and behavior
-----------------------
- If no scope provided, the resolver falls back to the legacy schema-priority resolution.
- With scope (list of AGS):
  - Local providers that cover a given AGS win over FDW for that AGS.
  - If a single provider covers all AGS, it's chosen (mode='single').
  - If coverage is split across providers, the resolver returns mode='combined' and a per-AGS mapping.
  - Missing AGS remain None in per_ags and should be handled by callers.

  Provider precedence
  -------------------
  Candidate schemas are ranked before resolution:

  1. `*_stage`, `*_stage_*`, and `*_staging` materialized local providers
  2. ordinary local providers
  3. FDW providers

  Versioned stage schemas are classified as materialized providers. The
  resolver does not choose an active build; callers must pass the schema names
  from a selected ready build. Coverage metadata also records
  `source_snapshot`, `pipeline_version`, `provider_type`, estimated bytes,
  checksum, and expiry. The staging builder must register metadata only after
  indexes and `ANALYZE` complete successfully.

Implementation notes
--------------------
- The resolver prefers a metadata coverage table (infdb_metadata.provider_coverage) when present. If metadata is missing or incomplete, it falls back to runtime probes (SELECT DISTINCT ags).
- The provider metadata is maintained as rows (provider_schema, relation_name, ags, updated_at). The tools include helpers to create and refresh this table: pyinfdb.provider_resolver.create_coverage_table and refresh_coverage_for_schema.
- By default the resolver heuristically identifies FDW schemas by name ("_fdw" or ending with "fdw"); adapt as needed.

Metadata refresh (incremental)
------------------------------
- The refresh_coverage_for_schema function performs an incremental refresh:
  - discovers relation names (or uses provided list),
  - computes the distinct AGS currently present,
  - inserts only new AGS rows,
  - deletes AGS rows that are no longer present,
  - updates timestamps for AGS that remain.
- This incremental behavior reduces load and avoids re-inserting the whole metadata table.
- Loaders should call refresh_coverage_for_schema(schema, relation_list, db_client) after successfully loading data into a schema to keep metadata fresh.

Integration
-----------
- InfdbClient._format_sql integrates provider resolution and rewrites __infdb_input_schema__.table to either a single schema-qualified table or a UNION ALL combining per-schema selects filtered by AGS.
- Basedata tools should pass 'scope' or 'ags' in format_params to enable scoped resolution.

Loader hooks / examples
-----------------------
Loaders can update metadata incrementally without scanning whole tables by using the provided APIs in pyinfdb.provider_resolver.

1) Record incremental AGS observed during load (append/update only):

from pyinfdb.provider_resolver import record_ags
# After loading rows for schema 'opendata' relation 'buildings', and knowing the AGS touched:
record_ags('opendata', 'buildings', ['09162','09181'], db_client)

This will upsert metadata rows and update timestamps for the listed AGS.

2) Synchronize metadata from loader-known AGS set (replace/update/delete):

from pyinfdb.provider_resolver import set_coverage_from_list
# If loader can produce the complete set of AGS that the relation now contains:
set_coverage_from_list('opendata', 'buildings', all_ags_list, db_client)

This performs an incremental diff against existing metadata and inserts/deletes/updates only changed rows — no table scan required.

3) Fallback: create metadata table if missing

from pyinfdb.provider_resolver import create_coverage_table
create_coverage_table(db_client)

Recommendation: loaders that know which AGS they touched should call record_ags during streaming loads for minimal overhead; when a loader completes a full rewrite of a relation it should call set_coverage_from_list with the full AGS set to synchronize metadata exactly.

Examples
--------
- Local covers AGS 09162, FDW covers entire Bavaria: resolve_providers('buildings', {'ags': ['09162', '09181']}, ['opendata','opendata_fdw'], db_client) will choose opendata for 09162 and opendata_fdw for 09181.
