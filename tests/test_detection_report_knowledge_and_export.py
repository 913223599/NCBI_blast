# -*- coding: utf-8 -*-
"""检测报告模块：附图外置、质量标记、三节九段契约、发布门禁与 Word/HTML/CSV 导出离线单测。"""
from __future__ import annotations

import base64
import io
import zipfile

import pytest

pytestmark = pytest.mark.offline


def _make_jpeg_bytes(width: int = 80, height: int = 60, color: tuple[int, int, int] = (20, 120, 200)) -> bytes:
    Image = pytest.importorskip("PIL.Image")
    im = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _valid_knowledge() -> dict:
    return {
        "interpretation": "重点检出解读：本批样本检出维氏气单胞菌相关候选序列[1]。\n\n常见风险与影响：文献报道该菌在部分养殖鱼类中与出血性病变有关，仅作风险核查参考[1]。\n\n样本情况说明：",
        "limitations": "16S 鉴定局限：16S rRNA序列比对提供候选鉴定线索，近缘种区分可能需要其他证据。\n\n数量与对比说明：\n\n质控情况说明：",
        "recommendations": "建议优先核查：建议复核S1样本候选菌株并核对空白对照记录。\n\n建议补充检查：建议结合病理观察与分离培养开展独立病原检测。\n\n结果参考提醒：",
        "references": [{"title": "Aeromonas veronii in aquaculture", "url": "https://example.org/paper/1"}],
        "reference_mode": "cited",
        "approved": False,
        "basis": "",
    }


def _complete_project() -> dict:
    from src.analysis.detection_report.importer import build_project_from_table

    header = "样本编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),相似度 (Identity),E值,访问号"
    csv_bytes = (
        "\n".join(
            [
                header,
                "2801-1,q1,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,99.80%,0.00E+00,NR_118947.1",
                "空白,q2,未找到匹配项 (No Hits),-,未找到匹配项 (No Hits),, -, -",
            ]
        )
        + "\n"
    ).encode("utf-8-sig")
    p = build_project_from_table(csv_bytes, "complete.csv")
    p["meta"].update(species="鳜鱼", reviewer="张工", report_number="RPT-2026-001")
    for g in p["groups"].values():
        g["category"] = "鱼体表水" if g["scope"] == "include" else "阴性对照"
        g["confirmed"] = True
    for r in p["rows"]:
        r["reviewed"] = True
        if p["groups"][r["group"]]["scope"] == "include":
            r["tag"] = "重点关注"
            r["tag_source"] = "人工标注"
    return p


def test_compute_flags_rules() -> None:
    from src.analysis.detection_report.flags_and_summary import compute_flags

    assert compute_flags({"latin": "未找到匹配项 (No Hits)", "species": "测序失败", "identity": None, "distribution": "-"}) == ["测序失败", "未匹配"]
    flags = compute_flags(
        {
            "latin": "Aeromonas taiwanensis",
            "species": "台湾气单胞菌",
            "identity": 98.1,
            "distribution": "台湾气单胞菌(38%), 豚鼠气单胞菌(37%)",
        }
    )
    assert "相似度待复核" in flags
    assert "候选种不确定" in flags
    assert "候选评分接近" in flags
    assert "气单胞菌近缘种" in flags


def test_photo_external_storage_and_no_prompt_leak(tmp_path) -> None:
    from src.analysis.detection_report import knowledge_contract as KC
    from src.analysis.detection_report import photos as PH

    p = _complete_project()
    raw_jpg = _make_jpeg_bytes(200, 150)
    photo = PH.add_photo(
        p,
        {
            "name": "plate.jpg",
            "data": base64.b64encode(raw_jpg).decode("ascii"),
            "sample_ids": ["2801"],
            "kind": "plate",
            "caption": "平板菌落",
        },
        storage_root=tmp_path,
    )
    # 独立文件落盘，项目 JSON 中不内联大段 Base64
    assert "data" not in photo
    photo_file = PH.photo_file_path(p["project_id"], photo["id"], storage_root=tmp_path)
    assert photo_file.is_file()
    assert PH.read_photo_bytes(p["project_id"], photo, storage_root=tmp_path)
    PH.validate_photos(p, storage_root=tmp_path)

    prompt = KC.build_prompt({"检测对象": "鳜鱼", "样本分组": [{"id": "-1", "category": "水样", "scope": "include"}]}, mode="cited")
    assert "plate.jpg" not in prompt
    assert "base64" not in prompt.lower()
    assert "QCHI-KNOWLEDGE-1.1" in prompt
    assert "书面语" in prompt
    assert "第三人称" in prompt
    assert "要不要重测" not in prompt
    assert "未获得有效可读序列" in prompt
    # 消除口语反例“粉红大象效应”：提示词中不应包含口语反例整句与具体口语词清单
    for colloquial_example in ("吃料正常", "留心观察就行", "没跑通", "打折扣", "当线索用", "没啥要紧"):
        assert colloquial_example not in prompt
    # 嵌入 JSON 使用紧凑格式，无多余缩进空白
    assert '{\n  "检测对象":' not in prompt
    assert '"检测对象":"鳜鱼"' in prompt
    assert '{"样本分组":[{"category":"水样","id":"-1","scope":"include"}],"检测对象":"鳜鱼"}' in prompt


def test_knowledge_contract_validation_and_release_gate(tmp_path) -> None:
    from src.analysis.detection_report import knowledge_contract as KC
    from src.analysis.detection_report import project_store as PS

    p = _complete_project()
    k = _valid_knowledge()
    assert KC.check_knowledge(k) == []

    # 超长段落、URL、对话套话拦截
    bad_k = dict(k)
    bad_k["interpretation"] = "重点检出解读：" + ("测试内容" * 50) + "。\n\n常见风险与影响：你好，访问 https://bad.example 。\n\n样本情况说明："
    errs = KC.check_knowledge(bad_k)
    assert any("180" in e for e in errs)
    assert any("链接" in e or "标题" in e for e in errs)
    assert any("对话" in e for e in errs)

    # 未审校状态触发门禁
    p["knowledge"] = k
    gate_before = PS.release_errors(p)
    assert gate_before

    # 完成双核对并签名后全部通过 11 项门禁
    k["source_review"] = {
        "basis": KC.review_basis(k),
        "items": [{"source": True, "supports": True}],
    }
    k["approved"] = True
    k["basis"] = PS.fingerprint(p)
    assert PS.release_errors(p) == []

    # 修改数据令指纹变化，门禁立刻拦截
    p["meta"]["reviewer"] = "李工"
    assert any("失效" in e or "审校" in e for e in PS.release_errors(p))

    # 不引用模式清空引用
    KC.omit_references(k)
    assert k["references"] == []
    assert "[1]" not in k["interpretation"]
    assert KC.sources_reviewed(k) is True


def test_docx_html_and_csv_export_with_dynamic_header_and_photos(tmp_path) -> None:
    from src.analysis.detection_report import docx_renderer as DR
    from src.analysis.detection_report import html_renderer as HR
    from src.analysis.detection_report import knowledge_contract as KC
    from src.analysis.detection_report import photos as PH
    from src.analysis.detection_report import project_store as PS

    p = _complete_project()
    k = _valid_knowledge()
    k["source_review"] = {"basis": KC.review_basis(k), "items": [{"source": True, "supports": True}]}
    k["approved"] = True
    p["knowledge"] = k
    p["knowledge"]["basis"] = PS.fingerprint(p)
    # 注入公式注入测试备注
    p["rows"][0]["note"] = "=SUM(A1:A2)"

    for color in ((20, 120, 200), (200, 80, 40)):
        PH.add_photo(
            p,
            {
                "name": "p.jpg",
                "data": base64.b64encode(_make_jpeg_bytes(240, 180, color)).decode("ascii"),
                "sample_ids": ["2801"],
                "kind": "plate",
                "caption": "附图",
            },
            storage_root=tmp_path,
        )

    cfg = {"org_header": "测试生物检测中心", "footer_copyright": "仅限委托方参考。"}
    docx_bytes = DR.make_docx(p, final=True, config=cfg, storage_root=tmp_path)
    assert docx_bytes[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        names = zf.namelist()
        header_xml = zf.read("word/header1.xml").decode("utf-8")
        footer_xml = zf.read("word/footer1.xml").decode("utf-8")
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "测试生物检测中心" in header_xml
        assert "{{ORG_HEADER}}" not in header_xml
        assert "仅限委托方参考。" in footer_xml
        assert "PAGE" in footer_xml and "NUMPAGES" in footer_xml
        assert "RPT-2026-001" in footer_xml
        assert "维氏气单胞菌" in doc_xml
        assert not any(n.endswith(("image1.jpeg", "image2.jpeg", "image3.jpeg")) for n in names)
        assert sum(1 for n in names if n.startswith("word/media/biostation-photo-")) == 2

    html_doc = HR.render_report_html(p, final=False, editing=True, config=cfg, storage_root=tmp_path)
    assert "测试生物检测中心" in html_doc
    assert "data-report-edit=" in html_doc
    assert "report-editable" in html_doc

    csv_bytes = PS.export_annotations_csv(p)
    csv_text = csv_bytes.decode("utf-8-sig")
    assert "'=SUM(A1:A2)" in csv_text


def test_legacy_topics_compatibility_and_actual_16s_db_config(tmp_path, monkeypatch) -> None:
    import json

    from src.analysis.detection_report import knowledge_contract as KC
    from src.analysis.detection_report import paths as P

    # 旧 9 主题应无损兼容校验、解码与报告渲染
    legacy_k = {
        "interpretation": "检出意义：检出维氏气单胞菌。\n\n菌群背景：\n\n样本关联：",
        "limitations": "鉴定分辨率：仅作候选线索。\n\n定量与比较边界：\n\n质控与资料完整性：",
        "recommendations": "优先复核：建议复核样本。\n\n补充证据：\n\n结果使用：",
        "references": [],
        "reference_mode": "none",
    }
    assert KC.check_knowledge(legacy_k, include_references=False) == []
    assert KC.report_paragraph("菌群背景：说明") == "常见风险与影响：说明"
    assert KC.report_paragraph("定量与比较边界：说明") == "数量与对比说明：说明"
    assert KC.report_paragraph("质控与资料完整性：说明") == "质控情况说明：说明"

    decoded, errs = KC.decode_sections(
        {
            "schema_version": "QCHI-KNOWLEDGE-1.1",
            "task_id": "",
            "interpretation": [
                {"topic": "检出意义", "text": "检出维氏气单胞菌。"},
                {"topic": "菌群背景", "text": ""},
                {"topic": "样本关联", "text": ""},
            ],
            "limitations": [
                {"topic": "鉴定分辨率", "text": "仅作候选线索。"},
                {"topic": "定量与比较边界", "text": ""},
                {"topic": "质控与资料完整性", "text": ""},
            ],
            "recommendations": [
                {"topic": "优先复核", "text": "建议复核样本。"},
                {"topic": "补充证据", "text": ""},
                {"topic": "结果使用", "text": ""},
            ],
            "references": [],
        }
    )
    assert errs == []
    assert "重点检出解读：" in decoded["interpretation"]
    assert "16S 鉴定局限：" in decoded["limitations"]
    assert "建议优先核查：" in decoded["recommendations"]

    # 实际 16S 元数据解析与旧占位配置自动升级
    monkeypatch.setenv("BIOSTATION_DATA_DIR", str(tmp_path))
    meta_dir = tmp_path / "database" / "16S" / "ncbi"
    meta_dir.mkdir(parents=True)
    (meta_dir / "16S_ribosomal_RNA-nucl-metadata.json").write_text(
        json.dumps(
            {
                "dbname": "16S_ribosomal_RNA",
                "last-updated": "2026-10-22T00:00:00",
                "number-of-sequences": 27646,
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "detection_report_config.json").write_text(
        json.dumps(
            {
                "default_method": "16S rRNA 基因序列比对分析；上游实验流程待核实",
                "default_database": "上游导出结果含 NR 访问号；数据库版本待核实",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cfg = P.load_report_config()
    assert "分离纯化" in cfg["default_method"]
    assert "Sanger" in cfg["default_method"]
    assert "16S_ribosomal_RNA" in cfg["default_database"]
    assert "2026-10-22" in cfg["default_database"]
    assert "27,646" in cfg["default_database"]


def test_photo_crop_default_square_6x6cm_and_two_column_pairing(tmp_path) -> None:
    Image = pytest.importorskip("PIL.Image")
    from src.analysis.detection_report import content_tree as CT
    from src.analysis.detection_report import docx_renderer as DR
    from src.analysis.detection_report import html_renderer as HR
    from src.analysis.detection_report import photos as PH
    from src.analysis.detection_report import project_store as PS

    p = _complete_project()
    # 上传两张不同类型、不同样本关联的非方形图片，均应默认居中裁切为正方形 6×6 cm 并自动双栏并排
    p1 = PH.add_photo(
        p,
        {
            "name": "wide.jpg",
            "data": base64.b64encode(_make_jpeg_bytes(300, 150, (30, 150, 60))).decode("ascii"),
            "sample_ids": ["2801"],
            "kind": "plate",
            "caption": "平板A",
        },
        storage_root=tmp_path,
    )
    p2 = PH.add_photo(
        p,
        {
            "name": "tall.jpg",
            "data": base64.b64encode(_make_jpeg_bytes(160, 320, (200, 100, 30))).decode("ascii"),
            "sample_ids": [],
            "kind": "receipt",
            "caption": "收样B",
        },
        storage_root=tmp_path,
    )
    assert p1["width_cm"] == pytest.approx(6.0)
    assert p1["height_cm"] == pytest.approx(6.0)
    assert p1["crop"]["x"] == pytest.approx(0.25, abs=0.01)
    assert p1["crop"]["y"] == pytest.approx(0.0, abs=0.01)
    assert p1["crop"]["w"] == pytest.approx(0.5, abs=0.01)
    assert p1["crop"]["h"] == pytest.approx(1.0, abs=0.01)

    cropped_bytes = PH.render_cropped_photo_bytes(p["project_id"], p1, storage_root=tmp_path)
    with Image.open(io.BytesIO(cropped_bytes)) as im:
        assert im.width == im.height == 150

    # 自定义裁切框与尺寸校验通过
    p2["crop"] = {"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.6}
    p2["width_cm"] = 6.0
    p2["height_cm"] = 6.0
    PH.validate_photos(p, storage_root=tmp_path)

    # 非法裁切或尺寸应被拦截
    bad_p = PS.ProjectStore(tmp_path).copy_project(p)
    bad_p["photos"][0]["width_cm"] = 30.0
    with pytest.raises(ValueError, match="尺寸"):
        PH.validate_photos(bad_p, storage_root=tmp_path)

    bad_crop = PS.ProjectStore(tmp_path).copy_project(p)
    bad_crop["photos"][0]["crop"] = {"x": 0.8, "y": 0.0, "w": 0.5, "h": 0.5}
    with pytest.raises(ValueError, match="裁切"):
        PH.validate_photos(bad_crop, storage_root=tmp_path)

    # 内容树：两张默认 6×6 cm 附图应自动双栏并排（不再限制同组同类型）
    stats = PS.compute_stats(p)
    blocks = CT.build(p, False, stats)
    fig_blocks = [b for b in blocks if b["kind"] == "figure"]
    assert len(fig_blocks) == 2
    assert fig_blocks[0].get("pair_next") is True

    # DOCX 输出精确 cx=cy=6*360000=2160000 EMU
    docx_bytes = DR.make_docx(p, final=False, stats_data=stats, storage_root=tmp_path)
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert 'cx="2160000" cy="2160000"' in doc_xml
        assert '<w:gridCol w:w="4150"/>' in doc_xml

    # HTML 输出包含 6.00cm 与 figure-pair
    html_doc = HR.render_report_html(p, final=False, editing=False, stats_data=stats, storage_root=tmp_path)
    assert "6.00cm" in html_doc
    assert "figure-pair" in html_doc


def test_sequencing_failed_excluded_and_sanitized_in_external_report(tmp_path) -> None:
    from src.analysis.detection_report import content_tree as CT
    from src.analysis.detection_report import docx_renderer as DR
    from src.analysis.detection_report import html_renderer as HR
    from src.analysis.detection_report import importer as IMP
    from src.analysis.detection_report import project_store as PS

    header = "原始编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),相似度 (Identity),E值,访问号"
    csv_bytes = (
        "\n".join(
            [
                header,
                "A-01,-1,维氏气单胞菌,维氏气单胞菌(100%),Aeromonas veronii,99.80%,0.00E+00,NR_118947.1",
                ",-5,测序失败 浓度低,-,测序失败,-,-,-",
                ",-7,测序失败 已测序2次，建议重新送样 重新反应,-,测序失败,-,-,-",
                "质控,-8,测序失败 浓度低,-,测序失败,-,-,-",
            ]
        )
        + "\n"
    ).encode("utf-8-sig")
    p = IMP.build_project_from_table(csv_bytes, "seq_fail_ext.csv")
    stats = PS.compute_stats(p)
    # 做了多少写多少：普通样本测序失败默认纳入报告
    assert stats["included"] == 3
    assert stats["hits"] == 1
    assert stats["controls"] == 1

    html_doc = HR.render_report_html(p, final=False, editing=False, stats_data=stats, storage_root=tmp_path)
    assert "维氏气单胞菌" in html_doc
    # 如实保留记录，但绝不出现生工内部沟通语
    for jargon in ("浓度低", "已测序2次", "建议重新送样", "重新反应", "测序失败"):
        assert jargon not in html_doc
    assert "未获得有效序列" in html_doc
    assert "未获有效序列" in html_doc
    assert "模板浓度偏低，未获得有效测序信号" in html_doc
    assert "未获得有效可读序列" in html_doc

    blocks = CT.build(p, False, stats)
    flat_text = str(blocks)
    assert "已测序2次" not in flat_text
    assert "重新送样" not in flat_text
    assert "模板浓度偏低，未获得有效测序信号" in flat_text

    docx_bytes = DR.make_docx(p, final=False, stats_data=stats, storage_root=tmp_path)
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "已测序2次" not in doc_xml
        assert "重新送样" not in doc_xml
        assert "未获得有效序列" in doc_xml
        assert "模板浓度偏低，未获得有效测序信号" in doc_xml

    # original_code 保留真实原值，未填为空串
    by_id = {r["id"]: r for r in p["rows"]}
    assert by_id["A-01"]["original_code"] == "A-01"
    assert by_id["-5"]["original_code"] == ""


def test_photo_rotate_and_update_sample_ids(tmp_path) -> None:
    import asyncio
    from unittest.mock import patch

    Image = pytest.importorskip("PIL.Image")
    from src.analysis.detection_report import photos as PH
    from src.analysis.detection_report import project_store as PS
    from src.backend.routes.other_tools_modules import detection_report_routes as routes
    from src.backend.services.other_tools.detection_report_schemas import (
        DetectionReportPhotoMetaUpdateRequest,
        DetectionReportPhotoRotateRequest,
    )

    p = _complete_project()
    # 构造 300x150 非对称测试图：左上红、其余蓝，用于校验顺时针/逆时针像素方向
    img = Image.new("RGB", (300, 150), (0, 60, 200))
    for x in range(100):
        for y in range(60):
            img.putpixel((x, y), (240, 20, 20))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)

    photo = PH.add_photo_bytes(
        p,
        raw=buf.getvalue(),
        filename="asym.jpg",
        sample_ids=[],
        kind="plate",
        caption="菌落方向测试",
        storage_root=tmp_path,
    )
    assert photo["width"] == 300
    assert photo["height"] == 150
    assert photo["crop"] == {"x": 0.25, "y": 0.0, "w": 0.5, "h": 1.0}
    orig_sha = photo["sha256"]

    # 顺时针旋转 90 度：300x150 -> 150x300，左上红块应转至右上
    rotated = PH.rotate_photo(p, photo["id"], 90, storage_root=tmp_path)
    assert rotated["width"] == 150
    assert rotated["height"] == 300
    assert rotated["sha256"] != orig_sha
    assert rotated["crop"] == {"x": 0.0, "y": 0.25, "w": 1.0, "h": 0.5}
    PH.validate_photos(p, storage_root=tmp_path)

    with Image.open(io.BytesIO(PH.read_photo_bytes(p["project_id"], rotated, storage_root=tmp_path))) as im_cw:
        # 顺时针 90 度后，原 (20, 20) 红像素应位于 (150 - 20, 20) 附近
        r_px, _, b_px = im_cw.getpixel((130, 20))
        assert r_px > 180 and b_px < 80

    # 逆时针旋转 90 度：恢复 300x150 与原裁切框
    restored = PH.rotate_photo(p, photo["id"], -90, storage_root=tmp_path)
    assert restored["width"] == 300
    assert restored["height"] == 150
    assert restored["crop"] == {"x": 0.25, "y": 0.0, "w": 0.5, "h": 1.0}

    # 非法角度抛出 ValueError
    with pytest.raises(ValueError, match="角度"):
        PH.rotate_photo(p, photo["id"], 45, storage_root=tmp_path)

    # 通过路由验证旋转与批量上传后逐卡修改关联样本 sample_ids
    store = PS.ProjectStore(tmp_path)
    store.save(p)
    with patch.object(routes, "get_storage_root", return_value=tmp_path):
        snap_rot = asyncio.run(
            routes.rotate_photo(
                DetectionReportPhotoRotateRequest(project_id=p["project_id"], photo_id=photo["id"], angle=90)
            )
        )
        assert snap_rot["project"]["photos"][0]["width"] == 150
        assert snap_rot["project"]["photos"][0]["height"] == 300

        snap_assign = asyncio.run(
            routes.update_photo_meta(
                DetectionReportPhotoMetaUpdateRequest(
                    project_id=p["project_id"],
                    photo_id=photo["id"],
                    sample_ids=["2801"],
                )
            )
        )
        updated_photo = snap_assign["project"]["photos"][0]
        assert PH.sample_ids(snap_assign["project"], updated_photo) == ["2801"]
        assert "2801" in PH.caption_text(snap_assign["project"], updated_photo, 1)

        snap_clear = asyncio.run(
            routes.update_photo_meta(
                DetectionReportPhotoMetaUpdateRequest(
                    project_id=p["project_id"],
                    photo_id=photo["id"],
                    sample_ids=[],
                )
            )
        )
        cleared_photo = snap_clear["project"]["photos"][0]
        assert cleared_photo["record_ids"] == []
        assert "本批整体样本" in PH.caption_text(snap_clear["project"], cleared_photo, 1)


def test_no_growth_sample_photo_binding_report_and_ai_prompt(tmp_path) -> None:
    import asyncio
    from unittest.mock import patch

    from src.analysis.detection_report import content_tree as CT
    from src.analysis.detection_report import docx_renderer as DR
    from src.analysis.detection_report import grouping as GR
    from src.analysis.detection_report import html_renderer as HR
    from src.analysis.detection_report import knowledge_contract as KC
    from src.analysis.detection_report import photos as PH
    from src.analysis.detection_report import project_store as PS
    from src.backend.routes.other_tools_modules import detection_report_routes as routes
    from src.backend.services.other_tools.detection_report_schemas import (
        DetectionReportAddNoGrowthGroupsRequest,
        DetectionReportPhotoMetaUpdateRequest,
        DetectionReportRemoveGroupRequest,
    )

    p = _complete_project()
    # 新增两个无菌落平板样本 2202、2203
    p, added = GR.add_no_growth_groups(p, ["2202", "2203"], category="肝脏拭子")
    assert added == ["2202", "2203"]
    p["groups"]["2202"]["confirmed"] = True
    p["groups"]["2203"]["confirmed"] = True

    # 上传微信 .jfif 扩展名 JPEG 平板图并关联到无 16S 记录的 2202
    photo_2202 = PH.add_photo_bytes(
        p,
        raw=_make_jpeg_bytes(240, 180, (120, 160, 140)),
        filename="_cgi-bin_mmwebwx-bin_webwxgetmsgimg__MsgID=123456_webfilehelper.jfif",
        sample_ids=["2202"],
        kind="plate",
        caption="分离平板未见菌落生长",
        storage_root=tmp_path,
    )
    assert photo_2202["group_ids"] == ["2202"]
    assert photo_2202["record_ids"] == []
    assert PH.sample_ids(p, photo_2202) == ["2202"]
    assert "2202" in PH.caption_text(p, photo_2202, 1)
    assert "本批整体样本" not in PH.caption_text(p, photo_2202, 1)
    PH.validate_photos(p, storage_root=tmp_path)

    # 统计、内容树、HTML、DOCX 与 AI 提示词全部正确体现无菌落样本
    stats = PS.compute_stats(p)
    assert stats["sample_groups"] == 3  # 2801 + 2202 + 2203
    assert stats["no_growth_groups"] == 2
    assert "2202" in stats["result_summary"]["headline"]
    assert "未见菌落生长" in stats["result_summary"]["headline"]

    blocks = CT.build(p, final=False, stats_data=stats)
    all_text = "\n".join(
        str(b.get("text") or b.get("caption") or "")
        + "\n".join(" | ".join(r) for r in b.get("rows", []))
        for b in blocks
    )
    assert "分离培养未见菌落样本组" in all_text
    assert "2202（肝脏拭子）" in all_text
    assert "平板分离培养未见菌落生长，未进行 16S 测序" in all_text
    assert "图1 2202（肝脏拭子） 分离平板照片：分离平板未见菌落生长" in all_text

    prompt = PS.build_ai_prompt(p)
    assert "未见菌落生长样本" in prompt
    assert "2202" in prompt
    assert "未见菌落生长（未进行16S测序）" in prompt

    # 完善审校后签发确认稿 DOCX 与 HTML 均通过
    k = _valid_knowledge()
    k["source_review"] = {"basis": KC.review_basis(k), "items": [{"source": True, "supports": True}]}
    k["approved"] = True
    p["knowledge"] = k
    p["knowledge"]["basis"] = PS.fingerprint(p)
    assert PS.release_errors(p) == []

    html_out = HR.render_report_html(p, final=True, storage_root=tmp_path)
    assert "2202" in html_out and "平板分离培养未见菌落生长，未进行 16S 测序" in html_out
    docx_bytes = DR.make_docx(p, final=True, storage_root=tmp_path)
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "2202" in doc_xml
    assert "平板分离培养未见菌落生长" in doc_xml

    # 路由端验证：新增无菌落组、附图通过 update 关联无菌落组、删除无菌落组同步清理附图 group_ids
    store = PS.ProjectStore(tmp_path)
    store.save(p)
    with patch.object(routes, "get_storage_root", return_value=tmp_path):
        snap_add = asyncio.run(
            routes.add_no_growth_groups_route(
                DetectionReportAddNoGrowthGroupsRequest(
                    project_id=p["project_id"],
                    group_ids=["2205"],
                    category="肾脏拭子",
                )
            )
        )
        assert "2205" in snap_add["project"]["groups"]

        snap_bind = asyncio.run(
            routes.update_photo_meta(
                DetectionReportPhotoMetaUpdateRequest(
                    project_id=p["project_id"],
                    photo_id=photo_2202["id"],
                    sample_ids=["2202", "2205"],
                )
            )
        )
        bound_photo = snap_bind["project"]["photos"][0]
        assert bound_photo["group_ids"] == ["2202", "2205"]

        snap_del = asyncio.run(
            routes.remove_manual_group_route(
                DetectionReportRemoveGroupRequest(
                    project_id=p["project_id"],
                    group_id="2205",
                )
            )
        )
        assert "2205" not in snap_del["project"]["groups"]
        assert snap_del["project"]["photos"][0]["group_ids"] == ["2202"]


def test_prompt_formal_register_context_sanitization_and_colloquial_warnings() -> None:
    from src.analysis.detection_report import ai_llm_client as ALC
    from src.analysis.detection_report import knowledge_contract as KC
    from src.analysis.detection_report import project_store as PS
    from src.analysis.detection_report.importer import build_project_from_table

    # 1. 上下文 JSON 不应把「测序失败」作为候选菌名或质控首位匹配喂给 AI
    header = "样本编号,查询序列,鉴定物种(中文翻译),鉴定概率分布(中文翻译),原始鉴定物种(拉丁文),相似度 (Identity),E值,访问号"
    csv_bytes = (
        "\n".join(
            [
                header,
                "2201-1,q1,地衣芽孢杆菌,地衣芽孢杆菌(100%),Bacillus licheniformis,99.30%,0.00E+00,NR_1",
                "2204-5,q2,测序失败 浓度低,-,测序失败,-,-,-",
                "空白,q3,测序失败 浓度低,-,测序失败,-,-,-",
            ]
        )
        + "\n"
    ).encode("utf-8-sig")
    project = build_project_from_table(csv_bytes, "seq_fail_ctx.csv")
    prompt = PS.build_ai_prompt(project)
    assert '"候选种":"测序失败"' not in prompt
    assert '"首位匹配":"测序失败"' not in prompt
    assert '"首位匹配":"未获得有效可读序列"' in prompt

    # 2. LLM API 直连系统提示词明确锁定正式检测报告书面语角色
    assert "书面语" in ALC.SYSTEM_PROMPT
    assert "第三人称" in ALC.SYSTEM_PROMPT

    # 3. 静态校验：内部重测措辞被 check_knowledge 拦截；口语表达被 quality_warnings 精准预警
    formal_k = _valid_knowledge()
    assert KC.quality_warnings(formal_k) == []

    internal_k = dict(formal_k)
    internal_k["limitations"] = (
        "16S 鉴定局限：16S rRNA序列比对仅提供候选鉴定线索。\n\n"
        "数量与对比说明：\n\n"
        "质控情况说明：空白对照测序失败，建议重新送样并重测质控。"
    )
    errs = KC.check_knowledge(internal_k, include_references=False)
    assert any("内部" in e or "书面语" in e for e in errs)

    colloquial_k = dict(formal_k)
    colloquial_k["recommendations"] = (
        "建议优先核查：光靠这次结果说不准，先别急着下结论，还得查一查。\n\n"
        "建议补充检查：\n\n"
        "结果参考提醒："
    )
    warns = KC.quality_warnings(colloquial_k)
    assert any("口语" in w and "建议优先核查" in w for w in warns)


def test_report_layout_footer_appendix_pagebreak_reviewer_and_logistics(tmp_path) -> None:
    from lxml import etree as E

    from src.analysis.detection_report import content_tree as CT
    from src.analysis.detection_report import docx_renderer as DR
    from src.analysis.detection_report import html_renderer as HR
    from src.analysis.detection_report import project_store as PS

    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    p = _complete_project()
    p["meta"].update(
        report_date="2026-12-30",
        logistics="顺丰冷链 SF123456",
        received="冰袋冷链完好，包装无破损",
        reviewer="张工",
    )
    PS.validate_project(p, storage_root=tmp_path)

    # 非法报告日期与超长物流/样本状态校验
    bad_date = PS.ProjectStore(tmp_path).copy_project(p)
    bad_date["meta"]["report_date"] = "2026/99/99"
    with pytest.raises(ValueError, match="日期"):
        PS.validate_project(bad_date, storage_root=tmp_path)

    bad_logistics = PS.ProjectStore(tmp_path).copy_project(p)
    bad_logistics["meta"]["logistics"] = "x" * 501
    with pytest.raises(ValueError, match="物流"):
        PS.validate_project(bad_logistics, storage_root=tmp_path)

    stats = PS.compute_stats(p)
    blocks = CT.build(p, final=True, stats_data=stats)

    # 1. 附录 A 起始强制分页（h1break），后续附录维持 h1
    app_a = next(b for b in blocks if b.get("kind") == "p" and str(b.get("text", "")).startswith("附录A"))
    app_b = next(b for b in blocks if b.get("kind") == "p" and str(b.get("text", "")).startswith("附录B"))
    assert app_a["role"] == "h1break"
    assert app_b["role"] == "h1"

    # 2. 正文末审核人与报告状态：同行且 role="end"（空一行后居中）
    end_block = next(b for b in blocks if b.get("kind") == "p" and "审核人：张工" in str(b.get("text", "")))
    assert end_block["role"] == "end"
    assert end_block.get("readonly") is True
    assert "\n" not in str(end_block["text"])
    assert "报告状态：审核确认稿" in str(end_block["text"])

    # 3. 物流信息与样本状态写入正文与 AI 提示词
    logistics_block = next(b for b in blocks if b.get("kind") == "p" and "物流信息：顺丰冷链 SF123456" in str(b.get("text", "")))
    assert "收样状态：冰袋冷链完好，包装无破损。" in str(logistics_block["text"])
    prompt = PS.build_ai_prompt(p)
    assert "顺丰冷链 SF123456" in prompt
    assert "冰袋冷链完好，包装无破损" in prompt

    # 纯空格不应输出空物流句
    blank_p = PS.ProjectStore(tmp_path).copy_project(p)
    blank_p["meta"]["logistics"] = "   "
    blank_p["meta"]["received"] = "   "
    blank_blocks = CT.build(blank_p, final=True, stats_data=PS.compute_stats(blank_p))
    assert not any("物流信息：" in str(b.get("text", "")) or "收样状态：" in str(b.get("text", "")) for b in blank_blocks)

    # 4. Word 导出校验：页脚无多余空段落、附录 A 带 pageBreakBefore、正文末审核人段前距空一行且居中
    cfg = {"org_header": "测试实验室", "footer_copyright": "未经许可，部分复制本报告内容无效。"}
    docx_bytes = DR.make_docx(p, final=True, stats_data=stats, config=cfg, storage_root=tmp_path)
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        footer_tree = E.fromstring(zf.read("word/footer1.xml"))
        footer_paras = footer_tree.findall("w:p", ns)
        assert len(footer_paras) == 2
        assert "".join(footer_paras[0].itertext()).strip() == "未经许可，部分复制本报告内容无效。"
        assert "RPT-2026-001" in "".join(footer_paras[1].itertext())
        for fp in footer_paras:
            jc = fp.find("w:pPr/w:jc", ns)
            assert jc is not None and jc.get(f"{{{ns['w']}}}val") == "center"
            sp = fp.find("w:pPr/w:spacing", ns)
            assert sp is not None and sp.get(f"{{{ns['w']}}}after") == "0"

        doc_tree = E.fromstring(zf.read("word/document.xml"))
        doc_paras = doc_tree.findall("w:body/w:p", ns)
        app_a_p = next(x for x in doc_paras if "".join(x.itertext()).startswith("附录A"))
        assert app_a_p.find("w:pPr/w:pageBreakBefore", ns) is not None

        reviewer_p = next(x for x in doc_paras if "审核人：张工" in "".join(x.itertext()))
        assert reviewer_p.find(".//w:br", ns) is None
        rev_jc = reviewer_p.find("w:pPr/w:jc", ns)
        assert rev_jc is not None and rev_jc.get(f"{{{ns['w']}}}val") == "center"
        rev_sp = reviewer_p.find("w:pPr/w:spacing", ns)
        assert rev_sp is not None and int(rev_sp.get(f"{{{ns['w']}}}before") or "0") >= 280
        rev_sz = reviewer_p.find("w:r/w:rPr/w:sz", ns)
        assert rev_sz is not None and rev_sz.get(f"{{{ns['w']}}}val") == "21"

    # 版权文案为空时页脚仅保留 1 个段落
    docx_no_copy = DR.make_docx(p, final=True, stats_data=stats, config={"org_header": "", "footer_copyright": ""}, storage_root=tmp_path)
    with zipfile.ZipFile(io.BytesIO(docx_no_copy), "r") as zf:
        footer_paras_empty = E.fromstring(zf.read("word/footer1.xml")).findall("w:p", ns)
        assert len(footer_paras_empty) == 1
        assert "RPT-2026-001" in "".join(footer_paras_empty[0].itertext())

    # 5. HTML 渲染校验：页脚紧凑无空距、附录分页样式、审核人同行居中且顶部留空行
    html_doc = HR.render_report_html(p, final=True, editing=False, stats_data=stats, config=cfg, storage_root=tmp_path)
    assert '<h2 class="h1break">附录A 比对结果明细</h2>' in html_doc
    assert "break-before:page" in html_doc
    assert '<p class="end">审核人：张工    报告状态：审核确认稿</p>' in html_doc
    assert ".end{text-align:center" in html_doc
    assert ".report-footer p{margin:0}" in html_doc
    assert "物流信息：顺丰冷链 SF123456；收样状态：冰袋冷链完好，包装无破损。" in html_doc



