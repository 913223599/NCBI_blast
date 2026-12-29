# -*- coding: utf-8 -*-
"""
SPAdes 独立 GCC C++ 运行时库自包含管理与 ELF 动态链接兼容性探针。

解决 Bioconda / 新版 GCC 编译的 SPAdes 二进制在旧版 Linux/WSL 宿主（如 Ubuntu 22.04，
系统 libstdc++ 仅支持至 GLIBCXX_3.4.30）下因缺少 GLIBCXX_3.4.31 而崩溃的问题：
1. 在安装与状态检查阶段使用 `ldd -r` 实测 `spades-core` 动态链接符号兼容性，杜绝
   `spades.py --version` 纯脚本探针漏检底层二进制不兼容；
2. 从 conda-forge 镜像拉取兼容低版本 glibc (>=2.17) 的 libstdcxx/libgcc/libgomp，
   经路径穿越与 ELF 魔数校验后以常规文件按 SONAME 落盘至 `releases/<ver>/lib/`，
   无符号链接依赖，兼容无管理员权限 Windows NTFS 与 WSL DrvFs，并自动被
   Bioconda 二进制内建的 `DT_RPATH=$ORIGIN/../lib` 接管。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import uuid

from src.core.compat import win_no_window_flags
from src.utils.archive_guard import safe_extract_zip

logger = logging.getLogger("Assembly.SpadesRuntimeLibs")

CONDA_FORGE_PACKAGE_API = "https://api.anaconda.org/package/conda-forge/{pkg}"
CONDA_FORGE_RELEASE_API = "https://api.anaconda.org/release/conda-forge/{pkg}/{version}"
CONDA_FORGE_MIRRORS: Tuple[str, ...] = (
    "https://mirrors.ustc.edu.cn/anaconda/cloud/conda-forge",
    "https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/conda-forge",
    "https://mirrors.bfsu.edu.cn/anaconda/cloud/conda-forge",
)
CONDA_FORGE_OFFICIAL_BASE = "https://conda.anaconda.org/conda-forge"

_ELF_MAGIC = b"\x7fELF"
_MAX_SHARED_LIB_BYTES = 128 * 1024 * 1024  # 128 MiB 单库安全上限

_MISSING_VER_RE = re.compile(
    r"version\s+[`'\"]?(GLIBCXX_[0-9.]+|GLIBC_[0-9.]+|CXXABI_[0-9.]+|GCC_[0-9.]+|GOMP_[0-9.]+)[`'\"]?\s+not found",
    re.IGNORECASE,
)
_MISSING_SO_RE = re.compile(r"([^\s/]+\.so(?:\.[0-9]+)*)\s*=>\s*not found", re.IGNORECASE)
_OPEN_SO_ERR_RE = re.compile(r"error while loading shared libraries:\s*([^\s:]+)", re.IGNORECASE)
_NO_VER_INFO_RE = re.compile(r"([^\s/:]+\.so(?:\.[0-9]+)*):\s*no version information available", re.IGNORECASE)
_GCC_LIB_TOKENS = ("libstdc++.so.6", "libgcc_s.so.1", "libgomp.so.1")


@dataclass(frozen=True)
class SharedLibSpec:
    """单个需要随 SPAdes 托管目录打包的 GCC 运行时共享库规格。"""

    package: str
    soname: str
    member_pattern: re.Pattern[str]
    fallback_basename: str


# 基于 GCC 14.4.0（实测最高仅需 GLIBC_2.17，提供至 GLIBCXX_3.4.33）的离线 API 不可达兜底项
GCC_RUNTIME_LIB_SPECS: Tuple[SharedLibSpec, ...] = (
    SharedLibSpec(
        package="libstdcxx",
        soname="libstdc++.so.6",
        member_pattern=re.compile(r"^lib/libstdc\+\+\.so\.6\.0\.\d+$"),
        fallback_basename="linux-64/libstdcxx-14.4.0-h934c35e_10.conda",
    ),
    SharedLibSpec(
        package="libgcc",
        soname="libgcc_s.so.1",
        member_pattern=re.compile(r"^lib/libgcc_s\.so\.1$"),
        fallback_basename="linux-64/libgcc-14.4.0-hecc6394_10.conda",
    ),
    SharedLibSpec(
        package="libgomp",
        soname="libgomp.so.1",
        member_pattern=re.compile(r"^lib/libgomp\.so\.1\.0\.\d+$"),
        fallback_basename="linux-64/libgomp-14.4.0-he0feb66_10.conda",
    ),
)


def is_gcc_runtime_compat_error(text: str) -> bool:
    """判断错误文本是否指向可由自包含 GCC C++ 运行时库修复的动态链接缺失问题。"""
    low = str(text or "").lower()
    if not low:
        return False
    return any(
        tok in low
        for tok in (
            "glibcxx_",
            "cxxabi_",
            "libstdc++.so.6",
            "libgcc_s.so.1",
            "libgomp.so.1",
        )
    )


def has_bundled_gcc_libs(package_root: Path) -> bool:
    """检查托管 SPAdes 目录是否已包含完整的独立 GCC 运行时三库（非空 ELF 常规文件）。"""
    lib_dir = package_root / "lib"
    if not lib_dir.is_dir():
        return False
    for spec in GCC_RUNTIME_LIB_SPECS:
        so_path = lib_dir / spec.soname
        if not so_path.is_file():
            return False
        try:
            with open(so_path, "rb") as fh:
                if fh.read(4) != _ELF_MAGIC:
                    return False
        except OSError:
            return False
    return True


def _validate_tar_member_safe(name: str) -> None:
    if not name or name.startswith(("/", "\\")) or os.path.isabs(name):
        raise ValueError(f"TAR 成员包含非法绝对路径: {name}")
    if ":" in name or "\x00" in name:
        raise ValueError(f"TAR 成员包含非法字符: {name}")
    parts = Path(name.replace("\\", "/")).parts
    if ".." in parts:
        raise ValueError(f"TAR 成员存在路径穿越风险，已拦截: {name}")


def extract_shared_lib_from_conda(
    conda_archive: Path,
    target_dest: Path,
    *,
    member_pattern: re.Pattern[str],
    decompress_zst_fn: Callable[[Path, Path], Any],
) -> Path:
    """
    从 `.conda` 归档中安全提取单个真实 ELF 共享库并原子写入 `target_dest`（普通文件，无符号链接）。
    """
    target_dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="spades_so_stage_", dir=str(target_dest.parent)) as tmp_dir:
        stage = Path(tmp_dir)
        zip_dir = stage / "zip"
        safe_extract_zip(conda_archive, zip_dir)
        pkg_zsts = sorted(zip_dir.glob("pkg-*.tar.zst"))
        if not pkg_zsts:
            raise ValueError(f".conda 包缺少 pkg-*.tar.zst 主体: {conda_archive.name}")

        raw_tar = stage / "payload.tar"
        decompress_zst_fn(pkg_zsts[0], raw_tar)

        matched_member: Optional[tarfile.TarInfo] = None
        with tarfile.open(raw_tar, "r:") as tf:
            for member in tf.getmembers():
                raw_name = member.name.replace("\\", "/")
                _validate_tar_member_safe(raw_name)
                norm_name = raw_name
                while norm_name.startswith("./"):
                    norm_name = norm_name[2:]
                if not member.isfile():
                    continue
                if member_pattern.search(norm_name):
                    if member.size <= 0 or member.size > _MAX_SHARED_LIB_BYTES:
                        raise ValueError(f"共享库成员体积异常 ({member.size} B): {norm_name}")
                    matched_member = member
                    break

            if matched_member is None:
                raise FileNotFoundError(
                    f"归档 {conda_archive.name} 中未找到匹配 {member_pattern.pattern} 的普通共享库文件"
                )

            stream = tf.extractfile(matched_member)
            if stream is None:
                raise IOError(f"无法读取归档成员内容: {matched_member.name}")

            header = stream.read(4)
            if header != _ELF_MAGIC:
                raise ValueError(f"归档成员 {matched_member.name} 不是合法的 Linux ELF 共享库")

            tmp_out = target_dest.with_name(f".{target_dest.name}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                with open(tmp_out, "wb") as fout:
                    fout.write(header)
                    written = len(header)
                    while True:
                        chunk = stream.read(262144)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > _MAX_SHARED_LIB_BYTES:
                            raise ValueError(f"共享库展开体积超出上限: {matched_member.name}")
                        fout.write(chunk)
                if os.name != "nt":
                    mode = tmp_out.stat().st_mode
                    tmp_out.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                os.replace(tmp_out, target_dest)
            finally:
                if tmp_out.exists():
                    try:
                        tmp_out.unlink()
                    except OSError as exc:
                        logger.debug("清理临时共享库文件失败 (%s): %s", tmp_out, exc)

    return target_dest


def _parse_ver_ints(ver: str) -> Tuple[int, ...]:
    nums: List[int] = []
    for seg in str(ver or "").strip().split("."):
        try:
            nums.append(int(seg))
        except ValueError:
            break
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _supports_low_glibc(depends: Sequence[Any]) -> bool:
    for dep in depends:
        text = str(dep or "").strip().lower()
        if text.startswith("__glibc"):
            return ">=2.17" in text or ">=2.2" in text or ">=2.12" in text
    return True


def _pick_best_conda_file(
    items: Sequence[Dict[str, Any]],
    *,
    subdir: str = "linux-64",
    preferred_major: Optional[int] = None,
    exact_version: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    candidates: List[Tuple[Tuple[int, ...], int, Dict[str, Any]]] = []
    prefix = f"{subdir}/"
    for item in items:
        if not isinstance(item, dict):
            continue
        basename = str(item.get("basename") or "")
        if not (basename.startswith(prefix) and basename.endswith(".conda")):
            continue
        ver = str(item.get("version") or "").strip()
        if exact_version and ver != exact_version:
            continue
        ver_tuple = _parse_ver_ints(ver)
        if not ver_tuple or ver_tuple[0] < 13:
            continue
        if preferred_major is not None and ver_tuple[0] != preferred_major:
            continue
        raw_attrs = item.get("attrs")
        attrs: Dict[str, Any] = raw_attrs if isinstance(raw_attrs, dict) else {}
        raw_deps = attrs.get("depends")
        depends: List[Any] = raw_deps if isinstance(raw_deps, list) else []
        if not _supports_low_glibc(depends):
            continue
        build_num = int(attrs.get("build_number") or 0)
        candidates.append((ver_tuple, build_num, item))

    if not candidates:
        return None
    candidates.sort(key=lambda row: (row[0], row[1], str(row[2].get("basename") or "")), reverse=True)
    return candidates[0][2]


def resolve_conda_forge_gcc_packages(
    fetch_json_fn: Callable[[str], Any],
    *,
    subdir: str = "linux-64",
) -> List[Dict[str, str]]:
    """
    动态解析 conda-forge 上相互匹配的 libstdcxx / libgcc / libgomp 发行包。
    优先选择 GCC 14.x（实测最高仅需 GLIBC_2.17 且覆盖至 GLIBCXX_3.4.33），
    API 不可达时自动降级至已验证的国内镜像可用清单。
    """
    fallback = [
        {
            "package": spec.package,
            "soname": spec.soname,
            "basename": spec.fallback_basename,
            "version": "14.4.0",
        }
        for spec in GCC_RUNTIME_LIB_SPECS
    ]

    try:
        stdcxx_data = fetch_json_fn(CONDA_FORGE_PACKAGE_API.format(pkg="libstdcxx"))
        raw_files = stdcxx_data.get("files") if isinstance(stdcxx_data, dict) else None
        if not isinstance(raw_files, list):
            return fallback

        chosen_std = (
            _pick_best_conda_file(raw_files, subdir=subdir, preferred_major=14)
            or _pick_best_conda_file(raw_files, subdir=subdir, preferred_major=13)
            or _pick_best_conda_file(raw_files, subdir=subdir)
        )
        if not chosen_std:
            return fallback

        target_ver = str(chosen_std.get("version") or "").strip()
        resolved_map: Dict[str, Dict[str, str]] = {
            "libstdcxx": {
                "package": "libstdcxx",
                "soname": "libstdc++.so.6",
                "basename": str(chosen_std["basename"]),
                "version": target_ver,
            }
        }

        def _fetch_sibling(pkg_name: str, soname: str) -> Optional[Dict[str, str]]:
            rel_data = fetch_json_fn(CONDA_FORGE_RELEASE_API.format(pkg=pkg_name, version=target_ver))
            dists = rel_data.get("distributions") if isinstance(rel_data, dict) else None
            if not isinstance(dists, list):
                return None
            picked = _pick_best_conda_file(dists, subdir=subdir, exact_version=target_ver)
            if not picked:
                return None
            return {
                "package": pkg_name,
                "soname": soname,
                "basename": str(picked["basename"]),
                "version": target_ver,
            }

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_gcc = pool.submit(_fetch_sibling, "libgcc", "libgcc_s.so.1")
            f_gomp = pool.submit(_fetch_sibling, "libgomp", "libgomp.so.1")
            for key, fut in (("libgcc", f_gcc), ("libgomp", f_gomp)):
                item = fut.result()
                if item:
                    resolved_map[key] = item

        if len(resolved_map) == len(GCC_RUNTIME_LIB_SPECS):
            return [resolved_map[spec.package] for spec in GCC_RUNTIME_LIB_SPECS]
    except Exception as exc:
        logger.info("查询 conda-forge 运行时库元数据失败，将使用国内镜像稳定版本清单: %s", exc)

    return fallback


def provision_spades_gcc_runtime_libs(
    package_root: Path,
    *,
    download_fn: Callable[..., Path],
    decompress_zst_fn: Callable[[Path, Path], Any],
    fetch_json_fn: Callable[[str], Any],
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> Dict[str, Any]:
    """
    为指定 SPAdes 托管目录补齐独立 GCC C++ 运行时三库（libstdc++.so.6 / libgcc_s.so.1 / libgomp.so.1）。
    并行从国内高校 conda-forge 镜像高速拉取并安全提取为普通文件落盘至 `<package_root>/lib/`。
    """
    lib_dir = package_root / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    spec_by_pkg = {spec.package: spec for spec in GCC_RUNTIME_LIB_SPECS}

    if progress_cb:
        progress_cb(10.0, "正在解析独立 C++ 运行时库清单 (libstdc++/libgcc/libgomp)...")
    pkg_entries = resolve_conda_forge_gcc_packages(fetch_json_fn)

    installed_libs: List[str] = []
    gcc_version = pkg_entries[0].get("version", "") if pkg_entries else ""

    with tempfile.TemporaryDirectory(prefix="spades_gcc_dl_", dir=str(package_root)) as dl_tmp:
        dl_root = Path(dl_tmp)

        def _install_one(entry: Dict[str, str]) -> str:
            spec = spec_by_pkg[entry["package"]]
            basename = entry["basename"]
            filename = basename.split("/")[-1]
            dest_archive = dl_root / filename
            target_so = lib_dir / spec.soname
            last_err: Optional[Exception] = None

            sources: List[Tuple[str, bool]] = [(m, True) for m in CONDA_FORGE_MIRRORS]
            sources.append((CONDA_FORGE_OFFICIAL_BASE, False))

            for base_url, direct_no_proxy in sources:
                url = f"{base_url}/{basename}"
                try:
                    download_fn(
                        url,
                        dest_archive,
                        progress_cb=None,
                        direct_no_proxy=direct_no_proxy,
                        user_agent="conda/24.9.2 requests/2.32.3",
                        max_retries=2,
                    )
                    extract_shared_lib_from_conda(
                        dest_archive,
                        target_so,
                        member_pattern=spec.member_pattern,
                        decompress_zst_fn=decompress_zst_fn,
                    )
                    return spec.soname
                except Exception as exc:
                    last_err = exc
                    logger.debug("从 %s 获取 %s 失败，尝试下一镜像: %s", base_url, spec.package, exc)

            raise RuntimeError(f"未能获取 SPAdes 必需运行库 {spec.soname}: {last_err}")

        if progress_cb:
            progress_cb(35.0, "正在并行下载并提取 SPAdes 独立 C++ 运行时库 (~7 MB)...")

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(_install_one, entry) for entry in pkg_entries]
            for idx, fut in enumerate(futures, 1):
                soname = fut.result()
                installed_libs.append(soname)
                if progress_cb:
                    pct = 45.0 + (idx / float(len(futures))) * 50.0
                    progress_cb(round(pct, 1), f"已就绪运行时库: {soname} ({idx}/{len(futures)})")

    return {
        "installed_libs": installed_libs,
        "gcc_runtime_version": gcc_version,
        "lib_dir": str(lib_dir),
    }


def analyze_ldd_output(stdout: str, stderr: str, returncode: int) -> Tuple[bool, str, bool]:
    """
    解析 `ldd -r` 或二进制试运行输出，判断动态库与 ABI 符号版本是否兼容。
    返回: (is_ok, error_detail, is_gcc_runtime_issue)
    """
    combined = f"{stdout or ''}\n{stderr or ''}".strip()

    missing_vers: List[str] = []
    for match in _MISSING_VER_RE.finditer(combined):
        sym = match.group(1)
        if sym not in missing_vers:
            missing_vers.append(sym)
    if missing_vers:
        is_gcc = any(not sym.upper().startswith("GLIBC_") for sym in missing_vers)
        joined = ", ".join(missing_vers[:4])
        return (
            False,
            f"SPAdes 核心动态库不兼容：宿主机缺少 {joined}（当前系统 C++ 运行库版本偏低）",
            is_gcc,
        )

    missing_libs: List[str] = []
    for pattern in (_MISSING_SO_RE, _OPEN_SO_ERR_RE, _NO_VER_INFO_RE):
        for match in pattern.finditer(combined):
            lib_name = match.group(1).strip()
            if lib_name and lib_name not in missing_libs:
                missing_libs.append(lib_name)
    if missing_libs:
        is_gcc = any(lib.lower() in _GCC_LIB_TOKENS for lib in missing_libs)
        joined = ", ".join(missing_libs[:4])
        return (
            False,
            f"SPAdes 核心二进制缺少依赖共享库或版本符号: {joined}",
            is_gcc,
        )

    low = combined.lower()
    for token in (
        "undefined symbol:",
        "symbol lookup error",
        "exec format error",
        "cannot execute binary file",
        "not a dynamic executable",
    ):
        if token in low:
            err_line = next(
                (ln.strip() for ln in combined.splitlines() if token in ln.lower()),
                combined[:180],
            )
            return (
                False,
                f"SPAdes 核心二进制链接校验未通过: {err_line[:200]}",
                is_gcc_runtime_compat_error(combined),
            )

    if returncode != 0:
        last_line = combined.splitlines()[-1].strip() if combined else f"退出码 {returncode}"
        return (
            False,
            f"SPAdes 核心二进制动态链接探针失败 (退出码 {returncode}): {last_line[:180]}",
            is_gcc_runtime_compat_error(combined),
        )

    return True, "", False


def _run_probe_cmd(
    argv: Sequence[str],
    *,
    env: Optional[Dict[str, str]] = None,
    timeout: float = 12.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=win_no_window_flags(),
    )


def probe_spades_core_compat(
    core_exec_path: str,
    *,
    is_wsl: bool,
    distro: str = "",
    env_lib_dir: str = "",
    ignore_missing_binary: bool = False,
) -> Tuple[bool, str, bool]:
    """
    对 Linux / WSL 下的 `spades-core` ELF 执行真实动态链接符号校验 (`ldd -r`)。
    若宿主机缺失 `ldd` 则自动降级直接调用 `spades-core --__spades_compat_probe__` 检测链接器错误。
    """
    if not core_exec_path:
        return True, "", False

    try:
        if is_wsl:
            base: List[str] = ["wsl", "-d", distro]
            if env_lib_dir:
                base.extend(["env", f"LD_LIBRARY_PATH={env_lib_dir}"])
            res = _run_probe_cmd([*base, "ldd", "-r", core_exec_path])
        else:
            run_env: Optional[Dict[str, str]] = None
            if env_lib_dir:
                run_env = dict(os.environ)
                prev = run_env.get("LD_LIBRARY_PATH", "")
                run_env["LD_LIBRARY_PATH"] = f"{env_lib_dir}:{prev}" if prev else env_lib_dir
            res = _run_probe_cmd(["ldd", "-r", core_exec_path], env=run_env)

        combined_low = f"{res.stdout or ''}\n{res.stderr or ''}".lower()
        if ignore_missing_binary and res.returncode != 0 and "no such file or directory" in combined_low:
            return True, "", False
        if res.returncode == 0 or ("ldd" not in combined_low or "not found" not in combined_low):
            return analyze_ldd_output(res.stdout or "", res.stderr or "", res.returncode)
    except FileNotFoundError:
        logger.debug("宿主机未安装 ldd，将降级使用 spades-core 直接启动探针")
    except Exception as exc:
        logger.debug("ldd -r 探针执行异常，尝试直接启动探针: %s", exc)

    # 降级：直接拉起 spades-core 仅检测动态链接器错误（正常进入 main 会因占位参数返回 65）
    try:
        if is_wsl:
            base_fb: List[str] = ["wsl", "-d", distro]
            if env_lib_dir:
                base_fb.extend(["env", f"LD_LIBRARY_PATH={env_lib_dir}"])
            res_fb = _run_probe_cmd([*base_fb, core_exec_path, "--__spades_compat_probe__"])
        else:
            run_env_fb: Optional[Dict[str, str]] = None
            if env_lib_dir:
                run_env_fb = dict(os.environ)
                prev = run_env_fb.get("LD_LIBRARY_PATH", "")
                run_env_fb["LD_LIBRARY_PATH"] = f"{env_lib_dir}:{prev}" if prev else env_lib_dir
            res_fb = _run_probe_cmd([core_exec_path, "--__spades_compat_probe__"], env=run_env_fb)

        combined_fb_low = f"{res_fb.stdout or ''}\n{res_fb.stderr or ''}".lower()
        if ignore_missing_binary and res_fb.returncode in (126, 127) and "no such file or directory" in combined_fb_low:
            return True, "", False

        ok, detail, is_gcc = analyze_ldd_output(res_fb.stdout or "", res_fb.stderr or "", 0)
        if not ok:
            return False, detail, is_gcc
        if res_fb.returncode in (126, 127):
            return analyze_ldd_output(res_fb.stdout or "", res_fb.stderr or "", res_fb.returncode)
        return True, "", False
    except Exception as exc:
        return False, f"SPAdes 核心二进制探针执行异常: {exc}", False
