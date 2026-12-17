# -*- coding: utf-8 -*-
"""跨模块样本-生信分析任务关联与特征自动刷新离线单元测试。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from src.backend.services.biobank.genomic_bridge import BiobankGenomicBridge
from src.backend.services.biobank.genomic_features import GenomicFeatureService
from src.backend.strain_db import StrainDBManager


def _seed_multi_module_dbs(tmp_path: Path) -> dict[str, Path]:
    strain_db = tmp_path / "strain.db"
    anno_db = tmp_path / "annotation.db"
    ps_db = tmp_path / "phage_structure.db"
    pd_db = tmp_path / "phage_discovery.db"
    asm_db = tmp_path / "assembly.db"
    seq_db = tmp_path / "sequences.db"

    mgr = StrainDBManager(str(strain_db))
    mgr.save_record(
        {
            "id": "rec_p1",
            "name": "SMPS0007",
            "sampleCode": "SMPS0007",
            "strain": "JP3",
            "species": "沙门氏菌噬菌体",
            "sampleType": "Phage",
            "metadata": {"originalCode": "JP3"},
        }
    )
    mgr.save_record(
        {
            "id": "rec_h1",
            "name": "SMBS0001",
            "sampleCode": "SMBS0001",
            "strain": "0704-3",
            "species": "肠道沙门氏菌",
            "sampleType": "Bacteria",
            "metadata": {"originalCode": "0704-3"},
        }
    )

    # 准备一份真实注释产物供自动特征抽取
    anno_dir = tmp_path / "results" / "annotations" / "anno_jp3"
    anno_dir.mkdir(parents=True, exist_ok=True)
    tsv_path = anno_dir / "ANNO.tsv"
    faa_path = anno_dir / "ANNO.faa"
    tsv_path.write_text(
        "locus_tag\tftype\tlength_bp\tgene\tEC_number\tCOG\tproduct\n"
        "JP3_001\tCDS\t900\t\t\t\tlong tail fiber protein\n"
        "JP3_002\tCDS\t420\t\t\t\thypothetical protein\n",
        encoding="utf-8",
    )
    faa_path.write_text(
        ">JP3_001 long tail fiber protein\n"
        + ("MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQFEVVHSLAKWKRQQIAAALEHHHHHH" * 2)
        + "\n>JP3_002 hypothetical protein\nMKTAYIAKQRQISFVKSHFS\n",
        encoding="utf-8",
    )

    with sqlite3.connect(anno_db) as conn:
        conn.execute(
            """
            CREATE TABLE annotation_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                sample_type TEXT,
                engine TEXT,
                status TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                safety_audit_json TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO annotation_tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "anno_jp3",
                "JP3_asm_ngcs_scaffold_1_Anno",
                "PHAGE",
                "pharokka",
                "completed",
                "2026-12-17T10:00:00",
                json.dumps({"cds_count": 75, "lifestyle": "Lytic"}),
                json.dumps({"tsv": str(tsv_path), "faa": str(faa_path)}),
                json.dumps({"anti_defense_systems": [{"name": "Ocr_T7", "type": "Anti_RM"}]}),
            ),
        )
        conn.execute(
            """
            INSERT INTO annotation_tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "anno_other",
                "Unrelated_Phage_X99_Anno",
                "PHAGE",
                "pharokka",
                "completed",
                "2026-12-17T11:00:00",
                json.dumps({"cds_count": 50}),
                json.dumps({}),
                json.dumps({}),
            ),
        )
        conn.commit()

    with sqlite3.connect(ps_db) as conn:
        conn.execute(
            """
            CREATE TABLE phage_structure_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                source_mode TEXT,
                status TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                result_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO phage_structure_tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "ps_jp3",
                "JP3_Structure",
                "annotation",
                "completed",
                "2026-12-17T10:30:00",
                json.dumps({"morphotype_code": "Siphovirus"}),
                json.dumps({}),
                "",
            ),
        )
        conn.commit()

    with sqlite3.connect(pd_db) as conn:
        conn.execute(
            """
            CREATE TABLE phage_scan_tasks (
                task_id TEXT PRIMARY KEY,
                task_name TEXT,
                status TEXT,
                updated_at TEXT,
                summary_json TEXT,
                files_json TEXT,
                result_path TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO phage_scan_tasks VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pd_h1",
                "0704-3_Prophage_Scan",
                "completed",
                "2026-12-17T09:00:00",
                json.dumps({"region_count": 2}),
                json.dumps({}),
                "",
            ),
        )
        conn.commit()

    with sqlite3.connect(asm_db) as conn:
        conn.execute(
            """
            CREATE TABLE assembly_tasks (
                id TEXT PRIMARY KEY,
                name TEXT,
                sample_id TEXT,
                sample_type TEXT,
                tech TEXT,
                status TEXT,
                updated_at TEXT,
                results TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO assembly_tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "asm_jp3",
                "JP3_NGS_Assembly",
                "",
                "PHAGE",
                "NGS",
                "completed",
                "2026-12-17T08:00:00",
                json.dumps({"total_length": 46980, "contigs": 1}),
            ),
        )
        conn.commit()

    return {
        "strain_db": strain_db,
        "anno_db": anno_db,
        "ps_db": ps_db,
        "pd_db": pd_db,
        "asm_db": asm_db,
        "seq_db": seq_db,
    }


@pytest.mark.offline
def test_list_linkable_tasks_covers_four_modules_and_ranks_by_sample(tmp_path: Path) -> None:
    dbs = _seed_multi_module_dbs(tmp_path)
    bridge = BiobankGenomicBridge(
        strain_db_path=dbs["strain_db"],
        seq_db_path=dbs["seq_db"],
        annotation_db_path=dbs["anno_db"],
        phage_discovery_db_path=dbs["pd_db"],
        phage_structure_db_path=dbs["ps_db"],
        assembly_db_path=dbs["asm_db"],
    )

    all_tasks = bridge.list_linkable_tasks(limit=50)
    modules = {t["module"] for t in all_tasks}
    assert modules == {"annotation", "phage_structure", "phage_discovery", "assembly"}

    # 按样本 rec_p1 (SMPS0007 / JP3) 排序时，JP3 相关任务应排在最前并标记 recommended=True
    ranked = bridge.list_linkable_tasks(sample_id="rec_p1", limit=50)
    top_ids = [t["task_id"] for t in ranked[:3]]
    assert set(top_ids) == {"anno_jp3", "ps_jp3", "asm_jp3"}
    assert all(t["recommended"] is True for t in ranked[:3])
    unrelated = next(t for t in ranked if t["task_id"] == "anno_other")
    assert unrelated["recommended"] is False


@pytest.mark.offline
def test_upsert_and_list_links_enrich_sample_info_and_refresh_genomic_features(tmp_path: Path) -> None:
    dbs = _seed_multi_module_dbs(tmp_path)
    mgr = StrainDBManager(str(dbs["strain_db"]))

    bridge = BiobankGenomicBridge(
        strain_db_path=dbs["strain_db"],
        seq_db_path=dbs["seq_db"],
        annotation_db_path=dbs["anno_db"],
        phage_discovery_db_path=dbs["pd_db"],
        phage_structure_db_path=dbs["ps_db"],
        assembly_db_path=dbs["asm_db"],
    )

    # 1. 手动绑定（经统一桥接写入 StrainDBManager）
    res = bridge.bind_manual_link(sample_id="rec_p1", module="annotation", task_id="anno_jp3")
    assert res["linked"] is True
    assert res["sample_code"] == "SMPS0007"

    # 2. 按 (module, task_id) 反查应附带样本标准编号、原编号与物种
    links = mgr.list_analysis_links(module="annotation", task_id="anno_jp3")
    assert len(links) == 1
    assert links[0]["sample_id"] == "rec_p1"
    assert links[0]["sample_code"] == "SMPS0007"
    assert links[0]["original_code"] == "JP3"
    assert links[0]["sample_type"] == "Phage"

    # 3. 绑定后自动刷新单样本基因组特征缓存，应直接提取到 1 条尾丝与 Anti-RM 因子
    feat_svc = GenomicFeatureService(
        strain_db_path=dbs["strain_db"],
        annotation_db_path=dbs["anno_db"],
        phage_structure_db_path=dbs["ps_db"],
    )
    refreshed = feat_svc.refresh_sample_feature("rec_p1")
    assert refreshed is not None
    assert refreshed["rbp_count"] == 1
    assert "Anti-RM" in refreshed["anti_defense_families"]
    assert refreshed["lifestyle"] == "Lytic"

    # 4. list_linkable_tasks 应回显 linked_samples 详情
    tasks = bridge.list_linkable_tasks(module="annotation")
    jp3_task = next(t for t in tasks if t["task_id"] == "anno_jp3")
    assert jp3_task["linked_sample_ids"] == ["rec_p1"]
    assert jp3_task["linked_samples"][0]["sample_code"] == "SMPS0007"

    # 5. 删除关联后再刷新特征应清理失效缓存
    assert mgr.delete_analysis_link(links[0]["id"]) is True
    after_del = feat_svc.refresh_sample_feature("rec_p1")
    assert after_del is None


@pytest.mark.offline
def test_scan_candidates_covers_assembly_and_phage_discovery_too(tmp_path: Path) -> None:
    dbs = _seed_multi_module_dbs(tmp_path)
    bridge = BiobankGenomicBridge(
        strain_db_path=dbs["strain_db"],
        seq_db_path=dbs["seq_db"],
        annotation_db_path=dbs["anno_db"],
        phage_discovery_db_path=dbs["pd_db"],
        phage_structure_db_path=dbs["ps_db"],
        assembly_db_path=dbs["asm_db"],
    )

    scanned = bridge.scan_link_candidates()
    pairs = {(c["sample_id"], c["module"], c["task_id"]) for c in scanned["candidates"]}
    assert ("rec_p1", "annotation", "anno_jp3") in pairs
    assert ("rec_p1", "phage_structure", "ps_jp3") in pairs
    assert ("rec_p1", "assembly", "asm_jp3") in pairs
    assert ("rec_h1", "phage_discovery", "pd_h1") in pairs

    applied = bridge.apply_link_candidates(scanned["candidates"])
    assert applied["linked_count"] == 4
    mgr = StrainDBManager(str(dbs["strain_db"]))
    assert len(mgr.list_analysis_links(sample_id="rec_p1")) == 3
    assert len(mgr.list_analysis_links(sample_id="rec_h1")) == 1
