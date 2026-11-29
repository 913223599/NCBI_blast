# -*- coding: utf-8 -*-
"""为当前 Python 解释器编译 vendor/ete4 的 Cython 扩展。

vendor/ete4 的核心模块（core.tree / core.operations / parser.newick）只有 Cython
扩展、没有 Python 回退实现，且扩展按 CPython ABI 编译（仓库内置的是 cp313）。
切换 Python 版本后必须重新编译，否则 ``import ete4`` 会报 ModuleNotFoundError。

用法:
    python scripts/build_ete4_ext.py

依赖: setuptools + MSVC C++ 工具链（安装 Visual Studio Build Tools 即可）。
产物直接写回 vendor/ete4/ete4/{core,parser}/，与已有版本的扩展共存。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VENDOR_ETE4 = PROJECT_ROOT / "vendor" / "ete4"

MODULES = (
    "ete4/core/tree",
    "ete4/core/operations",
    "ete4/parser/newick",
)

SETUP_TEMPLATE = """\
import sys

from setuptools import Extension, setup

if sys.platform == "win32":
    EXTRA_ARGS = ["/openmp", "/EHsc"]
else:
    EXTRA_ARGS = ["-fopenmp"]

FLAGS = dict(
    language="c++",
    define_macros=[("PY_SSIZE_T_CLEAN", None)],
    extra_compile_args=EXTRA_ARGS,
)

setup(
    name="ete4-ext-build",
    ext_modules=[
{exts}
    ],
)
"""


def _write_setup(workdir: Path) -> None:
    exts = ",\n".join(
        f'        Extension("{module}", ["{module}.c"], **FLAGS)' for module in MODULES
    )
    (workdir / "setup.py").write_text(SETUP_TEMPLATE.format(exts=exts), encoding="utf-8")


def _prepare_sources(workdir: Path) -> None:
    for module in MODULES:
        src = VENDOR_ETE4 / f"{module}.c"
        if not src.is_file():
            raise FileNotFoundError(f"缺少 C 源文件: {src}")
        dst = workdir / f"{module}.c"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def main() -> int:
    if not (VENDOR_ETE4 / "ete4" / "__init__.py").is_file():
        print(f"[ERROR] 未找到 vendor/ete4: {VENDOR_ETE4}")
        return 1

    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    with tempfile.TemporaryDirectory(prefix="ete4_build_") as tmp:
        workdir = Path(tmp)
        _prepare_sources(workdir)
        _write_setup(workdir)

        print(f"[INFO] 正在为 Python {version} 编译 ete4 扩展...")
        proc = subprocess.run(
            [sys.executable, "setup.py", "build_ext", "--inplace"],
            cwd=workdir,
            text=True,
            encoding="utf-8",
        )
        if proc.returncode != 0:
            print("[ERROR] 编译失败：请确认已安装 MSVC C++ 工具链 (Visual Studio Build Tools)。")
            return proc.returncode

        built = sorted(workdir.glob("ete4/**/*.pyd"))
        if not built:
            print("[ERROR] 编译完成但未找到 .pyd 产物")
            return 1

        for pyd in built:
            target = VENDOR_ETE4 / pyd.relative_to(workdir)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pyd, target)
            print(f"[OK] {target.relative_to(PROJECT_ROOT)}")

    print("[DONE] ete4 扩展已就位，可直接 import ete4。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
