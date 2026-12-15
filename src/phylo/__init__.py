# -*- coding: utf-8 -*-
"""
PhyloCore - 模块化系统发育分析引擎包
"""
from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from . import core as core
    from . import delivery as delivery
    from . import engines as engines
    from . import models as models
    from . import pipeline as pipeline
    from . import runtime as runtime
    from . import storage as storage

__all__ = ["models", "runtime", "core", "engines", "pipeline", "storage", "delivery"]

_SUBMODULES = frozenset(__all__)


def __getattr__(name: str) -> Any:
    if name in _SUBMODULES:
        return importlib.import_module(f".{name}", __name__)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
