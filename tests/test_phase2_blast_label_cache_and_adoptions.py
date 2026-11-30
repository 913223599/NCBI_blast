# -*- coding: utf-8 -*-
"""
Phase 2 Wave 2B (W2.1-Adopt) 离线回归与对接测试：
1. BlastLabelCache 迁移重命名、路径深度校验与空壳方法移除；
2. 业务层各模块全面对接 src/core/bio_runtime/ 与 src/core/compat；
3. phage_finder / phage_structure GBK 导出器写入标准 category qualifier；
4. UPGMA / ICTV 阈值 / PHROG / Phold 适配器行为与签名兼容验证。
"""
from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
from Bio import SeqIO

pytestmark = pytest.mark.offline

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_blast_label_cache_migration_and_crud(tmp_path: Path) -> None:
    from src.blast.label_cache import BlastLabelCache, get_blast_label_cache

    legacy_file = REPO_ROOT / "src" / "workbench" / "models" / "annotation_manager.py"
    assert not legacy_file.exists(), "旧文件 annotation_manager.py 必须已物理删除"

    cache = get_blast_label_cache()
    assert isinstance(cache, BlastLabelCache)
    assert cache.root_dir == REPO_ROOT
    assert not hasattr(cache, "full_sync_from_disk")
    assert not hasattr(cache, "batch_update_from_blast")
    assert not hasattr(cache, "blast_db_path")

    # 在隔离临时目录验证 SQLite 建表、哈希与读写闭环
    isolated = BlastLabelCache.__new__(BlastLabelCache)
    isolated.root_dir = tmp_path
    isolated.db_path = tmp_path / "results" / "annotations_v2.db"
    isolated.db_path.parent.mkdir(parents=True, exist_ok=True)
    isolated._init_db()

    h1 = isolated.generate_hash("atgc-atgc\n")
    h2 = isolated.generate_hash("ATGCATGC")
    assert h1 == h2

    isolated.update_annotation(h1, last_known_id="seq_1", blast_identity="Escherichia phage T4")
    assert isolated.get_annotations_by_hashes([h1]) == {h1: "Escherichia phage T4"}

    isolated.update_annotation(h1, custom_label="Custom Phage Label")
    assert isolated.get_annotations_by_hashes([h1]) == {h1: "Custom Phage Label"}
    assert isolated.get_annotations_by_hashes([]) == {}


def test_category_classifier_adopted_by_fuser_and_exporters(tmp_path: Path) -> None:
    from src.analysis.annotation.fuser import AnnotationFuser
    from src.analysis.phage_finder.exporter import build_contig_overlay_gbk, _build_region_seq_record
    from src.analysis.phage_structure.exporter import export_structure_artifacts
    from src.analysis.phage_structure.types import (
        ConnectorProfile,
        ContigStructureResult,
        MorphotypePrediction,
        PhageStructureResult,
        StructuralModuleMatrix,
        StructureProteinItem,
    )
    from src.core.bio_runtime import category_classifier as cc

    assert AnnotationFuser.CATEGORY_RULES is cc.CATEGORY_RULES
    assert AnnotationFuser.EXPLICIT_NOTE_CATEGORY_MAP is cc.EXPLICIT_NOTE_CATEGORY_MAP
    assert AnnotationFuser.GENERIC_HYPOTHETICAL_PATTERNS is cc.GENERIC_HYPOTHETICAL_PATTERNS
    assert AnnotationFuser.UNANNOTATED_PATTERNS is cc.UNANNOTATED_PATTERNS
    assert AnnotationFuser.infer_category("endolysin") == "Lysis"
    assert AnnotationFuser.is_unannotated("DUF1234 domain-containing protein") is True
    assert AnnotationFuser.clean_product_text("major%20capsid%20protein") == "major capsid protein"

    # 1. phage_finder _build_region_seq_record & build_contig_overlay_gbk 写入 category qualifier
    rec_region = _build_region_seq_record(
        record_id="Phage_001",
        description="test region",
        slice_seq="ATG" * 100,
        rel_prophage_start=0,
        rel_prophage_end=300,
        region_label="Phage_001",
        note="test",
        orfs=[{"index": 1, "begin": 1, "end": 90, "strand": 1, "length_aa": 30, "translation": "M" * 29}],
    )
    cds_feats = [f for f in rec_region.features if f.type == "CDS"]
    assert len(cds_feats) == 1
    assert "category" in cds_feats[0].qualifiers
    assert cds_feats[0].qualifiers["category"] == [
        AnnotationFuser.infer_category(cds_feats[0].qualifiers["product"][0])
    ]

    overlay_gbk = build_contig_overlay_gbk(
        contig_id="c1",
        contig_seq="ATG" * 100,
        base_features=[
            {
                "type": "CDS",
                "start_bp": 0,
                "end_bp": 90,
                "strand": 1,
                "locus_tag": "F_1",
                "product": "major capsid protein",
            },
            {
                "type": "CDS",
                "start_bp": 90,
                "end_bp": 180,
                "strand": 1,
                "locus_tag": "F_2",
                "product": "endolysin",
                "category": "Preserved Custom Category",
            },
        ],
        regions=[],
    )
    parsed_overlay = next(SeqIO.parse(io.StringIO(overlay_gbk), "genbank"))
    overlay_cds = {f.qualifiers["locus_tag"][0]: f.qualifiers for f in parsed_overlay.features if f.type == "CDS"}
    assert overlay_cds["F_1"]["category"] == ["Head & Packaging"]
    assert overlay_cds["F_2"]["category"] == ["Preserved Custom Category"]

    # 2. phage_structure export_structure_artifacts 写入 category qualifier
    pred_obj = MorphotypePrediction(
        morphotype_code="Siphoviridae-like",
        morphotype_label_cn="长尾",
        tail_feature_tag="Siphoviridae",
        confidence=0.9,
        decision_basis="test",
    )
    struct_res = PhageStructureResult(
        task_id="t_struct",
        task_name="TestPhage",
        created_at="2026-11-30T00:00:00",
        source_mode="paste",
        primary_prediction=pred_obj,
        contigs=[
            ContigStructureResult(
                contig_id="c1",
                length_bp=300,
                gc_percent=50.0,
                total_orfs=1,
                hmm_matched_orfs=1,
                module_matrix=StructuralModuleMatrix(),
                connector_profile=ConnectorProfile(),
                structural_proteins=[
                    StructureProteinItem(
                        locus_tag="S_01",
                        contig_id="c1",
                        start=1,
                        end=90,
                        strand="+",
                        length_aa=30,
                        product="tail fiber protein",
                        structural_role="TAIL_FIBER_RBP",
                        role_label_cn="RBP",
                        translation="M" * 29,
                    )
                ],
                tmp_analyses=[],
                prediction=pred_obj,
            )
        ],
    )
    out_files = export_structure_artifacts(struct_res, {"c1": "ATG" * 100}, tmp_path / "struct_out")
    gbk_rec = next(SeqIO.parse(out_files["gbk"], "genbank"))
    struct_cds = [f for f in gbk_rec.features if f.type == "CDS"]
    assert len(struct_cds) == 1
    assert struct_cds[0].qualifiers["category"] == ["Tail & Host Interaction"]


def test_path_helpers_dedup_and_contig_depth_wsl(tmp_path: Path) -> None:
    from src.analysis.annotation.deep_audit import DeepSafetyAuditor
    from src.analysis.annotation.functional_assigner import FunctionalAssigner
    from src.analysis.protein_search import blast_runner as ps_runner
    from src.assembly.utils import contig_depth
    from src.core.bio_runtime.wsl_paths import to_wsl_path
    from src.utils.phage_dataset import indexer as ds_indexer

    assert not hasattr(FunctionalAssigner, "_get_short_path")
    assert not hasattr(FunctionalAssigner, "_get_wsl_path")
    assert not hasattr(DeepSafetyAuditor, "_get_wsl_path")
    assert not hasattr(ps_runner, "get_windows_short_path")
    assert not hasattr(ds_indexer, "_to_windows_short_path")

    sample = tmp_path / "demo.fasta"
    sample.write_text(">a\nATGC\n", encoding="utf-8")
    assert contig_depth._to_wsl_path(str(sample)) == to_wsl_path(str(sample))


def test_phrog_catalog_adoptions(tmp_path: Path) -> None:
    from src.analysis.phage_structure.phrog_catalog import PhrogCatalog
    from src.core.bio_runtime.phrog_catalog import clear_core_phrog_catalog_cache
    from src.phage_discovery.data.phrog_teacher import classify_phrog_category, load_phrog_annotations
    from src.phylo.engines.marker.terl_extractor import TerlExtractor

    clear_core_phrog_catalog_cache()
    phrog_tsv = tmp_path / "phrog_annot_v4.tsv"
    phold_tsv = tmp_path / "phold_annots_updated.tsv"
    phrog_tsv.write_text(
        "phrog\tcolor\tannot\tcategory\n"
        "2\tblue\tterminase large subunit\thead and packaging\n"
        "14\tgreen\ttail fiber protein\ttail\n"
        "99\tgrey\tNA\tunknown function\n",
        encoding="utf-8",
    )
    phold_tsv.write_text("phrog\tfunction\tproduct\n", encoding="utf-8")

    cat = PhrogCatalog(phrog_tsv=phrog_tsv, phold_tsv=phold_tsv)
    assert cat.get_phrog_info("2") == ("head and packaging", "terminase large subunit")
    assert "phrog_2" in cat.structural_phrog_ids()

    annots = load_phrog_annotations(phrog_tsv)
    assert annots["phrog_2"] == ("head and packaging", "terminase large subunit")
    assert classify_phrog_category("14", annots) == "phrog_tail_lysis"

    ext = TerlExtractor.__new__(TerlExtractor)
    ext.pharokka_db_dir = tmp_path
    terl_names = ext.load_terl_phrog_names()
    assert terl_names == {"phrog_2"}
    clear_core_phrog_catalog_cache()


def test_phold_adoptions_and_compat(tmp_path: Path) -> None:
    from src.analysis.annotation.engines.phold_engine import PholdEngine
    from src.core.bio_runtime.phold_adapter import HOST_ADVERSARIAL_SOURCES as CORE_HOST_SOURCES
    from src.phage_discovery.teachers import phold_teacher

    assert phold_teacher.HOST_ADVERSARIAL_SOURCES is CORE_HOST_SOURCES

    tsv = tmp_path / "phold_per_cds_predictions.tsv"
    tsv.write_text(
        "cds_id\tphrog\tfunction\tproduct\tannotation_confidence\tbitscore\tevalue\tprostt5_confidence\ttophit_protein\n"
        "c1\t42\ttail\ttail tube protein\thigh\t200.0\t1e-30\t0.91\tp1\n",
        encoding="utf-8",
    )
    parsed = phold_teacher.parse_phold_predictions_tsv(tsv)
    assert parsed["c1"]["phrog"] == "42"
    assert parsed["c1"]["source_type"] == "phrog"

    engine = PholdEngine()
    engine._cleanup_gpu_memory()


def test_viridic_ictv_and_upgma_adoptions(tmp_path: Path) -> None:
    from src.core.bio_runtime import ictv_thresholds as core_ictv
    from src.figure_studio.models import ViridicRenderRequest
    from src.figure_studio.renderers.viridic_renderer import ViridicHeatmapRenderer, _reorder_data
    from src.phylo.engines.ani.viridic_ani import classify_ictv_threshold
    from src.phylo.engines.tree.nj import (
        build_tree_from_distance_matrix,
        build_upgma_tree_from_distance_matrix,
    )
    from src.phylo.models.errors import InvalidInputError

    status, mosaic = classify_ictv_threshold(
        core_ictv.ICTV_SPECIES_ANI_THRESHOLD, 97.0, 90.0, 90.0
    )
    assert status == "same_species" and mosaic is False

    status_nov, mosaic_nov = classify_ictv_threshold(35.0, 85.0, 20.0, 30.0)
    assert status_nov == "novel_genus_candidate" and mosaic_nov is True

    # nj.py UPGMA 输入校验与超度量树兼容
    with pytest.raises(InvalidInputError):
        build_upgma_tree_from_distance_matrix(["A", "B"], np.zeros((2, 2)))

    dist = np.array(
        [
            [0.0, 0.2, 0.8, 0.8],
            [0.2, 0.0, 0.8, 0.8],
            [0.8, 0.8, 0.0, 0.3],
            [0.8, 0.8, 0.3, 0.0],
        ],
        dtype=np.float64,
    )
    root = build_tree_from_distance_matrix(["A", "B", "C", "D"], dist, method="upgma", use_gpu=False)
    assert len(root.children) == 2

    # viridic_renderer._reorder_data + render(mode="tree_triangle") 兼容 linkage
    labels = ["Phage_1", "Phage_2", "Phage_3"]
    wg = np.array([[100.0, 96.0, 40.0], [96.0, 100.0, 42.0], [40.0, 42.0, 100.0]])
    af = np.array([[100.0, 95.0, 30.0], [95.0, 100.0, 32.0], [30.0, 32.0, 100.0]])
    ord_labels, _, _, _, info = _reorder_data(labels, wg, af, [40000, 41000, 39000], cluster_reorder=True)
    assert set(ord_labels) == set(labels)
    assert info is not None and "Z" in info
    assert info["Z"].shape == (2, 4)

    rendered = ViridicHeatmapRenderer.render(
        tmp_path / "vir_fig",
        ViridicRenderRequest(
            mode="tree_triangle",
            labels=labels,
            wgani_matrix=wg.tolist(),
            af_matrix=af.tolist(),
            genome_lengths=[40000, 41000, 39000],
            formats=["svg"],
            dpi=100,
        ),
    )
    assert len(rendered) == 1 and rendered[0].is_file()


def test_core_annotations_route_and_sequence_annotator_phold_parse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import patch

    import src.backend.routes.core as core_route
    import src.blast.label_cache as label_cache_mod
    from src.analysis.phage_structure import sequence_annotator as sa_mod
    from src.analysis.phage_structure.types import StructureProteinItem

    class _DummyLabelCache:
        def get_annotations_by_hashes(self, hashes):
            return {h: "Escherichia phage T4" for h in hashes}

    monkeypatch.setattr(label_cache_mod, "get_blast_label_cache", lambda: _DummyLabelCache())
    res_map = asyncio.run(core_route.get_annotations('["abc123"]'))
    assert "abc123" in res_map and "Escherichia phage" in res_map["abc123"]

    # sequence_annotator.enhance_with_phold_3d 复用 phold_adapter.parse_phold_predictions_tsv
    phold_db = tmp_path / "phold_db"
    phold_db.mkdir()
    work_tmp = tmp_path / "sa_phold"
    work_tmp.mkdir()

    def _fake_subproc(cmd, **kwargs):
        cmp_out = work_tmp / "cmp_out"
        cmp_out.mkdir(parents=True, exist_ok=True)
        (cmp_out / "phold_per_cds_predictions.tsv").write_text(
            "cds_id\tphrog\tfunction\tproduct\tannotation_confidence\tbitscore\tevalue\tprostt5_confidence\ttophit_protein\n"
            "c1||CDS_1\t42\ttail\ttail fiber protein\thigh\t250.0\t1e-40\t0.95\tp1\n",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    contig_map = {
        "c1": {
            "proteins": [
                StructureProteinItem(
                    locus_tag="CDS_1",
                    contig_id="c1",
                    start=1,
                    end=900,
                    strand="+",
                    length_aa=250,
                    product="hypothetical protein",
                    translation="M" * 250,
                )
            ]
        }
    }
    with (
        patch.object(sa_mod, "check_phold_ready", return_value=True),
        patch.object(sa_mod.ToolConfig, "get_db_dir", return_value=phold_db),
        patch.object(sa_mod.WSLManager, "ensure_project_link"),
        patch.object(sa_mod.WSLManager, "to_wsl_path", side_effect=lambda p: p),
        patch.object(sa_mod.WSLManager, "get_best_distro", return_value="Ubuntu"),
        patch.object(sa_mod.tempfile, "mkdtemp", return_value=str(work_tmp)),
        patch.object(sa_mod.subprocess, "run", side_effect=_fake_subproc),
    ):
        updated = sa_mod.enhance_with_phold_3d(contig_map, workers=2, min_aa=200)

    assert updated == 1
    prot = contig_map["c1"]["proteins"][0]
    assert prot.product == "tail fiber protein"
    assert prot.phrog_id == "phrog_42"
    assert prot.evidence_source == "phold_3d"

