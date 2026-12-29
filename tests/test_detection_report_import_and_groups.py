# -*- coding: utf-8 -*-
"""检测报告模块：多格式表格导入、标注回灌与样本分组离线单测。"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.offline


def _make_sample_csv(rows: list[str]) -> bytes:
    header = "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),原始鉴定概率分布(拉丁文),相似度 (Identity),E值,访问号,详细标题"
    return ("\n".join([header, *rows]) + "\n").encode("utf-8-sig")


def test_import_sangon_12col_csv_and_duplicate_sample_ids() -> None:
    from src.analysis.detection_report.importer import build_project_from_table

    blob = _make_sample_csv(
        [
            "2801-1,q1,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,Aeromonas veronii(100%),99.80%,0.00E+00,NR_118947.1,desc1",
            "2801-1,q2,嗜水气单胞菌,嗜水气单胞菌(100%),Aeromonas hydrophila,Aeromonas hydrophila(100%),99.50%,0.00E+00,NR_043638.1,desc2",
            "空白,q3,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,,-, -,desc3",
        ]
    )
    project = build_project_from_table(blob, "sangon_16s.csv")
    assert project["schema"] == 1
    assert len(project["rows"]) == 3
    ids = [r["id"] for r in project["rows"]]
    assert len(set(ids)) == 3
    assert project["rows"][0]["source_sample_id"] == "2801-1"
    assert project["rows"][0]["group"] == "2801"
    assert project["rows"][2]["identity"] is None
    assert project["groups"]["空白"]["scope"] == "control"


def test_import_duplicate_sample_without_unique_query_fails() -> None:
    from src.analysis.detection_report.importer import build_project_from_table

    blob = _make_sample_csv(
        [
            "2801-1,same_q,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,Aeromonas veronii(100%),99.80%,0,NR_1,t",
            "2801-1,same_q,嗜水气单胞菌,嗜水气单胞菌(100%),Aeromonas hydrophila,Aeromonas hydrophila(100%),99.50%,0,NR_2,t",
        ]
    )
    with pytest.raises(ValueError, match="重复"):
        build_project_from_table(blob, "dup.csv")


def test_identity_scale_detection_and_mixed_rejection() -> None:
    from src.analysis.detection_report.importer import identity_scale, identity_value

    assert identity_scale(["0.995", "0.987", ""]) == "fraction"
    assert identity_scale(["99.5%", "98.7%"]) == "percent"
    assert identity_value("0.995", "fraction") == pytest.approx(99.5)
    assert identity_value("", "percent", allow_missing=True) is None
    with pytest.raises(ValueError, match="混用"):
        identity_scale(["0.95", "99.1%"])
    with pytest.raises(ValueError, match="混用"):
        identity_scale(["0.95", "99.1"])


def test_import_rejects_non_utf8_csv_with_clear_message() -> None:
    from src.analysis.detection_report.importer import build_project_from_table

    bad_bytes = b"\xd1\xf9\xb1\xbe\xb1\xe0\xba\xc5,Scientific Name,Identity\n1,Aeromonas veronii,99.5%\n"
    with pytest.raises(ValueError, match="UTF-8"):
        build_project_from_table(bad_bytes, "legacy.csv")


def test_import_xlsx_leading_zero_sheet_selection_and_formula_checks() -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from src.analysis.detection_report.importer import SheetSelectionError, build_project_from_table

    wb = openpyxl.Workbook()
    ws1 = wb.active
    assert ws1 is not None
    ws1.title = "批次A"
    ws1.append(["说明行"])
    ws1.append(["样本编号", "原始鉴定物种(拉丁文)", "相似度 (Identity)"])
    ws1.append([1, "Aeromonas veronii", 0.995])
    ws1["A3"].number_format = "0000"
    ws1["C3"].number_format = "0.0%"

    ws2 = wb.create_sheet("批次B")
    ws2.append(["样本编号", "Scientific Name", "Identity"])
    ws2.append(["S2", "Plesiomonas shigelloides", "99.2%"])

    buf = io.BytesIO()
    wb.save(buf)
    blob = buf.getvalue()

    with pytest.raises(SheetSelectionError) as exc_info:
        build_project_from_table(blob, "multi.xlsx")
    assert [s["name"] for s in exc_info.value.sheets] == ["批次A", "批次B"]

    project = build_project_from_table(blob, "multi.xlsx", sheet="批次A")
    assert project["rows"][0]["id"] == "0001"
    assert project["rows"][0]["identity"] == pytest.approx(99.5)

    # 公式无缓存结果应明确报错
    wb_f = openpyxl.Workbook()
    ws_f = wb_f.active
    assert ws_f is not None
    ws_f.append(["样本编号", "Scientific Name", "Identity"])
    ws_f.append(["S1", "Aeromonas veronii", "=99+0.5"])
    buf_f = io.BytesIO()
    wb_f.save(buf_f)
    with pytest.raises(ValueError, match="公式"):
        build_project_from_table(buf_f.getvalue(), "formula.xlsx")


def test_import_xlsx_rejects_zip_bomb() -> None:
    from src.analysis.detection_report.importer import build_project_from_table

    # 通过直接写 ZIP 文件头验证解压体积超限拦截（不实际分配 250MB 内存）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/worksheets/sheet1.xml", b"0" * 1024)
    raw = bytearray(buf.getvalue())
    # 直接通过 monkeypatch 限制阈值校验逻辑
    import src.analysis.detection_report.importer as imp

    old_limit = imp.MAX_XLSX_UNCOMPRESSED_BYTES
    try:
        imp.MAX_XLSX_UNCOMPRESSED_BYTES = 100
        with pytest.raises(ValueError, match="过大"):
            build_project_from_table(bytes(raw), "bomb.xlsx")
    finally:
        imp.MAX_XLSX_UNCOMPRESSED_BYTES = old_limit


def test_import_built_in_sample_csv() -> None:
    from src.analysis.detection_report.importer import build_project_from_table
    from src.analysis.detection_report.paths import get_resource_dir

    sample_path = get_resource_dir() / "示例原始数据.csv"
    assert sample_path.is_file()
    project = build_project_from_table(sample_path.read_bytes(), sample_path.name)
    assert len(project["rows"]) >= 10


def test_apply_annotations_and_grouping_conflict_reset() -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from src.analysis.detection_report.grouping import apply_groups, plan_groups
    from src.analysis.detection_report.importer import apply_annotations, build_project_from_table

    blob = _make_sample_csv(
        [
            "2801-1,q1,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,Aeromonas veronii(100%),99.80%,0,NR_1,t",
            "2802-1,q2,类志贺邻单胞菌,类志贺邻单胞菌(100%),Plesiomonas shigelloides,Plesiomonas shigelloides(100%),99.50%,0,NR_2,t",
            "空白,q3,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,,-, -,t",
        ]
    )
    project = build_project_from_table(blob, "base.csv")
    project["rows"][0]["reviewed"] = True
    project["knowledge"]["approved"] = True
    project["groups"]["2802"]["scope"] = "exclude"

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["标注类别", "样本编号", "鉴定物种(中文翻译)", "鉴定概率分布(中文翻译)", "相似度 (Identity)", "访问号", "风险标签"])
    ws.append(["+A11", "2801-1", "维氏气单胞菌", "维氏气单胞菌(100%)", "99.80%", "NR_1", "重点关注"])
    ws["B2"].comment = openpyxl.comments.Comment("现场核查备注", "tester")
    buf = io.BytesIO()
    wb.save(buf)

    updated = apply_annotations(project, buf.getvalue())
    assert updated["annotation_import"]["matched"] == 1
    assert updated["rows"][0]["tag"] == "重点关注"
    assert updated["rows"][0]["note"] == "现场核查备注"
    assert updated["groups"]["2801"]["pond"] == "A11"
    assert updated["groups"]["2801"]["phase"] == "处理后"

    # 合并 include 与 exclude 应检出范围冲突
    plan = plan_groups(updated, {updated["rows"][0]["id"]: "M1", updated["rows"][1]["id"]: "M1"})
    assert plan["scope_conflicts"]
    with pytest.raises(ValueError, match="报告范围"):
        apply_groups(updated, {updated["rows"][0]["id"]: "M1", updated["rows"][1]["id"]: "M1"})

    merged, _ = apply_groups(
        updated,
        {updated["rows"][0]["id"]: "M1", updated["rows"][1]["id"]: "M1"},
        scopes={"M1": "include"},
    )
    assert merged["rows"][0]["group"] == "M1"
    assert merged["rows"][0]["reviewed"] is False
    assert merged["knowledge"]["approved"] is False
    assert Path(updated["source_name"]).name == "base.csv"


def test_control_auto_detection_and_sequencing_failed_prefill() -> None:
    from src.analysis.detection_report.grouping import apply_groups
    from src.analysis.detection_report.importer import build_project_from_table

    blob = _make_sample_csv(
        [
            "质控,q1,测序失败 浓度低,-,测序失败,-,-,-,-,",
            "空白,q2,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,-,-,-,",
            "阳性对照,q3,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,Aeromonas veronii(100%),99.80%,0,NR_1,t",
            "QC-1,q4,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,-,-,-,",
            "NC-1,q5,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,-,-,-,",
            "PC-1,q6,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,-,-,-,",
            "CK-1,q7,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,-,-,-,",
            "-5,q8,测序失败 浓度低,-,测序失败,-,-,-,-,",
            "-7,q9,测序失败 已测序2次，建议重新送样 重新反应,-,测序失败,-,-,-,-,",
            "S1-1,q10,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,-,-,-,",
            "S2-1,q11,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,Aeromonas veronii(100%),99.80%,0,NR_2,t",
        ]
    )
    project = build_project_from_table(blob, "ctrl_test.csv")
    for gid in ("质控", "空白", "阳性对照", "QC", "NC", "PC", "CK"):
        g = project["groups"][gid]
        assert g["scope"] == "control", f"{gid} 应识别为 control"
        assert g["phase"] == "不适用", f"{gid} 处理状态应为不适用"
        assert g["category"] != "待分类", f"{gid} 不应保留待分类"

    by_id = {r["id"]: r for r in project["rows"]}
    # 质控下测序失败
    assert by_id["质控"]["tag"] == "测序失败"
    assert "质控" in by_id["质控"]["note"] and "未获得有效可读序列" in by_id["质控"]["note"]
    assert "重新送样" not in by_id["质控"]["note"] and "重测" not in by_id["质控"]["note"]
    # 普通样本下测序失败：不自动排除，使用客观专业文案（不含重新送样/重新反应/已测序2次）
    assert by_id["-5"]["tag"] == "测序失败"
    assert by_id["-5"]["included"] is True
    assert project["groups"]["-5"]["scope"] == "include"
    assert "模板浓度偏低" in by_id["-5"]["note"]
    assert "重新送样" not in by_id["-5"]["note"] and "重新反应" not in by_id["-5"]["note"]
    assert by_id["-7"]["tag"] == "测序失败"
    assert by_id["-7"]["included"] is True
    assert project["groups"]["-7"]["scope"] == "include"
    assert by_id["-7"]["note"] == "未获得有效可读序列"
    assert "已测序2次" not in by_id["-7"]["note"] and "重新送样" not in by_id["-7"]["note"]
    # 质控组测序失败仍保留 scope=control
    assert project["groups"]["质控"]["scope"] == "control"
    # 普通样本 No Hits
    assert by_id["S1-1"]["tag"] == "未匹配"
    assert by_id["S1-1"]["note"]

    # 重命名普通组为「质控」应自动切换 scope=control 和对应材料类型
    renamed, _ = apply_groups(project, {"S2-1": "质控2"})
    assert renamed["groups"]["质控2"]["scope"] == "control"
    assert renamed["groups"]["质控2"]["phase"] == "不适用"
    assert renamed["groups"]["质控2"]["category"] != "待分类"


def test_project_store_heals_legacy_defaults_without_overwriting_manual(tmp_path) -> None:
    import json

    from src.analysis.detection_report.project_store import ProjectStore

    pid = "1" * 32
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True)
    legacy_project = {
        "schema": 1,
        "project_id": pid,
        "created": "2026-12-24T10:00:00+08:00",
        "modified": "2026-12-24T10:00:00+08:00",
        "source_name": "16S鉴定结果.csv",
        "source_sha256": "0" * 64,
        "meta": {
            "title": "旧项目",
            "report_number": "",
            "report_date": "",
            "collection_date": "",
            "received_date": "",
            "species": "",
            "animal_category": "",
            "pond": "",
            "client": "",
            "logistics": "",
            "received": "",
            "method": "16S rRNA 基因序列比对分析；上游实验流程待核实",
            "database": "上游导出结果含 NR 访问号；数据库版本待核实",
            "reviewer": "",
        },
        "groups": {
            "质控": {
                "id": "质控",
                "name": "",
                "category": "待分类",
                "pond": "",
                "phase": "待确认",
                "phase_source": "",
                "label": "",
                "scope": "include",
                "confirmed": False,
                "reason": "",
            },
            "手工组": {
                "id": "手工组",
                "name": "自定义",
                "category": "肝脏",
                "pond": "P1",
                "phase": "处理前",
                "phase_source": "manual",
                "label": "",
                "scope": "include",
                "confirmed": True,
                "reason": "",
            },
            "-5": {
                "id": "-5",
                "name": "",
                "category": "未获有效序列",
                "pond": "",
                "phase": "不适用",
                "phase_source": "auto",
                "label": "",
                "scope": "exclude",
                "confirmed": False,
                "reason": "未获得有效可读序列",
            },
        },
        "rows": [
            {
                "id": "质控",
                "group": "质控",
                "species": "测序失败 浓度低",
                "latin": "测序失败",
                "distribution": "-",
                "identity": None,
                "evalue": "",
                "accession": "",
                "title": "",
                "query": "q1",
                "tag": "未匹配",
                "tag_source": "auto",
                "note": "",
                "reviewed": False,
                "included": True,
                "exclude_reason": "",
                "flags": [],
            },
            {
                "id": "S1",
                "group": "手工组",
                "source_sample_id": "2801-1",
                "species": "维氏气单胞菌",
                "latin": "Aeromonas veronii",
                "distribution": "维氏气单胞菌(100%)",
                "identity": 99.8,
                "evalue": "0",
                "accession": "NR_1",
                "title": "",
                "query": "q2",
                "raw": {"原始编号": "2801-1"},
                "tag": "致病相关待核实",
                "tag_source": "人工标注",
                "note": "人工保留备注",
                "reviewed": True,
                "included": True,
                "exclude_reason": "",
                "flags": [],
            },
            {
                "id": "-5",
                "group": "-5",
                "species": "测序失败 浓度低",
                "latin": "测序失败",
                "distribution": "-",
                "identity": None,
                "evalue": "",
                "accession": "",
                "title": "",
                "query": "-5",
                "tag": "测序失败",
                "tag_source": "auto",
                "note": "测序失败（浓度低）",
                "reviewed": False,
                "included": False,
                "exclude_reason": "未获得有效可读序列",
                "flags": ["测序失败", "未匹配"],
            },
            {
                "id": "-7",
                "group": "手工组",
                "species": "测序失败 已测序2次，建议重新送样 重新反应",
                "latin": "测序失败",
                "distribution": "-",
                "identity": None,
                "evalue": "",
                "accession": "",
                "title": "",
                "query": "-7",
                "tag": "测序失败",
                "tag_source": "auto",
                "note": "测序失败（已测序2次，建议重新送样 重新反应）",
                "reviewed": False,
                "included": True,
                "exclude_reason": "",
                "flags": ["测序失败", "未匹配"],
            },
        ],
        "taxon_names": {},
        "genus_names": {},
        "photos": [],
        "report_edits": {},
        "summary_manual": {},
        "qc_review": "",
        "qc_ack": False,
        "knowledge": {
            "interpretation": "",
            "limitations": "",
            "recommendations": "",
            "references": [],
            "reference_mode": "cited",
            "approved": False,
            "basis": "",
        },
        "audit": [],
    }
    json_path = projects_dir / f"{pid}.json"
    json_path.write_text(json.dumps(legacy_project, ensure_ascii=False, indent=2), encoding="utf-8")

    store = ProjectStore(tmp_path)
    loaded = store.load(pid)

    assert "分离纯化" in loaded["meta"]["method"]
    assert "16S_ribosomal_RNA" in loaded["meta"]["database"]
    assert "待核实" not in loaded["meta"]["method"]
    assert "待核实" not in loaded["meta"]["database"]
    # 未确认的「质控」组自动升级为 control
    assert loaded["groups"]["质控"]["scope"] == "control"
    assert loaded["groups"]["质控"]["phase"] == "不适用"
    assert loaded["groups"]["质控"]["category"] == "质控对照"
    # 已确认的手工组保持不变
    assert loaded["groups"]["手工组"]["category"] == "肝脏"
    assert loaded["groups"]["手工组"]["scope"] == "include"
    # 测序失败行自动刷新为专业客观备注（不含内部沟通语）
    qc_row = next(r for r in loaded["rows"] if r["id"] == "质控")
    assert qc_row["tag"] == "测序失败"
    assert "质控样本未获得有效可读序列" in qc_row["note"]
    assert "测序失败" in qc_row["flags"]
    # 旧标签自动归一，人工备注不被覆盖，original_code 自动补齐
    s1_row = next(r for r in loaded["rows"] if r["id"] == "S1")
    assert s1_row["tag"] == "致病相关"
    assert s1_row["note"] == "人工保留备注"
    assert s1_row["original_code"] == "2801-1"
    # 上一版被自动排除的未确认测序失败组自动恢复纳入，且备注升级为专业文案
    assert loaded["groups"]["-5"]["scope"] == "include"
    fail_row = next(r for r in loaded["rows"] if r["id"] == "-5")
    assert fail_row["included"] is True
    assert fail_row["exclude_reason"] == ""
    assert fail_row["note"] == "模板浓度偏低，未获得有效测序信号"
    assert fail_row["original_code"] == ""
    fail_row_7 = next(r for r in loaded["rows"] if r["id"] == "-7")
    assert fail_row_7["note"] == "未获得有效可读序列"
    assert "重新送样" not in fail_row_7["note"]
    # 写回磁盘后再读保持自愈结果
    persisted = json.loads(json_path.read_text(encoding="utf-8"))
    assert persisted["groups"]["质控"]["scope"] == "control"

    # 用户显式修改为自定义 method/database 后不应被覆盖
    custom_pid = "2" * 32
    custom_project = json.loads(json.dumps(legacy_project, ensure_ascii=False))
    custom_project["project_id"] = custom_pid
    custom_project["meta"]["method"] = "自定义方法描述"
    custom_project["meta"]["database"] = "自定义数据库 v9"
    (projects_dir / f"{custom_pid}.json").write_text(
        json.dumps(custom_project, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    loaded_custom = store.load(custom_pid)
    assert loaded_custom["meta"]["method"] == "自定义方法描述"
    assert loaded_custom["meta"]["database"] == "自定义数据库 v9"


def test_add_and_remove_no_growth_groups_preserved_across_merges() -> None:
    from src.analysis.detection_report.grouping import (
        DEFAULT_NO_GROWTH_NOTE,
        add_no_growth_groups,
        apply_groups,
        remove_manual_group,
    )
    from src.analysis.detection_report.importer import build_project_from_table

    blob = _make_sample_csv(
        [
            "2201-1,q1,地衣芽孢杆菌,地衣芽孢杆菌(100%),Bacillus licheniformis,Bacillus licheniformis(100%),99.30%,0,NR_1,t1",
            "2204-1,q2,肺炎克雷伯菌,肺炎克雷伯菌(100%),Klebsiella pneumoniae,Klebsiella pneumoniae(100%),99.20%,0,NR_2,t2",
            "空白,q3,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),-,,-, -,t3",
        ]
    )
    project = build_project_from_table(blob, "turtle.csv")
    row_count_before = len(project["rows"])

    # 批量补录无菌落样本组 2202, 2203，严禁伪造 16S rows 记录
    updated, added = add_no_growth_groups(project, ["2202", "2203"], category="中华鳖肝脏")
    assert added == ["2202", "2203"]
    assert len(updated["rows"]) == row_count_before
    assert updated["groups"]["2202"]["culture_result"] == "no_growth"
    assert updated["groups"]["2202"]["manual_group"] is True
    assert updated["groups"]["2202"]["category"] == "中华鳖肝脏"
    assert updated["groups"]["2202"]["note"] == DEFAULT_NO_GROWTH_NOTE
    # 非质控手工组应位于质控组之前
    group_keys = list(updated["groups"].keys())
    assert group_keys.index("2202") < group_keys.index("空白")
    assert group_keys.index("2203") < group_keys.index("空白")

    # 重复补录已有编号应报错
    with pytest.raises(ValueError, match="已存在"):
        add_no_growth_groups(updated, ["2202"])

    # 对其他 16S 组执行重命名/合并后，无菌落手工组 2202、2203 必须保留
    merged, _ = apply_groups(updated, {updated["rows"][0]["id"]: "2201A"})
    assert "2202" in merged["groups"]
    assert "2203" in merged["groups"]
    assert merged["groups"]["2202"]["culture_result"] == "no_growth"

    # 删除无 16S 记录的手工组成功；尝试删除含 16S 记录的组被拒绝
    removed = remove_manual_group(merged, "2203")
    assert "2203" not in removed["groups"]
    with pytest.raises(ValueError, match="测序记录|手工"):
        remove_manual_group(removed, "2204")

