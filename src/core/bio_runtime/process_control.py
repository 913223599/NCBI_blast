# -*- coding: utf-8 -*-
"""
统一可取消外部子进程与 WSL 进程组销毁原语 (src.core.bio_runtime.process_control)

职责：
1. 提供跨线程安全的 CancellationToken（支持即时注册/触发清理回调）与 TaskCancelledError；
2. 提供 Windows 进程树 (taskkill /T /F) 与 WSL Linux 会话/进程组 (setsid + PGID) 的双向精准查杀；
3. 提供支持 cancel_event / CancellationToken 的同步可取消子进程执行器 run_cancellable_subprocess，
   确保 BLAST+/RPS-BLAST、CheckV、DefenseFinder、Aragorn/tRNAscan-SE 等外部命令在用户取消时秒级彻底终止。
"""
from __future__ import annotations

import logging
import os
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from .wsl_paths import to_wsl_path

logger = logging.getLogger("core.bio_runtime.process_control")

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


class TaskCancelledError(Exception):
    """任务已被用户主动取消时抛出的受控中止异常。"""


class CancellationToken:
    """线程安全的取消令牌：置位时立即执行全部已注册的子进程/资源终止回调。"""

    def __init__(self, event: Optional[threading.Event] = None) -> None:
        self.event: threading.Event = event if event is not None else threading.Event()
        self._lock = threading.Lock()
        self._seq = 0
        self._callbacks: Dict[int, Callable[[], Any]] = {}

    def is_set(self) -> bool:
        return self.event.is_set()

    def raise_if_cancelled(self, message: str = "任务已被用户取消") -> None:
        if self.event.is_set():
            raise TaskCancelledError(message)

    def register(self, callback: Callable[[], Any]) -> Callable[[], None]:
        """注册取消时立即触发的清理回调，返回幂等注销函数。"""
        run_immediately = False
        token_id = 0
        with self._lock:
            if self.event.is_set():
                run_immediately = True
            else:
                self._seq += 1
                token_id = self._seq
                self._callbacks[token_id] = callback

        if run_immediately:
            try:
                callback()
            except Exception as exc:
                logger.debug("立即执行取消清理回调异常: %s", exc)
            return lambda: None

        def _unregister() -> None:
            with self._lock:
                self._callbacks.pop(token_id, None)

        return _unregister

    def cancel(self) -> None:
        """幂等触发取消信号并调用所有当前注册的清理回调。"""
        with self._lock:
            self.event.set()
            callbacks = list(self._callbacks.values())
            self._callbacks.clear()
        for cb in callbacks:
            try:
                cb()
            except Exception as exc:
                logger.debug("执行取消清理回调异常: %s", exc)


def kill_windows_process_tree(pid: int) -> None:
    """强制终止宿主机进程及其整个子进程树（Windows 走 taskkill /T /F，POSIX 走进程组 SIGKILL）。"""
    if not isinstance(pid, int) or pid <= 0:
        return
    if os.name == "nt":
        sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
        taskkill_path = Path(sys_root) / "System32" / "taskkill.exe"
        taskkill_bin = str(taskkill_path) if taskkill_path.is_file() else "taskkill"
        try:
            subprocess.run(
                [taskkill_bin, "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                timeout=5,
                creationflags=_WIN_NO_WINDOW,
            )
        except Exception as exc:
            logger.debug("taskkill 终止进程树失败 (PID=%s): %s", pid, exc)
        return

    try:
        pgid = os.getpgid(pid)
        os.killpg(pgid, signal.SIGKILL)
    except Exception:
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception as exc:
            logger.debug("POSIX SIGKILL 终止进程失败 (PID=%s): %s", pid, exc)


def _read_pgid_file_with_retry(pgid_file: Path, attempts: int = 10, interval_sec: float = 0.03) -> Optional[int]:
    """短重试读取 WSL 端写入的 PGID 文件，避免取消发生在进程刚拉起尚未落盘的极短窗口。"""
    for idx in range(max(1, attempts)):
        try:
            if pgid_file.exists():
                raw = pgid_file.read_text(encoding="utf-8", errors="ignore").strip()
                if raw.isdigit():
                    val = int(raw)
                    if val > 1:
                        return val
        except OSError:
            pass
        if idx + 1 < attempts:
            time.sleep(interval_sec)
    return None


def kill_wsl_process_group(
    distro: str,
    pgid_file: Optional[Path] = None,
    pid: Optional[int] = None,
) -> None:
    """向 WSL Linux 内指定进程组/会话/PID 发送 TERM -> KILL，彻底清除孤儿计算进程与 GPU 占用。"""
    if not distro:
        return

    target_pid: Optional[int] = pid if (isinstance(pid, int) and pid > 1) else None
    if target_pid is None and pgid_file is not None:
        target_pid = _read_pgid_file_with_retry(pgid_file)

    if target_pid is None or target_pid <= 1:
        return

    kill_script = (
        f"pkill -TERM -P {target_pid} 2>/dev/null || true; "
        f"kill -TERM -{target_pid} {target_pid} 2>/dev/null || true; "
        "sleep 0.15; "
        f"pkill -KILL -P {target_pid} 2>/dev/null || true; "
        f"kill -KILL -{target_pid} {target_pid} 2>/dev/null || true; "
        f"pkill -KILL -s {target_pid} 2>/dev/null || true\n"
    )
    try:
        subprocess.run(
            ["wsl", "-d", distro, "-u", "root", "bash", "-s"],
            input=kill_script.encode("utf-8"),
            capture_output=True,
            timeout=6,
            creationflags=_WIN_NO_WINDOW,
        )
    except Exception as exc:
        logger.debug("清理 WSL 进程组失败 (distro=%s, pid=%s): %s", distro, target_pid, exc)


def create_wsl_pgid_tempfile(prefix: str = "biostation_wsl_pgid_") -> Path:
    """在系统临时目录创建用于记录 WSL 进程组 ID 的占位文件路径。"""
    tmp = tempfile.NamedTemporaryFile(prefix=prefix, suffix=".pid", delete=False)
    path = Path(tmp.name)
    tmp.close()
    return path


def build_wsl_setsid_exec(
    distro: str,
    cmd_args: Optional[Sequence[str]],
    pgid_win_path: Path,
    *,
    to_wsl_path_fn: Optional[Callable[[str], str]] = None,
    bash_script: Optional[str] = None,
    use_login_shell: bool = False,
) -> Tuple[List[str], bytes]:
    """
    构造在 WSL 中以独立会话/进程组 (setsid -w) 运行的命令与 stdin 脚本。
    支持传参数列表 (exec cmd_args) 或多行 bash_script，首行自动写入 $$ 到 pgid 文件。
    """
    path_converter = to_wsl_path_fn or to_wsl_path
    wsl_pgid_path = path_converter(str(pgid_win_path.resolve()))
    if bash_script is not None:
        body = bash_script.rstrip("\n") + "\n"
    else:
        if not cmd_args:
            raise ValueError("build_wsl_setsid_exec 需要提供 cmd_args 或 bash_script")
        quoted_cmd = " ".join(shlex.quote(str(a)) for a in cmd_args)
        body = f"exec {quoted_cmd} </dev/null\n"

    stdin_script = f"echo $$ > {shlex.quote(wsl_pgid_path)}\n{body}".encode("utf-8")
    bash_flag = "-ls" if use_login_shell else "-s"
    full_cmd = ["wsl", "-d", distro, "-u", "root", "setsid", "-w", "bash", bash_flag]
    return full_cmd, stdin_script


def _pump_bytes_stream(stream: Optional[object], chunks: List[bytes]) -> None:
    if stream is None:
        return
    read_fn = getattr(stream, "read", None)
    close_fn = getattr(stream, "close", None)
    if read_fn is None:
        return
    try:
        while True:
            data = read_fn(4096)
            if not data:
                break
            chunks.append(data)
    except Exception as exc:
        logger.debug("子进程输出流读取结束: %s", exc)
    finally:
        if close_fn is not None:
            try:
                close_fn()
            except Exception as exc:
                logger.debug("关闭子进程输出流跳过: %s", exc)


def run_cancellable_subprocess(
    cmd: Sequence[str],
    *,
    cwd: Optional[Union[Path, str]] = None,
    env: Optional[Dict[str, str]] = None,
    timeout: Optional[float] = None,
    cancel_event: Optional[threading.Event] = None,
    cancel_token: Optional[CancellationToken] = None,
    is_wsl: bool = False,
    wsl_distro: Optional[str] = None,
    wsl_bash_script: Optional[str] = None,
    use_wsl_login_shell: bool = False,
    to_wsl_path_fn: Optional[Callable[[str], str]] = None,
    poll_interval_sec: float = 0.05,
) -> subprocess.CompletedProcess[str]:
    """
    执行支持 cancel_event / CancellationToken 秒级强杀的同步子进程。
    取消时抛出 TaskCancelledError，超时时抛出 subprocess.TimeoutExpired。
    """
    effective_event = cancel_event or (cancel_token.event if cancel_token is not None else None)
    if effective_event is not None and effective_event.is_set():
        raise TaskCancelledError("任务在启动外部进程前已被取消")

    pgid_win_path: Optional[Path] = None
    stdin_bytes: Optional[bytes] = None
    exec_cmd: List[str]
    exec_cwd: Optional[str]

    if is_wsl:
        distro = wsl_distro or "Ubuntu"
        pgid_win_path = create_wsl_pgid_tempfile()
        exec_cmd, stdin_bytes = build_wsl_setsid_exec(
            distro,
            None if wsl_bash_script is not None else cmd,
            pgid_win_path,
            to_wsl_path_fn=to_wsl_path_fn,
            bash_script=wsl_bash_script,
            use_login_shell=use_wsl_login_shell,
        )
        exec_cwd = None
    else:
        exec_cmd = [str(a) for a in cmd]
        exec_cwd = str(cwd) if cwd is not None else None

    creationflags = (_WIN_NEW_GROUP | _WIN_NO_WINDOW) if os.name == "nt" else 0
    start_ts = time.monotonic()
    proc: Optional[subprocess.Popen[bytes]] = None
    kill_lock = threading.Lock()
    kill_done = {"flag": False}
    unregister_cb: Optional[Callable[[], None]] = None

    def _terminate_now() -> None:
        with kill_lock:
            if kill_done["flag"]:
                return
            kill_done["flag"] = True
        if is_wsl and wsl_distro and pgid_win_path is not None:
            kill_wsl_process_group(wsl_distro, pgid_file=pgid_win_path)
        if proc is not None and proc.poll() is None:
            kill_windows_process_tree(proc.pid)
            if proc.poll() is None:
                try:
                    proc.kill()
                except Exception as exc:
                    logger.debug("兜底 kill 子进程跳过: %s", exc)
            try:
                proc.wait(timeout=3.0)
            except Exception as exc:
                logger.debug("等待被终止子进程退出超时: %s", exc)

    stdout_chunks: List[bytes] = []
    stderr_chunks: List[bytes] = []
    threads: List[threading.Thread] = []

    try:
        proc = subprocess.Popen(
            exec_cmd,
            cwd=exec_cwd,
            env=env,
            stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
            start_new_session=(os.name != "nt"),
        )

        if stdin_bytes is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_bytes)
                proc.stdin.flush()
                proc.stdin.close()
            except Exception as exc:
                logger.debug("写入 WSL setsid stdin 脚本异常: %s", exc)

        if cancel_token is not None:
            unregister_cb = cancel_token.register(_terminate_now)

        t_out = threading.Thread(target=_pump_bytes_stream, args=(proc.stdout, stdout_chunks), daemon=True)
        t_err = threading.Thread(target=_pump_bytes_stream, args=(proc.stderr, stderr_chunks), daemon=True)
        t_out.start()
        t_err.start()
        threads.extend([t_out, t_err])

        step_sec = max(0.01, float(poll_interval_sec))
        while proc.poll() is None:
            if effective_event is not None and effective_event.is_set():
                _terminate_now()
                for t in threads:
                    t.join(timeout=1.5)
                raise TaskCancelledError("外部子进程已响应取消指令并终止")

            if timeout is not None and (time.monotonic() - start_ts) >= timeout:
                _terminate_now()
                for t in threads:
                    t.join(timeout=1.5)
                raise subprocess.TimeoutExpired(
                    cmd=exec_cmd,
                    timeout=timeout,
                    output=b"".join(stdout_chunks).decode("utf-8", errors="replace"),
                    stderr=b"".join(stderr_chunks).decode("utf-8", errors="replace"),
                )

            if effective_event is not None:
                effective_event.wait(timeout=step_sec)
            else:
                try:
                    proc.wait(timeout=step_sec)
                except subprocess.TimeoutExpired:
                    pass

        for t in threads:
            t.join(timeout=2.0)

        if effective_event is not None and effective_event.is_set():
            raise TaskCancelledError("任务已被用户取消")

        return subprocess.CompletedProcess(
            args=exec_cmd,
            returncode=int(proc.returncode if proc.returncode is not None else 0),
            stdout=b"".join(stdout_chunks).decode("utf-8", errors="replace"),
            stderr=b"".join(stderr_chunks).decode("utf-8", errors="replace"),
        )
    finally:
        if unregister_cb is not None:
            unregister_cb()
        if pgid_win_path is not None:
            try:
                pgid_win_path.unlink(missing_ok=True)
            except OSError:
                pass


__all__ = [
    "CancellationToken",
    "TaskCancelledError",
    "build_wsl_setsid_exec",
    "create_wsl_pgid_tempfile",
    "kill_windows_process_tree",
    "kill_wsl_process_group",
    "run_cancellable_subprocess",
]
