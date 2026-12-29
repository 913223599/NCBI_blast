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
        "interpretation": "检出意义：本批样本检出维氏气单胞菌相关候选序列[1]。\n\n菌群背景：文献报道该菌在部分养殖鱼类中与出血性病变有关，仅作风险核查参考[1]。\n\n样本关联：",
        "limitations": "鉴定分辨率：16S rRNA序列比对提供候选鉴定线索，近缘种区分可能需要其他证据。\n\n定量与比较边界：\n\n质控与资料完整性：",
        "recommendations": "优先复核：建议复核S1样本候选菌株并核对空白对照记录。\n\n补充证据：建议结合病理观察与分离培养开展独立病原检测。\n\n结果使用：",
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

    prompt = KC.build_prompt({"检测对象": "鳜鱼", "样本分组": []}, mode="cited")
    assert "plate.jpg" not in prompt
    assert "base64" not in prompt.lower()


def test_knowledge_contract_validation_and_release_gate(tmp_path) -> None:
    from src.analysis.detection_report import knowledge_contract as KC
    from src.analysis.detection_report import project_store as PS

    p = _complete_project()
    k = _valid_knowledge()
    assert KC.check_knowledge(k) == []

    # 超长段落、URL、对话套话拦截
    bad_k = dict(k)
    bad_k["interpretation"] = "检出意义：" + ("测试内容" * 50) + "。\n\n菌群背景：你好，访问 https://bad.example 。\n\n样本关联："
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
