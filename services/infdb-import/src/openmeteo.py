"""Quota-aware Open-Meteo archive loader. RESUME / OVERWRITE / CLEAN.

One location, <=14 days and <=10 variables per HTTP attempt. Public-tier
budgets include 20% headroom and persist through CLEAN/OVERWRITE. Jobs use
atomic JSON caches and idempotent per-job database transactions.
"""

import csv
import hashlib
import io
import json
import math
import shutil
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from psycopg2 import sql
from pyinfdb import InfDB

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

LOADER_NAME = "openmeteo"
API_URL = "https://archive-api.open-meteo.com/v1/archive"
# Public limits checked 2026-09-10: 600/min, 5000/hour, 10000/day,
# 300000/month. Rolling 31 days is conservative for calendar-month limits.
BUDGETS = ((60, 480), (3600, 4000), (86400, 8000), (31 * 86400, 240000))
ATTEMPTS = 5


class QuotaDeferred(RuntimeError):
    """Resume the loader after retry_at; completed work remains cached."""
    def __init__(self, retry_at):
        self.retry_at = retry_at
        when = datetime.fromtimestamp(retry_at, timezone.utc).isoformat()
        super().__init__(f"Open-Meteo quota pause; resume at or after {when}")


class QuotaLedger:
    """Serializes request reservations across processes sharing this file."""
    def __init__(self, path):
        self.path = path
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS attempts (ts REAL NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS attempts_ts ON attempts(ts)")
            db.execute("CREATE TABLE IF NOT EXISTS cooldown (id INTEGER PRIMARY KEY, until_ts REAL NOT NULL)")

    def reserve(self, now=None):
        now = time.time() if now is None else now
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM attempts WHERE ts <= ?", (now - BUDGETS[-1][0],))
            row = db.execute("SELECT until_ts FROM cooldown WHERE id=1").fetchone()
            retry_at = row[0] if row else 0
            for window, budget in BUDGETS:
                count, oldest = db.execute("SELECT COUNT(*), MIN(ts) FROM attempts WHERE ts > ?", (now-window,)).fetchone()
                if count >= budget:
                    retry_at = max(retry_at, oldest + window + 1)
            # Smooth bursts even when rolling budgets have capacity.
            latest = db.execute("SELECT MAX(ts) FROM attempts").fetchone()[0]
            if latest is not None:
                retry_at = max(retry_at, latest + 1)
            if retry_at > now:
                return retry_at
            db.execute("INSERT INTO attempts VALUES (?)", (now,))
            return None

    def defer(self, until):
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("INSERT INTO cooldown VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET until_ts=MAX(until_ts, excluded.until_ts)", (until,))


def _write_json(path, value):
    temporary = Path(str(path) + ".tmp")
    temporary.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def _get_config(infdb: InfDB):
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    base = Path(infdb.get_config_path(source + ["path", "base"], type="loader"))
    variables = infdb.get_config_value(source + ["data"]) or ["temperature_2m"]
    if isinstance(variables, str):
        variables = [variables]
    if any(not isinstance(v, str) or not v for v in variables) or len(set(variables)) != len(variables):
        raise ValueError("Open-Meteo variables must be unique non-empty strings")
    start = date.fromisoformat(str(infdb.get_config_value(source + ["timing", "start_time"])))
    end = date.fromisoformat(str(infdb.get_config_value(source + ["timing", "end_time"])))
    if start > end:
        raise ValueError("Open-Meteo start date is after end date")
    temporal = infdb.get_config_value(source + ["timing", "temporal"])
    if temporal not in (None, "hourly"):
        raise ValueError("This loader supports hourly data only")
    prefix = infdb.get_config_value(source + ["prefix"])
    config = dict(base=base, work=base / "openmeteo_work", ledger=base / "openmeteo_quota.sqlite",
                  start=start.isoformat(), end=end.isoformat(), variables=list(variables),
                  schema=infdb.get_config_value(source + ["schema"]), prefix=prefix,
                  data_table=infdb.get_config_value(source + ["table_name"]), metadata_table=f"{prefix}_ts_metadata")
    for key in ("schema", "data_table", "metadata_table"):
        if not isinstance(config[key], str) or not config[key] or len(config[key].encode()) > 63:
            raise ValueError(f"Invalid Open-Meteo {key}")
    if config['data_table'] == config['metadata_table']:
        raise ValueError("Open-Meteo data and metadata tables must differ")
    return config


def _selection(config):
    return {key: config[key] for key in ("start", "end", "variables", "schema", "prefix", "data_table", "metadata_table")}


def _setup(infdb: InfDB, config):
    work = config['work']
    (work / 'responses').mkdir(parents=True, exist_ok=True)
    (work / 'imported').mkdir(parents=True, exist_ok=True)
    path = work / 'plan.json'
    if path.exists():
        plan = json.loads(path.read_text())
        if plan['selection'] != _selection(config):
            raise ValueError("Open-Meteo configuration changed; use OVERWRITE (clean old targets before renaming)")
        return
    ags = utils.fetch_scope_ags_from_db(infdb)
    if not ags:
        raise ValueError("Open-Meteo scope selects no municipalities")
    connection = infdb.get_db_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            cursor.execute("""SELECT id,
                ST_Y(ST_Transform(ST_Centroid(geom),4326)),
                ST_X(ST_Transform(ST_Centroid(geom),4326))
                FROM opendata.bkg_vg5000_gem WHERE ags = ANY(%s) ORDER BY id""", (list(ags),))
            locations = [dict(id=str(row[0]), latitude=float(row[1]), longitude=float(row[2])) for row in cursor.fetchall()]
    finally:
        connection.close()
    if not locations or len({p['id'] for p in locations}) != len(locations):
        raise ValueError("Open-Meteo requires nonempty locations with unique IDs")
    if any(not (-90 <= p['latitude'] <= 90 and -180 <= p['longitude'] <= 180) for p in locations):
        raise ValueError("Invalid municipality centroid")
    _write_json(path, dict(selection=_selection(config), locations=locations))


def _jobs(config):
    plan = json.loads((config['work'] / 'plan.json').read_text())
    if plan['selection'] != _selection(config):
        raise ValueError("Open-Meteo selection changed; use OVERWRITE")
    for location in plan['locations']:
        start = date.fromisoformat(config['start'])
        end = date.fromisoformat(config['end'])
        while start <= end:
            stop = min(start + timedelta(days=13), end)
            for offset in range(0, len(config['variables']), 10):
                job = dict(location=location, start=start.isoformat(), end=stop.isoformat(), variables=config['variables'][offset:offset+10])
                job['key'] = hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest()
                yield job
            start = stop + timedelta(days=1)


def _validate_response(data, job):
    if not isinstance(data, dict) or data.get('error'):
        raise ValueError("Open-Meteo returned an error response")
    hourly = data.get('hourly', {})
    timestamps = hourly.get('time', [])
    begin = int(datetime.combine(date.fromisoformat(job['start']), datetime.min.time(), timezone.utc).timestamp())
    hours = (date.fromisoformat(job['end']) - date.fromisoformat(job['start'])).days * 24 + 24
    if timestamps != list(range(begin, begin + hours * 3600, 3600)):
        raise ValueError("Open-Meteo returned an incomplete or unexpected hourly time axis")
    for variable in job['variables']:
        values = hourly.get(variable)
        if not isinstance(values, list) or len(values) != hours:
            raise ValueError(f"Missing/incomplete variable {variable}")
        if not isinstance(data.get('hourly_units', {}).get(variable), str):
            raise ValueError(f"Missing unit for {variable}")
        if any(v is not None and (not isinstance(v, (float, int)) or not math.isfinite(v)) for v in values):
            raise ValueError(f"Invalid values for {variable}")
    for key in ('latitude', 'longitude'):
        if not isinstance(data.get(key), (int, float)) or not math.isfinite(data[key]):
            raise ValueError(f"Missing response {key}")


def _retry_after(response, now):
    value = response.headers.get('Retry-After')
    try:
        delay = float(value)
        return now + max(1, delay)
    except (TypeError, ValueError):
        try:
            return max(now + 1, parsedate_to_datetime(value).timestamp())
        except (TypeError, ValueError, OverflowError):
            # No advertised reset: conservative pause based on the server reason.
            message = response.text.lower()
            delay = 31 * 86400 if 'month' in message else 86400 if 'day' in message or 'daily' in message else 3600
            return now + delay


def _download(infdb:InfDB, config):
    ledger = QuotaLedger(config['ledger'])
    log = infdb.get_worker_logger()
    count = sum(1 for _ in _jobs(config))
    log.info("Open-Meteo plan: %d one-location request chunks (cache hits use no quota)", count)
    with requests.Session() as session:
        # No retry adapter: every network attempt must pass the quota ledger.
        for job in _jobs(config):
            path = config['work'] / 'responses' / (job['key'] + '.json')
            if path.exists():
                _validate_response(json.loads(path.read_text()), job)
                continue
            for attempt in range(ATTEMPTS):
                while True:
                    retry_at = ledger.reserve()
                    if retry_at is None:
                        break
                    delay = retry_at - time.time()
                    if delay > 60:
                        raise QuotaDeferred(retry_at)
                    time.sleep(max(0.05, delay))
                params = dict(latitude=job['location']['latitude'], longitude=job['location']['longitude'],
                              start_date=job['start'], end_date=job['end'], hourly=','.join(job['variables']),
                              timezone='GMT', timeformat='unixtime', wind_speed_unit='ms',
                              temperature_unit='celsius', precipitation_unit='mm')
                try:
                    with session.get(API_URL, params=params, timeout=(15, 120), allow_redirects=False) as response:
                        if response.status_code == 429:
                            until = _retry_after(response, time.time())
                            ledger.defer(until)
                            raise QuotaDeferred(until)
                        if response.status_code >= 500:
                            raise requests.ConnectionError("Open-Meteo server error")
                        if response.status_code != 200:
                            raise ValueError(f"Open-Meteo returned HTTP {response.status_code}: {response.text[:300]}")
                        data = response.json()
                        _validate_response(data, job)
                        _write_json(path, data)
                    break
                except requests.RequestException:
                    if attempt + 1 == ATTEMPTS:
                        raise
                    time.sleep(min(2 ** attempt, 30))


def _clean_database(infdb: InfDB, config):
    connection = infdb.get_db_engine().raw_connection()
    try:
        with connection.cursor() as cursor:
            for name in (config['data_table'], config['metadata_table']):
                cursor.execute(sql.SQL('DROP TABLE IF EXISTS {}.{}').format(sql.Identifier(config['schema']), sql.Identifier(name)))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _prepare_database(infdb: InfDB, config):
    connection = infdb.get_db_engine().raw_connection()
    schema, meta, data = map(sql.Identifier, (config['schema'], config['metadata_table'], config['data_table']))
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(schema))
            cursor.execute(sql.SQL('''CREATE TABLE IF NOT EXISTS {}.{} (
                id SERIAL PRIMARY KEY, name text, decription text, grid_id text,
                type text, resolution text, unit text, changelog integer,
                group_id text, geom geometry, UNIQUE(grid_id, name, type))''').format(schema, meta))
            # Retain the TimescaleDB DDL used by the existing deployment.
            cursor.execute(sql.SQL('''CREATE TABLE IF NOT EXISTS {}.{} (
                ts_metadata_id integer, time timestamptz, value double precision)
                WITH (timescaledb.hypertable, timescaledb.partition_column='time',
                      timescaledb.segmentby='ts_metadata_id')''').format(schema, data))
            for table, label, expression in (
                (meta, 'metadata_name', 'name'), (meta, 'metadata_type', 'type'),
                (meta, 'metadata_resolution', 'resolution'),
                (data, 'data_series_time', 'ts_metadata_id, time'), (data, 'data_value', 'value'),
            ):
                index = 'om_' + hashlib.sha256((config['schema'] + config['metadata_table'] + config['data_table'] + label).encode()).hexdigest()[:24]
                cursor.execute(sql.SQL('CREATE INDEX IF NOT EXISTS {} ON {}.{} ({})').format(sql.Identifier(index), schema, table, sql.SQL(expression)))
            index = 'om_' + hashlib.sha256((config['schema'] + config['metadata_table'] + 'geom').encode()).hexdigest()[:24]
            cursor.execute(sql.SQL('CREATE INDEX IF NOT EXISTS {} ON {}.{} USING GIST (geom)').format(sql.Identifier(index), schema, meta))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _import_job(infdb: InfDB, config, job, response):
    connection = infdb.get_db_engine().raw_connection()
    schema, meta, data = map(sql.Identifier, (config['schema'], config['metadata_table'], config['data_table']))
    timestamps = response['hourly']['time']
    try:
        with connection.cursor() as cursor:
            for variable in job['variables']:
                cursor.execute(sql.SQL('''INSERT INTO {}.{}
                    (name,decription,grid_id,type,resolution,unit,changelog,group_id,geom)
                    VALUES (%s,%s,%s,%s,%s,%s,0,'openmeteo',ST_SetSRID(ST_MakePoint(%s,%s),4326))
                    ON CONFLICT(grid_id,name,type) DO UPDATE SET
                        decription=EXCLUDED.decription, resolution=EXCLUDED.resolution,
                        unit=EXCLUDED.unit, geom=EXCLUDED.geom RETURNING id''').format(schema, meta),
                    (f"{config['prefix']}_hourly_{variable}", variable.replace('_',' ').title() + ' from Open-Meteo, hourly',
                     job['location']['id'], f'measurement:{variable}', '1 hour', response['hourly_units'][variable],
                     response['longitude'], response['latitude']))
                metadata_id = cursor.fetchone()[0]
                # A commit followed by a crash before the local marker is safe:
                # replay deletes just this series/time window before inserting.
                cursor.execute(sql.SQL('DELETE FROM {}.{} WHERE ts_metadata_id=%s AND time >= to_timestamp(%s) AND time < to_timestamp(%s)').format(schema,data),
                               (metadata_id, timestamps[0], timestamps[-1] + 3600))
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                for stamp, value in zip(timestamps, response['hourly'][variable], strict=True):
                    writer.writerow((metadata_id, datetime.fromtimestamp(stamp,timezone.utc).isoformat(), value))
                buffer.seek(0)
                cursor.copy_expert(sql.SQL('COPY {}.{} (ts_metadata_id,time,value) FROM STDIN WITH (FORMAT csv)').format(schema,data).as_string(cursor), buffer)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _import(infdb: InfDB, config):
    ready = config['work'] / 'database_ready.json'
    if not ready.exists():
        if any((config['work'] / 'imported').iterdir()):
            raise ValueError("Database initialization marker missing; use OVERWRITE")
        _clean_database(infdb, config)
        _prepare_database(infdb, config)
        _write_json(ready, {'ready': True})
    for job in _jobs(config):
        marker = config['work'] / 'imported' / job['key']
        if marker.exists():
            continue
        response = json.loads((config['work'] / 'responses' / (job['key'] + '.json')).read_text())
        _validate_response(response, job)
        _import_job(infdb, config, job, response)
        _write_json(marker, {'committed': True})


def load(infdb: InfDB) -> bool:
    """Download and import municipality-centroid hourly series, with quota pauses.

    Quota state is intentionally outside disposable work and
    survives CLEAN/OVERWRITE. Calls from unrelated clients/IP sharers are unknown.
    """
    if not utils.if_active(LOADER_NAME, infdb):
        return True
    import fcntl
    config = _get_config(infdb)
    config['base'].mkdir(parents=True, exist_ok=True)
    with (config['base'] / 'openmeteo.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another Open-Meteo loader is using this base path")
        options = utils.get_import_options(infdb, LOADER_NAME)
        config['work'].mkdir(parents=True, exist_ok=True)
        state_path = config['work'] / 'import_state.json'
        state = ImportState(path=state_path, loader=LOADER_NAME)
        if options.mode in (ImportMode.CLEAN, ImportMode.OVERWRITE):
            _clean_database(infdb, config)
            shutil.rmtree(config['work'])
            if options.mode == ImportMode.CLEAN:
                return True
            config['work'].mkdir(parents=True, exist_ok=True)
            state = ImportState(path=state_path, loader=LOADER_NAME)
        # Validate selection before any completed-stage shortcuts.
        if (config['work'] / 'plan.json').exists():
            plan = json.loads((config['work'] / 'plan.json').read_text())
            if plan['selection'] != _selection(config):
                raise ValueError("Open-Meteo configuration changed; use OVERWRITE")
        elif state.state.get('stages'):
            raise ValueError("Open-Meteo plan is missing; use OVERWRITE")
        for stage, fn, resumable in (
            (ImportStage.SETUP, lambda: _setup(infdb, config), False),
            (ImportStage.DOWNLOAD, lambda: _download(infdb, config), True),
            # No MODIFY: response chunks are already ready for COPY.
            (ImportStage.IMPORT, lambda: _import(infdb, config), True),
        ):
            utils.execute_stage(stage=stage, state=state, options=options, infdb=infdb,
                                fn=fn, resumable=resumable)
        infdb.get_worker_logger().info("Open-Meteo data loaded successfully.")
        return True
