# Python Package pyinfdb for infDB

The python package `pyinfdb` provides set of modules, classes and functions for database access, configuration management, logging and data handling. The central idea is to provide standard methods to interact with infDB in order to simplify the interaction with infDB.

The usage of the pyinfdb package is documented in the [infDB documentation](https://tum-ens.github.io/InfDB/api/pyinfdb/). The documentation provides a detailed description of the package structure, classes and methods, as well as examples and tutorials on how to use the package for different use cases.

Install the `pyinfdb` distribution and import it with `from pyinfdb import InfDB`.
The deprecated `infdb` import remains available as a compatibility shim, including
`infdb.client`, `infdb.config`, `infdb.infdb` and `infdb.logger`. It re-exports the
same objects and emits a `DeprecationWarning`; migrate existing imports to `pyinfdb`.
The shim is included in `pyinfdb` and does not provide a separate `infdb` distribution.
