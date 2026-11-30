# -*- coding: utf-8 -*-
"""
WSL 路径映射与沙盒工作区路径原语 (src.core.bio_runtime.wsl_paths)

整合 src.core.wsl_runtime 与项目中无空格软链接映射逻辑，
严禁依赖上层 ToolConfig 或 assembly/workbench 模块。
"""
from __future__ import annotations

import logging
import re
import uuid
from pathlib import Path
from typing import Optional, Union

from ..wsl_runtime import (
    reset_wsl_distro_cache,
    to_wsl_path as _core_to_wsl_path,
    wsl_get_best_distro,
    wsl_is_available,
)

logger = logging.getLogger("core.bio_runtime.wsl_paths")

WSL_PROJECT_LINK_PATH = "/ncbi_blast_link"
WSL_SCRATCH_BASE = "/tmp/ncbi_bio_station"
DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def to_wsl_path(
    path: Union[str, Path],
    *,
    prefer_project_link: bool = False,
    project_root: Optional[Path] = None,
) -> str:
    """
    将 Windows 路径转换为 WSL POSIX 路径。

    当 ``prefer_project_link=True`` 且目标位于 ``project_root`` 目录下时，
    优先映射为 ``/ncbi_blast_link/<relative_posix>`` 以规避外部生信工具对空格路径的截断；
    否则委托 ``src.core.wsl_runtime.to_wsl_path`` 执行标准盘符映射。
    """
    raw_str = str(path)
    if prefer_project_link:
        root_path = Path(project_root if project_root is not None else DEFAULT_PROJECT_ROOT).resolve()
        try:
            abs_path = Path(raw_str).resolve()
            if abs_path.is_relative_to(root_path):
                rel = abs_path.relative_to(root_path)
                rel_posix = rel.as_posix()
                if not rel_posix or rel_posix == ".":
                    return WSL_PROJECT_LINK_PATH
                return f"{WSL_PROJECT_LINK_PATH}/{rel_posix}"
        except (OSError, ValueError) as exc:
            logger.debug("计算 WSL 项目软链接相对路径失败 (%s): %s", raw_str, exc)

    return _core_to_wsl_path(raw_str)


def build_wsl_scratch_dir(prefix: str, task_hint: str = "") -> str:
    """生成隔离的 WSL /tmp 沙盒工作目录路径（自动清洗非法字符并附加唯一后缀）。"""
    safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", str(prefix or "job")).strip("_")[:24] or "job"
    safe_hint = re.sub(r"[^A-Za-z0-9_-]+", "_", str(task_hint or "")).strip("_")[:32]
    uid = uuid.uuid4().hex[:8]
    parts = [safe_prefix]
    if safe_hint:
        parts.append(safe_hint)
    parts.append(uid)
    return f"{WSL_SCRATCH_BASE}/{'_'.join(parts)}"


__all__ = [
    "DEFAULT_PROJECT_ROOT",
    "WSL_PROJECT_LINK_PATH",
    "WSL_SCRATCH_BASE",
    "build_wsl_scratch_dir",
    "reset_wsl_distro_cache",
    "to_wsl_path",
    "wsl_get_best_distro",
    "wsl_is_available",
]
