"""Data-quality ("silent error") checks shared by the InfDB tools.

A tool only ships the SQL files under ``checks/sql`` and calls :func:`run_checks`
after its own SQL pipeline. Each check returns the rows violating an expectation
(an empty result means the check passed) and never modifies the database.
"""

from .metadata import Check, load_checks
from .runner import CheckResult, SilentCheckError, checks_enabled, run_checks

__all__ = ["Check", "CheckResult", "SilentCheckError", "checks_enabled", "load_checks", "run_checks"]
