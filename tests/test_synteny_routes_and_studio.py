# -*- coding: utf-8 -*-
"""
共线性分析 REST 路由与科研绘图工坊共线性渲染升级集成测试（先写测试后实现）。
"""
from __future__ import annotations

import random
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline


def _revcomp(seq: str) -> str:
    return seq.translate(str.maketrans("ACGT", "TGCA"))[::-1]


def _make_pair_fastas(tmp_path: Path) -> tuple[Path, Path]:
    rng = random.Random(77)
    s1 = "".join(rng.choice("ACGT") for _ in range(4500))
    s2 = "".join(rng.choice("ACGT") for _ in range(4500))
    s3 = "".join(rng.choice("ACGT") for _ in range(4500))
    ins = "".join(rng.choice("ACGT") for _ in range(1600))

    f1 = tmp_path / "asm_A.fasta"
    f2 = tmp_path / "asm_B.fasta"
    f1.write_text(f">ref_c1\n{s1 + s2 + s3}\n", encoding="utf-8")
    f2.write_text(f">qry_c1\n{s1 + _revcomp(s2) + ins + s3}\n", encoding="utf-8")
    return f1, f2


def test_synteny_rest_routes_full_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证 /api/analysis/synteny 全部 REST 端点：sources、run、history、status、result、rename、export、extract-region、delete。"""
    from src.analysis.synteny.db import SyntenyDB
    from src.analysis.synteny.manager import SyntenyManager
    from src.analysis.synteny.queue import SyntenyQueue
    from src.backend.routes import synteny as synteny_route

    db = SyntenyDB(tmp_path / "synteny_route.db")
    queue = SyntenyQueue(max_workers=1, db=db)
    mgr = SyntenyManager(root_dir=tmp_path, db=db, queue=queue, force_fallback_aligner=True)
    monkeypatch.setattr(synteny_route, "get_synteny_manager", lambda: mgr)

    app = FastAPI()
    app.include_router(synteny_route.router, prefix="/api")

    f1, f2 = _make_pair_fastas(tmp_path)

    with TestClient(app) as client:
        # 1. /sources 应返回标准结构及 capabilities
        src_resp = client.get("/api/analysis/synteny/sources")
        assert src_resp.status_code == 200
        src_body = src_resp.json()
        assert src_body["success"] is True
        assert "assemblies" in src_body["data"]
        assert "annotations" in src_body["data"]
        assert "biobank_samples" in src_body["data"]
        assert "capabilities" in src_body["data"]

        # 2. 少于 2 条基因组返回 422/400
        bad_resp = client.post(
            "/api/analysis/synteny/run",
            json={"genomes": [{"source_kind": "file", "source_id": "a", "file_path": str(f1)}]},
        )
        assert bad_resp.status_code in (400, 422)

        # 3. 正常同步运行
        run_resp = client.post(
            "/api/analysis/synteny/run",
            json={
                "task_name": "Route_Test_Run",
                "genomes": [
                    {"source_kind": "file", "source_id": "gA", "label": "AsmA", "file_path": str(f1)},
                    {"source_kind": "file", "source_id": "gB", "label": "AsmB", "file_path": str(f2)},
                ],
                "align_mode": "blastn",
                "comparison_scope": "adjacent",
                "include_ani_matrix": False,
                "min_identity": 70.0,
                "min_alignment_length": 250,
                "min_block_length": 400,
                "min_island_length": 1000,
            },
        )
        assert run_resp.status_code == 200, run_resp.text
        data = run_resp.json()["data"]
        task_id = data["task_id"]
        assert len(data["blocks"]) >= 2
        assert any(b["event_type"] == "inversion" for b in data["blocks"])

        # 4. history / status / result / rename
        hist = client.get("/api/analysis/synteny/history").json()
        assert any(item["task_id"] == task_id for item in hist["data"])

        st = client.get(f"/api/analysis/synteny/{task_id}/status").json()
        assert st["data"]["status"] == "completed"

        ren = client.post(f"/api/analysis/synteny/{task_id}/rename", json={"task_name": "Renamed_Route_Run"}).json()
        assert ren["data"]["task_name"] == "Renamed_Route_Run"

        # 5. TSV / PAF / Reordered FASTA 导出
        tsv_r = client.get(f"/api/analysis/synteny/{task_id}/export/tsv")
        assert tsv_r.status_code == 200
        assert "event_type" in tsv_r.text

        paf_r = client.get(f"/api/analysis/synteny/{task_id}/export/paf")
        assert paf_r.status_code == 200
        assert len(paf_r.text.strip().splitlines()) >= 2

        reord_r = client.get(f"/api/analysis/synteny/{task_id}/export/reordered-fasta/gB")
        assert reord_r.status_code == 200
        assert reord_r.text.startswith(">qry_c1")

        # 6. 区间提取（用于特异岛一键发 BLAST）
        ext_r = client.post(
            f"/api/analysis/synteny/{task_id}/extract-region",
            json={"genome_id": "gB", "start": 100, "end": 499, "use_reordered": True},
        )
        assert ext_r.status_code == 200
        ext_fasta = ext_r.json()["data"]["fasta"]
        seq_only = "".join(ln.strip() for ln in ext_fasta.splitlines() if not ln.startswith(">"))
        assert len(seq_only) == 400

        # 7. 队列 pause/resume/status
        assert client.post("/api/analysis/synteny/queue/pause").json()["data"]["paused"] is True
        assert client.post("/api/analysis/synteny/queue/resume").json()["data"]["paused"] is False

        # 8. 删除
        del_r = client.delete(f"/api/analysis/synteny/{task_id}")
        assert del_r.status_code == 200
        assert client.get(f"/api/analysis/synteny/{task_id}/result").status_code == 404


def test_figure_studio_synteny_supports_synteny_task_and_fasta_ribbon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """验证科研绘图工坊 /api/figure-studio/render/synteny 可直接从共线性任务与拼接 FASTA 渲染核苷酸丝带图。"""
    from src.analysis.synteny.db import SyntenyDB
    from src.analysis.synteny.manager import SyntenyManager
    from src.analysis.synteny.queue import SyntenyQueue
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest
    from src.backend.routes import figure_studio as studio_route
    from src.figure_studio import data_bridge

    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: tmp_path / "studio_out")
    db = SyntenyDB(tmp_path / "syn_studio.db")
    queue = SyntenyQueue(max_workers=1, db=db)
    mgr = SyntenyManager(root_dir=tmp_path, db=db, queue=queue, force_fallback_aligner=True)
    monkeypatch.setattr(data_bridge, "get_synteny_manager", lambda: mgr)

    f1, f2 = _make_pair_fastas(tmp_path)

    # 先跑一条共线性任务
    import asyncio

    async def _seed():
        await mgr.initialize_queue_worker()
        res = await mgr.run_and_wait(
            SyntenyRunRequest(
                task_name="Seed_For_Studio",
                genomes=[
                    SyntenyGenomeSource(source_kind="file", source_id="g1", label="Asm1", file_path=str(f1)),
                    SyntenyGenomeSource(source_kind="file", source_id="g2", label="Asm2", file_path=str(f2)),
                ],
                align_mode="blastn",
                include_ani_matrix=False,
                min_alignment_length=250,
                min_block_length=400,
            )
        )
        await queue.stop_workers()
        return res

    seeded = asyncio.run(_seed())

    app = FastAPI()
    app.include_router(studio_route.router)

    with TestClient(app) as client:
        # 1. /sources 应包含 synteny_tasks 与 assembly_tasks 字段
        src_r = client.get("/api/figure-studio/sources")
        assert src_r.status_code == 200
        src_json = src_r.json()
        assert "synteny_tasks" in src_json
        assert "assembly_tasks" in src_json
        assert any(t["task_id"] == seeded.task_id for t in src_json["synteny_tasks"])

        # 2. 通过 synteny_task_id 渲染 nucleotide_ribbon 出版图
        r1 = client.post(
            "/api/figure-studio/render/synteny",
            json={
                "mode": "nucleotide_ribbon",
                "synteny_task_id": seeded.task_id,
                "title": "Synteny From Task",
                "formats": ["svg", "png"],
                "dpi": 150,
            },
        )
        assert r1.status_code == 200, r1.text
        figs1 = r1.json()["figures"]
        assert {f["format"] for f in figs1} == {"svg", "png"}

        # 3. 直接传入两份未注释 FASTA 渲染核苷酸丝带图
        r2 = client.post(
            "/api/figure-studio/render/synteny",
            json={
                "mode": "nucleotide_ribbon",
                "fasta_paths": [str(f1), str(f2)],
                "min_identity": 70.0,
                "title": "Synteny From FASTA",
                "formats": ["svg"],
                "dpi": 150,
            },
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["figures"][0]["format"] == "svg"


def test_duplicate_genome_labels_disambiguated_and_studio_assembly_labels_resolved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """验证同名基因组自动附加类型与序号后缀，且绘图工坊传入 assembly_task_ids 时保留可读任务名而非原始 task_id。"""
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import SyntenyGenomeSource, SyntenyRunRequest
    from src.backend.routes import figure_studio as studio_route
    from src.figure_studio import data_bridge

    f1, f2 = _make_pair_fastas(tmp_path)

    # 1. 验证 SyntenyEngine 重名消歧逻辑
    engine = SyntenyEngine(root_dir=tmp_path, force_fallback_aligner=True)
    res = engine.run_analysis(
        SyntenyRunRequest(
            task_name="Dup_Label_Check",
            genomes=[
                SyntenyGenomeSource(
                    source_kind="file",
                    source_id="Assembly_1798559865819",
                    label="HP75_5_asm",
                    file_path=str(f1),
                    sample_type="BACTERIA",
                ),
                SyntenyGenomeSource(
                    source_kind="file",
                    source_id="Assembly_1798561570921",
                    label="HP75_5_asm",
                    file_path=str(f2),
                    sample_type="PHAGE",
                ),
            ],
            align_mode="blastn",
            include_ani_matrix=False,
            min_alignment_length=250,
            min_block_length=400,
        )
    )
    labels = [g.label for g in res.genomes]
    assert labels == ["HP75_5_asm (BACTERIA·#1)", "HP75_5_asm (PHAGE·#2)"]

    # 2. 验证 figure_studio 构造 SyntenyGenomeSource 时传空 label，交由 loader 解析真实任务名
    from src.analysis.synteny import loader as synteny_loader

    fake_tasks = {
        "Assembly_1798559865819": {
            "id": "Assembly_1798559865819",
            "name": "HP75_5_asm",
            "sample_type": "BACTERIA",
            "status": "completed",
        },
        "Assembly_1798561570921": {
            "id": "Assembly_1798561570921",
            "name": "HP75_5_asm",
            "sample_type": "PHAGE",
            "status": "completed",
        },
    }
    fake_fastas = {
        "Assembly_1798559865819": f1,
        "Assembly_1798561570921": f2,
    }

    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: tmp_path / "studio_out_lbl")
    monkeypatch.setattr(
        synteny_loader.assembly_db,
        "get_task",
        lambda tid: fake_tasks.get(tid),
    )
    monkeypatch.setattr(
        synteny_loader,
        "find_assembly_fasta_core",
        lambda tid, _task_dir, prefer_standardized=True: fake_fastas.get(tid),
    )
    monkeypatch.setattr(
        "src.analysis.synteny.engine.SyntenyEngine.__init__",
        lambda self, root_dir=None, force_fallback_aligner=False: (
            setattr(self, "root_dir", tmp_path),
            setattr(self, "aligner", engine.aligner),
            None,
        )[2],
    )

    captured_labels: list[str] = []
    orig_render = studio_route.SyntenyRibbonRenderer.render_from_synteny_result

    def _spy_render(*, synteny_result, out_dir, req):
        captured_labels.extend(g.label for g in synteny_result.genomes)
        return orig_render(synteny_result=synteny_result, out_dir=out_dir, req=req)

    monkeypatch.setattr(
        studio_route.SyntenyRibbonRenderer,
        "render_from_synteny_result",
        staticmethod(_spy_render),
    )

    app = FastAPI()
    app.include_router(studio_route.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/figure-studio/render/synteny",
            json={
                "mode": "nucleotide_ribbon",
                "assembly_task_ids": ["Assembly_1798559865819", "Assembly_1798561570921"],
                "min_identity": 70.0,
                "title": "Assembly Real Label Check",
                "formats": ["svg"],
                "dpi": 150,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["figures"][0]["format"] == "svg"
        assert captured_labels == ["HP75_5_asm (BACTERIA·#1)", "HP75_5_asm (PHAGE·#2)"]


def test_figure_studio_synteny_similarity_order_uses_all_vs_all_for_multi_assemblies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """当拼接/FASTA 来源 >= 3 株且 track_order='similarity' 时，路由应自动启用 all_vs_all 与 ANI 矩阵计算并返回排序结果元数据。"""
    from src.analysis.synteny import loader as synteny_loader
    from src.analysis.synteny.engine import SyntenyEngine
    from src.analysis.synteny.types import (
        ContigSegment,
        SyntenyBlock,
        SyntenyGenomeTrack,
        SyntenyPairMetrics,
        SyntenyResult,
    )
    from src.backend.routes import figure_studio as studio_route
    from src.figure_studio import data_bridge

    f1, f2 = _make_pair_fastas(tmp_path)
    f3 = tmp_path / "asm_C.fasta"
    f3.write_text(f1.read_text(encoding="utf-8"), encoding="utf-8")

    fake_tasks = {
        tid: {"id": tid, "name": lbl, "sample_type": "PHAGE", "status": "completed"}
        for tid, lbl in (("A1", "Asm1"), ("A2", "Asm2"), ("A3", "Asm3"))
    }
    fake_fastas = {"A1": f1, "A2": f2, "A3": f3}

    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: tmp_path / "studio_order")
    monkeypatch.setattr(synteny_loader.assembly_db, "get_task", lambda tid: fake_tasks.get(tid))
    monkeypatch.setattr(
        synteny_loader,
        "find_assembly_fasta_core",
        lambda tid, _task_dir, prefer_standardized=True: fake_fastas.get(tid),
    )

    captured_reqs: list[object] = []

    def _fake_run_analysis(self, syn_req):
        captured_reqs.append(syn_req)
        tracks = [
            SyntenyGenomeTrack(
                genome_id=f"g{i}",
                label=f"Asm{i}",
                source_kind="assembly",
                source_id=f"A{i}",
                total_length=15000,
                contig_count=1,
                n50=15000,
                gc_percent=50.0,
                contigs=[
                    ContigSegment(
                        contig_id="c1",
                        original_index=0,
                        display_order=0,
                        length=15000,
                        gc_percent=50.0,
                        offset_start=0,
                        offset_end=15000,
                    )
                ],
            )
            for i in (1, 2, 3)
        ]
        return SyntenyResult(
            task_id="T_SIM_3",
            task_name="Sim 3",
            created_at="2026-12-31 11:20:00",
            reference_genome_id="g1",
            align_mode="hybrid",
            comparison_scope=syn_req.comparison_scope,
            genomes=tracks,
            suggested_order=["g1", "g3", "g2"],
            pair_metrics=[
                SyntenyPairMetrics(genome_a="g1", genome_b="g3", is_adjacent=False, block_count=1, ani=99.9),
                SyntenyPairMetrics(genome_a="g3", genome_b="g2", is_adjacent=True, block_count=1, ani=88.0),
            ],
            blocks=[
                SyntenyBlock(
                    block_id="B1",
                    target_genome_id="g1",
                    query_genome_id="g3",
                    target_contig="c1",
                    query_contig="c1",
                    t_start=1,
                    t_end=12000,
                    q_start=1,
                    q_end=12000,
                    strand="+",
                    identity=99.9,
                    length_bp=12000,
                    event_type="collinear",
                ),
                SyntenyBlock(
                    block_id="B2",
                    target_genome_id="g3",
                    query_genome_id="g2",
                    target_contig="c1",
                    query_contig="c1",
                    t_start=1,
                    t_end=8000,
                    q_start=1,
                    q_end=8000,
                    strand="+",
                    identity=88.0,
                    length_bp=8000,
                    event_type="collinear",
                ),
            ],
        )

    monkeypatch.setattr(SyntenyEngine, "run_analysis", _fake_run_analysis)

    app = FastAPI()
    app.include_router(studio_route.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/figure-studio/render/synteny",
            json={
                "mode": "nucleotide_ribbon",
                "track_order": "similarity",
                "assembly_task_ids": ["A1", "A2", "A3"],
                "min_identity": 70.0,
                "title": "Sim Order Route Check",
                "formats": ["svg"],
                "dpi": 120,
            },
        )
        assert resp.status_code == 200, resp.text
        assert len(captured_reqs) == 1
        assert captured_reqs[0].comparison_scope == "all_vs_all"
        assert captured_reqs[0].include_ani_matrix is True
        meta = resp.json()["metadata"]
        assert meta["track_order_used"] == "similarity"
        assert meta["ordered_labels"] == ["Asm1", "Asm3", "Asm2"]
