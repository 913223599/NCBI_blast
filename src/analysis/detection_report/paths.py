# -*- coding: utf-8 -*-
"""检测报告模块资源路径、本地用户数据目录与配置文件读写。"""
from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CONFIG_FILENAME = "detection_report_config.json"
DEFAULT_CONFIG_FILENAME = "detection_report_config.default.json"
_CONFIG_LOCK = threading.RLock()

DEFAULT_METHOD_TEXT = "样本经细菌分离纯化后提取模板，扩增 16S rRNA 基因并进行 Sanger 测序与序列比对鉴定"
DEFAULT_DATABASE_FALLBACK = (
    "NCBI RefSeq 16S rRNA 细菌与古菌模式菌株参考数据库（16S_ribosomal_RNA，本地 BLASTN 比对）"
)
_LEGACY_METHOD_PLACEHOLDERS = ("上游实验流程待核实",)
_LEGACY_DATABASE_PLACEHOLDERS = ("数据库版本待核实",)


def resolve_actual_16s_database_text() -> str:
    """读取本地实际部署的 NCBI 16S_ribosomal_RNA 元数据生成准确数据库说明。"""
    candidates = [
        get_data_root() / "database" / "16S" / "ncbi" / "16S_ribosomal_RNA-nucl-metadata.json",
        PROJECT_ROOT / "database" / "16S" / "ncbi" / "16S_ribosomal_RNA-nucl-metadata.json",
    ]
    seen: set[Path] = set()
    for meta_path in candidates:
        resolved = meta_path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if not resolved.is_file():
            continue
        try:
            meta = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.debug("读取 16S 数据库元数据失败 (%s): %s", resolved, exc)
            continue
        if not isinstance(meta, dict):
            continue
        dbname = str(meta.get("dbname") or "16S_ribosomal_RNA").strip()
        updated = str(meta.get("last-updated") or "").strip()[:10]
        seq_count = meta.get("number-of-sequences")
        details = [dbname]
        if updated:
            details.append(f"更新日期 {updated}")
        if isinstance(seq_count, int) and seq_count > 0:
            details.append(f"收录 {seq_count:,} 条参考序列")
        details.append("本地 BLASTN 比对")
        return f"NCBI RefSeq 16S rRNA 细菌与古菌模式菌株参考数据库（{'，'.join(details)}）"
    return DEFAULT_DATABASE_FALLBACK


def get_resource_dir() -> Path:
    """返回检测报告只读静态资源目录（兼容 Electron 打包资源目录）。"""
    env_res = (os.environ.get("BIOSTATION_RESOURCES_DIR") or "").strip()
    if env_res:
        candidate = Path(env_res).expanduser().resolve() / "src" / "resources" / "detection_report"
        if candidate.is_dir():
            return candidate
    return PROJECT_ROOT / "src" / "resources" / "detection_report"


def get_data_root() -> Path:
    """返回本地可写数据根目录（BIOSTATION_DATA_DIR 优先，其次仓库根目录）。"""
    for env_name in ("BIOSTATION_DATA_DIR", "NCBI_DATA_DIR"):
        raw = (os.environ.get(env_name) or "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
    return PROJECT_ROOT


def get_storage_root() -> Path:
    """返回检测报告模块本地持久化目录 storage/detection_report。"""
    return get_data_root() / "storage" / "detection_report"


def get_config_path() -> Path:
    """返回本地检测报告配置文件路径（不入 Git）。"""
    return get_data_root() / CONFIG_FILENAME


def get_default_config_path() -> Path:
    """返回仓库内默认模板配置文件路径。"""
    env_res = (os.environ.get("BIOSTATION_RESOURCES_DIR") or "").strip()
    if env_res:
        candidate = Path(env_res).expanduser().resolve() / DEFAULT_CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return PROJECT_ROOT / DEFAULT_CONFIG_FILENAME


def atomic_write_text(path: Path, text: str) -> None:
    """经同目录临时文件 + os.replace 原子写入 UTF-8 文本。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError as exc:
                logger.debug("清理临时文件失败 (%s): %s", tmp, exc)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """经同目录临时文件 + os.replace 原子写入二进制文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError as exc:
                logger.debug("清理临时文件失败 (%s): %s", tmp, exc)


def load_report_config() -> Dict[str, Any]:
    """合并默认模板与本地配置返回检测报告运行配置。"""
    actual_db = resolve_actual_16s_database_text()
    defaults: Dict[str, Any] = {
        "org_header": "微生物检测分析实验室",
        "footer_copyright": "未经许可，部分复制本报告内容无效。",
        "default_method": DEFAULT_METHOD_TEXT,
        "default_database": actual_db,
        "ai_channel": "electron_window",
        "llm_model": "",
        "llm_base_url": "",
        "custom_ai_platforms": [],
    }
    default_path = get_default_config_path()
    if default_path.is_file():
        try:
            loaded = json.loads(default_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取默认检测报告配置失败 (%s): %s", default_path, exc)

    # 仅当默认模板仍未携带真实元数据日期/条数时，用实际本地 16S 元数据补齐
    cur_def_db = str(defaults.get("default_database") or "")
    if "更新日期" not in cur_def_db and "更新日期" in actual_db:
        defaults["default_database"] = actual_db

    user_path = get_config_path()
    with _CONFIG_LOCK:
        if user_path.is_file():
            try:
                loaded_user = json.loads(user_path.read_text(encoding="utf-8"))
                if isinstance(loaded_user, dict):
                    defaults.update(loaded_user)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("读取本地检测报告配置失败 (%s): %s", user_path, exc)

    # 若本地旧配置仍是待核实占位文案，自动升级为新默认说明；保留用户自定义内容
    method_val = str(defaults.get("default_method") or "")
    if not method_val.strip() or any(p in method_val for p in _LEGACY_METHOD_PLACEHOLDERS):
        defaults["default_method"] = DEFAULT_METHOD_TEXT
    db_val = str(defaults.get("default_database") or "")
    if not db_val.strip() or any(p in db_val for p in _LEGACY_DATABASE_PLACEHOLDERS):
        defaults["default_database"] = actual_db
    return defaults


def save_report_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    """校验并原子保存检测报告本地配置。"""
    allowed_keys = {
        "org_header",
        "footer_copyright",
        "default_method",
        "default_database",
        "ai_channel",
        "llm_model",
        "llm_base_url",
        "custom_ai_platforms",
    }
    with _CONFIG_LOCK:
        current = load_report_config()
        for key, value in patch.items():
            if key not in allowed_keys:
                continue
            if key == "ai_channel" and value not in ("llm_api", "electron_window", "browser_extension", "manual"):
                raise ValueError("无效的 AI 解读通道")
            if key == "custom_ai_platforms":
                if not isinstance(value, list):
                    raise ValueError("自定义平台配置须为列表")
                current[key] = value[:20]
            else:
                text = str(value or "").strip()
                if len(text) > 500:
                    raise ValueError(f"配置项 {key} 长度不能超过 500 字符")
                current[key] = text
        atomic_write_text(
            get_config_path(),
            json.dumps(current, ensure_ascii=False, indent=2) + "\n",
        )
        return current
