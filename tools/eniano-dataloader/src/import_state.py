"""
MaStR import state persistence for reload period checks.

Tracks the last successful MaStR import date and source version in a local
JSON file inside the mastr_data directory. Used to decide whether a
re-download and re-import is needed based on the configured reload_period_days.
"""

import json
import logging
import os
from datetime import datetime, timedelta


def _load_state(state_file: str) -> dict:
    """
    Loads the import state from the JSON file.

    Args:
        state_file: Path to the state JSON file

    Returns:
        Dict with dataset names as keys and state dicts as values,
        or an empty dict if the file does not exist.
    """
    if not os.path.exists(state_file):
        return {}
    try:
        with open(state_file, 'r') as f:
            return json.load(f)
    except json.JSONDecodeError:
        return {}


def _save_state(state: dict, state_file: str) -> None:
    """
    Saves the import state to the JSON file.
    Creates the parent directory if it does not exist.

    Args:
        state: Full state dict to persist
        state_file: Path to the state JSON file
    """
    os.makedirs(os.path.dirname(state_file), exist_ok=True)
    with open(state_file, 'w') as f:
        json.dump(state, f, indent=2)


def is_reload_due(dataset: str, reload_period_days: int, state_file: str, log: logging.Logger) -> bool:
    """
    Checks whether a re-download and re-import is due for the given dataset.

    Returns True if no previous import is recorded or if the last import
    is older than reload_period_days.

    Args:
        dataset: Dataset name (e.g. 'mastr')
        reload_period_days: Maximum age of a successful import in days
        state_file: Path to the state JSON file
        log: Logger instance

    Returns:
        True if a reload is due, False otherwise
    """
    state = _load_state(state_file)
    entry = state.get(dataset)

    if not entry or 'last_imported' not in entry:
        log.info(f'{dataset.upper()}: No previous import found – reload due')
        return True

    last_imported = datetime.fromisoformat(entry['last_imported'])
    age = datetime.now() - last_imported
    threshold = timedelta(days=reload_period_days)

    if age > threshold:
        log.info(
            f'{dataset.upper()}: Last import {last_imported.date()} is '
            f'{age.days} days old (threshold: {reload_period_days} days) – reload due'
        )
        return True

    log.info(
        f'{dataset.upper()}: Last import {last_imported.date()} is '
        f'{age.days} days old – skipping reload'
    )
    return False


def mark_imported(dataset: str, source_version: str, state_file: str, log: logging.Logger) -> None:
    """
    Records a successful import for the given dataset.

    Args:
        dataset: Dataset name (e.g. 'mastr')
        source_version: Version identifier (e.g. ZIP filename)
        state_file: Path to the state JSON file
        log: Logger instance
    """
    state = _load_state(state_file)
    state[dataset] = {
        'last_imported': datetime.now().isoformat(),
        'source_version': source_version,
    }
    _save_state(state, state_file)
    log.info(f'{dataset.upper()}: Import state saved (source: {source_version})')
