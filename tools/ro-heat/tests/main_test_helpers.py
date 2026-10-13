"""DB boundaries for main payload tests; dependency contracts have separate runtime tests."""

from unittest.mock import Mock


def setup_main_db(main, handler, client):
    """Keep payload/physics real, while modelling already validated source inputs."""
    client.prepare_source_views = Mock(side_effect=lambda tables, scope, schema="opendata", **kwargs: schema)
    client.execute_query = Mock(return_value=[(False,)])  # raw TABULA fallback
    if isinstance(main, dict):
        main["main"].__globals__["preflight_tool"] = Mock()
    else:
        main.preflight_tool = Mock()
