# -*- coding: utf-8 -*-
"""
Phase 1 W1.1 离线集成测试：
覆盖 CheckV 接入组装、assembly_report / metrics / routes 对接、前噬菌体发现工作台、
噬菌体结构完整度门控 T1.1 与系统发育参考策展器。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.core.bio_services.checkv_service import CheckVContigQuality, CheckVRunResult

pytestmark = pytest.mark.offline


def _synth_dna(length: int, motif: str = "ATGAAATTGCATGGCTAGCTAGCTAGCTAG") -> str:
    return (motif * ((length // len(motif)) + 1))[:length]


# ---------------------------------------------------------------------------
# 1. assembly_report & metrics_service & routes/assembly.py & AssemblyManager
# ---------------------------------------------------------------------------


def test_assembly_report_parse_checkv_priority_and_json_fallback(tmp_path: Path) -> None:
    from src.backend.utils.assembly_report import AssemblyReportParser

    task_dir = tmp_path / "ASM_CHECKV_01"
    task_dir.mkdir(parents=True)

    # 1) 均不存在时返回 None
    assert AssemblyReportParser(task_dir)._parse_checkv() is None

    # 2) 仅存在 checkv_summary.json 时正常解析
    summary_json = task_dir / "checkv_summary.json"
    summary_json.write_text(
        json.dumps(
            {
                "status": "ok",
                "available": True,
                "primary": {
                    "contig_id": "contig_json",
                    "contig_length": 42000,
                    "provirus": "No",
                    "gene_count": 60,
                    "viral_genes": 55,
                    "host_genes": 0,
                    "checkv_quality": "High-quality",
                    "miuvig_quality": "High-quality",
                    "completeness": 96.5,
                    "completeness_method": "AAI-based",
                    "contamination": 0.0,
                    "kmer_freq": 1.0,
                    "warnings": "",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    parsed_json = AssemblyReportParser(task_dir)._parse_checkv()
    assert parsed_json is not None
    assert parsed_json["quality"] == "High-quality"
    assert parsed_json["completeness"] == 96.5
    assert parsed_json["gene_count"] == 60

    # 3) 存在旧布局 phageannotationstep/checkv_res/quality_summary.tsv 时优先于 json
    legacy_dir = task_dir / "phageannotationstep" / "checkv_res"
    legacy_dir.mkdir(parents=True)
    (legacy_dir / "quality_summary.tsv").write_text(
        "\n".join([
            "contig_id\tcontig_length\tprovirus\tgene_count\tviral_genes\thost_genes\tcheckv_quality\tmiuvig_quality\tcompleteness\tcompleteness_method\tcontamination\tkmer_freq\twarnings",
            "contig_legacy\t45000\tNo\t65\t60\t1\tMedium-quality\tGenome-fragment\t75.2\tHMM-based\t1.5\t1.0\t",
        ]) + "\n",
        encoding="utf-8",
    )
    parsed_legacy = AssemblyReportParser(task_dir)._parse_checkv()
    assert parsed_legacy is not None
    assert parsed_legacy["quality"] == "Medium-quality"
    assert parsed_legacy["completeness"] == 75.2
    assert parsed_legacy["viral_genes"] == 60

    # 4) 存在新布局 checkv_res/quality_summary.tsv 时最高优先级覆盖旧布局
    new_dir = task_dir / "checkv_res"
    new_dir.mkdir(parents=True)
    (new_dir / "quality_summary.tsv").write_text(
        "\n".join([
            "contig_id\tcontig_length\tprovirus\tgene_count\tviral_genes\thost_genes\tcheckv_quality\tmiuvig_quality\tcompleteness\tcompleteness_method\tcontamination\tkmer_freq\twarnings",
            "contig_new\t48500\tNo\t72\t70\t0\tComplete\tHigh-quality\t100.0\tDTR\t0.0\t1.0\t",
        ]) + "\n",
        encoding="utf-8",
    )
    parsed_new = AssemblyReportParser(task_dir)._parse_checkv()
    assert parsed_new is not None
    assert parsed_new["quality"] == "Complete"
    assert parsed_new["completeness"] == 100.0
    assert parsed_new["gene_count"] == 72


def test_build_assembly_result_payload_includes_checkv(tmp_path: Path) -> None:
    from src.backend.services.assembly_metrics_service import build_assembly_result_payload

    task_dir = tmp_path / "ASM_RES_01"
    asm_dir = task_dir / "assemblerstep" / "assembly_run"
    asm_dir.mkdir(parents=True)
    fasta_path = asm_dir / "assembly.fasta"
    fasta_path.write_text(f">contig_1 length=1200 depth=50.0x\n{_synth_dna(1200)}\n", encoding="utf-8")

    (task_dir / "checkv_summary.json").write_text(
        json.dumps(
            {
                "status": "ok",
                "available": True,
                "primary": {
                    "contig_id": "contig_1",
                    "checkv_quality": "High-quality",
                    "completeness": 97.4,
                    "contamination": 0.0,
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    mock_db = MagicMock()
    payload = asyncio.run(
        build_assembly_result_payload(
            "ASM_RES_01",
            {"name": "Demo", "status": "completed"},
            task_dir,
            assembly_db_obj=mock_db,
            depth_locks={},
        )
    )
    assert payload["checkv"] is not None
    assert payload["checkv"]["checkv_quality"] == "High-quality"
    assert payload["checkv"]["completeness"] == 97.4


def test_assembly_checkv_multi_contig_and_partial_circular_stats(tmp_path: Path) -> None:
    """多片段组装中仅部分环状时应精确返回 circular_contigs，且 CheckV 保留逐条明细并按最佳标准挑选 primary。"""
    from src.backend.services.assembly_metrics_service import build_assembly_result_payload
    from src.backend.utils.assembly_report import AssemblyReportParser
    from src.backend.utils.assembly_report_export import ReportExporter

    task_dir = tmp_path / "ASM_MULTI_01"
    asm_dir = task_dir / "assemblerstep" / "assembly_run"
    asm_dir.mkdir(parents=True)
    fasta_path = asm_dir / "assembly.fasta"
    fasta_path.write_text(
        f">scaf_1 length=5000 circular=false depth=500.0x\n{_synth_dna(5000)}\n"
        f">scaf_2 length=2000 circular=true depth=3000.0x\n{_synth_dna(2000)}\n"
        f">scaf_3 length=1000 circular=false depth=100.0x\n{_synth_dna(1000)}\n",
        encoding="utf-8",
    )
    # 故意省略 primary，验证会按 (completeness, viral_genes, contig_length) 选中 scaf_2 而非首条 scaf_1
    (task_dir / "checkv_summary.json").write_text(
        json.dumps(
            {
                "status": "ok",
                "available": True,
                "contigs": {
                    "scaf_1": {
                        "contig_id": "scaf_1",
                        "contig_length": 5000,
                        "provirus": "No",
                        "gene_count": 50,
                        "viral_genes": 2,
                        "host_genes": 40,
                        "checkv_quality": "Complete",
                        "miuvig_quality": "High-quality",
                        "completeness": 100.0,
                        "completeness_method": "DTR (high-confidence)",
                        "contamination": 0.0,
                    },
                    "scaf_2": {
                        "contig_id": "scaf_2",
                        "contig_length": 2000,
                        "provirus": "No",
                        "gene_count": 64,
                        "viral_genes": 57,
                        "host_genes": 0,
                        "checkv_quality": "High-quality",
                        "miuvig_quality": "High-quality",
                        "completeness": 100.0,
                        "completeness_method": "AAI-based (high-confidence)",
                        "contamination": 0.0,
                    },
                    "scaf_3": {
                        "contig_id": "scaf_3",
                        "contig_length": 1000,
                        "provirus": "No",
                        "gene_count": 1,
                        "viral_genes": 0,
                        "host_genes": 1,
                        "checkv_quality": "Not-determined",
                        "miuvig_quality": "Genome-fragment",
                        "completeness": None,
                        "completeness_method": "NA",
                        "contamination": 0.0,
                        "warnings": "no viral genes detected",
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    mock_db = MagicMock()
    payload = asyncio.run(
        build_assembly_result_payload(
            "ASM_MULTI_01",
            {"name": "MultiPhage", "status": "completed"},
            task_dir,
            assembly_db_obj=mock_db,
            depth_locks={},
        )
    )
    assert payload["stats"]["contigs"] == 3
    assert payload["stats"]["circular_contigs"] == 1
    assert payload["stats"]["is_circular"] is True
    assert payload["checkv"]["contig_id"] == "scaf_2"
    assert payload["checkv"]["evaluated_count"] == 3
    assert set(payload["checkv"]["contigs"].keys()) == {"scaf_1", "scaf_2", "scaf_3"}

    report = AssemblyReportParser(task_dir).generate_report()
    assert report["assembly"]["circular_count"] == 1
    assert report["checkv"]["contig_id"] == "scaf_2"
    assert report["checkv"]["evaluated_count"] == 3
    assert "scaf_1" in report["checkv"]["contigs"]

    html_path = ReportExporter(task_dir).export_html(report)
    html = html_path.read_text(encoding="utf-8")
    assert "部分环状 (1/3)" in html
    assert "scaf_2" in html
    assert "scaf_1" in html


def test_assembly_report_routes_and_path_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.api_server import app
    from src.backend.routes import assembly as assembly_route

    task_id = "ASM_ROUTE_01"
    task_dir = tmp_path / task_id
    asm_dir = task_dir / "assemblerstep" / "assembly_run"
    asm_dir.mkdir(parents=True)
    (asm_dir / "assembly.fasta").write_text(f">contig_1\n{_synth_dna(1500)}\n", encoding="utf-8")
    (task_dir / "checkv_summary.json").write_text(
        json.dumps(
            {
                "status": "ok",
                "available": True,
                "primary": {
                    "contig_id": "contig_1",
                    "contig_length": 1500,
                    "checkv_quality": "Complete",
                    "miuvig_quality": "High-quality",
                    "completeness": 100.0,
                    "completeness_method": "DTR",
                    "contamination": 0.0,
                    "gene_count": 3,
                    "viral_genes": 3,
                    "host_genes": 0,
                    "provirus": "No",
                    "kmer_freq": 1.0,
                },
            }
        ),
        encoding="utf-8",
    )

    def _fake_get_task_dir(tid: str) -> Path:
        return tmp_path / tid

    monkeypatch.setattr(assembly_route.AssemblyStorage, "get_task_dir", staticmethod(_fake_get_task_dir))
    monkeypatch.setattr("src.core.assembly_db.assembly_db.get_task", lambda _tid: None)

    with TestClient(app) as client:
        # 路径穿越校验
        bad_get = client.get("/api/assembly/report/..%2Fetc")
        assert bad_get.status_code == 400
        bad_post = client.post("/api/assembly/report/bad..id/export")
        assert bad_post.status_code == 400

        # 正常查询报告
        ok_get = client.get(f"/api/assembly/report/{task_id}")
        assert ok_get.status_code == 200
        data_get = ok_get.json()
        assert data_get["success"] is True
        assert data_get["report"]["checkv"]["quality"] == "Complete"
        assert data_get["report"]["checkv"]["completeness"] == 100.0

        # 正常导出 HTML
        ok_post = client.post(f"/api/assembly/report/{task_id}/export")
        assert ok_post.status_code == 200
        data_post = ok_post.json()
        assert data_post["success"] is True
        out_html = Path(data_post["report_path"])
        assert out_html.is_file()
        assert "Complete" in out_html.read_text(encoding="utf-8")


def test_assembly_manager_run_pipeline_executes_checkv_for_phage_and_gracefully_degrades(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.assembly.manager import AssemblyManager

    r1_file = tmp_path / "reads_1.fastq"
    r1_file.write_text("@r1\nATGC\n+\nIIII\n", encoding="utf-8")

    asm_fasta = tmp_path / "asm_out.fasta"
    asm_fasta.write_text(f">phage_1\n{_synth_dna(1000)}\n", encoding="utf-8")

    class _FakeAssemblerStep:
        last_error = ""

        def __init__(self, ctx: Any) -> None:
            self.context = ctx
            self.on_progress = None
            self.on_log = None

        async def execute(self) -> bool:
            self.context.update("assembly_fasta", str(asm_fasta))
            self.context.update(
                "assembly_stats",
                {"total_length": 1000, "contigs": 1, "n50": 1000, "gc_percent": 50.0},
            )
            return True

    mock_db = MagicMock()
    mock_db.get_task.return_value = None
    mock_broadcaster = MagicMock()
    mock_broadcaster.broadcast = AsyncMock()
    mock_broadcaster.broadcast_sync = MagicMock()

    monkeypatch.setattr("src.assembly.manager.AssemblerStep", _FakeAssemblerStep)
    monkeypatch.setattr("src.assembly.manager.assembly_db", mock_db)
    monkeypatch.setattr("src.assembly.manager.broadcaster", mock_broadcaster)

    mgr = AssemblyManager(project_root=tmp_path)

    # 1) CheckV 可用时，写入 checkv_summary.json 并注入 stats["checkv"]
    cv_ok = CheckVRunResult(
        status="ok",
        available=True,
        summary_tsv=str(tmp_path / "quality_summary.tsv"),
        contigs={
            "phage_1": CheckVContigQuality(
                contig_id="phage_1",
                contig_length=1000,
                checkv_quality="High-quality",
                completeness=95.5,
                contamination=0.0,
            )
        },
        primary=CheckVContigQuality(
            contig_id="phage_1",
            contig_length=1000,
            checkv_quality="High-quality",
            completeness=95.5,
            contamination=0.0,
        ),
    )
    with patch("src.assembly.manager.run_checkv_quality", return_value=cv_ok) as mocked_cv:
        res_ok = asyncio.run(
            mgr.run_pipeline(
                task_id="ASM_PHAGE_OK",
                sample_type="PHAGE",
                r1_input=str(r1_file),
                config={},
            )
        )
    assert mocked_cv.call_count == 1
    assert res_ok["status"] == "success"
    assert res_ok["stats"]["checkv"]["checkv_quality"] == "High-quality"
    assert res_ok["stats"]["checkv"]["completeness"] == 95.5
    summary_file = tmp_path / "results" / "assembly" / "ASM_PHAGE_OK" / "checkv_summary.json"
    assert summary_file.is_file()

    # 2) CheckV 不可用时，不阻塞组装完成
    cv_unavail = CheckVRunResult(status="unavailable", available=False, reason="no checkv db")
    with patch("src.assembly.manager.run_checkv_quality", return_value=cv_unavail):
        res_deg = asyncio.run(
            mgr.run_pipeline(
                task_id="ASM_PHAGE_UNAVAIL",
                sample_type="PHAGE",
                r1_input=str(r1_file),
                config={},
            )
        )
    assert res_deg["status"] == "success"
    assert "checkv" not in res_deg["stats"]


# ---------------------------------------------------------------------------
# 2. phage_finder: enable_checkv + export_scan_artifacts / manager
# ---------------------------------------------------------------------------


def test_phage_finder_enable_checkv_and_export_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.analysis.phage_finder import exporter as pf_exporter
    from src.analysis.phage_finder.db import PhageDiscoveryDB
    from src.analysis.phage_finder.exporter import export_scan_artifacts
    from src.analysis.phage_finder.manager import PhageDiscoveryManager
    from src.analysis.phage_finder.queue import PhageDiscoveryQueue
    from src.analysis.phage_finder.types import PhageScanRunRequest
    from src.phage_discovery.inference.types import PredictedRegion, ScanResult

    monkeypatch.setattr(pf_exporter, "_extract_orfs_in_slice", lambda _seq: [])

    req_default = PhageScanRunRequest(fasta_content=">c1\nATGC\n")
    assert req_default.enable_checkv is False

    req_on = PhageScanRunRequest(fasta_content=">c1\nATGC\n", enable_checkv=True)
    assert req_on.enable_checkv is True

    # 2A. 直接验证 export_scan_artifacts 接收 checkv_result
    seq_c1 = _synth_dna(18000)
    reg = PredictedRegion(
        contig_id="c1",
        start_bp=2000,
        end_bp=12000,
        peak_score=0.96,
        mean_score=0.90,
        window_count=5,
    )
    scan_res = ScanResult(
        contigs_bp={"c1": 18000},
        total_bp=18000,
        total_windows=8,
        raw_regions=[reg],
        verified_regions=[reg],
        gate_details=[],
        timings_sec={"total_sec": 0.1},
        region_profiles={},
    )
    cv_res = CheckVRunResult(
        status="ok",
        available=True,
        summary_tsv=str(tmp_path / "cv_summary.tsv"),
        contigs={
            "Phage_001|c1:2001-12000": CheckVContigQuality(
                contig_id="Phage_001|c1:2001-12000",
                contig_length=10000,
                checkv_quality="Medium-quality",
                completeness=68.4,
                contamination=1.2,
                viral_genes=12,
            )
        },
        primary=CheckVContigQuality(
            contig_id="Phage_001|c1:2001-12000",
            contig_length=10000,
            checkv_quality="Medium-quality",
            completeness=68.4,
            contamination=1.2,
            viral_genes=12,
        ),
    )

    out_dir = tmp_path / "results" / "phage_discovery" / "pd_export_01"
    exported = export_scan_artifacts(
        task_id="pd_export_01",
        task_name="PD_Export",
        model_info={"model_id": "student_v4_2", "version": "V4.2", "label": "Student V4.2"},
        device_used="cpu",
        apply_protein_gate=False,
        sequences={"c1": seq_c1},
        scan_result=scan_res,
        out_dir=out_dir,
        flank_bp=1000,
        project_root=tmp_path,
        checkv_result=cv_res,
    )
    assert exported["summary"]["checkv"]["available"] is True
    assert exported["summary"]["checkv"]["matched_count"] == 1
    assert exported["payload"]["regions"][0]["checkv"]["checkv_quality"] == "Medium-quality"
    assert exported["payload"]["regions"][0]["checkv"]["completeness"] == 68.4

    disk_json = json.loads((out_dir / "pd_export_01_result.json").read_text(encoding="utf-8"))
    assert disk_json["summary"]["checkv"]["status"] == "ok"
    assert disk_json["regions"][0]["checkv"]["completeness"] == 68.4

    # 验证 regions.tsv 既有核心列保持兼容
    tsv_header = (out_dir / "pd_export_01_regions.tsv").read_text(encoding="utf-8").splitlines()[0].split("\t")
    assert tsv_header[:6] == ["region_index", "region_id", "contig_id", "start_bp", "end_bp", "length_bp"]

    # 2B. 验证 PhageDiscoveryManager.execute_pipeline_task 在 enable_checkv=True 时调度 CheckV 并落盘
    models_dir = tmp_path / "models" / "full_v4" / "student_v4_2"
    models_dir.mkdir(parents=True)
    isolated_db = PhageDiscoveryDB(db_path=tmp_path / "db" / "pd.db")
    isolated_queue = PhageDiscoveryQueue(max_workers=1, db=isolated_db)
    mgr = PhageDiscoveryManager(project_root=tmp_path)
    mgr.db = isolated_db
    mgr.queue = isolated_queue

    class _MockScanner:
        @classmethod
        def from_model_dir(cls, *_args: Any, **_kwargs: Any) -> "_MockScanner":
            return cls()

        def scan_sequences(self, contig_seqs: Dict[str, str], **_kwargs: Any) -> ScanResult:
            cid, seq = next(iter(contig_seqs.items()))
            r = PredictedRegion(
                contig_id=cid,
                start_bp=2000,
                end_bp=12000,
                peak_score=0.95,
                mean_score=0.89,
                window_count=4,
            )
            return ScanResult(
                contigs_bp={cid: len(seq)},
                total_bp=len(seq),
                total_windows=6,
                raw_regions=[r],
                verified_regions=[r],
                gate_details=[],
                timings_sec={"total_sec": 0.05},
                region_profiles={},
            )

    fasta_in = tmp_path / "host.fasta"
    fasta_in.write_text(f">host_chr1\n{_synth_dna(16000)}\n", encoding="utf-8")

    task_id = "pd_mgr_cv_01"
    mgr_out_dir = tmp_path / "results" / "phage_discovery" / task_id
    mgr_out_dir.mkdir(parents=True)
    isolated_db.create_task(
        task_id=task_id,
        task_name="PD_Mgr_CheckV",
        model_id="student_v4_2",
        model_version="V4.2",
        device="cpu",
        apply_protein_gate=False,
        status="queued",
    )

    cv_mgr_res = CheckVRunResult(
        status="ok",
        available=True,
        summary_tsv=str(mgr_out_dir / "checkv_res" / "quality_summary.tsv"),
        contigs={
            "Phage_001|host_chr1:2001-12000": CheckVContigQuality(
                contig_id="Phage_001|host_chr1:2001-12000",
                contig_length=10000,
                checkv_quality="High-quality",
                completeness=94.0,
                contamination=0.0,
                viral_genes=15,
            )
        },
        primary=CheckVContigQuality(
            contig_id="Phage_001|host_chr1:2001-12000",
            contig_length=10000,
            checkv_quality="High-quality",
            completeness=94.0,
            contamination=0.0,
            viral_genes=15,
        ),
    )

    monkeypatch.setattr("src.analysis.phage_finder.manager.GenomeScanner", _MockScanner)
    monkeypatch.setattr("src.analysis.phage_finder.manager.run_checkv_quality", lambda *_a, **_kw: cv_mgr_res)

    async def _noop_broadcast(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr("src.analysis.phage_finder.manager.broadcaster.broadcast", _noop_broadcast)

    ctx = {
        "task_dir": str(mgr_out_dir),
        "staged_fasta_path": str(fasta_in),
        "model_info": {
            "model_id": "student_v4_2",
            "version": "V4.2",
            "label": "Student V4.2",
            "path": str(models_dir),
            "has_subbin_refiner": True,
            "has_unified_judge": False,
        },
        "resolved_device": "cpu",
        "workers": 1,
        "gate_resources": {},
        "device_fallback": False,
    }
    asyncio.run(mgr.execute_pipeline_task(task_id, PhageScanRunRequest(fasta_path=str(fasta_in), enable_checkv=True), ctx))

    task_res = mgr.get_task_result(task_id)
    assert task_res["result"]["summary"]["checkv"]["available"] is True
    assert task_res["result"]["regions"][0]["checkv"]["completeness"] == 94.0


# ---------------------------------------------------------------------------
# 3. phage_structure T1.1: CompletenessAssessment + evaluate_contig_completeness
# ---------------------------------------------------------------------------


def test_phage_structure_t1_1_checkv_completeness_gate_and_types(tmp_path: Path) -> None:
    from src.analysis.phage_structure.completeness_gate import evaluate_contig_completeness
    from src.analysis.phage_structure.manager import PhageStructureManager
    from src.analysis.phage_structure.morphotype_classifier import (
        build_connector_profile,
        build_module_matrix,
        classify_morphotype,
    )
    from src.analysis.phage_structure.types import (
        StructureBatchItemRequest,
        StructureBatchRunRequest,
        StructureProteinItem,
        StructureRunRequest,
    )

    req = StructureRunRequest(fasta_content=">p1\nATGC\n")
    assert req.enable_checkv is False

    batch_req = StructureBatchRunRequest(
        items=[StructureBatchItemRequest(source_mode="paste", fasta_content=">p1\nATGC\n")],
        enable_checkv=True,
    )
    mgr = PhageStructureManager(project_root=tmp_path)
    expanded = mgr._expand_batch_item_to_runs(batch_req.items[0], batch_req, 1)
    assert expanded[0].enable_checkv is True

    # 构造具备完整头部核心（MCP + Portal + TerL）且无长尾残骸的蛋白质集合
    head_intact_prots: List[StructureProteinItem] = [
        StructureProteinItem(
            locus_tag="H_POR",
            contig_id="c_head",
            start=100,
            end=1700,
            strand="+",
            length_aa=530,
            product="portal protein",
            structural_role="PORTAL",
            hmm_score=310.0,
            translation="M" * 530,
        ),
        StructureProteinItem(
            locus_tag="H_TERL",
            contig_id="c_head",
            start=1800,
            end=3400,
            strand="+",
            length_aa=530,
            product="terminase large subunit",
            structural_role="TERL",
            hmm_score=290.0,
            translation="M" * 530,
        ),
        StructureProteinItem(
            locus_tag="H_MCP",
            contig_id="c_head",
            start=3500,
            end=4700,
            strand="+",
            length_aa=400,
            product="major head protein",
            structural_role="MCP",
            hmm_score=330.0,
            translation="M" * 400,
        ),
    ]
    mm_head = build_module_matrix(head_intact_prots)
    cp_head = build_connector_profile(head_intact_prots)

    # 3A. checkv_entry=None 时保持原有启发式逻辑不变
    comp_heur = evaluate_contig_completeness(
        length_bp=40000,
        proteins=head_intact_prots,
        module_matrix=mm_head,
        connector_profile=cp_head,
        tmp_analyses=[],
        checkv_entry=None,
    )
    assert comp_heur.checkv_source == "heuristic"
    assert comp_heur.checkv_completeness is None
    assert comp_heur.allow_negative_podo_inference is True
    assert comp_heur.status == "high_quality"

    # 3B. 低完整度 + 高污染 CheckV 即使头部完整也强制禁用负向短尾推断并降级
    comp_low = evaluate_contig_completeness(
        length_bp=40000,
        proteins=head_intact_prots,
        module_matrix=mm_head,
        connector_profile=cp_head,
        tmp_analyses=[],
        checkv_entry={"completeness": 32.5, "checkv_quality": "Low-quality", "contamination": 15.0},
    )
    assert comp_low.checkv_source == "checkv"
    assert comp_low.checkv_quality == "Low-quality"
    assert comp_low.checkv_completeness == 32.5
    assert comp_low.checkv_contamination == 15.0
    assert comp_low.allow_negative_podo_inference is False
    assert comp_low.status in ("partial_or_truncated", "incomplete")

    # 配合形态分类器验证：不会误判为 Podoviridae-like
    pred_low = classify_morphotype(
        head_intact_prots,
        [],
        mm_head,
        cp_head,
        genome_length_bp=40000,
        completeness=comp_low,
    )
    assert pred_low.morphotype_code == "Incomplete"

    # 3C. 高完整度 CheckV 提升原本启发式为 incomplete 的 Contig 质量状态
    sparse_prots = [
        StructureProteinItem(
            locus_tag="S_1",
            contig_id="c_novel",
            start=100,
            end=1100,
            strand="+",
            length_aa=330,
            product="hypothetical protein",
            structural_role="OTHER",
            translation="M" * 330,
        )
    ]
    mm_sparse = build_module_matrix(sparse_prots)
    cp_sparse = build_connector_profile(sparse_prots)

    comp_sparse_heur = evaluate_contig_completeness(
        length_bp=42000,
        proteins=sparse_prots,
        module_matrix=mm_sparse,
        connector_profile=cp_sparse,
        tmp_analyses=[],
        checkv_entry=None,
    )
    assert comp_sparse_heur.status == "incomplete"

    comp_high = evaluate_contig_completeness(
        length_bp=42000,
        proteins=sparse_prots,
        module_matrix=mm_sparse,
        connector_profile=cp_sparse,
        tmp_analyses=[],
        checkv_entry={"completeness": 98.0, "checkv_quality": "High-quality", "contamination": 0.0},
    )
    assert comp_high.checkv_source == "checkv"
    assert comp_high.checkv_completeness == 98.0
    assert comp_high.checkv_quality == "High-quality"
    assert comp_high.checkv_contamination == 0.0
    assert comp_high.status == "high_quality"


# ---------------------------------------------------------------------------
# 4. ref_curator: locate_checkv_db + filter_by_checkv
# ---------------------------------------------------------------------------


def test_ref_curator_filter_by_checkv_uses_locate_checkv_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.phylo.engines.reference.ref_curator import PhageReferenceCurator
    from src.phylo.models.schemas import ReferenceCandidate

    mock_db = tmp_path / "checkv_db" / "checkv-db-v1.5"
    (mock_db / "hmm_db").mkdir(parents=True)

    q_fa = tmp_path / "q.fasta"
    og_fa = tmp_path / "og.fasta"
    good_fa = tmp_path / "ref_good.fasta"
    bad_fa = tmp_path / "ref_bad.fasta"
    for fp, seq_id in [(q_fa, "Q1"), (og_fa, "OG1"), (good_fa, "REF_GOOD"), (bad_fa, "REF_BAD")]:
        fp.write_text(f">{seq_id}\n{_synth_dna(400)}\n", encoding="utf-8")

    candidates = [
        ReferenceCandidate(accession="Q1", name="Q1", role="query", source="workspace"),
        ReferenceCandidate(accession="OG1", name="OG1", role="outgroup", source="local_dir"),
        ReferenceCandidate(accession="REF_GOOD", name="REF_GOOD", role="neighbor", source="inphared_cache"),
        ReferenceCandidate(accession="REF_BAD", name="REF_BAD", role="neighbor", source="inphared_cache"),
    ]
    genome_paths = {
        "Q1": q_fa,
        "OG1": og_fa,
        "REF_GOOD": good_fa,
        "REF_BAD": bad_fa,
    }

    curator = PhageReferenceCurator(cache_dir=tmp_path / "ref_cache")
    monkeypatch.setattr(curator.registry, "get", lambda _k: MagicMock(available=True, path="checkv"))
    monkeypatch.setattr("src.phylo.engines.reference.ref_curator.locate_checkv_db", lambda: mock_db)

    work_dir = tmp_path / "phylo_work"
    work_dir.mkdir(parents=True)

    def _fake_run_wsl(cmd: List[str], **_kw: Any) -> MagicMock:
        # 确认使用了 locate_checkv_db 定位到的数据库路径
        assert any("checkv-db-v1.5" in str(arg) for arg in cmd)
        cv_dir = work_dir / "checkv_run"
        cv_dir.mkdir(parents=True, exist_ok=True)
        (cv_dir / "quality_summary.tsv").write_text(
            "\n".join([
                "contig_id\tcompleteness\tcheckv_quality\tcontamination",
                "CV0001\t97.8\tHigh-quality\t0.0",
                "CV0002\t42.0\tLow-quality\t0.0",
            ]) + "\n",
            encoding="utf-8",
        )
        return MagicMock(returncode=0)

    monkeypatch.setattr(curator.runner, "run_wsl", _fake_run_wsl)

    filtered, warns = curator.filter_by_checkv(genome_paths, candidates, work_dir, min_completeness=95.0)
    assert "Q1" in filtered
    assert "OG1" in filtered
    assert "REF_GOOD" in filtered
    assert "REF_BAD" not in filtered
    assert any("REF_BAD" in w for w in warns)

    # 数据库缺失时优雅跳过并保留全部路径
    monkeypatch.setattr("src.phylo.engines.reference.ref_curator.locate_checkv_db", lambda: None)
    kept_all, skip_warns = curator.filter_by_checkv(genome_paths, candidates, work_dir, min_completeness=95.0)
    assert set(kept_all.keys()) == {"Q1", "OG1", "REF_GOOD", "REF_BAD"}
    assert any("跳过" in w for w in skip_warns)


def test_checkv_teacher_uses_core_runtime_and_locate_checkv_db(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.phage_discovery.teachers import checkv_teacher

    in_fa = tmp_path / "contigs.fna"
    in_fa.write_text(f">c1\n{_synth_dna(400)}\n", encoding="utf-8")
    db_dir = tmp_path / "checkv-db-v1.5"
    (db_dir / "hmm_db").mkdir(parents=True)
    out_dir = tmp_path / "teacher_out"

    monkeypatch.delenv("CHECKV_DB", raising=False)
    monkeypatch.setattr(checkv_teacher, "locate_checkv_db", lambda: db_dir)
    monkeypatch.setattr(checkv_teacher, "wsl_get_best_distro", lambda: "Ubuntu-22.04")
    monkeypatch.setattr(checkv_teacher, "core_to_wsl_path", lambda p: f"/wsl{Path(p).as_posix()}")

    wsl_p = checkv_teacher.to_wsl_path(in_fa)
    assert wsl_p.startswith("/wsl")

    captured: Dict[str, Any] = {}

    def _fake_subproc_run(argv: List[str], **_kw: Any) -> MagicMock:
        captured["argv"] = argv
        return MagicMock(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(checkv_teacher.subprocess, "run", _fake_subproc_run)
    res = checkv_teacher.run_checkv_end_to_end(in_fa, out_dir, db_dir=None, threads=4)
    assert res["returncode"] == 0
    assert captured["argv"][:4] == ["wsl", "-d", "Ubuntu-22.04", "bash"]
    assert "checkv-db-v1.5" in captured["argv"][5]
    assert "-d /tmp/checkv_stage_" in captured["argv"][5]
    assert "/db -t " in captured["argv"][5]
    assert Path(res["log"]).is_file()


def test_run_checkv_quality_symlinks_spaced_db_dir_to_spaceless_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.core.bio_services import checkv_service

    spaced_root = tmp_path / "NCBI blast"
    in_fa = spaced_root / "prophages.fasta"
    in_fa.parent.mkdir(parents=True)
    in_fa.write_text(f">Phage_001\n{_synth_dna(400)}\n", encoding="utf-8")

    db_dir = spaced_root / "database" / "checkv_db" / "checkv-db-v1.5"
    (db_dir / "hmm_db").mkdir(parents=True)
    out_dir = spaced_root / "checkv_res"

    monkeypatch.setattr(checkv_service, "locate_checkv_db", lambda db_root=None: db_dir)
    monkeypatch.setattr(checkv_service, "wsl_is_available", lambda: True)
    monkeypatch.setattr(checkv_service, "wsl_get_best_distro", lambda: "Ubuntu-22.04")
    monkeypatch.setattr(
        checkv_service,
        "to_wsl_path",
        lambda p: f"/mnt/f/NCBI blast/{Path(p).relative_to(spaced_root).as_posix()}",
    )

    captured_cmds: List[str] = []

    def _fake_run(argv: List[str], **_kw: Any) -> MagicMock:
        cmd_str = argv[-1]
        captured_cmds.append(cmd_str)
        if cmd_str == "which checkv":
            return MagicMock(returncode=0, stdout="/usr/local/bin/checkv\n", stderr="")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "quality_summary.tsv").write_text(
            "\n".join([
                "contig_id\tcontig_length\tprovirus\tgene_count\tviral_genes\thost_genes\tcheckv_quality\tmiuvig_quality\tcompleteness\tcompleteness_method\tcontamination\tkmer_freq\twarnings",
                "Phage_001\t51703\tNo\t70\t65\t0\tHigh-quality\tHigh-quality\t98.5\tAAI-based\t0.0\t1.0\t",
            ]) + "\n",
            encoding="utf-8",
        )
        return MagicMock(returncode=0, stdout="ok", stderr="")

    monkeypatch.setattr(checkv_service.subprocess, "run", _fake_run)
    res = checkv_service.run_checkv_quality(in_fa, out_dir, threads=4, use_cache=False)

    assert res.status == "ok"
    assert res.available is True
    assert res.primary is not None
    assert res.primary.checkv_quality == "High-quality"
    assert len(captured_cmds) == 2
    run_cmd = captured_cmds[1]
    assert "ln -s '/mnt/f/NCBI blast/database/checkv_db/checkv-db-v1.5'" in run_cmd
    assert "-d /tmp/checkv_stage_" in run_cmd
    assert "/db -t " in run_cmd
    assert "-d '/mnt/f/NCBI blast/" not in run_cmd


def test_locate_checkv_db_falls_back_to_legacy_when_primary_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from src.core.bio_services import checkv_service

    monkeypatch.delenv("CHECKV_DB", raising=False)
    db_root = tmp_path / "database"
    # 外层存在非空残缺目录（缺少 hmm_db）
    incomplete = db_root / "checkv_db" / "partial_download"
    incomplete.mkdir(parents=True)
    (incomplete / "README.txt").write_text("incomplete", encoding="utf-8")

    # 双层历史目录中存在完整的 checkv-db-v1.5/hmm_db
    legacy_valid = db_root / "database" / "checkv_db" / "checkv-db-v1.5"
    (legacy_valid / "hmm_db").mkdir(parents=True)

    assert checkv_service.locate_checkv_db(db_root=db_root) == legacy_valid.resolve()

    monkeypatch.setattr(checkv_service, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        checkv_service,
        "DEFAULT_DATABASE_ROOT",
        db_root,
        raising=False,
    )
    assert checkv_service.locate_checkv_db() == legacy_valid.resolve()


def test_assembly_manager_logs_checkv_unavailable_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from src.assembly.manager import AssemblyManager

    r1_file = tmp_path / "reads_1.fastq"
    r1_file.write_text("@r1\nATGC\n+\nIIII\n", encoding="utf-8")
    asm_fasta = tmp_path / "asm_out.fasta"
    asm_fasta.write_text(f">phage_1\n{_synth_dna(1000)}\n", encoding="utf-8")

    class _FakeAssemblerStep:
        last_error = ""

        def __init__(self, ctx: Any) -> None:
            self.context = ctx
            self.on_progress = None
            self.on_log = None

        async def execute(self) -> bool:
            self.context.update("assembly_fasta", str(asm_fasta))
            self.context.update(
                "assembly_stats",
                {"total_length": 1000, "contigs": 1, "n50": 1000, "gc_percent": 50.0},
            )
            return True

    mock_db = MagicMock()
    mock_db.get_task.return_value = None
    mock_broadcaster = MagicMock()
    mock_broadcaster.broadcast = AsyncMock()
    mock_broadcaster.broadcast_sync = MagicMock()

    monkeypatch.setattr("src.assembly.manager.AssemblerStep", _FakeAssemblerStep)
    monkeypatch.setattr("src.assembly.manager.assembly_db", mock_db)
    monkeypatch.setattr("src.assembly.manager.broadcaster", mock_broadcaster)

    mgr = AssemblyManager(project_root=tmp_path)
    cv_unavail = CheckVRunResult(
        status="unavailable",
        available=False,
        reason="WSL 环境中未安装 checkv CLI，已跳过 CheckV 评估",
    )
    with caplog.at_level(logging.INFO, logger="Assembly.Manager"):
        with patch("src.assembly.manager.run_checkv_quality", return_value=cv_unavail):
            res = asyncio.run(
                mgr.run_pipeline(
                    task_id="ASM_PHAGE_LOG",
                    sample_type="PHAGE",
                    r1_input=str(r1_file),
                    config={},
                )
            )
    assert res["status"] == "success"
    assert "checkv" not in res["stats"]
    assert any(
        "unavailable" in rec.getMessage() and "WSL 环境中未安装 checkv CLI" in rec.getMessage()
        for rec in caplog.records
    )


