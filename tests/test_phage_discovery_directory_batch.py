# -*- coding: utf-8 -*-
"""
前噬菌体发现工作台：目录递归扫描（含子目录）与批量任务入队离线单元测试
"""
from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline


def _synth_dna(length: int = 300) -> str:
    motif = "ATGCGTACGTAGCTAGCTAG"
    return (motif * ((length // len(motif)) + 1))[:length]


def _create_mock_stage1_2_dir(model_dir: Path) -> None:
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "stage1_2.pt").write_bytes(b"mock_stage1_2")
    (model_dir / "context_refiner.pt").write_bytes(b"mock_ctx")
    (model_dir / "subbin_refiner.pt").write_bytes(b"mock_sub")
    (model_dir / "stage1_2_meta.json").write_text(
        json.dumps({"params": 100000, "use_context_refiner": True, "use_subbin_refiner": True}),
        encoding="utf-8",
    )


def test_scan_directory_genome_files_recursive_nonrecursive_and_naming(tmp_path: Path) -> None:
    from src.analysis.phage_finder.exporter import scan_directory_genome_files

    root = tmp_path / "batch_genomes"
    (root / "BC01").mkdir(parents=True)
    (root / "BC02" / "nested").mkdir(parents=True)
    (root / ".hidden_dir").mkdir(parents=True)

    # 顶层文件
    (root / "top_sample.fasta").write_text(f">c1\n{_synth_dna()}\n", encoding="utf-8")
    (root / "ignore_me.txt").write_text("not a genome", encoding="utf-8")

    # 子目录文件（含重名 stem 与压缩/GenBank 格式）
    (root / "BC01" / "contigs.fasta").write_text(f">c1\n{_synth_dna()}\n", encoding="utf-8")
    (root / "BC02" / "contigs.fna").write_text(f">c1\n{_synth_dna()}\n", encoding="utf-8")
    with gzip.open(root / "BC02" / "nested" / "phage_sub.fa.gz", "wt", encoding="utf-8") as fh:
        fh.write(f">c1\n{_synth_dna()}\n")
    (root / "BC02" / "nested" / "annot_sample.gbff").write_text("LOCUS       TEST\n//\n", encoding="utf-8")

    # 隐藏目录内文件应被跳过
    (root / ".hidden_dir" / "secret.fasta").write_text(f">s1\n{_synth_dna()}\n", encoding="utf-8")

    # 1) 递归模式（默认）
    rec_res = scan_directory_genome_files(str(root), recursive=True, project_root=tmp_path)
    assert rec_res["recursive"] is True
    assert rec_res["truncated"] is False
    assert rec_res["total_files"] == 5

    rel_paths = [item["relative_path"] for item in rec_res["files"]]
    assert "top_sample.fasta" in rel_paths
    assert "BC01/contigs.fasta" in rel_paths
    assert "BC02/contigs.fna" in rel_paths
    assert "BC02/nested/phage_sub.fa.gz" in rel_paths
    assert "BC02/nested/annot_sample.gbff" in rel_paths
    assert all(".hidden_dir" not in p for p in rel_paths)

    by_rel = {item["relative_path"]: item for item in rec_res["files"]}
    # 重名 stem 自动加父目录前缀防冲突，非重名保持简洁
    assert by_rel["BC01/contigs.fasta"]["suggested_task_name"] == "BC01_contigs_PhageScan"
    assert by_rel["BC02/contigs.fna"]["suggested_task_name"] == "BC02_contigs_PhageScan"
    assert by_rel["top_sample.fasta"]["suggested_task_name"] == "top_sample_PhageScan"
    assert by_rel["BC02/nested/phage_sub.fa.gz"]["format"] == "fasta"
    assert by_rel["BC02/nested/annot_sample.gbff"]["format"] == "genbank"

    # 2) 非递归模式仅返回顶层文件
    flat_res = scan_directory_genome_files(str(root), recursive=False, project_root=tmp_path)
    assert flat_res["total_files"] == 1
    assert flat_res["files"][0]["relative_path"] == "top_sample.fasta"

    # 3) max_files 上限截断标记
    capped = scan_directory_genome_files(str(root), recursive=True, max_files=2, project_root=tmp_path)
    assert capped["total_files"] == 2
    assert capped["truncated"] is True


def test_manager_submit_batch_tasks_and_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.analysis.phage_finder.db import PhageDiscoveryDB
    from src.analysis.phage_finder.manager import PhageDiscoveryManager
    from src.analysis.phage_finder.types import PhageBatchFileItem, PhageScanBatchRunRequest
    from src.backend.api_server import app
    from src.backend.routes import phage_discovery as route_mod

    _create_mock_stage1_2_dir(tmp_path / "models" / "full_v4" / "stage1_2")

    data_dir = tmp_path / "genomes"
    (data_dir / "subA").mkdir(parents=True)
    f1 = data_dir / "subA" / "a1.fasta"
    f2 = data_dir / "b2.fna"
    f1.write_text(f">c1\n{_synth_dna()}\n", encoding="utf-8")
    f2.write_text(f">c2\n{_synth_dna()}\n", encoding="utf-8")
    missing_file = data_dir / "not_exist.fasta"

    mgr = PhageDiscoveryManager(project_root=tmp_path)
    mgr.db = PhageDiscoveryDB(tmp_path / "test_phage_batch.db")

    enqueued: List[str] = []

    async def _fake_enqueue(task_id: str, _req: Any, _ctx: Dict[str, Any]) -> Dict[str, Any]:
        enqueued.append(task_id)
        return {
            "queue_position": len(enqueued),
            "is_busy": len(enqueued) > 1,
            "running_count": 1 if enqueued else 0,
            "queued_count": max(0, len(enqueued) - 1),
        }

    fake_queue = MagicMock()
    fake_queue.is_paused = False
    fake_queue.enqueue = AsyncMock(side_effect=_fake_enqueue)
    mgr.queue = fake_queue

    # 1) Manager 直接批量提交（含去重与缺失文件隔离）
    batch_req = PhageScanBatchRunRequest(
        files=[
            PhageBatchFileItem(fasta_path=str(f1), task_name="subA_a1_PhageScan"),
            PhageBatchFileItem(fasta_path=str(f1), task_name="dup_should_skip"),
            PhageBatchFileItem(fasta_path=str(f2), task_name="b2_PhageScan"),
            PhageBatchFileItem(fasta_path=str(missing_file), task_name="missing"),
        ],
        model_id="stage1_2",
        enable_checkv=True,
    )
    res = asyncio.run(mgr.submit_batch_tasks(batch_req))
    assert res["submitted_count"] == 2
    assert res["failed_count"] == 1
    assert len(res["tasks"]) == 2
    assert len(enqueued) == 2
    assert res["tasks"][0]["task_name"] == "subA_a1_PhageScan"
    assert res["tasks"][1]["task_name"] == "b2_PhageScan"
    assert "not_exist.fasta" in res["errors"][0]["fasta_path"]

    # 2) FastAPI 路由 /scan-directory 与 /run-batch 闭环校验
    monkeypatch.setattr(route_mod, "get_phage_discovery_manager", lambda: mgr)
    with TestClient(app) as client:
        scan_resp = client.post(
            "/api/analysis/phage_discovery/scan-directory",
            json={"directory_path": str(data_dir), "recursive": True},
        )
        assert scan_resp.status_code == 200
        scan_body = scan_resp.json()
        assert scan_body["total_files"] == 2

        bad_resp = client.post(
            "/api/analysis/phage_discovery/scan-directory",
            json={"directory_path": str(tmp_path / "does_not_exist"), "recursive": True},
        )
        assert bad_resp.status_code == 404

        batch_resp = client.post(
            "/api/analysis/phage_discovery/run-batch",
            json={
                "files": [
                    {"fasta_path": str(f1), "task_name": "route_a1"},
                    {"fasta_path": str(f2), "task_name": "route_b2"},
                ],
                "model_id": "stage1_2",
                "task_name_prefix": "Batch01",
            },
        )
        assert batch_resp.status_code == 200
        batch_body = batch_resp.json()
        assert batch_body["submitted_count"] == 2
        assert batch_body["tasks"][0]["task_name"] == "Batch01_route_a1"
