# -*- coding: utf-8 -*-
"""基于脱敏瘦身 report_template.docx 的 OOXML Word 报告导出引擎。"""
from __future__ import annotations

import copy
import io
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import content_tree as CT
from . import flags_and_summary as FS
from . import photos as PH
from .paths import get_resource_dir, load_report_config

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS = {"w": _W_NS}


def _q(tag: str) -> str:
    return f"{{{_W_NS}}}{tag}"


def _build_pnode(E: Any, text: str, role: str = "body", size: Optional[int] = None) -> Any:
    el = E.Element(_q("p"))
    pr = E.SubElement(el, _q("pPr"))
    if role == "h1break":
        E.SubElement(pr, _q("pageBreakBefore"))
    if role.startswith(("h1", "sub")):
        E.SubElement(pr, _q("keepNext"))
    E.SubElement(pr, _q("widowControl"))
    E.SubElement(pr, _q("snapToGrid"), {_q("val"): "0"})

    if role == "body":
        E.SubElement(pr, _q("ind"), {_q("firstLine"): "480", _q("firstLineChars"): "200"})
    jc_val = "center" if role in ("meta", "title", "end", "figure", "caption") else "left"
    E.SubElement(pr, _q("jc"), {_q("val"): jc_val})

    if role == "reference":
        E.SubElement(pr, _q("keepLines"))
        E.SubElement(pr, _q("wordWrap"), {_q("val"): "true"})
        size = 18

    line_val = "360" if role == "body" else "280"
    sp_attrs = {_q("line"): line_val, _q("lineRule"): "auto"}
    if role in ("body", "meta", "reference", "info"):
        sp_attrs[_q("before")] = "0"
        sp_attrs[_q("after")] = "100"
    elif role == "end":
        sp_attrs[_q("before")] = "320"
        sp_attrs[_q("after")] = "100"
    elif role == "title":
        sp_attrs[_q("before")] = "120"
        sp_attrs[_q("after")] = "160"
    elif role.startswith("h1"):
        sp_attrs[_q("before")] = "200"
        sp_attrs[_q("after")] = "100"
    elif role.startswith("sub"):
        sp_attrs[_q("before")] = "140"
        sp_attrs[_q("after")] = "80"
    E.SubElement(pr, _q("spacing"), sp_attrs)

    run = E.SubElement(el, _q("r"))
    rpr = E.SubElement(run, _q("rPr"))
    E.SubElement(rpr, _q("color"), {_q("val"): "000000"})
    font_name = "黑体" if role == "title" or role.startswith(("h1", "sub")) else "宋体"
    E.SubElement(
        rpr,
        _q("rFonts"),
        {_q("ascii"): font_name, _q("hAnsi"): font_name, _q("eastAsia"): font_name, _q("cs"): font_name},
    )
    if role == "title":
        E.SubElement(rpr, _q("b"))
        size = size or 36
    elif role.startswith("h1"):
        E.SubElement(rpr, _q("b"))
        size = size or 28
    elif role.startswith("sub"):
        E.SubElement(rpr, _q("b"))
        size = size or 24
    elif role in ("info", "meta", "end"):
        size = size or 21
    elif role == "body":
        size = size or 24

    if size:
        E.SubElement(rpr, _q("sz"), {_q("val"): str(size)})
        E.SubElement(rpr, _q("szCs"), {_q("val"): str(size)})

    for idx, line in enumerate(str(text).split("\n")):
        if idx:
            E.SubElement(run, _q("br"))
        t = E.SubElement(run, _q("t"))
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        t.text = line
    return el


def _build_tnode(E: Any, block: Dict[str, Any]) -> Any:
    el = E.Element(_q("tbl"))
    props = E.SubElement(el, _q("tblPr"))
    E.SubElement(props, _q("tblW"), {_q("w"): "8300", _q("type"): "dxa"})
    E.SubElement(props, _q("tblLayout"), {_q("type"): "fixed"})
    borders = E.SubElement(props, _q("tblBorders"))
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        E.SubElement(borders, _q(edge), {_q("val"): "single", _q("sz"): "4", _q("color"): "D9D9D9"})

    head = block["head"]
    widths = block.get("widths") or [8300 // max(1, len(head))] * len(head)
    grid = E.SubElement(el, _q("tblGrid"))
    for w in widths:
        E.SubElement(grid, _q("gridCol"), {_q("w"): str(w)})

    numeric = set(block.get("numeric_columns") or [])
    for row_idx, row in enumerate([head, *block["rows"]]):
        tr = E.SubElement(el, _q("tr"))
        trpr = E.SubElement(tr, _q("trPr"))
        E.SubElement(trpr, _q("cantSplit"))
        if row_idx == 0:
            E.SubElement(trpr, _q("tblHeader"))
        for col_idx, val in enumerate(row):
            tc = E.SubElement(tr, _q("tc"))
            cp = E.SubElement(tc, _q("tcPr"))
            E.SubElement(cp, _q("tcW"), {_q("w"): str(widths[col_idx]), _q("type"): "dxa"})
            E.SubElement(cp, _q("vAlign"), {_q("val"): "center"})
            mar = E.SubElement(cp, _q("tcMar"))
            for edge in ("top", "bottom", "left", "right"):
                E.SubElement(mar, _q(edge), {_q("w"): "70" if edge in ("top", "bottom") else "100", _q("type"): "dxa"})
            if row_idx == 0:
                E.SubElement(cp, _q("shd"), {_q("fill"): "D9E2F3"})
            pp = _build_pnode(E, str(val), "body", 21)
            pr = pp.find("w:pPr", _NS)
            for ind in pr.findall("w:ind", _NS):
                pr.remove(ind)
            pr.find("w:jc", _NS).set(_q("val"), "center" if row_idx == 0 or col_idx in numeric else "left")
            sp = pr.find("w:spacing", _NS)
            sp.set(_q("line"), "240")
            sp.set(_q("before"), "0")
            sp.set(_q("after"), "0")
            if row_idx == 0:
                E.SubElement(pp.find("w:r/w:rPr", _NS), _q("b"))
            tc.append(pp)
    return el


def _build_figure_nodes(
    E: Any,
    project: Dict[str, Any],
    block: Dict[str, Any],
    paired: bool,
    images: List[Tuple[str, str, bytes]],
    storage_root: Optional[Path],
) -> Tuple[Any, Any]:
    photo = block["photo"]
    number = int(block["number"])
    rid = f"rIdBioStationPhoto{number}"
    emu_per_cm = 360000
    w_cm, h_cm = PH.normalize_photo_size_cm(photo)
    max_w_cm = 7.0 if paired else 14.5
    max_h_cm = 18.0
    scale = min(1.0, max_w_cm / max(0.1, w_cm), max_h_cm / max(0.1, h_cm))
    cx = int(round(w_cm * scale * emu_per_cm))
    cy = int(round(h_cm * scale * emu_per_cm))

    node = _build_pnode(E, "", "figure")
    pr = node.find("w:pPr", _NS)
    E.SubElement(pr, _q("keepNext"))
    E.SubElement(pr, _q("keepLines"))
    drawing_xml = (
        f'<w:drawing xmlns:w="{_W_NS}" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{cx}" cy="{cy}"/>'
        f'<wp:docPr id="{1000 + number}" name="Photo {number}"/>'
        '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:pic><pic:nvPicPr><pic:cNvPr id="0" name="sample-photo.jpg"/><pic:cNvPicPr/></pic:nvPicPr>'
        f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
        '</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing>'
    )
    drawing = E.fromstring(drawing_xml)
    drawing.find(".//{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr").set("descr", block["caption"])
    node.find("w:r", _NS).append(drawing)

    cap = _build_pnode(E, block["caption"], "caption", 21)
    E.SubElement(cap.find("w:pPr", _NS), _q("keepLines"))
    img_bytes = PH.render_cropped_photo_bytes(project["project_id"], photo, storage_root=storage_root)
    images.append((rid, f"media/biostation-photo-{photo['id']}.jpg", img_bytes))
    return node, cap


def _set_compact_footer_ppr(E: Any, para: Any) -> Any:
    props = para.find("w:pPr", _NS)
    if props is None:
        props = E.Element(_q("pPr"))
        para.insert(0, props)
    for tag in ("tabs", "ind", "spacing"):
        for child in props.findall(f"w:{tag}", _NS):
            props.remove(child)
    jc = props.find("w:jc", _NS)
    if jc is None:
        jc = E.SubElement(props, _q("jc"))
    jc.set(_q("val"), "center")
    E.SubElement(
        props,
        _q("spacing"),
        {_q("before"): "0", _q("after"): "0", _q("line"): "240", _q("lineRule"): "auto"},
    )
    return props


def _rewrite_footer(E: Any, payload: bytes, rpt_num: str, copyright_text: str) -> bytes:
    raw = payload.decode("utf-8").replace("{{FOOTER_COPYRIGHT}}", copyright_text)
    footer = E.fromstring(raw.encode("utf-8"))
    page_para = next(
        (n for n in footer.findall("w:p", _NS) if any("PAGE" in (f.text or "") for f in n.findall(".//w:instrText", _NS))),
        None,
    )
    # 清理模板中残留或版权文案为空导致的空白段落，避免权限文案与报告编号间出现空行
    for para in list(footer.findall("w:p", _NS)):
        if para is page_para:
            continue
        if not "".join(para.itertext()).strip():
            footer.remove(para)
        else:
            _set_compact_footer_ppr(E, para)

    if page_para is not None:
        for child in list(page_para):
            if child.tag != _q("pPr"):
                page_para.remove(child)
        _set_compact_footer_ppr(E, page_para)

        def add_text(txt: str) -> None:
            run = E.SubElement(page_para, _q("r"))
            rpr = E.SubElement(run, _q("rPr"))
            E.SubElement(
                rpr,
                _q("rFonts"),
                {_q("ascii"): "宋体", _q("hAnsi"): "宋体", _q("eastAsia"): "宋体", _q("cs"): "宋体"},
            )
            E.SubElement(rpr, _q("sz"), {_q("val"): "18"})
            E.SubElement(rpr, _q("szCs"), {_q("val"): "18"})
            t = E.SubElement(run, _q("t"))
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            t.text = txt

        add_text(f"{rpt_num}    第 ")
        E.SubElement(E.SubElement(page_para, _q("r")), _q("fldChar"), {_q("fldCharType"): "begin"})
        E.SubElement(E.SubElement(page_para, _q("r")), _q("instrText")).text = " PAGE "
        E.SubElement(E.SubElement(page_para, _q("r")), _q("fldChar"), {_q("fldCharType"): "end"})
        add_text(" 页 / 共 ")
        E.SubElement(E.SubElement(page_para, _q("r")), _q("fldChar"), {_q("fldCharType"): "begin"})
        E.SubElement(E.SubElement(page_para, _q("r")), _q("instrText")).text = " NUMPAGES "
        E.SubElement(E.SubElement(page_para, _q("r")), _q("fldChar"), {_q("fldCharType"): "end"})
        add_text(" 页")
    return E.tostring(footer, xml_declaration=True, encoding="UTF-8", standalone=True)


def make_docx(
    project: Dict[str, Any],
    final: bool = False,
    stats_data: Optional[Dict[str, Any]] = None,
    config: Optional[Dict[str, Any]] = None,
    storage_root: Optional[Path] = None,
) -> bytes:
    """基于脱敏瘦身模板生成 Word (.docx) 检测报告字节流。"""
    from lxml import etree as E  # type: ignore[attr-defined]
    from . import project_store as PS

    cfg = config if config is not None else load_report_config()
    org_header = str(cfg.get("org_header") or "").strip()
    footer_copyright = str(cfg.get("footer_copyright") or "").strip()
    template_path = get_resource_dir() / "report_template.docx"
    computed_stats = stats_data if stats_data is not None else PS.compute_stats(project)
    blocks = FS.apply_edits(project, CT.build(project, final, computed_stats, editing=False))

    with zipfile.ZipFile(template_path, "r") as zin:
        tree = E.fromstring(zin.read("word/document.xml"))
        body = tree.find("w:body", _NS)
        sect = body.find("w:sectPr", _NS)
        sect_copy = copy.deepcopy(sect) if sect is not None else None
        for child in list(body):
            body.remove(child)

        images: List[Tuple[str, str, bytes]] = []
        idx = 0
        while idx < len(blocks):
            b = blocks[idx]
            if b["kind"] == "figure" and b.get("pair_next"):
                grid = E.Element(_q("tbl"))
                pr = E.SubElement(grid, _q("tblPr"))
                E.SubElement(pr, _q("tblW"), {_q("w"): "8300", _q("type"): "dxa"})
                borders = E.SubElement(pr, _q("tblBorders"))
                for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                    E.SubElement(borders, _q(edge), {_q("val"): "nil"})
                cols = E.SubElement(grid, _q("tblGrid"))
                for _ in range(2):
                    E.SubElement(cols, _q("gridCol"), {_q("w"): "4150"})
                tr = E.SubElement(grid, _q("tr"))
                E.SubElement(E.SubElement(tr, _q("trPr")), _q("cantSplit"))
                for item in blocks[idx : idx + 2]:
                    cell = E.SubElement(tr, _q("tc"))
                    cp = E.SubElement(cell, _q("tcPr"))
                    E.SubElement(cp, _q("tcW"), {_q("w"): "4150", _q("type"): "dxa"})
                    E.SubElement(cp, _q("vAlign"), {_q("val"): "top"})
                    for node in _build_figure_nodes(E, project, item, True, images, storage_root):
                        cell.append(node)
                body.append(grid)
                idx += 1
            elif b["kind"] == "figure":
                for node in _build_figure_nodes(E, project, b, False, images, storage_root):
                    body.append(node)
            elif b["kind"] == "p":
                node = _build_pnode(E, str(b["text"]), str(b["role"]))
                if b.get("keep_next"):
                    E.SubElement(node.find("w:pPr", _NS), _q("keepNext"))
                body.append(node)
            else:
                body.append(_build_tnode(E, b))
            idx += 1

        if sect_copy is not None:
            body.append(sect_copy)

        settings = E.fromstring(zin.read("word/settings.xml"))
        uf = settings.find("w:updateFields", _NS)
        if uf is None:
            uf = E.SubElement(settings, _q("updateFields"))
        uf.set(_q("val"), "true")

        rels = E.fromstring(zin.read("word/_rels/document.xml.rels"))
        for rid, target, _ in images:
            E.SubElement(
                rels,
                "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship",
                Id=rid,
                Target=target,
                Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            )
        content_types = E.fromstring(zin.read("[Content_Types].xml"))
        if images and not any(x.get("Extension") == "jpg" for x in content_types):
            E.SubElement(
                content_types,
                "{http://schemas.openxmlformats.org/package/2006/content-types}Default",
                Extension="jpg",
                ContentType="image/jpeg",
            )

        rpt_num = CT.report_number(project)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for part in zin.infolist():
                name = part.filename
                if name == "word/document.xml":
                    payload = E.tostring(tree, xml_declaration=True, encoding="UTF-8", standalone=True)
                elif name == "word/settings.xml":
                    payload = E.tostring(settings, xml_declaration=True, encoding="UTF-8", standalone=True)
                elif name == "word/_rels/document.xml.rels":
                    payload = E.tostring(rels, xml_declaration=True, encoding="UTF-8", standalone=True)
                elif name == "[Content_Types].xml" and images:
                    payload = E.tostring(content_types, xml_declaration=True, encoding="UTF-8", standalone=True)
                elif re.fullmatch(r"word/header\d+\.xml", name):
                    raw_h = zin.read(name).decode("utf-8").replace("{{ORG_HEADER}}", org_header)
                    payload = raw_h.encode("utf-8")
                elif re.fullmatch(r"word/footer\d+\.xml", name):
                    payload = _rewrite_footer(E, zin.read(name), rpt_num, footer_copyright)
                else:
                    payload = zin.read(name)
                zout.writestr(name, payload)
            for _, target, data in images:
                zout.writestr(f"word/{target}", data)
        return buf.getvalue()
