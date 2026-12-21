# -*- coding: utf-8 -*-
"""SQLite 数据库事务一致性备份、绝对路径重写、连接热释放与原子恢复（含自动留底与回滚）。"""
from __future__ import annotations

import gc
import json
import logging
import os
import shutil
import sqlite3
import sys
import threading
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .catalog import CompanionAssetSpec, DbCatalogItem, should_skip_entry
from .manifest import (
    BACKUP_FORMAT_ID,
    BACKUP_FORMAT_VERSION,
    SQLITE_MAGIC,
    check_cancelled,
    compute_file_sha256,
    resolve_inside_dir,
    utc_now_iso,
)

logger = logging.getLogger("api_server.db_backup.sqlite_ops")

_ABS_PATH_TABLES: Dict[str, Tuple[str, str, Tuple[str, ...]]] = {
    "annotation": ("annotation_tasks", "task_id", ("files_json", "checkv_json", "summary_json")),
    "phage_structure": ("phage_structure_tasks", "task_id", ("files_json", "result_path")),
}

_MODULE_BROADCAST_MAP: Dict[str, List[str]] = {
    "strain": ["strain", "biobank_matching"],
    "sequences": ["strain"],
    "translations": ["dictionary"],
    "annotation": ["annotation"],
    "assembly": ["assembly"],
    "pan_genomics": ["pan_genomics"],
    "phage_discovery": ["phage_discovery"],
    "phage_structure": ["phage_structure"],
    "blast_meta": ["blast"],
    "annotations_v2": ["blast"],
    "phylo": ["phylo"],
}


def _verify_sqlite_file(db_path: Path) -> Tuple[str, Dict[str, int]]:
    with open(db_path, "rb") as fh:
        if fh.read(len(SQLITE_MAGIC)) != SQLITE_MAGIC:
            raise ValueError(f"文件不是有效的 SQLite 数据库: {db_path.name}")
    with closing(sqlite3.connect(db_path, timeout=15.0)) as conn:
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity != "ok":
            raise ValueError(f"数据库完整性校验失败 ({db_path.name}): {integrity}")
        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name LIMIT 20"
        ).fetchall()
        counts: Dict[str, int] = {}
        for (tbl_name,) in table_rows:
            try:
                safe_name = str(tbl_name).replace('"', '""')
                counts[str(tbl_name)] = int(conn.execute(f'SELECT COUNT(*) FROM "{safe_name}"').fetchone()[0])
            except sqlite3.Error:
                continue
    return integrity, counts


def _copy_asset_tree(
    src_dir: Path,
    dst_dir: Path,
    *,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[int, int, Dict[str, str]]:
    file_count = 0
    total_bytes = 0
    checksums: Dict[str, str] = {}
    if not src_dir.is_dir():
        return 0, 0, checksums
    dst_dir.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if not should_skip_entry(d, True)]
        root_path = Path(root)
        for fname in files:
            check_cancelled(cancel_event)
            if should_skip_entry(fname, False):
                continue
            src_file = root_path / fname
            rel = src_file.relative_to(src_dir).as_posix()
            dst_file = dst_dir / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            size = dst_file.stat().st_size
            total_bytes += size
            file_count += 1
            checksums[rel] = compute_file_sha256(dst_file, cancel_event=cancel_event)
    return file_count, total_bytes, checksums


def export_sqlite_entry(
    *,
    item: DbCatalogItem,
    backup_root: Path,
    include_companion_assets: bool = True,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Dict[str, Any]:
    """通过 SQLite Online Backup API 导出一致性单文件快照（安全兼容 WAL 模式）。"""
    check_cancelled(cancel_event)
    if not item.path.is_file():
        raise FileNotFoundError(f"数据库文件不存在: {item.path}")

    rel_dir = Path("sqlite") / item.db_id
    out_dir = backup_root / rel_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    filename = item.path.name
    target_file = out_dir / filename
    tmp_file = out_dir / f".{filename}.{uuid.uuid4().hex[:8]}.tmp"

    try:
        with closing(sqlite3.connect(item.path, timeout=20.0)) as src_conn:
            with closing(sqlite3.connect(tmp_file)) as dst_conn:
                src_conn.backup(dst_conn)
        check_cancelled(cancel_event)
        os.replace(tmp_file, target_file)
    finally:
        if tmp_file.exists():
            try:
                tmp_file.unlink()
            except OSError:
                pass

    integrity, table_counts = _verify_sqlite_file(target_file)
    sha256 = compute_file_sha256(target_file, cancel_event=cancel_event)
    db_size = target_file.stat().st_size
    if progress_cb is not None:
        progress_cb(db_size, f"已导出 {item.name}")

    companion_records: List[Dict[str, Any]] = []
    companion_total_bytes = 0
    if include_companion_assets and item.companion_assets:
        for spec in item.companion_assets:
            if not spec.path.is_dir():
                continue
            asset_rel = (Path("companions") / item.db_id / spec.key).as_posix()
            fcount, fbytes, checksums = _copy_asset_tree(
                spec.path,
                backup_root / asset_rel,
                cancel_event=cancel_event,
            )
            companion_total_bytes += fbytes
            companion_records.append(
                {
                    "key": spec.key,
                    "label": spec.label,
                    "rel_path": asset_rel,
                    "file_count": fcount,
                    "size_bytes": fbytes,
                    "files_sha256": checksums,
                }
            )
            if progress_cb is not None and fbytes > 0:
                progress_cb(db_size + companion_total_bytes, f"已导出伴随数据 {spec.label}")

    return {
        "db_id": item.db_id,
        "name": item.name,
        "kind": "sqlite",
        "group": item.group,
        "filename": filename,
        "payload_rel_path": (rel_dir / filename).as_posix(),
        "size_bytes": db_size,
        "companion_size_bytes": companion_total_bytes,
        "file_count": 1,
        "sha256": sha256,
        "integrity": integrity,
        "table_counts": table_counts,
        "has_abs_paths": item.has_abs_paths,
        "companion_assets": companion_records,
    }


def _replace_root_variants(text: str, old_root: str, new_root: str) -> str:
    old_clean = old_root.rstrip("/\\")
    new_clean = new_root.rstrip("/\\")
    if not old_clean or not new_clean or old_clean.lower() == new_clean.lower():
        return text

    old_win = old_clean.replace("/", "\\")
    old_posix = old_clean.replace("\\", "/")
    new_win = new_clean.replace("/", "\\")
    new_posix = new_clean.replace("\\", "/")

    updated = text
    # JSON 双重转义反斜杠优先替换
    old_json = old_win.replace("\\", "\\\\")
    new_json = new_win.replace("\\", "\\\\")
    if old_json in updated:
        updated = updated.replace(old_json, new_json)
    if old_win in updated:
        updated = updated.replace(old_win, new_win)
    if old_posix in updated:
        updated = updated.replace(old_posix, new_posix)
    return updated


def rewrite_sqlite_abs_paths(db_path: Path, old_root: str, new_root: str, db_id: str) -> int:
    """在跨机或更换安装目录恢复后，重写历史分析任务库中的旧项目根目录前缀。"""
    spec = _ABS_PATH_TABLES.get(db_id)
    if spec is None or not old_root or not new_root:
        return 0
    if old_root.replace("\\", "/").rstrip("/").lower() == new_root.replace("\\", "/").rstrip("/").lower():
        return 0

    table_name, pk_col, target_cols = spec
    changed_rows = 0
    with closing(sqlite3.connect(db_path, timeout=15.0)) as conn:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
            (table_name,),
        ).fetchone()
        if not exists:
            return 0
        existing_cols = {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()}
        active_cols = [c for c in target_cols if c in existing_cols]
        if not active_cols or pk_col not in existing_cols:
            return 0
        select_sql = f'SELECT "{pk_col}", ' + ", ".join(f'"{c}"' for c in active_cols) + f' FROM "{table_name}"'
        rows = conn.execute(select_sql).fetchall()
        for row in rows:
            pk_val = row[0]
            updates: Dict[str, str] = {}
            for idx, col in enumerate(active_cols, start=1):
                raw_val = row[idx]
                if not isinstance(raw_val, str) or not raw_val:
                    continue
                new_val = _replace_root_variants(raw_val, old_root, new_root)
                if new_val != raw_val:
                    updates[col] = new_val
            if updates:
                set_clause = ", ".join(f'"{col}" = ?' for col in updates)
                conn.execute(
                    f'UPDATE "{table_name}" SET {set_clause} WHERE "{pk_col}" = ?',
                    (*updates.values(), pk_val),
                )
                changed_rows += 1
        if changed_rows:
            conn.commit()
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity != "ok":
            raise ValueError(f"路径重写后数据库完整性异常: {integrity}")
    return changed_rows


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def release_sqlite_connections(db_id: str, target_path: Path) -> None:
    """在覆盖目标 SQLite 文件前释放本进程已打开的对应连接。"""
    if db_id == "strain":
        mod = sys.modules.get("src.backend.strain_db")
        mgr = getattr(mod, "_strain_db_manager", None) if mod is not None else None
        if mgr is not None and _same_file(Path(mgr.db_path), target_path):
            mgr._close_connection()
    elif db_id == "translations":
        mod = sys.modules.get("src.utils.translation.translation_data_manager")
        getter = getattr(mod, "get_loaded_translation_data_manager", None) if mod is not None else None
        mgr: Any = getter() if callable(getter) else None
        if mgr is not None and _same_file(Path(mgr.db_path), target_path):
            mgr.close()
    elif target_path.is_file():
        try:
            with closing(sqlite3.connect(target_path, timeout=5.0)) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error as exc:
            logger.debug("恢复前 WAL checkpoint 跳过 (%s): %s", db_id, exc)
    gc.collect()


def refresh_after_sqlite_restore(db_id: str, target_path: Path) -> List[str]:
    """恢复完成后重载连接与缓存，返回需要广播刷新的前端模块名。"""
    if db_id == "strain":
        strains_mod = sys.modules.get("src.backend.routes.strains")
        if strains_mod is not None and hasattr(strains_mod, "invalidate_cache"):
            strains_mod.invalidate_cache()
    elif db_id == "translations":
        mod = sys.modules.get("src.utils.translation.translation_data_manager")
        getter = getattr(mod, "get_loaded_translation_data_manager", None) if mod is not None else None
        mgr: Any = getter() if callable(getter) else None
        if mgr is not None and _same_file(Path(mgr.db_path), target_path):
            mgr.reopen_after_external_replace()
    return list(_MODULE_BROADCAST_MAP.get(db_id, []))


def _remove_wal_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        sidecar = db_path.with_name(db_path.name + suffix)
        if sidecar.exists():
            try:
                sidecar.unlink()
            except OSError as exc:
                logger.warning("清理残留 WAL 文件失败 (%s): %s", sidecar, exc)


def _append_pre_restore_manifest(pre_restore_dir: Path, entry: Dict[str, Any], project_root: str) -> None:
    manifest_path = pre_restore_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
    else:
        data = None
    if not isinstance(data, dict):
        data = {
            "format": BACKUP_FORMAT_ID,
            "version": BACKUP_FORMAT_VERSION,
            "backup_id": pre_restore_dir.name,
            "created_at": utc_now_iso(),
            "app_version": "",
            "note": "恢复前自动留底快照",
            "is_pre_restore": True,
            "source_project_root": project_root,
            "source_data_root": "",
            "entries": [],
        }
    entries = data.setdefault("entries", [])
    entries[:] = [e for e in entries if e.get("db_id") != entry.get("db_id")]
    entries.append(entry)
    tmp = manifest_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, manifest_path)


def _restore_companion_dirs(
    *,
    entry: Dict[str, Any],
    backup_root: Path,
    companion_specs: Tuple[CompanionAssetSpec, ...],
    pre_restore_dir: Path,
    db_id: str,
    cancel_event: Optional[threading.Event] = None,
) -> List[Tuple[Path, Optional[Path]]]:
    spec_map = {s.key: s for s in companion_specs}
    swapped: List[Tuple[Path, Optional[Path]]] = []
    for raw in entry.get("companion_assets") or []:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("key") or "")
        spec = spec_map.get(key)
        if spec is None:
            continue
        src_dir = resolve_inside_dir(backup_root, str(raw.get("rel_path") or ""))
        if not src_dir.is_dir():
            continue
        dst_dir = spec.path
        dst_dir.parent.mkdir(parents=True, exist_ok=True)
        staging_dir = dst_dir.parent / f".restore_{key}_{uuid.uuid4().hex[:8]}"
        rollback_copy = pre_restore_dir / "companions" / db_id / key
        try:
            _copy_asset_tree(src_dir, staging_dir, cancel_event=cancel_event)
            if dst_dir.is_dir():
                if rollback_copy.exists():
                    shutil.rmtree(rollback_copy, ignore_errors=True)
                shutil.copytree(dst_dir, rollback_copy)
                old_moved = dst_dir.parent / f".old_{key}_{uuid.uuid4().hex[:8]}"
                os.rename(dst_dir, old_moved)
                try:
                    os.rename(staging_dir, dst_dir)
                except OSError:
                    os.rename(old_moved, dst_dir)
                    raise
                shutil.rmtree(old_moved, ignore_errors=True)
                swapped.append((dst_dir, rollback_copy))
            else:
                os.rename(staging_dir, dst_dir)
                swapped.append((dst_dir, None))
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
    return swapped


def restore_sqlite_entry(
    *,
    entry: Dict[str, Any],
    backup_root: Path,
    target_path: Path,
    pre_restore_dir: Path,
    include_companion_assets: bool = True,
    rewrite_abs_paths: bool = True,
    old_project_root: str = "",
    new_project_root: str = "",
    companion_specs: Tuple[CompanionAssetSpec, ...] = (),
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """校验、自动留底并原子恢复单个 SQLite 数据库（失败自动回滚）。"""
    check_cancelled(cancel_event)
    db_id = str(entry.get("db_id") or "")
    src_file = resolve_inside_dir(backup_root, str(entry.get("payload_rel_path") or ""))
    if not src_file.is_file():
        raise FileNotFoundError(f"备份包中未找到数据库文件: {src_file.name}")

    expected_sha = str(entry.get("sha256") or "")
    if expected_sha and compute_file_sha256(src_file, cancel_event=cancel_event) != expected_sha:
        raise ValueError(f"数据库 {db_id} 备份文件 SHA-256 校验失败，已终止恢复")
    _verify_sqlite_file(src_file)

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = target_path.parent / f".{target_path.name}.restore.{uuid.uuid4().hex[:8]}.tmp"
    rollback_db: Optional[Path] = None
    swapped_companions: List[Tuple[Path, Optional[Path]]] = []
    rewritten_rows = 0

    try:
        shutil.copy2(src_file, tmp_file)
        if rewrite_abs_paths and old_project_root and new_project_root:
            rewritten_rows = rewrite_sqlite_abs_paths(tmp_file, old_project_root, new_project_root, db_id)
        _verify_sqlite_file(tmp_file)

        # 恢复前自动留底：保存为可一键回滚的标准备份条目
        if target_path.is_file():
            pre_restore_dir.mkdir(parents=True, exist_ok=True)
            pre_item = DbCatalogItem(
                db_id=db_id,
                name=str(entry.get("name") or db_id),
                description="",
                kind="sqlite",
                group=str(entry.get("group") or "analysis"),  # type: ignore[arg-type]
                path=target_path,
                rel_display=target_path.name,
                exists=True,
                size_bytes=target_path.stat().st_size,
                file_count=1,
                last_modified="",
                companion_assets=(),
            )
            pre_entry = export_sqlite_entry(
                item=pre_item,
                backup_root=pre_restore_dir,
                include_companion_assets=False,
                cancel_event=None,
            )
            rollback_db = resolve_inside_dir(pre_restore_dir, pre_entry["payload_rel_path"])
            _append_pre_restore_manifest(pre_restore_dir, pre_entry, new_project_root)

        check_cancelled(cancel_event)
        release_sqlite_connections(db_id, target_path)
        _remove_wal_sidecars(target_path)
        os.replace(tmp_file, target_path)
        _verify_sqlite_file(target_path)

        if include_companion_assets and companion_specs:
            swapped_companions = _restore_companion_dirs(
                entry=entry,
                backup_root=backup_root,
                companion_specs=companion_specs,
                pre_restore_dir=pre_restore_dir,
                db_id=db_id,
                cancel_event=cancel_event,
            )
    except Exception:
        if tmp_file.exists():
            try:
                tmp_file.unlink()
            except OSError:
                pass
        if rollback_db is not None and rollback_db.is_file():
            try:
                release_sqlite_connections(db_id, target_path)
                _remove_wal_sidecars(target_path)
                shutil.copy2(rollback_db, target_path)
            except OSError as rb_exc:
                logger.error("回滚数据库 %s 失败: %s", db_id, rb_exc)
        for dst_dir, backup_copy in reversed(swapped_companions):
            try:
                if dst_dir.is_dir():
                    shutil.rmtree(dst_dir, ignore_errors=True)
                if backup_copy is not None and backup_copy.is_dir():
                    shutil.copytree(backup_copy, dst_dir)
            except OSError as rb_exc:
                logger.error("回滚伴随目录 %s 失败: %s", dst_dir, rb_exc)
        raise

    broadcast_modules = refresh_after_sqlite_restore(db_id, target_path)
    return {
        "db_id": db_id,
        "rewritten_rows": rewritten_rows,
        "broadcast_modules": broadcast_modules,
    }
