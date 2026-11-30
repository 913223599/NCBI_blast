# -*- coding: utf-8 -*-
"""Phase 2 W2.2-QueueDB 离线回归测试：验证统一队列内核与 AssemblyDB 迁移继承 BaseTaskDB。"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import sqlite3
from typing import Any, Dict, List

import pytest

pytestmark = pytest.mark.offline


def test_assembly_db_inherits_base_task_db_and_dynamic_db_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 AssemblyDB 继承 BaseTaskDB，且类属性/实例属性 DB_PATH 动态绑定不被遮蔽。"""
    from src.core.assembly_db import AssemblyDB, assembly_db
    from src.core.task_db import BaseTaskDB

    assert issubclass(AssemblyDB, BaseTaskDB)
    assert isinstance(assembly_db, BaseTaskDB)

    db_file_1 = tmp_path / "asm_one.db"
    db_file_2 = tmp_path / "asm_two.db"
    monkeypatch.setattr(AssemblyDB, "DB_PATH", db_file_1)
    db = AssemblyDB()
    assert db.db_path == db_file_1
    assert db_file_1.is_file()

    # 未显式传参时，实例不得在 __dict__ 遮蔽类属性 DB_PATH
    monkeypatch.setattr(AssemblyDB, "DB_PATH", db_file_2)
    assert db.db_path == db_file_2
    db._init_db()
    assert db_file_2.is_file()

    # 单例实例 monkeypatch.setattr(assembly_db, "DB_PATH", ...) 必须生效且启用 WAL + 索引
    singleton_file = tmp_path / "nested" / "singleton_asm.db"
    monkeypatch.setattr(assembly_db, "DB_PATH", singleton_file)
    assembly_db._init_db()
    assert assembly_db.db_path == singleton_file
    assert singleton_file.is_file()

    with sqlite3.connect(singleton_file) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        indexes = {
            row[1]
            for row in conn.execute("PRAGMA index_list(assembly_tasks)").fetchall()
        }
    assert str(mode).lower() == "wal"
    assert "idx_assembly_status" in indexes
    assert "idx_assembly_created" in indexes


def test_assembly_db_schema_migration_deserialization_and_reset(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """验证旧表无损迁移、_deserialize_row 空值保持 None 与损坏 JSON 告警，以及 reset_interrupted_tasks。"""
    from src.core.assembly_db import AssemblyDB

    legacy_db_path = tmp_path / "legacy_asm.db"
    with sqlite3.connect(legacy_db_path) as conn:
        conn.execute(
            """
            CREATE TABLE assembly_tasks (
                id TEXT PRIMARY KEY,
                name TEXT,
                sample_id TEXT,
                tech TEXT,
                status TEXT,
                last_step TEXT,
                progress REAL DEFAULT 0.0,
                config TEXT,
                results TEXT,
                created_at REAL,
                updated_at REAL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO assembly_tasks
            (id, name, sample_id, tech, status, last_step, progress, config, results, created_at, updated_at)
            VALUES ('OLD_1', 'OldTask', 'S0', 'ILLUMINA', 'completed', 'DONE', 100.0, '', NULL, 1000.0, 1001.0)
            """
        )
        conn.execute(
            """
            INSERT INTO assembly_tasks
            (id, name, sample_id, tech, status, last_step, progress, config, results, created_at, updated_at)
            VALUES ('BAD_JSON', 'BadJson', 'S1', 'ILLUMINA', 'running', 'STEP', 25.0, '{broken', '{"ok":1}', 1002.0, 1003.0)
            """
        )
        conn.commit()

    db = AssemblyDB(legacy_db_path)
    with sqlite3.connect(legacy_db_path) as conn:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(assembly_tasks)").fetchall()]
    assert "sample_type" in cols
    assert "duration_seconds" in cols

    # 空字符串和 NULL 反序列化后必须保持为 None，不能误变为 {}
    old_row = db.get_task("OLD_1")
    assert old_row is not None
    assert old_row["config"] is None
    assert old_row["results"] is None

    # 损坏 JSON 必须记录 warning 而不是抛出异常
    with caplog.at_level(logging.WARNING):
        bad_row = db.get_task("BAD_JSON")
    assert bad_row is not None
    assert bad_row["config"] == "{broken"
    assert bad_row["results"] == {"ok": 1}
    assert any("JSON" in rec.message for rec in caplog.records)

    # 完整生命周期 + reset_interrupted_tasks
    db.create_task("T_PEND", "Pend", "S2", "PHAGE", "ILLUMINA", {"threads": 4})
    db.create_task("T_QUEUE", "Queue", "S3", "BACTERIA", "ONT", {})
    db.update_task_progress("T_QUEUE", "QUEUED", 0.0, "queued")
    db.create_task("T_KEEP", "Keep", "S4", "PHAGE", "ILLUMINA", {})
    db.update_task_progress("T_KEEP", "NGCS", 30.0, "running")

    assert len(db.get_queued_tasks()) == 2
    assert len(db.get_incomplete_tasks()) == 4

    reset_count = db.reset_interrupted_tasks(exclude_task_ids=["T_KEEP"])
    assert reset_count == 3

    assert db.get_task("OLD_1")["status"] == "completed"  # type: ignore[index]
    assert db.get_task("BAD_JSON")["status"] == "aborted"  # type: ignore[index]
    assert db.get_task("T_PEND")["status"] == "aborted"  # type: ignore[index]
    assert db.get_task("T_QUEUE")["status"] == "aborted"  # type: ignore[index]
    assert db.get_task("T_KEEP")["status"] == "running"  # type: ignore[index]

    db.update_task_metrics("T_KEEP", total_length=50000, contig_count=1, n50=50000, gc_content=48.5)
    db.finalize_task("T_KEEP", "completed", {"total_length": 50000})
    hist = db.get_history(limit=10)
    keep_hist = next(item for item in hist if item["id"] == "T_KEEP")
    assert keep_hist["status"] == "completed"
    assert keep_hist["progress"] == 100.0
    assert keep_hist["results"] == {"total_length": 50000}
    assert keep_hist["duration_seconds"] is not None

    db.delete_task("T_KEEP")
    assert db.get_task("T_KEEP") is None


def test_persistent_queue_start_uses_assembly_db_reset_and_gpu_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 PersistentAssemblyQueue 通过 assembly_db.reset_interrupted_tasks() 自愈并触发 GPU 显存回收。"""
    from src.backend.utils import persistent_queue as pq_mod
    from src.core.assembly_db import AssemblyDB
    from src.core import serial_queue as sq_mod

    db_file = tmp_path / "pq_test.db"
    monkeypatch.setattr(AssemblyDB, "DB_PATH", db_file)
    db = AssemblyDB()
    monkeypatch.setattr(pq_mod, "assembly_db", db)

    async def _noop_broadcast(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(pq_mod.broadcaster, "broadcast", _noop_broadcast)

    gpu_cleanup_calls = 0

    def _spy_gpu_cleanup() -> None:
        nonlocal gpu_cleanup_calls
        gpu_cleanup_calls += 1

    monkeypatch.setattr(sq_mod, "release_gpu_memory", _spy_gpu_cleanup)

    reset_calls: List[Any] = []
    orig_reset = db.reset_interrupted_tasks

    def _spy_reset(exclude_task_ids: Any = None) -> int:
        reset_calls.append(exclude_task_ids)
        return orig_reset(exclude_task_ids=exclude_task_ids)

    monkeypatch.setattr(db, "reset_interrupted_tasks", _spy_reset)

    db.create_task("ZOMBIE_1", "Zombie", "S1", "PHAGE", "ILLUMINA", {})
    db.update_task_progress("ZOMBIE_1", "STEP", 10.0, "running")

    q = pq_mod.PersistentAssemblyQueue.__new__(pq_mod.PersistentAssemblyQueue)
    q._queue = None
    q._worker_task = None
    q._processor = None
    q._is_running = False
    q._queued_ids = set()
    q._paused = False
    q._resume_event = None
    q._new_task_event = None
    q._current_task_id = None

    done_evt = asyncio.Event()
    executed: List[str] = []

    async def _proc(payload: Dict[str, Any]) -> None:
        executed.append(str(payload["task_id"]))
        db.update_task_progress(str(payload["task_id"]), "COMPLETED", 100.0, "completed")
        done_evt.set()

    async def _scenario() -> None:
        await q.start_workers(_proc)
        try:
            db.create_task("LIVE_1", "LiveTask", "S2", "PHAGE", "ILLUMINA", {})
            await q.add_task({"task_id": "LIVE_1", "name": "LiveTask"})
            await asyncio.wait_for(done_evt.wait(), timeout=2.0)
            # 等待 worker finally 清理完成
            await asyncio.sleep(0.05)
        finally:
            if q._worker_task is not None:
                q._worker_task.cancel()
                await asyncio.gather(q._worker_task, return_exceptions=True)

    asyncio.run(_scenario())

    assert len(reset_calls) == 1
    assert db.get_task("ZOMBIE_1")["status"] == "aborted"  # type: ignore[index]
    assert executed == ["LIVE_1"]
    assert gpu_cleanup_calls >= 2


def test_unified_queue_base_hierarchy_and_loop_switch_healing(tmp_path: Path) -> None:
    """验证 BaseAsyncTaskQueue 与 BasePausableSerialQueue 同源基座、跨事件循环自愈与引用保持。"""
    from src.analysis.annotation.queue import AnnotationQueue
    from src.analysis.phage_finder.queue import PhageDiscoveryQueue
    from src.analysis.phage_structure.queue import PhageStructureQueue
    from src.backend.utils.persistent_queue import PersistentAssemblyQueue
    from src.core.serial_queue import (
        BaseAsyncTaskQueue,
        BasePausableSerialQueue,
        UnifiedSerialQueueMixin,
        UnifiedTaskQueueBase,
    )

    assert UnifiedSerialQueueMixin is UnifiedTaskQueueBase
    assert issubclass(BaseAsyncTaskQueue, UnifiedTaskQueueBase)
    assert issubclass(BasePausableSerialQueue, UnifiedTaskQueueBase)
    assert issubclass(PhageDiscoveryQueue, UnifiedTaskQueueBase)
    assert issubclass(PhageStructureQueue, UnifiedTaskQueueBase)
    assert issubclass(AnnotationQueue, UnifiedTaskQueueBase)
    assert issubclass(PersistentAssemblyQueue, UnifiedTaskQueueBase)

    class _DummyAsync(BaseAsyncTaskQueue):
        async def _broadcast_snapshot(self) -> None:
            return None

    class _DummyPausable(BasePausableSerialQueue):
        def __init__(self) -> None:
            self._init_base_state()
            self.seen: List[str] = []

        async def _broadcast_status(self) -> None:
            return None

    aq = _DummyAsync(max_workers=1)
    seen_async: List[str] = []

    async def _run_async_round(tid: str) -> None:
        done = asyncio.Event()

        async def _exec(task_id: str, _req: Any, _ctx: Any) -> None:
            seen_async.append(task_id)
            done.set()

        aq.set_executor(_exec)
        await aq.start()
        await aq.enqueue(tid, None, {})
        await asyncio.wait_for(done.wait(), timeout=2.0)
        for w in aq._workers:
            w.cancel()
        await asyncio.gather(*aq._workers, return_exceptions=True)

    # 连续两次独立 asyncio.run 模拟不同事件循环重启
    asyncio.run(_run_async_round("round_1"))
    asyncio.run(_run_async_round("round_2"))
    assert seen_async == ["round_1", "round_2"]

    pq = _DummyPausable()
    initial_ref = pq._queue

    async def _run_pausable_round(tid: str) -> None:
        done = asyncio.Event()

        async def _proc(payload: Dict[str, Any]) -> None:
            pq.seen.append(str(payload["task_id"]))
            done.set()

        await pq.start_workers(_proc)
        assert pq._queue is initial_ref
        await pq._enqueue_payload({"task_id": tid})
        await asyncio.wait_for(done.wait(), timeout=2.0)
        if pq._worker_task is not None:
            pq._worker_task.cancel()
            await asyncio.gather(pq._worker_task, return_exceptions=True)

    asyncio.run(_run_pausable_round("p_round_1"))
    asyncio.run(_run_pausable_round("p_round_2"))
    assert pq.seen == ["p_round_1", "p_round_2"]
    assert pq._queue is initial_ref


def test_four_workbench_queue_snapshots_unified_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证四套工作台快照在完全保留原有契约字段的前提下，补齐统一语义等价字段。"""
    from src.analysis.annotation.db import AnnotationDB
    from src.analysis.annotation import queue as anno_q_mod
    from src.analysis.phage_finder.db import PhageDiscoveryDB
    from src.analysis.phage_finder.queue import PhageDiscoveryQueue
    from src.analysis.phage_structure.db import PhageStructureDB
    from src.analysis.phage_structure.queue import PhageStructureQueue
    from src.backend.utils import persistent_queue as pq_mod
    from src.core.assembly_db import AssemblyDB

    # 1. PhageDiscoveryQueue
    finder_db = PhageDiscoveryDB(tmp_path / "f.db")
    finder_db.create_task("FD1", "FinderOne", "m1", "V4.2", "cpu", True, status="running")
    finder_db.create_task("FD2", "FinderTwo", "m1", "V4.2", "cpu", False, status="queued")
    fq = PhageDiscoveryQueue(max_workers=1, db=finder_db)
    fq.running_ids = ["FD1"]
    fq.queued_ids = ["FD2"]
    f_snap = fq.get_queue_snapshot()
    assert f_snap["running"] == ["FD1"]
    assert f_snap["queued"] == ["FD2"]
    assert f_snap["running_count"] == 1
    assert f_snap["queued_count"] == 1
    assert f_snap["waiting_count"] == 1
    assert f_snap["is_busy"] is True
    assert f_snap["is_paused"] is False
    assert f_snap["paused"] is False
    assert f_snap["current_task_id"] == "FD1"
    assert f_snap["current_task"]["task_id"] == "FD1"
    assert f_snap["running_task"]["task_id"] == "FD1"

    # 2. PhageStructureQueue
    struct_db = PhageStructureDB(tmp_path / "s.db")
    struct_db.create_task("PS1", "StructOne", "paste", status="queued")
    sq = PhageStructureQueue(max_workers=1, db=struct_db)
    sq.queued_ids = ["PS1"]
    s_snap = sq.get_queue_snapshot()
    assert s_snap["queued"] == ["PS1"]
    assert s_snap["waiting_count"] == 1
    assert s_snap["waiting_tasks"][0]["source_mode"] == "paste"
    assert s_snap["is_paused"] is False
    assert s_snap["current_task_id"] is None

    # 3. AnnotationQueue
    anno_db = AnnotationDB(str(tmp_path / "a.db"))
    anno_db.create_task("AN1", "AnnoRun", "PHAGE", "auto", status="running")
    anno_db.create_task("AN2", "AnnoWait", "BACTERIA", "prokka", status="queued")
    monkeypatch.setattr(anno_q_mod, "annotation_db", anno_db)
    aq = anno_q_mod.AnnotationQueue.__new__(anno_q_mod.AnnotationQueue)
    aq._init_base_state()
    aq._initialized = True
    aq._current_task_id = "AN1"
    aq._queue = [{"task_id": "AN2", "task_name": "AnnoWait", "sample_type": "BACTERIA", "engine": "prokka"}]
    aq._queued_ids = {"AN2"}
    a_snap = aq.get_queue_snapshot()
    a_status = asyncio.run(aq.get_queue_status())
    assert a_snap == a_status
    # 原有字段
    assert a_snap["is_busy"] is True
    assert a_snap["is_paused"] is False
    assert a_snap["current_task"]["task_id"] == "AN1"
    assert a_snap["waiting_count"] == 1
    assert a_snap["waiting_tasks"][0]["task_id"] == "AN2"
    # 统一补齐字段
    assert a_snap["paused"] is False
    assert a_snap["current_task_id"] == "AN1"
    assert a_snap["running_task"]["task_id"] == "AN1"
    assert a_snap["running"] == ["AN1"]
    assert a_snap["queued"] == ["AN2"]
    assert a_snap["running_count"] == 1
    assert a_snap["queued_count"] == 1

    # 4. PersistentAssemblyQueue
    asm_db_path = tmp_path / "asm_snap.db"
    monkeypatch.setattr(AssemblyDB, "DB_PATH", asm_db_path)
    asm_db = AssemblyDB()
    asm_db.create_task("ASM1", "AsmRun", "S1", "PHAGE", "ILLUMINA", {})
    asm_db.update_task_progress("ASM1", "NGCS", 42.0, "running")
    asm_db.create_task("ASM2", "AsmWait", "S2", "BACTERIA", "ONT", {})
    monkeypatch.setattr(pq_mod, "assembly_db", asm_db)

    pq = pq_mod.PersistentAssemblyQueue.__new__(pq_mod.PersistentAssemblyQueue)
    pq._init_base_state()
    pq._current_task_id = "ASM1"
    pq._queue = [{"task_id": "ASM2", "name": "AsmWait"}]
    pq._queued_ids = {"ASM2"}
    p_snap = pq.get_queue_snapshot()
    p_status = asyncio.run(pq.get_queue_status())
    assert isinstance(p_status, list) and len(p_status) == 2

    # 严禁删改 Assembly 原有字段 (id/name/paused/running_task/last_step)
    assert p_snap["paused"] is False
    assert p_snap["current_task_id"] == "ASM1"
    assert p_snap["is_busy"] is True
    assert p_snap["waiting_count"] == 1
    assert p_snap["running_task"]["id"] == "ASM1"
    assert p_snap["running_task"]["name"] == "AsmRun"
    assert p_snap["running_task"]["last_step"] == "NGCS"
    assert p_snap["waiting_tasks"][0]["id"] == "ASM2"
    assert p_snap["waiting_tasks"][0]["name"] == "AsmWait"
    # 统一补齐字段
    assert p_snap["is_paused"] is False
    assert p_snap["current_task"]["id"] == "ASM1"
    assert p_snap["running"] == ["ASM1"]
    assert p_snap["queued"] == ["ASM2"]
    assert p_snap["running_count"] == 1
    assert p_snap["queued_count"] == 1
    assert p_snap["max_workers"] == 1
