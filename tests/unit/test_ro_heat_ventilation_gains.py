"""Ventilation and internal gains for EnTiSe follow the ro-heat config; without it nothing changes (#158)."""

import sys
import unittest
from pathlib import Path

import pandas as pd
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ro_heat_tabula_units import load_ro_heat  # noqa: E402

(ventilation_gains,) = load_ro_heat("ventilation_gains")

CONFIG = Path(__file__).resolve().parents[2] / "tools/ro-heat/configs/config-ro-heat.yml"


def buildings():
    # Deliberately not in the order of the EnTiSe input, so matching must use the building id.
    return pd.DataFrame(
        {
            "building_objectid": ["b", "a", "c"],
            "height": [6.0, 10.0, None],
            "floor_area": [50.0, 100.0, 80.0],
            "floor_number": [2, 3, 1],
        },
        index=[7, 3, 5],
    )


def entise_input():
    return pd.DataFrame({"id": ["a", "b", "c"], "resistance[K W-1]": [0.01, 0.02, 0.03]})


class VentilationGainsTest(unittest.TestCase):
    def test_config_values_follow_tabula(self):
        settings = yaml.safe_load(CONFIG.read_text())["ro-heat"]["data"]["input"]
        self.assertEqual(settings["air_change_rate"], 0.5)
        self.assertEqual(settings["internal_gains"], 3.0)
        result = ventilation_gains.add_ventilation_and_gains(
            entise_input(), buildings(), settings["air_change_rate"], settings["internal_gains"]
        )
        # 0.34 Wh/(m3 K) * 0.5 1/h * volume (1000 and 300 m3); building c has no height and gets no ventilation
        self.assertEqual(result["ventilation[W K-1]"].round(6).tolist(), [170.0, 51.0, 0.0])
        # 3 W/m2 * floor_number * floor_area
        self.assertEqual(result["gains_internal[W]"].tolist(), [900.0, 300.0, 240.0])

    def test_air_change_rate_scales_ventilation(self):
        low = ventilation_gains.add_ventilation_and_gains(entise_input(), buildings(), 0.25, None)
        high = ventilation_gains.add_ventilation_and_gains(entise_input(), buildings(), 0.5, None)
        pd.testing.assert_series_equal(high["ventilation[W K-1]"] / 2, low["ventilation[W K-1]"])

    def test_without_config_ventilation_is_zero_and_no_gains(self):
        result = ventilation_gains.add_ventilation_and_gains(entise_input(), buildings(), None, None)
        self.assertEqual(result["ventilation[W K-1]"].tolist(), [0.0, 0.0, 0.0])
        self.assertNotIn("gains_internal[W]", result)


if __name__ == "__main__":
    unittest.main()
