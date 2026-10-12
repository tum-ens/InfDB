---
icon: material/radiator
---
# ro-heat :material-radiator:

The **ro-heat** tool is used to estimate the residential building heat demand on a building level. It uses statistical data and building characteristics to estimate the heat demand for each building in the dataset using a single-zone resistance–capacitance model (RC model).

!!! note "Under Development"
    This documentation section is currently being expanded. The tool is fully functional, but detailed documentation is pending.

    **Maintainer**: Martin

**Data Sources Used**

- [3D building models LoD2 Germany (LoD2-DE)](https://gdz.bkg.bund.de/index.php/default/3d-gebaudemodelle-lod2-deutschland-lod2-de.html) by the [Federal Agency for Cartography and Geodesy Germany (B0KG)](https://www.bkg.bund.de/)
- [Census of Germany 2022 (Zensus 2022)](https://www.destatis.de/DE/Themen/Gesellschaft-Umwelt/Bevoelkerung/Zensus2022/_inhalt.html)
- TABULA residential building archetypes
- Weather data

## Key Features

- **Extraction of building components**: Building components (external walls, roofs and ground floors) are extracted 
- **Refurbishment simulation**: For each component refurbishment is simulated stochastically by sampling refurbishment intervals from a normal distribution parametrised by component-specific mean lifespans and standard deviations
- **Assignment of building archetypes**: Based on the refurbishment status, each building component is assigned a TABULA archetype that specifies the used materials and their thermal properties
- **Parameter estimation**: Based on the used materials, we estimate the required parameters for the RC model, e.g., resistance and capacitance, per component and aggregate it per building
- **Demand estimation**: Lastly, the parameters are input into [EnTiSe](https://github.com/tum-ens/EnTiSe) with corresponding weather data and temperature set points to estimate heating and cooling demand 



## Optional shared walls

Set `data.input.shared_walls` to opt into shared LoD2 wall modeling:

```yaml
shared_walls:
    enabled: false
    surface_schema: opendata
    adiabatic_neighbor_ids: []
    distance_tolerance: 0.05
    angle_tolerance_degrees: 1.0
    min_overlap_area: 0.1
```

The geometry-bearing import table must have Z coordinates in a common projected
CRS with metre units. Only actual overlapping contact areas above the threshold
are removed from the exterior facade and estimated windows; exposed parts remain.
Overlapping neighbor contacts on a polygon face are counted once. Shared area
uses the existing TABULA `InnerWall` construction for capacitance only.

List only building identifiers whose modeled heating temperature is confirmed
equal in `adiabatic_neighbor_ids`. Identifiers may contain letters, digits, `_`,
`.`, `:` and `-`; confirmed neighbors may lie outside the requested AGS. Unknown
or unheated neighbors retain the existing exterior transmission conservatively;
an empty list removes no area. The option defaults to off. Full PostGIS execution
and query performance still need verification on a small real AGS before use.

## Output Data

The output datasets are stored in the `ro_heat` schema (the output schema specified in the configuration) of the infDB PostgreSQL database. The main tables created are:

- `buildings_refurbished_status`: Contains detailed building information with attributes such as type, construction year, number of floors, component areas and component refurbishment status.
- `buildings_rc`: Contains parameters for the RC model per building.
- `annual_heating_demand`: Shared output for all methods (`1R0C_internal`, `1R0C`, `1R1C`), with annual heating energy in `heating:demand[kWh]` and peak heating power `pmax` in W. Linear heat density reads this table without a method-specific configuration change.
- `entise_summary`: EnTiSe additionally retains heating/cooling energy in Wh and peak loads in W. Publishing the native summary and the common annual result is atomic.

When updating an existing EnTiSe installation, initialization creates the missing annual table. Re-run ro-heat for the affected regions, then re-run linear-heat-density: historical summaries are not automatically backfilled because their simulation year and calculation age are not recorded. For each recalculated building, the new annual result replaces any previous method's result, including a new zero heating demand. Buildings excluded from the run retain their existing result. Mixing simulation years across partial runs must therefore be avoided.


# Configuration 
The configuration of the tool can be done via the configuration YAML file:
```bash title="configs/config-ro-heat.yml"
ro-heat:
    config-infdb: "config-infdb.yml" # only filename - change path in ".env" file "CONFIG_INFDB_PATH"
    logging:
        path: "ro-heat.log"
        level: "INFO" # ERROR, WARNING, INFO, DEBUG
    hosts:
        postgres:
            user: None
            password: None
            db: None
            host: None
            exposed_port: None
            epsg: None
    data:
        input:
            schema: basedata # (1)
            simulation_year: 2023 # (2)
            heating_setpoint: 20.0 # (3)
            random_seed: 42 # (4) 
            method: 1R1C # (5)
            heating_season:
                mode: disabled # disabled, date_window or temperature
                start: "10-01" # MM-DD, inclusive
                end: "04-30" # MM-DD, inclusive
                limit_temperature: 15.0 # °C, daily mean threshold
        refurbishment:
            outer_wall: # (6)
                quota: 0.33 # (7)
                lifespan_mean: 40 # (8)
                lifespan_spread: 10 # (9)
            rooftop:
                quota: 0.63
                lifespan_mean: 50
                lifespan_spread: 10
            window:
                quota: 0.9
                lifespan_mean: 30
                lifespan_spread: 10
        output:
            schema: ro_heat # (10)
```

1. Specify the schema where the input data comes from.
2. Specify the simulation year, ensure weather data is available for this year.
3. Specify the heating setpoint in °C, this is input in EnTiSe as `min_temperature[C]` and `init_temperature[C]`.
4. Specify the random seed for the refurbishment simulation for reproducibility.
5. Specify the demand estimation, this is input in EnTiSe as `method`.
6. Specify refurbishment parameters per component, e.g., for outer walls.
7. Specify refurbishment quota for outer walls, e.g., 0.33 means that a third of outer walls will be refurbished at the end of their lifespan.
8. Specify the mean lifespan for outer walls in years. Refurbishment intervals are sampled from a normal distribution parametrised by mean lifespan and spread.
9. Specify the spread of the lifespan for outer walls in years.
10. Specify the schema where the data should be stored.

## Heating season

The optional `ro-heat.data.input.heating_season` block defaults to
`mode: disabled`. Omitting the block also keeps the existing results.
Select either `date_window` or `temperature` to set heating load to zero outside
the season for `1R0C_internal`, `1R0C` and `1R1C`.

- `mode: date_window` uses annual `start` and `end` dates in quoted `MM-DD`
  format. Both entire boundary days are included. A window such as
  `start: "10-01"`, `end: "04-30"` wraps across New Year. February 29 is supported
  in leap years; equal boundaries allow only that calendar day.
- `mode: temperature` allows heating only when the daily mean outdoor temperature
  is **below** `limit_temperature` in °C (Heizgrenztemperatur). For example,
  `limit_temperature: 15.0` disables heating for the entire day when its mean is
  15 °C or warmer, even if individual hours are colder.

Defaults are `start: "10-01"`, `end: "04-30"` and
`limit_temperature: 15.0`. Only the selected mode's settings apply. Daily means
use all available hourly samples separately for each weather series, before
filtering cold hours. Days follow the weather timestamps' timezone without
conversion. Missing hours are not filled; non-finite temperatures are rejected
in temperature mode.

One shared weather mask is used for both methods. SQL annual heating demand and
peak load include zeros outside the season. EnTiSe heating loads are masked
before database streaming and annual summary collection, also when
`store_timeseries: false`. Indoor temperatures and cooling outputs remain those
of the original simulation: this option masks heating demand after simulation
and does not simulate switching off the HVAC controller.
