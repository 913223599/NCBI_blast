# -*- coding: utf-8 -*-
"""
NCBI BLAST+ / RPS-BLAST 安全执行原语 (src.core.bio_runtime.blast_runner)

提供 Windows 8.3 短路径数据库目标解析与带可控 WSL 回退的 CLI 执行封装：
- 严格采用参数数组，禁止 shell=True；
- 显式声明 UTF-8 编码与超时；
- 不依赖上层 ToolConfig 或分析业务模块。
"""
from __future__ import annotations

import logging
import shlex
import subprocess
from pathlib import Path
from typing import Optional, Sequence, Tuple, Union

from ..compat import get_short_path_name
from .wsl_paths import wsl_get_best_distro, wsl_is_available

logger = logging.getLogger("core.bio_runtime.blast_runner")


def prepare_short_db_target(db_prefix: Union[str, Path]) -> Tuple[Path, str]:
    """
    解析数据库前缀路径，返回 ``(db_dir_short_or_resolved, db_prefix_name)``。

    在 Windows 含空格路径下通过 8.3 短路径作为 BLAST+ / RPS-BLAST 的 ``cwd``，
    避免 BLAST+ 工具链在解析带空格的 ``-db`` 路径时发生截断报错。
    """
    raw = str(db_prefix).strip()
    if not raw:
        raise ValueError("db_prefix 不能为空")

    target = Path(raw)
    db_name = target.name
    if not db_name:
        raise ValueError(f"无法从 db_prefix 提取数据库名称: {raw}")

    raw_parent = target.parent if str(target.parent) not in ("", ".") else Path.cwd()
    resolved_dir = raw_parent.resolve()
    short_dir_str = get_short_path_name(str(resolved_dir))
    return Path(short_dir_str), db_name


def _resolve_cwd_str(cwd: Optional[Path]) -> Optional[str]:
    if cwd is None:
        return None
    resolved = Path(cwd).resolve()
    if resolved.exists():
        return get_short_path_name(str(resolved))
    return str(resolved)


def run_blast_cli(
    binary: Union[str, Path],
    args: Sequence[str],
    *,
    cwd: Optional[Path] = None,
    timeout: float = 600.0,
    check: bool = False,
    wsl_fallback_cmd: Optional[Sequence[str]] = None,
    use_wsl_login_shell: bool = False,
) -> subprocess.CompletedProcess[str]:
    """
    执行原生 BLAST+ / RPS-BLAST CLI，必要时安全回退到 WSL 执行。

    当原生执行返回非零退出码或抛出系统/子进程异常，且提供了 ``wsl_fallback_cmd``
    并且 ``wsl_is_available()`` 为 True 时，自动通过参数数组调用 WSL 执行备用命令。
    """
    cmd = [str(binary), *[str(a) for a in args]]
    resolved_cwd = _resolve_cwd_str(cwd)

    native_res: Optional[subprocess.CompletedProcess[str]] = None
    native_exc: Optional[BaseException] = None

    try:
        native_res = subprocess.run(
            cmd,
            cwd=resolved_cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if native_res.returncode == 0:
            return native_res
        logger.warning(
            "原生命令 %s 执行返回非零退出码 (%d): %s",
            cmd[0],
            native_res.returncode,
            (native_res.stderr or "").strip()[-300:],
        )
    except (OSError, subprocess.SubprocessError) as exc:
        native_exc = exc
        logger.warning("原生命令 %s 执行异常: %s", cmd[0], exc)

    if wsl_fallback_cmd:
        fallback_items = [str(item) for item in wsl_fallback_cmd]
        if fallback_items and wsl_is_available():
            distro = wsl_get_best_distro()
            if use_wsl_login_shell:
                wsl_cmd = ["wsl", "-d", distro, "bash", "-lc", shlex.join(fallback_items)]
            else:
                wsl_cmd = ["wsl", "-d", distro, *fallback_items]
            try:
                wsl_res = subprocess.run(
                    wsl_cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if wsl_res.returncode == 0:
                    return wsl_res
                logger.warning(
                    "WSL 回退命令执行返回非零退出码 (%d): %s",
                    wsl_res.returncode,
                    (wsl_res.stderr or "").strip()[-300:],
                )
                if check:
                    raise subprocess.CalledProcessError(
                        wsl_res.returncode,
                        wsl_res.args,
                        output=wsl_res.stdout,
                        stderr=wsl_res.stderr,
                    )
                return wsl_res
            except (OSError, subprocess.SubprocessError) as wsl_exc:
                logger.warning("WSL 回退命令执行异常: %s", wsl_exc)
                if check:
                    raise

    if native_exc is not None:
        if check:
            raise native_exc
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=127,
            stdout="",
            stderr=str(native_exc),
        )

    assert native_res is not None
    if check and native_res.returncode != 0:
        raise subprocess.CalledProcessError(
            native_res.returncode,
            native_res.args,
            output=native_res.stdout,
            stderr=native_res.stderr,
        )
    return native_res


__all__ = [
    "prepare_short_db_target",
    "run_blast_cli",
]
