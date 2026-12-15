# -*- coding: utf-8 -*-
"""
WSL 基础设施轻量原语 (src.core.wsl_runtime)

下沉至 core 层供 bio_services、assembly.wsl_manager 等模块共享，
避免 core 层反向依赖 assembly/workbench 引发循环导入。
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional, Tuple

from .compat import win_no_window_flags

logger = logging.getLogger("core.wsl_runtime")

_DISTRO_CACHE_TTL = 60.0
_cache_lock = threading.Lock()
_distro_cache: Optional[Tuple[float, str]] = None


def reset_wsl_distro_cache() -> None:
    """重置进程级 WSL 发行版探测缓存。"""
    global _distro_cache
    with _cache_lock:
        _distro_cache = None


def wsl_is_available() -> bool:
    """轻量同步检查系统是否支持并安装了 WSL（不主动拉起休眠 VM）。"""
    try:
        res = subprocess.run(
            ["wsl", "--list", "--quiet"],
            capture_output=True,
            timeout=5,
            creationflags=win_no_window_flags(),
        )
        return res.returncode == 0
    except Exception as exc:
        logger.debug("探测 WSL 可用性失败: %s", exc)
        return False


def wsl_get_best_distro(force_refresh: bool = False) -> str:
    """动态探测当前可用的 WSL 分发版，优先 Ubuntu，其次 Debian，支持短时缓存。"""
    global _distro_cache
    now = time.monotonic()
    if not force_refresh:
        with _cache_lock:
            if _distro_cache and (now - _distro_cache[0]) < _DISTRO_CACHE_TTL:
                return _distro_cache[1]

    selected = "Ubuntu"
    try:
        res = subprocess.run(
            ["wsl", "--list", "--quiet"],
            capture_output=True,
            timeout=3,
            creationflags=win_no_window_flags(),
        )
        if res.returncode == 0 and res.stdout:
            output = ""
            for enc in ("utf-16le", "utf-16", "utf-8"):
                try:
                    output = res.stdout.decode(enc)
                    if "ubuntu" in output.lower() or "debian" in output.lower() or len(output.strip()) > 0:
                        break
                except Exception as exc:
                    logger.debug("WSL 分发版输出按编码 %s 解码失败，尝试下一编码: %s", enc, exc)

            distros = [line.strip().replace("\x00", "") for line in output.split("\n")]
            distros = [d for d in distros if d]
            if distros:
                picked = next((d for d in distros if "ubuntu" in d.lower()), None)
                if picked is None:
                    picked = next((d for d in distros if "debian" in d.lower()), None)
                selected = picked or distros[0]
                with _cache_lock:
                    _distro_cache = (time.monotonic(), selected)
                return selected
    except Exception as exc:
        logger.debug("探测可用 WSL 分发版失败，回退默认 Ubuntu: %s", exc)
    return selected


def to_wsl_path(windows_path: str) -> str:
    """将 Windows 绝对/相对路径转换为 WSL `/mnt/<drive>/...` 路径（已为 POSIX 路径时直接返回）。"""
    raw = str(windows_path or "").strip()
    if raw.startswith("/"):
        return raw
    path = Path(raw).resolve()
    drive = path.drive.replace(":", "").lower()
    if not drive:
        return path.as_posix()
    relative = str(path.relative_to(path.anchor)).replace("\\", "/")
    return f"/mnt/{drive}/{relative}"
