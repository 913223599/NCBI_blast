# -*- coding: utf-8 -*-
"""
PhageScope 2.1 闲置数据全面盘活单元测试：
1. 注释阶段近缘参考噬菌体 + ICTV MSL41 分类 + 参考宿主 + vOTU 聚合；
2. 系统发育树离线 ICTV 分类补全与 vOTU 物种代表株前置去重；
3. BLAST 常规检索结果噬菌体 ICTV / 宿主 / vOTU 富化。
"""
from __future__ import annotations

import gzip
from pathlib import Path
from unittest.mock import patch

import pytest


def _build_rich_v21_db(base: Path) -> None:
    """构建带完整 proteins / phages (50列 ICTV) / votu 的测试用 PhageScope 2.1 SQLite。"""
    from src.core.bio_services.phagescope_index import build_phagescope_sqlite_index

    base.mkdir(parents=True, exist_ok=True)
    (base / "phagescope_proteins.psq").write_bytes(b"FAKE")

    prot_dir = base / "metadata" / "annotated_protein"
    phage_dir = base / "metadata" / "phage"
    votu_dir = base / "metadata" / "votu"
    for d in (prot_dir, phage_dir, votu_dir):
        d.mkdir(parents=True, exist_ok=True)

    (prot_dir / "refseq_phage_annotated_protein_meta_data.tsv").write_text(
        "Phage_ID\tProtein_source\tFunction_prediction_source\tStart\tStop\tStrand\tProtein_ID\tProduct\tProtein_classification\tPhage_source\n"
        "NC_049953.1\tRefSeq\tPHROG\t1\t300\t+\tYP_1001.1\tmajor capsid protein\thead\tRefSeq\n"
        "NC_049953.1\tRefSeq\tPHROG\t301\t600\t+\tYP_1002.1\ttail fiber protein\ttail\tRefSeq\n"
        "NC_049953.1\tRefSeq\tPHROG\t601\t900\t+\tYP_1003.1\tterminase large subunit\tpackaging\tRefSeq\n"
        "NC_001416.1\tRefSeq\tPHROG\t1\t300\t+\tNP_2001.1\tmajor capsid protein\thead\tRefSeq\n",
        encoding="utf-8",
    )

    (phage_dir / "refseq_phage_meta_data.tsv").write_text(
        "Phage_ID\tLength\tGC_content\tTaxonomy\tCompleteness\tHost\tLifestyle\tCluster\tSubcluster\t"
        "Phage_source\tPhageScope_ID\tIs_mapped\ttaxnode_id\tictv_id\ttaxonomy_rank\ttaxonomy_status\t"
        "taxonomy_method\ttaxonomy_release\tannotation_release\ttaxonomy_conflict\t"
        "realm\tkingdom\tphylum\tclass\torder\tfamily\tsubfamily\tgenus\tspecies\n"
        "NC_049953.1\t60500\t61.4\tAeromonas phage BUCT551\tComplete\tAeromonas hydrophila\tvirulent\tC1\tS1\t"
        "RefSeq\t10\t0\t12345\tICTV20250001\tspecies\tassigned\tvmr\tMSL41\t2.1\t0\t"
        "Duplodnaviria\tHeunggongvirae\tUroviricota\tCaudoviricetes\tCrassvirales\tStraboviridae\tTevenvirinae\tBuctvirus\tBuctvirus BUCT551\n"
        "NC_049954.1\t59800\t61.2\tAeromonas phage BUCT552\tHigh-quality\tAeromonas hydrophila\tvirulent\tC1\tS1\t"
        "RefSeq\t11\t0\t12346\tICTV20250002\tspecies\tassigned\tvmr\tMSL41\t2.1\t0\t"
        "Duplodnaviria\tHeunggongvirae\tUroviricota\tCaudoviricetes\tCrassvirales\tStraboviridae\tTevenvirinae\tBuctvirus\tBuctvirus BUCT551\n"
        "NC_001416.1\t48502\t49.8\tLambdavirus lambda\tComplete\tEscherichia coli\ttemperate\tC2\tS2\t"
        "RefSeq\t12\t0\t12347\tICTV20040001\tspecies\tassigned\tvmr\tMSL41\t2.1\t0\t"
        "Duplodnaviria\tHeunggongvirae\tUroviricota\tCaudoviricetes\t\t\t\tLambdavirus\tLambdavirus lambda\n",
        encoding="utf-8",
    )

    with gzip.open(votu_dir / "phagescope_votu_members.tsv.gz", "wt", encoding="utf-8") as gz:
        gz.write(
            "votu_id\taccession\tphage_id\tdataset\tlength\tcheckv_quality\tvotu_size\tis_representative\tsubcluster\tcluster\n"
            "vOTU_0001234\tNC_049953.1\t10\tRefSeq\t60500\tComplete\t18\tyes\tS1\tC1\n"
            "vOTU_0001234\tNC_049954.1\t11\tRefSeq\t59800\tHigh-quality\t18\tno\tS1\tC1\n"
            "vOTU_0009999\tNC_001416.1\t12\tRefSeq\t48502\tComplete\t5\tyes\tS2\tC2\n"
        )

    build_phagescope_sqlite_index(base)


@pytest.mark.offline
def test_infer_closest_phages_and_versionless_accession_lookup(tmp_path: Path) -> None:
    """infer_closest_phages 须按共享 CDS 与均值一致性聚合 Top 近缘参考株并联合 ICTV + vOTU。"""
    from src.core.bio_services.phagescope_index import PhageScopeIndex

    _build_rich_v21_db(tmp_path)
    idx = PhageScopeIndex(tmp_path)

    # 1. 验证无版本号 accession 兼容查询 (NC_049953 -> NC_049953.1)
    phages = idx.lookup_phages({"NC_049953"})
    assert "NC_049953" in phages
    assert phages["NC_049953"]["genus"] == "Buctvirus"
    assert phages["NC_049953"]["host"] == "Aeromonas hydrophila"

    votu = idx.lookup_votu({"NC_049953"})
    assert "NC_049953" in votu
    assert votu["NC_049953"]["votu_id"] == "vOTU_0001234"
    assert votu["NC_049953"]["votu_size"] == 18

    # 2. 验证从 BLASTP 命中聚合最接近参考噬菌体（同一 CDS 的多个 alt_hits 不重复计数）
    hits_map = {
        "CDS_1": {
            "target_id": "YP_1001.1",
            "identity": 95.0,
            "alt_hits": [
                {"target_id": "YP_1001.1", "identity": 95.0},
                {"target_id": "NP_2001.1", "identity": 60.0},
            ],
        },
        "CDS_2": {"target_id": "YP_1002.1", "identity": 91.0},
        "CDS_3": {"target_id": "YP_1003.1", "identity": 93.0},
    }
    closest = idx.infer_closest_phages(hits_map, total_cds=4, top_k=2)
    assert len(closest) == 2
    top1 = closest[0]
    assert top1["phage_id"] == "NC_049953.1"
    assert top1["shared_cds"] == 3
    assert top1["shared_pct"] == pytest.approx(75.0)
    assert top1["ref_annotated_cds"] == 3
    assert top1["ref_shared_pct"] == pytest.approx(100.0)
    assert top1["match_tier"] == "close"
    assert top1["mean_identity"] == pytest.approx(93.0)
    assert top1["family"] == "Straboviridae"
    assert top1["genus"] == "Buctvirus"
    assert top1["species"] == "Buctvirus BUCT551"
    assert top1["host"] == "Aeromonas hydrophila"
    assert top1["votu_id"] == "vOTU_0001234"
    assert top1["votu_size"] == 18
    assert top1["is_representative"] is True

    # 3. 验证方案 A 弱同源自动分档（均值一致性 < 60% -> distant）
    weak_hits = {
        "CDS_1": {"target_id": "YP_1001.1", "identity": 46.5},
    }
    weak_closest = idx.infer_closest_phages(weak_hits, total_cds=10, top_k=1)
    assert len(weak_closest) == 1
    assert weak_closest[0]["match_tier"] == "distant"
    assert weak_closest[0]["ref_annotated_cds"] == 3
    assert weak_closest[0]["ref_shared_pct"] == pytest.approx(33.3)


@pytest.mark.offline
def test_phylo_ictv_enrichment_and_votu_pre_dereplication(tmp_path: Path) -> None:
    """系统发育模块须支持用 PhageScope 2.1 补全候选参考株 ICTV 分类并用 vOTU 预去重。"""
    from src.core.bio_services.phagescope_index import PhageScopeIndex
    from src.phylo.engines.reference.dereplicator import PhageDereplicator
    from src.phylo.models.schemas import ReferenceCandidate
    from src.phylo.pipeline.phage_workflow import PhageTaxonomyWorkflow

    _build_rich_v21_db(tmp_path)
    idx = PhageScopeIndex(tmp_path)

    # 1. 测试离线 ICTV 分类补全（候选原本缺 genus/family/host）
    cands = [
        ReferenceCandidate(accession="QUERY_1", name="QUERY_1", role="query"),
        ReferenceCandidate(accession="NC_049953.1", name="NC_049953.1", role="neighbor"),
        ReferenceCandidate(accession="NC_049954.1", name="NC_049954.1", role="neighbor"),
        ReferenceCandidate(accession="NC_001416", name="NC_001416", role="outgroup"),
    ]
    with patch("src.phylo.pipeline.phage_workflow._get_phagescope_index", return_value=idx):
        filled = PhageTaxonomyWorkflow._enrich_candidates_from_phagescope(cands)

    assert filled >= 3
    assert cands[1].genus == "Buctvirus"
    assert cands[1].family == "Straboviridae"
    assert cands[1].host == "Aeromonas hydrophila"
    assert cands[1].is_ictv_classified is True
    assert cands[3].genus == "Lambdavirus"

    # 2. 测试 vOTU 物种代表株前置去重：NC_049953.1 (rep=yes) 与 NC_049954.1 (rep=no) 同属 vOTU_0001234
    # 且均为非保护株（为了测去重，把二者设为同属未标 ICTV 的 neighbor，再加 2 株独立 neighbor 保证 >=3 非保护株）
    fasta_dir = tmp_path / "genomes"
    fasta_dir.mkdir(parents=True, exist_ok=True)
    genome_paths = {}
    derep_cands = [
        ReferenceCandidate(accession="QUERY_1", name="QUERY_1", role="query"),
        ReferenceCandidate(accession="NC_049953.1", name="NC_049953.1", role="neighbor", genome_length=60500),
        ReferenceCandidate(accession="NC_049954.1", name="NC_049954.1", role="neighbor", genome_length=59800),
        ReferenceCandidate(accession="UNLISTED_A", name="UNLISTED_A", role="neighbor", genome_length=55000),
        ReferenceCandidate(accession="NC_001416.1", name="NC_001416.1", role="outgroup", genome_length=48502),
    ]
    for c in derep_cands:
        fp = fasta_dir / f"{c.accession}.fasta"
        fp.write_text(f">{c.accession}\n" + ("ATGC" * 50) + "\n", encoding="utf-8")
        genome_paths[c.accession] = fp

    derep = PhageDereplicator()
    with patch("src.phylo.engines.reference.dereplicator._get_phagescope_index", return_value=idx):
        kept, removed_cnt = derep._pre_dereplicate_by_votu(
            genome_paths=genome_paths,
            protected={"QUERY_1", "NC_001416.1"},
            cand_map={c.accession: c for c in derep_cands},
        )

    assert removed_cnt == 1
    assert "NC_049953.1" in kept      # vOTU 代表株保留
    assert "NC_049954.1" not in kept  # 同 vOTU 非代表冗余株移除
    assert "QUERY_1" in kept
    assert "NC_001416.1" in kept
    assert "UNLISTED_A" in kept       # 不在 vOTU 表内的完整保留


@pytest.mark.offline
def test_blast_hit_enrichment_with_phagescope(tmp_path: Path) -> None:
    """BLAST 命中噬菌体 accession 时须自动补齐 ICTV 分类、宿主与 vOTU，非噬菌体命中保持原样。"""
    from src.core.bio_services.phagescope_index import PhageScopeIndex

    _build_rich_v21_db(tmp_path)
    idx = PhageScopeIndex(tmp_path)

    phage_hit = {"accession": "NC_049953.1", "identity": 98.5, "species": "Aeromonas phage"}
    enriched_phage = idx.enrich_blast_hit(phage_hit)
    assert enriched_phage["phagescope_ictv"]["genus"] == "Buctvirus"
    assert enriched_phage["phagescope_host"] == "Aeromonas hydrophila"
    assert enriched_phage["phagescope_votu"]["votu_id"] == "vOTU_0001234"

    # 真实 select_consensus_hit() 输出的登录号键名为 acc
    consensus_hit = {"acc": "NC_049953.1", "similarity": "98.5%", "species": "Aeromonas phage"}
    enriched_consensus = idx.enrich_blast_hit(consensus_hit)
    assert enriched_consensus["phagescope_ictv"]["genus"] == "Buctvirus"
    assert enriched_consensus["phagescope_host"] == "Aeromonas hydrophila"
    assert enriched_consensus["phagescope_votu"]["votu_id"] == "vOTU_0001234"

    bacteria_hit = {"accession": "NR_024570.1", "identity": 99.1, "species": "Escherichia coli"}
    enriched_bac = idx.enrich_blast_hit(bacteria_hit)
    assert "phagescope_ictv" not in enriched_bac
    assert "phagescope_votu" not in enriched_bac


@pytest.mark.offline
def test_phagescope_index_helpers_resolve_via_tool_config(tmp_path: Path) -> None:
    """确认三个业务模块的 _get_phagescope_index 真实走通 ToolConfig + has_sqlite，不会被静默跳过。"""
    from src.backend.routes.blast import _get_optional_phagescope_index
    from src.phylo.engines.reference.dereplicator import _get_phagescope_index as derep_get_idx
    from src.phylo.pipeline.phage_workflow import _get_phagescope_index as wf_get_idx
    from src.workbench.models.tool_config import ToolConfig

    _build_rich_v21_db(tmp_path)
    with patch.object(ToolConfig, "get_db_dir", return_value=tmp_path):
        idx_wf = wf_get_idx()
        idx_derep = derep_get_idx()
        idx_blast = _get_optional_phagescope_index()
        assert idx_wf is not None and idx_wf.has_sqlite() is True
        assert idx_derep is not None and idx_derep.has_sqlite() is True
        assert idx_blast is not None and idx_blast.has_sqlite() is True

    empty_dir = tmp_path / "empty_no_db"
    empty_dir.mkdir()
    with patch.object(ToolConfig, "get_db_dir", return_value=empty_dir):
        assert wf_get_idx() is None
        assert derep_get_idx() is None
        assert _get_optional_phagescope_index() is None
