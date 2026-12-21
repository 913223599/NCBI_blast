# -*- coding: utf-8 -*-
"""统一本地数据库导出备份与恢复托管管理器。"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Literal, Optional, Tuple

from src.utils.app_metadata import get_app_metadata
from src.utils.archive_guard import safe_extract_zip

from ...db_paths import PROJECT_ROOT, resolve_data_root
from .catalog import (
    DbCatalogItem,
    build_db_catalog,
    compute_dir_stats,
    default_backup_root,
    load_registry_dict,
)
from .manifest import (
    BACKUP_FORMAT_ID,
    BACKUP_FORMAT_VERSION,
    BACKUP_ZIP_SUFFIX,
    BackupCancelledError,
    MAX_MANIFEST_JSON_BYTES,
    MAX_ZIP_EXPORT_BYTES,
    check_cancelled,
    inspect_backup_source,
    utc_now_iso,
)
from .reference_ops import export_reference_entry, restore_reference_entry
from .sqlite_ops import export_sqlite_entry, restore_sqlite_entry

logger = logging.getLogger("api_server.db_backup.manager")

_MAX_JOB_HISTORY = 30
_UPLOAD_CHUNK_BYTES = 1024 * 1024


def _is_same_or_child(candidate: Path, parent: Path) -> bool:
    try:
        candidate.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _disk_free_bytes(target: Path) -> int:
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return 0


def _zip_directory(
    src_dir: Path,
    zip_path: Path,
    *,
    cancel_event: threading.Event,
    progress_cb: Callable[[int, str], None],
) -> int:
    tmp_zip = zip_path.with_name(f".{zip_path.name}.{uuid.uuid4().hex[:8]}.tmp")
    total_written = 0
    try:
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for root, _, files in os.walk(src_dir):
                for fname in sorted(files):
                    check_cancelled(cancel_event)
                    fpath = Path(root) / fname
                    rel = fpath.relative_to(src_dir).as_posix()
                    zf.write(fpath, arcname=rel)
                    total_written += fpath.stat().st_size
                    progress_cb(total_written, f"正在打包 {rel}")
        os.replace(tmp_zip, zip_path)
    finally:
        if tmp_zip.exists():
            try:
                tmp_zip.unlink()
            except OSError:
                pass
    return zip_path.stat().st_size


class DbBackupManager:
    """管理本地任意数据库的导出备份、校验预览、恢复与历史留底。"""

    def __init__(
        self,
        *,
        project_root: Optional[Path] = None,
        data_root: Optional[Path] = None,
        event_notifier: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> None:
        self.project_root = (Path(project_root) if project_root is not None else PROJECT_ROOT).resolve()
        self.data_root = (Path(data_root) if data_root is not None else resolve_data_root()).resolve()
        self._event_notifier = event_notifier
        self._lock = threading.Lock()
        self._op_busy = False
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._cancel_events: Dict[str, threading.Event] = {}
        self._threads: Dict[str, threading.Thread] = {}
        self._last_emit: Dict[str, Tuple[float, int]] = {}

    def _backup_root(self) -> Path:
        return default_backup_root(self.data_root)

    def _is_default_workspace(self) -> bool:
        return self.project_root == PROJECT_ROOT.resolve()

    def _catalog_map(self, force_refresh: bool = False) -> Dict[str, DbCatalogItem]:
        return {
            item.db_id: item
            for item in build_db_catalog(
                project_root=self.project_root,
                data_root=self.data_root,
                force_refresh=force_refresh,
            )
        }

    def _emit_job(self, job_id: str, *, force: bool = False) -> Dict[str, Any]:
        with self._lock:
            snap = dict(self._jobs[job_id])
            now = time.monotonic()
            prev = self._last_emit.get(job_id)
            should_emit = force or prev is None or (now - prev[0]) >= 0.3 or snap["progress"] != prev[1]
            if should_emit:
                self._last_emit[job_id] = (now, int(snap.get("progress") or 0))
        if should_emit and self._event_notifier is not None:
            try:
                self._event_notifier("db_backup_event", snap)
            except Exception as exc:
                logger.debug("广播备份任务进度失败: %s", exc)
        return snap

    def _create_job(self, kind: Literal["export", "restore"], total_bytes: int, db_ids: List[str]) -> Tuple[str, threading.Event]:
        with self._lock:
            if self._op_busy:
                raise RuntimeError("当前已有备份或恢复任务正在进行，请等待完成或先取消")
            job_id = f"{kind}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            cancel_event = threading.Event()
            self._op_busy = True
            self._cancel_events[job_id] = cancel_event
            self._jobs[job_id] = {
                "job_id": job_id,
                "kind": kind,
                "status": "running",
                "progress": 1,
                "message": "正在准备任务...",
                "current_db": "",
                "db_ids": list(db_ids),
                "processed_bytes": 0,
                "total_bytes": max(0, int(total_bytes)),
                "output_path": "",
                "package_mode": "",
                "pre_restore_path": "",
                "broadcast_modules": [],
                "error": "",
                "started_at": utc_now_iso(),
                "finished_at": "",
            }
            if len(self._jobs) > _MAX_JOB_HISTORY:
                for old_id in list(self._jobs.keys())[:-_MAX_JOB_HISTORY]:
                    if self._jobs[old_id].get("status") != "running":
                        self._jobs.pop(old_id, None)
                        self._cancel_events.pop(old_id, None)
                        self._threads.pop(old_id, None)
            return job_id, cancel_event

    def _update_job(self, job_id: str, **fields: Any) -> Dict[str, Any]:
        with self._lock:
            job = self._jobs[job_id]
            job.update(fields)
        return self._emit_job(job_id, force=False)

    def _finish_job(self, job_id: str, status: str, message: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job["status"] = status
            job["message"] = message
            job["finished_at"] = utc_now_iso()
            job.update(fields)
            self._op_busy = False
        self._emit_job(job_id, force=True)

    def get_catalog(self, *, force_refresh: bool = False) -> Dict[str, Any]:
        items = build_db_catalog(
            project_root=self.project_root,
            data_root=self.data_root,
            force_refresh=force_refresh,
        )
        backup_dir = self._backup_root()
        return {
            "success": True,
            "default_backup_dir": str(backup_dir),
            "default_disk_free_bytes": _disk_free_bytes(backup_dir),
            "max_zip_export_bytes": MAX_ZIP_EXPORT_BYTES,
            "active_job": self.get_active_job(),
            "items": [it.to_dict() for it in items],
        }

    def get_active_job(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            for job in reversed(list(self._jobs.values())):
                if job.get("status") == "running":
                    return dict(job)
        return None

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job is not None else None

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(j) for j in reversed(list(self._jobs.values()))]

    def wait_job(self, job_id: str, timeout: float = 30.0) -> Dict[str, Any]:
        thread = self._threads.get(job_id)
        if thread is not None:
            thread.join(timeout=timeout)
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(f"未找到任务: {job_id}")
        return job

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            ev = self._cancel_events.get(job_id)
            job = self._jobs.get(job_id)
            if job is None or ev is None:
                return {"success": False, "error": "任务不存在"}
            if job.get("status") != "running":
                return {"success": False, "error": "任务已结束，无法取消"}
            ev.set()
            job["message"] = "正在取消任务并清理临时文件..."
        self._emit_job(job_id, force=True)
        return {"success": True, "message": "已发送取消信号"}

    def cancel_all_active_jobs(self) -> None:
        with self._lock:
            for job_id, job in self._jobs.items():
                if job.get("status") == "running":
                    ev = self._cancel_events.get(job_id)
                    if ev is not None:
                        ev.set()

    def _reload_bio_registry_if_default(self) -> List[str]:
        if not self._is_default_workspace():
            return []
        try:
            from ...utils.bio_db_manager import bio_db_manager

            return bio_db_manager.reload_registry()
        except Exception as exc:
            logger.warning("刷新生物数据库注册表失败: %s", exc)
            return []

    def _prepare_export_targets(
        self,
        db_ids: List[str],
        destination_dir: Optional[str],
        package_mode: Literal["directory", "zip"],
        include_companion_assets: bool,
    ) -> Tuple[List[str], List[DbCatalogItem], int, Path]:
        unique_ids = list(dict.fromkeys(str(x).strip() for x in db_ids if str(x).strip()))
        if not unique_ids:
            raise ValueError("请至少选择一个需要导出的数据库")

        catalog_map = self._catalog_map(force_refresh=False)
        selected: List[DbCatalogItem] = []
        total_bytes = 0
        for db_id in unique_ids:
            item = catalog_map.get(db_id)
            if item is None:
                raise ValueError(f"未知的数据库标识: {db_id}")
            if not item.exists:
                raise ValueError(f"数据库不存在，无法导出: {item.name}")
            selected.append(item)
            total_bytes += item.size_bytes
            if include_companion_assets:
                for asset in item.companion_assets:
                    if asset.path.is_dir():
                        a_size, _, _ = compute_dir_stats(asset.path)
                        total_bytes += a_size

        if package_mode == "zip" and total_bytes > MAX_ZIP_EXPORT_BYTES:
            raise ValueError("所选数据库总大小超过 2 GB，请改用「文件夹包」模式导出")

        raw_dest = (destination_dir or "").strip()
        dest_root = Path(raw_dest).expanduser().resolve() if raw_dest else self._backup_root().resolve()
        for item in selected:
            if item.kind == "reference" and _is_same_or_child(dest_root, item.path):
                raise ValueError("备份输出目录不能位于源数据库目录内部")
            if item.kind == "sqlite" and dest_root == item.path.parent.resolve():
                raise ValueError("备份输出目录不能与源数据库目录完全重合，请另选文件夹")

        dest_root.mkdir(parents=True, exist_ok=True)
        free_bytes = _disk_free_bytes(dest_root)
        if free_bytes > 0 and free_bytes < total_bytes + 32 * 1024 * 1024:
            need_gb = (total_bytes + 32 * 1024 * 1024) / (1024 ** 3)
            free_gb = free_bytes / (1024 ** 3)
            raise ValueError(f"目标磁盘剩余空间不足（约需 {need_gb:.2f} GB，当前可用 {free_gb:.2f} GB）")
        return unique_ids, selected, total_bytes, dest_root

    def _build_export_manifest(
        self,
        *,
        backup_id: str,
        package_mode: Literal["directory", "zip"],
        note: str,
        entries: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        app_meta = get_app_metadata()
        return {
            "format": BACKUP_FORMAT_ID,
            "version": BACKUP_FORMAT_VERSION,
            "backup_id": backup_id,
            "created_at": utc_now_iso(),
            "app_version": str(app_meta.get("version") or ""),
            "package_mode": package_mode,
            "note": str(note or "").strip(),
            "is_pre_restore": False,
            "source_project_root": str(self.project_root),
            "source_data_root": str(self.data_root),
            "entries": entries,
        }

    def _finalize_export_output(
        self,
        *,
        job_id: str,
        staging_dir: Path,
        final_path: Path,
        package_mode: Literal["directory", "zip"],
        cancel_event: threading.Event,
    ) -> None:
        if package_mode == "zip":
            self._update_job(job_id, progress=93, message="正在封装压缩包 (.biobak.zip)...")

            def _on_zip_prog(_written: int, msg: str) -> None:
                self._update_job(job_id, progress=95, message=msg)

            _zip_directory(
                staging_dir,
                final_path,
                cancel_event=cancel_event,
                progress_cb=_on_zip_prog,
            )
            shutil.rmtree(staging_dir, ignore_errors=True)
        else:
            os.rename(staging_dir, final_path)

    def start_export(
        self,
        db_ids: List[str],
        destination_dir: Optional[str] = None,
        package_mode: Literal["directory", "zip"] = "directory",
        *,
        include_companion_assets: bool = True,
        note: str = "",
    ) -> Dict[str, Any]:
        unique_ids, selected, total_bytes, dest_root = self._prepare_export_targets(
            db_ids, destination_dir, package_mode, include_companion_assets
        )
        job_id, cancel_event = self._create_job("export", total_bytes, unique_ids)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_id = f"BioStation_Backup_{stamp}"
        final_path = dest_root / (f"{backup_id}{BACKUP_ZIP_SUFFIX}" if package_mode == "zip" else backup_id)
        if final_path.exists():
            backup_id = f"{backup_id}_{uuid.uuid4().hex[:4]}"
            final_path = dest_root / (f"{backup_id}{BACKUP_ZIP_SUFFIX}" if package_mode == "zip" else backup_id)

        staging_dir = dest_root / f".staging_{backup_id}_{uuid.uuid4().hex[:6]}"
        self._update_job(job_id, package_mode=package_mode, message=f"开始导出 {len(selected)} 个数据库...")

        def _run() -> None:
            completed_bytes = 0
            entries: List[Dict[str, Any]] = []
            registry_all = load_registry_dict(self.project_root)
            try:
                staging_dir.mkdir(parents=True, exist_ok=True)
                for idx, item in enumerate(selected, start=1):
                    check_cancelled(cancel_event)
                    self._update_job(
                        job_id,
                        current_db=item.db_id,
                        message=f"[{idx}/{len(selected)}] 正在导出 {item.name}...",
                    )
                    base_done = completed_bytes

                    def _on_prog(delta_or_done: int, msg: str, _base: int = base_done, _name: str = item.name) -> None:
                        cur = _base + delta_or_done
                        pct = min(92, max(2, int((cur / max(1, total_bytes)) * 90)))
                        self._update_job(job_id, processed_bytes=cur, progress=pct, message=f"{_name}: {msg}")

                    if item.kind == "sqlite":
                        entry = export_sqlite_entry(
                            item=item,
                            backup_root=staging_dir,
                            include_companion_assets=include_companion_assets,
                            cancel_event=cancel_event,
                            progress_cb=_on_prog,
                        )
                        completed_bytes += entry["size_bytes"] + int(entry.get("companion_size_bytes") or 0)
                    else:
                        entry = export_reference_entry(
                            item=item,
                            backup_root=staging_dir,
                            registry_meta=registry_all.get(item.db_id),
                            cancel_event=cancel_event,
                            progress_cb=_on_prog,
                        )
                        completed_bytes += entry["size_bytes"]
                    entries.append(entry)

                manifest = self._build_export_manifest(
                    backup_id=backup_id, package_mode=package_mode, note=note, entries=entries
                )
                (staging_dir / "manifest.json").write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                self._finalize_export_output(
                    job_id=job_id,
                    staging_dir=staging_dir,
                    final_path=final_path,
                    package_mode=package_mode,
                    cancel_event=cancel_event,
                )
                self._finish_job(
                    job_id,
                    "success",
                    f"导出完成，共备份 {len(entries)} 个数据库",
                    progress=100,
                    processed_bytes=total_bytes,
                    output_path=str(final_path),
                    current_db="",
                )
            except BackupCancelledError:
                shutil.rmtree(staging_dir, ignore_errors=True)
                if final_path.exists() and package_mode == "zip":
                    final_path.unlink(missing_ok=True)
                self._finish_job(job_id, "cancelled", "导出已取消，未完成的临时文件已清理", progress=0, current_db="")
            except Exception as exc:
                logger.exception("数据库导出任务失败 [%s]: %s", job_id, exc)
                shutil.rmtree(staging_dir, ignore_errors=True)
                self._finish_job(job_id, "error", f"导出失败: {exc}", progress=0, error=str(exc), current_db="")

        t = threading.Thread(target=_run, name=f"db-export-{job_id}", daemon=True)
        self._threads[job_id] = t
        t.start()
        return {"success": True, "job_id": job_id, "job": self.get_job(job_id)}

    def inspect_backup(self, source_path: str) -> Dict[str, Any]:
        src = Path(source_path).expanduser()
        return inspect_backup_source(
            src,
            self._catalog_map(force_refresh=False),
            current_project_root=str(self.project_root),
        )

    def _resolve_restore_target(self, entry: Dict[str, Any], catalog_map: Dict[str, DbCatalogItem]) -> Path:
        db_id = str(entry.get("db_id") or "")
        existing = catalog_map.get(db_id)
        if existing is not None:
            return existing.path
        kind = str(entry.get("kind") or "")
        if kind == "reference":
            local_folder = str(entry.get("local_folder") or db_id).strip().strip("/\\")
            if not local_folder or ".." in Path(local_folder).parts:
                raise ValueError(f"参考库目标目录非法: {local_folder!r}")
            return self.project_root / "database" / local_folder
        raise ValueError(f"本机不支持恢复未知数据库: {db_id}")

    def start_restore(
        self,
        source_path: str,
        db_ids: List[str],
        *,
        include_companion_assets: bool = True,
        rewrite_abs_paths: bool = True,
    ) -> Dict[str, Any]:
        unique_ids = list(dict.fromkeys(str(x).strip() for x in db_ids if str(x).strip()))
        if not unique_ids:
            raise ValueError("请至少选择一个需要恢复的数据库")

        catalog_map = self._catalog_map(force_refresh=False)
        preview = inspect_backup_source(
            Path(source_path).expanduser(),
            catalog_map,
            current_project_root=str(self.project_root),
        )
        preview_map = {e["db_id"]: e for e in preview["entries"]}
        total_bytes = 0
        for db_id in unique_ids:
            entry = preview_map.get(db_id)
            if entry is None:
                raise ValueError(f"备份包中不包含数据库: {db_id}")
            if not entry["valid"]:
                reason = "；".join(entry.get("issues") or ["完整性校验未通过"])
                raise ValueError(f"数据库 {entry['name']} 校验未通过，无法恢复：{reason}")
            cur_item = catalog_map.get(db_id)
            if cur_item is not None and cur_item.locked:
                raise ValueError(f"无法恢复 {cur_item.name}：{cur_item.lock_reason}")
            total_bytes += int(entry.get("size_bytes") or 0)

        job_id, cancel_event = self._create_job("restore", total_bytes, unique_ids)
        src = Path(preview["source_path"])
        package_mode = str(preview["package_mode"])
        self._update_job(job_id, package_mode=package_mode, message=f"准备恢复 {len(unique_ids)} 个数据库...")

        def _run() -> None:
            extract_dir: Optional[Path] = None
            backup_root = src
            pre_base = self._backup_root() / f"pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            pre_restore_dir = (
                self._backup_root() / f"{pre_base.name}_{uuid.uuid4().hex[:4]}"
                if pre_base.exists()
                else pre_base
            )
            broadcast_modules: set[str] = set()
            restored_count = 0
            completed_bytes = 0
            try:
                if package_mode == "zip":
                    self._update_job(job_id, progress=5, message="正在安全解压备份包...")
                    extract_dir = self._backup_root() / f".staging_restore_{job_id}"
                    safe_extract_zip(src, extract_dir)
                    backup_root = extract_dir

                manifest = json.loads((backup_root / "manifest.json").read_text(encoding="utf-8"))
                raw_map = {str(e["db_id"]): e for e in manifest.get("entries", []) if isinstance(e, dict)}
                old_proj_root = str(manifest.get("source_project_root") or "")

                for idx, db_id in enumerate(unique_ids, start=1):
                    check_cancelled(cancel_event)
                    raw_entry = raw_map[db_id]
                    target_path = self._resolve_restore_target(raw_entry, catalog_map)
                    name = str(raw_entry.get("name") or db_id)
                    self._update_job(
                        job_id,
                        current_db=db_id,
                        message=f"[{idx}/{len(unique_ids)}] 正在恢复 {name}...",
                    )
                    base_done = completed_bytes

                    if raw_entry.get("kind") == "sqlite":
                        cur_item = catalog_map.get(db_id)
                        result = restore_sqlite_entry(
                            entry=raw_entry,
                            backup_root=backup_root,
                            target_path=target_path,
                            pre_restore_dir=pre_restore_dir,
                            include_companion_assets=include_companion_assets,
                            rewrite_abs_paths=rewrite_abs_paths,
                            old_project_root=old_proj_root,
                            new_project_root=str(self.project_root),
                            companion_specs=cur_item.companion_assets if cur_item else (),
                            cancel_event=cancel_event,
                        )
                        broadcast_modules.update(result.get("broadcast_modules") or [])
                        restored_count += 1
                        completed_bytes += int(raw_entry.get("size_bytes") or 0)
                        pct = min(98, max(5, int((completed_bytes / max(1, total_bytes)) * 96)))
                        self._update_job(job_id, processed_bytes=completed_bytes, progress=pct)
                    else:
                        def _on_ref_restore_prog(cur_ref: int, msg: str, _b: int = base_done, _n: str = name) -> None:
                            self._update_job(
                                job_id,
                                processed_bytes=_b + cur_ref,
                                progress=min(98, max(5, int(((_b + cur_ref) / max(1, total_bytes)) * 96))),
                                message=f"{_n}: {msg}",
                            )

                        restore_reference_entry(
                            entry=raw_entry,
                            backup_root=backup_root,
                            target_dir=target_path,
                            project_root=self.project_root,
                            cancel_event=cancel_event,
                            progress_cb=_on_ref_restore_prog,
                            reload_registry_cb=self._reload_bio_registry_if_default,
                        )
                        broadcast_modules.add("database")
                        restored_count += 1
                        completed_bytes += int(raw_entry.get("size_bytes") or 0)

                pre_path_str = str(pre_restore_dir) if (pre_restore_dir / "manifest.json").is_file() else ""
                self._finish_job(
                    job_id,
                    "success",
                    f"恢复完成，共还原 {len(unique_ids)} 个数据库",
                    progress=100,
                    processed_bytes=total_bytes,
                    pre_restore_path=pre_path_str,
                    broadcast_modules=sorted(broadcast_modules),
                    current_db="",
                )
            except BackupCancelledError:
                pre_path_str = str(pre_restore_dir) if (pre_restore_dir / "manifest.json").is_file() else ""
                partial_hint = (
                    f"（已恢复前 {restored_count} 个数据库，可通过留底副本回滚）"
                    if restored_count > 0
                    else ""
                )
                self._finish_job(
                    job_id,
                    "cancelled",
                    f"恢复任务已取消{partial_hint}",
                    progress=0,
                    pre_restore_path=pre_path_str,
                    broadcast_modules=sorted(broadcast_modules),
                    current_db="",
                )
            except Exception as exc:
                logger.exception("数据库恢复任务失败 [%s]: %s", job_id, exc)
                pre_path_str = str(pre_restore_dir) if (pre_restore_dir / "manifest.json").is_file() else ""
                partial_hint = (
                    f"（此前已恢复 {restored_count} 个数据库，可通过留底副本回滚）"
                    if restored_count > 0
                    else ""
                )
                self._finish_job(
                    job_id,
                    "error",
                    f"恢复失败: {exc}{partial_hint}",
                    progress=0,
                    error=str(exc),
                    pre_restore_path=pre_path_str,
                    broadcast_modules=sorted(broadcast_modules),
                    current_db="",
                )
            finally:
                if extract_dir is not None and extract_dir.exists():
                    shutil.rmtree(extract_dir, ignore_errors=True)

        t = threading.Thread(target=_run, name=f"db-restore-{job_id}", daemon=True)
        self._threads[job_id] = t
        t.start()
        return {"success": True, "job_id": job_id, "job": self.get_job(job_id)}

    def list_local_backups(self) -> List[Dict[str, Any]]:
        root = self._backup_root()
        if not root.is_dir():
            return []
        results: List[Dict[str, Any]] = []
        for entry in root.iterdir():
            if entry.name.startswith(".") or entry.name == "uploads":
                continue
            try:
                if entry.is_dir() and (entry / "manifest.json").is_file():
                    manifest_file = entry / "manifest.json"
                    if manifest_file.stat().st_size > MAX_MANIFEST_JSON_BYTES:
                        continue
                    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
                    if manifest.get("format") != BACKUP_FORMAT_ID:
                        continue
                    size_bytes, _, _ = compute_dir_stats(entry)
                    pkg_mode = "directory"
                elif entry.is_file() and entry.name.endswith(BACKUP_ZIP_SUFFIX):
                    with zipfile.ZipFile(entry, "r") as zf:
                        manifest_info = zf.getinfo("manifest.json")
                        if manifest_info.file_size > MAX_MANIFEST_JSON_BYTES:
                            continue
                        manifest = json.loads(zf.read(manifest_info).decode("utf-8"))
                    if manifest.get("format") != BACKUP_FORMAT_ID:
                        continue
                    size_bytes = entry.stat().st_size
                    pkg_mode = "zip"
                else:
                    continue
                entries = manifest.get("entries") or []
                results.append(
                    {
                        "backup_id": str(manifest.get("backup_id") or entry.name),
                        "name": entry.name,
                        "path": str(entry.resolve()),
                        "package_mode": pkg_mode,
                        "created_at": str(manifest.get("created_at") or ""),
                        "size_bytes": size_bytes,
                        "entry_count": len(entries),
                        "db_names": [str(e.get("name") or e.get("db_id") or "") for e in entries if isinstance(e, dict)],
                        "is_pre_restore": bool(manifest.get("is_pre_restore")) or entry.name.startswith("pre_restore_"),
                        "note": str(manifest.get("note") or ""),
                    }
                )
            except Exception as exc:
                logger.debug("跳过无法读取的历史备份 %s: %s", entry, exc)
                continue
        results.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return results

    def delete_local_backup(self, backup_path: str) -> Dict[str, Any]:
        root = self._backup_root().resolve()
        target = Path(backup_path).expanduser().resolve()
        if target == root or not _is_same_or_child(target, root):
            raise ValueError("仅允许删除默认备份目录下的历史快照")
        if not target.exists():
            raise FileNotFoundError("指定的备份快照不存在")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        return {"success": True, "deleted_path": str(target)}

    def save_uploaded_archive(self, filename: str, stream: BinaryIO) -> Dict[str, Any]:
        clean_name = Path(filename or "backup.biobak.zip").name
        if not clean_name.lower().endswith(".zip"):
            raise ValueError("仅支持上传 .biobak.zip 或 .zip 格式的备份包")
        upload_dir = self._backup_root() / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        target = upload_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}_{clean_name}"
        written = 0
        try:
            with open(target, "wb") as out:
                while True:
                    chunk = stream.read(_UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_ZIP_EXPORT_BYTES:
                        raise ValueError("上传的备份包超过 2 GB 上限")
                    out.write(chunk)
            preview = self.inspect_backup(str(target))
            return preview
        except Exception:
            if target.exists():
                try:
                    target.unlink()
                except OSError:
                    pass
            raise


_manager_lock = threading.Lock()
_singleton_manager: Optional[DbBackupManager] = None


def get_db_backup_manager() -> DbBackupManager:
    global _singleton_manager
    with _manager_lock:
        if _singleton_manager is None:
            from src.core.broadcaster import broadcaster

            def _notify(event_name: str, payload: Dict[str, Any]) -> None:
                broadcaster.broadcast_sync(event_name, payload)
                if event_name == "db_backup_event" and payload.get("kind") == "restore" and payload.get("status") == "success":
                    for mod in payload.get("broadcast_modules") or []:
                        broadcaster.broadcast_sync("data_updated", {"module": mod})

            _singleton_manager = DbBackupManager(event_notifier=_notify)
        return _singleton_manager
