---
icon: material/chart-timeline-variant
---
# linear-heat-density :material-chart-timeline-variant:

The **linear-heat-density** tool calculates the linear heat density for street segments by aggregating the heat demand of associated buildings and dividing it by street length. This metric is essential for evaluating the feasibility of district heating networks and is widely used in municipal heat planning and BEW-funded feasibility studies.

---

## Workflow Overview

The workflow consists of **two main steps**:

### 1. Buildings-to-Street Assignment

This step spatially assigns buildings to the nearest street segments to allow aggregation of building heat demands per street segment.

**Configuration**

The configuration can be done via the configuration YAML file.

```yaml
data:
    streets:
        schema: process_streets
        table: segments
        id-column: id
        geom-column: geom
    buildings:
        schema: basedata
        table: buildings
        id-column: '"objectid"'
        geom-column: geom
    output:
        schema: buildings_to_street
        table: buildings_to_streets
```



* `streets.schema`: Name of the database schema containing street data
* `streets.table`: Table containing street data
* `streets.id-column`: Column with unique street segment identifiers
* `streets.geom-column`: Column with geometry information on the street segments (lines)
* `buildings.schema`: Schema containing building data
* `buildings.table`: Table with building data
* `buildings.id-column`: Column with unique building identifiers
* `buildings.geom-column`: Geometry column of buildings (point or polygon)
* `output.schema`: Schema to store the resulting buildings-to-streets mapping table
* `output.table`: Name of the resulting mapping table linking buildings to street segments


---

### 2. Linear Heat Density Calculation

This step aggregates building heat demand per street segment and divides it by segment length to compute linear heat density.

**Configuration**

The configuration can be done via the configuration YAML file.
```yaml
data:
    input:
        buildings-to-streets:
            schema: basedata
            table: buildings
            id-building-column: objectid
            id-ways-column: assigned_way_id
        streets:
            schema: basedata
            table: ways_per_junction
            id-column: id
            geom-column: geom
        heat-demand:
            schema: ro_heat
            table: annual_heating_demand
            id-column: building_objectid
            heat-demand-column: heating:demand[kWh]
    output:
        schema: linear_heat_density
        table: linear_heat_density
```


* `buildings-to-streets.schema`: Schema containing the mapping table from Step 1
* `buildings-to-streets.table`: Mapping table linking buildings to street segments
* `streets.schema`: Schema containing street geometries
* `streets.table`: Table with street segments
* `streets.id-column`: Unique identifier for each street segment which have to match the IDs in the building-to-streets mapping table
* `streets.geom-column`: Column containing the street geometries (lines)
* `heat-demand.schema`: Schema containing building heat demand data
* `heat-demand.table`: Table with building-level heat demand
* `heat-demand.id-column`: The building IDs have to match the IDs of the building-to-streets mapping table
* `heat-demand.heat-demand-column`: Column containing annual heat demand of buildings
* `output.schema`: Schema to store the resulting linear heat density table
* `output.table`: Name of the output table containing linear heat density per street segment

Each run replaces all rows of its AGS in one transaction, so street segments that no longer exist after a new segmentation do not stay in the table. Parallel AGS workers wait for each other while the output table is created.

The view `<output.table>_rounded` shows the same rows for display and export: total heat demand in whole kWh/a, street length to 0.1 m and linear heat density to 0.1 kWh/(m·a). The table keeps full precision.

**Result column**

The result is stored in `linear_heat_density_residential` in kWh/(m·a). The default heat demand input (RO-Heat/TABULA) only estimates residential-model heating demand, so commercial and industrial demand is not included.

The former column name `linear_heat_density` stays readable as a generated column with the same values, so existing SQL queries, API calls and Lizmap/QGIS layers keep working. It cannot be written and is deprecated: use `linear_heat_density_residential` in new queries. The rounded view offers both names as well.

Tables created before this change are upgraded when the tool initializes: the old data column is renamed to `linear_heat_density_residential` (values, indexes and dependent views are kept) and the read-only `linear_heat_density` column is added. If a table already has both names as data columns, the initialization stops so that the contents can be reconciled first.



!!! note "Under Development"
    This documentation section is currently being expanded.

    **Maintainer**: Caro
