# -*- coding: utf-8 -*-
"""
构建内置 NGCS C++20 短读长核心引擎脚本（支持多核并行 + .d 依赖追踪增量编译）。

说明：
- 仅从仓库受跟踪源码 src/assembly/ngcs/native/ 编译输出至被 .gitignore 忽略的 tools/runtime/ngcs/；
- Linux/macOS 直接调用系统 g++/clang++；
- Windows 优先探测 WSL g++（编译 Linux ELF 供 runtime.py 透明调用），亦支持 --native-win 使用原生 MinGW/Clang 编译 .exe。
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.compat import win_no_window_flags
from src.core.wsl_runtime import to_wsl_path, wsl_get_best_distro, wsl_is_available
from src.utils.bio_tools_healer import (
    _collect_ngcs_native_sources,
    compute_ngcs_sources_fingerprint,
    ngcs_build_meta_path,
    read_ngcs_build_meta,
)

NATIVE_SRC_DIR = PROJECT_ROOT / "src" / "assembly" / "ngcs" / "native"
NATIVE_TESTS_DIR = NATIVE_SRC_DIR / "tests"
OUT_DIR = PROJECT_ROOT / "tools" / "runtime" / "ngcs"

SRC_MAIN = NATIVE_SRC_DIR / "ngcs_unitig_engine.cpp"
SRC_TEST = NATIVE_SRC_DIR / "test_unitig_engine.cpp"

CORE_SOURCES: Tuple[Path, ...] = (
    NATIVE_SRC_DIR / "bidirected_graph_v2.cpp",
    NATIVE_SRC_DIR / "deadend_local_assembler.cpp",
    NATIVE_SRC_DIR / "haplotype_bubble_phaser.cpp",
    NATIVE_SRC_DIR / "exspander_resolver.cpp",
    NATIVE_SRC_DIR / "circularizer_scaffolder.cpp",
)

TEST_SOURCES: Tuple[Path, ...] = (
    SRC_TEST,
    NATIVE_TESTS_DIR / "test_core_dbg.cpp",
    NATIVE_TESTS_DIR / "test_phasing_exspander.cpp",
    NATIVE_TESTS_DIR / "test_wave8_to_11.cpp",
    NATIVE_TESTS_DIR / "test_wave12.cpp",
    NATIVE_TESTS_DIR / "test_wave14.cpp",
    NATIVE_TESTS_DIR / "test_wave15.cpp",
    NATIVE_TESTS_DIR / "test_wave16.cpp",
    NATIVE_TESTS_DIR / "test_wave17.cpp",
    NATIVE_TESTS_DIR / "test_wave18.cpp",
    NATIVE_TESTS_DIR / "test_wave19.cpp",
    NATIVE_TESTS_DIR / "test_wave20.cpp",
)

HEADERS: Tuple[Path, ...] = (
    NATIVE_SRC_DIR / "compact_kmer_v2.hpp",
    NATIVE_SRC_DIR / "dbg_containers_io.hpp",
    NATIVE_SRC_DIR / "kmer_table_v2.hpp",
    NATIVE_SRC_DIR / "bidirected_graph_v2.hpp",
    NATIVE_SRC_DIR / "prior_projection_v2.hpp",
    NATIVE_SRC_DIR / "compact_dbg_v2.hpp",
    NATIVE_SRC_DIR / "read_ec_merger.hpp",
    NATIVE_SRC_DIR / "graph_guided_ec.hpp",
    NATIVE_SRC_DIR / "read_path_index.hpp",
    NATIVE_SRC_DIR / "deadend_local_assembler.hpp",
    NATIVE_SRC_DIR / "haplotype_bubble_phaser.hpp",
    NATIVE_SRC_DIR / "exspander_resolver.hpp",
    NATIVE_SRC_DIR / "circularizer_scaffolder.hpp",
    NATIVE_SRC_DIR / "path_expander_phasing.hpp",
    NATIVE_SRC_DIR / "contig_polisher.hpp",
    NATIVE_SRC_DIR / "polypolish_engine.hpp",
    NATIVE_TESTS_DIR / "test_common.hpp",
)

_WSL_MNT_RE = re.compile(r"^/mnt/([a-zA-Z])/(.*)$")


def _is_up_to_date(binary: Path, sources: Tuple[Path, ...]) -> bool:
    if not binary.is_file() or binary.stat().st_size == 0:
        return False
    bin_mtime = binary.stat().st_mtime
    return all(src.is_file() and src.stat().st_mtime <= bin_mtime for src in sources)


def _dep_path_to_local(dep_str: str, *, use_wsl: bool) -> Optional[Path]:
    """将编译器 .d 依赖文件记录的路径映射回本机可 stat 路径。"""
    if use_wsl and os.name == "nt":
        m = _WSL_MNT_RE.match(dep_str)
        if m:
            return Path(f"{m.group(1).upper()}:/{m.group(2)}")
        # WSL 系统头文件 (/usr/include/...) 忽略，不阻塞本机 mtime 比较
        if dep_str.startswith("/"):
            return None
    return Path(dep_str)


def _parse_dep_file(dep_file: Path, *, use_wsl: bool) -> Optional[List[Path]]:
    """解析 g++ -MMD 输出的 Makefile 依赖文件；若缺失或损坏则返回 None。"""
    if not dep_file.is_file():
        return None
    try:
        raw = dep_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    raw = raw.replace("\\\n", " ").replace("\\\r\n", " ")
    colon_idx = raw.find(":")
    if colon_idx < 0:
        return None
    body = raw[colon_idx + 1 :]
    tokens: List[str] = []
    cur: List[str] = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n and body[i + 1] in (" ", "\t", "#"):
            cur.append(body[i + 1])
            i += 2
            continue
        if ch.isspace():
            if cur:
                tokens.append("".join(cur))
                cur.clear()
            i += 1
            continue
        cur.append(ch)
        i += 1
    if cur:
        tokens.append("".join(cur))
    out: List[Path] = []
    for tok in tokens:
        p = _dep_path_to_local(tok, use_wsl=use_wsl)
        if p is not None:
            out.append(p)
    return out


def _obj_is_fresh(src: Path, obj: Path, dep_file: Path, *, use_wsl: bool) -> bool:
    if not obj.is_file() or obj.stat().st_size == 0 or not src.is_file():
        return False
    obj_mtime = obj.stat().st_mtime
    if src.stat().st_mtime > obj_mtime:
        return False
    deps = _parse_dep_file(dep_file, use_wsl=use_wsl)
    if deps is None:
        return False
    for dp in deps:
        if not dp.is_file() or dp.stat().st_mtime > obj_mtime:
            return False
    return True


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


def _build_compile_flags(
    *,
    opt_flag: str,
    native_arch: bool,
    native_win: bool,
    use_static: bool,
    arch_machine: Optional[str] = None,
) -> List[str]:
    """组装跨机兼容或本机特化的 C++20 编译与链接参数。"""
    flags = ["-std=c++20", opt_flag]
    if native_arch:
        flags.append("-march=native")
    else:
        machine = (arch_machine if arch_machine is not None else platform.machine() or "").lower()
        if not machine or machine in ("x86_64", "amd64", "x64"):
            flags.extend(["-march=x86-64-v2", "-mtune=generic"])
    flags.extend(["-Wall", "-Wextra", "-fopenmp"])
    if native_win and use_static:
        flags.extend(["-static", "-static-libgcc", "-static-libstdc++"])
    return flags


def _obj_paths_for(src: Path, obj_dir: Path) -> Tuple[Path, Path]:
    rel = src.resolve().relative_to(NATIVE_SRC_DIR.resolve())
    stem = "_".join(rel.with_suffix("").parts)
    return obj_dir / f"{stem}.o", obj_dir / f"{stem}.d"


def _filter_wsl_noise(text: str) -> str:
    """过滤 Windows WSL 在非交互 stderr 输出的 localhost 代理提示行，保留全部真实编译警告。"""
    if not text:
        return ""
    keep: List[str] = []
    for ln in text.splitlines():
        compact = re.sub(r"\s+", "", ln).lower()
        if "wsl:" in compact and "localhost" in compact:
            continue
        if "\ufffd" in ln and ("wsl" in compact or "localhost" in compact):
            continue
        keep.append(ln)
    return "\n".join(keep).strip()


def _compile_target(
    cxx_prefix: List[str],
    *,
    use_wsl: bool,
    src_file: Path,
    out_file: Path,
    opt_flag: str,
    native_arch: bool,
    native_win: bool,
    use_static: bool,
    timeout: int = 180,
) -> None:
    """单文件编译链接兼容入口（供迁移单测与简单调用方复用），含静态链接失败回退动态逻辑。"""
    out_file.parent.mkdir(parents=True, exist_ok=True)
    flags = _build_compile_flags(
        opt_flag=opt_flag,
        native_arch=native_arch,
        native_win=native_win,
        use_static=use_static,
    )
    cmd = [
        *cxx_prefix,
        *flags,
        "-I",
        _fmt_path(NATIVE_SRC_DIR, use_wsl=use_wsl),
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
        timeout=timeout,
        creationflags=win_no_window_flags(),
    )
    if res.returncode != 0 and native_win and use_static:
        print("[WARN] 静态链接失败，自动回退常规动态链接重试...", file=sys.stderr)
        _compile_target(
            cxx_prefix,
            use_wsl=use_wsl,
            src_file=src_file,
            out_file=out_file,
            opt_flag=opt_flag,
            native_arch=native_arch,
            native_win=native_win,
            use_static=False,
            timeout=timeout,
        )
        return
    if res.returncode != 0:
        detail = _filter_wsl_noise(res.stderr or "") or (res.stdout or "").strip()
        raise RuntimeError(f"编译 {out_file.name} 失败 (rc={res.returncode}):\n{detail}")
    cleaned_warn = _filter_wsl_noise(res.stderr or "")
    if cleaned_warn:
        print(cleaned_warn, file=sys.stderr)


def _compile_object(
    cxx_prefix: List[str],
    *,
    use_wsl: bool,
    src_file: Path,
    obj_file: Path,
    dep_file: Path,
    opt_flag: str,
    native_arch: bool,
    native_win: bool,
    timeout: int = 180,
) -> Tuple[Path, float]:
    t0 = time.perf_counter()
    obj_file.parent.mkdir(parents=True, exist_ok=True)
    flags = _build_compile_flags(
        opt_flag=opt_flag,
        native_arch=native_arch,
        native_win=native_win,
        use_static=False,
    )
    cmd = [
        *cxx_prefix,
        *flags,
        "-I",
        _fmt_path(NATIVE_SRC_DIR, use_wsl=use_wsl),
        "-MMD",
        "-MF",
        _fmt_path(dep_file, use_wsl=use_wsl),
        "-c",
        _fmt_path(src_file, use_wsl=use_wsl),
        "-o",
        _fmt_path(obj_file, use_wsl=use_wsl),
    ]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=win_no_window_flags(),
    )
    if res.returncode != 0:
        detail = _filter_wsl_noise(res.stderr or "") or (res.stdout or "").strip()
        raise RuntimeError(f"编译 {src_file.name} 失败 (rc={res.returncode}):\n{detail}")
    cleaned_warn = _filter_wsl_noise(res.stderr or "")
    if cleaned_warn:
        print(cleaned_warn, file=sys.stderr)
    return obj_file, time.perf_counter() - t0


def _link_executable(
    cxx_prefix: List[str],
    *,
    use_wsl: bool,
    obj_files: List[Path],
    out_file: Path,
    opt_flag: str,
    native_arch: bool,
    native_win: bool,
    use_static: bool,
    timeout: int = 120,
) -> None:
    out_file.parent.mkdir(parents=True, exist_ok=True)
    flags = _build_compile_flags(
        opt_flag=opt_flag,
        native_arch=native_arch,
        native_win=native_win,
        use_static=use_static,
    )
    cmd = [
        *cxx_prefix,
        *flags,
        *(_fmt_path(o, use_wsl=use_wsl) for o in obj_files),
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
        timeout=timeout,
        creationflags=win_no_window_flags(),
    )
    if res.returncode != 0 and native_win and use_static:
        print("[WARN] 静态链接失败，自动回退常规动态链接重试...", file=sys.stderr)
        _link_executable(
            cxx_prefix,
            use_wsl=use_wsl,
            obj_files=obj_files,
            out_file=out_file,
            opt_flag=opt_flag,
            native_arch=native_arch,
            native_win=native_win,
            use_static=False,
            timeout=timeout,
        )
        return
    if res.returncode != 0:
        detail = _filter_wsl_noise(res.stderr or "") or (res.stdout or "").strip()
        raise RuntimeError(f"链接 {out_file.name} 失败 (rc={res.returncode}):\n{detail}")
    cleaned_warn = _filter_wsl_noise(res.stderr or "")
    if cleaned_warn:
        print(cleaned_warn, file=sys.stderr)


def _build_executable(
    cxx_prefix: List[str],
    *,
    use_wsl: bool,
    sources: Tuple[Path, ...],
    obj_dir: Path,
    out_file: Path,
    opt_flag: str,
    native_arch: bool,
    native_win: bool,
    use_static: bool,
    force: bool,
    jobs: int,
) -> Tuple[int, float]:
    """并行增量编译并链接单个可执行文件，返回 (重编对象数, 总耗时秒)。"""
    t0 = time.perf_counter()
    obj_dir.mkdir(parents=True, exist_ok=True)
    obj_list: List[Path] = []
    stale_tasks: List[Tuple[Path, Path, Path]] = []
    for src in sources:
        obj, dep = _obj_paths_for(src, obj_dir)
        obj_list.append(obj)
        if force or not _obj_is_fresh(src, obj, dep, use_wsl=use_wsl):
            stale_tasks.append((src, obj, dep))

    if stale_tasks:
        workers = max(1, min(jobs, len(stale_tasks)))
        if workers == 1:
            for src, obj, dep in stale_tasks:
                print(f"  [CC {opt_flag}] {src.relative_to(NATIVE_SRC_DIR)}")
                _compile_object(
                    cxx_prefix,
                    use_wsl=use_wsl,
                    src_file=src,
                    obj_file=obj,
                    dep_file=dep,
                    opt_flag=opt_flag,
                    native_arch=native_arch,
                    native_win=native_win,
                )
        else:
            print(f"  [CC {opt_flag} x{workers}] 编译 {len(stale_tasks)}/{len(sources)} 个单元...")
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [
                    pool.submit(
                        _compile_object,
                        cxx_prefix,
                        use_wsl=use_wsl,
                        src_file=src,
                        obj_file=obj,
                        dep_file=dep,
                        opt_flag=opt_flag,
                        native_arch=native_arch,
                        native_win=native_win,
                    )
                    for src, obj, dep in stale_tasks
                ]
                for fut in futs:
                    fut.result()

    need_link = (
        bool(stale_tasks)
        or force
        or not out_file.is_file()
        or out_file.stat().st_size == 0
        or any(o.stat().st_mtime > out_file.stat().st_mtime for o in obj_list)
    )
    if need_link:
        print(f"  [LD] {out_file.name}")
        _link_executable(
            cxx_prefix,
            use_wsl=use_wsl,
            obj_files=obj_list,
            out_file=out_file,
            opt_flag=opt_flag,
            native_arch=native_arch,
            native_win=native_win,
            use_static=use_static,
        )
    return len(stale_tasks), time.perf_counter() - t0


def _run_cpp_tests(test_bin: Path, *, use_wsl: bool, timeout: int = 120) -> None:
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
        timeout=timeout,
        creationflags=win_no_window_flags(),
    )
    if res.stdout:
        print(res.stdout, end="")
    if res.stderr:
        print(res.stderr, end="", file=sys.stderr)
    if res.returncode != 0:
        raise RuntimeError(f"C++ 单元测试未通过 (rc={res.returncode})")


def _resolve_output_spec(
    *,
    is_windows: bool,
    native_win: bool,
    use_wsl: bool,
    no_static: bool,
) -> Tuple[bool, str, bool, str]:
    """根据实际编译后端决定产物后缀、静态链接与对象目录标签。

    返回 (effective_native_win, suffix, use_static, obj_tag)。
    Windows 无 WSL 自动回退原生 g++/clang++ 时也须产出 .exe 并优先静态链接。
    """
    effective_native_win = bool(is_windows and (native_win or not use_wsl))
    suffix = ".exe" if effective_native_win else ""
    use_static = bool(effective_native_win and not no_static)
    obj_tag = "win" if effective_native_win else "lin"
    return effective_native_win, suffix, use_static, obj_tag


def _write_build_meta(main_bin: Path, *, use_wsl: bool, arch_label: str) -> None:
    """将核心源码 SHA-256 指纹与构建平台写入 <binary>.meta.json 供运行期校验。"""
    sources = _collect_ngcs_native_sources(NATIVE_SRC_DIR)
    fp = compute_ngcs_sources_fingerprint(sources) if sources else ""
    meta: Dict[str, object] = {
        "binary": main_bin.name,
        "source_sha256": fp,
        "platform": "wsl-linux" if use_wsl else f"{sys.platform}-{platform.machine()}",
        "arch": arch_label,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    meta_path = ngcs_build_meta_path(main_bin)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = meta_path.with_suffix(meta_path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp_path, meta_path)


def _check_binary_fresh(main_bin: Path, sources: Tuple[Path, ...]) -> bool:
    if not main_bin.is_file() or main_bin.stat().st_size == 0:
        return False
    meta = read_ngcs_build_meta(main_bin)
    recorded_fp = str(meta.get("source_sha256") or "").strip() if meta is not None else ""
    if recorded_fp:
        core_sources = _collect_ngcs_native_sources(NATIVE_SRC_DIR)
        expected_fp = compute_ngcs_sources_fingerprint(core_sources) if core_sources else ""
        return bool(expected_fp and recorded_fp == expected_fp)
    return _is_up_to_date(main_bin, sources)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build builtin NGCS C++20 short-read core (parallel incremental).")
    parser.add_argument("--check", action="store_true", help="仅检查编译产物是否存在且不旧于源码")
    parser.add_argument("--test", action="store_true", help="同步并行增量编译并运行 C++20 单元测试")
    parser.add_argument("--force", action="store_true", help="强制重新编译全部单元")
    parser.add_argument("--native-win", action="store_true", help="在 Windows 下使用原生 g++/clang++ 编译 .exe")
    parser.add_argument("--native-arch", action="store_true", help="使用 -march=native 针对本机微架构特化（默认跨机兼容 x86-64-v2）")
    parser.add_argument("--no-static", action="store_true", help="在 Windows 原生模式下禁用静态链接单文件 .exe")
    parser.add_argument("-j", "--jobs", type=int, default=0, help="并行编译任务数（默认保留 2 核）")
    args = parser.parse_args(argv)

    is_win = os.name == "nt"
    arch_label = "native" if args.native_arch else "portable x86-64-v2"
    cpu_cnt = os.cpu_count() or 4
    jobs = args.jobs if args.jobs > 0 else max(1, min(8, cpu_cnt - 2))

    if args.check:
        check_names = (
            ("ngcs_cxx_engine.exe",)
            if (is_win and args.native_win)
            else (("ngcs_cxx_engine.exe", "ngcs_cxx_engine") if is_win else ("ngcs_cxx_engine",))
        )
        all_sources = (SRC_MAIN, *CORE_SOURCES, *HEADERS)
        for fname in check_names:
            cand = OUT_DIR / fname
            if _check_binary_fresh(cand, all_sources):
                print(f"[OK] NGCS C++20 核心已就绪: {cand}")
                return 0
        print(f"[MISSING_OR_STALE] 需要运行 build_ngcs_native.py 构建: {OUT_DIR / check_names[0]}", file=sys.stderr)
        return 1

    cxx_prefix, use_wsl = _detect_compiler(native_win=args.native_win)
    effective_native_win, suffix, use_static, obj_tag = _resolve_output_spec(
        is_windows=is_win,
        native_win=args.native_win,
        use_wsl=use_wsl,
        no_static=args.no_static,
    )
    main_bin = OUT_DIR / f"ngcs_cxx_engine{suffix}"
    test_bin = OUT_DIR / f"test_unitig_engine{suffix}"

    print(f"[BUILD] {main_bin.name} (WSL={use_wsl}, arch={arch_label}, jobs={jobs})")
    n_rebuilt, elapsed_main = _build_executable(
        cxx_prefix,
        use_wsl=use_wsl,
        sources=(SRC_MAIN, *CORE_SOURCES),
        obj_dir=OUT_DIR / f"obj_{obj_tag}_o3",
        out_file=main_bin,
        opt_flag="-O3",
        native_arch=args.native_arch,
        native_win=effective_native_win,
        use_static=use_static,
        force=args.force,
        jobs=jobs,
    )
    if n_rebuilt == 0 and not args.force:
        print(f"[SKIP] 主引擎产物已是最新: {main_bin} ({elapsed_main:.2f}s)")
    else:
        print(f"[BUILD OK] {main_bin} ({main_bin.stat().st_size} bytes, rebuilt={n_rebuilt}, {elapsed_main:.2f}s)")

    core_sources = _collect_ngcs_native_sources(NATIVE_SRC_DIR)
    expected_fp = compute_ngcs_sources_fingerprint(core_sources) if core_sources else ""
    existing_meta = read_ngcs_build_meta(main_bin)
    if existing_meta is None or str(existing_meta.get("source_sha256") or "") != expected_fp or n_rebuilt > 0 or args.force:
        _write_build_meta(main_bin, use_wsl=use_wsl, arch_label=arch_label)

    if args.test:
        print(f"[BUILD] {test_bin.name} (WSL={use_wsl}, arch={arch_label}, jobs={jobs})")
        n_test_rebuilt, elapsed_test = _build_executable(
            cxx_prefix,
            use_wsl=use_wsl,
            sources=(*TEST_SOURCES, *CORE_SOURCES),
            obj_dir=OUT_DIR / f"obj_{obj_tag}_o2",
            out_file=test_bin,
            opt_flag="-O2",
            native_arch=args.native_arch,
            native_win=effective_native_win,
            use_static=use_static,
            force=args.force,
            jobs=jobs,
        )
        print(f"[BUILD OK] {test_bin} (rebuilt={n_test_rebuilt}, {elapsed_test:.2f}s)")
        print("[TEST] 运行 C++20 单元测试...")
        _run_cpp_tests(test_bin, use_wsl=use_wsl)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
