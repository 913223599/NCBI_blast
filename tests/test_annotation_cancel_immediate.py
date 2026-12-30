# -*- coding: utf-8 -*-
"""
基因组注释中途停止/取消任务即时终止全链路离线单元测试 (TDD)

覆盖：
1. 公共可取消进程控制原语 (CancellationToken + run_cancellable_subprocess + run_blast_cli) 即时终止慢速子进程；
2. CommandRunner 异步执行在 terminate() / cancel_event 下秒级退出并触发进程树/WSL 进程组清理；
3. PholdGpuWorkerClient 在 predict 推理阻塞期间响应取消无死锁，且 PholdEngine 绝不回退执行 phold run；
4. AnnotationPipeline 各阶段（主引擎/同源/安全审计/CheckV）中途取消绝不降级、不继续下游子库、不覆写 failed/completed；
5. AnnotationDB 终态守卫保护 cancelled 不被迟到回写覆盖；
6. AnnotationManager + AnnotationQueue + FastAPI 路由端到端：运行中任务被取消后秒级释放队列并自动调度下一任务。
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytestmark = pytest.mark.offline


def test_cancellable_subprocess_and_blast_cli_kill_slow_process_immediately(tmp_path: Path) -> None:
    """触发 cancel_event 后，慢速原生子进程须在短时间内被强杀并抛 TaskCancelledError，且不触发 WSL 回退。"""
    from src.core.bio_runtime.blast_runner import run_blast_cli
    from src.core.bio_runtime.process_control import (
        CancellationToken,
        TaskCancelledError,
        run_cancellable_subprocess,
    )

    token = CancellationToken()

    def _trigger_cancel() -> None:
        time.sleep(0.15)
        token.cancel()

    t = threading.Thread(target=_trigger_cancel, daemon=True)
    t.start()
    t0 = time.perf_counter()
    with pytest.raises(TaskCancelledError):
        run_cancellable_subprocess(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=tmp_path,
            timeout=30.0,
            cancel_event=token.event,
            cancel_token=token,
        )
    elapsed = time.perf_counter() - t0
    t.join(timeout=2.0)
    assert elapsed < 3.0, f"取消响应过慢: {elapsed:.2f}s"

    # 验证 run_blast_cli 透传 cancel_event：取消时立刻抛 TaskCancelledError 且绝不触发 WSL 回退
    ev2 = threading.Event()
    t2 = threading.Thread(target=lambda: (time.sleep(0.15), ev2.set()), daemon=True)
    t2.start()
    t0 = time.perf_counter()
    with patch("src.core.bio_runtime.blast_runner.wsl_is_available", return_value=True) as mock_wsl:
        with pytest.raises(TaskCancelledError):
            run_blast_cli(
                sys.executable,
                ["-c", "import time; time.sleep(30)"],
                cwd=tmp_path,
                timeout=30.0,
                wsl_fallback_cmd=["echo", "should_not_run"],
                cancel_event=ev2,
            )
        mock_wsl.assert_not_called()
    elapsed2 = time.perf_counter() - t0
    t2.join(timeout=2.0)
    assert elapsed2 < 3.0, f"run_blast_cli 取消响应过慢: {elapsed2:.2f}s"


def test_command_runner_terminates_running_process_immediately_and_cleans_wsl_pgid(
    tmp_path: Path,
) -> None:
    """CommandRunner 在原生模式与 WSL 模式下响应 terminate() / cancel_event 须立即退出并触发进程组销毁。"""
    from src.assembly.engine.runner import CommandRunner
    from src.core.bio_runtime.process_control import TaskCancelledError

    async def _run_native_cancel() -> None:
        cancel_ev = threading.Event()
        runner = CommandRunner("SlowNative", is_wsl=False, cancel_event=cancel_ev)

        async def _abort_soon() -> None:
            await asyncio.sleep(0.15)
            runner.terminate()

        killer = asyncio.create_task(_abort_soon())
        t0 = time.perf_counter()
        rc = await runner.run_command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=tmp_path,
            timeout=30.0,
        )
        elapsed = time.perf_counter() - t0
        await killer
        assert rc == -99
        assert runner.is_aborted is True
        assert elapsed < 3.0, f"CommandRunner terminate 响应过慢: {elapsed:.2f}s"

        # 验证 raise_on_cancel=True 模式
        cancel_ev2 = threading.Event()
        runner2 = CommandRunner("SlowNativeRaise", is_wsl=False, cancel_event=cancel_ev2)

        async def _set_event_soon() -> None:
            await asyncio.sleep(0.15)
            cancel_ev2.set()

        setter = asyncio.create_task(_set_event_soon())
        t0 = time.perf_counter()
        with pytest.raises(TaskCancelledError):
            await runner2.run_command(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=tmp_path,
                timeout=30.0,
                raise_on_cancel=True,
            )
        elapsed2 = time.perf_counter() - t0
        await setter
        assert elapsed2 < 3.0

    asyncio.run(_run_native_cancel())

    # 验证 WSL 模式下通过 setsid 写入 PGID，且 terminate() 触发 kill_wsl_process_group
    wsl_kills: List[Dict[str, Any]] = []

    def _fake_kill_wsl(distro: str, pgid_file: Path | None = None, pid: int | None = None) -> None:
        wsl_kills.append({"distro": distro, "pgid_file": pgid_file, "pid": pid})

    async def _run_wsl_cancel() -> None:
        runner = CommandRunner("SlowWsl", is_wsl=True)
        real_exec = asyncio.create_subprocess_exec
        captured_cmds: List[tuple[Any, ...]] = []

        async def _fake_exec(*args: Any, **kwargs: Any) -> Any:
            captured_cmds.append(args)
            # 用本机慢速 Python 进程代替真实 wsl.exe，验证 setsid 命令构建与 PGID 清理逻辑
            return await real_exec(
                sys.executable,
                "-c",
                "import sys, time; sys.stdin.read(); time.sleep(30)",
                stdin=kwargs.get("stdin"),
                stdout=kwargs.get("stdout"),
                stderr=kwargs.get("stderr"),
            )

        with (
            patch("src.assembly.env.wsl_manager.WSLManager.get_best_distro", return_value="Ubuntu"),
            patch("src.assembly.env.wsl_manager.WSLManager.to_wsl_path", side_effect=lambda p: f"/mnt/mock/{Path(p).name}"),
            patch("src.assembly.engine.runner.kill_wsl_process_group", side_effect=_fake_kill_wsl),
            patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
        ):
            async def _abort_soon() -> None:
                await asyncio.sleep(0.15)
                runner.terminate()

            killer = asyncio.create_task(_abort_soon())
            t0 = time.perf_counter()
            rc = await runner.run_command(["pharokka.py", "-i", "in.fa"], timeout=30.0)
            elapsed = time.perf_counter() - t0
            await killer

        assert rc == -99
        assert elapsed < 3.0
        assert captured_cmds and "setsid" in captured_cmds[0]
        assert len(wsl_kills) >= 1
        assert wsl_kills[0]["distro"] == "Ubuntu"
        assert wsl_kills[0]["pgid_file"] is not None

    asyncio.run(_run_wsl_cancel())


def _make_slow_predict_worker_script(path: Path) -> Path:
    """构造带 pid 上报且 predict 阻塞 30 秒的本地桩 Worker，测试推理中途取消无死锁。"""
    script = """\
import json
import os
import sys
import time

MARKER = "__PHOLD_WORKER_JSON__:"

def emit(obj):
    sys.stdout.write(MARKER + json.dumps(obj) + "\\n")
    sys.stdout.flush()

emit({"event": "ready", "device": "MockGPU", "use_cpu": False, "load_sec": 0.01, "pid": os.getpid()})

for line in sys.stdin:
    raw = line.strip()
    if not raw:
        continue
    req = json.loads(raw)
    cmd = req.get("cmd")
    if cmd == "ping":
        emit({"ok": True, "event": "pong"})
    elif cmd == "shutdown":
        emit({"ok": True, "event": "bye"})
        break
    elif cmd == "predict":
        sys.stdout.write("ProstT5 predicting...\\n")
        sys.stdout.flush()
        time.sleep(30)
        emit({"ok": True, "elapsed_sec": 30.0})
"""
    path.write_text(script, encoding="utf-8")
    return path


def test_phold_worker_cancel_during_predict_is_deadlock_free_and_no_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phold 常驻 Worker 推理中途取消必须无死锁立即杀进程，且 PholdEngine 绝不回退执行单次 phold run。"""
    import subprocess

    from src.analysis.annotation.engines import phold_worker_client as pwc
    from src.analysis.annotation.engines.phold_engine import PholdEngine
    from src.analysis.annotation.types import FeatureItem
    from src.core.bio_runtime.process_control import CancellationToken, TaskCancelledError

    fake_script = _make_slow_predict_worker_script(tmp_path / "slow_phold_worker.py")
    client = pwc.PholdGpuWorkerClient(idle_timeout_sec=30.0, keepalive_interval_sec=5.0)
    real_popen = subprocess.Popen

    def _mock_popen(cmd: list[str], **kwargs: Any) -> Any:
        if any("phold_resident_worker.py" in str(arg) for arg in cmd):
            return real_popen([sys.executable, "-u", str(fake_script)], **kwargs)
        return real_popen(cmd, **kwargs)

    monkeypatch.setattr(pwc.subprocess, "Popen", _mock_popen)
    monkeypatch.setattr(client, "_resolve_wsl_phold_python", lambda _distro: sys.executable)
    monkeypatch.setattr(pwc, "to_wsl_path", lambda p: str(p))
    monkeypatch.setattr(pwc, "acquire_gpu_owner", lambda _owner: None)
    # 本地进程模式下跳过真实 wsl kill 命令调用，改为验证被正确触发
    wsl_pid_kills: List[int | None] = []
    monkeypatch.setattr(
        pwc,
        "kill_wsl_process_group",
        lambda distro, pgid_file=None, pid=None: wsl_pid_kills.append(pid),
    )

    cancel_ev = threading.Event()
    logs: List[str] = []

    def _abort_when_predicting() -> None:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if any("predicting" in line for line in logs):
                break
            time.sleep(0.05)
        cancel_ev.set()
        client.abort_active_prediction("test_cancel")

    aborter = threading.Thread(target=_abort_when_predicting, daemon=True)
    aborter.start()
    t0 = time.perf_counter()
    try:
        with pytest.raises(TaskCancelledError):
            client.predict(
                distro="Ubuntu",
                wsl_db="/db/phold",
                wsl_input_gbk="/tmp/in.gbk",
                wsl_pred_dir="/tmp/pred",
                threads=2,
                on_log=logs.append,
                cancel_event=cancel_ev,
            )
    finally:
        aborter.join(timeout=3.0)
        client.shutdown("test_cleanup")

    elapsed = time.perf_counter() - t0
    assert elapsed < 4.0, f"Phold Worker 中途取消过慢或疑似死锁: {elapsed:.2f}s"
    assert client.is_alive() is False
    assert any(pid is not None and pid > 0 for pid in wsl_pid_kills)

    # 验证 PholdEngine 在常驻 Worker 取消后绝不回退启动单次 phold run
    gbk_path = tmp_path / "in.gbk"
    seq_nt = "atg" + "gct" * 28 + "taa"
    gbk_path.write_text(
        "\n".join(
            [
                f"LOCUS       c1                       {len(seq_nt)} bp    DNA     linear   PHG 01-JAN-2026",
                "FEATURES             Location/Qualifiers",
                "     CDS             1..90",
                '                     /locus_tag="CDS_1"',
                '                     /product="hypothetical protein"',
                f'                     /translation="M{"A" * 28}"',
                "ORIGIN",
                f"        1 {seq_nt[:60]}",
                f"       61 {seq_nt[60:]}",
                "//",
                "",
            ]
        ),
        encoding="utf-8",
    )
    feat = FeatureItem(
        id="CDS_1",
        locus_tag="CDS_1",
        contig_id="c1",
        feature_type="CDS",
        start=1,
        end=90,
        strand="+",
        length_bp=90,
        product="hypothetical protein",
    )
    engine = PholdEngine()
    token = CancellationToken()
    engine.bind_cancellation(token)
    fake_runner = MagicMock()
    fake_runner.run_command = AsyncMock(return_value=0)

    def _cancel_inside_predict(**kwargs: Any) -> Any:
        token.cancel()
        raise TaskCancelledError("用户取消")

    with (
        patch.object(engine, "_cleanup_gpu_memory"),
        patch.object(engine, "_probe_wsl_gpu_runtime", AsyncMock(return_value={"ok": True, "kernel_ok": True})),
        patch("src.assembly.engine.runner.CommandRunner", return_value=fake_runner),
        patch("src.assembly.env.wsl_manager.WSLManager.ensure_project_link"),
        patch("src.assembly.env.wsl_manager.WSLManager.compute_wsl_thread_budget", AsyncMock(return_value=4)),
        patch("src.assembly.env.wsl_manager.WSLManager.resolve_wsl_db_dir", AsyncMock(return_value=("/db/phold", "drvfs"))),
        patch("src.assembly.env.wsl_manager.WSLManager.to_wsl_path", side_effect=lambda p: p),
        patch("src.assembly.env.wsl_manager.WSLManager.run_wsl_bash_b64", AsyncMock(return_value=SimpleNamespace(returncode=0, stdout="", stderr=""))),
        patch("src.assembly.env.wsl_manager.WSLManager.cleanup_wsl_scratch_dir", AsyncMock()),
        patch("src.workbench.models.tool_config.ToolConfig.get_db_dir", return_value=tmp_path),
        patch("src.analysis.annotation.engines.phold_engine.predict_with_resident_worker", side_effect=_cancel_inside_predict),
    ):
        with pytest.raises(TaskCancelledError):
            asyncio.run(engine.complement_from_gbk([feat], gbk_path, tmp_path / "phold_work", 4))

    fake_runner.run_command.assert_not_called()


def test_pipeline_cancel_in_stage1_does_not_fallback_or_mark_failed_and_db_guards_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """阶段 1 主引擎运行中被取消时，严禁降级 BuiltinEngine、严禁 mark_failed/mark_completed，且 DB 锁定 cancelled。"""
    from src.analysis.annotation import pipeline as pipeline_mod
    from src.analysis.annotation.db import AnnotationDB
    from src.analysis.annotation.pipeline import AnnotationPipeline
    from src.analysis.annotation.types import AnnotationRunRequest
    from src.core.bio_runtime.process_control import TaskCancelledError

    test_db = AnnotationDB(tmp_path / "anno_cancel.db")
    test_db.create_task("ANNO_C1", "CancelStage1", "PHAGE", "pharokka", status="running")

    # 1. 验证 DB 终态锁定：mark_cancelled 后不得被 mark_completed/mark_failed/update_progress 覆盖
    test_db.create_task("ANNO_DB_LOCK", "Lock", "PHAGE", "auto", status="running")
    test_db.mark_cancelled("ANNO_DB_LOCK")
    test_db.mark_completed("ANNO_DB_LOCK", {"cds_count": 10}, {"gbk": "a.gbk"})
    test_db.mark_failed("ANNO_DB_LOCK", "late error")
    test_db.update_progress("ANNO_DB_LOCK", 90, "late step", status="running")
    locked = test_db.get_task("ANNO_DB_LOCK")
    assert locked is not None
    assert locked["status"] == "cancelled"

    events: List[tuple[str, Any]] = []
    monkeypatch.setattr(pipeline_mod, "annotation_db", test_db)
    monkeypatch.setattr(pipeline_mod.broadcaster, "broadcast_sync", lambda ev, data: events.append((ev, data)))

    builtin_called = {"called": False}

    class _FakeSlowPharokka:
        unavailable_reason = None

        def __init__(self) -> None:
            self._token = None

        def bind_cancellation(self, token: Any) -> None:
            self._token = token

        async def is_available(self) -> bool:
            return True

        async def run(self, **kwargs: Any) -> Any:
            assert self._token is not None
            for _ in range(100):
                if self._token.is_set():
                    raise TaskCancelledError("pharokka cancelled")
                await asyncio.sleep(0.02)
            return [], {}

    class _ForbiddenBuiltin:
        async def is_available(self) -> bool:
            return True

        async def run(self, **kwargs: Any) -> Any:
            builtin_called["called"] = True
            return [], {}

    monkeypatch.setattr(pipeline_mod, "PharokkaEngine", _FakeSlowPharokka)
    monkeypatch.setattr(pipeline_mod, "BuiltinEngine", _ForbiddenBuiltin)

    pipe = AnnotationPipeline("ANNO_C1", tmp_path / "work_c1")
    req = AnnotationRunRequest(
        fasta_content=">p1\n" + ("ATG" + "GCT" * 40 + "TAA") + "\n",
        sample_type="PHAGE",
        engine="pharokka",
        min_contig_len=50,
    )

    async def _run() -> Dict[str, Any]:
        task = asyncio.create_task(pipe.execute(req))
        await asyncio.sleep(0.08)
        pipe.cancel()
        return await asyncio.wait_for(task, timeout=2.0)

    res = asyncio.run(_run())
    assert res["status"] == "cancelled"
    assert builtin_called["called"] is False
    row = test_db.get_task("ANNO_C1")
    assert row is not None and row["status"] == "cancelled"
    event_names = [ev for ev, _ in events]
    assert "annotation_error" not in event_names
    assert "annotation_completed" not in event_names


def test_manager_and_queue_cancel_running_task_releases_worker_for_next_task(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """运行中任务被取消后须立即退出并释放串行队列，自动调度执行下一个排队任务。"""
    from src.analysis.annotation import manager as manager_mod
    from src.analysis.annotation import pipeline as pipeline_mod
    from src.analysis.annotation import queue as queue_mod
    from src.analysis.annotation.db import AnnotationDB
    from src.analysis.annotation.manager import AnnotationManager
    from src.analysis.annotation.queue import AnnotationQueue
    from src.analysis.annotation.types import AnnotationRunRequest
    from src.core.bio_runtime.process_control import TaskCancelledError

    test_db = AnnotationDB(tmp_path / "anno_e2e_cancel.db")
    isolated_q = object.__new__(AnnotationQueue)
    isolated_q._init_base_state()

    monkeypatch.setattr(manager_mod, "annotation_db", test_db)
    monkeypatch.setattr(manager_mod, "annotation_queue", isolated_q)
    monkeypatch.setattr(queue_mod, "annotation_db", test_db)
    monkeypatch.setattr(pipeline_mod, "annotation_db", test_db)
    monkeypatch.setattr(manager_mod.broadcaster, "broadcast_sync", lambda *a, **kw: None)
    monkeypatch.setattr(queue_mod.broadcaster, "broadcast_sync", lambda *a, **kw: None)
    monkeypatch.setattr(pipeline_mod.broadcaster, "broadcast_sync", lambda *a, **kw: None)
    monkeypatch.setattr(queue_mod, "release_phold_gpu_worker", lambda reason="": None)
    monkeypatch.setattr(isolated_q, "release_gpu_memory", lambda: None)

    started_t1 = asyncio.Event()
    t2_completed = asyncio.Event()

    mgr = object.__new__(AnnotationManager)
    mgr.root_dir = tmp_path
    mgr.results_dir = tmp_path / "results" / "annotations"
    mgr.results_dir.mkdir(parents=True, exist_ok=True)
    mgr._active_pipelines = {}
    mgr._active_tasks = {}
    mgr._initialized = True

    orig_init = pipeline_mod.AnnotationPipeline.__init__

    async def _fake_execute(self: Any, req: AnnotationRunRequest) -> Dict[str, Any]:
        if req.task_name == "Task_Slow_1":
            started_t1.set()
            try:
                while not self.cancel_event.is_set():
                    await asyncio.sleep(0.02)
                raise TaskCancelledError("cancelled")
            except TaskCancelledError:
                return self._handle_cancelled("任务已被用户取消")
        test_db.mark_completed(self.task_id, {"cds_count": 1}, {})
        t2_completed.set()
        return {"task_id": self.task_id, "status": "completed"}

    monkeypatch.setattr(pipeline_mod.AnnotationPipeline, "__init__", orig_init)
    monkeypatch.setattr(pipeline_mod.AnnotationPipeline, "execute", _fake_execute)

    async def _run() -> None:
        await isolated_q.start_workers(mgr.execute_pipeline_task)
        try:
            r1 = await mgr.submit_task(
                AnnotationRunRequest(
                    task_name="Task_Slow_1",
                    fasta_content=">s1\n" + "ATG" * 40 + "\n",
                    sample_type="PHAGE",
                    engine="builtin",
                )
            )
            r2 = await mgr.submit_task(
                AnnotationRunRequest(
                    task_name="Task_Fast_2",
                    fasta_content=">s2\n" + "ATG" * 40 + "\n",
                    sample_type="PHAGE",
                    engine="builtin",
                )
            )
            await asyncio.wait_for(started_t1.wait(), timeout=5.0)

            t0 = time.perf_counter()
            ok = await mgr.cancel_task_async(r1["task_id"])
            assert ok is True

            await asyncio.wait_for(t2_completed.wait(), timeout=5.0)
            elapsed = time.perf_counter() - t0
            assert elapsed < 3.0, f"取消 T1 后队列释放过慢: {elapsed:.2f}s"

            # 等待串行队列 worker_loop 执行完 T2 的 finally 释放槽位
            for _ in range(50):
                if isolated_q.current_task_id is None:
                    break
                await asyncio.sleep(0.02)

            row1 = test_db.get_task(r1["task_id"])
            row2 = test_db.get_task(r2["task_id"])
            assert row1 is not None and row1["status"] == "cancelled"
            assert row2 is not None and row2["status"] == "completed"
            assert isolated_q.current_task_id is None
            assert r1["task_id"] not in mgr._active_pipelines
        finally:
            await isolated_q.stop_workers()

    asyncio.run(_run())


def test_homology_safety_and_checkv_abort_downstream_dbs_on_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """阶段 2 同源打捞、阶段 6 安全审计与阶段 6.5 CheckV 取消后须立即抛 TaskCancelledError 且不执行后续数据库。"""
    from src.analysis.annotation.deep_audit import DeepSafetyAuditor
    from src.analysis.annotation.functional_assigner import FunctionalAssigner
    from src.core.bio_runtime.process_control import TaskCancelledError
    from src.core.bio_services.checkv_service import run_checkv_quality
    from src.workbench.models.tool_config import ToolConfig

    db_root = tmp_path / "db"
    ps_dir = db_root / "phagescope"
    sp_dir = db_root / "swissprot"
    cdd_dir = db_root / "cdd_pfam"
    card_dir = db_root / "card"
    vfdb_dir = db_root / "vfdb"
    for d, marker in (
        (ps_dir, "phagescope_proteins.pin"),
        (sp_dir, "swissprot.pin"),
        (cdd_dir, "cdd_pfam.pal"),
        (card_dir, "card_protein.pin"),
        (vfdb_dir, "vfdb.pin"),
    ):
        d.mkdir(parents=True, exist_ok=True)
        (d / marker).write_bytes(b"stub")

    mapping = {
        "phagescope": ps_dir,
        "swissprot": sp_dir,
        "cdd_pfam": cdd_dir,
        "card": card_dir,
        "vfdb": vfdb_dir,
    }
    monkeypatch.setattr(ToolConfig, "get_db_dir", staticmethod(lambda name: mapping.get(name, db_root / name)))
    monkeypatch.setattr(ToolConfig, "resolve_bio_tool", staticmethod(lambda _name: "/usr/bin/blastp"))

    query_faa = tmp_path / "q.faa"
    query_faa.write_text(">CDS_1\nMKKK\n", encoding="utf-8")
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 1. FunctionalAssigner：在 PhageScope 后被取消，严禁继续执行 Swiss-Prot 与 CDD/Pfam
    assigner = FunctionalAssigner(root_dir=tmp_path)
    assigner.phagescope_dir = ps_dir
    assigner.meta_protein_dir = ps_dir / "metadata" / "annotated_protein"
    ev_homo = threading.Event()
    called_dbs: List[str] = []

    def _fake_blast_query(
        q: Path, db_dir: Path, db_name: str, out_tsv: Path, threads: int, evalue: float, **kwargs: Any
    ) -> bool:
        called_dbs.append(db_name)
        ev_homo.set()
        raise TaskCancelledError("homology cancelled")

    monkeypatch.setattr(assigner, "_run_blastp_query", _fake_blast_query)
    with pytest.raises(TaskCancelledError):
        assigner.run_blastp_annotation(query_faa, work_dir, threads=2, cancel_event=ev_homo)
    assert called_dbs == ["phagescope_proteins"]

    # 2. DeepSafetyAuditor：在 PhageScope 安全库扫描期间被取消，严禁继续扫 CARD / VFDB / DefenseFinder
    auditor = DeepSafetyAuditor(root_dir=tmp_path)
    ev_safe = threading.Event()
    safe_dbs: List[str] = []

    def _fake_local_blastp(
        blastp_bin: str, q: Path, db_dir: Path, db_name: str, out_file: Path, threads: int, **kwargs: Any
    ) -> bool:
        safe_dbs.append(db_name)
        ev_safe.set()
        raise TaskCancelledError("safety cancelled")

    monkeypatch.setattr(auditor, "_run_local_blastp", _fake_local_blastp)
    with pytest.raises(TaskCancelledError):
        auditor.run_safety_audit(query_faa, work_dir, threads=2, enable_defense_scan=True, cancel_event=ev_safe)
    assert safe_dbs == ["phagescope_proteins"]

    # 3. CheckV：已取消事件传入时立即抛出 TaskCancelledError，不拉起 WSL
    fasta = tmp_path / "in.fasta"
    fasta.write_text(">c1\nATGAAATTTCCCGGG\n", encoding="utf-8")
    ev_cv = threading.Event()
    ev_cv.set()
    with pytest.raises(TaskCancelledError):
        run_checkv_quality(fasta, work_dir / "cv", threads=2, use_cache=False, cancel_event=ev_cv)


def test_manager_execute_pipeline_skips_if_cancelled_in_dequeue_race_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """出队竞态窗口：任务在进入 _active_pipelines 前被取消，execute_pipeline_task 须立即跳过不启动流水线。"""
    from src.analysis.annotation import manager as manager_mod
    from src.analysis.annotation import pipeline as pipeline_mod
    from src.analysis.annotation.db import AnnotationDB
    from src.analysis.annotation.manager import AnnotationManager
    from src.analysis.annotation.queue import AnnotationQueue
    from src.analysis.annotation.types import AnnotationRunRequest

    test_db = AnnotationDB(tmp_path / "anno_race.db")
    test_db.create_task("ANNO_RACE", "RaceTask", "PHAGE", "builtin", status="running")

    isolated_q = object.__new__(AnnotationQueue)
    isolated_q._init_base_state()
    isolated_q._current_task_id = "ANNO_RACE"

    monkeypatch.setattr(manager_mod, "annotation_db", test_db)
    monkeypatch.setattr(manager_mod, "annotation_queue", isolated_q)
    monkeypatch.setattr(manager_mod.broadcaster, "broadcast_sync", lambda *a, **kw: None)

    executed = {"ran": False}

    async def _forbidden_execute(self: Any, req: AnnotationRunRequest) -> Dict[str, Any]:
        executed["ran"] = True
        return {}

    monkeypatch.setattr(pipeline_mod.AnnotationPipeline, "execute", _forbidden_execute)

    mgr = object.__new__(AnnotationManager)
    mgr.root_dir = tmp_path
    mgr.results_dir = tmp_path / "results" / "annotations"
    mgr.results_dir.mkdir(parents=True, exist_ok=True)
    mgr._active_pipelines = {}
    mgr._active_tasks = {}
    mgr._initialized = True

    assert mgr.cancel_task("ANNO_RACE") is True

    req = AnnotationRunRequest(
        task_name="RaceTask",
        fasta_content=">s1\n" + "ATG" * 30 + "\n",
        sample_type="PHAGE",
        engine="builtin",
    )
    asyncio.run(mgr.execute_pipeline_task({"task_id": "ANNO_RACE", "req": req}))
    assert executed["ran"] is False
    row = test_db.get_task("ANNO_RACE")
    assert row is not None and row["status"] == "cancelled"


def test_cancel_annotation_route_returns_standard_status_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 /api/analysis/annotation/{task_id}/cancel 异步路由返回标准 success + status 契约。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.backend.routes import annotation as route_mod

    fake_mgr = MagicMock()
    fake_mgr.cancel_task_async = AsyncMock(side_effect=[True, False])
    monkeypatch.setattr(route_mod, "get_annotation_manager", lambda: fake_mgr)

    app = FastAPI()
    app.include_router(route_mod.router, prefix="/api")
    client = TestClient(app)

    r_ok = client.post("/api/analysis/annotation/ANNO_ACTIVE/cancel")
    assert r_ok.status_code == 200
    assert r_ok.json()["success"] is True
    assert r_ok.json()["status"] == "cancelled"

    r_miss = client.post("/api/analysis/annotation/ANNO_MISSING/cancel")
    assert r_miss.status_code == 200
    assert r_miss.json()["success"] is False
    assert r_miss.json()["status"] == "not_found"
