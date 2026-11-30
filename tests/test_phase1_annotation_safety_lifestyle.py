# -*- coding: utf-8 -*-
"""
Phase 1 W1.2 & W1.3 离线单元测试：
1. CARD/VFDB 覆盖度门控 (high_confidence / borderline / 7 列向后兼容)
2. DefenseFinder 抗防御接通与 AnnotationFuser 特征回写
3. FunctionalAssigner 删去冗余 _annotate_safety_flags 空跑
4. AnnotationPipeline + AnnotationManager 贯通生活史、CheckV 与遗传密码自动选择
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.analysis.annotation import deep_audit as deep_audit_mod
from src.analysis.annotation import manager as manager_mod
from src.analysis.annotation import pipeline as pipeline_mod
from src.analysis.annotation.db import AnnotationDB
from src.analysis.annotation.deep_audit import DeepSafetyAuditor
from src.analysis.annotation.functional_assigner import FunctionalAssigner
from src.analysis.annotation.fuser import AnnotationFuser
from src.analysis.annotation.manager import AnnotationManager
from src.analysis.annotation.pipeline import AnnotationPipeline
from src.analysis.annotation.types import AnnotationRunRequest, FeatureItem
from src.core.bio_services.checkv_service import CheckVContigQuality, CheckVRunResult
from src.workbench.models.tool_config import ToolConfig

pytestmark = pytest.mark.offline


def _setup_safety_dbs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    db_root = tmp_path / "db"
    ps_dir = db_root / "phagescope"
    card_dir = db_root / "card"
    vfdb_dir = db_root / "vfdb"
    for d, prefix in (
        (ps_dir, "phagescope_proteins.pin"),
        (card_dir, "card_protein.pin"),
        (vfdb_dir, "vfdb.pin"),
    ):
        d.mkdir(parents=True, exist_ok=True)
        (d / prefix).write_bytes(b"stub")

    def _mock_get_db_dir(name: str) -> Path:
        mapping = {
            "phagescope": ps_dir,
            "card": card_dir,
            "vfdb": vfdb_dir,
            "defense_finder": db_root / "defense_finder",
        }
        return mapping.get(name, db_root / name)

    monkeypatch.setattr(ToolConfig, "get_db_dir", staticmethod(_mock_get_db_dir))
    monkeypatch.setattr(ToolConfig, "resolve_bio_tool", staticmethod(lambda _name: "/usr/bin/blastp"))
    return ps_dir, card_dir, vfdb_dir


def test_card_vfdb_coverage_gating(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test 1: 验证 CARD/VFDB 10 列覆盖度门控、borderline 隔离与 7 列兼容。"""
    _setup_safety_dbs(tmp_path, monkeypatch)
    query_faa = tmp_path / "query.faa"
    query_faa.write_text(">cds_A\nMKKK\n>cds_B\nMLLL\n>cds_C\nMIII\n", encoding="utf-8")
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    auditor = DeepSafetyAuditor(root_dir=tmp_path)

    seen_outfmts: list[str] = []

    def _run_case(card_rows: list[str], vfdb_rows: list[str]) -> dict[str, Any]:
        def _fake_run(cmd: list[str], **kwargs: Any) -> SimpleNamespace:
            if "-outfmt" in cmd:
                seen_outfmts.append(cmd[cmd.index("-outfmt") + 1])
            db_name = cmd[cmd.index("-db") + 1]
            out_path = Path(cmd[cmd.index("-out") + 1])
            if db_name == "card_protein":
                out_path.write_text("\n".join(card_rows) + ("\n" if card_rows else ""), encoding="utf-8")
            elif db_name == "vfdb":
                out_path.write_text("\n".join(vfdb_rows) + ("\n" if vfdb_rows else ""), encoding="utf-8")
            else:
                out_path.write_text("", encoding="utf-8")
            return SimpleNamespace(returncode=0, stderr="", stdout="")

        monkeypatch.setattr(deep_audit_mod.subprocess, "run", _fake_run)
        return auditor.run_safety_audit(query_faa, work_dir, threads=2, enable_defense_scan=False)

    # 行 A：高覆盖高一致 -> 进入 amr_genes (high_confidence)，safety_passed=False
    res_a = _run_case(
        card_rows=["cds_A\tCARD_A\t92.0\t280\t1e-80\t450.0\tBeta-lactamase blaTEM\t300\t310\t93.3"],
        vfdb_rows=[],
    )
    assert any(
        fmt == "6 qseqid sseqid pident length evalue bitscore stitle qlen slen qcovhsp"
        for fmt in seen_outfmts
    )
    assert res_a["safety_passed"] is False
    assert len(res_a["amr_genes"]) == 1
    hit_a = res_a["amr_genes"][0]
    assert hit_a["cds_id"] == "cds_A"
    assert hit_a["confidence_tier"] == "high_confidence"
    assert hit_a["query_coverage"] >= 93.0
    assert hit_a["subject_coverage"] >= 90.0
    assert res_a["borderline_hits"] == []

    # 行 B：短基序假阳性 (qcov=11.7%) -> 不进入高危，进 borderline_hits，safety_passed 保持 True
    res_b = _run_case(
        card_rows=[],
        vfdb_rows=[
            "cds_B\tVF_B\t85.0\t35\t1e-12\t65.0\tShort motif hit\t300\t320\t11.7",
            "cds_Z\tVF_Z\t90.0\t10\t1e-05\t40.0\tZero len guard\t0\t0\t0.0",
        ],
    )
    assert res_b["safety_passed"] is True
    assert res_b["amr_genes"] == []
    assert res_b["virulent_factors"] == []
    assert len(res_b["borderline_hits"]) == 2
    hit_b = next(h for h in res_b["borderline_hits"] if h["cds_id"] == "cds_B")
    assert hit_b["confidence_tier"] == "borderline"
    assert hit_b["query_coverage"] == pytest.approx(11.7, abs=0.1)

    # 行 C：7 列旧桩行 -> 向后兼容纳入 virulent_factors，confidence_tier="unverified_coverage"
    res_c = _run_case(
        card_rows=[],
        vfdb_rows=["cds_C\tVF_C\t88.0\t120\t1e-40\t210.0\tLegacy toxin"],
    )
    assert res_c["safety_passed"] is False
    assert len(res_c["virulent_factors"]) == 1
    assert res_c["virulent_factors"][0]["cds_id"] == "cds_C"
    assert res_c["virulent_factors"][0]["confidence_tier"] == "unverified_coverage"


def test_defense_finder_integration_and_fuser_writeback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test 2: 验证 DefenseFinder 抗防御扫描接通与 AnnotationFuser 反向特征回写。"""
    query_faa = tmp_path / "proteins.faa"
    query_faa.write_text(">ANNO_00001\nMKLFW\n>ANNO_00002\nMGGGG\n", encoding="utf-8")
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(ToolConfig, "resolve_bio_tool", staticmethod(lambda _name: None))

    mock_scan_payload = {
        "available": True,
        "status": "ok",
        "reason": "扫描完成：抗防御因子 1 个，原核防御信号 1 个",
        "libraries": {"defense_finder": "/db/df", "dbapis": "/db/dbapis.hmm"},
        "anti_defense_systems": [
            {
                "cds_id": "ANNO_00001",
                "hmm_name": "AcrIIA4",
                "library": "dbapis",
                "evalue": "1.20e-25",
                "bitscore": 115.4,
                "category": "anti_defense",
            }
        ],
        "host_defense_hits": [
            {
                "cds_id": "ANNO_00002",
                "hmm_name": "Cas9",
                "library": "defense_finder",
                "evalue": "3.40e-30",
                "bitscore": 140.0,
                "category": "host_defense",
            }
        ],
    }

    auditor = DeepSafetyAuditor(root_dir=tmp_path)
    with patch(
        "src.analysis.annotation.deep_audit.scan_defense_and_antidefense",
        return_value=mock_scan_payload,
    ) as mock_scan:
        audit_res = auditor.run_safety_audit(query_faa, work_dir, threads=2, enable_defense_scan=True)
        mock_scan.assert_called_once()

    assert audit_res["defense_scan_status"] == "ok"
    assert len(audit_res["anti_defense_systems"]) == 1
    assert audit_res["anti_defense_systems"][0]["hmm_name"] == "AcrIIA4"
    assert len(audit_res["host_defense_hits"]) == 1
    assert audit_res["host_defense_hits"][0]["hmm_name"] == "Cas9"

    feat_hypo = FeatureItem(
        id="ANNO_00001",
        locus_tag="ANNO_00001",
        feature_type="CDS",
        start=1,
        end=300,
        strand="+",
        length_bp=300,
        product="hypothetical protein",
    )
    updated = AnnotationFuser.integrate_safety_audit([feat_hypo], audit_res)
    assert updated == 1
    assert "anti-defense" in feat_hypo.product.lower()
    assert "AcrIIA4" in feat_hypo.product
    assert feat_hypo.category == "Defense & Host Interaction"
    assert feat_hypo.notes is not None and "AcrIIA4" in feat_hypo.notes


def test_functional_assigner_no_redundant_safety_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test 3: 验证 FunctionalAssigner 已删除 _annotate_safety_flags，不再重复扫描 VFDB/CARD。"""
    assert not hasattr(FunctionalAssigner, "_annotate_safety_flags")

    db_root = tmp_path / "db"
    ps_dir = db_root / "phagescope"
    vfdb_dir = db_root / "vfdb"
    card_dir = db_root / "card"
    for d, pin in (
        (ps_dir, "phagescope_proteins.pin"),
        (vfdb_dir, "vfdb.pin"),
        (card_dir, "card_protein.pin"),
    ):
        d.mkdir(parents=True, exist_ok=True)
        (d / pin).write_bytes(b"stub")

    monkeypatch.setattr(
        ToolConfig,
        "get_db_dir",
        staticmethod(lambda name: {"phagescope": ps_dir, "vfdb": vfdb_dir, "card": card_dir}.get(name, db_root / name)),
    )

    assigner = FunctionalAssigner(root_dir=tmp_path)
    assigner.phagescope_dir = ps_dir
    assigner.meta_protein_dir = ps_dir / "metadata" / "annotated_protein"

    queried_dbs: list[str] = []

    def _fake_blastp(
        query_faa: Path,
        db_dir: Path,
        db_name: str,
        out_tsv: Path,
        threads: int,
        evalue_threshold: float,
    ) -> bool:
        queried_dbs.append(db_name)
        out_tsv.write_text("", encoding="utf-8")
        return True

    monkeypatch.setattr(assigner, "_run_blastp_query", _fake_blastp)

    query_faa = tmp_path / "q.faa"
    query_faa.write_text(">CDS_1\nMKKK\n", encoding="utf-8")
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    assigner.run_blastp_annotation(query_faa, work_dir, threads=2)
    assert queried_dbs == ["phagescope_proteins"]
    assert "vfdb" not in queried_dbs
    assert "card_protein" not in queried_dbs


def test_pipeline_and_manager_lifestyle_checkv_genetic_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test 4: 验证 Pipeline 与 Manager 贯通生活史、CheckV 落盘与遗传密码自动选择。"""
    results_dir = tmp_path / "results" / "annotations"
    task_id = "ANNO_PHASE1_E2E"
    work_dir = results_dir / task_id
    work_dir.mkdir(parents=True, exist_ok=True)

    test_db = AnnotationDB(str(tmp_path / "annotation_test.db"))
    test_db.create_task(
        task_id=task_id,
        task_name="Phase1_E2E",
        sample_type="PHAGE",
        engine="auto",
        status="running",
    )

    monkeypatch.setattr(pipeline_mod, "annotation_db", test_db)
    monkeypatch.setattr(manager_mod, "annotation_db", test_db)
    monkeypatch.setattr(pipeline_mod.broadcaster, "broadcast_sync", lambda *a, **kw: None)

    seq = "ATG" + ("GCT" * 3500) + "TAA"
    fasta = tmp_path / "phage.fasta"
    fasta.write_text(f">Phage_Test_1\n{seq}\n", encoding="utf-8")

    fake_features = [
        FeatureItem(
            id="ANNO_00001",
            locus_tag="ANNO_00001",
            feature_type="CDS",
            contig_id="Phage_Test_1",
            start=1,
            end=1050,
            strand="+",
            length_bp=1050,
            product="major capsid protein",
            translation="M" * 350,
            source_engine="Builtin",
        ),
        FeatureItem(
            id="ANNO_00002",
            locus_tag="ANNO_00002",
            feature_type="CDS",
            contig_id="Phage_Test_1",
            start=1060,
            end=1750,
            strand="+",
            length_bp=690,
            product="endolysin",
            translation="M" * 230,
            source_engine="Builtin",
        ),
    ]

    mock_unavailable = MagicMock()
    mock_unavailable.unavailable_reason = "mock unavailable"
    mock_unavailable.is_available = AsyncMock(return_value=False)

    observed_req_codes: list[int] = []
    mock_gbk = work_dir / "ANNO.gbk"
    mock_faa = work_dir / "ANNO.faa"
    mock_gbk.write_text("LOCUS       Phage_Test_1         10506 bp    DNA     linear\n//\n", encoding="utf-8")
    mock_faa.write_text(">ANNO_00001\n" + ("M" * 350) + "\n>ANNO_00002\n" + ("M" * 230) + "\n", encoding="utf-8")

    async def _fake_builtin_run(**kwargs: Any) -> tuple[list[FeatureItem], dict[str, str]]:
        observed_req_codes.append(kwargs["req"].genetic_code)
        return list(fake_features), {"gbk": str(mock_gbk), "faa": str(mock_faa)}

    mock_builtin = MagicMock()
    mock_builtin.run = AsyncMock(side_effect=_fake_builtin_run)

    def _fake_export(records: Any, all_features: Any, output_dir: Path) -> tuple[None, list[FeatureItem], dict[str, str]]:
        return None, list(all_features), {"gbk": str(mock_gbk), "faa": str(mock_faa)}

    mock_auditor_instance = MagicMock()
    mock_auditor_instance.diagnostics = {"defense_scan": {"status": "ok"}}
    mock_auditor_instance.run_safety_audit.return_value = {
        "amr_genes": [],
        "virulent_factors": [],
        "anti_crispr_genes": [],
        "anti_crispr_status": "Not Detected",
        "anti_defense_systems": [],
        "host_defense_hits": [],
        "borderline_hits": [],
        "defense_scan_status": "ok",
        "safety_passed": True,
        "risk_warnings": [],
    }

    mock_checkv_res = CheckVRunResult(
        status="ok",
        available=True,
        summary_tsv=str(work_dir / "checkv_res" / "quality_summary.tsv"),
        contigs={
            "Phage_Test_1": CheckVContigQuality(
                contig_id="Phage_Test_1",
                contig_length=len(seq),
                gene_count=2,
                viral_genes=2,
                host_genes=0,
                checkv_quality="Complete",
                miuvig_quality="High-quality",
                completeness=100.0,
                contamination=0.0,
            )
        },
        primary=CheckVContigQuality(
            contig_id="Phage_Test_1",
            contig_length=len(seq),
            gene_count=2,
            viral_genes=2,
            host_genes=0,
            checkv_quality="Complete",
            miuvig_quality="High-quality",
            completeness=100.0,
            contamination=0.0,
        ),
        reason="CheckV 完成",
    )

    pipeline = AnnotationPipeline(task_id=task_id, work_dir=work_dir)
    req = AnnotationRunRequest(
        task_name="Phase1_E2E",
        sample_type="PHAGE",
        engine="auto",
        fasta_path=str(fasta),
        min_contig_len=100,
        enable_homology=False,
        enable_phold=False,
        enable_safety_audit=True,
        enable_defense_scan=True,
        enable_checkv=True,
        auto_select_genetic_code=True,
    )

    with (
        patch("src.analysis.annotation.pipeline.PharokkaEngine", return_value=mock_unavailable),
        patch("src.analysis.annotation.pipeline.ProdigalEngine", return_value=mock_unavailable),
        patch("src.analysis.annotation.pipeline.BuiltinEngine", return_value=mock_builtin),
        patch("src.analysis.annotation.pipeline.BuiltinAnnotator.export_features_to_files", side_effect=_fake_export),
        patch("src.analysis.annotation.deep_audit.DeepSafetyAuditor", return_value=mock_auditor_instance),
        patch(
            "src.analysis.annotation.pipeline.select_optimal_genetic_code",
            return_value=(4, True, {11: {"orfs": 5, "cov": 0.6, "mean_aa": 100.0}, 4: {"orfs": 2, "cov": 0.9, "mean_aa": 250.0}}),
        ),
        patch("src.analysis.annotation.pipeline.run_checkv_quality", return_value=mock_checkv_res),
    ):
        res = asyncio.run(pipeline.execute(req))

    assert observed_req_codes == [4]
    mock_auditor_instance.run_safety_audit.assert_called_once()
    assert mock_auditor_instance.run_safety_audit.call_args.kwargs["enable_defense_scan"] is True

    summary = res["summary"]
    assert summary["lifestyle"] == "Lytic"
    assert summary["lifestyle_confidence"] == pytest.approx(0.98)
    assert summary["is_safe_for_therapy"] is True
    assert summary["safety_status"] == "safe"
    assert summary["genetic_code_used"] == 4
    assert summary["genetic_code_auto_selected"] is True
    assert summary["checkv_quality"] == "Complete"
    assert summary["checkv_completeness"] == pytest.approx(100.0)
    assert summary["checkv_contamination"] == pytest.approx(0.0)

    assert "checkv_json" in res["files"]
    checkv_json_path = Path(res["files"]["checkv_json"])
    assert checkv_json_path.is_file()
    assert json.loads(checkv_json_path.read_text(encoding="utf-8"))["primary"]["checkv_quality"] == "Complete"
    assert res["safety_audit"]["lifestyle_assessment"]["lifestyle"] == "Lytic"

    db_row_before = test_db.get_task(task_id)
    assert db_row_before is not None
    assert db_row_before["checkv"]["primary"]["checkv_quality"] == "Complete"

    # 通过 AnnotationManager.get_task_result 再次读取，确认不冲刷丢失 checkv
    mgr = AnnotationManager.__new__(AnnotationManager)
    mgr.root_dir = tmp_path
    mgr.results_dir = results_dir
    mgr._active_pipelines = {}
    mgr._initialized = True

    fetched = mgr.get_task_result(task_id)
    assert fetched is not None
    assert fetched["checkv"]["primary"]["checkv_quality"] == "Complete"
    assert fetched["checkv_quality"] == "Complete"

    db_row_after = test_db.get_task(task_id)
    assert db_row_after is not None
    assert db_row_after["checkv"]["primary"]["checkv_quality"] == "Complete"
