import os

import numpy as np
import pandas as pd

# entise package has to type stubs
from entise.core.generator import Generator  # type: ignore
from entise.io.storage import PostgresTimescaleStorage, StorageConfig  # type: ignore
from pyinfdb import InfDB
from pyinfdb.checks import run_checks

from src import heating_season, refurbishment, tabula_handling, timedata, ventilation_gains

# Parameters
construction_year_col = "construction_year"
default_cooling_setpoint = 24.0  # °C, used when the config has no cooling_setpoint


class SeasonalGenerator(Generator):
    """EnTiSe generator that drops heating loads outside the configured heating season (#156)."""

    def __init__(self, season):
        super().__init__()
        self.season = season

    def _process_object(self, obj, data):
        return heating_season.mask_heating(super()._process_object(obj, data), self.season)


def main():
    # Load InfDB handler
    infdbhandler = InfDB(tool_name="ro-heat", config_path="configs/config-ro-heat.yml")
    ags = infdbhandler.get_env_variable("AGS")

    # Database connection
    infdbclient_citydb = infdbhandler.connect()

    # Logger setup
    infdblog = infdbhandler.get_logger()

    # Start message
    infdblog.info(f"Starting {infdbhandler.get_toolname()} tool")
    infdblog.info("AGS environment variable: %s", ags)

    # Setup database engine
    engine = infdbclient_citydb.get_db_engine()

    # Get configuration values
    input_schema = os.getenv("INFDB_BUILDINGS_SCHEMA") or infdbhandler.get_config_value(
        ["ro-heat", "data", "input", "schema"]
    )
    opendata_schema = os.getenv("INFDB_OPENDATA_SCHEMA", "opendata")
    output_schema = os.getenv("INFDB_RO_HEAT_SCHEMA") or infdbhandler.get_config_value(
        ["ro-heat", "data", "output", "schema"]
    )
    simulation_year = int(
        os.getenv("INFDB_SIMULATION_YEAR")
        or infdbhandler.get_config_value(["ro-heat", "data", "input", "simulation_year"])
    )
    refurbishment_config = infdbhandler.get_config_value(["ro-heat", "data", "refurbishment"])
    method = infdbhandler.get_config_value(["ro-heat", "data", "input", "method"])
    random_seed = infdbhandler.get_config_value(["ro-heat", "data", "input", "random_seed"])
    heating_setpoint = infdbhandler.get_config_value(["ro-heat", "data", "input", "heating_setpoint"])
    cooling_setpoint = infdbhandler.get_config_value(["ro-heat", "data", "input", "cooling_setpoint"])
    if cooling_setpoint is None:
        cooling_setpoint = default_cooling_setpoint
    season = heating_season.parse_season(
        infdbhandler.get_config_value(["ro-heat", "data", "input", "heating_season_start"]),
        infdbhandler.get_config_value(["ro-heat", "data", "input", "heating_season_end"]),
    )
    heated_area_ratio = infdbhandler.get_config_value(["ro-heat", "data", "input", "Heated_Area_Ratio"])
    air_change_rate = infdbhandler.get_config_value(["ro-heat", "data", "input", "air_change_rate"])
    internal_gains = infdbhandler.get_config_value(["ro-heat", "data", "input", "internal_gains"])
    rng = np.random.default_rng(seed=random_seed)

    check_params = {"ags": ags, "input_schema": input_schema, "output_schema": output_schema}

    try:
        # Create shared schema, tables and views (coordinated across parallel AGS workers)
        infdbclient_citydb.execute_sql_file(
            os.path.join("sql", "00_initialization.sql"),
            {"output_schema": output_schema, "method": method, "input_schema": input_schema},
        )
        infdblog.info(f"output schema: {output_schema} initialized successfully")

        # Get building data from database
        full_path = os.path.join("sql", "01_get_building_surface_data.sql")
        format_params = {
            "ags": ags,
            "input_schema": input_schema,
            "opendata_schema": opendata_schema,
        }
        buildings = infdbclient_citydb.get_pandas_sqlfile(full_path, format_params=format_params)

        # Optional: restrict the calculation to buildings whose postcode (PLZ) is listed
        # in the config. postcode is stored as an integer, so compare numerically.
        store_plz = (infdbhandler.get_config_value(["ro-heat", "data", "storage"]) or {}).get("store_plz")
        if store_plz:
            plz_set = {int(p) for p in store_plz}
            buildings = buildings[buildings["postcode"].isin(plz_set)].reset_index(drop=True)
            infdblog.info(f"Filtered to {len(buildings)} buildings in PLZ {sorted(plz_set)}")

        if len(buildings) == 0:
            infdblog.warning(f"No buildings found for AGS {ags}. Returning without result")
            # No result is itself a data-quality problem, so the checks still run.
            run_checks(infdbclient_citydb, check_params, infdblog)
            return

        infdblog.info(f"Loaded {len(buildings)} buildings from the database.")

        # Sample construction years for buildings
        buildings[construction_year_col] = refurbishment.sample_construction_year(
            buildings, simulation_year, construction_year_col, rng
        )

        # Sample refurbishment status for buildings
        infdblog.info("Starting refurbishment simulation")
        refurbishment_simulation_parameters = {
            n: {
                "distribution": lambda gen, parameters: gen.normal(**parameters),
                "distribution_parameters": {"loc": i["lifespan_mean"], "scale": i["lifespan_spread"]},
            }
            for n, i in refurbishment_config.items()
        }
        refurbed_df = refurbishment.simulate_refurbishment(
            buildings,
            simulation_year,
            refurbishment_simulation_parameters,
            rng,
            age_column=construction_year_col,
        )
        refurbishment_quotas = {n: {"refurbed_fraction": i["quota"]} for n, i in refurbishment_config.items()}
        infdblog.debug("Refurbishment simulation completed")

        # Harmonize refurbishment status with quotas
        infdblog.info("Starting harmonization with refurbishment quotas")
        harmonized_df = refurbishment.harmonize_with_quota(
            refurbed_df,
            refurbishment_quotas,
            rng,
            infdblog,
            age_column=construction_year_col,
        )
        infdblog.debug("Harmonization with refurbishment quotas completed")

        infdblog.info("Writing harmonized refurbishment data to database")
        harmonized_df.to_sql(
            f"temp_buildings_refurbished_status_{ags}",
            engine,
            if_exists="replace",
            schema=output_schema,
            method="multi",
            index=False,
            index_label="building_objectid",
        )
        format_params_output_schema = {
            "output_schema": output_schema,
            "opendata_schema": opendata_schema,
            "ags": ags,
            "tool_name": infdbhandler.get_toolname(),
            "process_id": os.getpid(),
        }
        infdbclient_citydb.execute_sql_file(
            os.path.join("sql", "upsert_buildings_refurbished_status.sql"), format_params_output_schema
        )

        # Calculate R & C values by constructing building elements
        infdblog.info("Starting construction of building elements")

        full_path = os.path.join("sql", "02_get_tabula_elements.sql")
        tabula_elements = infdbclient_citydb.get_pandas_sqlfile(full_path, format_params=format_params_output_schema)
        infdblog.debug(f"Loaded {len(tabula_elements)} building elements from the database.")
        tabula_structure = tabula_handling.create_tabula_structure(tabula_elements)
        infdblog.debug("Tabula structure created")

        harmonized_df[["resistance", "capacitance"]] = harmonized_df.apply(
            lambda row: tabula_handling.calculate_rc_values(tabula_structure, row, heated_area_ratio),
            axis=1,
            result_type="expand",
        )
        infdblog.debug("Done with construction of building elements")

        infdblog.info("Writing R & C values")
        rc_values = harmonized_df[["building_objectid", "resistance", "capacitance"]]
        rc_values.to_sql(
            f"temp_buildings_rc_{ags}",
            con=engine,
            if_exists="replace",
            schema=output_schema,
            method="multi",
            index=False,
            index_label="building_objectid",
        )
        infdbclient_citydb.execute_sql_file(os.path.join("sql", "upsert_buildings_rc.sql"), format_params_output_schema)
        infdblog.debug("Done writing R & C values")

        # Start heat demand calculation
        infdblog.info(f"Running heat demand calculation with method {method}")
        start_time = f"{simulation_year}-01-01"
        end_time = f"{simulation_year + 1}-01-01"

        if method == "1R0C_internal":
            format_params = {
                "output_schema": output_schema,
                "ags": ags,
                "start_time": start_time,
                "end_time": end_time,
                "temp_in": heating_setpoint,
                "heating_season": heating_season.sql_condition(season, "ts.time"),
                "tool_name": infdbhandler.get_toolname(),
                "process_id": os.getpid(),
            }
            infdbclient_citydb.execute_sql_file(
                os.path.join("sql", "03_heat-demand-r.sql"),
                format_params={**format_params, "input_schema": input_schema, "opendata_schema": opendata_schema},
            )

            # Summary
            # # TODO: Adapt output format to EnTiSe format
            # sql = f"CREATE TABLE IF NOT EXISTS {output_schema};"
            # infdbclient_citydb.execute_query(sql)

        elif method == "1R1C" or method == "1R0C":
            bld2ts = timedata.get_bld2ts(database_connection=engine, ags=ags, basedata_schema=input_schema)

            all_ts_df = timedata.get_all_timeseries_data(
                database_connection=engine,
                start=pd.Timestamp(start_time),
                end=pd.Timestamp(end_time),
                ags=ags,
                basedata_schema=input_schema,
                opendata_schema=opendata_schema,
            )
            all_ts_df.index.name = "datetime"
            all_ts_df.rename(columns={"value": "air_temperature[C]"}, inplace=True)
            data = {x: y.sort_index().reset_index() for x, y in all_ts_df.groupby("ts_metadata_id")}

            # Preparation for EnTiSe
            entise_input = rc_values.reset_index().rename(columns={"building_objectid": "id"})
            entise_input = entise_input.rename(
                columns={"resistance": "resistance[K W-1]", "capacitance": "capacitance[J K-1]"}, errors=True
            )
            entise_input["hvac"] = method
            entise_input["min_temperature[C]"] = heating_setpoint
            entise_input["max_temperature[C]"] = cooling_setpoint
            entise_input["init_temperature[C]"] = heating_setpoint
            entise_input["gains_solar"] = 0.0
            # Ventilation and internal gains according to TABULA/DIN EN 12831 (#158)
            ventilation_gains.add_ventilation_and_gains(entise_input, harmonized_df, air_change_rate, internal_gains)

            entise_input = entise_input.merge(
                bld2ts[["bld_objectid", "ts_metadata_id"]].rename(columns={"ts_metadata_id": "weather"}),
                left_on="id",
                right_on="bld_objectid",
                how="left",
            ).drop(columns=["bld_objectid"])

            # Initialize the generator
            # Outside the heating season the heating load is set to zero before storing and summarising
            gen = Generator() if season is None else SeasonalGenerator(season)
            gen.add_objects(entise_input)

            # Storage configuration: ro-heat injects the domain-specific mapping
            # (output columns -> series names, target schema, units) and hands the
            # engine to EnTiSe. EnTiSe then both calculates the time series and streams
            # them straight into the database, without returning the bulk data here.
            storage_cfg = infdbhandler.get_config_value(["ro-heat", "data", "storage"])
            store_timeseries = storage_cfg.get("store_timeseries", True)

            if store_timeseries:
                storage_config = StorageConfig.from_dict(
                    {
                        "schema": output_schema,
                        "ts_type": storage_cfg["ts_type"],
                        "source": storage_cfg.get("source", infdbhandler.get_toolname()),
                        "data_table": storage_cfg.get("data_table", "entise_ts_data"),
                        "metadata_table": storage_cfg.get("metadata_table", "entise_ts_metadata"),
                        "index_name": storage_cfg.get("index_name", "entise_ts_data_idx"),
                        "stream_chunk_size": storage_cfg.get("stream_chunk_size", 500),
                        "series": storage_cfg["series"],
                    }
                )
                storage = PostgresTimescaleStorage(engine, storage_config)

                # EnTiSe computes in chunks and streams each chunk to the database,
                # keeping memory bounded and building the index once at the end.
                summary, _ = gen.generate(data, workers=os.cpu_count(), storage=storage)
            else:
                infdblog.info("store_timeseries is false; computing summary only (time series not stored).")
                summary, _ = gen.generate(data, workers=os.cpu_count())

            # Summary
            summary.index.name = "building_objectid"
            summary.to_sql(
                f"temp_entise_summary_{ags}",
                con=engine,
                if_exists="replace",
                schema=output_schema,
                index=True,
                method="multi",
            )
            infdbclient_citydb.execute_sql_file(
                os.path.join("sql", "upsert_entise_summary.sql"), format_params_output_schema
            )

            infdblog.info(summary.head())
        else:
            raise ValueError("Method must be 1R0C or 1R1C")

        # Rounded views for display; the tables keep full precision (#137)
        infdbclient_citydb.execute_sql_file(
            os.path.join("sql", "04_output_views.sql"), {"output_schema": output_schema}
        )

        # Read-only data-quality checks, only when SILENT_CHECKS=on
        run_checks(infdbclient_citydb, check_params, infdblog)

    except Exception as e:
        infdblog.exception("Error while running ro-heat tool")
        infdbhandler.stop_logger()
        raise e


if __name__ == "__main__":
    main()
