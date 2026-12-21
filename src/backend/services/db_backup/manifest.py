# -*- coding: utf-8 -*-
"""备份清单格式、校验指纹计算、安全路径守卫与备份包预览检验。"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, IO, List, Optional, Tuple

from .catalog import DbCatalogItem

BACKUP_FORMAT_ID = "ncbi-bio-station-db-backup"
BACKUP_FORMAT_VERSION = 1
BACKUP_ZIP_SUFFIX = ".biobak.zip"

HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB
QUICK_HASH_THRESHOLD_BYTES = 16 * 1024 * 1024  # 16 MiB
QUICK_HASH_SLICE_BYTES = 1024 * 1024  # 1 MiB
MAX_ZIP_EXPORT_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB
MAX_ZIP_STREAM_VERIFY_BYTES = 512 * 1024 * 1024  # 512 MiB
MAX_MANIFEST_JSON_BYTES = 8 * 1024 * 1024  # 8 MiB
SQLITE_MAGIC = b"SQLite format 3\x00"


class BackupCancelledError(RuntimeError):
    """用户主动取消备份或恢复任务。"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_cancelled(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise BackupCancelledError("任务已被用户取消")


def validate_safe_rel_path(rel: str) -> Path:
    """校验备份清单内相对路径合法性，防御路径穿越、驱动器前缀与 NTFS ADS。"""
    text = str(rel or "").replace("\\", "/")
    if not text or text.startswith("/") or os.path.isabs(text):
        raise ValueError(f"备份条目包含非法绝对路径: {rel!r}")
    if ":" in text or "\x00" in text:
        raise ValueError(f"备份条目包含非法字符或驱动器前缀: {rel!r}")
    parts = [p for p in text.split("/") if p]
    if not parts or any(p in {".", ".."} for p in parts):
        raise ValueError(f"备份条目存在路径穿越风险: {rel!r}")
    return Path(*parts)


def resolve_inside_dir(base_dir: Path, rel: str) -> Path:
    base_resolved = base_dir.resolve()
    safe_rel = validate_safe_rel_path(rel)
    target = (base_resolved / safe_rel).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"备份路径越界，已拦截: {rel!r}") from exc
    return target


def compute_stream_sha256(
    stream: IO[bytes],
    cancel_event: Optional[threading.Event] = None,
) -> str:
    digest = hashlib.sha256()
    while True:
        check_cancelled(cancel_event)
        chunk = stream.read(HASH_CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
    return digest.hexdigest()


def compute_file_sha256(
    file_path: Path,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    with open(file_path, "rb") as fh:
        return compute_stream_sha256(fh, cancel_event=cancel_event)


def compute_quick_fingerprint(
    file_path: Path,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """计算参考库文件快速指纹：<=16 MiB 用全文件 SHA-256，大文件用头/中/尾各 1 MiB + 长度摘要。"""
    st = file_path.stat()
    size = st.st_size
    if size <= QUICK_HASH_THRESHOLD_BYTES:
        return f"sha256:{compute_file_sha256(file_path, cancel_event=cancel_event)}"

    digest = hashlib.sha256()
    digest.update(str(size).encode("ascii"))
    offsets = (0, max(0, (size // 2) - (QUICK_HASH_SLICE_BYTES // 2)), max(0, size - QUICK_HASH_SLICE_BYTES))
    with open(file_path, "rb") as fh:
        for offset in offsets:
            check_cancelled(cancel_event)
            fh.seek(offset)
            digest.update(fh.read(QUICK_HASH_SLICE_BYTES))
    return f"quick:{digest.hexdigest()}"


def _is_sqlite_magic_file(file_path: Path) -> bool:
    try:
        with open(file_path, "rb") as fh:
            return fh.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
    except OSError:
        return False


def _validate_manifest_header(manifest: Any) -> Dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ValueError("备份清单 manifest.json 格式无效")
    if manifest.get("format") != BACKUP_FORMAT_ID:
        raise ValueError("不是有效的 NCBI Bio-Station 数据库备份包")
    version = manifest.get("version")
    if version != BACKUP_FORMAT_VERSION:
        raise ValueError(f"不支持的备份包格式版本: {version!r}")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise ValueError("备份清单缺少 entries 列表")
    return manifest


def _validate_zip_members(zf: zipfile.ZipFile) -> Dict[str, zipfile.ZipInfo]:
    infos: Dict[str, zipfile.ZipInfo] = {}
    total_bytes = 0
    for info in zf.infolist():
        name = info.filename
        if name.endswith("/"):
            continue
        _ = validate_safe_rel_path(name)
        unix_mode = (info.external_attr >> 16) & 0xFFFF
        if unix_mode and stat.S_ISLNK(unix_mode):
            raise ValueError(f"备份压缩包包含受限符号链接: {name}")
        total_bytes += max(0, int(info.file_size or 0))
        if total_bytes > MAX_ZIP_EXPORT_BYTES * 2:
            raise ValueError("备份压缩包解压体积超过安全上限")
        norm_name = name.replace("\\", "/")
        infos[norm_name] = info
    return infos


def _verify_sqlite_dir_entry(backup_root: Path, entry: Dict[str, Any]) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    rel_path = str(entry.get("payload_rel_path") or "")
    expected_size = int(entry.get("size_bytes") or 0)
    expected_sha = str(entry.get("sha256") or "")
    try:
        db_file = resolve_inside_dir(backup_root, rel_path)
    except ValueError as exc:
        return False, [str(exc)]
    if not db_file.is_file():
        return False, [f"缺少数据库文件: {rel_path}"]
    actual_size = db_file.stat().st_size
    if actual_size != expected_size:
        issues.append(f"文件大小不一致（记录 {expected_size}，实际 {actual_size}）")
    if not _is_sqlite_magic_file(db_file):
        issues.append("文件头不是有效的 SQLite 数据库")
    if expected_sha:
        actual_sha = compute_file_sha256(db_file)
        if actual_sha != expected_sha:
            issues.append("SHA-256 校验失败，备份文件可能已损坏或被修改")
    return not issues, issues


def _verify_reference_dir_entry(
    backup_root: Path,
    entry: Dict[str, Any],
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    payload_rel = str(entry.get("payload_rel_path") or "")
    manifest_rel = str(entry.get("file_manifest_rel_path") or "")
    try:
        payload_dir = resolve_inside_dir(backup_root, payload_rel)
        files_json = resolve_inside_dir(backup_root, manifest_rel)
    except ValueError as exc:
        return False, [str(exc)]
    if not payload_dir.is_dir():
        return False, [f"缺少参考库目录: {payload_rel}"]
    if not files_json.is_file():
        return False, [f"缺少文件清单: {manifest_rel}"]

    try:
        file_list = json.loads(files_json.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return False, [f"读取文件清单失败: {exc}"]

    if not isinstance(file_list, list):
        return False, ["参考库文件清单格式无效"]

    missing_count = 0
    mismatch_count = 0
    for rec in file_list:
        check_cancelled(cancel_event)
        if not isinstance(rec, dict):
            continue
        rel = str(rec.get("rel_path") or "")
        exp_size = int(rec.get("size") or 0)
        try:
            target = resolve_inside_dir(payload_dir, rel)
        except ValueError as exc:
            issues.append(str(exc))
            continue
        if not target.is_file():
            missing_count += 1
        elif target.stat().st_size != exp_size:
            mismatch_count += 1

    if missing_count:
        issues.append(f"缺失 {missing_count} 个参考库文件")
    if mismatch_count:
        issues.append(f"有 {mismatch_count} 个文件大小与清单不一致")

    for marker in entry.get("markers") or []:
        try:
            if not resolve_inside_dir(payload_dir, str(marker)).exists():
                issues.append(f"缺少必检标记文件: {marker}")
        except ValueError as exc:
            issues.append(str(exc))

    sample_checksums = entry.get("sample_checksums") or {}
    if isinstance(sample_checksums, dict):
        for rel, expected_fp in sample_checksums.items():
            check_cancelled(cancel_event)
            try:
                target = resolve_inside_dir(payload_dir, str(rel))
            except ValueError as exc:
                issues.append(str(exc))
                continue
            if not target.is_file():
                issues.append(f"抽样校验文件缺失: {rel}")
                continue
            actual_fp = compute_quick_fingerprint(target, cancel_event=cancel_event)
            if actual_fp != expected_fp:
                issues.append(f"文件指纹不匹配: {rel}")

    return not issues, issues


def _verify_zip_entry(zf: zipfile.ZipFile, member_map: Dict[str, zipfile.ZipInfo], entry: Dict[str, Any]) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    kind = str(entry.get("kind") or "")
    rel = str(entry.get("payload_rel_path") or "").replace("\\", "/")
    if kind == "sqlite":
        info = member_map.get(rel)
        if info is None:
            return False, [f"压缩包缺少数据库文件: {rel}"]
        exp_size = int(entry.get("size_bytes") or 0)
        if info.file_size != exp_size:
            issues.append(f"文件大小不一致（记录 {exp_size}，实际 {info.file_size}）")
        with zf.open(info, "r") as stream:
            head = stream.read(len(SQLITE_MAGIC))
            if head != SQLITE_MAGIC:
                issues.append("文件头不是有效的 SQLite 数据库")
        expected_sha = str(entry.get("sha256") or "")
        if expected_sha and info.file_size <= MAX_ZIP_STREAM_VERIFY_BYTES:
            with zf.open(info, "r") as stream:
                if compute_stream_sha256(stream) != expected_sha:
                    issues.append("SHA-256 校验失败，压缩包内文件可能已损坏")
        return not issues, issues

    # reference entry inside zip
    manifest_rel = str(entry.get("file_manifest_rel_path") or "").replace("\\", "/")
    minfo = member_map.get(manifest_rel)
    if minfo is None:
        return False, [f"压缩包缺少文件清单: {manifest_rel}"]
    file_list = json.loads(zf.read(minfo).decode("utf-8"))
    missing_count = 0
    mismatch_count = 0
    prefix = rel.rstrip("/") + "/"
    for rec in file_list:
        if not isinstance(rec, dict):
            continue
        m_rel = prefix + str(rec.get("rel_path") or "").replace("\\", "/")
        info = member_map.get(m_rel)
        if info is None:
            missing_count += 1
        elif info.file_size != int(rec.get("size") or 0):
            mismatch_count += 1
    if missing_count:
        issues.append(f"压缩包缺失 {missing_count} 个参考库文件")
    if mismatch_count:
        issues.append(f"压缩包有 {mismatch_count} 个文件大小不一致")
    for marker in entry.get("markers") or []:
        marker_rel = prefix + str(marker).replace("\\", "/").lstrip("/")
        if marker_rel not in member_map:
            issues.append(f"压缩包缺少必检标记文件: {marker}")
    return not issues, issues


def _norm_root_for_compare(raw: str) -> str:
    return str(raw or "").replace("\\", "/").rstrip("/").lower()


def _enrich_preview_entry(
    entry: Dict[str, Any],
    catalog_map: Dict[str, DbCatalogItem],
    valid: bool,
    issues: List[str],
) -> Dict[str, Any]:
    db_id = str(entry.get("db_id") or "")
    current = catalog_map.get(db_id)
    has_companions = bool(entry.get("companion_assets"))
    return {
        "db_id": db_id,
        "name": str(entry.get("name") or (current.name if current else db_id)),
        "kind": str(entry.get("kind") or "sqlite"),
        "group": str(entry.get("group") or (current.group if current else "analysis")),
        "size_bytes": int(entry.get("size_bytes") or 0),
        "file_count": int(entry.get("file_count") or 1),
        "table_counts": dict(entry.get("table_counts") or {}),
        "integrity": str(entry.get("integrity") or ""),
        "valid": valid,
        "issues": issues,
        "current_exists": current.exists if current else False,
        "current_size_bytes": current.size_bytes if current else 0,
        "current_locked": current.locked if current else False,
        "lock_reason": current.lock_reason if current else "",
        "has_companion_assets": has_companions,
        "supports_path_rewrite": bool(current.has_abs_paths) if current else db_id in {"annotation", "phage_structure"},
        "is_known_db": current is not None or str(entry.get("kind")) == "reference",
    }


def inspect_backup_source(
    source_path: Path,
    catalog_map: Dict[str, DbCatalogItem],
    *,
    current_project_root: str = "",
    cancel_event: Optional[threading.Event] = None,
) -> Dict[str, Any]:
    """校验并生成备份源（目录包或 .biobak.zip）的结构化预览报告。"""
    src = Path(source_path).resolve()
    if not src.exists():
        raise ValueError(f"指定的备份路径不存在: {src}")

    if src.is_dir():
        manifest_path = src / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError("该文件夹不是有效的备份包（缺少 manifest.json）")
        if manifest_path.stat().st_size > MAX_MANIFEST_JSON_BYTES:
            raise ValueError("备份清单 manifest.json 超过安全大小上限")
        manifest = _validate_manifest_header(json.loads(manifest_path.read_text(encoding="utf-8")))
        preview_entries: List[Dict[str, Any]] = []
        for raw in manifest["entries"]:
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("kind") or "")
            if kind == "sqlite":
                ok, issues = _verify_sqlite_dir_entry(src, raw)
            else:
                ok, issues = _verify_reference_dir_entry(src, raw, cancel_event=cancel_event)
            preview_entries.append(_enrich_preview_entry(raw, catalog_map, ok, issues))
        package_mode = "directory"
    elif src.is_file() and src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src, "r") as zf:
            member_map = _validate_zip_members(zf)
            manifest_info = member_map.get("manifest.json")
            if manifest_info is None:
                raise ValueError("该压缩包缺少 manifest.json，不是有效的数据库备份包")
            if manifest_info.file_size > MAX_MANIFEST_JSON_BYTES:
                raise ValueError("压缩包内的 manifest.json 超过安全大小上限")
            manifest = _validate_manifest_header(json.loads(zf.read(manifest_info).decode("utf-8")))
            preview_entries = []
            for raw in manifest["entries"]:
                if not isinstance(raw, dict):
                    continue
                ok, issues = _verify_zip_entry(zf, member_map, raw)
                preview_entries.append(_enrich_preview_entry(raw, catalog_map, ok, issues))
        package_mode = "zip"
    else:
        raise ValueError("请选择包含 manifest.json 的备份文件夹，或 .biobak.zip 备份压缩包")

    src_proj = str(manifest.get("source_project_root") or "")
    path_mismatch = bool(
        src_proj
        and current_project_root
        and _norm_root_for_compare(src_proj) != _norm_root_for_compare(current_project_root)
    )
    all_valid = bool(preview_entries) and all(item["valid"] for item in preview_entries)
    return {
        "success": True,
        "valid": all_valid,
        "source_path": str(src),
        "package_mode": package_mode,
        "backup_id": str(manifest.get("backup_id") or ""),
        "created_at": str(manifest.get("created_at") or ""),
        "app_version": str(manifest.get("app_version") or ""),
        "note": str(manifest.get("note") or ""),
        "is_pre_restore": bool(manifest.get("is_pre_restore")),
        "source_project_root": src_proj,
        "source_data_root": str(manifest.get("source_data_root") or ""),
        "path_mismatch": path_mismatch,
        "entries": preview_entries,
    }
