# -*- coding: utf-8 -*-
"""
PhageScope 2.1 SQLite 索引、旧版数据结构兼容降级与增量同步单元测试。
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _write_legacy_phagescope_dir(base: Path) -> None:
    """构造旧版 v1.0（3库、9列噬菌体表、无 SQLite/vOTU/PhaRBP）目录结构。"""
    base.mkdir(parents=True, exist_ok=True)
    (base / "phagescope_proteins.psq").write_bytes(b"FAKE_BLAST_INDEX")
    (base / "RefSeq.tar.gz").write_bytes(b"old-refseq")

    prot_dir = base / "metadata" / "annotated_protein"
    prot_dir.mkdir(parents=True, exist_ok=True)
    (prot_dir / "refseq_phage_annotated_protein_meta_data.tsv").write_text(
        "Phage_ID\tProtein_source\tFunction_prediction_source\tStart\tStop\tStrand\tProtein_ID\tProduct\tProtein_classification\tPhage_source\n"
        "NC_001330.1\tRefSeq\tPHROG\t1\t300\t+\tNP_0001.1\tTail fiber protein\ttail\tRefSeq\n"
        "NC_001330.1\tRefSeq\tPHROG\t301\t600\t+\tNP_0002.1\thypothetical protein\thypothetical\tRefSeq\n",
        encoding="utf-8",
    )

    phage_dir = base / "metadata" / "phage"
    phage_dir.mkdir(parents=True, exist_ok=True)
    (phage_dir / "refseq_phage_meta_data.tsv").write_text(
        "Phage_ID\tLength\tGC_content\tTaxonomy\tCompleteness\tHost\tLifestyle\tCluster\tSubcluster\n"
        "NC_001330.1\t6087\t45.18\tMicroviridae\tHigh-quality\tEscherichia coli\tvirulent\tcluster_1\tsubcluster_1\n",
        encoding="utf-8",
    )

    amr_dir = base / "metadata" / "amr"
    amr_dir.mkdir(parents=True, exist_ok=True)
    (amr_dir / "RefSeq_antimicrobial_resistance_gene_data.tsv").write_text(
        "Phage_ID\tProtein_id\tAligned_Protein_in_CARD\n"
        "NC_001330.1\tNP_AMR_1\tblaTEM-1\n",
        encoding="utf-8",
    )

    vf_dir = base / "metadata" / "virulent_factor"
    vf_dir.mkdir(parents=True, exist_ok=True)
    (vf_dir / "RefSeq_virulent_factor_data.tsv").write_text(
        "Phage_ID\tProtein_id\tAligned_Protein_in_VFDB\n"
        "NC_001330.1\tNP_VF_1\tstx1A\n",
        encoding="utf-8",
    )

    acr_dir = base / "metadata" / "anti_crispr"
    acr_dir.mkdir(parents=True, exist_ok=True)
    (acr_dir / "refseq_phage_anticrispr_protein_meta_data.tsv").write_text(
        "Phage_ID\tProtein_ID\tSource\n"
        "NC_001330.1\tNP_ACR_1\tAcrIIA4\n",
        encoding="utf-8",
    )


def _write_v21_phagescope_dir(base: Path) -> str:
    """构造完整的 PhageScope 2.1（6库、50列 ICTV MSL41、vOTU、PhaRBP）目录，返回样本 RBP 序列。"""
    base.mkdir(parents=True, exist_ok=True)
    (base / "phagescope_proteins.psq").write_bytes(b"FAKE_BLAST_INDEX")

    datasets = ("RefSeq", "Genbank", "PhagesDB", "EMBL", "DDBJ", "TemPhD")
    prot_dir = base / "metadata" / "annotated_protein"
    phage_dir = base / "metadata" / "phage"
    amr_dir = base / "metadata" / "amr"
    vf_dir = base / "metadata" / "virulent_factor"
    acr_dir = base / "metadata" / "anti_crispr"
    votu_dir = base / "metadata" / "votu"
    rbp_dir = base / "metadata" / "rbp"
    for d in (prot_dir, phage_dir, amr_dir, vf_dir, acr_dir, votu_dir, rbp_dir):
        d.mkdir(parents=True, exist_ok=True)

    for ds in datasets:
        (base / f"{ds}.tar.gz").write_bytes(b"tar-placeholder")
        low = ds.lower()
        (prot_dir / f"{low}_phage_annotated_protein_meta_data.tsv").write_text(
            "Phage_ID\tProtein_source\tFunction_prediction_source\tStart\tStop\tStrand\tProtein_ID\tProduct\tProtein_classification\tPhage_source\n"
            f"PH_{ds}_1\t{ds}\tPHROG\t1\t300\t+\tPROT_{ds}_1\t{ds} Major capsid protein\thead and packaging\t{ds}\n"
            f"PH_{ds}_1\t{ds}\tPHROG\t301\t600\t+\tPROT_{ds}_2\thypothetical protein\thypothetical\t{ds}\n",
            encoding="utf-8",
        )
        (phage_dir / f"{low}_phage_meta_data.tsv").write_text(
            "Phage_ID\tLength\tGC_content\tTaxonomy\tCompleteness\tHost\tLifestyle\tCluster\tSubcluster\t"
            "Phage_source\tPhageScope_ID\tIs_mapped\ttaxnode_id\tictv_id\ttaxonomy_rank\ttaxonomy_status\t"
            "taxonomy_method\ttaxonomy_release\tannotation_release\ttaxonomy_conflict\t"
            "realm\tkingdom\tphylum\tclass\torder\tfamily\tsubfamily\tgenus\tspecies\n"
            f"PH_{ds}_1\t42000\t52.1\tAlphatrevirus alpha3\tComplete\tAeromonas hydrophila\tvirulent\tC1\tS1\t"
            f"{ds}\t101\t0\t202503858\tICTV20041424\tspecies\tassigned\tvmr_full_genome\tMSL41\t2.1\t0\t"
            "Duplodnaviria\tHeunggongvirae\tUroviricota\tCaudoviricetes\tCrassvirales\tAutographiviridae\tStudiervirinae\tTeseptimavirus\tTeseptimavirus T7\n",
            encoding="utf-8",
        )
        (acr_dir / f"{low}_phage_anticrispr_protein_meta_data.tsv").write_text(
            "Phage_ID\tProtein_ID\tSource\n"
            f"PH_{ds}_1\tACR_{ds}_1\tAcrIF1\n",
            encoding="utf-8",
        )

    (amr_dir / "RefSeq_antimicrobial_resistance_gene_data.tsv").write_text(
        "Phage_ID\tProtein_id\tAligned_Protein_in_CARD\n"
        "PH_RefSeq_1\tAMR_RS_1\ttetA\n",
        encoding="utf-8",
    )
    (vf_dir / "TemPhD_virulent_factor_data.tsv").write_text(
        "Phage_ID\tProtein_id\tAligned_Protein_in_VFDB\n"
        "PH_TemPhD_1\tVF_TP_1\tctxA\n",
        encoding="utf-8",
    )

    votu_gz = votu_dir / "phagescope_votu_members.tsv.gz"
    with gzip.open(votu_gz, "wt", encoding="utf-8") as gz:
        gz.write(
            "votu_id\taccession\tphage_id\tdataset\tlength\tcheckv_quality\tvotu_size\tis_representative\tsubcluster\tcluster\n"
            "vOTU_0000001\tPH_RefSeq_1\t101\tRefSeq\t42000\tComplete\t12\tyes\tS1\tC1\n"
            "vOTU_0000001\tPH_TemPhD_1\t202\tTemPhD\t41500\tHigh-quality\t12\tno\tS1\tC1\n"
        )
    (votu_dir / "phagescope_votu_summary.json").write_text(
        json.dumps({"n_genomes": 1350636, "n_votus": 607395}),
        encoding="utf-8",
    )

    sample_rbp_seq = "MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQFEVVHSLAKWKRQQIAAALEHHHHHH"
    seq_md5 = hashlib.md5(sample_rbp_seq.encode("utf-8")).hexdigest()
    (rbp_dir / "phagescope_pharp_structures_MANIFEST.tsv").write_text(
        "file_name\tasset_id\tsource\tsource_accession\tmethod\tfile_format\tseq_md5\tseq_len\tplddt_mean\tresolution_a\tchain_id\tmapped_protein_count\tprimary_protein_count\tin_phagescope\n"
        f"abc.pdb\tPHARP:0001\tPhaRP\tACC001\tColabFold\tpdb\t{seq_md5}\t{len(sample_rbp_seq)}\t92.45\t\tA\t3\t1\tyes\n",
        encoding="utf-8",
    )
    return sample_rbp_seq


@pytest.mark.offline
def test_legacy_v1_directory_fallback_and_upgrade_detection(tmp_path: Path) -> None:
    """旧版 v1.0 无 SQLite 目录须完全兼容运行不崩溃，同时清晰提示待升级项。"""
    from src.core.bio_services.phagescope_index import PhageScopeIndex, inspect_phagescope_status

    _write_legacy_phagescope_dir(tmp_path)

    status = inspect_phagescope_status(tmp_path)
    assert status["installed"] is True
    assert status["needs_upgrade"] is True
    assert status["sqlite_ready"] is False
    assert status["has_ictv_taxonomy"] is False
    assert status["has_votu"] is False
    assert status["has_rbp"] is False
    assert status["missing_components"]
    assert "升级" in status["upgrade_hint"] or "补全" in status["upgrade_hint"]

    idx = PhageScopeIndex(tmp_path)
    prots = idx.lookup_proteins({"NP_0001.1", "NP_0002.1"})
    assert idx.last_backend == "tsv_fallback"
    assert "NP_0001.1" in prots
    assert prots["NP_0001.1"]["product"] == "Tail fiber protein"
    assert "NP_0002.1" not in prots  # hypothetical 自动跳过

    safety = idx.lookup_safety_for_ids({"NP_AMR_1", "NP_VF_1", "NP_ACR_1"})
    assert safety["amr"]["NP_AMR_1"] == "blaTEM-1"
    assert safety["vf"]["NP_VF_1"] == "stx1A"
    assert safety["acr"]["NP_ACR_1"] == "AcrIIA4"

    phages = idx.lookup_phages({"NC_001330.1"})
    assert phages["NC_001330.1"]["host"] == "Escherichia coli"
    assert phages["NC_001330.1"]["taxonomy"] == "Microviridae"
    assert phages["NC_001330.1"]["species"] == ""

    # 缺失的新表安全返回空，不抛异常
    assert idx.lookup_votu({"NC_001330.1"}) == {}
    assert idx.lookup_rbp_by_sequence("MKTAYIAK") == []


@pytest.mark.offline
def test_v21_sqlite_build_and_queries(tmp_path: Path) -> None:
    """完整 PhageScope 2.1 构建 SQLite 后须全绿就绪，并支持全表毫秒级查询与大批量分片。"""
    from src.core.bio_services.phagescope_index import (
        PHAGESCOPE_SQLITE_NAME,
        PhageScopeIndex,
        build_phagescope_sqlite_index,
        inspect_phagescope_status,
    )

    sample_rbp_seq = _write_v21_phagescope_dir(tmp_path)
    summary = build_phagescope_sqlite_index(tmp_path)

    assert (tmp_path / PHAGESCOPE_SQLITE_NAME).exists()
    assert not (tmp_path / f"{PHAGESCOPE_SQLITE_NAME}.tmp").exists()
    assert summary["annotated_protein_rows"] == 6
    assert summary["phage_rows"] == 6
    assert summary["votu_rows"] == 2
    assert summary["rbp_rows"] == 1
    assert summary["has_ictv_taxonomy"] is True

    status = inspect_phagescope_status(tmp_path)
    assert status["installed"] is True
    assert status["needs_upgrade"] is False
    assert status["sqlite_ready"] is True
    assert status["has_ictv_taxonomy"] is True
    assert status["has_votu"] is True
    assert status["has_rbp"] is True
    assert status["missing_components"] == []

    idx = PhageScopeIndex(tmp_path)
    # 测试 > 999 个 ID 批量查询自动分片不报错
    big_ids = {f"FAKE_{i}" for i in range(1200)} | {"PROT_TemPhD_1", "PROT_EMBL_1", "PROT_DDBJ_1"}
    prots = idx.lookup_proteins(big_ids)
    assert idx.last_backend == "sqlite"
    assert prots["PROT_TemPhD_1"]["product"] == "TemPhD Major capsid protein"
    assert prots["PROT_EMBL_1"]["category"] == "head and packaging"
    assert "PROT_DDBJ_1" in prots

    safety = idx.lookup_safety_for_ids({"AMR_RS_1", "VF_TP_1", "ACR_TemPhD_1"})
    assert safety["amr"]["AMR_RS_1"] == "tetA"
    assert safety["vf"]["VF_TP_1"] == "ctxA"
    assert safety["acr"]["ACR_TemPhD_1"] == "AcrIF1"

    phages = idx.lookup_phages({"PH_RefSeq_1"})
    assert phages["PH_RefSeq_1"]["ictv_id"] == "ICTV20041424"
    assert phages["PH_RefSeq_1"]["genus"] == "Teseptimavirus"
    assert phages["PH_RefSeq_1"]["species"] == "Teseptimavirus T7"

    votu = idx.lookup_votu({"PH_TemPhD_1"})
    assert votu["PH_TemPhD_1"]["votu_id"] == "vOTU_0000001"
    assert votu["PH_TemPhD_1"]["is_representative"] is False
    assert votu["PH_TemPhD_1"]["votu_size"] == 12

    rbp_hits = idx.lookup_rbp_by_sequence(sample_rbp_seq)
    assert len(rbp_hits) == 1
    assert rbp_hits[0]["asset_id"] == "PHARP:0001"
    assert rbp_hits[0]["plddt_mean"] == pytest.approx(92.45, rel=1e-3)


@pytest.mark.offline
def test_fetch_phagescope_tar_stream_dedup_and_traversal_guard(tmp_path: Path) -> None:
    """流式合并 tar.gz 蛋白 FASTA 须自动去重，并拦截路径穿越恶意归档。"""
    import database.fetch_phagescope as fp

    good_tar = tmp_path / "EMBL.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        for name, body in (
            ("EMBL/P1/A1.fasta", b">A1\nMKTAY\n"),
            ("EMBL/P1/A1_dup.fasta", b">A1\nMKTAY\n"),
            ("EMBL/P1/A2.fasta", b">A2\nGGLVA\n"),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(body)
            tf.addfile(info, io.BytesIO(body))

    out_faa = tmp_path / "merged.faa"
    written, deduped = fp.stream_merge_protein_tarballs([good_tar], out_faa)
    assert written == 2
    assert deduped == 1
    content = out_faa.read_text(encoding="utf-8")
    assert ">A1\n" in content and ">A2\n" in content

    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        body = b">EVIL\nAAAA\n"
        info = tarfile.TarInfo(name="../escape.fasta")
        info.size = len(body)
        tf.addfile(info, io.BytesIO(body))

    with pytest.raises(ValueError, match="路径穿越|非法"):
        fp.stream_merge_protein_tarballs([evil_tar], tmp_path / "evil.faa")


@pytest.mark.offline
def test_fetch_phagescope_incremental_skip_and_html_guard(tmp_path: Path) -> None:
    """增量同步须在字节一致时跳过重复下载，并拦截 SPA HTML 错误回退页。"""
    import database.fetch_phagescope as fp

    updater = fp.PhageScopeUpdater(db_dir=tmp_path)
    existing = tmp_path / "RefSeq.tar.gz"
    existing.write_bytes(b"1234567890")

    head_resp = MagicMock()
    head_resp.status_code = 200
    head_resp.headers = {"Content-Length": "10", "Content-Type": "application/gzip"}

    with patch.object(updater.session, "head", return_value=head_resp):
        assert updater.should_skip_download("https://phageapi.deepomics.org/fasta/phage_sequence/proteins/RefSeq.tar.gz", existing) is True

    html_resp = MagicMock()
    html_resp.status_code = 200
    html_resp.headers = {"Content-Type": "text/html; charset=UTF-8", "Content-Length": "512"}
    html_resp.__enter__.return_value = html_resp
    html_resp.__exit__.return_value = False

    small_head = MagicMock()
    small_head.status_code = 200
    small_head.headers = {"Content-Type": "text/plain", "Content-Length": "512"}

    # 场景 1: HEAD 阶段返回 HTML 立即拦截
    with patch.object(updater.session, "head", return_value=html_resp):
        with pytest.raises(RuntimeError, match="HTML"):
            updater.download_file(
                "https://phageapi.deepomics.org/files/Download/Phage_meta_data/refseq_phage_meta_data.tsv",
                tmp_path / "out_head.tsv",
            )

    # 场景 2: HEAD 放行但 GET 返回 HTML 同样拦截
    with (
        patch.object(updater.session, "head", return_value=small_head),
        patch.object(updater.session, "get", return_value=html_resp),
    ):
        with pytest.raises(RuntimeError, match="HTML"):
            updater.download_file(
                "https://phageapi.deepomics.org/files/Download/Phage_meta_data/refseq_phage_meta_data.tsv",
                tmp_path / "out_get.tsv",
            )


@pytest.mark.offline
def test_functional_assigner_and_provider_upgrade_status(tmp_path: Path) -> None:
    """FunctionalAssigner 与 PhageScopeDatabase 均应正确兼容旧版并识别新版状态。"""
    from src.analysis.annotation.functional_assigner import FunctionalAssigner
    from src.backend.utils.bio_db.providers import PhageScopeDatabase
    from src.core.bio_services.phagescope_index import build_phagescope_sqlite_index

    _write_legacy_phagescope_dir(tmp_path)
    assigner = FunctionalAssigner(root_dir=tmp_path)
    assigner.phagescope_dir = tmp_path
    assigner.meta_protein_dir = tmp_path / "metadata" / "annotated_protein"

    # 旧版目录可正常查出结果
    meta_legacy = assigner._load_metadata_for_ids({"NP_0001.1"})
    assert meta_legacy["NP_0001.1"]["product"] == "Tail fiber protein"

    # Provider 检测到旧库待升级
    with patch("src.backend.utils.bio_db.providers.ToolConfig.get_db_dir", return_value=tmp_path):
        db = PhageScopeDatabase("phagescope", {"name": "PhageScope", "local_folder": "phagescope", "version": "v2.1"})
        st_legacy = db.get_status()
        assert st_legacy["installed"] is True
        assert st_legacy["needs_upgrade"] is True
        assert st_legacy["upgrade_hint"]

    # 升级到 2.1 并重建 SQLite 后，needs_upgrade 变为 False
    v21_dir = tmp_path / "v21"
    _write_v21_phagescope_dir(v21_dir)
    build_phagescope_sqlite_index(v21_dir)
    with patch("src.backend.utils.bio_db.providers.ToolConfig.get_db_dir", return_value=v21_dir):
        db2 = PhageScopeDatabase("phagescope", {"name": "PhageScope", "local_folder": "phagescope", "version": "v2.1"})
        st_v21 = db2.get_status()
        assert st_v21["installed"] is True
        assert st_v21["needs_upgrade"] is False
        assert st_v21["version"].startswith("v2.1")


@pytest.mark.offline
def test_rbp_offline_md5_backfill_and_homology_annotation_tagging(tmp_path: Path) -> None:
    """离线 MD5 回标 rbp_proteins 后，HomologyEngine 须零额外比对耗时为已注释与假定 CDS 打上 RBP 标记。"""
    from src.analysis.annotation.engines.homology_engine import HomologyEngine
    from src.analysis.annotation.functional_assigner import FunctionalAssigner
    from src.analysis.annotation.fuser import AnnotationFuser
    from src.analysis.annotation.types import FeatureItem
    from src.core.bio_services.phagescope_index import PhageScopeIndex, build_phagescope_sqlite_index

    sample_rbp_seq = _write_v21_phagescope_dir(tmp_path)
    faa_dir = tmp_path / "protein_fasta"
    faa_dir.mkdir(parents=True, exist_ok=True)
    (faa_dir / "phagescope_proteins.faa").write_text(
        f">PROT_RefSeq_1\n{sample_rbp_seq}\n"
        f">PROT_RefSeq_2\n{sample_rbp_seq}\n"
        ">PROT_OTHER_1\nMAAAAAAAAAAAAAAA\n",
        encoding="utf-8",
    )

    summary = build_phagescope_sqlite_index(tmp_path)
    assert summary["rbp_protein_rows"] == 2

    idx = PhageScopeIndex(tmp_path)
    rbp_map = idx.lookup_rbp_by_protein_ids({"PROT_RefSeq_1", "PROT_RefSeq_2", "PROT_OTHER_1"})
    assert set(rbp_map.keys()) == {"PROT_RefSeq_1", "PROT_RefSeq_2"}
    assert rbp_map["PROT_RefSeq_1"]["asset_id"] == "PHARP:0001"
    assert rbp_map["PROT_RefSeq_1"]["plddt_mean"] == pytest.approx(92.45, rel=1e-3)

    # 模拟 3 条新测序噬菌体 CDS（允许存在突变，仅靠 BLASTP 同源命中参考蛋白）
    features = [
        FeatureItem(
            id="CDS_1",
            locus_tag="PHAGE_0001",
            feature_type="CDS",
            start=1,
            end=300,
            strand="+",
            length_bp=300,
            product="tail fiber protein",
            source_engine="Pharokka",
        ),
        FeatureItem(
            id="CDS_2",
            locus_tag="PHAGE_0002",
            feature_type="CDS",
            start=301,
            end=600,
            strand="+",
            length_bp=300,
            product="hypothetical protein",
            source_engine="Pharokka",
        ),
        FeatureItem(
            id="CDS_3",
            locus_tag="PHAGE_0003",
            feature_type="CDS",
            start=601,
            end=900,
            strand="+",
            length_bp=300,
            product="hypothetical protein",
            source_engine="Pharokka",
        ),
    ]

    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    query_faa = work_dir / "query.faa"
    query_faa.write_text(">CDS_1\nMKTAY\n>CDS_2\nMKTAY\n>CDS_3\nMAAAA\n", encoding="utf-8")

    # 模拟 BLASTP 输出：CDS_1 命中 PROT_RefSeq_1 (78.5%)，CDS_2 命中原本是 hypothetical 的 PROT_RefSeq_2 (62.0%)，CDS_3 命中普通蛋白
    def _fake_blastp(self_assigner, qfaa, db_dir, db_name, out_tsv, threads, evalue):
        Path(out_tsv).write_text(
            "CDS_1\tPROT_RefSeq_1\t78.5\t90\t1e-35\t145.0\tPROT_RefSeq_1\n"
            "CDS_2\tPROT_RefSeq_2\t62.0\t88\t1e-22\t110.0\tPROT_RefSeq_2\n"
            "CDS_3\tPROT_OTHER_1\t95.0\t16\t1e-6\t42.0\tPROT_OTHER_1\n",
            encoding="utf-8",
        )
        return True

    assigner = FunctionalAssigner(root_dir=tmp_path)
    assigner.phagescope_dir = tmp_path
    assigner.meta_protein_dir = tmp_path / "metadata" / "annotated_protein"

    with (
        patch("src.analysis.annotation.engines.homology_engine.FunctionalAssigner", return_value=assigner),
        patch.object(FunctionalAssigner, "_run_blastp_query", autospec=True, side_effect=_fake_blastp),
        patch.object(FunctionalAssigner, "_cascade_swissprot_annotation", return_value=None),
        patch.object(FunctionalAssigner, "_cascade_cdd_annotation", return_value=None),
    ):
        homo = HomologyEngine()
        updated_cnt = homo.complement_features(features, query_faa, work_dir, threads=4)

    # CDS_2 被 PhaRBP 救活，CDS_1 保留原有 tail fiber protein 但挂上 RBP 标签
    assert updated_cnt >= 1
    assert features[0].product == "tail fiber protein"
    assert features[0].is_rbp is True
    assert features[0].rbp_info is not None
    assert features[0].rbp_info["asset_id"] == "PHARP:0001"
    assert features[0].rbp_info["identity"] == pytest.approx(78.5)
    assert "PhaRBP" in features[0].evidence_sources

    assert features[1].is_rbp is True
    assert "receptor-binding protein" in features[1].product.lower()
    assert features[1].rbp_info is not None
    assert features[1].rbp_info["target_id"] == "PROT_RefSeq_2"

    assert features[2].is_rbp is False
    assert features[2].rbp_info is None

    anno_summary = AnnotationFuser.generate_summary({"C1": 1000}, "ATGC" * 250, features)
    assert anno_summary.rbp_count == 2

