# -*- coding: utf-8 -*-
"""
Phase 2 Wave 2B - W2.2-PanPhylo 离线单元测试
覆盖：
1. pan_genomics 数据模型、SQLite 持久化、异步队列、LRU 有界缓存与磁盘回读、路由端点
2. Heaps' Law 100 次置换确定性与标准差统计、UPGMA 契约、blastn 探测与 ICTV 阈值复用
3. PhyloJobExecutor 并发上限排队保护、queued_input.fasta 快照落盘、QUEUE_FULL 429、队列取消与 WAL
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline


def _require_task(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    assert row is not None
    return row


def _make_sample_features(sample_id: str, sample_name: str, extra_gene: str) -> Dict[str, Any]:
    return {
        "sample_id": sample_id,
        "sample_name": sample_name,
        "features": [
            {
                "id": f"{sample_id}_1",
                "locus_tag": f"{sample_id}_001",
                "feature_type": "CDS",
                "product": "major capsid protein",
                "category": "Head & Packaging",
                "translation": "MKLLVAGSTALMKLLVAGSTAL",
                "start": 1,
                "end": 300,
                "strand": "+",
            },
            {
                "id": f"{sample_id}_2",
                "locus_tag": f"{sample_id}_002",
                "feature_type": "CDS",
                "product": "tail fiber protein",
                "category": "Tail & Host Interaction",
                "translation": (
                    f"MAASTTFIBER{sample_id}AAAAGVKLNPDQTAYVSLRGQNVTVEWKPAGTSFGDLIYRVNGQTWTSTQAVAGNLSVTGGTYAVTVRNAGTPSTFRLVSDGQTVTSANPAVTGNLTVTGGTYAVTVRNAG"
                ),
                "start": 301,
                "end": 900,
                "strand": "+",
            },
            {
                "id": f"{sample_id}_3",
                "locus_tag": f"{sample_id}_003",
                "feature_type": "CDS",
                "product": "endolysin",
                "category": "Lysis",
                "translation": f"MKKLYSISEN{sample_id}AAAA",
                "start": 901,
                "end": 1500,
                "strand": "+",
            },
            {
                "id": f"{sample_id}_4",
                "locus_tag": f"{sample_id}_004",
                "feature_type": "CDS",
                "product": extra_gene,
                "category": "Other Functional",
                "translation": f"MUNIQUE{sample_id}ZZZZZZZZZZ",
                "start": 1501,
                "end": 1800,
                "strand": "+",
            },
        ],
        "dna_sequence": "",
        "safety_audit": None,
    }


def test_pangenomics_types_defaults_and_validation() -> None:
    from pydantic import ValidationError
    from src.analysis.pan_genomics.types import (
        LysisProteinItem,
        PanGenomicsRunRequest,
        SampleInputItem,
        TailProteinItem,
    )

    samples = [
        SampleInputItem(sample_id="S1", sample_name="Phage_1"),
        SampleInputItem(sample_id="S2", sample_name="Phage_2"),
    ]
    req = PanGenomicsRunRequest(samples=samples)
    assert req.task_name is None
    assert req.async_mode is False
    assert req.threads is None

    with pytest.raises(ValidationError):
        PanGenomicsRunRequest(samples=samples, threads=0)
    with pytest.raises(ValidationError):
        PanGenomicsRunRequest(samples=samples, threads=65)

    tail = TailProteinItem(
        sample_id="S1",
        sample_name="Phage_1",
        gene_id="G1",
        locus_tag="L1",
        product="tail fiber protein",
        tail_type="Tail Fiber",
        length_aa=120,
        sequence="MAAA",
    )
    assert tail.category == "Tail & Host Interaction"

    lysis = LysisProteinItem(
        sample_id="S1",
        sample_name="Phage_1",
        gene_id="G2",
        locus_tag="L2",
        product="endolysin",
        lysis_role="Endolysin",
        length_aa=150,
        sequence="MKKK",
    )
    assert lysis.category == "Lysis"


def test_pangenomics_db_lifecycle_and_recovery(tmp_path: Path) -> None:
    from src.analysis.pan_genomics.db import PanGenomicsDB

    db = PanGenomicsDB(db_path=tmp_path / "pan_genomics.db")
    assert db.create_task(
        task_id="pan_t1",
        task_name="Test_Pan_1",
        sample_count=3,
        params={"identity_threshold": 0.5},
        status="queued",
    )
    assert db.create_task(
        task_id="pan_t2",
        task_name="Test_Pan_2",
        sample_count=2,
        params={"identity_threshold": 0.6},
        status="running",
    )
    db.update_progress("pan_t1", 40, "聚类中", status="running")
    t1 = db.get_task("pan_t1")
    assert t1 is not None
    assert t1["status"] == "running"
    assert t1["progress"] == 40
    assert t1["params"]["identity_threshold"] == 0.5

    incomplete = db.get_incomplete_tasks()
    assert {item["task_id"] for item in incomplete} == {"pan_t1", "pan_t2"}

    reset_cnt = db.reset_interrupted_tasks(exclude_task_ids=["pan_t2"])
    assert reset_cnt == 1
    assert _require_task(db.get_task("pan_t1"))["status"] == "cancelled"
    assert _require_task(db.get_task("pan_t2"))["status"] == "running"

    db.mark_completed(
        task_id="pan_t2",
        summary={"total_samples": 2, "total_clusters": 5},
        files={"result_json": "results/pan_genomics/pan_t2/result.json"},
        result_path="results/pan_genomics/pan_t2/result.json",
    )
    done = db.get_task("pan_t2")
    assert done is not None
    assert done["status"] == "completed"
    assert done["progress"] == 100
    assert done["summary"]["total_clusters"] == 5

    db.create_task("pan_t3", "Fail_Test", 2, status="queued")
    db.mark_failed("pan_t3", "boom")
    assert _require_task(db.get_task("pan_t3"))["status"] == "failed"
    assert _require_task(db.get_task("pan_t3"))["error_msg"] == "boom"

    tasks = db.list_tasks(limit=10)
    assert len(tasks) == 3
    assert db.rename_task("pan_t2", "Renamed_Pan_2") is True
    renamed_t2 = _require_task(db.get_task("pan_t2"))
    assert renamed_t2["task_name"] == "Renamed_Pan_2"
    assert db.rename_task("pan_not_exists", "NoOp") is False
    assert db.delete_task("pan_t3") is True
    assert db.get_task("pan_t3") is None


def test_pangenomics_default_name_and_rename_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.analysis.pan_genomics.db import PanGenomicsDB
    from src.analysis.pan_genomics.engine import PanGenomicsEngine
    from src.analysis.pan_genomics.manager import PanGenomicsManager
    from src.analysis.pan_genomics.queue import PanGenomicsQueue
    from src.backend.routes import pan_genomics as pan_route
    from src.core.broadcaster import broadcaster

    db = PanGenomicsDB(db_path=tmp_path / "pan_rename.db")
    queue = PanGenomicsQueue(max_workers=1, db=db)
    manager = PanGenomicsManager(root_dir=tmp_path, db=db, queue=queue, cache_max_size=4)

    async def _fake_broadcast(ev: str, data: Dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(broadcaster, "broadcast", _fake_broadcast)
    monkeypatch.setattr(
        PanGenomicsEngine,
        "_load_sample_features",
        lambda self, s: _make_sample_features(s.sample_id, s.sample_name, f"gene_{s.sample_id}"),
    )
    monkeypatch.setattr(pan_route, "get_pan_genomics_manager", lambda: manager)

    app = FastAPI()
    app.include_router(pan_route.router)

    with TestClient(app) as client:
        # 2 株未指定 task_name 时自动生成可读名称
        r2 = client.post(
            "/analysis/pan_genomics/run",
            json={
                "samples": [
                    {"sample_id": "S1", "sample_name": "Phage_Alpha", "source_type": "task"},
                    {"sample_id": "S2", "sample_name": "Phage_Beta", "source_type": "task"},
                ],
                "async_mode": False,
            },
        )
        assert r2.status_code == 200, r2.text
        tid2 = r2.json()["data"]["task_id"]
        st2 = client.get(f"/analysis/pan_genomics/{tid2}/status").json()["data"]
        assert "Phage_Alpha" in st2["task_name"]
        assert "Phage_Beta" in st2["task_name"]

        # 3 株未指定 task_name 时包含前两株及总数
        r3 = client.post(
            "/analysis/pan_genomics/run",
            json={
                "samples": [
                    {"sample_id": "S1", "sample_name": "Phage_A", "source_type": "task"},
                    {"sample_id": "S2", "sample_name": "Phage_B", "source_type": "task"},
                    {"sample_id": "S3", "sample_name": "Phage_C", "source_type": "task"},
                ],
                "async_mode": False,
            },
        )
        assert r3.status_code == 200, r3.text
        tid3 = r3.json()["data"]["task_id"]
        st3 = client.get(f"/analysis/pan_genomics/{tid3}/status").json()["data"]
        assert "Phage_A" in st3["task_name"]
        assert "Phage_B" in st3["task_name"]
        assert "3" in st3["task_name"]

        # 正常重命名
        r_rename = client.post(
            f"/analysis/pan_genomics/{tid2}/rename",
            json={"task_name": "  气单胞菌噬菌体对比组 A  "},
        )
        assert r_rename.status_code == 200, r_rename.text
        assert r_rename.json()["success"] is True
        assert r_rename.json()["data"]["task_name"] == "气单胞菌噬菌体对比组 A"

        hist = client.get("/analysis/pan_genomics/history").json()["data"]
        matched = next((item for item in hist if item["task_id"] == tid2), None)
        assert matched is not None
        assert matched["task_name"] == "气单胞菌噬菌体对比组 A"

        # 空白名称返回 400
        r_blank = client.post(
            f"/analysis/pan_genomics/{tid2}/rename",
            json={"task_name": "   "},
        )
        assert r_blank.status_code == 400

        # 不存在的任务返回 404
        r_missing = client.post(
            "/analysis/pan_genomics/pan_nonexistent/rename",
            json={"task_name": "有效名称"},
        )
        assert r_missing.status_code == 404


def test_heaps_law_100_permutations_deterministic_and_std() -> None:
    from src.analysis.pan_genomics.engine import PanGenomicsEngine
    from src.analysis.pan_genomics.types import OrthologGroup

    engine = PanGenomicsEngine()
    sample_ids = ["S1", "S2", "S3", "S4"]
    clusters = [
        OrthologGroup(
            group_id="OG_1",
            representative_product="major capsid",
            category="Head & Packaging",
            sample_count=4,
            total_genes=4,
            cluster_type="Core",
            samples_present=["S1", "S2", "S3", "S4"],
            genes=[],
        ),
        OrthologGroup(
            group_id="OG_2",
            representative_product="tail fiber",
            category="Tail & Host Interaction",
            sample_count=2,
            total_genes=2,
            cluster_type="Accessory",
            samples_present=["S1", "S2"],
            genes=[],
        ),
        OrthologGroup(
            group_id="OG_3",
            representative_product="uniq s3",
            category="Other Functional",
            sample_count=1,
            total_genes=1,
            cluster_type="Unique",
            samples_present=["S3"],
            genes=[],
        ),
        OrthologGroup(
            group_id="OG_4",
            representative_product="uniq s4",
            category="Other Functional",
            sample_count=1,
            total_genes=1,
            cluster_type="Unique",
            samples_present=["S4"],
            genes=[],
        ),
    ]

    res1 = engine._calculate_heaps_law_and_dilution_curve(clusters, sample_ids)
    res2 = engine._calculate_heaps_law_and_dilution_curve(clusters, sample_ids)
    assert res1 == res2
    assert res1["n_permutations"] == 100
    assert "alpha" in res1 and "gamma" in res1
    assert res1["alpha"] == round(1.0 - res1["gamma"], 3)
    curve = res1["dilution_curve"]
    assert len(curve) == 4
    for pt in curve:
        assert "n" in pt
        assert "pan_count" in pt
        assert "core_count" in pt
        assert "mean" in pt
        assert "std" in pt
        assert pt["std"] >= 0.0
    # 至少中间步长在非对称簇分布下 std > 0
    assert any(pt["std"] > 0.0 for pt in curve[:-1])

    # 边界：少于 2 个样本与零簇退化情况不抛异常
    assert engine._calculate_heaps_law_and_dilution_curve(clusters, ["S1"]) == {}
    deg = engine._calculate_heaps_law_and_dilution_curve([], ["S1", "S2"])
    assert deg["n_permutations"] == 100
    assert deg["gamma"] == 0.3


def test_upgma_contract_and_ani_tool_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.analysis.pan_genomics.ani_calculator import OrthoANICalculator
    from src.analysis.pan_genomics.clustering_tree import upgma_hierarchical_clustering
    from src.workbench.models.tool_config import ToolConfig

    ordered, tree = upgma_hierarchical_clustering({"S1": {"S1": 100.0}}, ["S1"])
    assert ordered == ["S1"]
    assert tree == {"nodes": [], "ordered_ids": ["S1"]}

    sim = {
        "S1": {"S1": 100.0, "S2": 95.0, "S3": 40.0},
        "S2": {"S1": 95.0, "S2": 100.0, "S3": 42.0},
        "S3": {"S1": 40.0, "S2": 42.0, "S3": 100.0},
    }
    ordered3, tree3 = upgma_hierarchical_clustering(sim, ["S1", "S2", "S3"])
    assert set(ordered3) == {"S1", "S2", "S3"}
    assert tree3["ordered_ids"] == ordered3
    assert "root" in tree3 and "merge_steps" in tree3
    root = tree3["root"]
    assert set(root["leaves"]) == {"S1", "S2", "S3"}
    assert "left" in root and "right" in root
    assert "height" in root and "distance" in root

    # 验证 _resolve_blastn_binary 优先使用 ToolConfig.resolve_bio_tool 并通过 _is_runnable_blastn 探测
    fake_bin = str(Path("fake_tools") / "blastn.exe")
    monkeypatch.setattr(ToolConfig, "resolve_bio_tool", classmethod(lambda cls, name: Path(fake_bin)))
    monkeypatch.setattr(OrthoANICalculator, "_is_runnable_blastn", staticmethod(lambda p: p == fake_bin))
    assert OrthoANICalculator._resolve_blastn_binary() == fake_bin


def test_pangenomics_engine_progress_cancel_and_root_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.analysis.pan_genomics.engine import PanGenomicsEngine
    from src.analysis.pan_genomics.types import PanGenomicsRunRequest, SampleInputItem

    engine = PanGenomicsEngine(root_dir=tmp_path)
    default_engine = PanGenomicsEngine()
    assert default_engine.root_dir == Path(__file__).resolve().parents[1]

    req = PanGenomicsRunRequest(
        samples=[
            SampleInputItem(sample_id="S1", sample_name="Phage_1", source_type="task"),
            SampleInputItem(sample_id="S2", sample_name="Phage_2", source_type="task"),
        ],
        threads=2,
    )

    monkeypatch.setattr(
        engine,
        "_load_sample_features",
        lambda s: _make_sample_features(s.sample_id, s.sample_name, f"hypothetical_{s.sample_id}"),
    )

    observed_threads: List[int | None] = []
    orig_get_workers = engine._get_max_workers

    def _spy_workers(user_threads: int | None = None) -> int:
        observed_threads.append(user_threads)
        return orig_get_workers(user_threads)

    monkeypatch.setattr(engine, "_get_max_workers", _spy_workers)

    progress_events: List[tuple[int, str]] = []
    res = engine.run_analysis(
        req,
        task_id="pan_custom_001",
        progress_callback=lambda pct, msg: progress_events.append((pct, msg)),
        is_cancelled=lambda: False,
    )
    assert res.task_id == "pan_custom_001"
    assert observed_threads and observed_threads[0] == 2
    assert len(progress_events) >= 4
    assert (tmp_path / "results" / "pan_genomics" / "pan_custom_001" / "result.json").is_file()
    assert res.tail_proteins and all(tp.category == "Tail & Host Interaction" for tp in res.tail_proteins)
    assert res.lysis_proteins and all(lp.category == "Lysis" for lp in res.lysis_proteins)

    with pytest.raises(InterruptedError):
        engine.run_analysis(req, task_id="pan_cancel_001", is_cancelled=lambda: True)


def test_pangenomics_manager_lru_disk_reload_and_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.analysis.pan_genomics.db import PanGenomicsDB
    from src.analysis.pan_genomics.engine import PanGenomicsEngine
    from src.analysis.pan_genomics.manager import PanGenomicsManager
    from src.analysis.pan_genomics.queue import PanGenomicsQueue
    from src.analysis.pan_genomics.types import PanGenomicsRunRequest, SampleInputItem
    from src.backend.routes import pan_genomics as pan_route
    from src.core.broadcaster import broadcaster

    db = PanGenomicsDB(db_path=tmp_path / "pan.db")
    queue = PanGenomicsQueue(max_workers=1, db=db)
    manager = PanGenomicsManager(root_dir=tmp_path, db=db, queue=queue, cache_max_size=2)

    events: List[tuple[str, Dict[str, Any]]] = []

    async def _fake_broadcast(ev: str, data: Dict[str, Any]) -> None:
        events.append((ev, data))

    monkeypatch.setattr(broadcaster, "broadcast", _fake_broadcast)
    monkeypatch.setattr(
        PanGenomicsEngine,
        "_load_sample_features",
        lambda self, s: _make_sample_features(s.sample_id, s.sample_name, f"gene_{s.sample_id}"),
    )
    monkeypatch.setattr(pan_route, "get_pan_genomics_manager", lambda: manager)

    app = FastAPI()
    app.include_router(pan_route.router)

    with TestClient(app) as client:
        # 1. 同步兼容模式 POST /run (async_mode=False)
        payload_sync = {
            "samples": [
                {"sample_id": "S1", "sample_name": "Phage_1", "source_type": "task"},
                {"sample_id": "S2", "sample_name": "Phage_2", "source_type": "task"},
            ],
            "task_name": "Sync_Pan_Test",
            "async_mode": False,
        }
        r1 = client.post("/analysis/pan_genomics/run", json=payload_sync)
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["success"] is True
        tid1 = d1["data"]["task_id"]
        assert d1["data"]["summary"]["total_samples"] == 2

        # 2. 异步提交 POST /submit，再多提交 2 个任务触发 LRU 缓存淘汰 (cache_max_size=2)
        r_sub = client.post(
            "/analysis/pan_genomics/submit",
            json={**payload_sync, "task_name": "Async_Pan_2"},
        )
        assert r_sub.status_code == 200, r_sub.text
        tid2 = r_sub.json()["task_id"]
        assert r_sub.json()["status"] == "queued"

        r_async_run = client.post(
            "/analysis/pan_genomics/run",
            json={**payload_sync, "task_name": "Async_Pan_3", "async_mode": True},
        )
        assert r_async_run.status_code == 200
        tid3 = r_async_run.json()["task_id"]

        for tid in (tid2, tid3):
            for _ in range(200):
                st = client.get(f"/analysis/pan_genomics/{tid}/status").json()["data"]
                if st["status"] == "completed":
                    break
                time.sleep(0.05)
            assert client.get(f"/analysis/pan_genomics/{tid}/status").json()["data"]["status"] == "completed"

        # 确认 LRU 上限生效（缓存最多保留 2 个，tid1 已被淘汰）
        assert len(manager._results_cache) <= 2
        assert tid1 not in manager._results_cache

        # 重启/缓存未命中后依然能从磁盘 result.json 回读反序列化，返回 200 而非 404
        res1 = client.get(f"/analysis/pan_genomics/{tid1}/result")
        assert res1.status_code == 200
        assert res1.json()["data"]["task_id"] == tid1

        csv_res = client.get(f"/analysis/pan_genomics/{tid1}/export/csv")
        assert csv_res.status_code == 200
        assert "Ortholog_Group" in csv_res.text

        hist = client.get("/analysis/pan_genomics/history").json()
        assert hist["success"] is True
        assert len(hist["data"]) >= 3

        q_stat = client.get("/analysis/pan_genomics/queue/status").json()
        assert q_stat["success"] is True
        assert "is_busy" in q_stat["data"]

        # 验证队列事件与进度事件被广播
        ev_names = {ev for ev, _ in events}
        assert "pan_genomics_queue_update" in ev_names
        assert "pan_genomics_progress" in ev_names
        assert "pan_genomics_completed" in ev_names

        # 删除任务同步清理 DB 和磁盘目录
        del_r = client.delete(f"/analysis/pan_genomics/{tid1}")
        assert del_r.status_code == 200
        assert not (tmp_path / "results" / "pan_genomics" / tid1).exists()
        assert client.get(f"/analysis/pan_genomics/{tid1}/result").status_code == 404

    # 额外验证排队取消
    async def _test_cancel() -> None:
        gate = threading.Event()

        def _blocking_run(self_eng: Any, req_arg: PanGenomicsRunRequest, **kwargs: Any) -> Any:
            if kwargs.get("is_cancelled") and kwargs["is_cancelled"]():
                raise InterruptedError("cancelled")
            gate.wait(timeout=3.0)
            return PanGenomicsEngine.run_analysis(self_eng, req_arg, **kwargs)

        req_obj = PanGenomicsRunRequest(
            samples=[
                SampleInputItem(sample_id="S1", sample_name="P1"),
                SampleInputItem(sample_id="S2", sample_name="P2"),
            ]
        )
        monkeypatch.setattr(PanGenomicsEngine, "run_analysis", _blocking_run)
        local_queue = PanGenomicsQueue(max_workers=1, db=db)
        local_mgr = PanGenomicsManager(root_dir=tmp_path, db=db, queue=local_queue, cache_max_size=4)
        try:
            a1 = await local_mgr.submit_task(req_obj)
            await asyncio.sleep(0.05)
            a2 = await local_mgr.submit_task(req_obj)
            cancel_res = await local_mgr.cancel_task(a2["task_id"])
            assert cancel_res["status"] == "cancelled"
            assert _require_task(db.get_task(a2["task_id"]))["status"] == "cancelled"
            gate.set()
            for _ in range(40):
                st = db.get_task(a1["task_id"])
                if st and st["status"] in ("completed", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.05)
        finally:
            gate.set()
            for w in local_queue._workers:
                w.cancel()

    asyncio.run(_test_cancel())


def test_phylo_executor_queue_protection_snapshot_and_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.routes import phylo as phylo_route
    from src.phylo.models.errors import PhyloError
    from src.phylo.models.schemas import PhyloJobConfig
    from src.phylo.pipeline.executor import PhyloJobExecutor
    from src.phylo.storage.archive_store import PhyloArchiveStore

    store = PhyloArchiveStore(base_dir=tmp_path / "phylo_store")
    # 校验 WAL 模式已启用
    with store._connect() as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

    fasta_content = (
        ">Seq_A\n" + "ATGCGTACGTAGCTAGCTAG" * 10 + "\n"
        ">Seq_B\n" + "ATGCGTACGTAGCTAGCTGG" * 10 + "\n"
        ">Seq_C\n" + "ATGCGTACGTAGTTAGCTAG" * 10 + "\n"
        ">Seq_D\n" + "TTACGTGCATAGCTCGCTAG" * 10 + "\n"
    )
    store.save_pasted_sequences(fasta_content, "panel.fasta")

    executor = PhyloJobExecutor(store=store, max_concurrent_jobs=1, max_queue_size=2)
    orig_store = executor.store
    orig_max_conc = executor.max_concurrent_jobs
    orig_max_q = executor.max_queue_size
    executor.store = store
    executor.max_concurrent_jobs = 1
    executor.max_queue_size = 2

    emitted: List[tuple[str, Dict[str, Any]]] = []
    orig_cb = executor.on_event
    executor.set_event_callback(lambda ev, data: emitted.append((ev, data)))

    # 阻断第一个任务的执行，构造真实并发排队场景
    job1_started = threading.Event()
    release_job1 = threading.Event()
    orig_run_worker = executor._run_job_worker

    def _controlled_worker(
        job_id: str,
        records: Any,
        handle: Any,
        *,
        dispatch_next: bool = True,
    ) -> None:
        if not job1_started.is_set():
            job1_started.set()
            release_job1.wait(timeout=5.0)
        orig_run_worker(job_id, records, handle, dispatch_next=dispatch_next)

    monkeypatch.setattr(executor, "_run_job_worker", _controlled_worker)
    monkeypatch.setattr(phylo_route, "get_phylo_store", lambda: store)

    cfg = PhyloJobConfig(
        title="Queued_Tree",
        track="gene",
        msa="none",
        engine="bionj",
        model="jc69",
        bootstrap=0,
        threads=1,
        use_gpu=False,
    )

    try:
        # 1. 第 1 个任务进入 active
        r1 = executor.submit_job(cfg)
        assert job1_started.wait(timeout=3.0)
        assert r1.queue_position is None

        # 2. 第 2 个任务排队 position=1，且工作目录写入 queued_input.fasta 快照
        r2 = executor.submit_job(cfg)
        assert r2.status == "pending"
        assert r2.queue_position == 1
        snap_file = Path(r2.job_dir) / "queued_input.fasta"
        assert snap_file.is_file()
        assert "Seq_A" in snap_file.read_text(encoding="utf-8")

        # 3. 第 3 个任务排队 position=2
        r3 = executor.submit_job(cfg)
        assert r3.status == "pending"
        assert r3.queue_position == 2

        # 4. 第 4 个任务超出 max_queue_size=2 -> 抛出 QUEUE_FULL，且 HTTP 路由映射 429
        with pytest.raises(PhyloError) as exc_info:
            executor.submit_job(cfg)
        assert exc_info.value.code == "QUEUE_FULL"

        app = FastAPI()
        app.include_router(phylo_route.router)
        client = TestClient(app)
        resp_full = client.post("/api/phylo/jobs", json=cfg.model_dump())
        assert resp_full.status_code == 429

        # 验证 /api/phylo/queue/status
        q_resp = client.get("/api/phylo/queue/status")
        assert q_resp.status_code == 200
        q_data = q_resp.json()
        assert q_data["running_count"] == 1
        assert q_data["queued_count"] == 2
        assert [q["job_id"] for q in q_data["queued_jobs"]] == [r2.job_id, r3.job_id]

        # 5. 取消排队中的 r3
        assert executor.cancel_job(r3.job_id) is True
        r3_db = store.get_job(r3.job_id)
        assert r3_db is not None and r3_db.status == "cancelled"

        # 6. 清空工作区原文件后释放 r1，验证 r2 依靠 queued_input.fasta 仍能自动拉起并完成！
        store.clear_workspace()
        release_job1.set()

        final_r2 = None
        for _ in range(80):
            rec2 = store.get_job(r2.job_id)
            if rec2 and rec2.status in ("completed", "failed", "cancelled"):
                final_r2 = rec2
                break
            time.sleep(0.1)

        assert final_r2 is not None
        assert final_r2.status == "completed", final_r2.error
        assert final_r2.newick and "Seq_A" in final_r2.newick

        # 确认 phylo_queue_update 事件已触发
        assert any(ev == "phylo_queue_update" for ev, _ in emitted)
    finally:
        release_job1.set()
        for _ in range(30):
            if not executor.get_active_jobs():
                break
            time.sleep(0.05)
        with executor._jobs_lock:
            executor._pending_queue.clear()
            executor._active_jobs.clear()
        executor.store = orig_store
        executor.max_concurrent_jobs = orig_max_conc
        executor.max_queue_size = orig_max_q
        executor.on_event = orig_cb
