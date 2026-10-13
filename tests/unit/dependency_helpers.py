"""Helpers for isolated entry point tests, without heavy source imports."""

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]


def load_module(monkeypatch, name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def stub_src(monkeypatch, names):
    src = types.ModuleType("src")
    src.__path__ = []
    for name in names:
        module = types.ModuleType("src." + name)
        module.load = Mock(return_value=None)
        setattr(src, name, module)
    monkeypatch.setitem(sys.modules, "src", src)
    return src
