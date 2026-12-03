"""Unit tests for tools/ro-heat/src/refurbishment.py (MR !162)."""

from __future__ import annotations

import importlib.util
import warnings
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]


def _load_refurbishment_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ro_heat_refurbishment",
        ROOT / "tools/ro-heat/src/refurbishment.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _reference_simulate_refurbishment(
    df: pd.DataFrame,
    until_year: int,
    parameters: dict[str, dict[str, Any]],
    random_number_generator: np.random.Generator,
    fill_value: int = 0,
    age_column: str = "age",
) -> pd.DataFrame:
    """Exact pre-!162 reference implementation using incremental DataFrame column inserts."""
    for component, cfg in parameters.items():
        distribution = cfg["distribution"]
        dist_params = dict(cfg["distribution_parameters"])
        dist_params["size"] = df.shape[0]
        refurbishment_offsets = pd.DataFrame(index=df.index)
        n_refurbs = 0
        while any(df[age_column] + refurbishment_offsets.sum(axis=1) <= until_year):
            refurbishment_offsets[f"{component}_{n_refurbs}"] = (
                distribution(random_number_generator, dist_params).round().astype(int)
            )
            n_refurbs += 1
        refurb_cum_sum = refurbishment_offsets.cumsum(axis=1).astype(int)
        refurb_years = refurb_cum_sum.add(df[age_column], axis=0)
        refurb_years_masked = refurb_years.mask(refurb_years > until_year, fill_value)
        zero_cols = refurb_years_masked.columns[(refurb_years_masked.T == fill_value).all(axis=1)]
        refurb_years_masked = refurb_years_masked.drop(columns=zero_cols)
        refurb_years_masked = refurb_years_masked.mask(refurb_years_masked == fill_value, df[age_column], axis=0)
        df[component] = refurb_years_masked.max(axis=1)
    return df


def test_simulate_refurbishment_matches_reference_stochastically() -> None:
    mod = _load_refurbishment_module()
    df = pd.DataFrame({"age": [1910, 1955, 1982, 2005, 2022]}, index=[10, 20, 30, 40, 50])

    def normal_step(gen: np.random.Generator, params: dict[str, Any]) -> np.ndarray:
        return np.clip(gen.normal(loc=params["loc"], scale=params["scale"], size=params["size"]), 5.0, None)

    params = {
        "wall": {"distribution": normal_step, "distribution_parameters": {"loc": 35.4, "scale": 8.2}},
        "roof": {"distribution": normal_step, "distribution_parameters": {"loc": 28.7, "scale": 6.5}},
    }

    expected = _reference_simulate_refurbishment(
        df.copy(), until_year=2025, parameters=params, random_number_generator=np.random.default_rng(12345)
    )
    actual = mod.simulate_refurbishment(
        df.copy(), until_year=2025, parameters=params, random_number_generator=np.random.default_rng(12345)
    )
    pd.testing.assert_frame_equal(actual, expected)


def test_simulate_refurbishment_no_fragmentation_warning_over_100_steps() -> None:
    mod = _load_refurbishment_module()
    df = pd.DataFrame({"age": [1900, 1950, 2000]}, index=[10, 20, 30])

    def constant_step(_gen: np.random.Generator, params: dict[str, Any]) -> np.ndarray:
        return np.full(params["size"], params["step"], dtype=float)

    params = {"wall": {"distribution": constant_step, "distribution_parameters": {"step": 1.0}}}

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = mod.simulate_refurbishment(
            df.copy(),
            until_year=2025,
            parameters=params,
            random_number_generator=np.random.default_rng(42),
        )

    perf_warnings = [w for w in caught if issubclass(w.category, pd.errors.PerformanceWarning)]
    assert perf_warnings == []
    assert list(result.index) == [10, 20, 30]
    assert result["wall"].tolist() == [2025, 2025, 2025]
