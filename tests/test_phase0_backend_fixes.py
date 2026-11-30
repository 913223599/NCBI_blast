# -*- coding: utf-8 -*-
"""
Phase 0 工作包 W0.3：后端 6 项数据正确性与接口断链修复离线单元测试。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List

import pytest
from Bio import SeqIO
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.analysis.annotation.engines.prodigal_engine import ProdigalEngine
from src.analysis.annotation.types import AnnotationRunRequest
from src.analysis.pan_genomics.engine import PanGenomicsEngine
from src.analysis.pan_genomics.types import LifestyleItem, PanGenomicsSummary
from src.analysis.phage_finder import exporter as pf_exporter
from src.figure_studio import data_bridge
from src.figure_studio.models import ViridicRenderRequest
from src.figure_studio.renderers import viridic_renderer
from src.phage_discovery.inference.scanner import PredictedRegion, ScanResult

pytestmark = pytest.mark.offline


def test_fix1_phage_finder_att_site_passthrough_and_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 att_site 在 manager 透传与 exporter 多格式产物中的完整导出。"""
    manager_src = Path("src/analysis/phage_finder/manager.py").read_text(encoding="utf-8")
    assert '"att_site"' in manager_src or "'att_site'" in manager_src, (
        "phage_finder/manager.py 构造 func_mods_map[k] 时必须透传 att_site"
    )

    monkeypatch.setattr(pf_exporter, "_extract_orfs_in_slice", lambda _seq: [])

    contig_id = "contig_1"
    contig_seq = ("ATGCGTACGTAGCTAGCTAG" * 500)[:10000]
    reg = PredictedRegion(
        contig_id=contig_id,
        start_bp=1020,
        end_bp=4980,
        peak_score=0.96,
        mean_score=0.88,
        window_count=10,
    )
    key = f"{reg.contig_id}:{reg.start_bp}-{reg.end_bp}"
    att_site: Dict[str, Any] = {
        "att_aligned": True,
        "old_start_bp": 1000,
        "old_end_bp": 5000,
        "new_start_bp": 1020,
        "new_end_bp": 4980,
        "att_dr_len_bp": 14,
        "att_mismatches": 0,
        "att_near_integrase": True,
        "att_both_intergenic": True,
        "att_dr_seq": "GTTCGATTCCGGTC",
    }
    func_mods_map = {
        key: {
            "active_modules": ["head_packaging", "tail", "lysis"],
            "has_structural_core": True,
            "has_lysis_module": True,
            "structural_completeness_hint": "complete_structural_core",
            "orf_count": 12,
            "unified_mean_phage_prob": 0.91,
            "unified_core_sum": 2.8,
            "unified_core_active_count": 3,
            "unified_max_p9": 0.05,
            "att_site": att_site,
        }
    }
    scan_res = ScanResult(
        contigs_bp={contig_id: len(contig_seq)},
        total_bp=len(contig_seq),
        total_windows=50,
        raw_regions=[reg],
        verified_regions=[reg],
        gate_details=[],
        timings_sec={"total_sec": 0.1},
        region_profiles={key: []},
        contig_score_tracks={contig_id: []},
        region_functional_modules=func_mods_map,
    )

    out_dir = tmp_path / "pf_out"
    exported = pf_exporter.export_scan_artifacts(
        task_id="task_att_01",
        task_name="Test_Att",
        model_info={"model_id": "student_v4_2", "version": "V4.2", "has_unified_judge": True},
        device_used="cpu",
        apply_protein_gate=False,
        sequences={contig_id: contig_seq},
        scan_result=scan_res,
        out_dir=out_dir,
        flank_bp=500,
        project_root=tmp_path,
    )

    tsv_lines = (out_dir / "task_att_01_regions.tsv").read_text(encoding="utf-8").strip().splitlines()
    assert len(tsv_lines) == 2
    header_cols = tsv_lines[0].split("\t")
    row_cols = tsv_lines[1].split("\t")
    row_map = dict(zip(header_cols, row_cols))
    assert row_map["att_dr_seq"] == "GTTCGATTCCGGTC"
    assert row_map["att_dr_len_bp"] == "14"
    assert row_map["att_mismatches"] == "0"
    assert row_map["att_near_integrase"] == "True"
    assert row_map["att_both_intergenic"] == "True"

    gff_txt = (out_dir / "task_att_01_prophages.gff3").read_text(encoding="utf-8")
    repeat_lines = [ln for ln in gff_txt.splitlines() if "\trepeat_region\t" in ln]
    assert len(repeat_lines) == 2
    assert any("Name=attL" in ln and "1021\t1034" in ln for ln in repeat_lines)
    assert any("Name=attR" in ln and "4967\t4980" in ln for ln in repeat_lines)

    core_recs = list(SeqIO.parse(str(out_dir / "task_att_01_prophages.gbk"), "genbank"))
    assert len(core_recs) == 1
    core_repeats = [f for f in core_recs[0].features if f.type == "repeat_region"]
    assert len(core_repeats) == 2

    flanked_recs = list(SeqIO.parse(str(out_dir / "regions" / "region_1.gbk"), "genbank"))
    assert len(flanked_recs) == 1
    flanked_repeats = [f for f in flanked_recs[0].features if f.type == "repeat_region"]
    assert len(flanked_repeats) == 2
    for feat in flanked_repeats:
        assert feat.location is not None
        assert 0 <= int(feat.location.start) < int(feat.location.end) <= len(flanked_recs[0].seq)

    result_payload = json.loads((out_dir / "task_att_01_result.json").read_text(encoding="utf-8"))
    reg_json = result_payload["regions"][0]
    assert reg_json.get("att_site", {}).get("att_dr_seq") == "GTTCGATTCCGGTC"
    assert exported["summary"]["region_count"] == 1


def test_fix2_pan_genomics_orthogonal_pairs_in_report() -> None:
    """验证泛基因组综合报告优先读取 host_range_prediction['orthogonal_pairs']。"""
    engine = PanGenomicsEngine()
    summary = PanGenomicsSummary(
        total_samples=2,
        total_genes=10,
        total_clusters=6,
        core_clusters_count=2,
        accessory_clusters_count=2,
        unique_clusters_count=2,
        core_genes_count=4,
        accessory_genes_count=4,
        unique_genes_count=2,
    )
    lifestyles = [
        LifestyleItem(
            sample_id="S1",
            sample_name="Phage_A",
            lifestyle="Lytic",
            confidence=0.95,
            is_safe_for_therapy=True,
            integrase_count=0,
            repressor_count=0,
            markers=[],
            explanation="ok",
        ),
        LifestyleItem(
            sample_id="S2",
            sample_name="Phage_B",
            lifestyle="Lytic",
            confidence=0.92,
            is_safe_for_therapy=True,
            integrase_count=0,
            repressor_count=0,
            markers=[],
            explanation="ok",
        ),
    ]
    report = engine._generate_scientific_synthesis_report(
        summary=summary,
        ani_matrix={"S1": {"S1": 100.0, "S2": 75.0}, "S2": {"S1": 75.0, "S2": 100.0}},
        lifestyles=lifestyles,
        host_range_prediction={"orthogonal_pairs": [{"pair": "A & B"}]},
        arms_race_matrix={"S1": {"acr_count": 0}, "S2": {"acr_count": 0}},
        lysis_matrix={"S1": {"S1": 100.0}, "S2": {"S2": 100.0}},
        sample_names={"S1": "Phage_A", "S2": "Phage_B"},
    )
    cocktail_text = " ".join(item["content"] for item in report["insights"])
    assert "发现 1 对优势互补配对组合" in cocktail_text


def test_fix3_viridic_tree_triangle_renders_real_newick(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 VIRIDIC tree_triangle 模式在传入真实 Newick 时绘制真实进化树分支。"""
    captured_figs: List[Any] = []
    orig_draw = viridic_renderer._draw_tree_triangle

    def _spy_draw(*args: Any, **kwargs: Any) -> Any:
        fig = orig_draw(*args, **kwargs)
        captured_figs.append(fig)
        return fig

    monkeypatch.setattr(viridic_renderer, "_draw_tree_triangle", _spy_draw)

    req = ViridicRenderRequest(
        mode="tree_triangle",
        labels=["Q1", "R1", "R2"],
        wgani_matrix=[[100.0, 72.0, 70.0], [72.0, 100.0, 88.0], [70.0, 88.0, 100.0]],
        af_matrix=[[100.0, 70.0, 68.0], [70.0, 100.0, 86.0], [68.0, 86.0, 100.0]],
        genome_lengths=[50000, 51000, 49500],
        newick="(Q1:0.1,(R1:0.2,R2:0.2):0.1);",
        formats=["svg"],
        dpi=120,
    )
    paths = viridic_renderer.ViridicHeatmapRenderer.render(out_dir=tmp_path / "vir_nwk", req=req)
    assert len(captured_figs) == 1
    ax_tree = captured_figs[0].axes[0]
    assert len(ax_tree.lines) > 0 or len(ax_tree.collections) > 0
    svg_txt = paths[0].read_text(encoding="utf-8")
    assert "<svg" in svg_txt.lower()
    assert "line2d" in svg_txt.lower()


def test_fix4_figure_studio_sources_gbk_and_strict_demo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证数据源 total_length 修复、tmRNA/repeat_region 解析与严格 Demo 开关门控。"""
    from src.backend.routes.figure_studio import router

    class _FakeAnnoMgr:
        def list_history(self, limit: int = 100) -> List[Dict[str, Any]]:
            return [
                {
                    "task_id": "anno_1",
                    "task_name": "Phage_X",
                    "status": "completed",
                    "sample_type": "PHAGE",
                    "feature_count": 62,
                    "summary": {"total_length": 48500, "cds_count": 60},
                    "created_at": "2026-01-01T00:00:00",
                }
            ]

    class _FakePhyloStore:
        def list_jobs(self, limit: int = 50) -> List[Any]:
            return []

    monkeypatch.setattr(data_bridge, "get_annotation_manager", lambda: _FakeAnnoMgr())
    monkeypatch.setattr(data_bridge, "PhyloArchiveStore", _FakePhyloStore)

    sources = data_bridge.list_available_sources()
    assert sources["annotation_tasks"][0]["genome_length"] == 48500

    gbk_sample = (
        "LOCUS       TEST_PHAGE               300 bp    DNA     linear   PHG 01-JAN-2026\n"
        "DEFINITION  Test Phage Genome.\n"
        "ACCESSION   TEST_PHAGE\n"
        "FEATURES             Location/Qualifiers\n"
        "     CDS             10..90\n"
        "                     /locus_tag=\"TP_001\"\n"
        "                     /product=\"holin\"\n"
        "                     /translation=\"MKTLLVFGDDRAVLQQLAEHYGKPVDLTRD\"\n"
        "     tmRNA           100..180\n"
        "                     /locus_tag=\"TP_tmRNA1\"\n"
        "                     /product=\"transfer-messenger RNA\"\n"
        "     repeat_region   200..220\n"
        "                     /locus_tag=\"TP_attL\"\n"
        "                     /product=\"attL repeat\"\n"
        "ORIGIN\n"
        "        1 " + ("atgcatgcat" * 30).lower() + "\n"
        "//\n"
    )
    gbk_sample_2 = (
        "LOCUS       TEST_PHAGE_2             300 bp    DNA     linear   PHG 01-JAN-2026\n"
        "DEFINITION  Test Phage Genome 2.\n"
        "ACCESSION   TEST_PHAGE_2\n"
        "FEATURES             Location/Qualifiers\n"
        "     CDS             15..95\n"
        "                     /locus_tag=\"TP2_001\"\n"
        "                     /product=\"holin\"\n"
        "                     /translation=\"MKTLLVFGDDRAVLQQLAEHYGKPVDLTRD\"\n"
        "ORIGIN\n"
        "        1 " + ("atgcatgcat" * 30).lower() + "\n"
        "//\n"
    )
    parsed = data_bridge.parse_gbk_source(gbk_content=gbk_sample)
    ftypes = {f.feature_type for f in parsed.features}
    assert {"CDS", "tmRNA", "repeat_region"}.issubset(ftypes)

    studio_root = tmp_path / "studio_root"
    monkeypatch.setattr(data_bridge, "get_studio_root_dir", lambda: studio_root)

    gbk_file = tmp_path / "sample.gbk"
    gbk_file.write_text(gbk_sample, encoding="utf-8")
    gbk_file_2 = tmp_path / "sample2.gbk"
    gbk_file_2.write_text(gbk_sample_2, encoding="utf-8")

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    endpoints = [
        "/api/figure-studio/render/viridic",
        "/api/figure-studio/render/genome-map",
        "/api/figure-studio/render/synteny",
        "/api/figure-studio/render/diversity",
        "/api/figure-studio/render/network",
        "/api/figure-studio/render/host-matrix",
    ]
    for ep in endpoints:
        resp_empty = client.post(ep, json={"use_demo": False, "formats": ["svg"], "dpi": 120})
        assert resp_empty.status_code == 400, f"{ep} should reject empty non-demo request with 400"

        resp_demo = client.post(ep, json={"use_demo": True, "formats": ["svg"], "dpi": 120})
        assert resp_demo.status_code == 200, f"{ep} demo failed: {resp_demo.text}"
        assert resp_demo.json()["metadata"]["is_demo"] is True

    real_payloads: List[tuple[str, Dict[str, Any]]] = [
        (
            "/api/figure-studio/render/viridic",
            {
                "use_demo": False,
                "labels": ["A", "B"],
                "wgani_matrix": [[100.0, 80.0], [80.0, 100.0]],
                "af_matrix": [[100.0, 75.0], [75.0, 100.0]],
                "genome_lengths": [45000, 46000],
                "formats": ["svg"],
                "dpi": 120,
            },
        ),
        (
            "/api/figure-studio/render/genome-map",
            {"use_demo": False, "gbk_content": gbk_sample, "formats": ["svg"], "dpi": 120},
        ),
        (
            "/api/figure-studio/render/synteny",
            {"use_demo": False, "gbk_paths": [str(gbk_file), str(gbk_file_2)], "formats": ["svg"], "dpi": 120},
        ),
        (
            "/api/figure-studio/render/diversity",
            {
                "use_demo": False,
                "fasta_content": ">S1\n" + ("ATGC" * 100) + "\n>S2\n" + ("ATGG" * 100) + "\n",
                "window_size": 100,
                "step_size": 50,
                "formats": ["svg"],
                "dpi": 120,
            },
        ),
        (
            "/api/figure-studio/render/network",
            {
                "use_demo": False,
                "edges_csv": "source,target,weight,group\nQ1,R1,0.9,G1\nR1,R2,0.8,G1\n",
                "formats": ["svg"],
                "dpi": 120,
            },
        ),
        (
            "/api/figure-studio/render/host-matrix",
            {
                "use_demo": False,
                "matrix_csv": "Host,P1,P2\nH1,90,10\nH2,20,85\n",
                "formats": ["svg"],
                "dpi": 120,
            },
        ),
    ]
    for ep, body in real_payloads:
        resp_real = client.post(ep, json=body)
        assert resp_real.status_code == 200, f"{ep} real payload failed: {resp_real.text}"
        assert resp_real.json()["metadata"]["is_demo"] is False


def test_fix5_prodigal_engine_exact_orf_protein_mapping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 ProdigalEngine 在 >=10 个连续 ORF 且反向字典序 FAA 下精确匹配蛋白序列。"""
    from src.assembly.engine.runner import CommandRunner
    from src.assembly.env.wsl_manager import WSLManager

    work_dir = tmp_path / "prodigal_work"
    work_dir.mkdir(parents=True, exist_ok=True)
    input_fa = work_dir / "input.fasta"
    input_fa.write_text(">contig1\n" + ("ATG" * 2000) + "\n", encoding="utf-8")

    prefix = "ANNO"
    gff_path = work_dir / f"{prefix}_prodigal.gff"
    faa_path = work_dir / f"{prefix}.faa"

    gff_lines = ["##gff-version 3"]
    expected_aa: Dict[int, str] = {}
    for i in range(1, 13):
        st = (i - 1) * 150 + 1
        en = st + 120
        gff_lines.append(
            f"contig1\tProdigal_v2.6.3\tCDS\t{st}\t{en}\t25.0\t+\t0\t"
            f"ID=1_{i};partial=00;start_type=ATG;rbs_motif=AGGAG"
        )
        expected_aa[i] = f"MPROT{i:02d}" + ("A" * 30)
    gff_path.write_text("\n".join(gff_lines) + "\n", encoding="utf-8")

    # 故意按反向顺序写出 FAA，使 contig1_10..contig1_12 排在 contig1_1 之前
    faa_lines: List[str] = []
    for i in range(12, 0, -1):
        faa_lines.append(f">contig1_{i} # {(i - 1) * 150 + 1} # {(i - 1) * 150 + 121} # 1 # ID=1_{i}")
        faa_lines.append(expected_aa[i])
    faa_path.write_text("\n".join(faa_lines) + "\n", encoding="utf-8")

    monkeypatch.setattr(WSLManager, "to_wsl_path", staticmethod(lambda p: str(p)))

    async def _fake_run_command(self: Any, cmd: List[str], cwd: Any = None, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(CommandRunner, "run_command", _fake_run_command)

    req = AnnotationRunRequest(sample_type="PHAGE", genetic_code=11)
    features, _files = asyncio.run(
        ProdigalEngine().run(
            input_fasta=input_fa,
            work_dir=work_dir,
            req=req,
            threads=1,
            prefix=prefix,
        )
    )
    assert len(features) == 12
    assert features[0].translation == expected_aa[1]
    assert features[9].translation == expected_aa[10]
    for idx, feat in enumerate(features, start=1):
        assert feat.translation == expected_aa[idx]


def test_fix6_strains_sequence_routes_and_import_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证菌种序列检索/删除接口与 import_paths 批量落库字段格式。"""
    from src.backend import sequence_db, strain_db
    from src.backend.routes import strains as strains_route

    seq_mgr = sequence_db.SequenceDBManager(db_path=str(tmp_path / "sequences.db"))
    strain_mgr = strain_db.StrainDBManager(db_path=str(tmp_path / "strains.db"))
    seq_mgr.save_sequence(
        {
            "id": "seq1",
            "sample_id": "smp1",
            "sample_code": "PHG0001",
            "seq_type": "WGS",
            "title": "test phage genome",
            "sequence": "ATGCATGC",
            "seq_len": 8,
        }
    )

    monkeypatch.setattr(sequence_db, "get_sequence_db_manager", lambda: seq_mgr)
    monkeypatch.setattr(strain_db, "get_strain_db_manager", lambda: strain_mgr)

    captured_batches: List[List[Dict[str, Any]]] = []
    orig_save_batch = strain_mgr.save_records_batch

    def _spy_save_batch(records_list: List[Dict[str, Any]]) -> bool:
        captured_batches.append(records_list)
        return orig_save_batch(records_list)

    monkeypatch.setattr(strain_mgr, "save_records_batch", _spy_save_batch)

    app = FastAPI()
    app.include_router(strains_route.router)
    client = TestClient(app)

    r_search_q = client.get("/api/strain/sequences/search?q=test")
    assert r_search_q.status_code == 200
    assert any(item["id"] == "seq1" for item in r_search_q.json())

    r_search_kw = client.get("/api/strain/sequences/search?keyword=test")
    assert r_search_kw.status_code == 200
    assert any(item["id"] == "seq1" for item in r_search_kw.json())

    r_del = client.delete("/api/strain/sequence/seq1")
    assert r_del.status_code == 200
    assert r_del.json()["success"] is True

    r_after = client.get("/api/strain/sequences/search?q=test")
    assert r_after.status_code == 200
    assert r_after.json() == []

    fasta_path = tmp_path / "import_test.fasta"
    fasta_path.write_text(">STR_001 Klebsiella phage\nATGCGTACGT\n", encoding="utf-8")

    r_imp = client.post("/api/strains/import_paths", json={"paths": [str(fasta_path)]})
    assert r_imp.status_code == 200
    assert r_imp.json()["success"] is True
    assert r_imp.json()["count"] == 1
    assert len(captured_batches) == 1
    rec = captured_batches[0][0]
    for required_key in ("id", "name", "sequence", "addedAt"):
        assert required_key in rec and rec[required_key]
