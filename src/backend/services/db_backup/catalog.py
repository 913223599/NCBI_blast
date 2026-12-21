# -*- coding: utf-8 -*-
"""本地可备份数据库目录枚举、体积统计与活跃锁探测。"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from src.core.bio_db_markers import (
    CHECKV_DB_MARKERS,
    DEFAULT_DATABASE_REGISTRY,
    PHAROKKA_DB_MARKERS,
    PHOLD_DB_MARKERS,
    PTF_PFAM_MARKERS,
)

from ...db_paths import PROJECT_ROOT, resolve_data_root, sqlite_readonly_uri

logger = logging.getLogger("api_server.db_backup.catalog")

DbKind = Literal["sqlite", "reference"]
DbGroup = Literal["business", "analysis", "reference"]

IGNORED_DIR_NAMES = frozenset({"__pycache__", ".git"})
IGNORED_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})
IGNORED_FILE_SUFFIXES = (".tmp", ".part")

_STATS_CACHE_TTL_SEC = 60.0
_stats_cache_lock = threading.Lock()
_stats_cache: Dict[str, Tuple[float, int, int, int, float]] = {}

_REFERENCE_MARKERS_BY_ID: Dict[str, Tuple[str, ...]] = {
    "pharokka": PHAROKKA_DB_MARKERS,
    "phold": PHOLD_DB_MARKERS,
    "checkv": CHECKV_DB_MARKERS,
    "ptf_pfam": PTF_PFAM_MARKERS,
}

_BUILTIN_EXTRA_REFS: Tuple[Tuple[str, str, str, str], ...] = (
    ("taxonomy", "database/taxonomy", "NCBI 物种分类库 (Taxonomy)", "ETE4 物种分类树与名称映射参考库"),
    ("kraken_genus_db", "database/kraken_genus_db", "Kraken 属级分类库", "快速属级序列分类参考库"),
    ("phage_structure_ref", "database/phage_structure", "噬菌体结构参考索引库", "噬菌体结构蛋白 HMM 索引与特征库"),
    ("rrndb", "database/rrndb", "rrnDB 16S 拷贝数参考库", "细菌 16S rRNA 拷贝数校正参考表"),
)

_TASK_LOCK_SPECS: Dict[str, Tuple[str, str, str]] = {
    "assembly": ("assembly_tasks", "status", "有基因组拼接任务正在运行或排队中"),
    "annotation": ("annotation_tasks", "status", "有基因组注释任务正在运行或排队中"),
    "pan_genomics": ("pan_genomics_tasks", "status", "有泛基因组分析任务正在运行或排队中"),
    "phage_discovery": ("phage_scan_tasks", "status", "有前噬菌体扫描任务正在运行中"),
    "phage_structure": ("phage_structure_tasks", "status", "有噬菌体结构预测任务正在运行中"),
    "phylo": ("phylo_jobs", "status", "有系统发育树任务正在运行中"),
    "blast_meta": ("tasks", "status", "有 BLAST 比对任务正在运行或排队中"),
}


@dataclass(frozen=True)
class CompanionAssetSpec:
    key: str
    label: str
    path: Path
    rel_display: str


@dataclass(frozen=True)
class DbCatalogItem:
    db_id: str
    name: str
    description: str
    kind: DbKind
    group: DbGroup
    path: Path
    rel_display: str
    exists: bool
    size_bytes: int
    file_count: int
    last_modified: str
    companion_assets: Tuple[CompanionAssetSpec, ...] = field(default_factory=tuple)
    has_abs_paths: bool = False
    local_folder: str = ""
    markers: Tuple[str, ...] = field(default_factory=tuple)
    locked: bool = False
    lock_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "db_id": self.db_id,
            "name": self.name,
            "description": self.description,
            "kind": self.kind,
            "group": self.group,
            "path": str(self.path),
            "rel_display": self.rel_display,
            "exists": self.exists,
            "size_bytes": self.size_bytes,
            "file_count": self.file_count,
            "last_modified": self.last_modified,
            "has_companion_assets": bool(self.companion_assets),
            "companion_assets": [
                {"key": a.key, "label": a.label, "rel_display": a.rel_display, "exists": a.path.is_dir()}
                for a in self.companion_assets
            ],
            "has_abs_paths": self.has_abs_paths,
            "local_folder": self.local_folder,
            "locked": self.locked,
            "lock_reason": self.lock_reason,
        }


def default_backup_root(data_root: Optional[Path] = None) -> Path:
    root = Path(data_root) if data_root is not None else resolve_data_root()
    return root / "storage" / "db_backups"


def should_skip_entry(name: str, is_dir: bool) -> bool:
    if is_dir:
        return name in IGNORED_DIR_NAMES
    if name in IGNORED_FILE_NAMES:
        return True
    return name.endswith(IGNORED_FILE_SUFFIXES)


def _format_mtime(ts: float) -> str:
    if ts <= 0:
        return "未知"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def compute_dir_stats(dir_path: Path, *, force_refresh: bool = False) -> Tuple[int, int, float]:
    """递归统计目录大小（字节）、文件数与最新修改时间，带轻量缓存。"""
    if not dir_path.is_dir():
        return 0, 0, 0.0
    try:
        root_mtime_ns = dir_path.stat().st_mtime_ns
    except OSError:
        return 0, 0, 0.0

    cache_key = str(dir_path.resolve())
    now = time.monotonic()
    if not force_refresh:
        with _stats_cache_lock:
            cached = _stats_cache.get(cache_key)
            if cached and (now - cached[0]) < _STATS_CACHE_TTL_SEC and cached[1] == root_mtime_ns:
                return cached[2], cached[3], cached[4]

    total_size = 0
    file_count = 0
    latest_mtime = 0.0
    stack: List[Path] = [dir_path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if not should_skip_entry(entry.name, True):
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            if should_skip_entry(entry.name, False):
                                continue
                            st = entry.stat(follow_symlinks=False)
                            total_size += st.st_size
                            file_count += 1
                            if st.st_mtime > latest_mtime:
                                latest_mtime = st.st_mtime
                    except OSError:
                        continue
        except OSError:
            continue

    with _stats_cache_lock:
        _stats_cache[cache_key] = (now, root_mtime_ns, total_size, file_count, latest_mtime)
    return total_size, file_count, latest_mtime


def _probe_sqlite_lock(db_id: str, db_path: Path) -> Tuple[bool, str]:
    spec = _TASK_LOCK_SPECS.get(db_id)
    if spec is None or not db_path.is_file():
        return False, ""
    table_name, status_col, reason = spec
    try:
        with closing(sqlite3.connect(sqlite_readonly_uri(db_path), uri=True, timeout=3.0)) as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                (table_name,),
            ).fetchone()
            if not exists:
                return False, ""
            row = conn.execute(
                f"SELECT 1 FROM {table_name} WHERE LOWER({status_col}) IN ('running', 'pending', 'queued') LIMIT 1"
            ).fetchone()
            if row is not None:
                return True, reason
    except sqlite3.Error as exc:
        logger.debug("探测 %s 活跃任务锁失败（跳过）: %s", db_id, exc)
    return False, ""


def _probe_reference_lock(db_id: str, is_default_workspace: bool) -> Tuple[bool, str]:
    if not is_default_workspace:
        return False, ""
    mod = sys.modules.get("src.backend.utils.bio_db_manager")
    mgr = getattr(mod, "bio_db_manager", None) if mod is not None else None
    if mgr is None:
        return False, ""
    try:
        if hasattr(mgr, "is_updating") and mgr.is_updating(db_id):
            return True, f"参考库 {db_id} 正在下载或更新中"
    except Exception as exc:
        logger.debug("探测参考库更新锁失败 (%s): %s", db_id, exc)
    return False, ""


def load_registry_dict(project_root: Path) -> Dict[str, Dict[str, Any]]:
    """读取指定项目根目录的参考库注册表，并合并内置默认注册项。"""
    merged: Dict[str, Dict[str, Any]] = {}
    sources = (
        project_root / "database" / "registry.json",
        project_root / "database" / "database" / "registry.json",
    )
    for src in sources:
        if not src.is_file():
            continue
        try:
            parsed = json.loads(src.read_text(encoding="utf-8"))
            remotes = parsed.get("remotes", {}) if isinstance(parsed, dict) else {}
            if isinstance(remotes, dict):
                for db_id, cfg in remotes.items():
                    if isinstance(db_id, str) and isinstance(cfg, dict):
                        merged.setdefault(db_id, dict(cfg))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取注册表失败 (%s): %s", src, exc)

    if project_root.resolve() == PROJECT_ROOT.resolve():
        for db_id, cfg in DEFAULT_DATABASE_REGISTRY.items():
            merged.setdefault(db_id, dict(cfg))
    return merged


def _build_sqlite_item(
    *,
    db_id: str,
    name: str,
    description: str,
    group: DbGroup,
    path: Path,
    rel_display: str,
    companion_assets: Sequence[CompanionAssetSpec] = (),
    has_abs_paths: bool = False,
) -> DbCatalogItem:
    exists = path.is_file()
    size_bytes = 0
    mtime = 0.0
    if exists:
        try:
            st = path.stat()
            size_bytes = st.st_size
            mtime = st.st_mtime
        except OSError:
            exists = False
    locked, lock_reason = _probe_sqlite_lock(db_id, path) if exists else (False, "")
    return DbCatalogItem(
        db_id=db_id,
        name=name,
        description=description,
        kind="sqlite",
        group=group,
        path=path,
        rel_display=rel_display,
        exists=exists,
        size_bytes=size_bytes,
        file_count=1 if exists else 0,
        last_modified=_format_mtime(mtime),
        companion_assets=tuple(companion_assets),
        has_abs_paths=has_abs_paths,
        locked=locked,
        lock_reason=lock_reason,
    )


def _resolve_ref_dir(project_root: Path, local_folder: str) -> Path:
    primary = project_root / "database" / local_folder
    if primary.is_dir():
        return primary
    legacy = project_root / "database" / "database" / local_folder
    if legacy.is_dir():
        return legacy
    return primary


def build_db_catalog(
    *,
    project_root: Optional[Path] = None,
    data_root: Optional[Path] = None,
    force_refresh: bool = False,
) -> List[DbCatalogItem]:
    """枚举当前工作站全部可备份/恢复的数据库（核心业务库、分析任务库、生信参考库）。"""
    proj = (Path(project_root) if project_root is not None else PROJECT_ROOT).resolve()
    data = (Path(data_root) if data_root is not None else resolve_data_root()).resolve()
    is_default_ws = proj == PROJECT_ROOT.resolve()

    items: List[DbCatalogItem] = []

    # 1. 核心业务库
    strain_companions = (
        CompanionAssetSpec(
            key="attachments",
            label="样本附件",
            path=data / "storage" / "biobank" / "attachments",
            rel_display="storage/biobank/attachments",
        ),
        CompanionAssetSpec(
            key="snapshots",
            label="同步快照",
            path=data / "storage" / "biobank" / "snapshots",
            rel_display="storage/biobank/snapshots",
        ),
    )
    items.append(
        _build_sqlite_item(
            db_id="strain",
            name="菌毒种库与配型主库",
            description="菌株台账、冻存盒排布、配型板与裂解谱、连接器配置",
            group="business",
            path=data / "database" / "strain.db",
            rel_display="database/strain.db",
            companion_assets=strain_companions,
        )
    )
    items.append(
        _build_sqlite_item(
            db_id="sequences",
            name="样本序列库",
            description="已入库菌株与噬菌体关联的 16S / WGS 等核酸序列",
            group="business",
            path=data / "database" / "sequences.db",
            rel_display="database/sequences.db",
        )
    )
    items.append(
        _build_sqlite_item(
            db_id="translations",
            name="本地术语词典库",
            description="生信专业名词与物种译名离线对照词库",
            group="business",
            path=proj / "translations.db",
            rel_display="translations.db",
        )
    )

    # 2. 分析任务库
    analysis_specs: Tuple[Tuple[str, str, str, Path, str, bool], ...] = (
        ("annotation", "基因组注释任务库", "注释任务历史、质控与文件索引（含结果路径）", proj / "database" / "annotation.db", "database/annotation.db", True),
        ("assembly", "基因组拼接任务库", "基因组组装与质控任务记录", proj / "database" / "assembly.db", "database/assembly.db", False),
        ("pan_genomics", "泛基因组分析任务库", "泛基因组比较分析任务索引", proj / "database" / "pan_genomics.db", "database/pan_genomics.db", False),
        ("phage_discovery", "前噬菌体扫描任务库", "前噬菌体预测与候选区段任务记录", proj / "database" / "phage_discovery.db", "database/phage_discovery.db", False),
        ("phage_structure", "噬菌体结构预测任务库", "结构蛋白注释与报告路径索引（含结果路径）", proj / "database" / "phage_structure.db", "database/phage_structure.db", True),
        ("analysis", "通用分析记录库", "辅助分析元数据记录", proj / "database" / "analysis.db", "database/analysis.db", False),
        ("blast_meta", "BLAST 比对任务库", "本地与在线 BLAST 任务历史及结果摘要", proj / "results" / "blast" / "blast_meta.db", "results/blast/blast_meta.db", False),
        ("annotations_v2", "BLAST 注解缓存库", "比对结果功能描述与译文缓存", proj / "results" / "annotations_v2.db", "results/annotations_v2.db", False),
        ("phylo", "系统发育分析任务库", "系统发育树构建任务与归档记录", proj / "results" / "phylo" / "phylo.db", "results/phylo/phylo.db", False),
    )
    for db_id, name, desc, db_path, rel_disp, has_abs in analysis_specs:
        items.append(
            _build_sqlite_item(
                db_id=db_id,
                name=name,
                description=desc,
                group="analysis",
                path=db_path,
                rel_display=rel_disp,
                has_abs_paths=has_abs,
            )
        )

    # 3. 生信参考库（registry.json + 内置标准目录）
    registry = load_registry_dict(proj)
    seen_folders: set[str] = set()
    for db_id in sorted(registry.keys()):
        cfg = registry[db_id]
        local_folder = str(cfg.get("local_folder") or db_id).strip().strip("/\\")
        if not local_folder:
            continue
        seen_folders.add(local_folder.replace("\\", "/").lower())
        ref_dir = _resolve_ref_dir(proj, local_folder)
        has_dir = ref_dir.is_dir()
        size_bytes, file_count, mtime = compute_dir_stats(ref_dir, force_refresh=force_refresh) if has_dir else (0, 0, 0.0)
        exists = has_dir and file_count > 0
        locked, lock_reason = _probe_reference_lock(db_id, is_default_ws)
        items.append(
            DbCatalogItem(
                db_id=db_id,
                name=str(cfg.get("name") or db_id),
                description=str(cfg.get("category") or "生信参考数据库"),
                kind="reference",
                group="reference",
                path=ref_dir,
                rel_display=f"database/{local_folder.replace(os.sep, '/')}",
                exists=exists,
                size_bytes=size_bytes,
                file_count=file_count,
                last_modified=_format_mtime(mtime),
                local_folder=local_folder.replace("\\", "/"),
                markers=_REFERENCE_MARKERS_BY_ID.get(db_id, ()),
                locked=locked,
                lock_reason=lock_reason,
            )
        )

    for db_id, rel_disp, name, desc in _BUILTIN_EXTRA_REFS:
        local_folder = rel_disp.split("/", 1)[1] if "/" in rel_disp else rel_disp
        if local_folder.lower() in seen_folders:
            continue
        ref_dir = _resolve_ref_dir(proj, local_folder)
        has_dir = ref_dir.is_dir()
        size_bytes, file_count, mtime = compute_dir_stats(ref_dir, force_refresh=force_refresh) if has_dir else (0, 0, 0.0)
        exists = has_dir and file_count > 0
        locked, lock_reason = _probe_reference_lock(db_id, is_default_ws)
        items.append(
            DbCatalogItem(
                db_id=db_id,
                name=name,
                description=desc,
                kind="reference",
                group="reference",
                path=ref_dir,
                rel_display=rel_disp,
                exists=exists,
                size_bytes=size_bytes,
                file_count=file_count,
                last_modified=_format_mtime(mtime),
                local_folder=local_folder,
                markers=_REFERENCE_MARKERS_BY_ID.get(db_id, ()),
                locked=locked,
                lock_reason=lock_reason,
            )
        )

    return items
