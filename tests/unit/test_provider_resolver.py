from pyinfdb.provider_resolver import resolve_providers


class DummyDBClient:
    def __init__(self, coverage_map):
        # coverage_map: { (schema, relation): set(ags) }
        self.coverage_map = coverage_map

    def execute_query(self, sql, params=None):
        # naive parse: expect "FROM schema.relation" and ags IN (...) placeholders
        # We'll derive schema and relation by scanning sql
        # For our tests, params contains the ags_list
        ags_list = []
        if params:
            # params might be tuple
            ags_list = list(params)
        # crude extraction of schema.relation from sql
        try:
            after_from = sql.split("FROM")[1]
            token = after_from.strip().split()[0]
            if "." in token:
                schema, relation = token.split(".")
                schema = schema.strip()
                relation = relation.strip()
            else:
                # fallback
                return []
        except Exception:
            return []
        covers = self.coverage_map.get((schema, relation), set())
        # return rows as list of tuples
        return [(a,) for a in covers if (not ags_list or a in ags_list)]


def test_local_only_coverage():
    # local schema 'opendata' covers AGS 1001 and 1002
    coverage = {('opendata', 'buildings'): {'1001', '1002'}}
    db = DummyDBClient(coverage)
    plan = resolve_providers('buildings', {'ags': ['1001']}, ['opendata', 'opendata_fdw'], db)
    assert plan['mode'] in ('single', 'combined')
    assert plan['per_ags']['1001'] == 'opendata'

def test_building_local_and_fdw_coverage():
    coverage = {
        ('opendata', 'buildings'): {'1001'},
        ('opendata_fdw', 'buildings'): {'1002', '1003'},
    }
    db = DummyDBClient(coverage)
    plan = resolve_providers('buildings', {'ags': ['1001', '1002']}, ['opendata', 'opendata_fdw'], db)
    assert plan['mode'] == 'combined'
    assert plan['per_ags']['1001'] == 'opendata'
    assert plan['per_ags']['1002'] == 'opendata_fdw'

def test_building_local_and_fdw_coverage_config():
    coverage = {
        ("basedata", "buildings"): {"LOCAL_ONLY_AGS", "OVERLAPPING_AGS"},
        ("basedata_fdw", "buildings"): {"FDW_ONLY_AGS", "OVERLAPPING_AGS"},
    }
    db = DummyDBClient(coverage)
    plan = resolve_providers(
        "buildings",
        {"ags": ["LOCAL_ONLY_AGS", "FDW_ONLY_AGS", "OVERLAPPING_AGS"]},
        ["basedata", "basedata_fdw"],
        db,
    )
    assert plan["per_ags"]["LOCAL_ONLY_AGS"] == "basedata"
    assert plan["per_ags"]["FDW_ONLY_AGS"] == "basedata_fdw"
    assert plan["per_ags"]["OVERLAPPING_AGS"] == "basedata"
    assert plan["mode"] == "combined"

def test_fdw_only_coverage():
    coverage = {('opendata_fdw', 'buildings'): {'2001', '2002'}}
    db = DummyDBClient(coverage)
    plan = resolve_providers('buildings', {'ags': ['2001']}, ['opendata', 'opendata_fdw'], db)
    assert plan['per_ags']['2001'] == 'opendata_fdw'
    assert plan['mode'] in ('single', 'combined')


def test_partial_overlap_combined():
    coverage = {
        ('opendata', 'buildings'): {'1001'},
        ('opendata_fdw', 'buildings'): {'1002', '1003'},
    }
    db = DummyDBClient(coverage)
    plan = resolve_providers('buildings', {'ags': ['1001', '1002', '1003']}, ['opendata', 'opendata_fdw'], db)
    assert plan['mode'] == 'combined'
    assert plan['per_ags']['1001'] == 'opendata'
    assert plan['per_ags']['1002'] == 'opendata_fdw'
    assert plan['per_ags']['1003'] == 'opendata_fdw'


def test_missing_coverage_returns_none():
    coverage = {('opendata', 'buildings'): {'1001'}}
    db = DummyDBClient(coverage)
    plan = resolve_providers('buildings', {'ags': ['9999']}, ['opendata', 'opendata_fdw'], db)
    assert plan['per_ags']['9999'] is None


def test_materialized_stage_precedes_local_and_fdw():
    coverage = {
        ("opendata_stage", "building_surface"): {"09185149"},
        ("opendata", "building_surface"): {"09185149"},
        ("opendata_fdw", "building_surface"): {"09185149"},
    }
    db = DummyDBClient(coverage)
    plan = resolve_providers(
        "building_surface",
        {"ags": ["09185149"]},
        ["opendata_fdw", "opendata", "opendata_stage"],
        db,
    )
    assert plan["per_ags"]["09185149"] == "opendata_stage"


class FakeDB:
    """Stand-in for InfdbClient that answers the probes the resolver issues.

    relations: {(schema, relation): {"ags_column": str | None, "ags": set(str)}}
    scopes:    {schema: set(str)}  - contents of <schema>.scope
    metadata:  {(schema, relation): set(str)}  - rows in the coverage table
    """

    def __init__(self, relations, scopes=None, metadata=None):
        self.relations = relations
        self.scopes = scopes or {}
        self.metadata = metadata or {}

    def execute_query(self, sql, params=None):
        p = list(params or [])

        if "information_schema.tables" in sql:
            return [(1,)] if self.metadata else []

        if "information_schema.columns" in sql:
            spec = self.relations.get((p[0], p[1]))
            column = spec.get("ags_column") if spec else None
            return [(column,)] if column else []

        if "pg_class" in sql and "n.nspname=%s AND c.relname=%s" in sql:
            # existence probe for <schema>.scope
            return [(1,)] if p[0] in self.scopes else []

        if "pg_class" in sql and "c.relname=%s" in sql:
            relation, schemas = p[0], p[1:]
            return [(s,) for s in schemas if (s, relation) in self.relations]

        if "provider_coverage" in sql:
            covered = self.metadata.get((p[0], p[1]), set())
            if "LIMIT 1" in sql:
                return [(1,)] if (p[0], p[1]) in self.metadata else []
            return [(a,) for a in covered if a in p[2:]]

        if sql.startswith("SELECT DISTINCT ags FROM") and sql.rstrip().endswith(".scope;"):
            schema = sql.split("FROM")[1].strip().split(".")[0]
            return [(a,) for a in self.scopes.get(schema, set())]

        if sql.startswith("SELECT DISTINCT"):
            token = sql.split("FROM")[1].strip().split()[0]
            schema, relation = token.split(".")
            column = sql.split("SELECT DISTINCT")[1].strip().split()[0]
            spec = self.relations.get((schema, relation))
            if spec is None or spec.get("ags_column") != column:
                raise RuntimeError(f'column "{column}" does not exist')
            return [(a,) for a in spec.get("ags", set()) if a in p]

        return []


def test_local_copy_without_requested_ags_falls_back_to_fdw():
    # The local mirror holds a different municipality than the one requested.
    db = FakeDB(
        relations={
            ("opendata", "building_view"): {"ags_column": "gemeindeschluessel", "ags": {"09662000"}},
            ("opendata_fdw", "building_view"): {"ags_column": "gemeindeschluessel", "ags": {"09261000"}},
        },
    )
    plan = resolve_providers("building_view", {"ags": ["09261000"]}, ["opendata", "opendata_fdw"], db)
    assert plan["per_ags"]["09261000"] == "opendata_fdw"
    assert plan["mode"] == "single"
    assert plan["ags_columns"]["opendata_fdw"] == "gemeindeschluessel"


def test_metadata_known_for_local_pair_only_still_probes_fdw():
    # Coverage metadata is refreshed for local tables only; the fdw schema must not
    # be treated as covering nothing just because it was never refreshed.
    db = FakeDB(
        relations={
            ("opendata", "building_view"): {"ags_column": "gemeindeschluessel", "ags": {"09662000"}},
            ("opendata_fdw", "building_view"): {"ags_column": "gemeindeschluessel", "ags": {"09261000"}},
        },
        metadata={("opendata", "building_view"): {"09662000"}},
    )
    plan = resolve_providers("building_view", {"ags": ["09261000"]}, ["opendata", "opendata_fdw"], db)
    assert plan["per_ags"]["09261000"] == "opendata_fdw"


def test_relation_without_ags_column_uses_schema_scope():
    # grid_cells carries no AGS column, so the AGS the schema was imported for decides.
    relations = {
        ("opendata", "grid_cells"): {"ags_column": None, "ags": set()},
        ("opendata_fdw", "grid_cells"): {"ags_column": None, "ags": set()},
    }
    scopes = {"opendata": {"09662000"}, "opendata_fdw": {"09261000", "09662000"}}
    db = FakeDB(relations=relations, scopes=scopes)

    plan = resolve_providers("grid_cells", {"ags": ["09261000"]}, ["opendata", "opendata_fdw"], db)
    assert plan["per_ags"]["09261000"] == "opendata_fdw"

    db = FakeDB(relations=relations, scopes=scopes)
    plan = resolve_providers("grid_cells", {"ags": ["09662000"]}, ["opendata", "opendata_fdw"], db)
    assert plan["per_ags"]["09662000"] == "opendata"


def test_schema_missing_the_relation_is_never_selected():
    # The AGS is inside the local scope, but only the fdw schema holds the relation.
    db = FakeDB(
        relations={("opendata_fdw", "basemap_verkehrslinie"): {"ags_column": None, "ags": set()}},
        scopes={"opendata": {"09662000"}, "opendata_fdw": {"09662000"}},
    )
    plan = resolve_providers("basemap_verkehrslinie", {"ags": ["09662000"]}, ["opendata", "opendata_fdw"], db)
    assert plan["per_ags"]["09662000"] == "opendata_fdw"


def test_unresolvable_relation_falls_back_to_legacy():
    # No AGS column and no scope table anywhere: the caller resolves by schema priority.
    db = FakeDB(
        relations={
            ("opendata", "openmeteo_ts_metadata"): {"ags_column": None, "ags": set()},
            ("opendata_fdw", "openmeteo_ts_metadata"): {"ags_column": None, "ags": set()},
        },
    )
    plan = resolve_providers("openmeteo_ts_metadata", {"ags": ["09261000"]}, ["opendata", "opendata_fdw"], db)
    assert plan["mode"] == "legacy"
