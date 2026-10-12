SELECT building_type,
       element_name,
       construction_data,
       start_year,
       end_year,
       material_name,
       layer_index,
       thickness,
       thermal_conduc,
       heat_capac,
       density
FROM {input_schema}.tabula_elements;
