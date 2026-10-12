"""Precision of published building and heat-demand attributes.

Round only at final SQL writes, after aggregation/calculation. Geometry,
coordinates, integer attributes and thermal R/C parameters are excluded.
This is decimal rounding of values, not fixed-width display formatting.
"""

OUTPUT_DECIMAL_PLACES = 2
