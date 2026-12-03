"""Download a configured Zenodo dataset and import predictions for InfDB scope."""

import hashlib
import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

import psycopg2
from src.importer import import_dataset, resolve_regions
from src.settings import Settings
from src.zenodo import cached_dataset


def main() -> None:
    """Run the import and persist its report only after a successful commit."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    settings = Settings.from_env()
    connect_params: dict[str, Any] = {**settings.database, "connect_timeout": 15}
    with psycopg2.connect(**connect_params) as database:
        # Fail before downloading when source data or scope is unavailable.
        regions = resolve_regions(database, settings.patterns)
        database.commit()
        logging.info("Selected municipalities: %s", ", ".join(regions))
        with cached_dataset(settings) as (geopackage, provenance):
            logging.info("Verified dataset %s (%s)", settings.record_id, settings.mode)
            report = import_dataset(database, geopackage, provenance, settings)
            database.commit()
    report["completed_at"] = datetime.now(timezone.utc).isoformat()
    directory = settings.data_dir / "reports"
    directory.mkdir(parents=True, exist_ok=True)
    scope_key = hashlib.sha256(",".join(regions).encode()).hexdigest()[:12]
    destination = directory / f"{settings.record_id}-{scope_key}.json"
    temporary = destination.with_suffix(".partial")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(destination)
    for ags, counts in report["regions"].items():
        logging.info(
            "%s: %d/%d buildings matched; %d unmatched",
            ags,
            counts["matched"],
            counts["eligible"],
            len(counts["unmatched_ids"]),
        )
    logging.info("Committed %d predictions; report: %s", report["matched"], destination)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Avoid printing DSNs, credentials, server responses, or authenticated URLs.
        if isinstance(error, (ValueError, RuntimeError)):
            logging.error("%s", error)
        else:
            logging.error(
                "Synthetic import failed (%s). Check configuration, connectivity, and schema.", type(error).__name__
            )
        sys.exit(1)
