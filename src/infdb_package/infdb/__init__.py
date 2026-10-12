"""Deprecated import compatibility for pyinfdb."""

import sys
import warnings

from pyinfdb import InfDB as InfDB
from pyinfdb import InfdbClient as InfdbClient
from pyinfdb import InfdbConfig as InfdbConfig
from pyinfdb import InfdbLogger as InfdbLogger
from pyinfdb import __all__ as __all__
from pyinfdb import client, config, infdb, logger

warnings.warn(
    "The infdb import is deprecated; use pyinfdb instead.",
    DeprecationWarning,
    stacklevel=2,
)

# Keep legacy submodule imports on the same modules and classes as pyinfdb.
for _module in (client, config, infdb, logger):
    sys.modules[f"{__name__}.{_module.__name__.rsplit('.', 1)[-1]}"] = _module
