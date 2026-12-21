# -*- coding: utf-8 -*-
"""生信参考库多线程流式导出、完整性校验、原子切换与注册表同步。"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.resource_guard import get_safe_cpu_budget

from .catalog import DbCatalogItem, should_skip_entry
from .manifest import (
    BackupCancelledError,
    HASH_CHUNK_BYTES,
    check_cancelled,
    compute_quick_fingerprint,
    resolve_inside_dir,
)

logger = logging.getLogger("api_server.db_backup.reference_ops")

_FREE_SPACE_MARGIN_BYTES = 64 * 1024 * 1024  # 64 MiB
_SAMPLE_CHECKSUM_LIMIT = 20


def _ensure_free_space(target_dir: Path, required_bytes: int, label: str) -> None:
    probe = target_dir
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        free = shutil.disk_usage(probe).free
    except OSError:
        return
    if free < required_bytes:
        need_gb = required_bytes / (1024 ** 3)
        free_gb = free / (1024 ** 3)
        raise ValueError(f"{label}所在磁盘空间不足（需要至少 {need_gb:.2f} GB，当前可用 {free_gb:.2f} GB）")


def _scan_reference_files(src_dir: Path) -> Tuple[List[Dict[str, Any]], int]:
    files: List[Dict[str, Any]] = []
    total_bytes = 0
    stack: List[Path] = [src_dir]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if not should_skip_entry(entry.name, True):
                        stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    if should_skip_entry(entry.name, False):
                        continue
                    size = entry.stat(follow_symlinks=False).st_size
                    rel = Path(entry.path).relative_to(src_dir).as_posix()
                    files.append({"rel_path": rel, "size": size})
                    total_bytes += size
    files.sort(key=lambda r: r["rel_path"])
    return files, total_bytes


def _copy_single_file(
    src_file: Path,
    dst_file: Path,
    cancel_event: Optional[threading.Event],
    on_bytes: Callable[[int, str], None],
    rel_label: str,
) -> int:
    check_cancelled(cancel_event)
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    copied = 0
    with open(src_file, "rb") as rf, open(dst_file, "wb") as wf:
        while True:
            check_cancelled(cancel_event)
            chunk = rf.read(HASH_CHUNK_BYTES)
            if not chunk:
                break
            wf.write(chunk)
            copied += len(chunk)
            on_bytes(len(chunk), rel_label)
    try:
        shutil.copystat(src_file, dst_file)
    except OSError:
        pass
    return copied


def _copy_files_parallel(
    *,
    src_root: Path,
    dst_root: Path,
    file_list: List[Dict[str, Any]],
    cancel_event: Optional[threading.Event],
    progress_cb: Optional[Callable[[int, str], None]],
) -> None:
    dst_root.mkdir(parents=True, exist_ok=True)
    workers = min(8, max(2, get_safe_cpu_budget(reserve_cores=2)))
    if len(file_list) <= 2:
        workers = 1

    prog_lock = threading.Lock()
    done_bytes = 0

    def _on_chunk(nbytes: int, rel_label: str) -> None:
        nonlocal done_bytes
        if progress_cb is None:
            return
        with prog_lock:
            done_bytes += nbytes
            current = done_bytes
        progress_cb(current, rel_label)

    def _worker(rec: Dict[str, Any]) -> None:
        rel = str(rec["rel_path"])
        _copy_single_file(
            src_root / rel,
            dst_root / rel,
            cancel_event,
            _on_chunk,
            rel,
        )

    if workers == 1:
        for rec in file_list:
            _worker(rec)
        return

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_worker, rec) for rec in file_list]
        for fut in as_completed(futures):
            if cancel_event is not None and cancel_event.is_set():
                for pending in futures:
                    pending.cancel()
                raise BackupCancelledError("任务已被用户取消")
            fut.result()


def _select_sample_files(file_list: List[Dict[str, Any]], markers: Tuple[str, ...]) -> List[str]:
    existing = {str(r["rel_path"]) for r in file_list}
    selected: List[str] = []
    for m in markers:
        if m in existing and m not in selected:
            selected.append(m)
    if len(file_list) <= _SAMPLE_CHECKSUM_LIMIT:
        for rec in file_list:
            rel = str(rec["rel_path"])
            if rel not in selected:
                selected.append(rel)
        return selected
    step = max(1, len(file_list) // _SAMPLE_CHECKSUM_LIMIT)
    for rec in file_list[::step]:
        rel = str(rec["rel_path"])
        if rel not in selected:
            selected.append(rel)
        if len(selected) >= _SAMPLE_CHECKSUM_LIMIT + len(markers):
            break
    return selected


def export_reference_entry(
    *,
    item: DbCatalogItem,
    backup_root: Path,
    registry_meta: Optional[Dict[str, Any]],
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
) -> Dict[str, Any]:
    """多线程流式导出单个生信参考库目录，并生成文件清单与抽样指纹。"""
    check_cancelled(cancel_event)
    if not item.path.is_dir():
        raise FileNotFoundError(f"参考库目录不存在: {item.path}")

    file_list, total_bytes = _scan_reference_files(item.path)
    _ensure_free_space(backup_root, total_bytes + _FREE_SPACE_MARGIN_BYTES, "备份目标")

    payload_rel = Path("reference") / item.db_id
    payload_dir = backup_root / payload_rel
    file_manifest_rel = (Path("reference") / f"{item.db_id}.files.json").as_posix()

    try:
        _copy_files_parallel(
            src_root=item.path,
            dst_root=payload_dir,
            file_list=file_list,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
        )
        sample_paths = _select_sample_files(file_list, item.markers)
        sample_checksums: Dict[str, str] = {}
        for rel in sample_paths:
            check_cancelled(cancel_event)
            sample_checksums[rel] = compute_quick_fingerprint(payload_dir / rel, cancel_event=cancel_event)

        manifest_path = backup_root / file_manifest_rel
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(file_list, ensure_ascii=False), encoding="utf-8")
    except Exception:
        if payload_dir.exists():
            shutil.rmtree(payload_dir, ignore_errors=True)
        manifest_file = backup_root / file_manifest_rel
        if manifest_file.exists():
            try:
                manifest_file.unlink()
            except OSError:
                pass
        raise

    return {
        "db_id": item.db_id,
        "name": item.name,
        "kind": "reference",
        "group": "reference",
        "local_folder": item.local_folder,
        "payload_rel_path": payload_rel.as_posix(),
        "file_manifest_rel_path": file_manifest_rel,
        "size_bytes": total_bytes,
        "file_count": len(file_list),
        "markers": [m for m in item.markers if (item.path / m).exists()],
        "sample_checksums": sample_checksums,
        "registry_meta": dict(registry_meta) if isinstance(registry_meta, dict) else None,
    }


def _merge_registry_meta(project_root: Path, db_id: str, registry_meta: Dict[str, Any]) -> None:
    target = project_root / "database" / "registry.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    data: Dict[str, Any] = {"remotes": {}}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取现有 registry.json 失败，将重建: %s", exc)
    remotes = data.setdefault("remotes", {})
    if not isinstance(remotes, dict):
        remotes = {}
        data["remotes"] = remotes
    remotes[db_id] = dict(registry_meta)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def _verify_dir_against_entry(
    target_dir: Path,
    file_list: List[Dict[str, Any]],
    entry: Dict[str, Any],
    cancel_event: Optional[threading.Event],
) -> None:
    for rec in file_list:
        check_cancelled(cancel_event)
        rel = str(rec["rel_path"])
        target = resolve_inside_dir(target_dir, rel)
        if not target.is_file():
            raise ValueError(f"参考库文件缺失: {rel}")
        if target.stat().st_size != int(rec["size"]):
            raise ValueError(f"参考库文件大小不匹配: {rel}")
    for rel, expected_fp in (entry.get("sample_checksums") or {}).items():
        check_cancelled(cancel_event)
        target = resolve_inside_dir(target_dir, str(rel))
        if compute_quick_fingerprint(target, cancel_event=cancel_event) != expected_fp:
            raise ValueError(f"参考库抽样指纹校验失败: {rel}")


def restore_reference_entry(
    *,
    entry: Dict[str, Any],
    backup_root: Path,
    target_dir: Path,
    project_root: Path,
    cancel_event: Optional[threading.Event] = None,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    reload_registry_cb: Optional[Callable[[], List[str]]] = None,
) -> Dict[str, Any]:
    """校验、暂存复制并原子切换恢复单个生信参考库目录，失败自动还原旧目录。"""
    check_cancelled(cancel_event)
    db_id = str(entry.get("db_id") or "")
    payload_dir = resolve_inside_dir(backup_root, str(entry.get("payload_rel_path") or ""))
    manifest_file = resolve_inside_dir(backup_root, str(entry.get("file_manifest_rel_path") or ""))
    if not payload_dir.is_dir() or not manifest_file.is_file():
        raise FileNotFoundError(f"参考库 {db_id} 备份内容不完整")

    file_list = json.loads(manifest_file.read_text(encoding="utf-8"))
    if not isinstance(file_list, list):
        raise ValueError(f"参考库 {db_id} 文件清单格式无效")

    _verify_dir_against_entry(payload_dir, file_list, entry, cancel_event)
    total_bytes = int(entry.get("size_bytes") or 0)
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    _ensure_free_space(target_dir.parent, int(total_bytes * 1.05) + _FREE_SPACE_MARGIN_BYTES, "恢复目标")

    staging_dir = target_dir.parent / f".restore_{db_id}_{uuid.uuid4().hex[:8]}"
    rollback_dir = target_dir.parent / f".pre_restore_{db_id}_{uuid.uuid4().hex[:8]}"
    moved_old = False

    try:
        _copy_files_parallel(
            src_root=payload_dir,
            dst_root=staging_dir,
            file_list=file_list,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
        )
        _verify_dir_against_entry(staging_dir, file_list, entry, cancel_event)
        check_cancelled(cancel_event)

        if target_dir.exists():
            os.rename(target_dir, rollback_dir)
            moved_old = True
        os.rename(staging_dir, target_dir)
        moved_old = False
    except Exception:
        if moved_old and rollback_dir.exists() and not target_dir.exists():
            try:
                os.rename(rollback_dir, target_dir)
            except OSError as rb_exc:
                logger.error("回滚参考库 %s 失败: %s", db_id, rb_exc)
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    else:
        if rollback_dir.exists():
            shutil.rmtree(rollback_dir, ignore_errors=True)

    registry_meta = entry.get("registry_meta")
    if isinstance(registry_meta, dict):
        _merge_registry_meta(project_root, db_id, registry_meta)

    if reload_registry_cb is not None:
        try:
            reload_registry_cb()
        except Exception as exc:
            logger.warning("恢复参考库后刷新注册表失败: %s", exc)

    return {"db_id": db_id, "file_count": len(file_list), "size_bytes": total_bytes}
