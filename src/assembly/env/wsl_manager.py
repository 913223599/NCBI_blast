# -*- coding: utf-8 -*-
"""
WSL 环境管理器 (WSLManager)。

负责 Windows 与 WSL (Linux) 之间的跨系统指令调度、路径映射、异步健康预热、
动态 vCPU 线程预算对齐、/tmp 沙盒中转以及可选 ext4 数据库缓存校验。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

from ...core.bio_db_markers import (
    SYNC_FINGERPRINT_FILENAME,
    compute_db_marker_fingerprint,
    get_wsl_db_cache_root,
    is_wsl_ext4_cache_disabled,
)

logger = logging.getLogger(__name__)

_WSL_SCRATCH_BASE = "/tmp/ncbi_bio_station"
_DISTRO_CACHE_TTL = 60.0
_VCPU_CACHE_TTL = 300.0
_FAIL_CACHE_TTL = 5.0


class WSLManager:
    """负责 Windows 与 WSL (Linux) 之间的跨系统指令调度与路径转换。"""

    _cache_lock = threading.Lock()
    _distro_cache: Optional[Tuple[float, str]] = None
    _ready_cache: Optional[Tuple[float, bool, str]] = None
    _vcpu_cache: Optional[Tuple[float, int]] = None

    @classmethod
    def reset_runtime_cache(cls) -> None:
        """重置进程级 WSL 探测与容量缓存（用于测试或手动恢复后刷新）。"""
        with cls._cache_lock:
            cls._distro_cache = None
            cls._ready_cache = None
            cls._vcpu_cache = None

    @classmethod
    def is_available(cls) -> bool:
        """轻量同步检查系统是否支持并安装了 WSL（不主动拉起休眠 VM）。"""
        try:
            res = subprocess.run(["wsl", "--list", "--quiet"], capture_output=True, timeout=5)
            return res.returncode == 0
        except Exception:
            return False

    @classmethod
    def get_best_distro(cls, force_refresh: bool = False) -> str:
        """动态探测当前可用的 WSL 分发版，优先 Ubuntu，其次 Debian，支持短时缓存。"""
        now = time.monotonic()
        if not force_refresh:
            with cls._cache_lock:
                if cls._distro_cache and (now - cls._distro_cache[0]) < _DISTRO_CACHE_TTL:
                    return cls._distro_cache[1]

        selected = "Ubuntu"
        try:
            res = subprocess.run(["wsl", "--list", "--quiet"], capture_output=True, timeout=3)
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
                    with cls._cache_lock:
                        cls._distro_cache = (time.monotonic(), selected)
                    return selected
        except Exception as exc:
            logger.debug("探测可用 WSL 分发版失败，回退默认 Ubuntu: %s", exc)
        return selected

    @classmethod
    def check_wsl_exec_sync(cls, distro: Optional[str] = None, timeout: float = 8.0) -> Tuple[bool, str]:
        """同步验证 WSL 发行版是否可实际执行命令，防止 LxssManager 挂起漏判。"""
        if not cls.is_available():
            return False, "未检测到可用的 WSL 发行版"

        target_distro = distro or cls.get_best_distro(force_refresh=True)
        try:
            res = subprocess.run(
                ["wsl", "-d", target_distro, "-u", "root", "true"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=timeout,
            )
            if res.returncode == 0:
                return True, target_distro
            detail = (res.stderr or res.stdout or f"returncode={res.returncode}").strip()
            return False, f"WSL 发行版 {target_distro} 执行探测失败 ({detail[:160]})"
        except subprocess.TimeoutExpired:
            return (
                False,
                f"WSL 发行版 {target_distro} 响应超时（>{timeout:.0f}s），"
                "可能处于 LxssManager 挂起状态，请执行 wsl --shutdown 恢复",
            )
        except Exception as exc:
            return False, f"WSL 发行版 {target_distro} 执行探测异常: {exc}"

    @classmethod
    async def ensure_ready(
        cls,
        retries: int = 2,
        timeout: float = 8.0,
        cache_ttl: float = 15.0,
        force: bool = False,
    ) -> Tuple[bool, str]:
        """异步预热并校验 WSL 可执行性（不阻塞事件循环，带短时结果缓存与重试）。"""
        now = time.monotonic()
        if not force:
            with cls._cache_lock:
                if cls._ready_cache is not None:
                    ts, cached_ok, cached_detail = cls._ready_cache
                    ttl = cache_ttl if cached_ok else min(_FAIL_CACHE_TTL, cache_ttl)
                    if (now - ts) < ttl:
                        return cached_ok, cached_detail

        attempts = max(1, int(retries))
        last_reason = "未检测到可用的 WSL 发行版"
        for idx in range(attempts):
            ok, detail = await asyncio.to_thread(cls.check_wsl_exec_sync, None, timeout)
            if ok:
                with cls._cache_lock:
                    cls._ready_cache = (time.monotonic(), True, detail)
                return True, detail
            last_reason = detail
            if idx + 1 < attempts:
                await asyncio.sleep(1.0)

        logger.warning("WSL 异步预热探测未通过: %s", last_reason)
        with cls._cache_lock:
            cls._ready_cache = (time.monotonic(), False, last_reason)
        return False, last_reason

    @classmethod
    def _probe_vcpu_count_sync(cls, timeout: float = 6.0) -> Optional[int]:
        """在 WSL 内部执行 nproc 读取分配给 VM 的实际 vCPU 数量。"""
        distro = cls.get_best_distro()
        try:
            res = subprocess.run(
                ["wsl", "-d", distro, "-u", "root", "nproc"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=timeout,
            )
            if res.returncode == 0:
                val = int((res.stdout or "").strip().splitlines()[0])
                if val > 0:
                    return val
        except Exception as exc:
            logger.debug("探测 WSL vCPU 数量失败（将使用保守上限）: %s", exc)
        return None

    @classmethod
    async def get_vcpu_count(cls, timeout: float = 6.0, force: bool = False) -> Optional[int]:
        """异步获取 WSL 分配的逻辑核数（带 300s 进程级缓存）。"""
        now = time.monotonic()
        if not force:
            with cls._cache_lock:
                if cls._vcpu_cache and (now - cls._vcpu_cache[0]) < _VCPU_CACHE_TTL:
                    return cls._vcpu_cache[1]

        vcpus = await asyncio.to_thread(cls._probe_vcpu_count_sync, timeout)
        if vcpus is not None and vcpus > 0:
            with cls._cache_lock:
                cls._vcpu_cache = (time.monotonic(), vcpus)
        return vcpus

    @classmethod
    async def compute_wsl_thread_budget(cls, host_budget: int, reserve_vcpus: int = 1) -> int:
        """
        将宿主机线程预算与 WSL VM 实际 vCPU 对齐，防止 14 线程打爆 8 vCPU 引发 9p 死锁。
        """
        requested = max(1, int(host_budget or 1))
        vcpus = await cls.get_vcpu_count()
        if vcpus is not None and vcpus > 0:
            wsl_cap = vcpus if vcpus <= 2 else max(1, vcpus - max(0, int(reserve_vcpus)))
            return max(1, min(requested, wsl_cap))
        return max(1, min(requested, 8))

    @classmethod
    def to_wsl_path(cls, windows_path: str) -> str:
        """将 Windows 路径转换为 WSL 路径，并优先使用无空格软链接。"""
        try:
            from ...workbench.models.tool_config import ToolConfig

            project_root = str(ToolConfig.PROJECT_ROOT)
        except Exception:
            project_root = str(Path(__file__).resolve().parent.parent.parent.parent)
        try:
            abs_path = Path(windows_path).resolve()
            root_path = Path(project_root).resolve()
            if str(abs_path).startswith(str(root_path)):
                relative = abs_path.relative_to(root_path)
                relative_posix = str(relative).replace("\\", "/")
                return f"/ncbi_blast_link/{relative_posix}"
        except Exception as exc:
            logger.debug("计算 WSL 软链接相对路径失败，回退常规盘符映射 (%s): %s", windows_path, exc)

        path = Path(windows_path).resolve()
        drive = path.drive.replace(":", "").lower()
        relative = str(path.relative_to(path.anchor)).replace("\\", "/")
        return f"/mnt/{drive}/{relative}"

    @classmethod
    def ensure_project_link(cls) -> None:
        """确保在 WSL 中存在指向项目根目录的无空格软链接。"""
        try:
            from ...workbench.models.tool_config import ToolConfig

            project_root = str(ToolConfig.PROJECT_ROOT)
        except Exception:
            project_root = os.getcwd()
        try:
            path = Path(project_root).resolve()
            drive = path.drive.replace(":", "").lower()
            relative = str(path.relative_to(path.anchor)).replace("\\", "/")
            target = f"/mnt/{drive}/{relative}"
            link = "/ncbi_blast_link"
            distro = cls.get_best_distro()
            cmd = ["wsl", "-d", distro, "-u", "root", "ln", "-sfT", target, link]
            subprocess.run(cmd, capture_output=True, timeout=5)
        except Exception as exc:
            logger.warning("建立 WSL 项目软链接失败: %s", exc)

    @classmethod
    def shutdown_distro(cls) -> bool:
        """完全关闭当前使用的 WSL 分发版，释放内存和进程。"""
        try:
            distro = cls.get_best_distro()
            subprocess.run(["wsl", "--terminate", distro], capture_output=True, timeout=10)
            cls.reset_runtime_cache()
            return True
        except Exception:
            return False

    @classmethod
    def wrap_cmd(cls, cmd: List[str], use_bash: bool = True) -> List[str]:
        """将普通命令封装为 WSL 格式（自适应发行版）。"""
        distro = cls.get_best_distro()
        distro_args = ["wsl", "-d", distro, "-u", "root"]
        if use_bash:
            return distro_args + ["bash", "-c", " ".join(cmd)]
        return distro_args + cmd

    @staticmethod
    def build_wsl_scratch_dir(prefix: str, task_hint: str = "") -> str:
        """生成隔离的 WSL /tmp 沙盒工作目录路径。"""
        safe_prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", str(prefix or "job")).strip("_")[:24] or "job"
        safe_hint = re.sub(r"[^A-Za-z0-9_-]+", "_", str(task_hint or "")).strip("_")[:32]
        uid = uuid.uuid4().hex[:8]
        parts = [safe_prefix]
        if safe_hint:
            parts.append(safe_hint)
        parts.append(uid)
        return f"{_WSL_SCRATCH_BASE}/{'_'.join(parts)}"

    @classmethod
    async def run_wsl_bash_b64(cls, script: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
        """通过 Base64 管道在 WSL root bash 中安全执行多行脚本，避免参数展开失真。"""
        distro = cls.get_best_distro()
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        return await asyncio.to_thread(
            subprocess.run,
            ["wsl", "-d", distro, "-u", "root", "bash", "-lc", f"echo {encoded} | base64 -d | bash"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout,
        )

    @classmethod
    async def sync_scratch_outputs_to_windows(
        cls,
        wsl_src_dir: str,
        win_dst_dir: Path,
        file_globs: Tuple[str, ...],
        timeout: float = 120.0,
    ) -> int:
        """将 WSL /tmp 沙盒目录中匹配扩展模式的结果文件拷回 Windows 目标目录。"""
        win_dst_dir.mkdir(parents=True, exist_ok=True)
        wsl_dst = cls.to_wsl_path(str(win_dst_dir))
        patterns = " ".join(file_globs)
        script = (
            "set -e\n"
            f"SRC={shlex.quote(wsl_src_dir)}\n"
            f"DST={shlex.quote(wsl_dst)}\n"
            'mkdir -p "$DST"\n'
            'if [ ! -d "$SRC" ]; then echo "COPIED=0"; exit 0; fi\n'
            "COPIED=0\n"
            'cd "$SRC"\n'
            "shopt -s nullglob\n"
            f"for f in {patterns}; do\n"
            '  if [ -f "$f" ]; then\n'
            '    cp -f "$f" "$DST/"\n'
            "    COPIED=$((COPIED + 1))\n"
            "  fi\n"
            "done\n"
            'echo "COPIED=$COPIED"\n'
        )
        res = await cls.run_wsl_bash_b64(script, timeout=timeout)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"回拷 WSL 沙盒产物失败 ({wsl_src_dir} -> {win_dst_dir}): {err}")
        for line in reversed((res.stdout or "").splitlines()):
            if line.startswith("COPIED="):
                try:
                    return int(line.split("=", 1)[1].strip())
                except ValueError:
                    return 0
        return 0

    @classmethod
    async def cleanup_wsl_scratch_dir(cls, wsl_dir: str, timeout: float = 30.0) -> None:
        """安全清理 WSL /tmp 沙盒目录（严格限定前缀与路径边界）。"""
        if not wsl_dir.startswith(f"{_WSL_SCRATCH_BASE}/") or ".." in wsl_dir:
            logger.warning("拒绝清理越界 WSL 沙盒路径: %s", wsl_dir)
            return
        try:
            await cls.run_wsl_bash_b64(f"rm -rf -- {shlex.quote(wsl_dir)}\n", timeout=timeout)
        except Exception as exc:
            logger.debug("清理 WSL 沙盒目录失败（可稍后由 /tmp 自动回收）(%s): %s", wsl_dir, exc)

    @classmethod
    async def resolve_wsl_db_dir(
        cls,
        db_name: str,
        win_db_dir: Path,
        required_files: Tuple[str, ...] = (),
        timeout: float = 8.0,
    ) -> Tuple[str, str]:
        """
        解析引擎在 WSL 侧读取的数据库路径。

        若存在完整且指纹一致的 WSL ext4 缓存目录（非软链）且未禁用，优先返回 ext4 路径；
        否则安全回退到 Windows drvfs 映射路径。
        """
        drvfs_path = cls.to_wsl_path(str(win_db_dir))
        if is_wsl_ext4_cache_disabled():
            return drvfs_path, "drvfs"

        safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(db_name)).strip("_")
        if not safe_name:
            return drvfs_path, "drvfs"

        cand = f"{get_wsl_db_cache_root()}/{safe_name}"
        expected_fp = compute_db_marker_fingerprint(win_db_dir, required_files) if required_files else ""
        markers_literal = " ".join(shlex.quote(m) for m in required_files)
        probe_script = (
            f"CAND={shlex.quote(cand)}\n"
            f"FP_FILE={shlex.quote(SYNC_FINGERPRINT_FILENAME)}\n"
            'if [ ! -d "$CAND" ] || [ -L "$CAND" ]; then echo "STATUS=NONE"; exit 0; fi\n'
            f"for m in {markers_literal}; do\n"
            '  if [ ! -e "$CAND/$m" ]; then echo "MISSING:$m"; exit 0; fi\n'
            "done\n"
            'FP=""\n'
            'if [ -f "$CAND/$FP_FILE" ]; then FP=$(tr -d "[:space:]" < "$CAND/$FP_FILE"); fi\n'
            'echo "FP:$FP"\n'
            'echo "STATUS=OK"\n'
        )
        try:
            res = await cls.run_wsl_bash_b64(probe_script, timeout=timeout)
        except Exception as exc:
            logger.debug("探测 WSL ext4 数据库缓存异常 (%s)，回退 drvfs: %s", cand, exc)
            return drvfs_path, "drvfs"

        if res.returncode != 0:
            return drvfs_path, "drvfs"

        lines = [line.strip() for line in (res.stdout or "").splitlines() if line.strip()]
        if "STATUS=OK" not in lines:
            return drvfs_path, "drvfs"

        cached_fp = ""
        for line in lines:
            if line.startswith("FP:"):
                cached_fp = line[3:].strip()
                break

        if cached_fp and expected_fp and cached_fp != expected_fp:
            logger.warning(
                "检测到 WSL ext4 数据库缓存 (%s) 与 Windows 源目录指纹不一致 (%s != %s)，"
                "自动回退 drvfs 以避免使用旧库；请运行 scripts/sync_db_to_wsl_ext4.py 重新同步",
                cand,
                cached_fp,
                expected_fp,
            )
            return drvfs_path, "drvfs"

        return cand, "wsl_ext4_cache"
