# -*- coding: utf-8 -*-
"""前端构建状态与重建服务：供「系统设置」在客户端触发 `npm run build`。

设计约束：
- 只在仓库运行环境可用；安装包运行（无 `src/web-next` 源码）时返回可读的不可用原因；
- 触发接口仅限本机回环地址，避免局域网客户端远程触发构建；
- 同一时刻只允许一个构建任务，避免并发写 dist。
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
WEB_DIR = PROJECT_ROOT / "src" / "web-next"
_ASSET_RE = re.compile(r"assets/index-[A-Za-z0-9_-]+\.js")
_BUILD_LOCK = threading.Lock()
_LAST_BUILD: Dict[str, Any] = {}
MAX_LOG_LINES = 120


def _find_npm() -> Optional[str]:
    for name in ("npm.cmd", "npm"):
        path = shutil.which(name)
        if path:
            return path
    return None


def _resolve_dist_dir() -> Optional[Path]:
    from ..lan_share import resolve_dist_dir

    return resolve_dist_dir(PROJECT_ROOT)


def get_frontend_build_status() -> Dict[str, Any]:
    """返回当前局域网实际使用的前端构建信息与是否可以在本机重建。"""
    npm = _find_npm()
    dist_dir = _resolve_dist_dir()
    asset_hash = ""
    index_mtime: Optional[str] = None
    if dist_dir is not None:
        index_path = dist_dir / "index.html"
        if index_path.is_file():
            try:
                html = index_path.read_text(encoding="utf-8", errors="replace")
                match = _ASSET_RE.search(html)
                asset_hash = match.group(0) if match else ""
                index_mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(index_path.stat().st_mtime))
            except OSError:
                logger.warning("读取前端 index.html 失败: %s", index_path)
    build_available = bool(npm and (WEB_DIR / "package.json").is_file())
    return {
        "success": True,
        "build_available": build_available,
        "npm_path": npm,
        "web_dir": str(WEB_DIR),
        "dist_dir": str(dist_dir) if dist_dir else None,
        "index_mtime": index_mtime,
        "asset_hash": asset_hash,
        "building": _BUILD_LOCK.locked(),
        "last_build": dict(_LAST_BUILD) if _LAST_BUILD else None,
    }


def rebuild_frontend(timeout_seconds: int = 900) -> Dict[str, Any]:
    """执行 `npm run build`，返回构建结果与日志尾部。"""
    npm = _find_npm()
    if not npm:
        return {
            "success": False,
            "error": "未找到 npm（Node.js 未安装或不在 PATH），无法在本机重建前端。",
        }
    if not (WEB_DIR / "package.json").is_file():
        return {
            "success": False,
            "error": "当前运行目录不包含前端源码（可能是安装包运行），请在开发仓库构建后重新打包安装。",
        }
    if not _BUILD_LOCK.acquire(blocking=False):
        return {"success": False, "error": "已有构建任务在进行，请稍候再试。"}

    started = time.time()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [npm, "run", "build"],
            cwd=str(WEB_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            timeout=max(60, int(timeout_seconds)),
            creationflags=creationflags,
        )
        raw_output = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
        log_lines = raw_output.splitlines()[-MAX_LOG_LINES:]
        status = get_frontend_build_status()
        result: Dict[str, Any] = {
            "success": proc.returncode == 0,
            "returncode": proc.returncode,
            "duration_seconds": round(time.time() - started, 1),
            "log": "\n".join(log_lines),
            "asset_hash": status.get("asset_hash"),
            "index_mtime": status.get("index_mtime"),
            "dist_dir": status.get("dist_dir"),
        }
        if proc.returncode == 0:
            result["message"] = "前端构建完成，局域网访问刷新页面即可看到最新界面。"
        else:
            result["error"] = f"构建失败（退出码 {proc.returncode}），请查看构建日志。"
        _LAST_BUILD.clear()
        _LAST_BUILD.update(
            {
                key: result.get(key)
                for key in ("success", "duration_seconds", "asset_hash", "index_mtime", "message", "error")
            }
        )
        if proc.returncode == 0:
            logger.info("前端构建完成，耗时 %.1fs，入口 %s", result["duration_seconds"], result["asset_hash"])
        else:
            logger.warning("前端构建失败，退出码 %s", proc.returncode)
        return result
    except subprocess.TimeoutExpired:
        message = f"构建超时（>{timeout_seconds}s），请检查终端是否有残留进程。"
        _LAST_BUILD.clear()
        _LAST_BUILD.update({"success": False, "error": message})
        logger.warning(message)
        return {"success": False, "error": message}
    except OSError as exc:
        logger.exception("启动前端构建失败")
        return {"success": False, "error": f"启动构建失败: {exc}"}
    finally:
        _BUILD_LOCK.release()
