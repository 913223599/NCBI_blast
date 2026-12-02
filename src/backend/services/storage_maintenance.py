# -*- coding: utf-8 -*-
"""
工作站存储空间分析、安全清理与目录维护服务。

遵循分层规范：纯业务逻辑与文件系统操作封装于此服务层，
由薄路由 src/backend/routes/storage.py 调度执行。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .storage_db_sync import StorageDatabaseSyncer, collect_blast_active_locks
from src.core.resource_guard import get_safe_cpu_budget

logger = logging.getLogger("api_server.storage")

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[3]

PROTECTED_DB_SUFFIXES: Tuple[str, ...] = (
    ".db",
    ".sqlite",
    ".sqlite3",
    ".db-wal",
    ".db-shm",
    ".sqlite-wal",
    ".sqlite-shm",
)

PROTECTED_TOP_DIRS = frozenset(
    {
        "src",
        "electron-shell",
        "storage",
        "scripts",
        ".git",
        "node_modules",
        ".venv",
        ".vscode",
        ".agents",
        "docs",
        "tests",
        "tools",
        "third_party",
        "vendor",
        "resources",
        "quast",
    }
)

_MANAGED_TOP_DIRS = frozenset(
    {
        "results",
        "scratch",
        "reports",
        "archive",
        "data",
        "storage",
        "database",
        "models",
    }
)

_KNOWN_PHYLO_SUBNAMES = frozenset({"cache", "ref_cache", "workspace", "jobs"})

_REFERENCE_DB_FILE_EXTS = (".msh", ".tar", ".gz")


@dataclass(frozen=True)
class StorageGroupSpec:
    id: str
    name: str
    color: str
    sort_order: int


@dataclass(frozen=True)
class StorageCategorySpec:
    id: str
    group_id: str
    name: str
    description: str
    rel_roots: Tuple[str, ...]
    cleanable: bool = True
    cleanable_safe: bool = False
    is_reference_db: bool = False
    dynamic_results_misc: bool = False
    dynamic_app_runtime: bool = False
    skip_protected_files: bool = False


STORAGE_GROUPS: Tuple[StorageGroupSpec, ...] = (
    StorageGroupSpec("reference_dbs", "参考生物库与模型", "#0ea5e9", 1),
    StorageGroupSpec("assembly", "基因组拼接结果", "#3b82f6", 2),
    StorageGroupSpec("phylo_pan", "系统发育与泛基因组", "#8b5cf6", 3),
    StorageGroupSpec("bio_analysis", "注释、比对与噬菌体", "#10b981", 4),
    StorageGroupSpec("figures_archive", "绘图、基准与归档", "#ec4899", 5),
    StorageGroupSpec("cache", "缓存与临时文件", "#f59e0b", 6),
    StorageGroupSpec("protected", "核心数据与程序环境", "#64748b", 7),
)

STORAGE_CATEGORIES: Tuple[StorageCategorySpec, ...] = (
    # 1. 缓存与临时文件 (cleanable_safe=True)
    StorageCategorySpec(
        id="results_cache",
        group_id="cache",
        name="分析工具缓存",
        description="CheckV 等工具运行生成的中间缓存文件，清理后按需重建。",
        rel_roots=("results/cache",),
        cleanable=True,
        cleanable_safe=True,
    ),
    StorageCategorySpec(
        id="results_extracted",
        group_id="cache",
        name="解压临时产物",
        description="压缩序列或归档文件上传后解压产生的临时目录。",
        rel_roots=("results/extracted",),
        cleanable=True,
        cleanable_safe=True,
    ),
    StorageCategorySpec(
        id="staged_uploads",
        group_id="cache",
        name="上传暂存区",
        description="前端表单上传的原始暂存文件，任务提交后可安全腾退。",
        rel_roots=("results/staged_uploads",),
        cleanable=True,
        cleanable_safe=True,
    ),
    StorageCategorySpec(
        id="phylo_cache",
        group_id="cache",
        name="系统发育工作区与缓存",
        description="发育树比对临时工作区及参考缓存，不影响已生成的发育树任务结果。",
        rel_roots=("results/phylo/cache", "results/phylo/ref_cache", "results/phylo/workspace"),
        cleanable=True,
        cleanable_safe=True,
    ),
    StorageCategorySpec(
        id="diversity_checkpoints",
        group_id="cache",
        name="多样性断点检查点",
        description="BLAST 多样性长任务的断点续算中间状态文件。",
        rel_roots=("results/diversity_checkpoints",),
        cleanable=True,
        cleanable_safe=True,
    ),
    StorageCategorySpec(
        id="email_temp",
        group_id="cache",
        name="邮件附件与发送缓存",
        description="自动化流水线下载或打包待发送的临时邮件附件。",
        rel_roots=("results/email_downloads", "results/email_sends"),
        cleanable=True,
        cleanable_safe=True,
    ),
    StorageCategorySpec(
        id="scratch_temp",
        group_id="cache",
        name="临时演练目录",
        description="本地调试与脚本运行时生成的临时输出文件。",
        rel_roots=("scratch",),
        cleanable=True,
        cleanable_safe=True,
    ),
    # 2. 基因组拼接结果
    StorageCategorySpec(
        id="results_assembly",
        group_id="assembly",
        name="基因组拼接组装结果",
        description="Unicycler / Flye / NGCS 拼接生成的 FASTA、组装图与质控目录。",
        rel_roots=("results/assembly",),
        cleanable=True,
        cleanable_safe=False,
    ),
    # 3. 系统发育与泛基因组
    StorageCategorySpec(
        id="results_phylo_jobs",
        group_id="phylo_pan",
        name="系统发育分析任务产物",
        description="已完成系统发育树构建任务的输出目录（受保护的 phylo.db 元数据不在此列）。",
        rel_roots=("results/phylo/jobs",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="results_pan_genomics",
        group_id="phylo_pan",
        name="泛基因组分析产物",
        description="核心/附着基因矩阵、Pangenome 图表及簇分析输出目录。",
        rel_roots=("results/pan_genomics",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="results_comparison",
        group_id="phylo_pan",
        name="基因组比对对比结果",
        description="多基因组共线性与特征比对历史产物。",
        rel_roots=("results/comparison",),
        cleanable=True,
        cleanable_safe=False,
    ),
    # 4. 注释、比对与噬菌体
    StorageCategorySpec(
        id="results_annotations",
        group_id="bio_analysis",
        name="基因组注释输出",
        description="Prokka / Bakta / Pharokka 生成的 GBK、GFF 与功能注释产物。",
        rel_roots=("results/annotations",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="results_phage_discovery",
        group_id="bio_analysis",
        name="前噬菌体扫描结果",
        description="前噬菌体预测、边界识别与评分报告目录。",
        rel_roots=("results/phage_discovery",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="results_phage_structure",
        group_id="bio_analysis",
        name="噬菌体结构预测结果",
        description="噬菌体蛋白结构与形态特征推理输出目录。",
        rel_roots=("results/phage_structure",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="results_blast",
        group_id="bio_analysis",
        name="BLAST 比对结果目录",
        description="各批次序列比对结果报告目录（核心索引库 blast_meta.db 已自动保护）。",
        rel_roots=("results/blast",),
        cleanable=True,
        cleanable_safe=False,
        skip_protected_files=True,
    ),
    StorageCategorySpec(
        id="results_protein_search",
        group_id="bio_analysis",
        name="蛋白序列搜索结果",
        description="本地蛋白库 FASTA 检索输出产物。",
        rel_roots=("results/protein_fasta_search",),
        cleanable=True,
        cleanable_safe=False,
    ),
    # 5. 绘图、基准与归档
    StorageCategorySpec(
        id="results_figure_studio",
        group_id="figures_archive",
        name="科研绘图工坊产物",
        description="进化树、VIRIDIC 矩阵与共线性图渲染生成的 SVG/PNG 文件。",
        rel_roots=("results/figure_studio",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="results_benchmarks",
        group_id="figures_archive",
        name="基准测评与验证报告",
        description="算法测试集评估报告与性能基准输出。",
        rel_roots=("results/benchmarks",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="results_misc",
        group_id="figures_archive",
        name="其他结果文件",
        description="results 根目录下未归入标准分析子目录的零散文件夹与导出文件。",
        rel_roots=("results",),
        cleanable=True,
        cleanable_safe=False,
        dynamic_results_misc=True,
        skip_protected_files=True,
    ),
    StorageCategorySpec(
        id="reports_dir",
        group_id="figures_archive",
        name="导出分析报告",
        description="集中导出的汇总报告与报表文件。",
        rel_roots=("reports",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="archive_dir",
        group_id="figures_archive",
        name="历史归档目录",
        description="归档留存的历史备份包与旧版数据快照。",
        rel_roots=("archive",),
        cleanable=True,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="data_dir",
        group_id="figures_archive",
        name="工作区输入与参考样例",
        description="本地存放的测序原始压缩包、验证集与参考输入序列，清理前请确认无需再用。",
        rel_roots=("data",),
        cleanable=True,
        cleanable_safe=False,
    ),
    # 6. 大型参考生物库与模型权重（可按需卸载重装）
    StorageCategorySpec(
        id="bio_reference_dbs",
        group_id="reference_dbs",
        name="参考生物库与模型权重",
        description="包含 CDD/Pfam、Phold、CheckV、16S、Mash 分片与 AI 权重等大型离线资源；删除后可在「本地数据库」面板按需重装。",
        rel_roots=("database", "models"),
        cleanable=True,
        cleanable_safe=False,
        is_reference_db=True,
    ),
    # 7. 核心受保护数据与运行环境（禁止删除）
    StorageCategorySpec(
        id="biobank_storage",
        group_id="protected",
        name="菌毒种库实物与附件",
        description="菌株冻存图片、附件与生物样本库文件，已启用强保护不可误删。",
        rel_roots=("storage",),
        cleanable=False,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="app_databases",
        group_id="protected",
        name="核心业务数据库与索引元数据",
        description="菌毒种库、任务队列、词典翻译库及数据库清单配置，禁止删除。",
        rel_roots=("database", "results"),
        cleanable=False,
        cleanable_safe=False,
    ),
    StorageCategorySpec(
        id="app_runtime",
        group_id="protected",
        name="程序本体、工具链与运行环境",
        description="应用源码、内置生信二进制工具、Python 虚拟环境、Electron 壳与版本仓等运行基础组件。",
        rel_roots=(".",),
        cleanable=False,
        cleanable_safe=False,
        dynamic_app_runtime=True,
    ),
)

_CATEGORY_MAP: Dict[str, StorageCategorySpec] = {c.id: c for c in STORAGE_CATEGORIES}
_GROUP_MAP: Dict[str, StorageGroupSpec] = {g.id: g for g in STORAGE_GROUPS}

# results/ 下已被显式分类占用的一级条目名称（不含受保护 .db 文件）
_KNOWN_RESULTS_TOP_NAMES = frozenset(
    {
        "cache",
        "extracted",
        "staged_uploads",
        "phylo",
        "diversity_checkpoints",
        "email_downloads",
        "email_sends",
        "assembly",
        "pan_genomics",
        "comparison",
        "annotations",
        "phage_discovery",
        "phage_structure",
        "blast",
        "protein_fasta_search",
        "figure_studio",
        "benchmarks",
    }
)


def is_protected_filename(name: str) -> bool:
    """判断文件名是否属于受保护的 SQLite 数据库或日志附属文件。"""
    lowered = name.lower()
    return any(lowered.endswith(suffix) for suffix in PROTECTED_DB_SUFFIXES)


def _scan_path_stats(target: Path, skip_protected: bool = False) -> Tuple[int, int, float]:
    """
    使用 os.scandir 显式栈遍历统计目录或单个文件的字节数、文件数与最新修改时间。
    自动跳过符号链接以防环形引用或越界遍历。
    """
    if not target.exists() or target.is_symlink():
        return 0, 0, 0.0
    try:
        if target.is_file():
            if skip_protected and is_protected_filename(target.name):
                return 0, 0, 0.0
            st = target.stat()
            return st.st_size, 1, float(st.st_mtime)
    except OSError as exc:
        logger.debug("读取文件状态失败 (%s): %s", target, exc)
        return 0, 0, 0.0

    total_bytes = 0
    file_count = 0
    latest_mtime = 0.0

    stack: List[Path] = [target]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            if skip_protected and is_protected_filename(entry.name):
                                continue
                            st = entry.stat(follow_symlinks=False)
                            total_bytes += st.st_size
                            file_count += 1
                            if st.st_mtime > latest_mtime:
                                latest_mtime = float(st.st_mtime)
                    except OSError as exc:
                        logger.debug("读取目录条目失败 (%s): %s", entry.path, exc)
        except OSError as exc:
            logger.debug("扫描目录失败 (%s): %s", current, exc)

    if file_count == 0:
        try:
            latest_mtime = float(target.stat().st_mtime)
        except OSError:
            latest_mtime = 0.0
    return total_bytes, file_count, latest_mtime


def _clear_readonly_tree(root: Path) -> None:
    """清除目录树下的只读权限位，便于 Windows 下清理受保护标志的构建产物。"""
    for dirpath, dirnames, filenames in os.walk(root):
        for name in filenames:
            fp = os.path.join(dirpath, name)
            try:
                os.chmod(fp, stat.S_IWRITE | stat.S_IREAD)
            except OSError as exc:
                logger.debug("清除文件只读位失败 (%s): %s", fp, exc)
        for name in dirnames:
            dp = os.path.join(dirpath, name)
            try:
                os.chmod(dp, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            except OSError as exc:
                logger.debug("清除目录只读位失败 (%s): %s", dp, exc)


def _delete_resolved_entry(resolved: Path) -> None:
    """物理删除单个文件或目录，不跟随符号链接。"""
    if resolved.is_symlink() or resolved.is_file():
        try:
            resolved.unlink()
        except PermissionError:
            os.chmod(resolved, stat.S_IWRITE | stat.S_IREAD)
            resolved.unlink()
        return
    if resolved.is_dir():
        try:
            shutil.rmtree(resolved)
        except PermissionError:
            _clear_readonly_tree(resolved)
            shutil.rmtree(resolved)


def _safe_resolve_under_root(project_root: Path, target: Path) -> Optional[Path]:
    """校验路径解析后仍处于 project_root 内（阻止 symlink/junction 逃逸）。"""
    try:
        root_resolved = project_root.resolve()
        target_resolved = target.resolve()
    except OSError:
        return None
    if not target_resolved.is_relative_to(root_resolved):
        return None
    return target_resolved


def _register_lock_path(
    locked: Dict[Path, str],
    resolved_root: Path,
    candidate: Optional[str | Path],
    reason: str,
) -> None:
    if not candidate:
        return
    p = Path(candidate)
    if not p.is_absolute():
        p = resolved_root / p
    safe_p = _safe_resolve_under_root(resolved_root, p)
    if safe_p is not None and safe_p != resolved_root:
        locked[safe_p] = reason


def _collect_assembly_locks(locked: Dict[Path, str], resolved_root: Path) -> None:
    try:
        from ...core.assembly_db import assembly_db

        if not assembly_db.db_path.exists():
            return
        for task in assembly_db.get_incomplete_tasks():
            tid = str(task.get("id") or "").strip()
            tname = str(task.get("name") or "").strip()
            if tid:
                _register_lock_path(locked, resolved_root, resolved_root / "results" / "assembly" / tid, "基因组拼接任务正在运行或排队中")
            if tname:
                _register_lock_path(locked, resolved_root, resolved_root / "results" / "assembly" / tname, "基因组拼接任务正在运行或排队中")
    except Exception as exc:
        logger.debug("检测拼接活跃任务失败（已降级跳过）: %s", exc)


def _collect_analysis_locks(locked: Dict[Path, str], resolved_root: Path) -> None:
    specs = (
        ("src.analysis.annotation.db", "annotation_db", "annotations", "基因组注释任务正在运行或排队中", True),
        ("src.analysis.pan_genomics.db", "pan_genomics_db", "pan_genomics", "泛基因组分析任务正在运行或排队中", True),
        ("src.analysis.phage_finder.db", "phage_discovery_db", "phage_discovery", "前噬菌体扫描任务正在运行中", False),
        ("src.analysis.phage_structure.db", "phage_structure_db", "phage_structure", "噬菌体结构预测任务正在运行中", False),
    )
    for mod_path, attr_name, folder_name, reason, has_incomplete in specs:
        try:
            mod = __import__(mod_path, fromlist=[attr_name])
            db_obj = getattr(mod, attr_name)
            if not db_obj.db_path.exists():
                continue
            rows = (
                db_obj.get_incomplete_tasks()
                if has_incomplete
                else (db_obj.list_tasks(limit=50) if hasattr(db_obj, "list_tasks") else db_obj.list_history(limit=50))
            )
            for task in rows:
                if not has_incomplete and task.get("status") not in ("running", "queued", "pending"):
                    continue
                _register_lock_path(locked, resolved_root, task.get("result_path"), reason)
                tid = str(task.get("task_id") or "").strip()
                if tid:
                    _register_lock_path(locked, resolved_root, resolved_root / "results" / folder_name / tid, reason)
        except Exception as exc:
            logger.debug("检测 %s 活跃任务失败（已降级跳过）: %s", attr_name, exc)


def _collect_phylo_locks(locked: Dict[Path, str], resolved_root: Path) -> None:
    try:
        from ...phylo.pipeline.executor import get_phylo_executor

        for job in get_phylo_executor().get_active_jobs():
            if getattr(job, "status", "") in ("running", "queued", "pending"):
                jid = (getattr(job, "job_id", "") or "").strip()
                if jid:
                    _register_lock_path(locked, resolved_root, resolved_root / "results" / "phylo" / "jobs" / jid, "系统发育树任务正在运行中")
    except Exception as exc:
        logger.debug("检测系统发育树活跃任务失败（已降级跳过）: %s", exc)


def _collect_local_db_locks(locked: Dict[Path, str], resolved_root: Path) -> None:
    """在非默认工作区根目录下直接只读查询本地 SQLite 库中的运行中任务。"""
    specs = (
        ("database/assembly.db", "assembly_tasks", "id", "results/assembly", "基因组拼接任务正在运行或排队中"),
        ("database/annotation.db", "annotation_tasks", "task_id", "results/annotations", "基因组注释任务正在运行或排队中"),
        ("database/pan_genomics.db", "pan_genomics_tasks", "task_id", "results/pan_genomics", "泛基因组分析任务正在运行或排队中"),
        ("database/phage_discovery.db", "phage_scan_tasks", "task_id", "results/phage_discovery", "前噬菌体扫描任务正在运行中"),
        ("database/phage_structure.db", "phage_structure_tasks", "task_id", "results/phage_structure", "噬菌体结构预测任务正在运行中"),
        ("results/phylo/phylo.db", "phylo_jobs", "job_id", "results/phylo/jobs", "系统发育树任务正在运行中"),
    )
    for db_rel, table_name, id_col, out_rel, reason in specs:
        db_path = resolved_root / db_rel
        if not db_path.is_file():
            continue
        try:
            with closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
                    (table_name,),
                ).fetchone()
                if not exists:
                    continue
                rows = conn.execute(
                    f"SELECT {id_col} FROM {table_name} WHERE LOWER(status) IN ('running', 'pending', 'queued')"
                ).fetchall()
                for (tid,) in rows:
                    tid_str = str(tid or "").strip()
                    if tid_str:
                        _register_lock_path(locked, resolved_root, resolved_root / out_rel / tid_str, reason)
        except Exception as exc:
            logger.debug("检测 %s 活跃任务失败（已降级跳过）: %s", db_rel, exc)


def _collect_bio_db_update_locks(locked: Dict[Path, str], resolved_root: Path) -> None:
    """若本地数据库面板正在下载或重建某个生物库，锁定对应目录禁止同时清理。"""
    if resolved_root != DEFAULT_PROJECT_ROOT.resolve():
        return
    try:
        import sys as _sys

        mod = _sys.modules.get("src.backend.utils.bio_db_manager")
        mgr = getattr(mod, "bio_db_manager", None) if mod is not None else None
        if mgr is None:
            return
        for db_id, db_obj in getattr(mgr, "dbs", {}).items():
            if hasattr(mgr, "is_updating") and mgr.is_updating(db_id):
                folder = getattr(db_obj, "local_folder", None) or db_id
                _register_lock_path(
                    locked,
                    resolved_root,
                    resolved_root / "database" / str(folder),
                    f"生物数据库 {db_id} 正在更新中",
                )
    except Exception as exc:
        logger.debug("检测生物数据库更新锁失败（已降级跳过）: %s", exc)


def _collect_default_active_paths(project_root: Path) -> Dict[Path, str]:
    """收集当前运行中或排队中的后台任务关联路径，避免清理正在写入的工作目录。"""
    locked: Dict[Path, str] = {}
    resolved_root = project_root.resolve()
    if resolved_root == DEFAULT_PROJECT_ROOT.resolve():
        _collect_assembly_locks(locked, resolved_root)
        _collect_analysis_locks(locked, resolved_root)
        _collect_phylo_locks(locked, resolved_root)
        _collect_bio_db_update_locks(locked, resolved_root)
    else:
        _collect_local_db_locks(locked, resolved_root)
    collect_blast_active_locks(locked, resolved_root)
    return locked


class StorageMaintenanceService:
    """工作站存储空间扫描、明细检索与安全清理服务。"""

    def __init__(
        self,
        project_root: Optional[Path] = None,
        active_paths_provider: Optional[Callable[[], Dict[Path, str]]] = None,
    ) -> None:
        self.project_root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
        self._active_paths_provider = active_paths_provider

    def _get_active_locks(self) -> Dict[Path, str]:
        if self._active_paths_provider is not None:
            raw = self._active_paths_provider()
            normalized: Dict[Path, str] = {}
            for p, reason in raw.items():
                safe_p = _safe_resolve_under_root(self.project_root, Path(p))
                if safe_p is not None:
                    normalized[safe_p] = reason
            return normalized
        return _collect_default_active_paths(self.project_root)

    def _check_lock(self, resolved_target: Path, locks: Dict[Path, str]) -> Optional[str]:
        for active_path, reason in locks.items():
            if (
                resolved_target == active_path
                or resolved_target.is_relative_to(active_path)
                or active_path.is_relative_to(resolved_target)
            ):
                return reason
        return None

    def _collect_category_entries(self, spec: StorageCategorySpec) -> List[Path]:
        """收集某个分类下的一级目标条目路径（不返回根目录自身）。"""
        entries: List[Path] = []
        if spec.id == "app_databases":
            entries.extend(self._collect_app_database_files())
            return entries
        if spec.id == "bio_reference_dbs":
            entries.extend(self._collect_reference_db_entries())
            return entries
        if spec.dynamic_app_runtime:
            for child in sorted(self.project_root.iterdir(), key=lambda p: p.name.lower()):
                if child.is_symlink():
                    continue
                if child.name in _MANAGED_TOP_DIRS:
                    continue
                if child.is_file() and is_protected_filename(child.name):
                    continue
                entries.append(child)
            return entries
        if spec.dynamic_results_misc:
            results_dir = self.project_root / "results"
            if results_dir.is_dir():
                for child in sorted(results_dir.iterdir(), key=lambda p: p.name.lower()):
                    if child.is_symlink():
                        continue
                    if child.name in _KNOWN_RESULTS_TOP_NAMES or is_protected_filename(child.name):
                        continue
                    entries.append(child)
            phylo_dir = results_dir / "phylo"
            if phylo_dir.is_dir():
                for child in sorted(phylo_dir.iterdir(), key=lambda p: p.name.lower()):
                    if child.is_symlink():
                        continue
                    if child.name in _KNOWN_PHYLO_SUBNAMES or is_protected_filename(child.name):
                        continue
                    entries.append(child)
            return entries

        for rel_root in spec.rel_roots:
            root_dir = self.project_root / rel_root
            if not root_dir.is_dir() or root_dir.is_symlink():
                continue
            for child in sorted(root_dir.iterdir(), key=lambda p: p.name.lower()):
                if child.is_symlink():
                    continue
                if spec.skip_protected_files and is_protected_filename(child.name):
                    continue
                entries.append(child)
        return entries

    def _collect_app_database_files(self) -> List[Path]:
        """收集核心业务 SQLite 数据库与数据库元数据文件（只读展示用）。"""
        files: List[Path] = []
        for child in sorted(self.project_root.iterdir(), key=lambda p: p.name.lower()):
            if child.is_file() and not child.is_symlink() and is_protected_filename(child.name):
                files.append(child)

        db_root = self.project_root / "database"
        if db_root.is_dir():
            for child in sorted(db_root.iterdir(), key=lambda p: p.name.lower()):
                if child.is_symlink():
                    continue
                if child.name == "__pycache__":
                    files.append(child)
                    continue
                if child.is_file() and child.suffix.lower() not in _REFERENCE_DB_FILE_EXTS:
                    files.append(child)

        for sub in (
            self.project_root / "results",
            self.project_root / "results" / "phylo",
            self.project_root / "results" / "blast",
        ):
            if sub.is_dir():
                for child in sorted(sub.iterdir(), key=lambda p: p.name.lower()):
                    if child.is_file() and not child.is_symlink() and is_protected_filename(child.name):
                        files.append(child)
        return files

    def _collect_reference_db_entries(self) -> List[Path]:
        """收集大型参考生物库子目录、Mash 库分片与模型权重目录。"""
        entries: List[Path] = []
        db_root = self.project_root / "database"
        if db_root.is_dir():
            for child in sorted(db_root.iterdir(), key=lambda p: p.name.lower()):
                if child.is_symlink() or child.name == "__pycache__":
                    continue
                if child.is_dir() or child.suffix.lower() in _REFERENCE_DB_FILE_EXTS:
                    entries.append(child)
        models_dir = self.project_root / "models"
        if models_dir.is_dir():
            for child in sorted(models_dir.iterdir(), key=lambda p: p.name.lower()):
                if not child.is_symlink():
                    entries.append(child)
        return entries

    def _scan_category_summary(self, spec: StorageCategorySpec) -> Dict[str, Any]:
        entries = self._collect_category_entries(spec)
        total_bytes = 0
        total_files = 0
        latest_mtime = 0.0
        for entry in entries:
            b_size, f_count, mtime = _scan_path_stats(entry, skip_protected=spec.skip_protected_files)
            total_bytes += b_size
            total_files += f_count
            if mtime > latest_mtime:
                latest_mtime = mtime

        return {
            "id": spec.id,
            "group_id": spec.group_id,
            "name": spec.name,
            "description": spec.description,
            "rel_roots": list(spec.rel_roots),
            "size_bytes": total_bytes,
            "item_count": len(entries),
            "file_count": total_files,
            "last_modified": latest_mtime,
            "cleanable": spec.cleanable,
            "cleanable_safe": spec.cleanable_safe,
            "is_reference_db": spec.is_reference_db,
        }

    def get_overview(self) -> Dict[str, Any]:
        """扫描工作站各目录空间占用，返回总览、分类与分组汇总。"""
        t0 = time.monotonic()
        max_workers = max(2, get_safe_cpu_budget(reserve_cores=2, max_cap=6))

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            category_summaries = list(pool.map(self._scan_category_summary, STORAGE_CATEGORIES))

        group_totals: Dict[str, Dict[str, int]] = {
            g.id: {"size_bytes": 0, "file_count": 0, "item_count": 0}
            for g in STORAGE_GROUPS
        }
        cleanable_cache_bytes = 0
        cleanable_workspace_bytes = 0
        cleanable_total_bytes = 0
        protected_bytes = 0
        reference_db_bytes = 0
        runtime_bytes = 0
        workspace_used_bytes = 0
        total_used_bytes = 0
        total_file_count = 0

        for cat in category_summaries:
            gid = cat["group_id"]
            size_b = int(cat["size_bytes"])
            files_c = int(cat["file_count"])
            group_totals[gid]["size_bytes"] += size_b
            group_totals[gid]["file_count"] += files_c
            group_totals[gid]["item_count"] += int(cat["item_count"])
            total_used_bytes += size_b
            total_file_count += files_c

            if cat["cleanable"]:
                cleanable_total_bytes += size_b
                if cat["is_reference_db"]:
                    reference_db_bytes += size_b
                else:
                    cleanable_workspace_bytes += size_b
                    workspace_used_bytes += size_b
                    if cat["cleanable_safe"]:
                        cleanable_cache_bytes += size_b
            else:
                protected_bytes += size_b
                if cat["id"] == "app_runtime":
                    runtime_bytes += size_b
                else:
                    workspace_used_bytes += size_b

        groups_payload = [
            {
                "id": g.id,
                "name": g.name,
                "color": g.color,
                "sort_order": g.sort_order,
                "size_bytes": group_totals[g.id]["size_bytes"],
                "file_count": group_totals[g.id]["file_count"],
                "item_count": group_totals[g.id]["item_count"],
            }
            for g in STORAGE_GROUPS
        ]

        try:
            disk = shutil.disk_usage(self.project_root)
            disk_total = disk.total
            disk_used = disk.used
            disk_free = disk.free
        except OSError as exc:
            logger.warning("读取磁盘容量信息失败: %s", exc)
            disk_total, disk_used, disk_free = 0, 0, 0

        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        return {
            "success": True,
            "project_root_name": self.project_root.name,
            "scanned_at": time.time(),
            "scan_duration_ms": elapsed_ms,
            "disk_total_bytes": disk_total,
            "disk_used_bytes": disk_used,
            "disk_free_bytes": disk_free,
            "workspace_used_bytes": workspace_used_bytes,
            "reference_db_bytes": reference_db_bytes,
            "runtime_bytes": runtime_bytes,
            "total_used_bytes": total_used_bytes,
            "total_file_count": total_file_count,
            "cleanable_cache_bytes": cleanable_cache_bytes,
            "cleanable_workspace_bytes": cleanable_workspace_bytes,
            "cleanable_total_bytes": cleanable_total_bytes,
            "protected_bytes": protected_bytes,
            "groups": groups_payload,
            "categories": category_summaries,
        }

    def list_category_items(
        self,
        category_id: str,
        sort_by: str = "size",
        order: str = "desc",
        min_age_days: int = 0,
        min_size_mb: float = 0.0,
        query: str = "",
    ) -> Dict[str, Any]:
        """列出指定分类下的明细条目，支持排序、按天数/大小/关键词过滤与任务锁标记。"""
        spec = _CATEGORY_MAP.get(category_id)
        if spec is None:
            raise ValueError(f"未知的存储分类标识: {category_id}")

        locks = self._get_active_locks()
        entries = self._collect_category_entries(spec)
        now = time.time()
        min_mtime_cutoff = now - float(min_age_days) * 86400.0 if min_age_days > 0 else None
        min_bytes_cutoff = int(float(min_size_mb) * 1024 * 1024) if min_size_mb > 0 else 0
        q_lower = query.strip().lower()

        items: List[Dict[str, Any]] = []
        total_bytes = 0
        for entry in entries:
            resolved = _safe_resolve_under_root(self.project_root, entry)
            if resolved is None:
                continue
            rel_path = resolved.relative_to(self.project_root).as_posix()
            if q_lower and q_lower not in entry.name.lower() and q_lower not in rel_path.lower():
                continue

            b_size, f_count, mtime = _scan_path_stats(resolved, skip_protected=spec.skip_protected_files)
            if min_mtime_cutoff is not None and mtime > min_mtime_cutoff:
                continue
            if b_size < min_bytes_cutoff:
                continue

            lock_reason = self._check_lock(resolved, locks)
            is_locked = (not spec.cleanable) or (lock_reason is not None)
            if not spec.cleanable and not lock_reason:
                lock_reason = "核心受保护数据，禁止通过清理功能删除"

            items.append(
                {
                    "name": entry.name,
                    "rel_path": rel_path,
                    "is_dir": entry.is_dir(),
                    "size_bytes": b_size,
                    "file_count": f_count,
                    "mtime": mtime,
                    "locked": is_locked,
                    "lock_reason": lock_reason or "",
                }
            )
            total_bytes += b_size

        reverse = order.lower() != "asc"
        if sort_by == "mtime":
            items.sort(key=lambda item: float(item["mtime"]), reverse=reverse)
        elif sort_by == "name":
            items.sort(key=lambda item: str(item["name"]).lower(), reverse=reverse)
        else:
            items.sort(key=lambda item: int(item["size_bytes"]), reverse=reverse)

        group_spec = _GROUP_MAP[spec.group_id]
        return {
            "success": True,
            "category": {
                "id": spec.id,
                "group_id": spec.group_id,
                "group_name": group_spec.name,
                "group_color": group_spec.color,
                "name": spec.name,
                "description": spec.description,
                "rel_roots": list(spec.rel_roots),
                "cleanable": spec.cleanable,
                "cleanable_safe": spec.cleanable_safe,
            },
            "total_bytes": total_bytes,
            "total_count": len(items),
            "items": items,
        }

    def _is_within_reference_db_targets(self, resolved: Path) -> bool:
        """校验路径是否属于可按需清理的参考生物库目录、分片文件或模型目录。"""
        db_root = (self.project_root / "database").resolve()
        if resolved.parent == db_root:
            if resolved.is_dir() and resolved.name != "__pycache__":
                return True
            if resolved.is_file() and resolved.suffix.lower() in _REFERENCE_DB_FILE_EXTS:
                return True
            return False
        models_dir = (self.project_root / "models").resolve()
        if resolved != models_dir and resolved.is_relative_to(models_dir):
            return True
        return False

    def _is_within_cleanable_roots(self, resolved: Path) -> bool:
        """校验路径是否严格落在允许清理分类的子项范围内（非根目录自身）。"""
        for spec in STORAGE_CATEGORIES:
            if not spec.cleanable:
                continue
            if spec.is_reference_db:
                if self._is_within_reference_db_targets(resolved):
                    return True
                continue
            if spec.dynamic_results_misc:
                results_dir = (self.project_root / "results").resolve()
                if (
                    resolved.parent == results_dir
                    and resolved.name not in _KNOWN_RESULTS_TOP_NAMES
                    and not is_protected_filename(resolved.name)
                ):
                    return True
                phylo_dir = results_dir / "phylo"
                if (
                    resolved.parent == phylo_dir
                    and resolved.name not in _KNOWN_PHYLO_SUBNAMES
                    and not is_protected_filename(resolved.name)
                ):
                    return True
                continue
            for rel_root in spec.rel_roots:
                allowed_root = (self.project_root / rel_root).resolve()
                if resolved != allowed_root and resolved.is_relative_to(allowed_root):
                    return True
        return False

    def _validate_deletable_target(
        self, raw_rel_path: str, locks: Dict[Path, str]
    ) -> Tuple[Optional[Path], Optional[str], Optional[str], Optional[str]]:
        """
        6 重安全删除校验：
        返回 (resolved_path, canonical_rel_path, skip_reason, fail_reason)。
        """
        cleaned = (raw_rel_path or "").strip().replace("\\", "/")
        if not cleaned:
            return None, None, None, "目标路径为空"

        candidate = Path(cleaned)
        if candidate.is_absolute() or ".." in candidate.parts:
            return None, None, None, f"非法路径（禁止绝对路径或父级跳转）: {cleaned}"

        target = self.project_root / candidate
        if not target.exists() and not target.is_symlink():
            return None, None, None, f"目标路径不存在: {cleaned}"

        if target.is_symlink():
            return None, None, None, f"禁止删除符号链接目标: {cleaned}"

        resolved = _safe_resolve_under_root(self.project_root, target)
        if resolved is None or resolved == self.project_root:
            return None, None, None, f"路径越界或指向工作区根目录: {cleaned}"

        rel_posix = resolved.relative_to(self.project_root).as_posix()
        top_part = resolved.relative_to(self.project_root).parts[0]
        if top_part in PROTECTED_TOP_DIRS:
            return None, None, None, f"受保护目录禁止清理: {rel_posix}"

        if is_protected_filename(resolved.name):
            return None, None, None, f"受保护核心数据库文件禁止清理: {rel_posix}"

        if not self._is_within_cleanable_roots(resolved):
            return None, None, None, f"目标不在允许清理的子项白名单内: {rel_posix}"

        lock_reason = self._check_lock(resolved, locks)
        if lock_reason is not None:
            return None, rel_posix, lock_reason, None

        return resolved, rel_posix, None, None

    def delete_items(self, rel_paths: Sequence[str]) -> Dict[str, Any]:
        """批量安全删除指定相对路径条目，返回释放字节数与跳过/失败明细。"""
        locks = self._get_active_locks()
        deleted_items: List[Dict[str, Any]] = []
        skipped_items: List[Dict[str, str]] = []
        failed_items: List[Dict[str, str]] = []
        freed_bytes = 0

        seen: set[str] = set()
        for raw_path in rel_paths:
            key = (raw_path or "").strip().replace("\\", "/")
            if key and key in seen:
                continue
            if key:
                seen.add(key)

            resolved, rel_posix, skip_reason, fail_reason = self._validate_deletable_target(raw_path, locks)
            if skip_reason is not None:
                skipped_items.append({"rel_path": rel_posix or raw_path, "reason": skip_reason})
                continue
            if fail_reason is not None or resolved is None or rel_posix is None:
                failed_items.append({"rel_path": raw_path, "reason": fail_reason or "校验失败"})
                continue

            size_before, _, _ = _scan_path_stats(resolved, skip_protected=True)
            try:
                _delete_resolved_entry(resolved)
                deleted_items.append({"rel_path": rel_posix, "freed_bytes": size_before})
                freed_bytes += size_before
            except Exception as exc:
                logger.warning("删除存储条目失败 (%s): %s", rel_posix, exc)
                failed_items.append({"rel_path": rel_posix, "reason": str(exc)})

        db_sync = StorageDatabaseSyncer(self.project_root).sync_deleted_paths(
            [str(item["rel_path"]) for item in deleted_items]
        )

        return {
            "success": len(failed_items) == 0,
            "deleted_count": len(deleted_items),
            "freed_bytes": freed_bytes,
            "deleted_items": deleted_items,
            "skipped_items": skipped_items,
            "failed_items": failed_items,
            "db_sync": db_sync,
        }

    def clean_safe_cache(self) -> Dict[str, Any]:
        """一键安全清理所有标记为 cleanable_safe=True 的缓存目录内部子项。"""
        target_rel_paths: List[str] = []
        for spec in STORAGE_CATEGORIES:
            if not (spec.cleanable and spec.cleanable_safe):
                continue
            for entry in self._collect_category_entries(spec):
                resolved = _safe_resolve_under_root(self.project_root, entry)
                if resolved is not None:
                    target_rel_paths.append(resolved.relative_to(self.project_root).as_posix())

        result = self.delete_items(target_rel_paths)
        result["cleaned_categories"] = [
            spec.id for spec in STORAGE_CATEGORIES if spec.cleanable and spec.cleanable_safe
        ]
        return result

    def open_directory(self, rel_path: str) -> Dict[str, Any]:
        """在系统文件管理器中打开指定相对路径所在目录。"""
        cleaned = (rel_path or "").strip().replace("\\", "/")
        if not cleaned:
            target = self.project_root / "results"
        else:
            candidate = Path(cleaned)
            if candidate.is_absolute() or ".." in candidate.parts:
                raise ValueError(f"非法目录路径: {cleaned}")
            target = self.project_root / candidate

        resolved = _safe_resolve_under_root(self.project_root, target)
        if resolved is None or not resolved.exists():
            raise FileNotFoundError(f"目标目录不存在: {cleaned}")

        folder = resolved if resolved.is_dir() else resolved.parent
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(folder))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            logger.warning("打开系统文件管理器失败 (%s): %s", folder, exc)
            raise RuntimeError(f"无法打开目录: {exc}") from exc

        return {
            "success": True,
            "opened_path": folder.relative_to(self.project_root).as_posix()
            if folder != self.project_root
            else ".",
        }


_STORAGE_SERVICE: Optional[StorageMaintenanceService] = None


def get_storage_maintenance_service() -> StorageMaintenanceService:
    global _STORAGE_SERVICE
    if _STORAGE_SERVICE is None:
        _STORAGE_SERVICE = StorageMaintenanceService()
    return _STORAGE_SERVICE


__all__: Iterable[str] = [
    "StorageMaintenanceService",
    "get_storage_maintenance_service",
    "STORAGE_GROUPS",
    "STORAGE_CATEGORIES",
]
