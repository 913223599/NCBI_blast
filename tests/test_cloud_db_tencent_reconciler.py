# -*- coding: utf-8 -*-
"""Phase 3A/3B 腾讯文档稳定身份对账、回写漂移拦截与实时裂解矩阵单元测试。"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from src.backend.services.cloud_db.tencent_reconciler import (
    aggregate_phage_host_matrix,
    normalize_sheet_row,
    reconcile_sheet_rows_with_db,
    validate_writeback_plan,
)

pytestmark = pytest.mark.offline


def test_normalize_sheet_row_aliases_and_row_number() -> None:
    """验证内置中英历史表头映射、自定义别名扩展与行号缓存保留。"""
    raw = {
        "行记录ID": " rec_001 ",
        "菌株编号": "  qdba0153 ",
        "原编号（其他来源需填）": "ORIG-88 ",
        "物种": "嗜水气单胞菌",
        "中文种名": "嗜水气单胞菌",
        "拉丁学名": "Aeromonas hydrophila",
        "冻存盒号": "QDBA-AE",
        "保存位置": "QDBA-AE-61~63",
        "菌株来源": "池塘水样",
        "宿主样本": "鲤鱼",
        "入库时间": "2026-05-01",
        "自定义实验室列": "备注测试值",
    }

    normalized = normalize_sheet_row(
        raw,
        row_number=12,
        header_aliases={"自定义实验室列": "notes"},
    )

    assert normalized["remote_record_id"] == "rec_001"
    assert normalized["sample_code"] == "QDBA0153"
    assert normalized["original_code"] == "ORIG-88"
    assert normalized["species"] == "嗜水气单胞菌"
    assert normalized["species_cn"] == "嗜水气单胞菌"
    assert normalized["species_latin"] == "Aeromonas hydrophila"
    assert normalized["box_id"] == "QDBA-AE"
    assert normalized["position"] == "QDBA-AE-61~63"
    assert normalized["source"] == "池塘水样"
    assert normalized["host"] == "鲤鱼"
    assert normalized["collection_date"] == "2026-05-01"
    assert normalized["notes"] == "备注测试值"
    assert normalized["remote_excel_row"] == 12


def test_normalize_sheet_row_phage_headers_and_existing_row_cache() -> None:
    """验证噬菌体库常见列名及原始行号缓存保留。"""
    raw = {
        "record_id": "rec_p_09",
        "噬菌体编号": " hjpv0001 ",
        "噬菌体原始编号": "Phage-X1",
        "最适宿主菌编号": "HJBV0012",
        "Excel行号": "7",
    }

    normalized = normalize_sheet_row(raw)

    assert normalized["remote_record_id"] == "rec_p_09"
    assert normalized["sample_code"] == "HJPV0001"
    assert normalized["original_code"] == "Phage-X1"
    assert normalized["host"] == "HJBV0012"
    assert normalized["remote_excel_row"] == 7


def test_reconcile_t08_insert_delete_sort_and_header_drift() -> None:
    """T08 核心场景：表头改别名+列重排、前插2行、中间删1行、全表倒序后仍100%精确对账。"""
    db_samples: List[Dict[str, Any]] = [
        {
            "id": "s1",
            "sample_code": "QDBA0001",
            "remote_record_id": "rec_101",
            "remote_excel_row": 2,
            "species": "气单胞菌",
            "original_code": "A-01",
            "box_id": "QDBA-AA",
            "position": "QDBA-AA-01",
        },
        {
            "id": "s2",
            "sample_code": "QDBA0002",
            "remote_record_id": "rec_102",
            "remote_excel_row": 3,
            "species": "气单胞菌",
            "original_code": "A-02",
            "box_id": "QDBA-AA",
            "position": "QDBA-AA-02",
        },
        {
            "id": "s3",
            "sample_code": "QDBA0003",
            "remote_record_id": "",
            "remote_excel_row": 4,
            "species": "弧菌",
            "original_code": "V-03",
            "box_id": "HJBV-AA",
            "position": "HJBV-AA-01",
        },
        {
            "id": "s4",
            "sample_code": "QDBA0004",
            "remote_record_id": "rec_104",
            "remote_excel_row": 5,
            "species": "大肠杆菌",
            "original_code": "E-04",
            "box_id": "DCBE-AA",
            "position": "DCBE-AA-01",
        },
    ]

    # 模拟人工操作：
    # 1) 改表头别名（如“保藏号”“旧编号”“新位置别名”）并打乱列顺序
    # 2) 前排插入 2 个新样本（QDBA0098, QDBA0099）
    # 3) 中间删除 QDBA0002（rec_102）
    # 4) 全部行按倒序重新排序，且修改 QDBA0004 的物种字段
    # 最终表格从第2行到第6行依次为：QDBA0004, QDBA0003(带空格小写), QDBA0001, QDBA0099, QDBA0098
    sheet_rows: List[Dict[str, Any]] = [
        {
            "新位置别名": "DCBE-AA-01",
            "冻存盒": "DCBE-AA",
            "种名": "大肠杆菌 O157",
            "旧编号": "E-04",
            "保藏号": "QDBA0004",
            "腾讯文档记录ID": "rec_104",
            "Excel行号": 2,
        },
        {
            "保藏号": "  qdba0003  ",
            "旧编号": "V-03",
            "种名": "弧菌",
            "冻存盒": "HJBV-AA",
            "新位置别名": "HJBV-AA-01",
            "腾讯文档记录ID": "rec_103_new",
            "Excel行号": 3,
        },
        {
            "腾讯文档记录ID": "rec_101",
            "保藏号": "QDBA0001",
            "旧编号": "A-01",
            "种名": "气单胞菌",
            "冻存盒": "QDBA-AA",
            "新位置别名": "QDBA-AA-01",
            "Excel行号": 4,
        },
        {
            "腾讯文档记录ID": "rec_new_99",
            "保藏号": "QDBA0099",
            "旧编号": "NEW-99",
            "种名": "沙门氏菌",
            "冻存盒": "SMBS-AA",
            "新位置别名": "SMBS-AA-01",
            "Excel行号": 5,
        },
        {
            "腾讯文档记录ID": "rec_new_98",
            "保藏号": "QDBA0098",
            "旧编号": "NEW-98",
            "种名": "沙门氏菌",
            "冻存盒": "SMBS-AA",
            "新位置别名": "SMBS-AA-02",
            "Excel行号": 6,
        },
    ]

    report = reconcile_sheet_rows_with_db(
        sheet_rows,
        db_samples,
        header_aliases={"旧编号": "original_code", "新位置别名": "position"},
    )

    assert report["summary"] == {
        "matched_count": 3,
        "drifted_count": 3,
        "field_diff_count": 1,
        "only_in_sheet_count": 2,
        "only_in_db_count": 1,
        "duplicate_count": 0,
    }

    matched_by_code = {item["sample_code"]: item for item in report["matched"]}
    assert set(matched_by_code.keys()) == {"QDBA0001", "QDBA0003", "QDBA0004"}

    assert matched_by_code["QDBA0001"]["matched_by"] == "remote_record_id"
    assert matched_by_code["QDBA0001"]["db_row_cache"] == 2
    assert matched_by_code["QDBA0001"]["sheet_row"] == 4
    assert matched_by_code["QDBA0001"]["row_drifted"] is True
    assert matched_by_code["QDBA0001"]["changed_fields"] == {}

    assert matched_by_code["QDBA0003"]["matched_by"] == "sample_code"
    assert matched_by_code["QDBA0003"]["db_row_cache"] == 4
    assert matched_by_code["QDBA0003"]["sheet_row"] == 3
    assert matched_by_code["QDBA0003"]["row_drifted"] is True

    assert matched_by_code["QDBA0004"]["matched_by"] == "remote_record_id"
    assert matched_by_code["QDBA0004"]["sheet_row"] == 2
    assert matched_by_code["QDBA0004"]["changed_fields"] == {
        "species": {"db": "大肠杆菌", "sheet": "大肠杆菌 O157"}
    }

    drifted_map = {item["sample_code"]: item for item in report["row_drifted"]}
    assert drifted_map["QDBA0001"]["old_excel_row"] == 2
    assert drifted_map["QDBA0001"]["new_excel_row"] == 4
    assert drifted_map["QDBA0004"]["old_excel_row"] == 5
    assert drifted_map["QDBA0004"]["new_excel_row"] == 2

    only_db_codes = [item["sample_code"] for item in report["only_in_db"]]
    assert only_db_codes == ["QDBA0002"]

    only_sheet_codes = [item["sample_code"] for item in report["only_in_sheet"]]
    assert only_sheet_codes == ["QDBA0099", "QDBA0098"]


def test_reconcile_priority_record_id_over_sample_code_and_duplicates() -> None:
    """验证 remote_record_id 严格优先于 sample_code，且重复锚点不进入误匹配。"""
    db_samples = [
        {
            "id": "s1",
            "sample_code": "QDBA0010",
            "remote_record_id": "rec_10",
            "remote_excel_row": 2,
            "species": "弧菌",
            "original_code": "",
            "box_id": "",
            "position": "",
        },
        {
            "id": "s2",
            "sample_code": "QDBA0011",
            "remote_record_id": "rec_11",
            "remote_excel_row": 3,
            "species": "弧菌",
            "original_code": "",
            "box_id": "",
            "position": "",
        },
        {
            "id": "s_deleted",
            "sample_code": "QDBA9999",
            "remote_record_id": "rec_del",
            "remote_excel_row": 9,
            "deleted_at": "2026-01-01 00:00:00",
        },
    ]

    # s1 改了编号但保留 rec_10；s2 在表格出现重复 sample_code
    sheet_rows = [
        {"record_id": "rec_10", "菌株编号": "QDBA0010-NEW", "行号": 2},
        {"record_id": "rec_11", "菌株编号": "QDBA0011", "行号": 3},
        {"record_id": "rec_11_dup", "菌株编号": " qdba0011 ", "行号": 4},
    ]

    report = reconcile_sheet_rows_with_db(sheet_rows, db_samples)

    assert report["summary"]["matched_count"] == 1
    assert report["matched"][0]["sample_id"] == "s1"
    assert report["matched"][0]["matched_by"] == "remote_record_id"
    assert report["summary"]["duplicate_count"] == 2
    assert report["summary"]["only_in_db_count"] == 0


def test_validate_writeback_plan_approved_reanchored_and_blocked() -> None:
    """验证 Phase 3B 回写前置校验：正常放行、行漂移重锚定、缺失与占行冲突强拦截。"""
    current_sheet = [
        {"record_id": "rec_a", "菌株编号": "QDBA0001", "行号": 2},
        {"record_id": "rec_other", "菌株编号": "QDBA8888", "行号": 3},
        {"record_id": "rec_b", "菌株编号": "QDBA0002", "行号": 5},
        {"record_id": "rec_dup", "菌株编号": "QDBA0005", "行号": 6},
        {"record_id": "rec_dup2", "菌株编号": "QDBA0005", "行号": 7},
    ]

    planned = [
        # 1. 行号未变 -> approved
        {
            "entity_id": "e1",
            "sample_code": "QDBA0001",
            "remote_record_id": "rec_a",
            "expected_excel_row": 2,
            "fields": {"species": "气单胞菌"},
        },
        # 2. 原先在行3，现第3行被别人占了，但通过 rec_b 在第5行找到 -> reanchored
        {
            "entity_id": "e2",
            "sample_code": "QDBA0002",
            "remote_record_id": "rec_b",
            "expected_excel_row": 3,
            "fields": {"position": "QDBA-AA-09"},
        },
        # 3. 目标已从表格删除，原第3行已被 QDBA8888 占用 -> drift_blocked
        {
            "entity_id": "e3",
            "sample_code": "QDBA0003",
            "remote_record_id": "rec_c",
            "expected_excel_row": 3,
            "fields": {"species": "弧菌"},
        },
        # 4. 目标已从表格消失（原行号也不存在） -> drift_blocked
        {
            "entity_id": "e4",
            "sample_code": "QDBA0004",
            "remote_record_id": "rec_d",
            "expected_excel_row": 99,
            "fields": {"species": "沙门氏菌"},
        },
        # 5. 表格内存在重复锚点 -> drift_blocked
        {
            "entity_id": "e5",
            "sample_code": "QDBA0005",
            "remote_record_id": "",
            "expected_excel_row": 6,
            "fields": {"notes": "冲突"},
        },
        # 6. remote_record_id 与 sample_code 指向了不同行 -> drift_blocked
        {
            "entity_id": "e6",
            "sample_code": "QDBA8888",
            "remote_record_id": "rec_a",
            "expected_excel_row": 2,
            "fields": {"notes": "跨行身份分裂"},
        },
    ]

    result = validate_writeback_plan(planned, current_sheet)

    assert result["safe_to_write"] is False
    assert len(result["approved_writes"]) == 1
    assert result["approved_writes"][0]["entity_id"] == "e1"
    assert result["approved_writes"][0]["target_excel_row"] == 2

    assert len(result["reanchored_writes"]) == 1
    assert result["reanchored_writes"][0]["entity_id"] == "e2"
    assert result["reanchored_writes"][0]["expected_excel_row"] == 3
    assert result["reanchored_writes"][0]["actual_excel_row"] == 5
    assert result["reanchored_writes"][0]["status"] == "reanchored"

    blocked_ids = {item["entity_id"]: item for item in result["blocked_writes"]}
    assert set(blocked_ids.keys()) == {"e3", "e4", "e5", "e6"}
    for item in blocked_ids.values():
        assert item["status"] == "drift_blocked"
        assert item["reason"]


def test_validate_writeback_plan_safe_when_only_reanchored() -> None:
    """验证仅存在可重定位行且无拦截项时 safe_to_write 为 True 且标记需确认。"""
    current_sheet = [
        {"record_id": "rec_1", "菌株编号": "QDBA0001", "行号": 4},
    ]
    planned = [
        {
            "entity_id": "e1",
            "sample_code": "QDBA0001",
            "remote_record_id": "rec_1",
            "expected_excel_row": 2,
            "fields": {"notes": "已更新"},
        }
    ]

    result = validate_writeback_plan(planned, current_sheet)

    assert result["safe_to_write"] is True
    assert result["summary"]["reanchored_count"] == 1
    assert result["summary"]["blocked_count"] == 0
    assert result["summary"]["requires_reanchor_confirmation"] is True


def test_validate_writeback_plan_blocks_missing_identity_and_row_claim_conflict() -> None:
    """验证缺少稳定身份标识以及多条回写计划争抢同一目标行号时的强拦截。"""
    current_sheet = [
        {"record_id": "rec_1", "菌株编号": "QDBA0001", "行号": 3},
    ]
    planned = [
        {
            "entity_id": "e_no_id",
            "sample_code": "",
            "remote_record_id": "",
            "expected_excel_row": 3,
            "fields": {"notes": "盲写尝试"},
        },
        {
            "entity_id": "e_claim_1",
            "sample_code": "QDBA0001",
            "remote_record_id": "rec_1",
            "expected_excel_row": 3,
            "fields": {"notes": "写入1"},
        },
        {
            "entity_id": "e_claim_2",
            "sample_code": "QDBA0001",
            "remote_record_id": "",
            "expected_excel_row": 2,
            "fields": {"notes": "写入2"},
        },
    ]

    result = validate_writeback_plan(planned, current_sheet)

    assert result["safe_to_write"] is False
    assert result["approved_writes"] == []
    assert result["reanchored_writes"] == []
    blocked_ids = {item["entity_id"] for item in result["blocked_writes"]}
    assert blocked_ids == {"e_no_id", "e_claim_1", "e_claim_2"}


def test_aggregate_phage_host_matrix_realtime_and_deleted_filter() -> None:
    """验证基于 phage_host_assays 的实时双向裂解矩阵聚合、复孔统计与软删除过滤。"""
    assays: List[Dict[str, Any]] = [
        {
            "id": "a1",
            "phage_sample_id": "vp1",
            "phage_code": "HJPV0001",
            "phage_name": "P1",
            "host_strain_id": "bs1",
            "host_strain_code": "HJBV0001",
            "host_name": "H1",
            "host_species": "副溶血弧菌",
            "lysis_score": 3,
            "spot_grade": "++",
            "assay_date": "2026-06-01",
            "deleted_at": None,
        },
        {
            "id": "a2",
            "phage_sample_id": "vp1",
            "phage_code": "HJPV0001",
            "phage_name": "P1",
            "host_strain_id": "bs1",
            "host_strain_code": "HJBV0001",
            "host_name": "H1",
            "host_species": "副溶血弧菌",
            "lysis_score": 5,
            "spot_grade": "CL",
            "assay_date": "2026-06-05",
            "deleted_at": None,
        },
        {
            "id": "a3",
            "phage_sample_id": "vp1",
            "phage_code": "HJPV0001",
            "phage_name": "P1",
            "host_strain_id": "bs2",
            "host_strain_code": "HJBV0002",
            "host_name": "H2",
            "lysis_score": None,
            "spot_grade": "±",
            "assay_date": "2026-06-02",
            "deleted_at": "",
        },
        {
            "id": "a4",
            "phage_sample_id": "vp2",
            "phage_code": "",
            "phage_name": "外部噬菌体X",
            "host_strain_id": "",
            "host_strain_code": "",
            "host_name": "野生宿主Y",
            "lysis_score": 2,
            "spot_grade": "+",
            "assay_date": "2026-06-03",
            "deleted_at": None,
        },
        # 已软删除记录必须被跳过，不得影响统计
        {
            "id": "a_deleted",
            "phage_sample_id": "vp2",
            "phage_code": "",
            "phage_name": "外部噬菌体X",
            "host_strain_id": "bs2",
            "host_strain_code": "HJBV0002",
            "host_name": "H2",
            "lysis_score": 5,
            "spot_grade": "CL",
            "deleted_at": "2026-06-10 12:00:00",
        },
    ]

    matrix = aggregate_phage_host_matrix(assays)

    phage_keys = [p["phage_key"] for p in matrix["phages"]]
    host_keys = [h["host_key"] for h in matrix["hosts"]]
    assert phage_keys == ["HJPV0001", "vp2"]
    assert host_keys == ["HJBV0001", "HJBV0002", "野生宿主Y"]

    cell_p1_h1 = matrix["cells"]["sparse"]["HJPV0001::HJBV0001"]
    assert cell_p1_h1["max_lysis_score"] == 5
    assert cell_p1_h1["avg_lysis_score"] == 4.0
    assert cell_p1_h1["replicate_count"] == 2
    assert cell_p1_h1["best_spot_grade"] == "CL"
    assert cell_p1_h1["is_positive"] is True

    cell_p1_h2 = matrix["cells"]["sparse"]["HJPV0001::HJBV0002"]
    assert cell_p1_h2["max_lysis_score"] == 1
    assert cell_p1_h2["best_spot_grade"] == "±"
    assert cell_p1_h2["is_positive"] is False

    # 二维矩阵索引检查
    assert matrix["cells"]["matrix"][0][0]["max_lysis_score"] == 5
    assert matrix["cells"]["matrix"][0][1]["max_lysis_score"] == 1
    assert matrix["cells"]["matrix"][0][2] is None
    assert matrix["cells"]["matrix"][1][2]["max_lysis_score"] == 2

    assert matrix["stats"]["total_assays"] == 4
    assert matrix["stats"]["skipped_deleted"] == 1
    assert matrix["stats"]["total_pairs"] == 3
    assert matrix["stats"]["positive_pairs"] == 2
    assert matrix["stats"]["positive_rate"] == pytest.approx(2 / 3, rel=1e-3)


def test_aggregate_phage_host_matrix_empty() -> None:
    """验证空输入时裂解矩阵返回安全空结构。"""
    matrix = aggregate_phage_host_matrix([])
    assert matrix["phages"] == []
    assert matrix["hosts"] == []
    assert matrix["cells"]["sparse"] == {}
    assert matrix["cells"]["matrix"] == []
    assert matrix["stats"]["total_pairs"] == 0
    assert matrix["stats"]["positive_pairs"] == 0
    assert matrix["stats"]["positive_rate"] == 0.0
