# -*- coding: utf-8 -*-
"""
Phase 1 W1.3 离线单元测试：
1. PharokkaEngine 命令参数构建 (-c genetic_code / --dnaapler)；
2. BuiltinAnnotator 动态密码子表（Table 4 不被 TGA 截断）与 Pyrodigal 优先/回退；
3. BuiltinAnnotator.scan_noncoding_rna_wsl 无 WSL 优雅降级与 Aragorn / tRNAscan-SE 解析；
4. ProdigalEngine / BuiltinEngine -g 密码表参数与非编码 RNA 特征合并；
5. protein_gate 与 expert_c_orf 使用 METAGENOMIC_BINS_11。
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.analysis.annotation.types import AnnotationRunRequest, FeatureItem

pytestmark = pytest.mark.offline


def test_build_pharokka_cmd_genetic_code_and_dnaapler() -> None:
    from src.analysis.annotation.engines.pharokka_engine import _build_pharokka_cmd

    req_default = AnnotationRunRequest(genetic_code=11, enable_dnaapler=False)
    cmd_default = _build_pharokka_cmd(
        "/tmp/in.fasta", "/tmp/out", "/db/pharokka", 4, "ANNO", req_default
    )
    assert cmd_default[:2] == ["pharokka.py", "-i"]
    assert "-c" not in cmd_default
    assert "--dnaapler" not in cmd_default

    req_table4 = AnnotationRunRequest(genetic_code=4, enable_dnaapler=False)
    cmd_table4 = _build_pharokka_cmd(
        "/tmp/in.fasta", "/tmp/out", "/db/pharokka", 4, "ANNO", req_table4
    )
    assert "-c" in cmd_table4
    c_idx = cmd_table4.index("-c")
    assert cmd_table4[c_idx + 1] == "4"
    assert "--dnaapler" not in cmd_table4

    req_dnaapler = AnnotationRunRequest(genetic_code=15, enable_dnaapler=True)
    cmd_dnaapler = _build_pharokka_cmd(
        "/tmp/in.fasta", "/tmp/out", "/db/pharokka", 4, "ANNO", req_dnaapler
    )
    assert "-c" in cmd_dnaapler
    c_idx2 = cmd_dnaapler.index("-c")
    assert cmd_dnaapler[c_idx2 + 1] == "15"
    assert "--dnaapler" in cmd_dnaapler


def test_builtin_annotator_table4_fallback_not_truncated_by_tga() -> None:
    from src.analysis.annotation.builtin_annotator import BuiltinAnnotator

    # 105 bp 序列：ATG + 48bp + TGA + 48bp + TAA (在 Table 4 中 TGA 为 Trp 'W'，不应提前终止)
    seq_table4 = "ATG" + ("GCTGCT" * 8) + "TGA" + ("GCTGCT" * 8) + "TAA"
    assert len(seq_table4) == 105

    with patch("src.analysis.annotation.builtin_annotator.predict_orfs_pyrodigal", return_value=None):
        anno_t4 = BuiltinAnnotator(genetic_code=4, min_orf_len_bp=90, prefix="T4")
        orfs_t4 = anno_t4.find_orfs_in_sequence("contig_t4", seq_table4)
        assert len(orfs_t4) == 1
        assert orfs_t4[0]["start"] == 1
        assert orfs_t4[0]["end"] == 105
        assert orfs_t4[0]["length_bp"] == 105
        assert "W" in orfs_t4[0]["translation"]

        anno_t11 = BuiltinAnnotator(genetic_code=11, min_orf_len_bp=90, prefix="T11")
        orfs_t11 = anno_t11.find_orfs_in_sequence("contig_t11", seq_table4)
        assert orfs_t11 == []


def test_builtin_annotator_prefers_pyrodigal_when_available() -> None:
    from src.analysis.annotation.builtin_annotator import BuiltinAnnotator

    stub_orfs = [
        {
            "contig": "c1",
            "start": 1,
            "end": 120,
            "strand": "+",
            "length_bp": 120,
            "score": 45.0,
            "nucleotide_seq": "ATG" + "GCT" * 38 + "TAA",
            "translation": "M" + "A" * 38,
        }
    ]
    with patch("src.analysis.annotation.builtin_annotator.predict_orfs_pyrodigal", return_value=stub_orfs) as mock_pred:
        anno = BuiltinAnnotator(genetic_code=4, min_orf_len_bp=90)
        res = anno.find_orfs_in_sequence("c1", "A" * 150)
        mock_pred.assert_called_once_with("A" * 150, contig_id="c1", genetic_code=4, min_orf_bp=90)
        assert res == stub_orfs


def test_scan_noncoding_rna_wsl_returns_empty_without_wsl(tmp_path: Path) -> None:
    from src.analysis.annotation.builtin_annotator import BuiltinAnnotator

    fasta = tmp_path / "test.fasta"
    fasta.write_text(">contig_1\n" + "ATCG" * 50 + "\n", encoding="utf-8")

    anno = BuiltinAnnotator()
    with patch("src.assembly.env.wsl_manager.WSLManager.is_available", return_value=False):
        feats = anno.scan_noncoding_rna_wsl(fasta, tmp_path, prefix="TEST")
    assert feats == []


def test_scan_noncoding_rna_wsl_parses_aragorn_output(tmp_path: Path) -> None:
    from src.analysis.annotation.builtin_annotator import BuiltinAnnotator

    fasta = tmp_path / "phage.fasta"
    fasta.write_text(">contig_phage\n" + "ATCG" * 200 + "\n", encoding="utf-8")

    aragorn_stdout = (
        ">contig_phage\n"
        "2 genes found\n"
        "1   tRNA-Ala                [10,85]      34      (tgc)\n"
        "2   tmRNA                   c[120,450]   101,135 ANDENYALAA*\n"
    )

    def fake_run(argv: List[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "which" in argv and "aragorn" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="/usr/bin/aragorn\n", stderr="")
        if "aragorn" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout=aragorn_stdout, stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

    anno = BuiltinAnnotator(genetic_code=11)
    with (
        patch("src.assembly.env.wsl_manager.WSLManager.is_available", return_value=True),
        patch("src.assembly.env.wsl_manager.WSLManager.get_best_distro", return_value="Ubuntu"),
        patch("src.assembly.env.wsl_manager.WSLManager.to_wsl_path", return_value="/tmp/phage.fasta"),
        patch("subprocess.run", side_effect=fake_run),
    ):
        feats = anno.scan_noncoding_rna_wsl(fasta, tmp_path, prefix="PHG")

    assert len(feats) == 2
    assert feats[0].feature_type == "tRNA"
    assert feats[0].contig_id == "contig_phage"
    assert feats[0].start == 10 and feats[0].end == 85
    assert feats[0].strand == "+"
    assert "tRNA-Ala" in feats[0].product

    assert feats[1].feature_type == "tmRNA"
    assert feats[1].start == 120 and feats[1].end == 450
    assert feats[1].strand == "-"


def test_scan_noncoding_rna_wsl_parses_trnascan_output(tmp_path: Path) -> None:
    from src.analysis.annotation.builtin_annotator import BuiltinAnnotator

    fasta = tmp_path / "bact.fasta"
    fasta.write_text(">contig_bact\n" + "ATCG" * 200 + "\n", encoding="utf-8")

    trnascan_stdout = (
        "Sequence\t\ttRNA\tBounds\ttRNA\tAnti\tIntron Bounds\tInf\n"
        "Name\t\t#\tBegin\tEnd\tType\tCodon\tBegin\tEnd\tScore\tNote\n"
        "--------\t------\t-----\t-----\t----\t-----\t-----\t-----\t-----\t----\n"
        "contig_bact\t1\t200\t274\tGly\tGCC\t0\t0\t65.2\t\n"
        "contig_bact\t2\t500\t425\tMet\tCAT\t0\t0\t71.0\t\n"
    )

    def fake_run(argv: List[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "which" in argv and "aragorn" in argv:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")
        if "which" in argv and "tRNAscan-SE" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="/usr/bin/tRNAscan-SE\n", stderr="")
        if "tRNAscan-SE" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout=trnascan_stdout, stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="")

    anno = BuiltinAnnotator(genetic_code=11)
    with (
        patch("src.assembly.env.wsl_manager.WSLManager.is_available", return_value=True),
        patch("src.assembly.env.wsl_manager.WSLManager.get_best_distro", return_value="Ubuntu"),
        patch("src.assembly.env.wsl_manager.WSLManager.to_wsl_path", return_value="/tmp/bact.fasta"),
        patch("subprocess.run", side_effect=fake_run),
    ):
        feats = anno.scan_noncoding_rna_wsl(fasta, tmp_path, prefix="BAC")

    assert len(feats) == 2
    assert feats[0].feature_type == "tRNA"
    assert feats[0].start == 200 and feats[0].end == 274 and feats[0].strand == "+"
    assert "Gly" in feats[0].product

    assert feats[1].feature_type == "tRNA"
    assert feats[1].start == 425 and feats[1].end == 500 and feats[1].strand == "-"
    assert "Met" in feats[1].product


def test_prodigal_engine_cmd_and_builtin_prodigal_merge_noncoding_rna(tmp_path: Path) -> None:
    from src.analysis.annotation.engines.builtin_engine import BuiltinEngine
    from src.analysis.annotation.engines.prodigal_engine import ProdigalEngine, _build_prodigal_cmd

    req = AnnotationRunRequest(sample_type="PHAGE", genetic_code=4, min_contig_len=90)
    cmd = _build_prodigal_cmd("/in.fa", "/out.gff", "/out.faa", "/out.ffn", req)
    assert "-g" in cmd
    g_idx = cmd.index("-g")
    assert cmd[g_idx + 1] == str(req.genetic_code)

    fasta = tmp_path / "sample.fasta"
    seq = "ATG" + ("GCTGCT" * 18) + "TAA"
    fasta.write_text(f">c1\n{seq}\n", encoding="utf-8")

    mock_rna = [
        FeatureItem(
            id="PHG_RNA_0001",
            locus_tag="PHG_RNA_0001",
            contig_id="c1",
            feature_type="tRNA",
            start=1,
            end=72,
            strand="+",
            length_bp=72,
            product="tRNA-Ala(tgc)",
            source_engine="Aragorn",
        )
    ]

    # 验证 BuiltinEngine 合并非编码 RNA
    builtin_engine = BuiltinEngine()
    with patch(
        "src.analysis.annotation.builtin_annotator.BuiltinAnnotator.scan_noncoding_rna_wsl",
        return_value=mock_rna,
    ) as mock_scan:
        feats_b, _ = asyncio.run(builtin_engine.run(fasta, tmp_path / "b_out", req, 2, "PHG"))
        mock_scan.assert_called_once()
        assert any(f.feature_type == "tRNA" and f.locus_tag == "PHG_RNA_0001" for f in feats_b)

    # 验证 ProdigalEngine 合并非编码 RNA
    prod_work = tmp_path / "p_out"
    prod_work.mkdir(parents=True, exist_ok=True)
    (prod_work / "PHG_prodigal.gff").write_text(
        "##gff-version 3\nc1\tProdigal\tCDS\t1\t108\t20.0\t+\t0\tID=1_1\n",
        encoding="utf-8",
    )
    (prod_work / "PHG.faa").write_text(">c1_1\nMAAAAAAAA\n", encoding="utf-8")

    fake_runner = MagicMock()
    fake_runner.run_command = AsyncMock(return_value=0)
    prodigal_engine = ProdigalEngine()
    with (
        patch("src.assembly.engine.runner.CommandRunner", return_value=fake_runner),
        patch("src.assembly.env.wsl_manager.WSLManager.to_wsl_path", side_effect=lambda p: p),
        patch(
            "src.analysis.annotation.builtin_annotator.BuiltinAnnotator.scan_noncoding_rna_wsl",
            return_value=mock_rna,
        ) as mock_scan_p,
    ):
        feats_p, _ = asyncio.run(prodigal_engine.run(fasta, prod_work, req, 2, "PHG"))
        mock_scan_p.assert_called_once()
        assert any(f.feature_type == "CDS" for f in feats_p)
        assert any(f.feature_type == "tRNA" and f.locus_tag == "PHG_RNA_0001" for f in feats_p)


def test_protein_gate_and_expert_c_use_metagenomic_bins_11() -> None:
    pyrodigal = pytest.importorskip("pyrodigal", reason="pyrodigal 未安装")

    from src.core.bio_services.orf_predictor import METAGENOMIC_BINS_11
    from src.phage_discovery.benchmark.metrics import PredictedRegion
    from src.phage_discovery.experts import expert_c_orf
    from src.phage_discovery.inference import protein_gate

    if METAGENOMIC_BINS_11 is None:
        pytest.skip("pyrodigal 未安装")

    real_gf = pyrodigal.GeneFinder

    with patch("pyrodigal.GeneFinder", wraps=real_gf) as spy_gf:
        seq = "ATG" + ("GCTGCT" * 40) + "TAA"
        protein_gate._predict_orfs_for_regions(
            {"c1": seq},
            [PredictedRegion("c1", 0, len(seq), 0.95, 0.92, 1)],
        )
        assert spy_gf.call_count >= 1
        _, kwargs = spy_gf.call_args
        assert kwargs.get("metagenomic_bins") is METAGENOMIC_BINS_11

    prev_gf = expert_c_orf._GF
    try:
        expert_c_orf._GF = None
        with patch("pyrodigal.GeneFinder", wraps=real_gf) as spy_gf_c:
            expert_c_orf._get_gf()
            spy_gf_c.assert_called_once()
            _, kwargs_c = spy_gf_c.call_args
            assert kwargs_c.get("metagenomic_bins") is METAGENOMIC_BINS_11
    finally:
        expert_c_orf._GF = prev_gf
