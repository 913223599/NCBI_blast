# -*- coding: utf-8 -*-
"""旧独立目录只读迁移向导：迁入本机项目（附图自动外置）、宿主记忆与原始文献副本。"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import animal_knowledge as AK
from . import photos as PH
from .paths import atomic_write_bytes, atomic_write_text, get_storage_root

logger = logging.getLogger(__name__)


def _locate_legacy_app_dir(legacy_root: Path) -> Path:
    resolved = legacy_root.expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError("指定的旧目录不存在或不可访问")
    nested = resolved / "报告生成工具"
    if (nested / "data").is_dir() or (nested / "assets" / "evidence").is_dir():
        return nested
    if (resolved / "data").is_dir() or (resolved / "assets" / "evidence").is_dir():
        return resolved
    raise ValueError("未在指定目录中找到旧版报告工具的数据（data/ 或 assets/evidence/）")


def _externalize_project_photos(
    project: Dict[str, Any],
    target_storage: Path,
) -> int:
    count = 0
    pid = str(project.get("project_id") or "")
    for photo in project.get("photos") or []:
        if not isinstance(photo, dict):
            continue
        inline_b64 = photo.get("data")
        if isinstance(inline_b64, str) and inline_b64:
            raw = base64.b64decode(inline_b64)
            photo_id = str(photo.get("id") or "")
            if not re.fullmatch(r"[a-f0-9]{32}", photo_id):
                continue
            dst = PH.photo_file_path(pid, photo_id, storage_root=target_storage)
            atomic_write_bytes(dst, raw)
            photo.pop("data", None)
            photo["size_bytes"] = len(raw)
            photo["sha256"] = photo.get("sha256") or hashlib.sha256(raw).hexdigest()
            count += 1
    return count


def migrate_legacy_directory(
    legacy_root: Path | str,
    target_storage: Optional[Path] = None,
) -> Dict[str, Any]:
    """严格只读扫描旧目录，安全迁移至本地用户数据目录（严禁修改源目录）。"""
    app_dir = _locate_legacy_app_dir(Path(legacy_root))
    dest = Path(target_storage) if target_storage is not None else get_storage_root()
    projects_dst = dest / "projects"
    projects_dst.mkdir(parents=True, exist_ok=True)

    projects_migrated = 0
    photos_externalized = 0
    skipped_existing = 0
    errors: List[str] = []

    data_dir = app_dir / "data"
    if data_dir.is_dir():
        for src_file in sorted(data_dir.glob("*.json")):
            if not re.fullmatch(r"[a-f0-9]{32}", src_file.stem):
                continue
            dst_file = projects_dst / src_file.name
            if dst_file.exists():
                skipped_existing += 1
                continue
            try:
                data = json.loads(src_file.read_text(encoding="utf-8"))
                photos_externalized += _externalize_project_photos(data, dest)
                atomic_write_text(dst_file, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                projects_migrated += 1
            except Exception as exc:
                msg = f"{src_file.name}: {exc}"
                logger.warning("迁移旧项目失败: %s", msg)
                errors.append(msg)

        # 迁移 current.txt
        old_current = data_dir / "current.txt"
        new_current = projects_dst / "current.txt"
        if old_current.is_file() and not new_current.exists():
            cid = old_current.read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[a-f0-9]{32}", cid) and (projects_dst / f"{cid}.json").is_file():
                atomic_write_text(new_current, cid)

    records_merged = 0
    memories_merged = 0
    old_kb = data_dir / "knowledge" / "animal_library.json"
    if old_kb.is_file():
        try:
            ext_data = json.loads(old_kb.read_text(encoding="utf-8"))
            target_store = AK.Store(dest / "knowledge" / "animal_library.json")
            merged = target_store.merge_external(ext_data)
            records_merged = merged["records_merged"]
            memories_merged = merged["memories_merged"]
        except Exception as exc:
            msg = f"animal_library.json: {exc}"
            logger.warning("合并旧本地病原库失败: %s", msg)
            errors.append(msg)

    evidence_docs_copied = 0
    old_ev_dir = app_dir / "assets" / "evidence"
    if old_ev_dir.is_dir():
        docs_dst = dest / "evidence_docs"
        docs_dst.mkdir(parents=True, exist_ok=True)
        for item in sorted(old_ev_dir.iterdir()):
            if not item.is_file():
                continue
            if item.name in ("library.json", "菌种资料.csv", "文献指标.csv", "资料说明.md", "动物宿主覆盖说明.md", "影响资料补充说明.md"):
                continue
            target_doc = docs_dst / item.name
            if target_doc.exists():
                continue
            try:
                shutil.copy2(item, target_doc)
                evidence_docs_copied += 1
            except OSError as exc:
                logger.warning("复制原始文献副本失败 (%s): %s", item.name, exc)
                errors.append(f"{item.name}: {exc}")

    return {
        "source_dir": str(app_dir),
        "target_storage": str(dest),
        "projects_migrated": projects_migrated,
        "skipped_existing": skipped_existing,
        "photos_externalized": photos_externalized,
        "records_merged": records_merged,
        "memories_merged": memories_merged,
        "evidence_docs_copied": evidence_docs_copied,
        "errors": errors,
    }
