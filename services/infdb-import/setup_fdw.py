"""Configure the configured postgres_fdw server without running data import."""

from pyinfdb import InfDB

from src import infdb_fdw_setup


def main() -> None:
    infdb = InfDB(tool_name="infdb-import", config_path="configs/config-infdb-import.yml")
    try:
        if infdb.get_config_value([infdb.get_toolname(), "fdw", "status"]) != "active":
            raise RuntimeError("FDW setup was requested, but fdw.status is not 'active'")
        infdb_fdw_setup.setup_fdw(infdb)
    finally:
        infdb.stop_logger()


if __name__ == "__main__":
    main()
