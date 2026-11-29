# -*- coding: utf-8 -*-
"""
生物数据库完整性标记与 WSL ext4 缓存指纹校验工具。

下沉至 core 层供 analysis（注释引擎）与 backend（设置页数据库管理）共同复用，
从架构上避免 backend <-> analysis 双向包循环依赖。
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Iterable, List, Tuple

# pharokka_runner.databases.check_db_installation 会逐一校验这些文件，
# 缺任意一个都会直接判为数据库未安装并以非零码退出。
PHAROKKA_DB_MARKERS: Tuple[str, ...] = (
    "VERSION_1_8_0",
    "phrogs_profile_db",
    "phrogs_profile_db.dbtype",
    "phrogs_profile_db.index",
    "phrogs_profile_db.lookup",
    "phrogs_profile_db.source",
    "phrogs_profile_db_h",
    "phrogs_profile_db_h.dbtype",
    "phrogs_profile_db_h.index",
    "vfdb",
    "vfdb.dbtype",
    "vfdb.index",
    "vfdb.lookup",
    "vfdb.source",
    "vfdb_h",
    "vfdb_h.dbtype",
    "vfdb_h.index",
    "VFDBclusterRes_cluster.tsv",
    "VFDBclusterRes_rep_seq.fasta",
    "CARD",
    "CARD.dbtype",
    "CARD.index",
    "CARD.lookup",
    "CARD.source",
    "CARD_h",
    "CARD_h.dbtype",
    "CARD_h.index",
    "all_phrogs.h3m",
    "phrog_annot_v4.tsv",
)

# Phold 结构比对核心索引与注释映射标记文件
PHOLD_DB_MARKERS: Tuple[str, ...] = (
    "all_phold_structures.index",
    "all_phold_structures_ca.index",
    "phold_annots.tsv",
)

WSL_DB_CACHE_ROOT_ENV = "BIO_STATION_WSL_DB_CACHE_ROOT"
WSL_DB_CACHE_DISABLE_ENV = "BIO_STATION_DISABLE_WSL_EXT4_CACHE"
DEFAULT_WSL_DB_CACHE_ROOT = "/opt/ncbi_db"
SYNC_FINGERPRINT_FILENAME = ".sync_fingerprint"


def get_wsl_db_cache_root() -> str:
    """获取 WSL ext4 数据库缓存根目录（默认 /opt/ncbi_db）。"""
    raw = os.environ.get(WSL_DB_CACHE_ROOT_ENV, "").strip()
    if not raw:
        return DEFAULT_WSL_DB_CACHE_ROOT
    cleaned = raw.rstrip("/")
    return cleaned or DEFAULT_WSL_DB_CACHE_ROOT


def is_wsl_ext4_cache_disabled() -> bool:
    """检查是否通过环境变量禁用了 WSL ext4 数据库缓存。"""
    val = os.environ.get(WSL_DB_CACHE_DISABLE_ENV, "").strip().lower()
    return val in {"1", "true", "yes", "on"}


def find_missing_markers(db_dir: Path, markers: Iterable[str]) -> List[str]:
    """返回数据库目录中缺失的必检标记文件名列表。"""
    base = Path(db_dir)
    missing: List[str] = []
    for name in markers:
        if not (base / name).exists():
            missing.append(name)
    return missing


def compute_db_marker_fingerprint(db_dir: Path, markers: Iterable[str]) -> str:
    """
    基于关键标记文件的大小与 mtime 计算轻量指纹（SHA-256 前 16 位）。
    若任一标记文件缺失或无法访问，返回空字符串。
    """
    base = Path(db_dir)
    parts: List[str] = []
    for name in markers:
        candidate = base / name
        try:
            if not candidate.exists():
                return ""
            st = candidate.stat()
        except OSError:
            return ""
        parts.append(f"{name}:{st.st_size}:{int(st.st_mtime)}")

    if not parts:
        return ""
    payload = "\n".join(parts).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]
