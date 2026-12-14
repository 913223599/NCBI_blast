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
from typing import Any, Dict, Iterable, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATABASE_ROOT = REPO_ROOT / "database"
DEFAULT_LEGACY_DATABASE_ROOT = DEFAULT_DATABASE_ROOT / "database"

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

# CheckV 核心 HMM 特征库目录标记
CHECKV_DB_MARKERS: Tuple[str, ...] = ("hmm_db",)

# PhageTailFinder Pfam HMM 索引标记文件
PTF_PFAM_MARKERS: Tuple[str, ...] = ("ptf_pfams.h3m",)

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


def dir_has_content(path: Path) -> bool:
    """目录存在且至少含一个条目（空目录视为未部署）。"""
    try:
        if not path.exists() or not path.is_dir():
            return False
        next(iter(path.iterdir()))
        return True
    except StopIteration:
        return False
    except OSError:
        return False


def dir_has_files(path: Path, required_files: Iterable[str]) -> bool:
    """目录存在且包含全部必需条目。"""
    try:
        if not path.is_dir():
            return False
        return all((path / name).exists() for name in required_files)
    except OSError:
        return False


DEFAULT_DATABASE_REGISTRY: Dict[str, Dict[str, Any]] = {
    "silva": {
        "name": "SILVA (138.1)",
        "url": "https://www.arb-silva.de/fileadmin/silva_databases/release_138_1/Exports/SILVA_138.1_SSURef_NR99_tax_silva.fasta.gz",
        "version": "138.1",
        "local_folder": "16S/silva",
        "db_type": "nucl",
        "category": "16S/18S 参考数据库",
    },
    "ncbi_16s": {
        "name": "NCBI RefSeq (16S)",
        "url": "https://ftp.ncbi.nlm.nih.gov/blast/db/16S_ribosomal_RNA.tar.gz",
        "version": "2026-10",
        "local_folder": "16S/ncbi",
        "db_type": "nucl",
        "category": "16S/18S 参考数据库",
    },
    "rdp": {
        "name": "RDP (Training set 18)",
        "url": "https://pms.cs.uni-duisburg-essen.de/rdp/current/rdp_train_set_18.fa.gz",
        "version": "18",
        "local_folder": "16S/rdp",
        "db_type": "nucl",
        "category": "16S/18S 参考数据库",
    },
    "phagescope": {
        "name": "PhageScope (High Quality Proteins)",
        "url": "https://phagescope.deepomics.org",
        "version": "v1.0",
        "local_folder": "phagescope",
        "db_type": "prot",
        "category": "噬菌体注释与分析",
    },
    "pharokka": {
        "name": "Pharokka DB",
        "url": "local_script_only",
        "version": "2026-06 (Latest)",
        "local_folder": "pharokka_db",
        "db_type": "dir",
        "category": "功能注释与 AI 预测库",
    },
    "phold": {
        "name": "Phold AI 结构库",
        "url": "local_script_only",
        "version": "2026-11 (Latest)",
        "local_folder": "phold_db",
        "db_type": "dir",
        "category": "功能注释与 AI 预测库",
    },
    "swissprot": {
        "name": "UniProtKB / Swiss-Prot (精审蛋白质库)",
        "url": "https://ftp.uniprot.org/pub/databases/uniprot/current_release/knowledgebase/complete/uniprot_sprot.fasta.gz",
        "version": "2026-06",
        "local_folder": "swissprot",
        "db_type": "prot",
        "category": "功能注释与 AI 预测库",
    },
    "cdd_pfam": {
        "name": "NCBI CDD / Pfam-A (保守结构域与家族模型)",
        "url": "https://ftp.ncbi.nih.gov/pub/mmdb/cdd/cdd.tar.gz",
        "version": "v3.21",
        "local_folder": "cdd_pfam",
        "db_type": "prot",
        "category": "结构域与特征家族库",
    },
    "defense_finder": {
        "name": "DefenseFinder & AcrDB (原核免疫与抗CRISPR)",
        "url": "https://github.com/mdmparis/defense-finder-models/releases/latest/download/defense-finder-models.tar.gz",
        "version": "v1.3",
        "local_folder": "defense_finder",
        "db_type": "prot",
        "category": "噬菌体注释与分析",
    },
    "vfdb": {
        "name": "VFDB (细菌与噬菌体毒力因子库)",
        "url": "http://www.mgc.ac.cn/VFs/Down/VFDB_setB_pro.fas.gz",
        "version": "2026-11",
        "local_folder": "vfdb",
        "db_type": "prot",
        "category": "病原毒力与安全性数据库",
    },
    "card": {
        "name": "CARD (抗生素耐药基因库)",
        "url": "https://card.mcmaster.ca/latest/data",
        "version": "v3.2-2026-11",
        "local_folder": "card",
        "db_type": "prot",
        "category": "病原毒力与安全性数据库",
    },
    "inphared": {
        "name": "INPHARED (噬菌体基因组参考与 Mash 索引库)",
        "url": "local_script_only",
        "version": "9Aug2025",
        "local_folder": "inphared",
        "db_type": "mash",
        "category": "噬菌体注释与分析",
    },
    "checkv": {
        "name": "CheckV DB (基因组完整性与宿主污染评估库)",
        "url": "https://portal.nersc.gov/CheckV/checkv-db-v1.5.tar.gz",
        "version": "v1.5",
        "local_folder": "checkv_db",
        "db_type": "dir",
        "category": "噬菌体注释与分析",
    },
    "ictv_vmr": {
        "name": "ICTV VMR (国际病毒分类标准表)",
        "url": "https://ictv.global/vmr/current",
        "version": "MSL39",
        "local_folder": "ictv_vmr",
        "db_type": "table",
        "category": "噬菌体注释与分析",
    },
    "ptf_pfam": {
        "name": "PhageTailFinder Pfam HMM 库",
        "url": "local_script_only",
        "version": "v1.0",
        "local_folder": "phage_tail_finder",
        "db_type": "hmm",
        "category": "结构域与特征家族库",
    },
}


def resolve_db_dir(
    rel_folder: str,
    required_files: Optional[Iterable[str]] = None,
    *,
    db_root: Optional[Path] = None,
    legacy_root: Optional[Path] = None,
) -> Path:
    """
    解析数据库物理目录（core 级公共入口，兼容历史 database/database 嵌套目录）。
    """
    primary_base = Path(db_root) if db_root is not None else DEFAULT_DATABASE_ROOT
    legacy_base = Path(legacy_root) if legacy_root is not None else (primary_base / "database")
    rel = Path(str(rel_folder).replace("\\", "/"))
    candidates = (primary_base / rel, legacy_base / rel)
    req = tuple(required_files) if required_files else ()
    for candidate in candidates:
        if not dir_has_content(candidate):
            continue
        if not req or dir_has_files(candidate, req):
            return candidate
    for candidate in candidates:
        if dir_has_content(candidate):
            return candidate
    return candidates[0]
