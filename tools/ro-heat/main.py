import os

import numpy as np
import pandas as pd

# entise package has to type stubs
from entise.core.generator import Generator  # type: ignore
from entise.io.storage import PostgresTimescaleStorage, StorageConfig  # type: ignore
from pyinfdb import InfDB
from pyinfdb.output_precision import OUTPUT_DECIMAL_PLACES
from pyinfdb.tool_dependencies import preflight_tool

from src import (
    heat_balance,
    heating_season,
    iso13790,
    refurbishment,
    shared_walls,
    tabula_data,
    tabula_handling,
    timedata,
    window_weather,
    windows,
)

# Parameters
construction_year_col = "construction_year"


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
    input_schema = infdbhandler.get_config_value(["ro-heat", "data", "input", "schema"])
    output_schema = infdbhandler.get_config_value(["ro-heat", "data", "output", "schema"])
    simulation_year = infdbhandler.get_config_value(["ro-heat", "data", "input", "simulation_year"])
    refurbishment_config = infdbhandler.get_config_value(["ro-heat", "data", "refurbishment"])
    method = infdbhandler.get_config_value(["ro-heat", "data", "input", "method"])
    random_seed = infdbhandler.get_config_value(["ro-heat", "data", "input", "random_seed"])
    heating_setpoint = infdbhandler.get_config_value(["ro-heat", "data", "input", "heating_setpoint"])
    heated_area_ratio = infdbhandler.get_config_value(["ro-heat", "data", "input", "Heated_Area_Ratio"])
    window_config = infdbhandler.get_config_value(["ro-heat", "data", "input", "window_model"]) or {}
    window_enabled = window_config.get("enabled", False)

    heating_season_config = infdbhandler.get_config_value(["ro-heat", "data", "input", "heating_season"]) or {}

    heat_balance_config = infdbhandler.get_config_value(["ro-heat", "data", "input", "heat_balance"]) or {}
    heat_balance_enabled = heat_balance.is_heat_balance_enabled(heat_balance_config)
    rng = np.random.default_rng(seed=random_seed)

    try:
        # The configured EnTiSe 1R0C drops latitude/longitude before selecting
        # solar gains. 5R1C adds separate ISO aperture/sky corrections (#113).
        if window_enabled and method != "1R1C":
            raise ValueError("window_model currently requires method 1R1C")
        orientation_source = window_config.get("orientation_source", "lod2")
        if window_enabled and orientation_source not in ("lod2", "cardinal"):
            raise ValueError("window_model.orientation_source must be lod2 or cardinal")

        basedata_schema = infdbclient_citydb.prepare_source_views(
            ["buildings", "building_surface_area", "bld2ts"], ags, input_schema
        )
        # Get building data from database
        full_path = os.path.join("sql", "01_get_building_surface_data.sql")
        format_params = {
            "ags": ags,
            "input_schema": basedata_schema,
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
            return

        central_tabula = infdbclient_citydb.execute_query(
            "SELECT to_regclass(%s) IS NOT NULL", (f"{input_schema}.tabula_elements",)
        )[0][0]
        raw_tabula = [] if central_tabula else ["tabula_type_elements", "tabula_layers", "tabula_materials"]
        opendata_schema = infdbclient_citydb.prepare_source_views(
            raw_tabula + ["openmeteo_ts_metadata", "openmeteo_ts_data"], ags
        )
        preflight_tool(
            infdbhandler,
            ags,
            db=infdbclient_citydb,
            schema_bindings={
                input_schema: basedata_schema,
                "basedata": basedata_schema,
                "opendata": opendata_schema,
                "tabula_elements": None,
            },
            tabula_catalogue_schema=input_schema if central_tabula else None,
        )
        tabula_elements = tabula_data.load_tabula_elements(
            infdbclient_citydb, input_schema, infdblog, opendata_schema=opendata_schema
        )
        # Create shared schema, tables and views (coordinated across parallel AGS workers)
        infdbclient_citydb.execute_sql_file(
            os.path.join("sql", "00_initialization.sql"), {"output_schema": output_schema, "method": method}
        )
        infdblog.info(f"output schema: {output_schema} initialized successfully")

        source_connection = infdbclient_citydb.conn if "pg_temp" in (basedata_schema, opendata_schema) else engine

        infdblog.info(f"Loaded {len(buildings)} buildings from the database.")

        if heat_balance_enabled:
            building_heat_balance = buildings[["building_objectid"]].copy()
            building_heat_balance[["ventilation", "internal_gains"]] = buildings.apply(
                lambda row: heat_balance.calculate_heat_balance_coefficients(
                    row, heated_area_ratio, heat_balance_config
                ),
                axis=1,
                result_type="expand",
            )

        if window_enabled:
            wall_faces = None
            if orientation_source == "lod2":
                wall_faces = infdbclient_citydb.get_pandas_sqlfile(
                    os.path.join("sql", "04_get_window_wall_faces.sql"),
                    format_params={
                        "ags": ags,
                        "opendata_schema": infdbclient_citydb.prepare_source_views(["building_surface"], ags),
                    },
                )
            window_frame = windows.to_entise_windows(
                windows.build_window_dataframe(
                    buildings,
                    wall_faces,
                    g_value=window_config.get("g_value", 0.6),
                    shading=window_config.get("shading", 0.9),
                    frame_fraction=window_config.get("frame_fraction", 0.2),
                )
            )

        shared_wall_config = infdbhandler.get_config_value(["ro-heat", "data", "input", "shared_walls"]) or {}
        shared_wall_params = shared_walls.get_query_parameters(shared_wall_config, ags)
        if shared_wall_params is not None:
            wall_flags = infdbclient_citydb.get_pandas_sqlfile(
                os.path.join("sql", "01_get_shared_wall_surfaces.sql"), format_params=shared_wall_params
            )
            buildings = shared_walls.apply_shared_walls(buildings, wall_flags)
            infdblog.info("Detected %s shared WallSurfaces", int(wall_flags["is_shared"].sum()))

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
            "output_decimal_places": OUTPUT_DECIMAL_PLACES,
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

        infdblog.debug(f"Loaded {len(tabula_elements)} building elements from the database.")
        if method == "5R1C":
            tabula_structure = tabula_handling.create_tabula_structure(tabula_elements, specific_heat_unit="kJ")
        else:
            tabula_structure = tabula_handling.create_tabula_structure(tabula_elements)
        infdblog.debug("Tabula structure created")

        if method == "5R1C":
            iso_config = infdbhandler.get_config_value(["ro-heat", "data", "input", "iso13790"]) or {}
            iso_parameters = harmonized_df.apply(
                lambda row: iso13790.calculate_parameters(
                    tabula_structure,
                    row,
                    heated_area_ratio,
                    iso_config.get("air_change_rate", 0.5),
                    ground_temperature_factor=iso_config.get("ground_temperature_factor", 0.5),
                ),
                axis=1,
                result_type="expand",
            )
            iso_parameters["building_objectid"] = harmonized_df["building_objectid"]
            # Store the equivalent transmission R and mass C in the existing RC table.
            harmonized_df["resistance"] = 1.0 / (
                iso_parameters["H_tr_w"] + 1.0 / (1.0 / iso_parameters["H_tr_em"] + 1.0 / iso_parameters["H_tr_ms"])
            )
            harmonized_df["capacitance"] = iso_parameters["C_m"]
        else:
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
        start_time, end_time = timedata.get_simulation_period(simulation_year)

        all_ts_df = None
        heating_masks = None
        if heating_season_config.get("mode", "disabled") != "disabled":
            all_ts_df = timedata.get_all_timeseries_data(
                source_connection,
                pd.Timestamp(start_time),
                pd.Timestamp(end_time),
                ags,
                opendata_schema=opendata_schema,
                basedata_schema=basedata_schema,
            )
            heating_masks = heating_season.get_heating_masks(all_ts_df, heating_season_config)

        if method == "1R0C_internal":
            season_table = f"temp_heating_season_{ags}"
            season_join = ""
            heating_temperature = "ts.value"
            if heating_masks is not None:
                heating_masks.to_sql(
                    season_table,
                    engine,
                    if_exists="replace",
                    schema=output_schema,
                    method="multi",
                    chunksize=10000,
                    index=False,
                )
                season_join = (
                    f"JOIN {output_schema}.{season_table} AS season "
                    "ON season.ts_metadata_id = ts.ts_metadata_id AND season.time = ts.time"
                )
                heating_temperature = f"CASE WHEN season.heating_enabled THEN ts.value ELSE {heating_setpoint} END"

            sql_file = "03_heat-demand-r.sql"
            if heat_balance_enabled:
                # Stage the same per-building coefficients that are passed to EnTiSe.
                building_heat_balance.to_sql(
                    f"temp_heat_balance_{ags}",
                    engine,
                    if_exists="replace",
                    schema=output_schema,
                    method="multi",
                    index=False,
                )
                sql_file = "03_heat-demand-r-heat-balance.sql"
            format_params = {
                "output_schema": output_schema,
                "opendata_schema": opendata_schema,
                "basedata_schema": basedata_schema,
                "ags": ags,
                "start_time": start_time,
                "end_time": end_time,
                "temp_in": heating_setpoint,
                "output_decimal_places": OUTPUT_DECIMAL_PLACES,
                "heating_season_join": season_join,
                "heating_temperature": heating_temperature,
                "tool_name": infdbhandler.get_toolname(),
                "process_id": os.getpid(),
            }
            try:
                infdbclient_citydb.execute_sql_file(os.path.join("sql", sql_file), format_params=format_params)
            finally:
                if heating_masks is not None:
                    infdbclient_citydb.execute_query(f"DROP TABLE {output_schema}.{season_table}")

            # Summary
            # # TODO: Adapt output format to EnTiSe format
            # sql = f"CREATE TABLE IF NOT EXISTS {output_schema};"
            # infdbclient_citydb.execute_query(sql)

        elif method == "1R1C" or method == "1R0C" or method == "5R1C":
            bld2ts = timedata.get_bld2ts(
                database_connection=source_connection, ags=ags, basedata_schema=basedata_schema
            )

            if window_enabled:
                weather_start = pd.Timestamp(start_time, tz="UTC")
                weather_end = pd.Timestamp(f"{simulation_year + 1}-01-01", tz="UTC")
                weather_rows = timedata.get_window_weather(
                    source_connection,
                    weather_start,
                    weather_end,
                    ags,
                    opendata_schema=opendata_schema,
                    basedata_schema=basedata_schema,
                )
                weather_objects, data = window_weather.prepare_weather(
                    weather_rows, bld2ts, buildings["building_objectid"], weather_start, weather_end
                )
                data["windows"] = window_frame
            else:
                all_ts_df = timedata.get_all_timeseries_data(
                    database_connection=source_connection,
                    start=pd.Timestamp(start_time),
                    end=pd.Timestamp(end_time),
                    ags=ags,
                    opendata_schema=opendata_schema,
                    basedata_schema=basedata_schema,
                )
                all_ts_df.index.name = "datetime"
                all_ts_df.rename(columns={"value": "air_temperature[C]"}, inplace=True)
                data = {x: y.sort_index().reset_index() for x, y in all_ts_df.groupby("ts_metadata_id")}

            # Preparation for EnTiSe
            if method == "5R1C":
                entise_input = iso13790.to_entise_input(iso_parameters)
                entise_input["gains_solar[W]"] = 0.0
                entise_input["gains_internal[W]"] = 0.0
            else:
                entise_input = rc_values.reset_index().rename(columns={"building_objectid": "id"})
                entise_input = entise_input.rename(
                    columns={"resistance": "resistance[K W-1]", "capacitance": "capacitance[J K-1]"}, errors=True
                )
                if not window_enabled:
                    entise_input["gains_solar[W]"] = 0.0
                entise_input["ventilation[W K-1]"] = 0.0
            entise_input["hvac"] = method
            entise_input["min_temperature[C]"] = heating_setpoint
            entise_input["max_temperature[C]"] = 24.0
            entise_input["init_temperature[C]"] = heating_setpoint
            if heat_balance_enabled:
                coefficients = building_heat_balance.set_index("building_objectid")
                if method == "5R1C":
                    if heat_balance_config.get("ventilation", {}).get("enabled", False):
                        entise_input["H_ve[W K-1]"] = entise_input["id"].map(coefficients["ventilation"])
                else:
                    entise_input["ventilation[W K-1]"] = entise_input["id"].map(coefficients["ventilation"])
                entise_input["gains_internal[W]"] = entise_input["id"].map(coefficients["internal_gains"])
            elif method != "5R1C":
                entise_input["gains_internal[W]"] = 0.0

            if window_enabled:
                entise_input = entise_input.merge(weather_objects, on="id", validate="one_to_one")
                entise_input["windows"] = "windows"
            else:
                entise_input = entise_input.merge(
                    bld2ts[["bld_objectid", "ts_metadata_id"]].rename(columns={"ts_metadata_id": "weather"}),
                    left_on="id",
                    right_on="bld_objectid",
                    how="left",
                ).drop(columns=["bld_objectid"])

            # Initialize the generator
            if heating_masks is None:
                gen = Generator(raise_on_error=True) if window_enabled else Generator()
            else:
                from src.seasonal_generator import SeasonalGenerator

                masks = {
                    key: group.set_index("time")["heating_enabled"]
                    for key, group in heating_masks.groupby("ts_metadata_id")
                }
                gen = SeasonalGenerator(masks)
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
            raise ValueError("Method must be 1R0C_internal, 1R0C, 1R1C or 5R1C")

    except Exception as e:
        infdblog.exception("Error while running ro-heat tool")
        infdbclient_citydb.close()
        infdbhandler.stop_logger()
        raise e


if __name__ == "__main__":
    main()
