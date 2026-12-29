# -*- coding: utf-8 -*-
"""基因组拼接耗时持久化、排队隔离计量与历史自愈回归测试。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytestmark = pytest.mark.offline


def test_assembly_db_finalize_and_update_duration_without_touching_updated_at(
    tmp_path: Path,
) -> None:
    """验证 AssemblyDB 支持显式 duration_seconds 持久化，且回填历史耗时不污染 updated_at。"""
    from src.core.assembly_db import AssemblyDB

    db = AssemblyDB(tmp_path / "asm_duration.db")
    db.create_task("T_QUEUE_WAIT", "QueuedAsm", "S1", "BACTERIA", "ILLUMINA", {})

    # 模拟任务 10 分钟前提交排队，但实际执行仅 45.67 秒
    queued_at = time.time() - 600.0
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE assembly_tasks SET created_at = ?, updated_at = ? WHERE id = ?",
            (queued_at, queued_at, "T_QUEUE_WAIT"),
        )
        conn.commit()

    recorded = db.finalize_task(
        "T_QUEUE_WAIT",
        "completed",
        results={"total_length": 5000000, "contigs": 12},
        duration_seconds=45.67,
        last_step="COMPLETED",
    )
    assert recorded == pytest.approx(45.67, abs=0.01)

    row = db.get_task("T_QUEUE_WAIT")
    assert row is not None
    assert row["status"] == "completed"
    assert row["last_step"] == "COMPLETED"
    assert row["progress"] == 100.0
    assert row["duration_seconds"] == pytest.approx(45.67, abs=0.01)

    # 历史遗留任务：duration_seconds 为 NULL，updated_at 是历史时间戳
    db.create_task("T_LEGACY", "LegacyAsm", "S2", "PHAGE", "ILLUMINA", {})
    old_ts = 1700000123.5
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE assembly_tasks SET status = 'completed', updated_at = ?, duration_seconds = NULL WHERE id = ?",
            (old_ts, "T_LEGACY"),
        )
        conn.commit()

    db.update_task_duration("T_LEGACY", 95.38)
    healed = db.get_task("T_LEGACY")
    assert healed is not None
    assert healed["duration_seconds"] == pytest.approx(95.38, abs=0.01)
    assert healed["updated_at"] == pytest.approx(old_ts, abs=0.001)


def test_assembly_manager_run_pipeline_records_real_execution_duration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 AssemblyManager.run_pipeline 仅统计实际执行耗时（剔除排队等待）并写入 DB 与广播。"""
    from src.assembly.manager import AssemblyManager
    from src.core.assembly_db import AssemblyDB

    db = AssemblyDB(tmp_path / "mgr_duration.db")
    r1_file = tmp_path / "reads_1.fastq"
    r1_file.write_text("@r1\nATGC\n+\nIIII\n", encoding="utf-8")
    asm_fasta = tmp_path / "asm_out.fasta"
    asm_fasta.write_text(">contig_1\n" + ("ACGT" * 250) + "\n", encoding="utf-8")

    # 预先入库并把 created_at 设为 600 秒前，模拟排队等待 10 分钟
    db.create_task("T_RUN_DUR", "RunDur", "S1", "BACTERIA", "ILLUMINA", {})
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE assembly_tasks SET created_at = ? WHERE id = ?",
            (time.time() - 600.0, "T_RUN_DUR"),
        )
        conn.commit()

    class _SlowAssemblerStep:
        last_error = ""

        def __init__(self, ctx: Any) -> None:
            self.context = ctx
            self.on_progress = None
            self.on_log = None

        async def execute(self) -> bool:
            await asyncio.sleep(0.08)
            self.context.update("assembly_fasta", str(asm_fasta))
            self.context.update(
                "assembly_stats",
                {
                    "total_length": 1000,
                    "contigs": 1,
                    "n50": 1000,
                    "gc_percent": 50.0,
                    "avg_depth": 80.0,
                    "max_contig_length": 1000,
                    "is_circular": False,
                },
            )
            return True

    mock_broadcaster = MagicMock()
    mock_broadcaster.broadcast = AsyncMock()
    mock_broadcaster.broadcast_sync = MagicMock()

    monkeypatch.setattr("src.assembly.manager.AssemblerStep", _SlowAssemblerStep)
    monkeypatch.setattr("src.assembly.manager.assembly_db", db)
    monkeypatch.setattr("src.assembly.manager.broadcaster", mock_broadcaster)

    mgr = AssemblyManager(project_root=tmp_path)
    res = asyncio.run(
        mgr.run_pipeline(
            task_id="T_RUN_DUR",
            sample_type="BACTERIA",
            r1_input=str(r1_file),
            config={"tech": "ILLUMINA"},
        )
    )

    assert res["status"] == "success"
    assert isinstance(res.get("duration_seconds"), (int, float))
    assert 0.05 <= float(res["duration_seconds"]) < 30.0

    row = db.get_task("T_RUN_DUR")
    assert row is not None
    assert row["status"] == "completed"
    assert row["duration_seconds"] is not None
    assert 0.05 <= float(row["duration_seconds"]) < 30.0

    # 广播载荷必须携带真实 duration_seconds
    assert mock_broadcaster.broadcast.await_count >= 1
    event_name, event_payload = mock_broadcaster.broadcast.await_args.args
    assert event_name == "assembly_progress"
    assert event_payload["status"] == "success"
    assert event_payload["duration_seconds"] == pytest.approx(row["duration_seconds"], abs=0.01)


def test_assembly_manager_reuses_manifest_duration_when_cached_step_skips(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当组装步骤因缓存命中瞬间跳过且 manifest 携带真实耗时时，沿用 manifest 耗时而非记为 0。"""
    from src.assembly.manager import AssemblyManager
    from src.core.assembly_db import AssemblyDB

    db = AssemblyDB(tmp_path / "mgr_cached.db")
    r1_file = tmp_path / "reads_1.fastq"
    r1_file.write_text("@r1\nATGC\n+\nIIII\n", encoding="utf-8")
    asm_fasta = tmp_path / "asm_out.fasta"
    asm_fasta.write_text(">contig_1\n" + ("ACGT" * 250) + "\n", encoding="utf-8")

    class _CachedAssemblerStep:
        last_error = ""

        def __init__(self, ctx: Any) -> None:
            self.context = ctx
            self.on_progress = None
            self.on_log = None

        async def execute(self) -> bool:
            self.context.update("assembly_fasta", str(asm_fasta))
            self.context.update(
                "assembly_stats",
                {
                    "total_length": 1000,
                    "contigs": 1,
                    "n50": 1000,
                    "gc_percent": 50.0,
                    "duration_seconds": 95.38,
                },
            )
            return True

    mock_broadcaster = MagicMock()
    mock_broadcaster.broadcast = AsyncMock()
    mock_broadcaster.broadcast_sync = MagicMock()

    monkeypatch.setattr("src.assembly.manager.AssemblerStep", _CachedAssemblerStep)
    monkeypatch.setattr("src.assembly.manager.assembly_db", db)
    monkeypatch.setattr("src.assembly.manager.broadcaster", mock_broadcaster)

    mgr = AssemblyManager(project_root=tmp_path)
    res = asyncio.run(
        mgr.run_pipeline(
            task_id="T_CACHED_DUR",
            sample_type="BACTERIA",
            r1_input=str(r1_file),
            config={"tech": "ILLUMINA"},
        )
    )

    assert res["status"] == "success"
    assert res["duration_seconds"] == pytest.approx(95.38, abs=0.01)
    row = db.get_task("T_CACHED_DUR")
    assert row is not None
    assert row["duration_seconds"] == pytest.approx(95.38, abs=0.01)


def test_metrics_service_heals_history_and_result_duration_from_manifest(
    tmp_path: Path,
) -> None:
    """历史已完成任务在 DB 中 duration_seconds 为 NULL 时，应从 manifest 自动回填且不伪造缺省值。"""
    from src.backend.services.assembly_metrics_service import (
        build_assembly_result_payload,
        heal_assembly_history_items,
    )
    from src.core.assembly_db import AssemblyDB

    db = AssemblyDB(tmp_path / "heal_duration.db")
    base_dir = tmp_path / "results" / "assembly"

    class _FakeStorage:
        @staticmethod
        def get_task_dir(task_id: str) -> Path:
            return base_dir / task_id

    # 任务 A：有 assembly_manifest.json 携带 duration_seconds=95.38，但 DB 为 NULL 且 updated_at 已被污染
    tid_a = "Assembly_Heal_A"
    run_a = base_dir / tid_a / "assemblerstep" / "assembly_run"
    run_a.mkdir(parents=True, exist_ok=True)
    (run_a / "assembly.fasta").write_text(">c1 length=2000 gc=50.0% depth=80x\n" + ("ACGT" * 500) + "\n", encoding="utf-8")
    (run_a / "assembly_manifest.json").write_text(
        json.dumps(
            {
                "total_contigs": 1,
                "total_length_bp": 2000,
                "n50": 2000,
                "max_contig_length": 2000,
                "gc_percent": 50.0,
                "avg_depth": 80.0,
                "is_circular": False,
                "duration_seconds": 95.38,
                "contigs": [
                    {"name": "c1", "length": 2000, "gc": 50.0, "depth": 80.0, "circular": False}
                ],
            }
        ),
        encoding="utf-8",
    )

    db.create_task(tid_a, "1_asm", "S1", "BACTERIA", "ILLUMINA", {})
    db.update_task_progress(tid_a, "COMPLETED", 100.0, "completed")
    db.update_task_metrics(tid_a, total_length=2000, contig_count=1, n50=2000, gc_content=50.0, avg_depth=80.0, max_contig_length=2000)
    polluted_updated_at = 1798537552.0
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE assembly_tasks SET created_at = ?, updated_at = ?, duration_seconds = NULL WHERE id = ?",
            (1798274256.0, polluted_updated_at, tid_a),
        )
        conn.commit()

    # 任务 B：仅有 FASTA，无任何 manifest 耗时字段 -> 不得用 updated_at - created_at 伪造 3 天耗时
    tid_b = "Assembly_NoManifest_B"
    run_b = base_dir / tid_b / "assemblerstep" / "assembly_run"
    run_b.mkdir(parents=True, exist_ok=True)
    (run_b / "assembly.fasta").write_text(">c1 length=2000 gc=50.0% depth=80x\n" + ("ACGT" * 500) + "\n", encoding="utf-8")
    db.create_task(tid_b, "2_asm", "S2", "BACTERIA", "ILLUMINA", {})
    db.update_task_progress(tid_b, "COMPLETED", 100.0, "completed")
    db.update_task_metrics(tid_b, total_length=2000, contig_count=1, n50=2000, gc_content=50.0, avg_depth=80.0, max_contig_length=2000)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE assembly_tasks SET created_at = ?, updated_at = ?, duration_seconds = NULL WHERE id = ?",
            (1798274256.0, polluted_updated_at, tid_b),
        )
        conn.commit()

    # 1) 验证历史列表自愈
    history = db.get_history(limit=20)
    healed = heal_assembly_history_items(history, assembly_db_obj=db, storage_cls=_FakeStorage)
    by_id = {item["id"]: item for item in healed}
    assert by_id[tid_a]["duration_seconds"] == pytest.approx(95.38, abs=0.01)
    assert by_id[tid_b]["duration_seconds"] is None

    # DB 中任务 A 已被回填且未篡改 updated_at
    row_a = db.get_task(tid_a)
    assert row_a is not None
    assert row_a["duration_seconds"] == pytest.approx(95.38, abs=0.01)
    assert row_a["updated_at"] == pytest.approx(polluted_updated_at, abs=0.001)

    # 2) 清空任务 A 的 DB 耗时后直接调用 build_assembly_result_payload，验证结果接口也能直接自愈
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("UPDATE assembly_tasks SET duration_seconds = NULL WHERE id = ?", (tid_a,))
        conn.commit()

    payload_a = asyncio.run(
        build_assembly_result_payload(
            tid_a,
            db.get_task(tid_a) or {},
            _FakeStorage.get_task_dir(tid_a),
            assembly_db_obj=db,
            depth_locks={},
        )
    )
    assert payload_a["duration_seconds"] == pytest.approx(95.38, abs=0.01)
    assert db.get_task(tid_a)["duration_seconds"] == pytest.approx(95.38, abs=0.01)  # type: ignore[index]

    payload_b = asyncio.run(
        build_assembly_result_payload(
            tid_b,
            db.get_task(tid_b) or {},
            _FakeStorage.get_task_dir(tid_b),
            assembly_db_obj=db,
            depth_locks={},
        )
    )
    assert payload_b["duration_seconds"] is None


def test_assembler_step_reads_duration_seconds_from_manifest(tmp_path: Path) -> None:
    """验证 AssemblerStep._parse_assembly_stats 会提取 manifest 中的 duration_seconds。"""
    from src.assembly.core.base import PipelineContext
    from src.assembly.steps.assembler import AssemblerStep

    run_dir = tmp_path / "assemblerstep" / "assembly_run"
    run_dir.mkdir(parents=True, exist_ok=True)
    fa = run_dir / "assembly.fasta"
    fa.write_text(">c1\n" + ("ACGT" * 250) + "\n", encoding="utf-8")
    (run_dir / "assembly_manifest.json").write_text(
        json.dumps(
            {
                "total_contigs": 1,
                "total_length_bp": 1000,
                "n50": 1000,
                "max_contig_length": 1000,
                "gc_percent": 50.0,
                "avg_depth": 60.0,
                "is_circular": True,
                "duration_seconds": 181.76,
            }
        ),
        encoding="utf-8",
    )

    step = AssemblerStep(PipelineContext("T_MF_DUR", tmp_path, {}))
    stats = step._parse_assembly_stats(fa, run_dir)
    assert stats["duration_seconds"] == pytest.approx(181.76, abs=0.01)
