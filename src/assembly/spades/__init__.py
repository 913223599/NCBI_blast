# -*- coding: utf-8 -*-
"""
SPAdes 拼接引擎管理与执行模块。

对外统一暴露：
- SpadesRuntimeManager / get_spades_manager / resolve_spades_runner
- build_spades_command / run_spades_assembly / diagnose_spades_exit_code / match_spades_progress
"""
from __future__ import annotations

from .manager import (
    SPADES_RECOMMENDED_VERSION,
    SpadesRuntimeManager,
    compare_versions,
    get_spades_manager,
    parse_spades_version_text,
    resolve_spades_runner,
    select_spades_release_asset,
)
from .runner import (
    SPADES_EXIT_CODE_MESSAGES,
    SPADES_MODES,
    build_spades_command,
    diagnose_spades_exit_code,
    finalize_spades_outputs,
    match_spades_progress,
    run_spades_assembly,
)

__all__ = [
    "SPADES_EXIT_CODE_MESSAGES",
    "SPADES_MODES",
    "SPADES_RECOMMENDED_VERSION",
    "SpadesRuntimeManager",
    "build_spades_command",
    "compare_versions",
    "diagnose_spades_exit_code",
    "finalize_spades_outputs",
    "get_spades_manager",
    "match_spades_progress",
    "parse_spades_version_text",
    "resolve_spades_runner",
    "run_spades_assembly",
    "select_spades_release_asset",
]
