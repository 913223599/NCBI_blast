# -*- coding: utf-8 -*-
"""
NGCS 跨平台外部工具与 WSL 统一执行适配层。

职责：
1. 复用 src.core.wsl_runtime 进行发行版探测与路径转换，消除散落硬编码 wsl 调用；
2. 统一附带 CREATE_NO_WINDOW（win_no_window_flags），防止桌面端闪黑窗；
3. 统一无 shell=True 参数列表执行与 UTF-8 编码；
4. 统一提供任务隔离的 WSL /tmp 工作目录与原生二进制解析。
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from src.assembly.utils.path_resolver import resolve_ngcs_native_binary
from src.core.compat import win_no_window_flags
from src.core.wsl_runtime import to_wsl_path as core_to_wsl_path
from src.core.wsl_runtime import wsl_get_best_distro, wsl_is_available

logger = logging.getLogger("Assembly.NGCS.Runtime")

_WSL_TEMP_ROOT = "/tmp"


def is_windows() -> bool:
    return os.name == "nt"


def to_exec_path(path_str: str | Path, *, use_wsl: bool) -> str:
    """按目标运行环境将路径转换为本地路径或 WSL /mnt/<drive>/... 路径。"""
    raw = str(path_str or "")
    if not raw:
        return ""
    if use_wsl:
        if raw.startswith("/"):
            return raw
        return core_to_wsl_path(raw)
    return str(Path(raw).resolve())


def build_wsl_prefix(*, root: bool = False) -> List[str]:
    """构建带自适应发行版的 wsl 命令前缀。"""
    distro = wsl_get_best_distro()
    if root:
        return ["wsl", "-d", distro, "-u", "root"]
    return ["wsl", "-d", distro]


def resolve_tool_runner(tool_name: str, *, allow_wsl: bool = True) -> Tuple[Optional[List[str]], bool]:
    """探测外部生信工具，返回 (命令前缀列表, 是否运行于 WSL)。"""
    native = shutil.which(tool_name)
    if native:
        return [native], False

    if allow_wsl and is_windows() and wsl_is_available():
        prefix = build_wsl_prefix()
        try:
            res = subprocess.run(
                [*prefix, "which", tool_name],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=10,
                creationflags=win_no_window_flags(),
            )
            if res.returncode == 0 and res.stdout.strip():
                resolved_path = res.stdout.strip().splitlines()[0].strip()
                return [*prefix, resolved_path], True
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("探测 WSL 工具 %s 失败: %s", tool_name, exc)
    return None, False


def is_wsl_elf_binary(binary_path: Path) -> bool:
    """通过 ELF 魔数判断二进制文件是否需要经 WSL 执行。"""
    try:
        with open(binary_path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError as exc:
        logger.debug("读取二进制魔数失败 (%s): %s", binary_path, exc)
        return False


def build_native_engine_cmd(
    binary_name: str = "ngcs_cxx_engine",
) -> Tuple[Optional[List[str]], Optional[Path], bool]:
    """解析并返回 (命令前缀, 二进制路径, 是否通过 WSL 执行)。"""
    bin_path = resolve_ngcs_native_binary(binary_name)
    if bin_path is None or not bin_path.is_file():
        return None, None, False

    if is_windows() and (bin_path.suffix.lower() != ".exe" or is_wsl_elf_binary(bin_path)):
        if not wsl_is_available():
            logger.warning("检测到 Linux 原生内核 %s，但当前系统无可用 WSL", bin_path)
            return None, bin_path, True
        prefix = build_wsl_prefix()
        return [*prefix, to_exec_path(bin_path, use_wsl=True)], bin_path, True

    return [str(bin_path)], bin_path, False


def make_task_temp_dir(prefix: str, *, use_wsl: bool) -> str:
    """创建 PID+UUID 隔离的任务临时目录（WSL 下置于 /tmp 以规避 DrvFs 小文件随机 IO 瓶颈）。"""
    safe_prefix = "".join(ch if (ch.isalnum() or ch in "_-") else "_" for ch in prefix)[:28] or "ngcs"
    name = f"{safe_prefix}_{os.getpid()}_{uuid.uuid4().hex[:8]}"
    if use_wsl:
        wsl_dir = f"{_WSL_TEMP_ROOT}/{name}"
        subprocess.run(
            [*build_wsl_prefix(), "mkdir", "-p", wsl_dir],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=30,
            creationflags=win_no_window_flags(),
        )
        return wsl_dir
    import tempfile

    return tempfile.mkdtemp(prefix=f"{safe_prefix}_")


def remove_task_temp_dir(dir_path: str, *, use_wsl: bool) -> None:
    """安全清理任务隔离临时目录。"""
    if not dir_path:
        return
    if use_wsl:
        if not dir_path.startswith(f"{_WSL_TEMP_ROOT}/") or ".." in dir_path:
            logger.warning("拒绝清理越界 WSL 临时目录: %s", dir_path)
            return
        try:
            subprocess.run(
                [*build_wsl_prefix(), "rm", "-rf", "--", dir_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                creationflags=win_no_window_flags(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("清理 WSL 临时目录失败 (%s): %s", dir_path, exc)
        return
    shutil.rmtree(dir_path, ignore_errors=True)


def run_process(
    cmd: Sequence[str],
    *,
    cwd: Optional[str | Path] = None,
    env: Optional[Dict[str, str]] = None,
    capture_output: bool = False,
    text: bool = True,
    timeout: Optional[float] = None,
    check: bool = False,
    stdin_bytes: Optional[bytes] = None,
    stdout: Optional[object] = None,
    stderr: Optional[object] = None,
) -> subprocess.CompletedProcess:
    """统一无 shell=True 子进程调用封装（强制 UTF-8 与 Windows 隐藏窗口）。"""
    kwargs: Dict[str, object] = {
        "cwd": str(cwd) if cwd is not None else None,
        "env": env,
        "check": check,
        "creationflags": win_no_window_flags(),
    }
    if stdin_bytes is not None:
        kwargs["input"] = stdin_bytes
        kwargs["capture_output"] = capture_output
    elif capture_output:
        kwargs["capture_output"] = True
    else:
        if stdout is not None:
            kwargs["stdout"] = stdout
        if stderr is not None:
            kwargs["stderr"] = stderr

    if text and stdin_bytes is None:
        kwargs["text"] = True
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "replace"
    return subprocess.run(list(cmd), timeout=timeout, **kwargs)  # type: ignore[arg-type, return-value]


def popen_process(
    cmd: Sequence[str],
    *,
    stdout: Optional[object] = subprocess.PIPE,
    stderr: Optional[object] = subprocess.DEVNULL,
    stdin: Optional[object] = None,
    text: bool = True,
    bufsize: int = -1,
    env: Optional[Dict[str, str]] = None,
) -> subprocess.Popen:
    """统一无 shell=True 流式子进程封装（强制 UTF-8 与 Windows 隐藏窗口）。"""
    kwargs: Dict[str, object] = {
        "stdout": stdout,
        "stderr": stderr,
        "stdin": stdin,
        "bufsize": bufsize,
        "env": env,
        "creationflags": win_no_window_flags(),
    }
    if text:
        kwargs["text"] = True
        kwargs["encoding"] = "utf-8"
        kwargs["errors"] = "ignore"
    return subprocess.Popen(list(cmd), **kwargs)  # type: ignore[arg-type, return-value]


def copy_to_wsl(local_path: str | Path, wsl_dst: str) -> None:
    """将本地文件安全复制至 WSL 文件系统路径。"""
    src_wsl = to_exec_path(local_path, use_wsl=True)
    run_process([*build_wsl_prefix(), "cp", "-f", src_wsl, wsl_dst], check=True)


def copy_from_wsl(wsl_src: str, local_dst: str | Path) -> None:
    """将 WSL 文件安全拷回本地文件系统路径。"""
    dst_path = Path(local_dst)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_wsl = to_exec_path(dst_path, use_wsl=True)
    run_process([*build_wsl_prefix(), "cp", "-f", wsl_src, dst_wsl], check=True)


def write_text_to_wsl(content: str, wsl_dst: str) -> None:
    """通过 stdin 安全写入 UTF-8 文本至 WSL 目标文件（避免参数转义与命令行长度限制）。"""
    proc = subprocess.Popen(
        [*build_wsl_prefix(), "tee", wsl_dst],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=win_no_window_flags(),
    )
    proc.communicate(input=content.encode("utf-8"))
    if proc.returncode != 0:
        raise RuntimeError(f"写入 WSL 文件失败: {wsl_dst} (rc={proc.returncode})")


def read_text_from_wsl(wsl_src: str) -> str:
    """从 WSL 文件读取 UTF-8 文本内容。"""
    res = run_process([*build_wsl_prefix(), "cat", wsl_src], capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else ""


def get_wsl_file_size(wsl_path: str) -> int:
    """查询 WSL 文件字节数，不存在或异常返回 0。"""
    res = run_process([*build_wsl_prefix(), "stat", "-c", "%s", wsl_path], capture_output=True, text=True)
    if res.returncode == 0:
        raw = (res.stdout or "").strip()
        if raw.isdigit():
            return int(raw)
    return 0
