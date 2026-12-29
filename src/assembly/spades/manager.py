# -*- coding: utf-8 -*-
"""
SPAdes 运行时管理与 GitHub Release 跟踪升级服务。

单一职责：
1. 统一探测与解析 SPAdes 可执行入口（环境变量 > config.json > 项目托管目录 > 原生 PATH > WSL）；
2. 通过 GitHub Releases API (ablab/spades) 跟踪最新版本、比对 SemVer 并匹配当前平台发行包；
3. 经由 http_guard 与 archive_guard 完成流式下载、防路径穿越解压、版本探针校验与原子切换；
4. 提供线程安全的后台异步升级任务进度追踪，供设置页实时展示。
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import stat
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.assembly.env.wsl_manager import WSLManager
from src.core.compat import win_no_window_flags
from src.core.http_guard import (
    DEFAULT_ALLOWED_SCHEMES,
    build_safe_request,
    safe_urlopen,
    validate_http_url,
)
from src.core.wsl_runtime import wsl_get_best_distro, wsl_is_available
from src.utils.archive_guard import safe_extract_tar, safe_extract_zip

from .runtime_libs import (
    has_bundled_gcc_libs,
    is_gcc_runtime_compat_error,
    probe_spades_core_compat,
    provision_spades_gcc_runtime_libs,
)

logger = logging.getLogger("Assembly.SpadesManager")

SPADES_GITHUB_REPO = "ablab/spades"
SPADES_RELEASES_URL = f"https://github.com/{SPADES_GITHUB_REPO}/releases"
SPADES_LATEST_API_URL = f"https://api.github.com/repos/{SPADES_GITHUB_REPO}/releases/latest"
SPADES_TAG_API_TEMPLATE = f"https://api.github.com/repos/{SPADES_GITHUB_REPO}/releases/tags/{{tag}}"
SPADES_BIOCONDA_API_URL = "https://api.anaconda.org/package/bioconda/spades"
SPADES_BIOCONDA_MIRRORS: Tuple[str, ...] = (
    "https://mirrors.ustc.edu.cn/anaconda/cloud/bioconda",
    "https://mirrors.tuna.tsinghua.edu.cn/anaconda/cloud/bioconda",
    "https://mirrors.bfsu.edu.cn/anaconda/cloud/bioconda",
)
SPADES_RECOMMENDED_VERSION = "4.3.0"
SPADES_FRUGAL_MIN_VERSION = "4.3.0"
SPADES_MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024  # 1 GiB 上限

_VERSION_RE = re.compile(r"v?(\d+\.\d+(?:\.\d+)?)")
_GZIP_MAGIC = b"\x1f\x8b"
_ZIP_MAGIC = b"PK\x03\x04"


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def parse_spades_version_text(text: str) -> str:
    """从 `spades.py --version` 或 Release tag 文本中提取标准版本号。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    m = _VERSION_RE.search(cleaned)
    return m.group(1) if m else ""


def _version_tuple(version: str) -> Tuple[int, ...]:
    parsed = parse_spades_version_text(version)
    if not parsed:
        return ()
    parts: List[int] = []
    for seg in parsed.split("."):
        try:
            parts.append(int(seg))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def compare_versions(v1: str, v2: str) -> int:
    """按语义化版本比较两个版本串，返回 -1 / 0 / 1。"""
    t1 = _version_tuple(v1)
    t2 = _version_tuple(v2)
    if t1 == t2:
        return 0
    return 1 if t1 > t2 else -1


def select_spades_release_asset(
    assets: Sequence[Dict[str, Any]],
    *,
    system_name: Optional[str] = None,
    machine: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """根据当前宿主平台与 CPU 架构，从 GitHub Release 资产中匹配对应的 SPAdes 预编译包。"""
    sys_low = (system_name or platform.system()).strip().lower()
    mach_low = (machine or platform.machine()).strip().lower()

    tar_assets = [
        a for a in assets
        if isinstance(a, dict) and str(a.get("name") or "").endswith(".tar.gz")
    ]
    if not tar_assets:
        return None

    if sys_low == "darwin":
        is_arm = ("arm" in mach_low) or ("aarch64" in mach_low)
        want_tokens = ("darwin-arm64",) if is_arm else ("darwin-x86_64", "darwin")
        for token in want_tokens:
            for item in tar_assets:
                if token in str(item.get("name", "")).lower():
                    return item
        return None

    # Windows (经由 WSL Linux) 与 Linux x86_64 统一选用官方 Linux 预编译包
    for item in tar_assets:
        name_low = str(item.get("name", "")).lower()
        if "linux" in name_low and "darwin" not in name_low:
            return item
    return None


class _GuardedProxyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """带协议白名单二次复检的重定向处理器，配合 ProxyHandler 协同使用。"""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        validate_http_url(newurl, allowed_schemes=DEFAULT_ALLOWED_SCHEMES)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class SpadesRuntimeManager:
    """SPAdes 托管运行时探测、版本追踪与在线升级管理器。"""

    def __init__(self, project_root: Optional[Path] = None) -> None:
        self.project_root = (project_root or _default_project_root()).resolve()
        self.runtime_root = self.project_root / "tools" / "runtime" / "spades"
        self.releases_dir = self.runtime_root / "releases"
        self.metadata_path = self.runtime_root / "metadata.json"

        self._lock = threading.Lock()
        self._status_cache: Optional[Tuple[float, Dict[str, Any]]] = None
        self._upgrade_state: Dict[str, Any] = {
            "running": False,
            "status": "idle",
            "progress": 0.0,
            "stage": "",
            "target_version": "",
            "installed_version": "",
            "logs": [],
            "error": None,
            "started_at": 0.0,
            "finished_at": 0.0,
        }

    def reset_cache(self) -> None:
        with self._lock:
            self._status_cache = None

    def _read_config_json(self) -> Dict[str, Any]:
        cfg_file = self.project_root / "config.json"
        if not cfg_file.is_file():
            return {}
        try:
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            logger.debug("读取 config.json 失败: %s", exc)
            return {}

    def _build_http_opener(self) -> Optional[urllib.request.OpenerDirector]:
        cfg = self._read_config_json()
        proxy = str(cfg.get("git_proxy") or "").strip()
        if not proxy:
            return None
        try:
            validate_http_url(proxy, allowed_schemes=DEFAULT_ALLOWED_SCHEMES)
        except ValueError:
            return None
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
            _GuardedProxyRedirectHandler(),
        )

    def _wsl_available(self) -> bool:
        return wsl_is_available()

    def _read_metadata(self) -> Dict[str, Any]:
        if not self.metadata_path.is_file():
            return {}
        try:
            data = json.loads(self.metadata_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            logger.debug("读取 SPAdes metadata.json 失败: %s", exc)
            return {}

    def _write_metadata(self, payload: Dict[str, Any]) -> None:
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        tmp = self.metadata_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.metadata_path)

    def _find_spades_py_under(self, base_dir: Path) -> Optional[Path]:
        """在指定目录及子目录中定位 bin/spades.py。"""
        direct = base_dir / "bin" / "spades.py"
        if direct.is_file():
            return direct.resolve()
        if not base_dir.is_dir():
            return None
        for cand in sorted(base_dir.rglob("spades.py")):
            if cand.is_file() and cand.parent.name == "bin":
                return cand.resolve()
        return None

    def _resolve_managed_spades_py(self) -> Tuple[Optional[Path], Dict[str, Any]]:
        meta = self._read_metadata()
        rel_exe = str(meta.get("relative_exe") or "").strip()
        if rel_exe:
            cand = (self.runtime_root / rel_exe).resolve()
            try:
                cand.relative_to(self.runtime_root.resolve())
                if cand.is_file():
                    return cand, meta
            except ValueError:
                pass

        if self.releases_dir.is_dir():
            ver_dirs = sorted(
                (p for p in self.releases_dir.iterdir() if p.is_dir()),
                key=lambda p: _version_tuple(p.name),
                reverse=True,
            )
            for vdir in ver_dirs:
                found = self._find_spades_py_under(vdir)
                if found is not None:
                    return found, meta
        return None, meta

    def _resolve_explicit_override(self) -> Tuple[Optional[Path], str]:
        for env_key in ("SPADES_BIN", "SPADES_ROOT"):
            raw = os.environ.get(env_key, "").strip()
            if not raw:
                continue
            p = Path(raw)
            if p.is_file():
                return p.resolve(), "env"
            found = self._find_spades_py_under(p)
            if found is not None:
                return found, "env"

        cfg = self._read_config_json()
        raw_tp = cfg.get("tool_paths")
        tool_paths: Dict[str, Any] = raw_tp if isinstance(raw_tp, dict) else {}
        for raw in (cfg.get("spades_bin_path"), tool_paths.get("spades_bin_path")):
            val = str(raw or "").strip()
            if not val:
                continue
            p = Path(val)
            if not p.is_absolute():
                p = (self.project_root / p).resolve()
            if p.is_file():
                return p, "config"
            found = self._find_spades_py_under(p)
            if found is not None:
                return found, "config"
        return None, ""

    def _to_wsl_exec_path(self, win_path: Path) -> str:
        """将 Windows 托管 SPAdes 路径转换为无空格的 WSL 路径。"""
        try:
            rel = win_path.resolve().relative_to(self.project_root.resolve())
            WSLManager.ensure_project_link()
            return f"/ncbi_blast_link/{rel.as_posix()}"
        except ValueError:
            return WSLManager.to_wsl_path(str(win_path))

    def _build_runner_for_local_script(
        self,
        script_path: Path,
        *,
        use_ld_library_path: bool = False,
    ) -> Tuple[Optional[List[str]], str]:
        """根据运行平台为本地 spades.py 构造可直接执行的命令前缀。"""
        sys_low = platform.system().lower()
        lib_dir = script_path.parent.parent / "lib"
        attach_ld = bool(use_ld_library_path and lib_dir.is_dir())

        if sys_low == "windows":
            if not self._wsl_available():
                return None, "wsl_missing"
            distro = wsl_get_best_distro()
            wsl_script = self._to_wsl_exec_path(script_path)
            if attach_ld:
                wsl_lib = self._to_wsl_exec_path(lib_dir)
                return ["wsl", "-d", distro, "env", f"LD_LIBRARY_PATH={wsl_lib}", "python3", wsl_script], "wsl"
            return ["wsl", "-d", distro, "python3", wsl_script], "wsl"

        py_bin = shutil.which("python3") or shutil.which("python") or "python3"
        if attach_ld and sys_low == "linux":
            return ["env", f"LD_LIBRARY_PATH={lib_dir}", py_bin, str(script_path)], "native"
        return [py_bin, str(script_path)], "native"

    def resolve_runner(self) -> Tuple[Optional[List[str]], bool, str, str]:
        """
        解析最佳 SPAdes 执行命令前缀。
        返回: (cmd_prefix, is_wsl, source, executable_display_path)
        """
        override_path, override_src = self._resolve_explicit_override()
        if override_path is not None:
            cmd, exec_mode = self._build_runner_for_local_script(override_path)
            if cmd:
                return cmd, (exec_mode == "wsl"), override_src, str(override_path)

        managed_path, meta = self._resolve_managed_spades_py()
        if managed_path is not None:
            use_ld = bool(meta.get("needs_ld_library_path", False))
            cmd, exec_mode = self._build_runner_for_local_script(managed_path, use_ld_library_path=use_ld)
            if cmd:
                return cmd, (exec_mode == "wsl"), "managed", str(managed_path)

        native_bin = shutil.which("spades.py") or shutil.which("spades")
        if native_bin and platform.system().lower() != "windows":
            return [native_bin], False, "system", native_bin

        if platform.system().lower() == "windows" and self._wsl_available():
            distro = wsl_get_best_distro()
            try:
                res = subprocess.run(
                    ["wsl", "-d", distro, "which", "spades.py"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=10,
                    creationflags=win_no_window_flags(),
                )
                if res.returncode == 0 and res.stdout.strip():
                    wsl_bin = res.stdout.strip().splitlines()[0].strip()
                    return ["wsl", "-d", distro, wsl_bin], True, "wsl", wsl_bin
            except (OSError, subprocess.SubprocessError) as exc:
                logger.debug("探测 WSL 系统 spades.py 失败: %s", exc)

        return None, False, "none", ""

    def _is_linux_x86_64_target(self) -> bool:
        sys_low = platform.system().lower()
        mach_low = platform.machine().lower()
        if sys_low == "darwin":
            return False
        return ("arm" not in mach_low) and ("aarch64" not in mach_low)

    def _resolve_core_probe_target(
        self,
        cmd_prefix: Sequence[str],
        script_path: Optional[Path] = None,
    ) -> Tuple[str, bool, str, str, bool]:
        """
        从执行前缀或本地脚本路径推导 `spades-core` ELF 探针目标。
        返回: (core_exec_path, is_wsl, distro, env_lib_dir, ignore_missing_binary)
        """
        is_wsl = bool(len(cmd_prefix) >= 3 and cmd_prefix[0].lower() == "wsl" and cmd_prefix[1] == "-d")
        distro = str(cmd_prefix[2]) if is_wsl else ""
        env_lib_dir = ""
        for tok in cmd_prefix:
            if tok.startswith("LD_LIBRARY_PATH="):
                env_lib_dir = tok.split("=", 1)[1]
                break

        if script_path is not None:
            core_local = script_path.parent / "spades-core"
            if not core_local.is_file():
                return "", is_wsl, distro, env_lib_dir, True
            core_exec = self._to_wsl_exec_path(core_local) if is_wsl else str(core_local)
            return core_exec, is_wsl, distro, env_lib_dir, False

        if not cmd_prefix:
            return "", is_wsl, distro, env_lib_dir, True
        last_arg = str(cmd_prefix[-1]).strip()
        if not last_arg.endswith("spades.py"):
            return "", is_wsl, distro, env_lib_dir, True
        if is_wsl:
            parent = last_arg.rsplit("/", 1)[0] if "/" in last_arg else ""
            core_exec = f"{parent}/spades-core" if parent else "spades-core"
            return core_exec, True, distro, env_lib_dir, True
        core_path = Path(last_arg).parent / "spades-core"
        if core_path.is_file():
            return str(core_path), False, "", env_lib_dir, False
        return "", False, "", env_lib_dir, True

    def _probe_executable_version(
        self,
        cmd_prefix: Sequence[str],
        *,
        script_path: Optional[Path] = None,
    ) -> Tuple[bool, str, str]:
        """执行 `spades.py --version` 并实测 `spades-core` ELF 动态链接符号兼容性。"""
        try:
            res = subprocess.run(
                [*cmd_prefix, "--version"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=win_no_window_flags(),
            )
            combined = f"{res.stdout or ''}\n{res.stderr or ''}".strip()
            ver = parse_spades_version_text(combined)
            if res.returncode != 0 or not ver:
                detail = combined.splitlines()[-1] if combined else f"退出码 {res.returncode}"
                return False, ver, detail[:240]
        except Exception as exc:
            return False, "", str(exc)

        if platform.system().lower() != "darwin":
            core_exec, is_wsl, distro, env_lib_dir, ignore_missing = self._resolve_core_probe_target(
                cmd_prefix,
                script_path=script_path,
            )
            if core_exec:
                core_ok, core_err, _is_gcc = probe_spades_core_compat(
                    core_exec,
                    is_wsl=is_wsl,
                    distro=distro,
                    env_lib_dir=env_lib_dir,
                    ignore_missing_binary=ignore_missing,
                )
                if not core_ok:
                    return False, ver, core_err[:260]

        return True, ver, ""

    def get_status(self, *, probe_version: bool = True, use_cache: bool = False) -> Dict[str, Any]:
        """返回当前 SPAdes 运行时完整状态（供设置页与拼接页共享）。"""
        now = time.monotonic()
        if use_cache:
            with self._lock:
                if self._status_cache and (now - self._status_cache[0]) < 20.0:
                    return dict(self._status_cache[1])

        sys_name = platform.system()
        mach = platform.machine()
        is_win = sys_name.lower() == "windows"
        wsl_ok = self._wsl_available() if is_win else False
        meta = self._read_metadata()

        cmd, is_wsl, source, exe_path = self.resolve_runner()
        version = ""
        ready = False
        probe_err = ""

        if cmd:
            if probe_version:
                local_script: Optional[Path] = None
                if source in ("managed", "env", "config") and exe_path:
                    cand_p = Path(exe_path)
                    if cand_p.is_file():
                        local_script = cand_p
                ready, version, probe_err = self._probe_executable_version(cmd, script_path=local_script)
                if not version and source == "managed":
                    version = str(meta.get("version") or "")
            else:
                ready = True
                version = str(meta.get("version") or "") if source == "managed" else ""

        needs_runtime_repair = bool(
            cmd and not ready and source == "managed" and is_gcc_runtime_compat_error(probe_err)
        )
        managed_bundled_libs = False
        if source == "managed" and exe_path:
            cand_script = Path(exe_path)
            if cand_script.is_file():
                managed_bundled_libs = has_bundled_gcc_libs(cand_script.parent.parent)

        hint = ""
        if is_win and not wsl_ok:
            hint = "Windows 环境下运行 SPAdes 需要启用 WSL2（如 Ubuntu），检测到当前系统未安装可用 WSL。"
        elif not cmd:
            hint = "尚未安装 SPAdes，可在「设置 → 软件更新」一键下载官方最新 SPAdes 运行时。"
        elif probe_err:
            if needs_runtime_repair:
                hint = f"{probe_err}；请在「设置 → 软件更新」一键修复以补齐独立 C++ 运行时库（约 7 MB）。"
            else:
                hint = f"SPAdes 运行探针未通过: {probe_err}"
        elif version and compare_versions(version, SPADES_RECOMMENDED_VERSION) < 0:
            hint = f"当前为旧版 SPAdes v{version}（来源：{source}），建议在「设置 → 软件更新」升级至 v{SPADES_RECOMMENDED_VERSION}+ 以支持 --frugal 与新错误码。"

        status: Dict[str, Any] = {
            "installed": bool(cmd),
            "ready": bool(cmd and ready),
            "version": version,
            "source": source,
            "executable_path": exe_path,
            "exec_mode": "wsl" if is_wsl else ("native" if cmd else ("wsl_missing" if (is_win and not wsl_ok) else "none")),
            "wsl_available": wsl_ok,
            "platform": sys_name,
            "arch": mach,
            "recommended_version": SPADES_RECOMMENDED_VERSION,
            "supports_frugal": bool(version and compare_versions(version, SPADES_FRUGAL_MIN_VERSION) >= 0),
            "managed_dir": str(self.runtime_root),
            "managed_version": str(meta.get("version") or ""),
            "managed_installed_at": str(meta.get("installed_at") or ""),
            "managed_release_url": str(meta.get("release_url") or SPADES_RELEASES_URL),
            "bundled_gcc_libs": managed_bundled_libs,
            "needs_runtime_repair": needs_runtime_repair,
            "repo_url": f"https://github.com/{SPADES_GITHUB_REPO}",
            "releases_url": SPADES_RELEASES_URL,
            "error": probe_err or None,
            "hint": hint,
            "upgrade_running": bool(self._upgrade_state.get("running", False)),
        }

        with self._lock:
            self._status_cache = (now, dict(status))
        return status

    def _fetch_release_json(self, target_version: Optional[str] = None) -> Dict[str, Any]:
        if target_version:
            clean = target_version.strip()
            tag = clean if clean.startswith("v") else f"v{clean}"
            url = SPADES_TAG_API_TEMPLATE.format(tag=tag)
        else:
            url = SPADES_LATEST_API_URL

        req = build_safe_request(
            url,
            headers={
                "User-Agent": "NCBI-Bio-Station/SpadesUpdater",
                "Accept": "application/vnd.github+json",
            },
        )
        opener = self._build_http_opener()
        with safe_urlopen(req, timeout=25.0, opener=opener) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("GitHub Release API 返回格式异常")
        return data

    def check_latest_release(self) -> Dict[str, Any]:
        """检查 GitHub ablab/spades 最新 Release 并与本地状态比对。"""
        current = self.get_status(probe_version=True)
        try:
            rel = self._fetch_release_json(None)
        except Exception as exc:
            logger.warning("检查 SPAdes 最新版本失败: %s", exc)
            return {
                "checked": True,
                "has_update": False,
                "needs_install": not current["installed"],
                "current_info": current,
                "error": f"连接 GitHub 获取 SPAdes 发布信息失败: {exc}",
            }

        tag_name = str(rel.get("tag_name") or "").strip()
        latest_ver = parse_spades_version_text(tag_name) or tag_name.lstrip("v")
        raw_assets = rel.get("assets")
        assets: List[Dict[str, Any]] = [a for a in raw_assets if isinstance(a, dict)] if isinstance(raw_assets, list) else []
        asset = select_spades_release_asset(assets)

        cur_ver = str(current.get("version") or "")
        is_managed = current.get("source") == "managed"
        has_update = (
            (not current.get("ready"))
            or (not cur_ver)
            or compare_versions(latest_ver, cur_ver) > 0
            or (not is_managed and compare_versions(latest_ver, cur_ver) >= 0)
        )

        body_raw = str(rel.get("body") or "").strip()
        notes = [ln.strip() for ln in body_raw.splitlines() if ln.strip()][:12]

        return {
            "checked": True,
            "has_update": has_update,
            "needs_install": not current.get("installed"),
            "latest_version": latest_ver,
            "latest_tag": tag_name,
            "release_name": str(rel.get("name") or f"SPAdes {tag_name}"),
            "published_at": str(rel.get("published_at") or ""),
            "html_url": str(rel.get("html_url") or SPADES_RELEASES_URL),
            "release_notes": notes,
            "asset_name": str(asset.get("name") or "") if asset else "",
            "asset_size_bytes": int(asset.get("size") or 0) if asset else 0,
            "asset_url": str(asset.get("browser_download_url") or "") if asset else "",
            "asset_available": asset is not None,
            "current_info": current,
            "error": None if asset else "未找到适配当前操作系统的 SPAdes 预编译发行包",
        }

    def _build_direct_opener(self) -> urllib.request.OpenerDirector:
        """构造直连（不经本地代理）的带协议守卫 opener，用于国内高校官方镜像高速下载。"""
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _GuardedProxyRedirectHandler(),
        )

    def _resolve_bioconda_package(self, version: str) -> Optional[Dict[str, Any]]:
        """从 Anaconda Bioconda 官方 API 查询与目标版本及平台匹配的 .conda 精简发行包。"""
        sys_low = platform.system().lower()
        mach_low = platform.machine().lower()
        if sys_low == "darwin":
            subdir = "osx-arm64" if ("arm" in mach_low or "aarch64" in mach_low) else "osx-64"
        else:
            subdir = "linux-64"

        req = build_safe_request(
            SPADES_BIOCONDA_API_URL,
            headers={"User-Agent": "conda/24.9.2 NCBI-Bio-Station"},
        )
        opener = self._build_http_opener()
        try:
            with safe_urlopen(req, timeout=15.0, opener=opener) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            logger.debug("查询 Bioconda SPAdes 索引失败（将回退 GitHub 官方包）: %s", exc)
            return None

        raw_files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(raw_files, list):
            return None

        matched = [
            item for item in raw_files
            if isinstance(item, dict)
            and str(item.get("version") or "").strip() == version
            and str(item.get("basename") or "").startswith(f"{subdir}/")
            and str(item.get("basename") or "").endswith(".conda")
        ]
        if not matched:
            return None
        matched.sort(key=lambda x: str(x.get("basename") or ""), reverse=True)
        chosen = matched[0]
        return {
            "basename": str(chosen["basename"]),
            "size": int(chosen.get("size") or 0),
            "sha256": str(chosen.get("sha256") or "").strip().lower(),
        }

    def _decompress_zst_to_tar(self, zst_path: Path, tar_path: Path) -> None:
        """将 .tar.zst 流式解压为标准 .tar（支持 Python zstandard、系统 zstd 或 WSL 环境，零硬依赖）。"""
        try:
            import zstandard  # type: ignore[import-not-found]

            dctx = zstandard.ZstdDecompressor()
            with open(zst_path, "rb") as src, open(tar_path, "wb") as dst:
                dctx.copy_stream(src, dst)
            return
        except Exception as exc:
            logger.debug("当前 Python 环境未启用 zstandard，将尝试系统 zstd 或 WSL 解压: %s", exc)

        zstd_cli = shutil.which("zstd")
        if zstd_cli:
            res = subprocess.run(
                [zstd_cli, "-d", "-f", str(zst_path), "-o", str(tar_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                creationflags=win_no_window_flags(),
            )
            if res.returncode == 0 and tar_path.is_file():
                return

        if platform.system().lower() == "windows" and self._wsl_available():
            distro = wsl_get_best_distro()
            src_wsl = self._to_wsl_exec_path(zst_path)
            dst_wsl = self._to_wsl_exec_path(tar_path)
            py_candidates = ("/opt/miniconda3/bin/python", "python3")
            for py_bin in py_candidates:
                script = (
                    "import sys, zstandard; "
                    "d=zstandard.ZstdDecompressor(); "
                    "d.copy_stream(open(sys.argv[1],'rb'), open(sys.argv[2],'wb'))"
                )
                res = subprocess.run(
                    ["wsl", "-d", distro, py_bin, "-c", script, src_wsl, dst_wsl],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                    creationflags=win_no_window_flags(),
                )
                if res.returncode == 0 and tar_path.is_file() and tar_path.stat().st_size > 0:
                    return

        raise RuntimeError("当前环境缺少 zstd 解压能力，无法展开 .conda 包（将回退 GitHub .tar.gz 官方包）")

    def _extract_downloaded_archive(self, archive_path: Path, extract_dir: Path) -> None:
        """统一安全解压 .tar.gz 或 .conda 安装包（全链路经 archive_guard 防路径穿越）。"""
        with open(archive_path, "rb") as fh:
            magic = fh.read(4)

        if archive_path.name.endswith(".conda") or magic[:4] == _ZIP_MAGIC:
            zip_stage = extract_dir.parent / "conda_zip"
            safe_extract_zip(archive_path, zip_stage)
            pkg_zsts = sorted(zip_stage.glob("pkg-*.tar.zst"))
            if not pkg_zsts:
                raise ValueError(".conda 归档中缺少 pkg-*.tar.zst 主体文件")
            raw_tar = zip_stage / "pkg_payload.tar"
            self._decompress_zst_to_tar(pkg_zsts[0], raw_tar)
            safe_extract_tar(raw_tar, extract_dir, mode="r:")
            return

        if magic[:2] != _GZIP_MAGIC:
            raise ValueError("下载的安装包不是有效的 gzip/conda 压缩归档，可能被代理或网络截断")
        safe_extract_tar(archive_path, extract_dir, mode="r:gz")

    def _download_archive(
        self,
        url: str,
        dest_path: Path,
        progress_cb: Optional[Callable[[float, str], None]] = None,
        *,
        direct_no_proxy: bool = False,
        user_agent: str = "NCBI-Bio-Station/SpadesUpdater",
        max_retries: int = 4,
    ) -> Path:
        """支持 HTTP Range 断点续传与失败重试的流式安全下载。"""
        opener = self._build_direct_opener() if direct_no_proxy else self._build_http_opener()
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest_path.with_name(f"{dest_path.name}.part")

        last_exc: Optional[Exception] = None
        for attempt in range(max(1, max_retries)):
            existing = part_path.stat().st_size if part_path.is_file() else 0
            headers: Dict[str, str] = {"User-Agent": user_agent}
            if existing > 0:
                headers["Range"] = f"bytes={existing}-"

            req = build_safe_request(url, headers=headers)
            last_report = 0.0
            try:
                with safe_urlopen(req, timeout=60.0, opener=opener) as resp:
                    status_code = getattr(resp, "status", 200)
                    resumed = (status_code == 206 and existing > 0)
                    if not resumed:
                        existing = 0
                    total_raw = resp.headers.get("Content-Length") if hasattr(resp, "headers") else None
                    rem_size = int(total_raw) if total_raw and str(total_raw).isdigit() else -1
                    total_size = (existing + rem_size) if rem_size > 0 else -1
                    if total_size > SPADES_MAX_ARCHIVE_BYTES:
                        raise ValueError(f"远端安装包体积 ({total_size} B) 超出安全上限")

                    written = existing
                    with (open(part_path, "ab") if resumed else open(part_path, "wb")) as fh:
                        while True:
                            chunk = resp.read(262144)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > SPADES_MAX_ARCHIVE_BYTES:
                                raise ValueError("下载体积超出安全上限")
                            fh.write(chunk)
                            now = time.monotonic()
                            if progress_cb and (now - last_report >= 0.35 or (total_size > 0 and written >= total_size)):
                                last_report = now
                                mb_done = written / (1024.0 * 1024.0)
                                if total_size > 0:
                                    mb_tot = total_size / (1024.0 * 1024.0)
                                    pct = min(100.0, written * 100.0 / total_size)
                                    progress_cb(pct, f"正在下载 SPAdes 安装包 ({mb_done:.1f} / {mb_tot:.1f} MB)...")
                                else:
                                    progress_cb(50.0, f"正在下载 SPAdes 安装包 ({mb_done:.1f} MB)...")

                if total_size > 0 and written < total_size:
                    raise IOError(f"下载未完成 ({written}/{total_size} B)，准备断点续传")
                os.replace(part_path, dest_path)
                return dest_path
            except Exception as exc:
                last_exc = exc
                logger.warning("SPAdes 下载分片中断 (第 %d/%d 次): %s", attempt + 1, max_retries, exc)
                if attempt + 1 < max_retries:
                    time.sleep(min(3.0, 1.0 + attempt))

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("SPAdes 下载失败")

    @staticmethod
    def _ensure_executable_permissions(bin_dir: Path) -> None:
        if os.name == "nt":
            return
        if not bin_dir.is_dir():
            return
        for item in bin_dir.iterdir():
            if item.is_file():
                try:
                    mode = item.stat().st_mode
                    item.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                except OSError as exc:
                    logger.debug("设置执行权限跳过 (%s): %s", item, exc)

    def _cleanup_old_releases(self, keep_version: str) -> None:
        if not self.releases_dir.is_dir():
            return
        dirs = [p for p in self.releases_dir.iterdir() if p.is_dir() and p.name != keep_version]
        dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in dirs[1:]:
            shutil.rmtree(stale, ignore_errors=True)

    def _fetch_json(self, url: str, *, timeout: float = 15.0) -> Any:
        req = build_safe_request(
            url,
            headers={"User-Agent": "conda/24.9.2 NCBI-Bio-Station"},
        )
        opener = self._build_http_opener()
        with safe_urlopen(req, timeout=timeout, opener=opener) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def _provision_and_probe_package(
        self,
        package_root: Path,
        spades_py: Path,
        *,
        from_bioconda: bool,
        emit_fn: Callable[[float, str], None],
    ) -> Tuple[bool, str, str, bool, bool, str]:
        """
        为解压后的 SPAdes 目录按需预置独立 GCC C++ 运行时库并执行真实二进制探针。
        返回: (ok, probed_ver, probe_err, bundled_gcc_libs, needs_ld_library_path, gcc_runtime_ver)
        """
        bundled_libs = has_bundled_gcc_libs(package_root)
        gcc_runtime_ver = ""

        def _provision_libs(pct_base: float) -> None:
            nonlocal bundled_libs, gcc_runtime_ver
            res_libs = provision_spades_gcc_runtime_libs(
                package_root,
                download_fn=self._download_archive,
                decompress_zst_fn=self._decompress_zst_to_tar,
                fetch_json_fn=self._fetch_json,
                progress_cb=lambda p, m: emit_fn(round(pct_base + (p / 100.0) * 6.0, 1), m),
            )
            bundled_libs = has_bundled_gcc_libs(package_root)
            gcc_runtime_ver = str(res_libs.get("gcc_runtime_version") or "")

        # Bioconda 包强依赖 GCC >= 13 运行库且内置 DT_RPATH=$ORIGIN/../lib，安装时主动预置自包含三库
        if self._is_linux_x86_64_target() and from_bioconda and not bundled_libs:
            try:
                emit_fn(80.0, "正在预置 SPAdes 独立 C++ 运行时库（兼容 Ubuntu 18.04/20.04/22.04/24.04）...")
                _provision_libs(80.0)
            except Exception as lib_exc:
                logger.warning("预置独立 C++ 运行时库失败，将尝试使用宿主机系统库探针校验: %s", lib_exc)
                emit_fn(85.0, f"独立运行库预置跳过（将检测宿主机系统库兼容性）: {lib_exc}")

        emit_fn(86.0, "正在执行 SPAdes 版本与核心二进制动态库探针验证...")
        probe_cmd, _mode = self._build_runner_for_local_script(spades_py, use_ld_library_path=False)
        if not probe_cmd:
            return False, "", "未能构建 SPAdes 执行命令前缀", bundled_libs, False, gcc_runtime_ver

        ok, probed_ver, probe_err = self._probe_executable_version(probe_cmd, script_path=spades_py)
        if ok:
            return True, probed_ver, "", bundled_libs, False, gcc_runtime_ver

        # 若因宿主机缺 GLIBCXX/libstdc++ 失败（含 GitHub 官方包场景），尝试补齐三库并复测
        if self._is_linux_x86_64_target() and is_gcc_runtime_compat_error(probe_err):
            if not bundled_libs:
                try:
                    emit_fn(88.0, "检测到宿主机 C++ 运行库版本偏低，正在自动补齐独立运行时库...")
                    _provision_libs(88.0)
                except Exception as retry_exc:
                    return (
                        False,
                        probed_ver,
                        f"{probe_err}；且自动补齐运行库失败: {retry_exc}",
                        bundled_libs,
                        False,
                        gcc_runtime_ver,
                    )

            ok2, probed_ver2, probe_err2 = self._probe_executable_version(probe_cmd, script_path=spades_py)
            if ok2:
                return True, probed_ver2 or probed_ver, "", bundled_libs, False, gcc_runtime_ver

            ld_cmd, _mode_ld = self._build_runner_for_local_script(spades_py, use_ld_library_path=True)
            if ld_cmd:
                ok3, probed_ver3, probe_err3 = self._probe_executable_version(ld_cmd, script_path=spades_py)
                if ok3:
                    return True, probed_ver3 or probed_ver, "", bundled_libs, True, gcc_runtime_ver
                probe_err = probe_err3 or probe_err2 or probe_err

        return False, probed_ver, probe_err, bundled_libs, False, gcc_runtime_ver

    def repair_managed_runtime_libs(
        self,
        *,
        progress_cb: Optional[Callable[[float, str], None]] = None,
    ) -> Dict[str, Any]:
        """为已安装的托管 SPAdes 目录就地补齐独立 GCC C++ 运行时库并复测探针，避免重下主包。"""
        logs: List[str] = []

        def _emit(pct: float, msg: str) -> None:
            logs.append(msg)
            if progress_cb:
                progress_cb(pct, msg)

        managed_py, meta = self._resolve_managed_spades_py()
        if managed_py is None:
            err = "未检测到已安装的托管 SPAdes 目录，请先执行完整安装"
            _emit(0.0, f"[错误] {err}")
            return {"success": False, "error": err, "logs": logs}

        if not self._is_linux_x86_64_target():
            err = "当前平台无需补齐 Linux x86_64 C++ 运行时库"
            return {"success": False, "error": err, "logs": logs}

        package_root = managed_py.parent.parent
        try:
            _emit(8.0, f"正在为托管 SPAdes ({package_root.name}) 补齐独立 C++ 运行时库...")
            lib_info = provision_spades_gcc_runtime_libs(
                package_root,
                download_fn=self._download_archive,
                decompress_zst_fn=self._decompress_zst_to_tar,
                fetch_json_fn=self._fetch_json,
                progress_cb=lambda p, m: _emit(round(10.0 + (p / 100.0) * 70.0, 1), m),
            )
            _emit(84.0, "运行库提取完成，正在验证 spades-core 动态链接兼容性...")

            needs_ld = False
            probe_cmd, _mode = self._build_runner_for_local_script(managed_py, use_ld_library_path=False)
            if not probe_cmd:
                raise RuntimeError("未能构建 SPAdes 执行命令前缀")
            ok, probed_ver, probe_err = self._probe_executable_version(probe_cmd, script_path=managed_py)
            if not ok:
                ld_cmd, _ = self._build_runner_for_local_script(managed_py, use_ld_library_path=True)
                if ld_cmd:
                    ok_ld, ver_ld, err_ld = self._probe_executable_version(ld_cmd, script_path=managed_py)
                    if ok_ld:
                        ok, probed_ver, probe_err = True, ver_ld or probed_ver, ""
                        needs_ld = True
                    else:
                        probe_err = err_ld or probe_err

            if not ok:
                raise RuntimeError(f"补齐运行库后探针仍未通过: {probe_err}")

            updated_meta = dict(meta)
            updated_meta["version"] = probed_ver or str(meta.get("version") or package_root.name)
            updated_meta["bundled_gcc_libs"] = True
            updated_meta["needs_ld_library_path"] = needs_ld
            if lib_info.get("gcc_runtime_version"):
                updated_meta["gcc_runtime_version"] = str(lib_info["gcc_runtime_version"])
            self._write_metadata(updated_meta)
            self.reset_cache()

            _emit(100.0, f"SPAdes v{updated_meta['version']} 独立 C++ 运行时库补齐并验证通过。")
            return {
                "success": True,
                "version": updated_meta["version"],
                "installed_libs": lib_info.get("installed_libs") or [],
                "needs_ld_library_path": needs_ld,
                "logs": logs,
                "current_info": self.get_status(probe_version=True),
            }
        except Exception as exc:
            err_msg = str(exc)
            logger.error("补齐托管 SPAdes C++ 运行库失败: %s", err_msg)
            _emit(0.0, f"[错误] {err_msg}")
            return {"success": False, "error": err_msg, "logs": logs}

    def _download_and_extract_release_package(
        self,
        *,
        ver: str,
        asset_name: str,
        asset_url: str,
        asset_size_mb: float,
        downloads_dir: Path,
        extract_dir: Path,
        emit_fn: Callable[[float, str], None],
    ) -> Tuple[bool, str, str, Path]:
        """双通道下载并安全解压 SPAdes 发行包（优先国内 Bioconda 镜像，回退 GitHub 官方包）。"""
        def _on_dl(dl_pct: float, dl_msg: str) -> None:
            mapped = 10.0 + (dl_pct / 100.0) * 60.0
            emit_fn(round(mapped, 1), dl_msg)

        archive_path = downloads_dir / asset_name
        bioconda_pkg = self._resolve_bioconda_package(ver)
        if bioconda_pkg:
            bc_basename = str(bioconda_pkg["basename"])
            bc_filename = bc_basename.split("/")[-1]
            bc_size_mb = int(bioconda_pkg.get("size") or 0) / (1024.0 * 1024.0)
            bc_archive = downloads_dir / bc_filename
            for mirror_base in SPADES_BIOCONDA_MIRRORS:
                mirror_url = f"{mirror_base}/{bc_basename}"
                try:
                    emit_fn(9.0, f"尝试官方 Bioconda 高速镜像: {bc_filename} ({bc_size_mb:.1f} MB)...")
                    self._download_archive(
                        mirror_url,
                        bc_archive,
                        progress_cb=_on_dl,
                        direct_no_proxy=True,
                        user_agent="conda/24.9.2 requests/2.32.3",
                        max_retries=2,
                    )
                    emit_fn(74.0, "下载完成，正在执行安全归档解压（防路径穿越校验）...")
                    self._extract_downloaded_archive(bc_archive, extract_dir)
                    return True, bc_filename, mirror_url, archive_path
                except Exception as bc_exc:
                    logger.info("Bioconda 镜像 %s 不可用或解压降级: %s", mirror_base, bc_exc)
                    shutil.rmtree(extract_dir, ignore_errors=True)
                    shutil.rmtree(extract_dir.parent / "conda_zip", ignore_errors=True)

        emit_fn(10.0, f"正在从 GitHub 官方发行源下载: {asset_name} ({asset_size_mb:.1f} MB)...")
        self._download_archive(asset_url, archive_path, progress_cb=_on_dl)
        emit_fn(74.0, "下载完成，正在执行安全归档解压（防路径穿越校验）...")
        self._extract_downloaded_archive(archive_path, extract_dir)
        return False, asset_name, asset_url, archive_path

    @staticmethod
    def _cleanup_download_cache(downloads_dir: Path, archive_path: Path, used_asset_name: str) -> None:
        for dl_file in (archive_path, downloads_dir / used_asset_name):
            if dl_file.is_file():
                try:
                    dl_file.unlink()
                except OSError as exc:
                    logger.debug("清理 SPAdes 下载缓存文件失败 (%s): %s", dl_file, exc)
        try:
            if downloads_dir.is_dir() and not any(downloads_dir.iterdir()):
                downloads_dir.rmdir()
        except OSError as exc:
            logger.debug("移除空下载缓存目录失败 (%s): %s", downloads_dir, exc)

    def install_or_upgrade(
        self,
        *,
        target_version: Optional[str] = None,
        progress_cb: Optional[Callable[[float, str], None]] = None,
    ) -> Dict[str, Any]:
        """下载、安全解压、预置自包含运行库、探针校验并原子切换到指定或最新 SPAdes Release。"""
        logs: List[str] = []

        def _emit(pct: float, msg: str) -> None:
            logs.append(msg)
            if progress_cb:
                progress_cb(pct, msg)

        if platform.system().lower() == "windows" and not self._wsl_available():
            err = "未检测到可用 WSL 环境，无法在 Windows 上运行 SPAdes（请先安装并启用 WSL2 Ubuntu）"
            _emit(0.0, f"[错误] {err}")
            return {"success": False, "error": err, "logs": logs}

        # 快速自愈通道：若目标版本已托管存在且仅因宿主机缺 GLIBCXX/libstdc++ 不可用，优先就地补齐运行库
        cur_status = self.get_status(probe_version=True)
        clean_target = parse_spades_version_text(str(target_version or ""))
        if (
            cur_status.get("source") == "managed"
            and cur_status.get("needs_runtime_repair")
            and (not clean_target or cur_status.get("version") == clean_target)
        ):
            _emit(5.0, "检测到托管 SPAdes 主程序完整，仅缺少独立 C++ 运行时库，优先执行快速补齐...")
            quick_res = self.repair_managed_runtime_libs(progress_cb=_emit)
            if quick_res.get("success"):
                return quick_res
            _emit(8.0, "快速补齐未成功，自动回退至完整重新下载与安装流程...")

        try:
            _emit(3.0, f"正在查询 GitHub ({SPADES_GITHUB_REPO}) 发布元数据...")
            rel = self._fetch_release_json(target_version)
            tag_name = str(rel.get("tag_name") or "").strip()
            ver = parse_spades_version_text(tag_name) or tag_name.lstrip("v") or SPADES_RECOMMENDED_VERSION
            raw_assets = rel.get("assets")
            assets: List[Dict[str, Any]] = [a for a in raw_assets if isinstance(a, dict)] if isinstance(raw_assets, list) else []
            asset = select_spades_release_asset(assets)
            if not asset or not asset.get("browser_download_url"):
                raise ValueError(f"Release {tag_name} 中未找到适配当前平台的预编译二进制包")

            asset_name = str(asset["name"])
            asset_url = str(asset["browser_download_url"])
            asset_size_mb = int(asset.get("size") or 0) / (1024.0 * 1024.0)
            _emit(8.0, f"匹配到发行包: {asset_name} ({asset_size_mb:.1f} MB)")

            self.runtime_root.mkdir(parents=True, exist_ok=True)
            staging_root = self.runtime_root / f".staging_{ver}_{uuid.uuid4().hex[:8]}"
            extract_dir = staging_root / "extracted"
            downloads_dir = self.runtime_root / ".downloads"
            downloads_dir.mkdir(parents=True, exist_ok=True)

            try:
                from_bioconda, used_asset_name, used_asset_url, archive_path = self._download_and_extract_release_package(
                    ver=ver,
                    asset_name=asset_name,
                    asset_url=asset_url,
                    asset_size_mb=asset_size_mb,
                    downloads_dir=downloads_dir,
                    extract_dir=extract_dir,
                    emit_fn=_emit,
                )

                spades_py = self._find_spades_py_under(extract_dir)
                if spades_py is None:
                    raise FileNotFoundError("解压后的发行包中未找到 bin/spades.py")

                package_root = spades_py.parent.parent
                self._ensure_executable_permissions(spades_py.parent)

                ok, probed_ver, probe_err, bundled_libs, needs_ld, gcc_rt_ver = self._provision_and_probe_package(
                    package_root,
                    spades_py,
                    from_bioconda=from_bioconda,
                    emit_fn=_emit,
                )
                if not ok:
                    raise RuntimeError(f"SPAdes 可执行探针验证失败: {probe_err}")

                final_ver = probed_ver or ver
                _emit(93.0, f"探针验证通过 (SPAdes v{final_ver})，正在原子切换托管版本...")

                self.releases_dir.mkdir(parents=True, exist_ok=True)
                target_dir = self.releases_dir / final_ver
                backup_dir: Optional[Path] = None
                if target_dir.exists():
                    backup_dir = self.releases_dir / f".backup_{final_ver}_{uuid.uuid4().hex[:6]}"
                    os.replace(target_dir, backup_dir)

                try:
                    shutil.move(str(package_root), str(target_dir))
                    final_exe = self._find_spades_py_under(target_dir)
                    if final_exe is None:
                        raise FileNotFoundError("切换后未能定位 bin/spades.py")
                    rel_exe = final_exe.relative_to(self.runtime_root.resolve()).as_posix()
                    self._write_metadata({
                        "version": final_ver,
                        "tag": tag_name,
                        "asset_name": used_asset_name,
                        "asset_url": used_asset_url,
                        "release_url": str(rel.get("html_url") or SPADES_RELEASES_URL),
                        "published_at": str(rel.get("published_at") or ""),
                        "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "relative_exe": rel_exe,
                        "bundled_gcc_libs": bundled_libs,
                        "needs_ld_library_path": needs_ld,
                        "gcc_runtime_version": gcc_rt_ver,
                    })
                except Exception:
                    if target_dir.exists():
                        shutil.rmtree(target_dir, ignore_errors=True)
                    if backup_dir and backup_dir.exists():
                        os.replace(backup_dir, target_dir)
                    raise
                finally:
                    if backup_dir and backup_dir.exists():
                        shutil.rmtree(backup_dir, ignore_errors=True)

                self._cleanup_download_cache(downloads_dir, archive_path, used_asset_name)
                self._cleanup_old_releases(final_ver)
                self.reset_cache()
                _emit(100.0, f"SPAdes v{final_ver} 安装/升级完成并已激活。")
                return {
                    "success": True,
                    "version": final_ver,
                    "tag": tag_name,
                    "logs": logs,
                    "current_info": self.get_status(probe_version=True),
                }
            finally:
                shutil.rmtree(staging_root, ignore_errors=True)
        except Exception as exc:
            err_msg = str(exc)
            logger.error("SPAdes 安装或升级失败: %s", err_msg)
            _emit(0.0, f"[错误] {err_msg}")
            return {"success": False, "error": err_msg, "logs": logs}

    def get_upgrade_progress(self) -> Dict[str, Any]:
        with self._lock:
            return {
                **self._upgrade_state,
                "logs": list(self._upgrade_state.get("logs") or []),
            }

    def start_upgrade_async(self, target_version: Optional[str] = None) -> Dict[str, Any]:
        """在后台线程启动 SPAdes 升级任务，立即返回状态快照供前端轮询。"""
        with self._lock:
            if self._upgrade_state.get("running"):
                return {
                    "started": False,
                    "already_running": True,
                    "progress": dict(self._upgrade_state),
                }
            self._upgrade_state = {
                "running": True,
                "status": "running",
                "progress": 1.0,
                "stage": "准备下载 SPAdes 发行包...",
                "target_version": str(target_version or ""),
                "installed_version": "",
                "logs": ["启动 SPAdes 在线安装/升级任务..."],
                "error": None,
                "started_at": time.time(),
                "finished_at": 0.0,
            }

        def _worker() -> None:
            def _on_prog(pct: float, msg: str) -> None:
                with self._lock:
                    self._upgrade_state["progress"] = max(float(self._upgrade_state.get("progress", 0.0)), float(pct))
                    self._upgrade_state["stage"] = msg
                    log_list: List[str] = self._upgrade_state["logs"]
                    if not log_list or log_list[-1] != msg:
                        log_list.append(msg)
                        if len(log_list) > 200:
                            del log_list[: len(log_list) - 200]

            res = self.install_or_upgrade(target_version=target_version, progress_cb=_on_prog)
            with self._lock:
                self._upgrade_state["running"] = False
                self._upgrade_state["finished_at"] = time.time()
                if res.get("success"):
                    self._upgrade_state["status"] = "completed"
                    self._upgrade_state["progress"] = 100.0
                    self._upgrade_state["installed_version"] = str(res.get("version") or "")
                    self._upgrade_state["stage"] = f"已就绪 (SPAdes v{res.get('version')})"
                    self._upgrade_state["error"] = None
                else:
                    self._upgrade_state["status"] = "failed"
                    self._upgrade_state["error"] = str(res.get("error") or "SPAdes 升级失败")
                    self._upgrade_state["stage"] = "升级失败"

        t = threading.Thread(target=_worker, name="spades-upgrade-worker", daemon=True)
        t.start()
        return {
            "started": True,
            "already_running": False,
            "progress": self.get_upgrade_progress(),
        }


_DEFAULT_MANAGER: Optional[SpadesRuntimeManager] = None


def get_spades_manager(project_root: Optional[Path] = None) -> SpadesRuntimeManager:
    global _DEFAULT_MANAGER
    if project_root is not None:
        return SpadesRuntimeManager(project_root=project_root)
    if _DEFAULT_MANAGER is None:
        _DEFAULT_MANAGER = SpadesRuntimeManager()
    return _DEFAULT_MANAGER


def resolve_spades_runner(project_root: Optional[Path] = None) -> Tuple[Optional[List[str]], bool]:
    """供外部模块（如 BayesHammer）快速复用统一 SPAdes 可执行入口。"""
    cmd, is_wsl, _src, _exe = get_spades_manager(project_root).resolve_runner()
    return cmd, is_wsl
