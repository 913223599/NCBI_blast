# -*- coding: utf-8 -*-
"""数据库与持久化目录路径解析：开发环境用仓库目录，安装包/便携版用可写的用户数据目录。

背景：安装包把前端与后端放在 resources 下，便携版每次启动还会解压到临时目录。
若数据库或浏览器登录态仍用相对路径，重启后会丢失或在不同服务间发生路径分裂。
"""
from __future__ import annotations

import logging
import os
import shutil
import threading
import uuid
from pathlib import Path
from urllib.parse import quote

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_MIGRATION_LOCK = threading.Lock()


def _env_data_dir() -> str:
    for name in ("BIOSTATION_DATA_DIR", "NCBI_DATA_DIR"):
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def resolve_data_root() -> Path:
    """返回本地数据根目录（环境变量优先，其次项目根目录）。"""
    data_dir = _env_data_dir()
    if not data_dir:
        return PROJECT_ROOT
    return Path(data_dir).expanduser().resolve()


def _atomic_copy_file(src: Path, dst: Path) -> None:
    """经同目录临时文件 + os.replace 原子复制，避免中断留下损坏文件。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.migrate.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _migrate_legacy_db(legacy: Path, target: Path) -> None:
    """首次切到用户数据目录时，原子复制安装目录里的旧库，避免升级后看不到历史数据。"""
    if target == legacy or target.exists() or not legacy.is_file():
        return
    with _MIGRATION_LOCK:
        if target.exists() or not legacy.is_file():
            return
        try:
            _atomic_copy_file(legacy, target)
            for suffix in ("-wal", "-shm"):
                sidecar = legacy.with_name(legacy.name + suffix)
                if sidecar.is_file():
                    _atomic_copy_file(sidecar, target.with_name(target.name + suffix))
            logger.info("已将旧数据库原子迁移至用户数据目录: %s -> %s", legacy, target)
        except OSError as exc:
            logger.warning("迁移旧数据库失败 (%s -> %s): %s", legacy, target, exc)


def resolve_db_path(filename: str = "strain.db", *, migrate_legacy: bool = True) -> Path:
    """返回指定 SQLite 数据库文件的绝对路径（默认 database/strain.db）。"""
    rel = Path("database") / filename
    root = resolve_data_root()
    target = root / rel
    if migrate_legacy and root != PROJECT_ROOT:
        _migrate_legacy_db(PROJECT_ROOT / rel, target)
    return target


def resolve_default_db_path() -> Path:
    """返回本地 strain.db 的绝对路径（环境变量优先，其次仓库目录）。"""
    return resolve_db_path("strain.db", migrate_legacy=True)


def resolve_storage_subdir(*parts: str) -> Path:
    """返回本地可写 storage 子目录路径（如浏览器登录态、附件、快照、插件）。"""
    return resolve_data_root().joinpath("storage", *parts)


def sqlite_readonly_uri(db_path: Path) -> str:
    """构造安全的 SQLite 只读 URI，对路径中的 #/?/% 进行转义。"""
    resolved = Path(db_path).resolve()
    encoded = quote(resolved.as_posix(), safe="/:")
    return f"file:{encoded}?mode=ro"
