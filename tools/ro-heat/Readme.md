# Estimate residential heating and cooling demands

## Prequires
- Docker
- Have database set up with Open Data

## Configuration
The configuration can be done via [configs/config-ro-heat.yml](configs/config-ro-heat.yml)

Under `ro-heat.data.input.heat_balance`, ventilation and internal gains can be
enabled independently with their `enabled` switches. Both default to `false`
so existing calculations keep their previous heat balance. When enabled,
the defaults are 0.5 air changes per hour, 0.33 Wh/(m³ K) volumetric air heat
capacity, and 3 W/m² constant sensible internal gains (TABULA).

The available `floor_area` is a footprint in m², not a reference floor area.
RO-Heat estimates reference area as `floor_area * floor_number * Heated_Area_Ratio`
and heated volume as `floor_area * height * Heated_Area_Ratio`; `height` is the
total building height in metres. These estimates include neither measured
net floor area nor net air volume. Volume must not be multiplied by storeys again.
The existing window-area assumption and envelope R/C calculation are unchanged.

Ventilation adds `H_ve = air_heat_capacity_wh_per_m3_k * air_changes_per_hour * volume`
in W/K in parallel to envelope conductance `1/R`. Internal gains add
`watts_per_m2 * reference_area` in W as a heat source. EnTiSe receives these
through `ventilation[W K-1]` and `gains_internal[W]`; the internal SQL method
uses `max(0, (1/R + H_ve) * (T_in - T_out) - gains)` per hourly weather sample.
Enabled terms require finite, positive geometry; invalid values stop the run
instead of silently dropping losses or gains.

```yaml
ro-heat:
    config-infdb: "config-infdb.yml" # only filename - change path in ".env" file "CONFIG_INFDB_PATH"
    logging:
        path: "ro-heat.log"
        level: "INFO" # ERROR, WARNING, INFO, DEBUG
    hosts:
        infdb:
            user: None
            password: None
            db: None
            host: None
            exposed_port: None
            epsg: None # 3035 (Europe)
        timescaledb:
            user: None
            password: None
            db: None
            host: None
            exposed_port: None
    data:
        input_schema: opendata
        output_schema: ro_heat
```
**Hint:** In case you move the infdb-import source folder outside of the folder tools in repo or want to change the location where the downloaded data is stored, the paths to data and to configs folder need to be defined in [.env](.env)
```bash
    CONFIG_INFDB_PATH=../infdb/configs  # Change if you moved the "configs" folder
```

Once you adjusted the configuration files with the command above, you need to finally start the infDB-loader and start importing:

## Heating season

Set `ro-heat.data.input.heating_season` in `configs/config-ro-heat.yml`.
The default `mode: disabled` (also used when the block is missing) keeps the
existing results. Choose one of these modes:

```yaml
ro-heat:
    data:
        input:
            heating_season:
                mode: date_window
                start: "10-01"
                end: "04-30"
```

`date_window` uses annual `MM-DD` boundaries, including every hour of both
boundary days. A start later than the end wraps across New Year; this example
allows heating from 1 October through 30 April. February 29 is supported in
leap years. Equal boundaries allow only that calendar day.

Alternatively, use a daily mean outdoor temperature limit (Heizgrenztemperatur):

```yaml
ro-heat:
    data:
        input:
            heating_season:
                mode: temperature
                limit_temperature: 15.0
```

`temperature` allows heating only when the daily mean is **below** the limit
in °C; at or above the limit the whole day's heating load is zero. The mean is
calculated separately for each weather series from all available hourly samples,
before selecting cold hours. Calendar days use the weather timestamps' timezone
without conversion; missing hours are not filled. Non-finite temperatures are
rejected in temperature mode. The default window is `10-01`–`04-30`, and the
default temperature limit is `15.0`; only the selected mode's settings apply.

The same weather mask applies to `1R0C_internal`, `1R0C` and `1R1C`. SQL annual
heating demand and peak load include zeros outside the season. EnTiSe heating
loads are masked before streaming to storage and before collecting the annual
heating demand and maximum load, including when `store_timeseries: false`.
This is a demand postprocessing option: indoor temperatures and cooling outputs
are retained from the original simulation, without simulating an HVAC shutdown.

## Calculcate RC and heat
RO-Heat reads the shared `tabula_elements` catalogue from `data.input.schema`
(normally `basedata`), produced once for all AGS by `infdb-basedata-buildings`.
If the catalogue is missing, it uses the original join of the three `opendata`
TABULA tables. Both paths supply raw TABULA units, including specific heat
capacity in kJ/(kg K), to `tabula_handling.py`. EUReCA objects and R/C values
are still calculated in that adapter for each process.

From the root project folder you can start the processor by executing these commands via bash:
```bash
    # on linux and macos
    docker compose -f tools/ro-heat/compose.yml up 

    # on windows
```

## Source Code
- `main.py`: Entry point for running ro-heat.
- `src`: Contains the source code.
- `sql`: Contains SQL scripts.

## RC coefficient units

TABULA material `heat_capac` is in kJ/(kg·K). `create_tabula_structure()`
converts it once to J/(kg·K) for EUReCA; direct EUReCA `Material` inputs
remain in SI units. Construction `k_int` is in J/(m²·K).
The exported `ro_heat.buildings_rc` coefficients are resistance in K/W
and capacitance in J/K, matching the EnTiSe inputs.

After applying the specific-heat conversion fix, rerun RO-Heat for all
affected regions to regenerate existing RC coefficients and any dependent
1R1C profiles or exports. Do not multiply stored capacitances by 1,000:
the construction calculation depends on specific heat nonlinearly.
The R-only `1R0C_internal` calculation is unaffected by this conversion.

Run the focused regression tests from the repository root:
`python -m unittest discover -s tools/ro-heat/tests -v` (requires pandas and numpy).

## Shared annual output for linear heat density
All three calculation methods write `annual_heating_demand`: heating energy in
`heating:demand[kWh]` and peak heating power `pmax` in W. EnTiSe also keeps its
native heating/cooling summary in Wh/W; only annual heating **energy** is divided
by 1000 when publishing the common interface. The two summaries are updated in
one transaction, with a changelog entry for the common result.

Existing EnTiSe databases gain the annual table during initialization. Recompute
ro-heat for affected regions and subsequently linear-heat-density. Old native
summaries are not automatically copied because they do not record simulation
year or calculation age. Recomputed buildings replace previous annual results
(including zero demand); buildings excluded by the AGS/PLZ filter are unchanged.
Use a consistent simulation year when combining partial runs.

The SQL integration tests need a locally available PostGIS image and Docker:
```bash
INFDB_SQL_TEST_IMAGE=postgis/postgis:17-3.5 python -B -m unittest discover -s tools/ro-heat/tests -p test_entise_lhd_sql.py -v
```
The fixture creates and removes its own disposable container without network,
host ports or persistent database volumes. It executes the actual ro-heat and
linear-heat-density SQL; it does not run the EnTiSe thermal model.

## ISO 13790 (5R1C)
Select `ro-heat.data.input.method: 5R1C` in the configuration to estimate the
ISO 13790 parameters from the refurbished TABULA constructions and run EnTiSe's
5R1C model. `Heated_Area_Ratio` scales the component areas and the volume estimate
(`floor_area * height`). `iso13790.air_change_rate` specifies a constant air
change rate in h⁻¹ (default: 0.5), without heat recovery.

`iso13790.ground_temperature_factor` is the dimensionless temperature reduction
factor `b_tr` in [0, 1]. Only the ground-floor transmission is reduced:
`H_ground = b_tr * A_ground / R_ground`, before deriving `H_tr_em`. Ground-floor
mass and exposed area are retained. The default 0.5 assumes soil contact, using
the simplified [TABULA reference method, equation (4) and Table 2](https://episcope.eu/fileadmin/tabula/public/docs/report/TABULA_CommonCalculationMethod.pdf).
Set 1 for a floor exposed to outdoor air. For an unheated cellar, choose a
suitable equivalent factor: for example, indoor 20 °C, outdoor 0 °C and cellar
5 °C give `b_tr = (20 - 5) / (20 - 0) = 0.75`. This yields 1200 W instead of
1600 W for 80 m² and R = 1 m² K/W in the equivalent ground branch.
The input has no soil/cellar classification, so this is one constant assumption
per run. It does not implement ISO 13370, ground-temperature dynamics or TABULA's
additional cellar resistance. Review the assumption for the buildings being
simulated; it applies to the 5R1C method.

The model uses the available opaque wall, roof, ground-floor and window areas.
Interior slab faces are estimated from the number of storeys, and the combined
partition faces as 2.5 times the heated floor area. All exposed faces contribute
to the total internal surface area. TABULA specific heat is converted from kJ
to J explicitly for this method. Solar and internal gains are set to zero.
The existing `buildings_rc` table stores the equivalent transmission resistance
and mass capacitance; demand summaries and optional time series use the existing
EnTiSe output tables. The existing methods and default selection are unchanged.

## Optional shared walls

`data.input.shared_walls.enabled` defaults to `false`, including when the block
is missing. Enable it to detect overlapping LoD2 walls before constructing the
RC model. `surface_schema` names the schema containing the importer's
geometry-bearing `building_surface` table (default `opendata`), rather than the
area-only `basedata.building_surface_area` table. Both wall geometries must have
Z coordinates and use the same projected CRS with metre units.

The SQL returns an `is_shared` flag, the full geometric `area` and the actual
contact `shared_area` for each WallSurface. Only neighbors listed in
`adiabatic_neighbor_ids` (default `[]`) are eligible: the operator must confirm
that they have the modeled heating temperature. A residential building type
alone does not establish this. For example, `adiabatic_neighbor_ids: [DEBY_123]`
admits that building; identifiers may contain letters, digits, `_`, `.`, `:` and
`-`. Unknown and unheated neighbors retain the existing exterior transmission
conservatively. Confirmed neighbors can lie outside the requested AGS.
Polygon faces must have parallel planes within
`angle_tolerance_degrees` (default 1°), lie within `distance_tolerance` of each
other's plane (default 0.05 m), and overlap by more than `min_overlap_area`
(default 0.1 m²) after projection into the wall plane. Edge/point contact and
walls at different elevations do not count. No SFCGAL extension is required.

Passing contact geometries are unioned per polygon face so multiple neighbors
do not count the same contact twice. Only their actual area is
removed proportionally from the existing opaque facade and assumed window
areas and added to `InnerWall`. It uses the existing TABULA `InnerWall`
construction at the building's construction year: capacitance only, without
outside transmission. Geometric shared area is capped at the building's total
facade area, since basedata areas may use a source attribute instead of geometry.
The `Heated_Area_Ratio` is applied once, as for the other components.

This simple model does not model temperature differences between buildings or
the reduced loss to an unheated garage. With an empty confirmation list,
enabling shared walls leaves the facade unchanged. Flags describe thermally
eligible contacts, are used during the run and
can be inspected by running `sql/01_get_shared_wall_surfaces.sql` with the
configuration parameters; they are not persisted in a new basedata table.
