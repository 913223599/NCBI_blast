# -*- coding: utf-8 -*-
"""
构建内置 NGCS C++20 短读长核心引擎脚本。

说明：
- 仅从仓库受跟踪源码 src/assembly/ngcs/native/ 编译输出至被 .gitignore 忽略的 tools/runtime/ngcs/；
- Linux/macOS 直接调用系统 g++/clang++；
- Windows 优先探测 WSL g++（编译 Linux ELF 供 runtime.py 透明调用），亦支持 --native-win 使用原生 MinGW/Clang 编译 .exe。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.compat import win_no_window_flags
from src.core.wsl_runtime import to_wsl_path, wsl_get_best_distro, wsl_is_available

NATIVE_SRC_DIR = PROJECT_ROOT / "src" / "assembly" / "ngcs" / "native"
OUT_DIR = PROJECT_ROOT / "tools" / "runtime" / "ngcs"
SRC_MAIN = NATIVE_SRC_DIR / "ngcs_unitig_engine.cpp"
SRC_TEST = NATIVE_SRC_DIR / "test_unitig_engine.cpp"
HEADERS = (
    NATIVE_SRC_DIR / "compact_kmer_v2.hpp",
    NATIVE_SRC_DIR / "compact_dbg_v2.hpp",
)


def _is_up_to_date(binary: Path, sources: Tuple[Path, ...]) -> bool:
    if not binary.is_file() or binary.stat().st_size == 0:
        return False
    bin_mtime = binary.stat().st_mtime
    return all(src.is_file() and src.stat().st_mtime <= bin_mtime for src in sources)


def _detect_compiler(*, native_win: bool) -> Tuple[List[str], bool]:
    """返回 (编译器调用前缀, 是否通过 WSL 执行)。"""
    if os.name != "nt" or native_win:
        for cxx in ("g++", "clang++"):
            found = shutil.which(cxx)
            if found:
                return [found], False
        raise RuntimeError("未检测到可用的原生 C++20 编译器 (g++ / clang++)")

    if not wsl_is_available():
        for cxx in ("g++", "clang++"):
            found = shutil.which(cxx)
            if found:
                return [found], False
        raise RuntimeError("Windows 环境未检测到 WSL 或原生 g++/clang++，无法编译 NGCS C++20 核心")

    distro = wsl_get_best_distro()
    prefix = ["wsl", "-d", distro]
    chk = subprocess.run(
        [*prefix, "which", "g++"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=10,
        creationflags=win_no_window_flags(),
    )
    if chk.returncode != 0 or not chk.stdout.strip():
        raise RuntimeError("WSL 发行版中未检测到 g++，请先安装 build-essential 与 zlib1g-dev")
    return [*prefix, chk.stdout.strip().splitlines()[0].strip()], True


def _fmt_path(p: Path, *, use_wsl: bool) -> str:
    return to_wsl_path(str(p)) if use_wsl else str(p.resolve())


def _compile_target(
    cxx_prefix: List[str],
    *,
    use_wsl: bool,
    src_file: Path,
    out_file: Path,
    opt_flag: str,
) -> None:
    out_file.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        *cxx_prefix,
        "-std=c++20",
        opt_flag,
        "-march=native",
        "-Wall",
        "-Wextra",
        "-fopenmp",
        _fmt_path(src_file, use_wsl=use_wsl),
        "-lz",
        "-o",
        _fmt_path(out_file, use_wsl=use_wsl),
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=win_no_window_flags(),
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"编译 {src_file.name} 失败 (rc={res.returncode}):\n{detail}")


def _run_cpp_tests(test_bin: Path, *, use_wsl: bool) -> None:
    if use_wsl:
        cmd = ["wsl", "-d", wsl_get_best_distro(), _fmt_path(test_bin, use_wsl=True)]
    else:
        cmd = [str(test_bin.resolve())]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=win_no_window_flags(),
    )
    if res.stdout:
        print(res.stdout, end="")
    if res.stderr:
        print(res.stderr, end="", file=sys.stderr)
    if res.returncode != 0:
        raise RuntimeError(f"C++ 单元测试未通过 (rc={res.returncode})")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build builtin NGCS C++20 short-read core.")
    parser.add_argument("--check", action="store_true", help="仅检查编译产物是否存在且不旧于源码")
    parser.add_argument("--test", action="store_true", help="同步编译并运行 test_unitig_engine.cpp")
    parser.add_argument("--force", action="store_true", help="强制重新编译")
    parser.add_argument("--native-win", action="store_true", help="在 Windows 下使用原生 g++/clang++ 编译 .exe")
    args = parser.parse_args(argv)

    suffix = ".exe" if (os.name == "nt" and args.native_win) else ""
    main_bin = OUT_DIR / f"ngcs_cxx_engine{suffix}"
    test_bin = OUT_DIR / f"test_unitig_engine{suffix}"

    if args.check:
        ok = _is_up_to_date(main_bin, (SRC_MAIN, *HEADERS))
        if ok:
            print(f"[OK] NGCS C++20 核心已就绪: {main_bin}")
            return 0
        print(f"[MISSING_OR_STALE] 需要运行 build_ngcs_native.py 构建: {main_bin}", file=sys.stderr)
        return 1

    cxx_prefix, use_wsl = _detect_compiler(native_win=args.native_win)
    if args.force or not _is_up_to_date(main_bin, (SRC_MAIN, *HEADERS)):
        print(f"[BUILD] 正在编译 {SRC_MAIN.name} -> {main_bin} (WSL={use_wsl})")
        _compile_target(cxx_prefix, use_wsl=use_wsl, src_file=SRC_MAIN, out_file=main_bin, opt_flag="-O3")
        print(f"[BUILD OK] {main_bin} ({main_bin.stat().st_size} bytes)")
    else:
        print(f"[SKIP] 主引擎产物已是最新: {main_bin}")

    if args.test:
        if args.force or not _is_up_to_date(test_bin, (SRC_TEST, *HEADERS)):
            print(f"[BUILD] 正在编译 {SRC_TEST.name} -> {test_bin} (WSL={use_wsl})")
            _compile_target(cxx_prefix, use_wsl=use_wsl, src_file=SRC_TEST, out_file=test_bin, opt_flag="-O2")
        print("[TEST] 运行 C++20 单元测试...")
        _run_cpp_tests(test_bin, use_wsl=use_wsl)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
