# -*- coding: utf-8 -*-
"""
底层生物信息工具异步执行器 (CommandRunner)
支持：异步执行、实时日志捕获、超时控制、WSL 透明桥接与 setsid 进程组双向强杀。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from ...core.bio_runtime.process_control import (
    TaskCancelledError,
    build_wsl_setsid_exec,
    create_wsl_pgid_tempfile,
    kill_windows_process_tree,
    kill_wsl_process_group,
)

_WIN_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_WIN_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


class CommandRunner:
    """
    负责执行底层生物信息工具的通用执行器
    支持：异步执行、日志捕获、执行耗时统计、超时控制、WSL 透明桥接与即时进程树终止
    """

    def __init__(
        self,
        step_name: str,
        logger: Optional[logging.Logger] = None,
        is_wsl: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.step_name = step_name
        self.logger = logger or logging.getLogger(f"Assembly.{step_name}")
        self.is_wsl = is_wsl
        self.is_aborted: bool = False
        self.current_process: Optional[asyncio.subprocess.Process] = None
        self._cancel_event = cancel_event
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._abort_async_event: Optional[asyncio.Event] = None
        self._active_wsl_distro: Optional[str] = None
        self._active_wsl_pgid_file: Optional[Path] = None
        self._kill_lock = threading.Lock()

    def _is_cancel_requested(self) -> bool:
        return bool(self.is_aborted or (self._cancel_event is not None and self._cancel_event.is_set()))

    def _force_kill_process(
        self,
        proc: Optional[asyncio.subprocess.Process],
        wsl_distro: Optional[str],
        pgid_file: Optional[Path],
    ) -> None:
        """同步销毁 WSL 进程组与宿主机进程树（幂等、线程安全）。"""
        with self._kill_lock:
            if wsl_distro and pgid_file is not None:
                kill_wsl_process_group(wsl_distro, pgid_file=pgid_file)
            if proc is not None and proc.returncode is None:
                pid = getattr(proc, "pid", None)
                if isinstance(pid, int) and pid > 0:
                    kill_windows_process_tree(pid)
                try:
                    proc.terminate()
                except Exception as exc:
                    self.logger.debug("terminate 子进程跳过 (%s): %s", self.step_name, exc)
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except Exception as exc:
                        self.logger.debug("kill 子进程跳过 (%s): %s", self.step_name, exc)

    def terminate(self) -> None:
        """强制终止当前正在执行的进程（跨线程安全，立即唤醒异步等待循环）。"""
        self.is_aborted = True
        loop = self._loop
        abort_ev = self._abort_async_event
        if loop is not None and abort_ev is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(abort_ev.set)
            except RuntimeError:
                pass

        proc = self.current_process
        if proc is not None:
            try:
                if proc.returncode is None:
                    proc.terminate()
                self.logger.warning("用户主动终止了进程: %s", self.step_name)
            except Exception as exc:
                self.logger.error("终止进程失败: %s", exc)

    def _prepare_exec_command(
        self,
        cmd: Union[List[str], str],
        cwd: Optional[Union[Path, str]],
        silence_errors: bool,
    ) -> Tuple[List[str], Optional[str], Optional[bytes], Optional[str], Optional[Path]]:
        raw_args = (
            [str(arg) for arg in cmd]
            if isinstance(cmd, list)
            else shlex.split(str(cmd), posix=(self.is_wsl or os.name != "nt"))
        )

        final_cmd_args: List[str] = []
        for arg_raw in raw_args:
            arg_str = arg_raw.replace("\\", "/")
            if self.is_wsl and not arg_str.startswith(("http", "ftp")) and re.match(r"^[A-Za-z]:/", arg_str):
                from ..env.wsl_manager import WSLManager

                final_cmd_args.append(WSLManager.to_wsl_path(arg_str))
            else:
                final_cmd_args.append(arg_str)

        if not self.is_wsl:
            return final_cmd_args, (str(cwd) if cwd else None), None, None, None

        from ..env.wsl_manager import WSLManager

        distro = WSLManager.get_best_distro()
        # 轻量短探测（如 which）直接直连执行；长时业务工具通过 setsid -w 写入 PGID 以便精准秒杀整棵进程树
        is_quick_probe = bool(silence_errors and final_cmd_args and final_cmd_args[0] == "which")
        if is_quick_probe:
            return ["wsl", "-d", distro, "-u", "root", *final_cmd_args], None, None, distro, None

        pgid_win_path = create_wsl_pgid_tempfile(prefix=f"cmd_{self.step_name.lower()}_")
        cmd_to_exec, stdin_bytes = build_wsl_setsid_exec(
            distro,
            final_cmd_args,
            pgid_win_path,
            to_wsl_path_fn=WSLManager.to_wsl_path,
        )
        return cmd_to_exec, None, stdin_bytes, distro, pgid_win_path

    async def _read_stream(
        self,
        stream: Optional[asyncio.StreamReader],
        is_stderr: bool,
        on_output: Optional[Callable[[str], None]],
    ) -> None:
        if stream is None:
            return
        buffer = b""
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                if buffer:
                    self._process_line(buffer.decode("utf-8", errors="ignore"), is_stderr, on_output)
                break
            buffer += chunk
            while b"\n" in buffer:
                line_data, buffer = buffer.split(b"\n", 1)
                self._process_line(line_data.decode("utf-8", errors="ignore"), is_stderr, on_output)
            if b"\r" in buffer and len(buffer) > 1024:
                line_data, buffer = buffer.rsplit(b"\r", 1)
                self._process_line(line_data.decode("utf-8", errors="ignore"), is_stderr, on_output)

    async def _wait_for_abort(self, abort_ev: asyncio.Event) -> None:
        while not self._is_cancel_requested():
            if self._cancel_event is None:
                await abort_ev.wait()
                return
            try:
                await asyncio.wait_for(abort_ev.wait(), timeout=0.05)
                return
            except asyncio.TimeoutError:
                continue

    async def _await_process_with_cancel(
        self,
        *,
        process: asyncio.subprocess.Process,
        abort_ev: asyncio.Event,
        on_output: Optional[Callable[[str], None]],
        timeout: Optional[float],
        timeout_desc: str,
        display_cmd: str,
        wsl_distro: Optional[str],
        pgid_win_path: Optional[Path],
        raise_on_cancel: bool,
    ) -> int:
        async def _run_proc() -> int:
            try:
                await asyncio.gather(
                    self._read_stream(process.stdout, False, on_output),
                    self._read_stream(process.stderr, True, on_output),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.logger.warning("读取子进程输出流发生异常: %s", exc)
            return await process.wait()

        run_task: asyncio.Task[Any] = asyncio.create_task(_run_proc())
        cancel_task: asyncio.Task[Any] = asyncio.create_task(self._wait_for_abort(abort_ev))
        try:
            done, pending = await asyncio.wait(
                {run_task, cancel_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if cancel_task in done or self._is_cancel_requested():
                self.is_aborted = True
                await asyncio.to_thread(self._force_kill_process, process, wsl_distro, pgid_win_path)
                if not run_task.done():
                    run_task.cancel()
                    await asyncio.gather(run_task, return_exceptions=True)
                if raise_on_cancel:
                    raise TaskCancelledError(f"步骤 {self.step_name} 已被用户取消")
                return -99

            if not done:
                self.logger.error("命令执行超时 (%s)，强制终止: %s", timeout_desc, display_cmd[:120])
                await asyncio.to_thread(self._force_kill_process, process, wsl_distro, pgid_win_path)
                pending_list: List[asyncio.Task[Any]] = list(pending)
                for task in pending_list:
                    task.cancel()
                if pending_list:
                    await asyncio.gather(*pending_list, return_exceptions=True)
                return -9

            if not cancel_task.done():
                cancel_task.cancel()
                await asyncio.gather(cancel_task, return_exceptions=True)

            return int(run_task.result())
        except asyncio.CancelledError:
            self.is_aborted = True
            await asyncio.to_thread(self._force_kill_process, process, wsl_distro, pgid_win_path)
            for task in (run_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(run_task, cancel_task, return_exceptions=True)
            raise

    async def run_command(
        self,
        cmd: Union[List[str], str],
        cwd: Optional[Union[Path, str]] = None,
        env: Optional[Dict[str, str]] = None,
        on_output: Optional[Callable[[str], None]] = None,
        is_shell: bool = False,
        timeout: Optional[float] = 14400.0,
        silence_errors: bool = False,
        raise_on_cancel: bool = False,
    ) -> int:
        """
        执行命令并持续监控输出 (支持 WSL setsid 进程组追踪与毫秒级取消终止)
        """
        if self._is_cancel_requested():
            self.logger.warning("任务已终止，拒绝执行后续命令")
            if raise_on_cancel:
                raise TaskCancelledError(f"步骤 {self.step_name} 已取消")
            return -99

        if is_shell:
            self.logger.warning("CommandRunner.run_command(is_shell=True) 已废弃，将按安全参数列表模式执行")

        cmd_to_exec, cwd_to_exec, stdin_bytes, wsl_distro, pgid_win_path = self._prepare_exec_command(
            cmd, cwd, silence_errors
        )

        start_time = time.time()
        display_cmd = " ".join(cmd_to_exec)
        timeout_desc = f"{timeout / 3600:.1f}h" if timeout else "无限制"
        self.logger.info("开始执行 (超时: %s): %s", timeout_desc, display_cmd)

        exec_kwargs: Dict[str, Any] = {
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": cwd_to_exec,
            "env": env,
        }
        if stdin_bytes is not None:
            exec_kwargs["stdin"] = asyncio.subprocess.PIPE
        if os.name == "nt":
            exec_kwargs["creationflags"] = _WIN_NEW_GROUP | _WIN_NO_WINDOW

        abort_ev = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._abort_async_event = abort_ev
        self._active_wsl_distro = wsl_distro
        self._active_wsl_pgid_file = pgid_win_path

        try:
            process = await asyncio.create_subprocess_exec(*cmd_to_exec, **exec_kwargs)
            self.current_process = process

            if stdin_bytes is not None and process.stdin is not None:
                try:
                    process.stdin.write(stdin_bytes)
                    await process.stdin.drain()
                    process.stdin.close()
                except Exception as exc:
                    self.logger.debug("写入 WSL setsid stdin 失败: %s", exc)

            returncode = await self._await_process_with_cancel(
                process=process,
                abort_ev=abort_ev,
                on_output=on_output,
                timeout=timeout,
                timeout_desc=timeout_desc,
                display_cmd=display_cmd,
                wsl_distro=wsl_distro,
                pgid_win_path=pgid_win_path,
                raise_on_cancel=raise_on_cancel,
            )
            if returncode in (-99, -9):
                return returncode

            duration = time.time() - start_time
            if returncode == 0:
                self.logger.info("命令执行成功 (耗时: %.1fs)", duration)
            elif not silence_errors:
                self.logger.error("命令返回异常码: %s (耗时: %.1fs)", returncode, duration)
            return returncode
        except (TaskCancelledError, asyncio.CancelledError):
            raise
        except Exception as exc:
            self.logger.error("子进程启动失败: %s", exc)
            return -1
        finally:
            self.current_process = None
            self._abort_async_event = None
            self._active_wsl_distro = None
            self._active_wsl_pgid_file = None
            if pgid_win_path is not None:
                try:
                    pgid_win_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _process_line(
        self,
        line: str,
        is_stderr: bool,
        on_output: Optional[Callable[[str], None]],
    ) -> None:
        line = line.strip()
        if not line:
            return

        if on_output:
            on_output(line)

        lower_line = line.lower()
        is_junk_progress = bool(re.search(r"^\d+\.?\d*.*processed$", lower_line))

        safe_patterns = [
            r"reads failed due to .*:\s+\d+",
            r"failed.*due to.*:\s+\d+",
            r"0% total errors",
            r"errors reported:\s+0",
            r"invalid reads:\s+\d+",
            r'"zp:z:fail" tag',
            r"^\d+\s+fail$",
            r"--force was specified even though",
            r"min_range & max_range is no longer used",
            r"^\d+\s+pass$",
            r"deprecationwarning:",
        ]
        is_known_safe_stat = any(re.search(p, lower_line) for p in safe_patterns)

        if is_stderr and not is_known_safe_stat:
            if any(k in lower_line for k in ["error", "warn", "fail", "fatal", "critical"]) and "[info]" not in lower_line:
                self.logger.warning("[%s] %s", self.step_name, line)
        elif not is_junk_progress and not is_stderr:
            self.logger.debug("[%s] %s", self.step_name, line)
