# -*- coding: utf-8 -*-
"""数据库路径解析：开发环境用仓库 database/，安装包/便携版用可写的用户数据目录。

背景：安装包把前端与后端放在 resources 下，便携版每次启动还会解压到临时目录。
若数据库仍用相对路径，读数会写进安装目录或临时目录，重启后丢失。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DB_RELATIVE = Path("database") / "strain.db"


def _env_data_dir() -> str:
    for name in ("BIOSTATION_DATA_DIR", "NCBI_DATA_DIR"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def _legacy_db_path() -> Path:
    return PROJECT_ROOT / _DB_RELATIVE


def _migrate_legacy_db(target: Path) -> None:
    """首次切到用户数据目录时，复制安装目录里的旧库，避免升级后看不到历史数据。"""
    legacy = _legacy_db_path()
    if target.exists() or not legacy.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(legacy, target)
    for suffix in ("-wal", "-shm"):
        sidecar = legacy.with_name(legacy.name + suffix)
        if sidecar.is_file():
            shutil.copy2(sidecar, target.with_name(target.name + suffix))


def resolve_default_db_path() -> Path:
    """返回本地 strain.db 的绝对路径（环境变量优先，其次仓库目录）。"""
    data_dir = _env_data_dir()
    if not data_dir:
        return _legacy_db_path()
    target = Path(data_dir).expanduser().resolve() / _DB_RELATIVE
    _migrate_legacy_db(target)
    return target
