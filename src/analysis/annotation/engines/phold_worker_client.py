# -*- coding: utf-8 -*-
"""
WSL 常驻 Phold ProstT5 GPU 推理 Worker 客户端 (phold_worker_client)

职责：
1. 在 WSL 后台维持单个常驻 Python 进程（运行同目录 phold_resident_worker.py），
   仅首次加载 ProstT5_fp16 与 3Di CNN 权重到显存；
2. 队列内连续多个注释任务直接复用常驻显存权重执行 `subcommand_predict`，跳过每次 ~40s 的冷启动；
3. 单任务结束后在 Worker 内部执行 `torch.cuda.empty_cache()` 清中间张量、保留权重；
4. 队列全部清空、暂停、空闲超时、进程退出或跨模块 GPU 抢占时立即关闭 Worker，100% 归还显存。
"""
from __future__ import annotations

import atexit
import json
import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from ....core.bio_runtime.gpu_lease import acquire_gpu_owner, register_gpu_owner
from ....core.wsl_runtime import to_wsl_path

logger = logging.getLogger("analysis.annotation.engines.phold_worker")

_JSON_MARKER = "__PHOLD_WORKER_JSON__:"
_DEFAULT_IDLE_TIMEOUT_SEC = 120
_DEFAULT_STARTUP_TIMEOUT_SEC = 180
_DEFAULT_PREDICT_TIMEOUT_SEC = 1800
_WORKER_SCRIPT_WIN = Path(__file__).resolve().with_name("phold_resident_worker.py")


class PholdGpuWorkerClient:
    """管理 WSL 常驻 Phold ProstT5 GPU 推理子进程生命周期。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._distro: str = ""
        self._wsl_db: str = ""
        self._device_name: str = ""
        self._use_cpu: bool = False

    def is_alive(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _resolve_wsl_phold_python(self, distro: str) -> str:
        """探测 WSL 中 phold CLI 实际绑定的 Python 解释器路径，默认回退 python3。"""
        win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(
                [
                    "wsl",
                    "-d",
                    distro,
                    "-u",
                    "root",
                    "python3",
                    "-c",
                    (
                        "import shutil; p=shutil.which('phold'); "
                        "first=open(p).readline().strip() if p else ''; "
                        "toks=first[2:].split() if first.startswith('#!') else []; "
                        "print(toks[1] if len(toks)>=2 and toks[0].endswith('/env') else (toks[0] if toks else 'python3'))"
                    ),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                creationflags=win_flags,
            )
            cand = (res.stdout or "").strip().splitlines()
            if res.returncode == 0 and cand:
                py_bin = cand[-1].strip()
                if py_bin:
                    return py_bin
        except Exception as exc:
            logger.debug("探测 WSL phold Python 解释器回退 python3: %s", exc)
        return "python3"

    def _read_json_response(
        self,
        proc: subprocess.Popen[str],
        timeout_sec: float,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> Optional[Dict[str, Any]]:
        """阻塞读取直到收到带协议前缀的 JSON 响应行，并透传普通日志行。"""
        result_box: Dict[str, Any] = {"data": None, "eof": False}

        def _reader() -> None:
            if proc.stdout is None:
                result_box["eof"] = True
                return
            for line in proc.stdout:
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.startswith(_JSON_MARKER):
                    payload_txt = stripped[len(_JSON_MARKER) :]
                    try:
                        result_box["data"] = json.loads(payload_txt)
                    except Exception as exc:
                        result_box["data"] = {"ok": False, "error": f"Worker JSON 解析失败: {exc}"}
                    return
                if on_log is not None:
                    try:
                        on_log(stripped)
                    except Exception as exc:
                        logger.debug("Phold Worker 日志回调异常: %s", exc)
            result_box["eof"] = True

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout_sec)
        if t.is_alive():
            return None
        return result_box["data"]

    def _spawn_worker_locked(
        self,
        distro: str,
        wsl_db: str,
        threads: int,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> Tuple[bool, str]:
        self._shutdown_locked("restart_for_config")

        if not _WORKER_SCRIPT_WIN.is_file():
            return False, f"缺少常驻 Worker 脚本: {_WORKER_SCRIPT_WIN}"

        wsl_script = to_wsl_path(str(_WORKER_SCRIPT_WIN))
        py_bin = self._resolve_wsl_phold_python(distro)
        win_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        # 直接由 WSL exec 启动 Python Worker，无中间 shell 管道，确保 stdin/stdout 双向直通
        try:
            proc = subprocess.Popen(
                [
                    "wsl",
                    "-d",
                    distro,
                    "-u",
                    "root",
                    py_bin,
                    "-u",
                    wsl_script,
                    wsl_db,
                    str(max(1, int(threads))),
                    str(_DEFAULT_IDLE_TIMEOUT_SEC),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=win_flags,
            )
        except Exception as exc:
            return False, f"启动 WSL 常驻 Phold Worker 失败: {exc}"

        ready_msg = self._read_json_response(proc, timeout_sec=_DEFAULT_STARTUP_TIMEOUT_SEC, on_log=on_log)
        if not ready_msg or ready_msg.get("event") != "ready":
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception as term_exc:
                logger.debug("终止未就绪 Phold Worker 异常，转 kill: %s", term_exc)
                try:
                    proc.kill()
                except Exception as kill_exc:
                    logger.debug("强制 kill Phold Worker 异常: %s", kill_exc)
            return False, f"常驻 Phold Worker 启动未就绪 ({ready_msg})"

        self._proc = proc
        self._distro = distro
        self._wsl_db = wsl_db
        self._device_name = str(ready_msg.get("device") or "CUDA GPU")
        self._use_cpu = bool(ready_msg.get("use_cpu", False))
        logger.info(
            "Phold 常驻 ProstT5 Worker 已就绪并驻留显存: device=%s, load_sec=%.2fs, db=%s",
            self._device_name,
            float(ready_msg.get("load_sec") or 0.0),
            wsl_db,
        )
        return True, f"ProstT5 已加载并常驻显存 ({self._device_name}, 耗时 {ready_msg.get('load_sec')}s)"

    def predict(
        self,
        *,
        distro: str,
        wsl_db: str,
        wsl_input_gbk: str,
        wsl_pred_dir: str,
        threads: int,
        batch_size: int = 8,
        mask_threshold: float = 25.0,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> Tuple[bool, str, bool]:
        """
        调用常驻 Worker 执行 3Di 结构预测。
        返回: (success, detail_message, reused_warm_model)
        """
        acquire_gpu_owner("annotation_phold")

        with self._lock:
            reused = (
                self._proc is not None
                and self._proc.poll() is None
                and self._distro == distro
                and self._wsl_db == wsl_db
            )
            if not reused:
                ok_boot, boot_msg = self._spawn_worker_locked(distro, wsl_db, threads, on_log=on_log)
                if not ok_boot:
                    return False, boot_msg, False
                if on_log:
                    on_log(boot_msg)

            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                self._shutdown_locked("dead_before_send")
                return False, "常驻 Worker 意外退出", False

            req_line = json.dumps(
                {
                    "cmd": "predict",
                    "input_gbk": wsl_input_gbk,
                    "out_dir": wsl_pred_dir,
                    "prefix": "phold",
                    "threads": max(1, int(threads)),
                    "batch_size": max(1, int(batch_size)),
                    "mask_threshold": float(mask_threshold),
                },
                ensure_ascii=False,
            )
            t0 = time.perf_counter()
            try:
                proc.stdin.write(req_line + "\n")
                proc.stdin.flush()
            except Exception as exc:
                self._shutdown_locked("stdin_write_error")
                return False, f"向常驻 Worker 发送推理请求失败: {exc}", reused

            resp = self._read_json_response(proc, timeout_sec=_DEFAULT_PREDICT_TIMEOUT_SEC, on_log=on_log)
            if not resp:
                self._shutdown_locked("predict_timeout_or_eof")
                return False, "常驻 Worker 推理超时或连接断开", reused
            if not resp.get("ok"):
                err_txt = str(resp.get("error") or "未知推理错误")
                return False, err_txt, reused

            elapsed = float(resp.get("elapsed_sec") or round(time.perf_counter() - t0, 2))
            mode_tag = "复用显存常驻权重" if reused else "首次加载并驻留显存"
            return True, f"ProstT5 3Di 预测完成 ({mode_tag}, 耗时 {elapsed:.2f}s)", reused

    def _shutdown_locked(self, reason: str) -> None:
        proc = self._proc
        self._proc = None
        self._distro = ""
        self._wsl_db = ""
        self._device_name = ""
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                try:
                    proc.stdin.write('{"cmd":"shutdown"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
                except Exception as write_exc:
                    logger.debug("写入 Phold Worker shutdown 指令异常 (%s): %s", reason, write_exc)
                try:
                    proc.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
        except Exception as exc:
            logger.debug("关闭常驻 Phold Worker 异常 (%s): %s", reason, exc)
        else:
            logger.info("已释放 Phold 常驻 GPU Worker 显存 (reason=%s)", reason)

    def shutdown(self, reason: str = "manual") -> None:
        with self._lock:
            self._shutdown_locked(reason)


_worker_client = PholdGpuWorkerClient()


def predict_with_resident_worker(
    *,
    distro: str,
    wsl_db: str,
    wsl_input_gbk: str,
    wsl_pred_dir: str,
    threads: int,
    batch_size: int = 8,
    mask_threshold: float = 25.0,
    on_log: Optional[Callable[[str], None]] = None,
) -> Tuple[bool, str, bool]:
    return _worker_client.predict(
        distro=distro,
        wsl_db=wsl_db,
        wsl_input_gbk=wsl_input_gbk,
        wsl_pred_dir=wsl_pred_dir,
        threads=threads,
        batch_size=batch_size,
        mask_threshold=mask_threshold,
        on_log=on_log,
    )


def release_phold_gpu_worker(reason: str = "queue_idle") -> None:
    _worker_client.shutdown(reason=reason)


register_gpu_owner("annotation_phold", lambda: release_phold_gpu_worker("gpu_preempted"))
atexit.register(release_phold_gpu_worker, "process_exit")
