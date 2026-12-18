# -*- coding: utf-8 -*-
"""
统一 RBP 科学判别器、泛基因组比较算法（对齐/剪枝/RBH 受体矩阵/缺失态处理）与配型谱联动单元测试。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest


@pytest.mark.offline
def test_rbp_classifier_excludes_false_positives_and_captures_true_rbps() -> None:
    """RBP 判别器须拦截内溶素/标尺/颈部假阳性，放行 baseplate spike 与高覆盖 PhaRBP 尾蛋白。"""
    from src.core.bio_services.rbp_classifier import classify_rbp_candidate

    # 1. 假阳性拦截：endolysin / tape measure / neck / major tail 即使撞上 PhaRBP 也必须拦截
    fake_hit = {
        "target_id": "YP_FAKE",
        "asset_id": "PHARP:0001",
        "identity": 52.0,
        "evalue": "1e-40",
        "plddt_mean": 82.0,
        "qcov": 80.0,
        "align_len": 200,
    }
    for prod in (
        "endolysin",
        "tail length tape measure protein",
        "tail completion or Neck1 protein",
        "major tail protein with Ig-like domain",
        "tail assembly chaperone",
        "head-tail adaptor Ad1",
        "portal protein",
    ):
        res = classify_rbp_candidate(prod, length_aa=300, pharbp_hit=fake_hit)
        assert res.is_rbp is False, f"{prod} 不应被误判为 RBP"

    # 2. 低覆盖短片段撞库拦截（例如 1500 aa 蛋白仅 45 aa 局部 coiled-coil 命中）
    low_cov_hit = {
        "target_id": "YP_LOW",
        "asset_id": "PHARP:0002",
        "identity": 48.0,
        "evalue": "1e-12",
        "plddt_mean": 75.0,
        "qcov": 3.0,
        "scov": 12.0,
        "align_len": 45,
    }
    res_low = classify_rbp_candidate("tail protein", length_aa=1500, pharbp_hit=low_cov_hit)
    assert res_low.is_rbp is False

    # 3. 文本强证据：baseplate spike / tail fiber / depolymerase 即使不在 PhaRBP 库也能检出为 confirmed
    res_spike = classify_rbp_candidate("baseplate spike", length_aa=213, pharbp_hit=None)
    assert res_spike.is_rbp is True
    assert res_spike.confidence_tier == "confirmed"
    assert res_spike.role == "Tail Spike"

    res_depoly = classify_rbp_candidate("tail spike pectate lyase depolymerase", length_aa=620, pharbp_hit=None)
    assert res_depoly.is_rbp is True
    assert res_depoly.confidence_tier == "confirmed"

    # 4. 泛称 tail protein / hypothetical protein 通过覆盖度门控命中 PhaRBP -> candidate
    good_hit = {
        "target_id": "YP_009998290.1",
        "asset_id": "PHARP:0003",
        "identity": 55.9,
        "evalue": "0.0",
        "plddt_mean": 63.3,
        "qcov": 65.0,
        "scov": 72.0,
        "align_len": 980,
    }
    res_tail = classify_rbp_candidate("tail protein", length_aa=1509, pharbp_hit=good_hit)
    assert res_tail.is_rbp is True
    assert res_tail.confidence_tier == "candidate"
    assert res_tail.role == "RBP"

    res_hypo = classify_rbp_candidate("hypothetical protein", length_aa=450, pharbp_hit=good_hit)
    assert res_hypo.is_rbp is True
    assert res_hypo.confidence_tier == "candidate"


@pytest.mark.offline
def test_fast_seq_identity_handles_equal_length_shift_and_indels() -> None:
    """fast_seq_identity 须正确处理等长 1aa 移位序列与中度插入缺失，不再错判为 0.0。"""
    from src.analysis.pan_genomics.fast_matcher import fast_seq_identity

    # 1. 等长移位序列（N 端多 1 个 M，C 端少 1 个 K，实际一致性 >98%，旧 zip 逻辑会直接误判 0.0）
    core = "ACDEFGHIKLMNPQRSTVWY" * 8
    s1 = "M" + core
    s2 = core + "K"
    assert len(s1) == len(s2)
    ident_shift = fast_seq_identity(s1, s2, ident_thresh=0.5, cov_thresh=0.5)
    assert ident_shift > 0.95

    # 2. 长序列含一段连续 50aa 插入（旧 gap 罚分扣分过重，真实一致性应接近 len1/len2）
    base = "ACDEFGHIKLMNPQRSTVWY" * 10  # 200 aa
    ins = base[:100] + ("A" * 40) + base[100:]  # 240 aa, 200/240 = 0.833
    ident_indel = fast_seq_identity(base, ins, ident_thresh=0.5, cov_thresh=0.5)
    assert ident_indel >= 0.80


@pytest.mark.offline
def test_pan_genomics_tail_rbh_and_missing_receptor_not_fake_orthogonal() -> None:
    """泛基因组受体比较须识别 is_rbp、采用对称最佳匹配，且无 RBP 样本输出 None 而非 0% 正交。"""
    from src.analysis.pan_genomics.clustering_tree import analyze_receptor_orthology
    from src.analysis.pan_genomics.engine import PanGenomicsEngine

    seq_a = "ACDEFGHIKLMNPQRSTVWY" * 15  # 300 aa
    seq_b = seq_a[:285] + ("G" * 15)     # ~95% identical

    sample_data: Dict[str, Dict[str, Any]] = {
        "S1": {
            "sample_name": "Phage_A",
            "features": [
                {
                    "id": "G1",
                    "locus_tag": "A_01",
                    "feature_type": "CDS",
                    "product": "tail protein",
                    "is_rbp": True,
                    "rbp_info": {"confidence_tier": "candidate", "target_id": "REF_1"},
                    "translation": seq_a,
                    "length_aa": len(seq_a),
                },
                {
                    "id": "G2",
                    "locus_tag": "A_02",
                    "feature_type": "CDS",
                    "product": "endolysin",
                    "is_rbp": False,
                    "translation": "MKTAY" * 40,
                    "length_aa": 200,
                },
            ],
        },
        "S2": {
            "sample_name": "Phage_B",
            "features": [
                {
                    "id": "G3",
                    "locus_tag": "B_01",
                    "feature_type": "CDS",
                    "product": "tail protein",
                    "is_rbp": True,
                    "rbp_info": {"confidence_tier": "candidate", "target_id": "REF_1"},
                    "translation": seq_b,
                    "length_aa": len(seq_b),
                }
            ],
        },
        "S3": {
            "sample_name": "Phage_NoRBP",
            "features": [
                {
                    "id": "G4",
                    "locus_tag": "C_01",
                    "feature_type": "CDS",
                    "product": "major capsid protein",
                    "is_rbp": False,
                    "translation": "VVVVW" * 50,
                    "length_aa": 250,
                }
            ],
        },
    }

    eng = PanGenomicsEngine()
    tail_list, tail_matrix = eng._analyze_tail_operons(sample_data, max_workers=2)
    assert len(tail_list) == 2
    assert tail_matrix["S1"]["S2"] is not None
    assert tail_matrix["S1"]["S2"] >= 90.0
    # S3 未检出任何 RBP，必须为 None 而非伪造 0.0%
    assert tail_matrix["S1"]["S3"] is None
    assert tail_matrix["S2"]["S3"] is None

    orth = analyze_receptor_orthology(
        tail_matrix=tail_matrix,
        ani_matrix={"S1": {"S2": 99.0, "S3": 98.0}, "S2": {"S1": 99.0, "S3": 98.0}, "S3": {"S1": 98.0, "S2": 98.0}},
        sample_names={"S1": "Phage_A", "S2": "Phage_B", "S3": "Phage_NoRBP"},
    )
    assert len(orth["overlapping_pairs"]) == 1
    assert len(orth["orthogonal_pairs"]) == 0
    assert len(orth["unassessed_pairs"]) == 2


@pytest.mark.offline
def test_biobank_extract_rbps_from_annotation_reads_features_is_rbp(tmp_path: Path) -> None:
    """配型谱 _extract_rbps_from_annotation 须优先吸收 features.json 中的精修 is_rbp 蛋白。"""
    from src.backend.services.biobank.genomic_features import _extract_rbps_from_annotation

    features_json = tmp_path / "features.json"
    seq_tail = "ACDEFGHIKLMNPQRSTVWY" * 20  # 400 aa
    features_json.write_text(
        json.dumps([
            {
                "locus_tag": "PH_0053",
                "feature_type": "CDS",
                "product": "tail protein",
                "is_rbp": True,
                "rbp_info": {"confidence_tier": "candidate", "asset_id": "PHARP:0099", "plddt_mean": 78.5},
                "translation": seq_tail,
            },
            {
                "locus_tag": "PH_0051",
                "feature_type": "CDS",
                "product": "endolysin",
                "is_rbp": False,
                "translation": "M" * 235,
            },
        ]),
        encoding="utf-8",
    )

    anno_row = {"files_json": json.dumps({"features_json": str(features_json)})}
    seq_lookup = {
        "PH_0053": ("tail protein", seq_tail),
        "PH_0051": ("endolysin", "M" * 235),
    }

    rbps = _extract_rbps_from_annotation(anno_row, seq_lookup)
    assert len(rbps) == 1
    assert rbps[0]["locus_tag"] == "PH_0053"
    assert rbps[0]["source"] == "annotation_pharbp"
    assert rbps[0]["role_weight"] >= 0.85
