# -*- coding: utf-8 -*-
"""本机桌面交互安全辅助服务（回环校验与本地资源管理器目录定位）。"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException

logger = logging.getLogger("api_server")

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def is_loopback_host(host: Optional[str]) -> bool:
    clean = str(host or "").strip().lower()
    return clean in _LOOPBACK_HOSTS


def ensure_loopback_request(request: Any, *, action_label: str = "打开宿主机本地目录") -> None:
    """限制宿主机本地桌面动作仅允许本机回环客户端触发，阻止 LAN 远端弹窗。"""
    client = getattr(request, "client", None)
    host = getattr(client, "host", "") if client is not None else ""
    if not is_loopback_host(host):
        logger.warning("拦截非本机客户端请求%s: host=%s", action_label, host or "<unknown>")
        raise HTTPException(status_code=403, detail=f"仅允许在本机桌面端{action_label}")


def open_local_folder_safe(target_dir: Path, *, select_file: Optional[Path] = None) -> Path:
    """跨平台打开本机目录（Windows 优先 os.startfile，避免无谓拉起子进程）。"""
    resolved_dir = Path(target_dir).resolve()
    if not resolved_dir.exists():
        raise FileNotFoundError(f"目标目录不存在: {resolved_dir}")

    if sys.platform == "win32":
        if select_file is not None and Path(select_file).exists():
            subprocess.Popen(["explorer.exe", f"/select,{Path(select_file).resolve()}"])
        else:
            os.startfile(str(resolved_dir))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(resolved_dir)])
    else:
        subprocess.Popen(["xdg-open", str(resolved_dir)])
    return resolved_dir
