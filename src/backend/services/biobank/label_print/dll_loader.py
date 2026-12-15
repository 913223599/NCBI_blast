# -*- coding: utf-8 -*-
"""
DataMatrix 动态链接库与 Python 3.13 运行时兼容性加载器。

职责：
1. 为 Python 3.12+ 缺失的标准库 `distutils.version.LooseVersion` 提供轻量垫片，修复 `pylibdmtx.wrapper` 导入异常；
2. 探测 `pylibdmtx` 自带 DLL 与本地可选 `tools/runtime/label_print` 目录，按需注册 Windows DLL 搜索路径；
3. 提供安全的延迟导入入口 `get_datamatrix_encoder()`，无库或缺运行库时清晰降级而不崩溃。
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import re
import sys
import types
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .config import LABEL_PRINT_RUNTIME_DIR

logger = logging.getLogger(__name__)

_dll_directory_cookies: list[Any] = []
_cached_dmtx_encoder: Optional[Callable[[bytes], Any]] = None
_cached_dmtx_error: Optional[str] = None
_probe_completed = False


class _CompatLooseVersion:
    """仅满足 `pylibdmtx.wrapper` 版本号解析诉求的轻量兼容类。"""

    def __init__(self, vstring: str = "") -> None:
        self.vstring = str(vstring)
        self.version = [
            int(tok) if tok.isdigit() else tok
            for tok in re.split(r"[._-]", self.vstring)
            if tok != ""
        ]

    def __repr__(self) -> str:
        return f"LooseVersion ('{self.vstring}')"

    def _other_key(self, other: Any) -> list[Any]:
        if isinstance(other, _CompatLooseVersion):
            return [str(x).zfill(8) if isinstance(x, int) else str(x) for x in other.version]
        other_compat = _CompatLooseVersion(str(other))
        return [str(x).zfill(8) if isinstance(x, int) else str(x) for x in other_compat.version]

    def _self_key(self) -> list[str]:
        return [str(x).zfill(8) if isinstance(x, int) else str(x) for x in self.version]

    def __lt__(self, other: Any) -> bool:
        return self._self_key() < self._other_key(other)

    def __le__(self, other: Any) -> bool:
        return self._self_key() <= self._other_key(other)

    def __eq__(self, other: Any) -> bool:
        return self._self_key() == self._other_key(other)

    def __gt__(self, other: Any) -> bool:
        return self._self_key() > self._other_key(other)

    def __ge__(self, other: Any) -> bool:
        return self._self_key() >= self._other_key(other)


def ensure_distutils_compat() -> bool:
    """确保 Python 3.12+ 环境下可导入 `distutils.version.LooseVersion`。"""
    if "distutils.version" in sys.modules:
        return False
    try:
        if importlib.util.find_spec("distutils.version") is not None:
            importlib.import_module("distutils.version")
            return False
    except (ImportError, ModuleNotFoundError, ValueError) as exc:
        logger.debug("未检测到原生 distutils.version，将启用轻量兼容垫片: %s", exc)

    distutils_mod = sys.modules.get("distutils")
    if distutils_mod is None:
        distutils_mod = types.ModuleType("distutils")
        sys.modules["distutils"] = distutils_mod
    version_mod = sys.modules.get("distutils.version")
    if version_mod is None:
        version_mod = types.ModuleType("distutils.version")
        sys.modules["distutils.version"] = version_mod
    setattr(version_mod, "LooseVersion", _CompatLooseVersion)
    setattr(distutils_mod, "version", version_mod)
    return True


def _register_dll_dir(candidate_dir: Path) -> bool:
    if not candidate_dir.is_dir():
        return False
    dir_str = str(candidate_dir.resolve())
    add_dll_dir = getattr(os, "add_dll_directory", None)
    if callable(add_dll_dir):
        try:
            cookie = add_dll_dir(dir_str)
            _dll_directory_cookies.append(cookie)
        except OSError as exc:
            logger.debug("注册 DLL 搜索路径失败 (%s): %s", dir_str, exc)
    current_path = os.environ.get("PATH", "")
    if dir_str not in current_path:
        os.environ["PATH"] = dir_str + os.pathsep + current_path
    return True


def ensure_runtime_dlls() -> Dict[str, Any]:
    """在 Windows 平台预加载 DataMatrix 所需运行库搜索路径。"""
    status: Dict[str, Any] = {
        "platform": sys.platform,
        "is_win32": sys.platform == "win32",
        "runtime_dir": str(LABEL_PRINT_RUNTIME_DIR),
        "runtime_dir_exists": LABEL_PRINT_RUNTIME_DIR.is_dir(),
        "registered_dirs": [],
    }
    if sys.platform != "win32":
        status["detail"] = "非 Windows 平台，跳过 DLL 目录注入"
        return status

    candidate_dirs = [LABEL_PRINT_RUNTIME_DIR]
    try:
        import importlib.util

        spec = importlib.util.find_spec("pylibdmtx")
        if spec and spec.origin:
            candidate_dirs.append(Path(spec.origin).resolve().parent)
    except Exception as exc:
        logger.debug("探测 pylibdmtx 安装路径失败: %s", exc)

    registered: list[str] = []
    for c_dir in candidate_dirs:
        if _register_dll_dir(c_dir):
            registered.append(str(c_dir))
    status["registered_dirs"] = registered
    status["detail"] = (
        f"已注册 {len(registered)} 个 DLL 目录"
        if registered
        else "未检测到外部 runtime DLL 目录，将回退系统 PATH"
    )
    return status


def get_datamatrix_encoder(
    force_reload: bool = False,
) -> tuple[Optional[Callable[[bytes], Any]], Optional[str]]:
    """延迟加载 pylibdmtx 编码器并缓存可用状态。"""
    global _cached_dmtx_encoder, _cached_dmtx_error, _probe_completed
    if _probe_completed and not force_reload:
        return _cached_dmtx_encoder, _cached_dmtx_error

    ensure_distutils_compat()
    ensure_runtime_dlls()
    try:
        from pylibdmtx.pylibdmtx import encode as _dmtx_encode  # type: ignore[import-untyped]

        _cached_dmtx_encoder = _dmtx_encode
        _cached_dmtx_error = None
    except Exception as exc:
        _cached_dmtx_encoder = None
        _cached_dmtx_error = str(exc)
        logger.warning("DataMatrix (pylibdmtx) 引擎暂不可用，已降级处理: %s", exc)
    _probe_completed = True
    return _cached_dmtx_encoder, _cached_dmtx_error
