# -*- coding: utf-8 -*-
"""
Phase 1 步骤一离线测试：共享生信服务底座与注释契约扩展。
覆盖 CheckV 服务、DefenseFinder/dbAPIS 扫描服务、Pyrodigal 密码表与 ORF 预测器、以及 Annotation 类型向后兼容性。
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.offline


def test_checkv_service_locate_parse_and_cache(tmp_path: Path) -> None:
    from src.core.bio_services.checkv_service import (
        locate_checkv_db,
        parse_checkv_quality_summary,
        run_checkv_quality,
    )

    db_root = tmp_path / "database"
    inner_db = db_root / "checkv_db" / "checkv-db-v1.5"
    (inner_db / "hmm_db").mkdir(parents=True)
    assert locate_checkv_db(db_root=db_root) == inner_db.resolve()

    tsv = tmp_path / "quality_summary.tsv"
    tsv.write_text(
        "\n".join([
            "contig_id\tcontig_length\tprovirus\tproviral_length\tgene_count\tviral_genes\thost_genes\tcheckv_quality\tmiuvig_quality\tcompleteness\tcompleteness_method\tcontamination\tkmer_freq\twarnings",
            "Phage_A\t48500\tNo\tNA\t72\t64\t0\tComplete\tHigh-quality\t100.0\tDTR (high-confidence)\t0.0\t1.0\t",
            "Phage_B\t12000\tYes\t9500\t18\t10\t4\tMedium-quality\tGenome-fragment\t58.5\tAAI-based\t20.83\t1.0\tcontig >1.5x",
            "Phage_C\t4000\tNo\tNA\t6\t0\t0\tNot-determined\tGenome-fragment\tNA\tNA\t0.0\t1.0\tno viral genes",
        ]) + "\n",
        encoding="utf-8",
    )
    parsed = parse_checkv_quality_summary(tsv)
    assert parsed["Phage_A"].checkv_quality == "Complete"
    assert parsed["Phage_A"].completeness == 100.0
    assert parsed["Phage_A"].contamination == 0.0
    assert parsed["Phage_B"].provirus == "Yes"
    assert parsed["Phage_B"].host_genes == 4
    assert parsed["Phage_C"].completeness is None

    # 缓存命中测试：不调用 WSL 直接复用缓存产物
    fasta_file = tmp_path / "query.fasta"
    fasta_file.write_text(">Phage_A\n" + ("ATGCGATAGCTAGCTA" * 20) + "\n", encoding="utf-8")
    cache_dir = tmp_path / "cache"
    import hashlib

    sha = hashlib.sha256(fasta_file.read_bytes()).hexdigest()[:24]
    cached_run = cache_dir / sha
    cached_run.mkdir(parents=True)
    (cached_run / "quality_summary.tsv").write_text(tsv.read_text(encoding="utf-8"), encoding="utf-8")

    out_dir = tmp_path / "run_out"
    res = run_checkv_quality(fasta_file, out_dir, cache_dir=cache_dir)
    assert res.available is True
    assert res.status == "cached"
    assert res.primary is not None
    assert res.primary.contig_id == "Phage_A"
    assert (out_dir / "quality_summary.tsv").is_file()

    # 缺库 / 无 WSL 时优雅降级
    empty_cache = tmp_path / "empty_cache"
    with patch("src.core.bio_services.checkv_service.locate_checkv_db", return_value=None):
        degraded = run_checkv_quality(fasta_file, tmp_path / "out_none", cache_dir=empty_cache)
    assert degraded.available is False
    assert degraded.status == "unavailable"


def test_defense_scanner_splits_antidefense_and_host_defense(tmp_path: Path) -> None:
    from src.core.bio_services.defense_scanner import (
        parse_defense_scan_payload,
        resolve_defense_hmm_paths,
        scan_defense_and_antidefense,
    )

    db_root = tmp_path / "database"
    profiles_dir = db_root / "defense_finder" / "defense-finder-models" / "profiles"
    profiles_dir.mkdir(parents=True)
    (profiles_dir / "Cas9.hmm").write_text("HMMER3/f\n", encoding="utf-8")
    (db_root / "phagescope" / "defense_systems").mkdir(parents=True)
    (db_root / "phagescope" / "defense_systems" / "dbAPIS.hmm").write_text("HMMER3/f\n", encoding="utf-8")

    libs = resolve_defense_hmm_paths(db_root=db_root)
    assert "defense_finder" in libs
    assert "dbapis" in libs

    raw_hits = {
        "CDS_001": {"dbapis": ["AcrIIA4", 1.2e-30, 125.4]},
        "CDS_002": {"defense_finder": ["Cas9_typeII", 3.4e-20, 98.1]},
        "CDS_003": {"defense_finder": ["anti_CBASS_Acb1", 2.0e-18, 88.0]},
    }
    anti_def, host_def = parse_defense_scan_payload(raw_hits)
    assert {x["cds_id"] for x in anti_def} == {"CDS_001", "CDS_003"}
    assert [x["cds_id"] for x in host_def] == ["CDS_002"]

    faa = tmp_path / "empty.faa"
    faa.write_text("", encoding="utf-8")
    res = scan_defense_and_antidefense(faa, tmp_path / "work")
    assert res["available"] is False
    assert res["anti_defense_systems"] == []
    assert res["host_defense_hits"] == []


def test_orf_predictor_and_genetic_code_selector_compat() -> None:
    from src.analysis.phage_structure.genetic_code_selector import (
        METAGENOMIC_BINS_11,
        SUPPORTED_GENETIC_CODES,
        select_optimal_genetic_code,
    )
    from src.core.bio_services.orf_predictor import (
        get_stop_codons_for_table,
        predict_orfs_pyrodigal,
    )

    assert SUPPORTED_GENETIC_CODES == (11, 4, 15)
    assert get_stop_codons_for_table(11) == frozenset({"TAA", "TAG", "TGA"})
    assert get_stop_codons_for_table(4) == frozenset({"TAA", "TAG"})
    assert get_stop_codons_for_table(15) == frozenset({"TAA", "TGA"})

    # 验证短序列直接调用与回退安全
    code, switched, stats = select_optimal_genetic_code("ATG" * 100)
    assert code == 11
    assert switched is False
    assert stats == {}

    # 构造 1600bp 标准编码序列（多基因无内含终止子）验证 predict_orfs_pyrodigal
    orf_body = "ATGGCTGCTAAAGTTGCTCTGATCGATCGTACCGCTGAACGTCTGAAAGCT" * 10 + "TAA"
    seq = ("AAGGAGGAAAAAA" + orf_body) * 4
    orfs = predict_orfs_pyrodigal(seq, genetic_code=11, min_orf_bp=90)
    if METAGENOMIC_BINS_11 is not None:
        assert orfs is not None
        assert len(orfs) >= 1
        assert all(o["length_aa"] >= 29 for o in orfs)


def test_annotation_types_backward_compatible() -> None:
    from src.analysis.annotation.types import (
        AnnotationRunRequest,
        AnnotationSummary,
        SafetyAuditResult,
        SafetyHitItem,
    )

    req = AnnotationRunRequest(fasta_content=">seq1\nATGCGT\n")
    assert req.enable_checkv is True
    assert req.enable_defense_scan is True
    assert req.auto_select_genetic_code is False
    assert req.enable_dnaapler is False

    hit = SafetyHitItem(cds_id="C1", target_id="T1", identity=95.0, evalue="1e-20", bitscore=150.0)
    assert hit.confidence_tier is None

    audit = SafetyAuditResult()
    assert audit.anti_defense_systems == []
    assert audit.host_defense_hits == []
    assert audit.borderline_hits == []

    summary = AnnotationSummary()
    assert summary.genetic_code_used == 11
    assert summary.checkv_quality is None
