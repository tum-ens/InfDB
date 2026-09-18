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
