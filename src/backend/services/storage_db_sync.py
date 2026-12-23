# -*- coding: utf-8 -*-
"""
存储清理与各功能模块 SQLite 数据库 / 进程内缓存同步联动服务。

职责：
1. 根据已成功物理删除的目录相对路径，精准清理对应功能模块的 SQLite 任务记录；
2. 同步清理菌毒种库关联表 sample_analysis_links 中的失效关联；
3. 仅在已加载实例的前提下驱逐进程内任务缓存与等待队列，避免重启后或内存态残留；
4. 补齐 BLAST 运行态任务的活跃锁探测，防止清理正在执行的 BLAST 任务目录。
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import logging
from pathlib import Path
import sqlite3
import sys
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger("api_server.storage_sync")

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class TaskDbTarget:
    module: str
    prefix_parts: Tuple[str, ...]
    db_rel_path: str
    table_specs: Tuple[Tuple[str, str], ...]
    module_aliases: Tuple[str, ...]


TASK_DB_TARGETS: Tuple[TaskDbTarget, ...] = (
    TaskDbTarget(
        module="assembly",
        prefix_parts=("results", "assembly"),
        db_rel_path="database/assembly.db",
        table_specs=(("assembly_tasks", "id"),),
        module_aliases=("assembly",),
    ),
    TaskDbTarget(
        module="annotation",
        prefix_parts=("results", "annotations"),
        db_rel_path="database/annotation.db",
        table_specs=(("annotation_tasks", "task_id"),),
        module_aliases=("annotation", "annotations"),
    ),
    TaskDbTarget(
        module="pan_genomics",
        prefix_parts=("results", "pan_genomics"),
        db_rel_path="database/pan_genomics.db",
        table_specs=(("pan_genomics_tasks", "task_id"),),
        module_aliases=("pan_genomics", "pangenomics"),
    ),
    TaskDbTarget(
        module="phage_discovery",
        prefix_parts=("results", "phage_discovery"),
        db_rel_path="database/phage_discovery.db",
        table_specs=(("phage_scan_tasks", "task_id"),),
        module_aliases=("phage_discovery", "phage_finder"),
    ),
    TaskDbTarget(
        module="phage_structure",
        prefix_parts=("results", "phage_structure"),
        db_rel_path="database/phage_structure.db",
        table_specs=(("phage_structure_tasks", "task_id"),),
        module_aliases=("phage_structure",),
    ),
    TaskDbTarget(
        module="phylo",
        prefix_parts=("results", "phylo", "jobs"),
        db_rel_path="results/phylo/phylo.db",
        table_specs=(("phylo_jobs", "job_id"),),
        module_aliases=("phylo",),
    ),
    TaskDbTarget(
        module="blast",
        prefix_parts=("results", "blast"),
        db_rel_path="results/blast/blast_meta.db",
        table_specs=(("results", "task_id"), ("tasks", "task_id")),
        module_aliases=("blast",),
    ),
)


def _match_task_target(rel_path: str) -> Optional[Tuple[TaskDbTarget, str]]:
    """从规范化相对路径识别所属分析模块及其一级任务 ID。"""
    cleaned = (rel_path or "").strip().replace("\\", "/").strip("/")
    if not cleaned:
        return None
    parts = tuple(p for p in cleaned.split("/") if p)
    for spec in TASK_DB_TARGETS:
        expected_len = len(spec.prefix_parts) + 1
        if len(parts) == expected_len and parts[: len(spec.prefix_parts)] == spec.prefix_parts:
            return spec, parts[-1]
    return None


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _path_matches_deleted(raw_result_path: Optional[str], deleted_rel: str, deleted_abs: Path) -> bool:
    """判断关联表中的 result_path 是否指向已删除目录或其子文件。"""
    if not raw_result_path:
        return False
    norm = raw_result_path.strip().replace("\\", "/")
    if not norm:
        return False
    norm_clean = norm.strip("/")
    if norm_clean == deleted_rel or norm_clean.startswith(f"{deleted_rel}/"):
        return True
    if f"/{deleted_rel}/" in f"/{norm_clean}" or norm_clean.endswith(f"/{deleted_rel}"):
        return True
    try:
        cand = Path(raw_result_path)
        if cand.is_absolute():
            resolved_cand = cand.resolve(strict=False)
            return resolved_cand == deleted_abs or resolved_cand.is_relative_to(deleted_abs)
    except OSError:
        return False
    return False


def collect_blast_active_locks(locked: Dict[Path, str], resolved_root: Path) -> None:
    """扫描运行态内存与 blast_meta.db 中的活跃 BLAST 任务路径。"""
    blast_db = resolved_root / "results" / "blast" / "blast_meta.db"
    if blast_db.is_file():
        try:
            with closing(sqlite3.connect(blast_db, timeout=10.0)) as conn:
                if _table_exists(conn, "tasks"):
                    rows = conn.execute(
                        "SELECT task_id FROM tasks WHERE LOWER(status) IN ('running', 'pending', 'queued')"
                    ).fetchall()
                    for (tid,) in rows:
                        tid_str = str(tid or "").strip()
                        if tid_str:
                            locked[(resolved_root / "results" / "blast" / tid_str).resolve()] = (
                                "BLAST 比对任务正在运行或排队中"
                            )
        except Exception as exc:
            logger.debug("读取 blast_meta.db 活跃任务失败（已降级跳过）: %s", exc)

    if resolved_root != DEFAULT_PROJECT_ROOT.resolve():
        return
    mod = sys.modules.get("src.blast.manager")
    mgr = getattr(mod, "_manager", None) if mod is not None else None
    if mgr is not None:
        tasks = getattr(mgr, "tasks", None)
        if isinstance(tasks, dict):
            for tid, task_obj in list(tasks.items()):
                status_val = getattr(task_obj, "status", "")
                status_str = str(getattr(status_val, "value", status_val)).lower()
                if status_str in ("running", "pending", "queued"):
                    locked[(resolved_root / "results" / "blast" / str(tid)).resolve()] = (
                        "BLAST 比对任务正在运行或排队中"
                    )


class StorageDatabaseSyncer:
    """在磁盘文件物理删除成功后，同步清理各模块数据库记录与进程内存缓存。"""

    def __init__(self, project_root: Path, sync_runtime_memory: bool = True) -> None:
        self.project_root = project_root.resolve()
        self.sync_runtime_memory = sync_runtime_memory

    def _delete_sqlite_rows(
        self,
        db_rel_path: str,
        table_specs: Tuple[Tuple[str, str], ...],
        task_id: str,
    ) -> int:
        db_path = self.project_root / db_rel_path
        if not db_path.is_file():
            return 0
        primary_deleted = 0
        with closing(sqlite3.connect(db_path, timeout=15.0)) as conn:
            for idx, (table_name, id_col) in enumerate(table_specs):
                if not _table_exists(conn, table_name):
                    continue
                cur = conn.execute(f"DELETE FROM {table_name} WHERE {id_col} = ?", (task_id,))
                # 多表（如 BLAST results+tasks）仅按主任务表计数，无主表时回退累计
                if idx == len(table_specs) - 1 or primary_deleted == 0:
                    primary_deleted = max(primary_deleted, cur.rowcount)
            conn.commit()
        return primary_deleted

    def _cleanup_strain_links(
        self,
        deleted_rel_path: str,
        module_aliases: Tuple[str, ...],
        task_id: str,
    ) -> int:
        from ..db_paths import resolve_default_db_path

        if self.project_root == DEFAULT_PROJECT_ROOT.resolve():
            strain_db = resolve_default_db_path()
            if not strain_db.is_file():
                strain_db = self.project_root / "database" / "strain.db"
        else:
            strain_db = self.project_root / "database" / "strain.db"
        if not strain_db.is_file():
            return 0
        deleted_abs = (self.project_root / deleted_rel_path).resolve(strict=False)
        aliases = {a.lower() for a in module_aliases}
        with closing(sqlite3.connect(strain_db, timeout=15.0)) as conn:
            if not _table_exists(conn, "sample_analysis_links"):
                return 0
            rows = conn.execute(
                """
                SELECT l.id, l.module, l.task_id, l.result_path, l.sample_id,
                       r.code_category, r.sample_type
                FROM sample_analysis_links l
                LEFT JOIN records r ON r.id = l.sample_id
                """
            ).fetchall()
            to_delete: List[str] = []
            hook_rows: List[Tuple[str, str, str, str, str]] = []
            for link_id, mod_name, link_tid, res_path, sample_id, _code_cat, _sample_type in rows:
                mod_match = bool(
                    task_id
                    and str(mod_name or "").strip().lower() in aliases
                    and str(link_tid or "").strip() == task_id
                )
                path_match = _path_matches_deleted(res_path, deleted_rel_path, deleted_abs)
                if mod_match or path_match:
                    to_delete.append(str(link_id))
                    hook_rows.append(
                        (str(link_id), str(sample_id or ""), str(mod_name or ""), str(link_tid or ""), "")
                    )
            if not to_delete:
                return 0
            placeholders = ",".join("?" for _ in to_delete)
            from .cloud_db import row_mapper, write_hooks

            targets: List[str] = []
            target_by_sample: Dict[str, Optional[str]] = {}
            if _table_exists(conn, "records"):
                target_by_sample = {
                    str(row[0]): row_mapper._classify_record_target(
                        {
                            "code_category": row[1],
                            "sample_type": row[2],
                        }
                    )
                    for row in conn.execute(
                        "SELECT id, code_category, sample_type FROM records"
                    ).fetchall()
                }
            for _link_id, sample_id, module_name, task_key, _unused in hook_rows:
                target = target_by_sample.get(sample_id)
                if target is None:
                    continue
                for touched in write_hooks.record_analysis_link_delete_in_tx(
                    conn,
                    target,
                    sample_id,
                    module_name,
                    task_key,
                ):
                    if touched not in targets:
                        targets.append(touched)
            cur = conn.execute(
                f"DELETE FROM sample_analysis_links WHERE id IN ({placeholders})",
                to_delete,
            )
            conn.commit()
            if targets:
                write_hooks.emit_after_commit(targets)
            return max(0, cur.rowcount)

    def _evict_blast_and_analysis_caches(self, module: str, task_id: str) -> None:
        if module == "blast":
            mod = sys.modules.get("src.blast.manager")
            mgr = getattr(mod, "_manager", None) if mod is not None else None
            if mgr is not None and isinstance(getattr(mgr, "tasks", None), dict):
                lock = getattr(mgr, "_lock", None)
                if lock is not None:
                    with lock:
                        mgr.tasks.pop(task_id, None)
                else:
                    mgr.tasks.pop(task_id, None)
            return

        if module == "pan_genomics":
            mod = sys.modules.get("src.analysis.pan_genomics.manager")
            mgr = getattr(mod, "_manager_instance", None) if mod is not None else None
            if mgr is not None:
                if hasattr(mgr, "_cache_remove"):
                    mgr._cache_remove(task_id)
                if hasattr(mgr, "queue") and hasattr(mgr.queue, "remove_from_waiting"):
                    mgr.queue.remove_from_waiting(task_id)
            return

        if module == "phage_discovery":
            mod = sys.modules.get("src.analysis.phage_finder.manager")
            mgr = getattr(mod, "_manager_instance", None) if mod is not None else None
            if mgr is not None and hasattr(mgr, "queue") and hasattr(mgr.queue, "remove_from_waiting"):
                mgr.queue.remove_from_waiting(task_id)
            return

        if module == "phage_structure":
            mod = sys.modules.get("src.analysis.phage_structure.manager")
            mgr = getattr(mod, "_STRUCTURE_MANAGER", None) if mod is not None else None
            if mgr is not None and hasattr(mgr, "queue") and hasattr(mgr.queue, "remove_from_waiting"):
                mgr.queue.remove_from_waiting(task_id)

    def _evict_runtime_caches(self, module: str, task_id: str) -> None:
        if not self.sync_runtime_memory or self.project_root != DEFAULT_PROJECT_ROOT.resolve():
            return
        try:
            if module in ("blast", "pan_genomics", "phage_discovery", "phage_structure"):
                self._evict_blast_and_analysis_caches(module, task_id)
                return
            if module == "assembly":
                mod = sys.modules.get("src.backend.utils.persistent_queue")
                pq = getattr(mod, "persistent_queue", None) if mod is not None else None
                if pq is not None and hasattr(pq, "remove_task_from_queue"):
                    pq.remove_task_from_queue(task_id)
                return
            if module == "annotation":
                mod = sys.modules.get("src.analysis.annotation.queue")
                aq = getattr(mod, "annotation_queue", None) if mod is not None else None
                if aq is not None and hasattr(aq, "remove_task_from_queue"):
                    aq.remove_task_from_queue(task_id)
        except Exception as exc:
            logger.debug("驱逐模块 %s 运行时缓存失败（已忽略）: %s", module, exc)

    def sync_deleted_paths(self, deleted_rel_paths: Sequence[str]) -> Dict[str, Any]:
        """根据物理已删路径列表同步更新所有关联数据库与内存缓存。"""
        db_records_cleaned = 0
        links_cleaned = 0
        synced_modules: Set[str] = set()
        warnings: List[str] = []

        for raw_rel in deleted_rel_paths:
            rel_clean = (raw_rel or "").strip().replace("\\", "/").strip("/")
            if not rel_clean:
                continue
            matched = _match_task_target(rel_clean)
            if matched is not None:
                spec, task_id = matched
                try:
                    removed = self._delete_sqlite_rows(spec.db_rel_path, spec.table_specs, task_id)
                    if removed > 0:
                        db_records_cleaned += removed
                        synced_modules.add(spec.module)
                    self._evict_runtime_caches(spec.module, task_id)
                except Exception as exc:
                    logger.warning("同步清理 %s 数据库失败 (%s): %s", spec.module, task_id, exc)
                    warnings.append(f"{spec.module}:{task_id}: {exc}")

                try:
                    links_cleaned += self._cleanup_strain_links(rel_clean, spec.module_aliases, task_id)
                except Exception as exc:
                    logger.warning("同步清理菌毒种库关联失败 (%s): %s", rel_clean, exc)
                    warnings.append(f"strain_links:{rel_clean}: {exc}")
            else:
                if rel_clean.startswith("database/") or rel_clean.startswith("models/"):
                    synced_modules.add("database")
                try:
                    links_cleaned += self._cleanup_strain_links(rel_clean, (), "")
                except Exception as exc:
                    logger.warning("按路径清理菌毒种库关联失败 (%s): %s", rel_clean, exc)
                    warnings.append(f"strain_links:{rel_clean}: {exc}")

        return {
            "db_records_cleaned": db_records_cleaned,
            "links_cleaned": links_cleaned,
            "synced_modules": sorted(synced_modules),
            "warnings": warnings,
        }


__all__ = [
    "StorageDatabaseSyncer",
    "TASK_DB_TARGETS",
    "collect_blast_active_locks",
]
