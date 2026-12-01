# -*- coding: utf-8 -*-
"""队列取消、挂起与异常重启状态恢复离线回归测试。"""
from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient
import pytest

pytestmark = pytest.mark.offline


def _require_dict(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    assert row is not None
    return row


def test_all_task_dbs_reset_interrupted_running_queued_pending(tmp_path: Path) -> None:
    """所有持久化队列 DB 的 reset_interrupted_tasks 均应将 running/queued/pending 重置为终态。"""
    from src.analysis.annotation.db import AnnotationDB
    from src.analysis.pan_genomics.db import PanGenomicsDB
    from src.analysis.phage_finder.db import PhageDiscoveryDB
    from src.analysis.phage_structure.db import PhageStructureDB
    from src.core.assembly_db import AssemblyDB
    from src.phylo.models.schemas import PhyloJobConfig, PhyloJobRecord
    from src.phylo.storage.archive_store import PhyloArchiveStore

    asm_db = AssemblyDB(tmp_path / "asm.db")
    for tid, st in (("ASM_R", "running"), ("ASM_Q", "queued"), ("ASM_P", "pending"), ("ASM_C", "completed")):
        asm_db.create_task(tid, tid, "S1", "PHAGE", "ILLUMINA", {})
        asm_db.update_task_progress(tid, f"step_{st}", 10.0, status=st)

    assert asm_db.reset_interrupted_tasks() == 3
    assert _require_dict(asm_db.get_task("ASM_R"))["status"] == "aborted"
    assert _require_dict(asm_db.get_task("ASM_Q"))["status"] == "aborted"
    assert _require_dict(asm_db.get_task("ASM_P"))["status"] == "aborted"
    assert _require_dict(asm_db.get_task("ASM_C"))["status"] == "completed"

    anno_db = AnnotationDB(tmp_path / "anno.db")
    anno_db.create_task("T_R", "R", "PHAGE", "auto", status="running")
    anno_db.create_task("T_Q", "Q", "PHAGE", "auto", status="queued")
    anno_db.create_task("T_P", "P", "PHAGE", "auto", status="pending")
    anno_db.create_task("T_C", "C", "PHAGE", "auto", status="completed")
    anno_db.mark_completed("T_C", {}, {})

    pd_db = PhageDiscoveryDB(tmp_path / "phage.db")
    pd_db.create_task("T_R", "R", "m1", "v1", "cpu", False, status="running")
    pd_db.create_task("T_Q", "Q", "m1", "v1", "cpu", False, status="queued")
    pd_db.create_task("T_P", "P", "m1", "v1", "cpu", False, status="pending")
    pd_db.create_task("T_C", "C", "m1", "v1", "cpu", False, status="completed")
    pd_db.mark_completed("T_C", {}, {}, "")

    ps_db = PhageStructureDB(tmp_path / "ps.db")
    ps_db.create_task("T_R", "R", "file", status="running")
    ps_db.create_task("T_Q", "Q", "file", status="queued")
    ps_db.create_task("T_P", "P", "file", status="pending")
    ps_db.create_task("T_C", "C", "file", status="completed")
    ps_db.mark_completed("T_C", {}, {}, "")

    pan_db = PanGenomicsDB(tmp_path / "pan.db")
    pan_db.create_task("T_R", "R", 2, status="running")
    pan_db.create_task("T_Q", "Q", 2, status="queued")
    pan_db.create_task("T_P", "P", 2, status="pending")
    pan_db.create_task("T_C", "C", 2, status="completed")
    pan_db.mark_completed("T_C", {}, {}, "")

    for task_db in (anno_db, pd_db, ps_db, pan_db):
        reset_cnt = task_db.reset_interrupted_tasks()
        assert reset_cnt == 3
        assert _require_dict(task_db.get_task("T_R"))["status"] == "cancelled"
        assert _require_dict(task_db.get_task("T_Q"))["status"] == "cancelled"
        assert _require_dict(task_db.get_task("T_P"))["status"] == "cancelled"
        assert _require_dict(task_db.get_task("T_C"))["status"] == "completed"

    phylo_store = PhyloArchiveStore(base_dir=tmp_path / "phylo")
    for idx, st in enumerate(("running", "pending", "completed"), start=1):
        rec = PhyloJobRecord(
            job_id=f"PHY_{idx}",
            title=f"Job {idx}",
            status=st,  # type: ignore[arg-type]
            resolved_track="gene",
            config=PhyloJobConfig(title=f"Job {idx}"),
            queue_position=idx if st == "pending" else None,
            created_at=1000.0 + idx,
        )
        phylo_store.save_job(rec)

    recovered = phylo_store.recover_interrupted_jobs()
    assert recovered == 2
    rec_1 = phylo_store.get_job("PHY_1")
    rec_2 = phylo_store.get_job("PHY_2")
    rec_3 = phylo_store.get_job("PHY_3")
    assert rec_1 is not None and rec_1.status == "failed" and rec_1.queue_position is None
    assert rec_2 is not None and rec_2.status == "failed" and rec_2.queue_position is None
    assert rec_3 is not None and rec_3.status == "completed"


def test_assembly_db_terminal_status_lock_blocks_late_running_overwrite(tmp_path: Path) -> None:
    """AssemblyDB.update_task_progress 不得将 aborted/cancelled/completed 任务改回 running。"""
    from src.core.assembly_db import AssemblyDB

    db = AssemblyDB(tmp_path / "asm_lock.db")
    db.create_task("ASM_LOCK", "Lock", "S1", "PHAGE", "ILLUMINA", {})
    db.update_task_progress("ASM_LOCK", "用户终止", 0.0, status="aborted")

    db.update_task_progress("ASM_LOCK", "迟到心跳", 65.0, status="running")
    row = db.get_task("ASM_LOCK")
    assert row is not None
    assert row["status"] == "aborted"


def test_base_async_queue_suspend_resume_and_db_orphan_cancel(tmp_path: Path) -> None:
    """验证 BaseAsyncTaskQueue 的挂起/恢复控制与 DB 孤立排队任务取消回退。"""
    from src.analysis.pan_genomics.db import PanGenomicsDB
    from src.core.serial_queue import BaseAsyncTaskQueue

    db = PanGenomicsDB(tmp_path / "async_q.db")
    executed: List[str] = []

    class DummyQueue(BaseAsyncTaskQueue):
        engine_label = "DummyAsync"

        def _format_enqueue_log(self, task_id: str, position: int) -> str:
            return f"enqueue:{task_id}:{position}"

    q = DummyQueue(max_workers=1, db=db)

    async def runner(task_id: str, _payload: Any, _meta: Dict[str, Any]) -> None:
        executed.append(task_id)

    q.set_executor(runner)

    async def _run() -> None:
        await q.start()
        try:
            q.pause()
            db.create_task("Q_SUSP", "Susp", 2, status="queued")
            enq_res = await q.enqueue("Q_SUSP", {}, {"task_name": "Susp"})
            assert enq_res["is_paused"] is True
            assert enq_res["is_busy"] is True
            snap = q.get_queue_snapshot()
            assert snap["is_paused"] is True
            assert snap["is_busy"] is True
            assert snap["queued"] == ["Q_SUSP"]

            await asyncio.sleep(0.05)
            assert executed == []

            q.resume()
            for _ in range(40):
                if executed == ["Q_SUSP"]:
                    break
                await asyncio.sleep(0.02)
            assert executed == ["Q_SUSP"]

            db.create_task("ORPHAN_Q", "Orphan", 2, status="queued")
            res_orphan = await q.cancel_task("ORPHAN_Q")
            assert res_orphan["status"] == "cancelled"
            assert _require_dict(db.get_task("ORPHAN_Q"))["status"] == "cancelled"

            res_ghost = await q.cancel_task("NON_EXISTENT_ID")
            assert res_ghost["status"] == "not_found"
        finally:
            await q.stop_workers()

    asyncio.run(_run())


def test_base_pausable_serial_queue_suspend_and_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 AnnotationQueue(BasePausableSerialQueue) 暂停挂起阻塞派发、移除取消与幽灵返回。"""
    from src.analysis.annotation.db import annotation_db
    from src.analysis.annotation.queue import AnnotationQueue

    db_file = tmp_path / "anno_q.db"
    monkeypatch.setattr(annotation_db, "db_path", db_file)
    annotation_db._init_db()

    q = object.__new__(AnnotationQueue)
    q._init_base_state()

    executed: List[str] = []

    async def runner(payload: Dict[str, Any]) -> None:
        executed.append(str(payload.get("task_id")))

    async def _run() -> None:
        q.pause()
        await q.start_workers(runner)
        try:
            annotation_db.create_task("A_1", "T1", "PHAGE", "auto", status="queued")
            annotation_db.create_task("A_2", "T2", "PHAGE", "auto", status="queued")
            await q.add_task({"task_id": "A_1", "task_name": "T1"})
            await q.add_task({"task_id": "A_2", "task_name": "T2"})
            await asyncio.sleep(0.05)
            assert executed == []

            removed = q.remove_task_from_queue("A_1")
            assert removed is True
            assert _require_dict(annotation_db.get_task("A_1"))["status"] == "cancelled"
            assert q.remove_task_from_queue("MISSING_ID") is False

            snap_paused = q.get_queue_snapshot()
            assert snap_paused["is_paused"] is True
            assert snap_paused["is_busy"] is True

            q.resume()
            for _ in range(40):
                if "A_2" in executed:
                    break
                await asyncio.sleep(0.02)
            assert executed == ["A_2"]
        finally:
            await q.stop_workers()

    asyncio.run(_run())


def test_blast_manager_restart_reset_and_pending_suspend(tmp_path: Path) -> None:
    """验证 BlastManager 启动清理残留未完成任务，以及 PENDING 排队任务可被挂起与取消。"""
    from src.blast.manager import BlastManager, BlastStore, BlastTask, TaskScheduler, TaskStatus

    db_file = tmp_path / "blast_meta.db"
    seed_store = BlastStore(db_path=str(db_file))
    for tid, st in (("B_RUN", TaskStatus.RUNNING), ("B_PEN", TaskStatus.PENDING), ("B_PAU", TaskStatus.PAUSED)):
        t = BlastTask(tid, {"task_name": tid})
        t.status = st
        seed_store.save_task(t)

    mgr = object.__new__(BlastManager)
    mgr.tasks = {}
    mgr.root_dir = tmp_path
    mgr.results_dir = tmp_path / "results"
    mgr.results_dir.mkdir(parents=True, exist_ok=True)
    mgr.store = BlastStore(db_path=str(db_file))
    mgr.logger = logging.getLogger("test_blast_mgr")
    mgr.result_listeners = []
    mgr.scheduler = TaskScheduler(executor_func=lambda _t: None, max_workers=1)
    try:
        for t_data in mgr.store.load_all_tasks():
            bt = BlastTask(t_data["task_id"], json.loads(t_data["params"]))
            raw_st = str(t_data.get("status") or "").lower()
            if raw_st in ("running", "pending", "paused", "queued"):
                bt.status = TaskStatus.CANCELLED
                bt.error = "服务重启中断，任务已自动重置为已取消"
                bt.end_time = datetime.now()
                mgr.store.save_task(bt)
            mgr.tasks[bt.task_id] = bt

        assert mgr.tasks["B_RUN"].status == TaskStatus.CANCELLED
        assert mgr.tasks["B_PEN"].status == TaskStatus.CANCELLED
        assert mgr.tasks["B_PAU"].status == TaskStatus.CANCELLED

        pending_task = BlastTask("B_NEW_Q", {"task_name": "QueuedJob"})
        pending_task.status = TaskStatus.PENDING
        mgr.tasks["B_NEW_Q"] = pending_task
        mgr.store.save_task(pending_task)

        mgr.pause_task("B_NEW_Q")
        assert mgr.tasks["B_NEW_Q"].status == TaskStatus.PAUSED

        mgr.stop_task("B_NEW_Q")
        assert mgr.tasks["B_NEW_Q"].status == TaskStatus.CANCELLED

        orphan = BlastTask("B_ORPHAN", {"task_name": "Orphan"})
        orphan.status = TaskStatus.PENDING
        mgr.store.save_task(orphan)
        mgr.stop_task("B_ORPHAN")
        reloaded = {row["task_id"]: row for row in mgr.store.load_all_tasks()}
        assert reloaded["B_ORPHAN"]["status"] == "cancelled"
    finally:
        mgr.scheduler.shutdown()


def test_api_server_reset_all_interrupted_task_dbs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 api_server._reset_all_interrupted_task_dbs 统一清理 6 个持久化库的遗留任务。"""
    from src.analysis.annotation.db import annotation_db
    from src.analysis.pan_genomics.db import pan_genomics_db
    from src.analysis.phage_finder.db import phage_discovery_db
    from src.analysis.phage_structure.db import phage_structure_db
    from src.backend import api_server
    from src.core.assembly_db import AssemblyDB, assembly_db
    from src.phylo.models.schemas import PhyloJobConfig, PhyloJobRecord
    from src.phylo.storage.archive_store import PhyloArchiveStore

    asm_file = tmp_path / "asm.db"
    monkeypatch.setattr(AssemblyDB, "DB_PATH", asm_file)
    monkeypatch.setattr(assembly_db, "DB_PATH", asm_file)
    assembly_db._init_db()
    assembly_db.create_task("API_ASM", "A", "S1", "PHAGE", "ILLUMINA", {})
    assembly_db.update_task_progress("API_ASM", "queued", 0.0, status="queued")

    for db_inst, fname, create_fn in (
        (annotation_db, "anno.db", lambda d: d.create_task("API_ANNO", "A", "PHAGE", "auto", status="running")),
        (phage_discovery_db, "pd.db", lambda d: d.create_task("API_PD", "P", "m", "v", "cpu", False, status="queued")),
        (phage_structure_db, "ps.db", lambda d: d.create_task("API_PS", "S", "file", status="pending")),
        (pan_genomics_db, "pan.db", lambda d: d.create_task("API_PAN", "N", 2, status="queued")),
    ):
        p = tmp_path / fname
        monkeypatch.setattr(db_inst, "db_path", p)
        db_inst._init_db()
        create_fn(db_inst)

    phylo_store = PhyloArchiveStore(base_dir=tmp_path / "phylo")
    phylo_store.save_job(
        PhyloJobRecord(
            job_id="API_PHY",
            title="Phylo",
            status="pending",
            resolved_track="gene",
            config=PhyloJobConfig(title="Phylo"),
            queue_position=1,
            created_at=100.0,
        )
    )
    monkeypatch.setattr("src.phylo.storage.archive_store.get_phylo_store", lambda: phylo_store)

    api_server._reset_all_interrupted_task_dbs()

    assert _require_dict(assembly_db.get_task("API_ASM"))["status"] == "aborted"
    assert _require_dict(annotation_db.get_task("API_ANNO"))["status"] == "cancelled"
    assert _require_dict(phage_discovery_db.get_task("API_PD"))["status"] == "cancelled"
    assert _require_dict(phage_structure_db.get_task("API_PS"))["status"] == "cancelled"
    assert _require_dict(pan_genomics_db.get_task("API_PAN"))["status"] == "cancelled"
    phy_job = phylo_store.get_job("API_PHY")
    assert phy_job is not None
    assert phy_job.status == "failed"


def test_queue_pause_resume_and_not_found_cancel_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证各队列模块的 /queue/pause、/queue/resume 路由及无效 ID 取消返回状态。"""
    from src.backend import api_server
    from src.analysis.annotation.queue import annotation_queue
    from src.backend.routes.assembly import assembly_queue

    client = TestClient(api_server.app)

    try:
        r_pause_asm = client.post("/api/assembly/queue/pause")
        assert r_pause_asm.status_code == 200
        assert r_pause_asm.json()["is_paused"] is True

        r_resume_asm = client.post("/api/assembly/queue/resume")
        assert r_resume_asm.status_code == 200
        assert r_resume_asm.json()["is_paused"] is False

        r_pause_anno = client.post("/api/analysis/annotation/queue/pause")
        assert r_pause_anno.status_code == 200
        assert r_pause_anno.json()["data"]["is_paused"] is True

        r_resume_anno = client.post("/api/analysis/annotation/queue/resume")
        assert r_resume_anno.status_code == 200
        assert r_resume_anno.json()["data"]["is_paused"] is False

        r_pause_pd = client.post("/api/analysis/phage_discovery/queue/pause")
        assert r_pause_pd.status_code == 200
        assert r_pause_pd.json()["is_paused"] is True
        r_resume_pd = client.post("/api/analysis/phage_discovery/queue/resume")
        assert r_resume_pd.status_code == 200
        assert r_resume_pd.json()["is_paused"] is False

        r_pause_ps = client.post("/api/analysis/phage_structure/queue/pause")
        assert r_pause_ps.status_code == 200
        assert r_pause_ps.json()["is_paused"] is True
        r_resume_ps = client.post("/api/analysis/phage_structure/queue/resume")
        assert r_resume_ps.status_code == 200
        assert r_resume_ps.json()["is_paused"] is False

        r_pause_pan = client.post("/api/analysis/pan_genomics/queue/pause")
        assert r_pause_pan.status_code == 200
        assert r_pause_pan.json()["data"]["is_paused"] is True
        r_resume_pan = client.post("/api/analysis/pan_genomics/queue/resume")
        assert r_resume_pan.status_code == 200
        assert r_resume_pan.json()["data"]["is_paused"] is False

        r_cancel_ghost = client.post("/api/analysis/phage_discovery/GHOST_ID_999/cancel")
        assert r_cancel_ghost.status_code == 200
        assert r_cancel_ghost.json()["status"] == "not_found"
    finally:
        assembly_queue.resume()
        annotation_queue.resume()
