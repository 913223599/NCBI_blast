# -*- coding: utf-8 -*-
"""vendor/ete4 运行时辅助。

vendor/ete4 中的核心模块（tree/operations/newick）只有 Cython 扩展，没有纯 Python
回退实现；扩展按 CPython ABI（如 cp313）编译，跨版本不可导入。这里统一做两件事：

1. 检测当前解释器能否加载这些扩展；
2. 只在可用时把 vendor/ete4 注入 sys.path，避免把可用的 ete4 覆盖成不可用的副本。
"""
from __future__ import annotations

import importlib.machinery
import logging
import sys
from pathlib import Path
from typing import List

logger = logging.getLogger(__name__)

# vendor/ete4 中必须依赖 Cython 扩展、没有 .py 回退的模块（相对 vendor 根目录）
COMPILED_MODULES = (
    "ete4/core/tree",
    "ete4/core/operations",
    "ete4/parser/newick",
)


def vendor_ete4_dir(project_root: Path) -> Path:
    """返回 vendor/ete4 的绝对路径。"""
    return (Path(project_root) / "vendor" / "ete4").resolve()


def _module_available(vendor_dir: Path, rel_module: str) -> bool:
    """判断 vendor 内某个扩展模块是否存在可被当前解释器加载的文件。"""
    base = vendor_dir / rel_module
    if base.with_suffix(".py").is_file():
        return True
    parent = base.parent
    name = base.name
    for suffix in importlib.machinery.EXTENSION_SUFFIXES:
        if (parent / f"{name}{suffix}").is_file():
            return True
    return False


def missing_compiled_modules(vendor_dir: Path) -> List[str]:
    """返回当前解释器无法加载的 Cython 扩展模块路径（相对 vendor 根目录）。"""
    return [m for m in COMPILED_MODULES if not _module_available(vendor_dir, m)]


def build_hint(vendor_dir: Path) -> str:
    """生成可操作的自愈提示（适用于日志与异常信息）。"""
    tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
    return (
        f"vendor/ete4 缺少当前解释器 ({tag}) 可加载的预编译扩展，分类学/进化树功能不可用；"
        "请运行 `python scripts/build_ete4_ext.py` 使用本地 MSVC 工具链编译，"
        "或改用与扩展 ABI 匹配的 Python 解释器（vendor 内置 cp313）。"
    )


def ensure_vendor_on_path(project_root: Path) -> bool:
    """确保 ete4 可导入，必要时注入 vendor/ete4。

    - 若当前环境已能导入 ete4（例如 site-packages 已安装），不注入 vendor，避免覆盖；
    - 否则仅在扩展与当前解释器 ABI 匹配时注入 vendor/ete4；
    - 返回最终 ete4 是否可导入。
    """
    vendor_dir = vendor_ete4_dir(project_root)
    if not (vendor_dir / "ete4" / "__init__.py").is_file():
        return False

    try:
        import ete4  # noqa: F401
    except Exception as exc:
        logger.debug("ete4 初次导入失败: %s", exc)
    else:
        return True

    if missing_compiled_modules(vendor_dir):
        return False

    if str(vendor_dir) not in sys.path:
        sys.path.insert(0, str(vendor_dir))

    try:
        import ete4  # noqa: F401

        return True
    except Exception:
        return False
