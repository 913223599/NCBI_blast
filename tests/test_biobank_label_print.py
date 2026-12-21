# -*- coding: utf-8 -*-
"""
斑马标签打印系统与菌毒种保藏入库打通后端全套离线单元测试。
"""
from __future__ import annotations

import datetime
import io
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.backend.routes import biobank_label_print as label_route
from src.backend.services.biobank.label_print.batch_processor import BatchProcessor, CheckpointManager
from src.backend.services.biobank.label_print.biobank_adapter import (
    ZebraLabelPrinterAdapter,
    preservation_payload_to_label_records,
    split_species_cn_latin,
    strain_records_to_label_records,
)
from src.backend.services.biobank.label_print.config import LabelSpec
from src.backend.services.biobank.label_print.dll_loader import get_datamatrix_encoder
from src.backend.services.biobank.label_print.layout_engine import LayoutEngine
from src.backend.services.biobank.label_print.printer_service import PrinterService
from src.backend.services.biobank.label_print.rasterizer import (
    _generate_datamatrix_image,
    image_to_zpl_gfa,
    render_single_label_image,
)
from src.backend.services.biobank.label_print.service import LabelPrintService
from src.backend.services.biobank.label_print.templates import (
    BUILTIN_TEMPLATES,
    TemplateManager,
    interpolate_label_text,
    render_template_elements,
)
from src.backend.services.biobank.label_print.zpl_builder import ZplBuilder
from src.backend.services.biobank.preservation_service import PreservationService
from src.backend.strain_db import StrainDBManager

pytestmark = pytest.mark.offline


def test_label_spec_calculations_and_aliases():
    spec_30x15 = LabelSpec(
        dpi=203,
        dpmm=8.0,
        single_width_mm=30.0,
        single_height_mm=15.0,
        col_gap_mm=2.0,
        row_gap_mm=2.0,
    )
    assert spec_30x15.single_width_dots == 240
    assert spec_30x15.single_height_dots == 120
    assert spec_30x15.col_gap_dots == 16
    assert spec_30x15.row_gap_dots == 16
    assert spec_30x15.total_width_dots == 496
    assert spec_30x15.col2_x_offset_dots == 256

    spec_alias = LabelSpec.model_validate(
        {
            "width_mm": 35.0,
            "height_mm": 13.0,
            "columns": 2,
            "col_gap_mm": 3.0,
            "offsetX": 10,
            "offsetY": 5,
        }
    )
    assert spec_alias.single_width_dots == 280
    assert spec_alias.single_height_dots == 104
    assert spec_alias.col2_x_offset_dots == 304
    assert spec_alias.offset_x_dots == 10
    assert spec_alias.offset_y_dots == 5


def test_layout_engine_copy_modes_and_pairing():
    items = [{"id": "A"}, {"id": "B"}, {"id": "C"}]

    item_first = LayoutEngine.expand_items_with_copies(items[:2], copies=3, repeat_mode="item_first")
    assert [x["id"] for x in item_first] == ["A", "A", "A", "B", "B", "B"]

    set_first = LayoutEngine.expand_items_with_copies(items, copies=2, repeat_mode="set_first")
    assert [x["id"] for x in set_first] == ["A", "B", "C", "A", "B", "C"]

    seq_pairs = LayoutEngine.pair_items_sequential(items, mode="dual_sequential")
    assert seq_pairs == [({"id": "A"}, {"id": "B"}), ({"id": "C"}, None)]

    dup_pairs = LayoutEngine.pair_items_sequential(items[:2], mode="dual_duplicate")
    assert dup_pairs == [({"id": "A"}, {"id": "A"}), ({"id": "B"}, {"id": "B"})]

    left_pairs = LayoutEngine.pair_items_sequential(items[:2], mode="left_only")
    assert left_pairs == [({"id": "A"}, None), ({"id": "B"}, None)]

    right_pairs = LayoutEngine.pair_items_sequential(items[:2], mode="right_only")
    assert right_pairs == [(None, {"id": "A"}), (None, {"id": "B"})]


def test_rasterizer_gfa_rects_circles_hidden_and_invert_text():
    from PIL import Image

    blank = Image.new("1", (240, 120), 1)
    gfa = image_to_zpl_gfa(blank)
    assert gfa.startswith("^GFA,3600,3600,30,")

    elements = [
        {"type": "rect", "x": 10, "y": 10, "w": 60, "h": 40, "thickness": 2, "corner_radius": 8, "filled": False},
        {"type": "rect", "x": 10, "y": 55, "w": 30, "h": 15, "filled": True},
        {"type": "circle", "cx": 150, "cy": 40, "r": 25, "thickness": 2, "dashed": True, "filled": False},
        {"type": "text", "x": 150, "y": 75, "size": 12, "content": "OK", "align": "center", "invert": True},
        {"type": "rect", "x": 180, "y": 10, "w": 20, "h": 20, "filled": True, "hidden": True},
    ]
    img = render_single_label_image(240, 120, elements)
    assert img.mode == "1"
    assert img.size == (240, 120)
    # 圆角外顶点 (10, 10) 应被削圆呈白色 (255)，而平直边缘 (35, 10) 为黑色 (0)
    assert img.getpixel((10, 10)) == 255
    assert img.getpixel((35, 10)) == 0
    # 实心矩形区域内部为黑色
    assert img.getpixel((20, 62)) == 0
    # 隐藏矩形区域保持白色
    assert img.getpixel((190, 20)) == 255


def test_datamatrix_encode_decode_and_2ml_template():
    encoder, _err = get_datamatrix_encoder()
    if encoder is None:
        pytest.skip("pylibdmtx 运行时不可用，跳过 DataMatrix 解码验证")

    from pylibdmtx.pylibdmtx import decode  # type: ignore[import-untyped]

    for rot in (0, 90, 180, 270):
        dm_img = _generate_datamatrix_image("HJBV0001", target_size=50, rotation=rot)
        assert dm_img is not None
        assert dm_img.size == (50, 50)
        decoded = decode(dm_img.convert("L"))
        assert decoded and decoded[0].data.decode("utf-8") == "HJBV0001"

    for tpl_id in ("cryovial_2ml_dm", "phage_cryovial_2ml_dm"):
        tpl = BUILTIN_TEMPLATES[tpl_id]
        fields_by_key = {f["key"]: f for f in tpl["fields"]}
        assert fields_by_key["passage"]["label"] == "代数"
        assert fields_by_key["passage"]["default"] == "P1"
        assert fields_by_key["tube_order"]["label"] == "管序"
        assert fields_by_key["tube_order"]["default"] == "1/3"

        rect_el = next(el for el in tpl["elements"] if el.get("type") == "rect")
        assert rect_el["x"] == 7
        assert rect_el["x"] == 240 - (int(rect_el["x"]) + int(rect_el["w"]))

        passage_el = next(el for el in tpl["elements"] if el.get("content") == "{passage}")
        assert passage_el["align"] == "right"
        assert passage_el["x"] == 227

        tube_el = next(el for el in tpl["elements"] if el.get("content") == "{tube_order}")
        dm_ref = next(el for el in tpl["elements"] if el.get("type") == "datamatrix")
        loc_el = next(el for el in tpl["elements"] if "{location}" in str(el.get("content") or ""))
        assert tube_el["invert"] is True
        assert int(tube_el["x"]) < int(dm_ref["x"])
        assert int(tube_el["y"]) >= int(dm_ref["y"])
        assert abs(int(tube_el["y"]) - int(loc_el["y"])) <= 2

    rendered = render_template_elements(
        "cryovial_2ml_dm",
        {
            "name": "溶藻弧菌",
            "latin_name": "Vibrio alginolyticus",
            "passage": "P1",
            "tube_order": "1/3",
            "location": "HJBV-AA-01",
            "date": "2026-12-02",
            "vial_id": "HJBV0001",
        },
    )
    img = render_single_label_image(240, 120, rendered)
    dm_el = next(el for el in rendered if el["type"] == "datamatrix")
    dm_crop = img.crop(
        (
            int(dm_el["x"]),
            int(dm_el["y"]),
            int(dm_el["x"]) + int(dm_el["size"]),
            int(dm_el["y"]) + int(dm_el["size"]),
        )
    ).convert("L")
    decoded_tpl = decode(dm_crop)
    assert decoded_tpl and decoded_tpl[0].data.decode("utf-8") == "HJBV0001"


def test_zpl_builder_native_and_dual_raster():
    spec = LabelSpec(
        single_width_mm=35.0,
        single_height_mm=13.0,
        columns=2,
        col_gap_mm=3.0,
        offset_x_dots=10,
        offset_y_dots=5,
    )
    builder = ZplBuilder(spec)

    zpl_native = builder.build_dual_column_native(
        [
            {"type": "rect", "x": 5, "y": 5, "w": 100, "h": 50, "thickness": 2, "corner_radius": 10},
            {"type": "datamatrix", "x": 180, "y": 60, "size": 48, "content": "HJBV0001", "rotation": 90},
            {"type": "circle", "cx": 235, "cy": 52, "r": 38, "thickness": 1},
        ],
        [{"type": "text", "x": 10, "y": 10, "content": "Right"}],
    )
    assert "^PW584" in zpl_native
    assert "^GB100,50,2,B,3^FS" in zpl_native
    assert "^BXR," in zpl_native
    assert "^FO207,19^GC76,1,B^FS" in zpl_native
    assert "^FO324,15" in zpl_native

    left_elems = render_template_elements(
        "cryovial_2ml_dm",
        {
            "vial_id": "HJBV0001",
            "name": "弧菌",
            "latin_name": "Vibrio",
            "location": "HJBV-AA-01",
            "date": "2026-12-02",
            "passage": "P1",
            "tube_order": "1/3",
        },
    )
    right_elems = render_template_elements(
        "cryovial_2ml_dm",
        {
            "vial_id": "HJBV0001",
            "name": "弧菌",
            "latin_name": "Vibrio",
            "location": "HJBV-AA-02",
            "date": "2026-12-02",
            "passage": "P1",
            "tube_order": "2/3",
        },
    )
    zpl_raster = builder.build_dual_column_raster(left_elems, right_elems)
    assert zpl_raster.count("^GFA,") == 2
    assert "^FO10,5" in zpl_raster
    assert "^FO314,5" in zpl_raster


def test_template_manager_crud_macros_and_path_traversal(tmp_path: Path):
    custom_dir = tmp_path / "templates"
    saved = TemplateManager.save_custom_template(
        {
            "id": "custom_bio_01",
            "name": "自定义菌管模板",
            "fields": [{"key": "name", "label": "名称", "default": "E. coli"}],
            "elements": [{"type": "text", "x": 10, "y": 10, "size": 14, "content": "{name} {date:+1d}"}],
        },
        custom_dir=custom_dir,
    )
    assert saved["id"] == "custom_bio_01"
    assert saved["is_custom"] is True

    fetched = TemplateManager.get_template("custom_bio_01", custom_dir=custom_dir)
    assert fetched is not None and fetched["name"] == "自定义菌管模板"
    assert any(t["id"] == "custom_bio_01" for t in TemplateManager.get_all_templates(custom_dir=custom_dir))

    # 日期宏与可选空占位符消隐检查
    tomorrow = (datetime.datetime.now() + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    interpolated = interpolate_label_text("{name} {date:+1d} {inspector} {passage} {tube_order}", {"name": "Vibrio"})
    assert f"Vibrio {tomorrow} QC-01  " == interpolated

    # 路径穿越防护
    with pytest.raises(ValueError):
        TemplateManager.save_custom_template({"id": "../evil", "name": "x"}, custom_dir=custom_dir)
    assert TemplateManager.delete_custom_template("cryovial_2ml_dm", custom_dir=custom_dir) is False
    assert TemplateManager.delete_custom_template("custom_bio_01", custom_dir=custom_dir) is True


def test_template_manager_sample_excel_export_and_parse(tmp_path: Path):
    openpyxl = pytest.importorskip("openpyxl")
    custom_dir = tmp_path / "templates"
    xls_bytes = TemplateManager.generate_sample_excel_bytes("cryovial_2ml_dm", custom_dir=custom_dir)
    wb = openpyxl.load_workbook(io.BytesIO(xls_bytes), read_only=True, data_only=True)
    try:
        ws = wb.active
        assert ws is not None
        assert ws.title == "标签数据导入"
        sheet_rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    assert len(sheet_rows) == 6
    headers = [str(cell) for cell in sheet_rows[0]]
    assert "vial_id" in headers
    assert "location" in headers
    assert "passage" in headers
    assert "tube_order" in headers
    passage_idx = headers.index("passage")
    tube_order_idx = headers.index("tube_order")
    assert [str(r[passage_idx]) for r in sheet_rows[1:]] == ["P1", "P2", "P3", "P4", "P5"]
    assert [str(r[tube_order_idx]) for r in sheet_rows[1:]] == ["1/5", "2/5", "3/5", "4/5", "5/5"]

    xlsx_sample_path = tmp_path / "sample_import.xlsx"
    xlsx_sample_path.write_bytes(xls_bytes)
    parsed_xlsx = BatchProcessor.parse_file_to_records(xlsx_sample_path)
    assert len(parsed_xlsx) == 5
    assert parsed_xlsx[0]["vial_id"] == "HJBV0001"
    assert parsed_xlsx[4]["vial_id"] == "HJBV0005"


def test_batch_processor_csv_and_checkpoint(tmp_path: Path):
    csv_path = tmp_path / "batch.csv"
    csv_path.write_text(
        "name,vial_id,location\n溶藻弧菌,HJBV0001,HJBV-AA-01\n,,\n,,\n",
        encoding="utf-8-sig",
    )
    rows = BatchProcessor.parse_file_to_records(csv_path)
    assert len(rows) == 3
    assert rows[1]["name"] == "溶藻弧菌"
    assert rows[1]["vial_id"] == "HJBV0002"
    assert rows[2]["vial_id"] == "HJBV0003"

    ckpt = CheckpointManager(task_id="test_ckpt_01", checkpoint_dir=tmp_path / "checkpoints")
    ckpt.init_task(total_items=4, chunk_size=2, template_id="cryovial_2ml_dm")
    ckpt.save_chunk(0, [{"left": rows[0], "right": rows[1]}])
    loaded = ckpt.read_chunk(0)
    assert loaded is not None and loaded[0]["left"]["vial_id"] == "HJBV0001"


def test_biobank_adapter_preservation_and_strain_records():
    cn, latin = split_species_cn_latin("维氏气单胞菌 (Aeromonas veronii)")
    assert cn == "维氏气单胞菌"
    assert latin == "Aeromonas veronii"

    payload = {
        "schema_version": "biobank.label_print.v1",
        "batch_id": "pres_test_01",
        "source_module": "blast",
        "print_status": "pending",
        "jobs": [
            {
                "sample_code": "HJBV0001",
                "source_flag": "-",
                "species_cn": "溶藻弧菌",
                "species_latin": "Vibrio alginolyticus",
                "box_id": "HJBV-AA",
                "position": "HJBV-AA-01~03",
                "tube_slots": ["01", "02", "03"],
                "tube_count": 3,
                "storage_date": "2026-12-02",
                "original_code": "S-01",
            }
        ],
    }
    expanded = preservation_payload_to_label_records(payload, expand_tubes=True)
    assert len(expanded) == 3
    assert [r["location"] for r in expanded] == ["HJBV-AA-01", "HJBV-AA-02", "HJBV-AA-03"]
    assert [r["passage"] for r in expanded] == ["", "", ""]
    assert [r["tube_order"] for r in expanded] == ["1/3", "2/3", "3/3"]
    assert all(r["vial_id"] == "HJBV0001" for r in expanded)

    single = preservation_payload_to_label_records(payload, expand_tubes=False)
    assert len(single) == 1
    assert single[0]["location"] == "HJBV-AA-01~03"
    assert single[0]["passage"] == ""
    assert single[0]["tube_order"] == "3支"

    payload_with_passage = {
        **payload,
        "jobs": [{**payload["jobs"][0], "passage": "1"}],
    }
    expanded_with_passage = preservation_payload_to_label_records(payload_with_passage, expand_tubes=True)
    assert [r["passage"] for r in expanded_with_passage] == ["P1", "P1", "P1"]
    assert [r["tube_order"] for r in expanded_with_passage] == ["1/3", "2/3", "3/3"]

    adapter = ZebraLabelPrinterAdapter()
    receipt = adapter.enqueue_print_job(payload)
    assert receipt["ok"] is True
    assert receipt["adapter"] == "zebra_integrated"
    assert receipt["label_count"] == 3

    strain_rows = [
        {
            "id": "rec_1",
            "sample_code": "HJBV0009",
            "species": "哈维氏弧菌 Vibrio harveyi",
            "strain": "ORG-9",
            "position": "HJBV-AA-25~27",
            "collection_date": "2026-12-02",
            "code_passage": 2,
            "metadata": '{"boxCode":"HJBV-AA","tubeSlots":["25","26","27"]}',
        },
        {
            "id": "rec_2",
            "sample_code": "HJBV0010",
            "species": "溶藻弧菌 Vibrio alginolyticus",
            "strain": "ORG-10",
            "position": "HJBV-AA-28",
            "collection_date": "2026-12-02",
            "code_passage": 0,
            "metadata": '{"boxCode":"HJBV-AA","tubeSlots":["28"],"passageNumber":"p3"}',
        },
        {
            "id": "rec_3",
            "sample_code": "HJBV0011",
            "species": "副溶血弧菌 Vibrio parahaemolyticus",
            "strain": "ORG-11",
            "position": "HJBV-AA-29",
            "collection_date": "2026-12-02",
            "code_passage": 0,
            "metadata": '{"boxCode":"HJBV-AA","tubeSlots":["29"]}',
        },
    ]
    mapped = strain_records_to_label_records(strain_rows, expand_tubes=True)
    assert len(mapped) == 5
    assert mapped[0]["name"] == "哈维氏弧菌"
    assert mapped[0]["latin_name"] == "Vibrio harveyi"
    assert [r["passage"] for r in mapped[:3]] == ["P2", "P2", "P2"]
    assert [r["tube_order"] for r in mapped[:3]] == ["1/3", "2/3", "3/3"]
    assert mapped[2]["location"] == "HJBV-AA-27"
    assert mapped[3]["passage"] == "P3"
    assert mapped[3]["tube_order"] == "1/1"
    assert mapped[4]["passage"] == ""
    assert mapped[4]["tube_order"] == "1/1"


def test_label_print_routes_end_to_end_with_preservation_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "strain_test.db"
    StrainDBManager(db_path).cleanup()
    pres_svc = PreservationService(db_path=db_path, default_write_mode="local_fallback")
    plan_res = pres_svc.plan_preservation(
        [
            {
                "species_cn": "溶藻弧菌",
                "species_latin": "Vibrio alginolyticus",
                "genus_code": "HJBV",
                "original_code": "V-01",
                "country": "山东青岛",
                "source": "养殖海水",
                "host": "凡纳滨对虾",
                "passage": "P1",
                "storage_date": "2026-12-02",
            }
        ],
        connector_id=None,
        refresh_remote=False,
    )
    commit_res = pres_svc.commit_preservation(
        {
            "connector_id": None,
            "sync_to_remote": False,
            "source_module": "manual",
            "items": plan_res["items"],
        }
    )
    batch_id = commit_res["batch"]["id"]
    record_id = commit_res["items"][0]["record_id"]

    test_svc = LabelPrintService(
        db_path=db_path,
        custom_templates_dir=tmp_path / "templates",
        checkpoint_dir=tmp_path / "checkpoints",
    )
    monkeypatch.setattr(label_route, "_get_service", lambda: test_svc)
    monkeypatch.setattr(
        PrinterService,
        "send_raw_zpl",
        classmethod(
            lambda cls, printer_name, zpl_data, doc_name="Job": {
                "success": True,
                "simulated": True,
                "message": f"模拟下发成功 ({doc_name})",
                "bytes_sent": len(zpl_data),
            }
        ),
    )

    api_app = FastAPI()
    api_app.include_router(label_route.router)
    client = TestClient(api_app)

    tpl_res = client.get("/api/biobank/label-print/templates")
    assert tpl_res.status_code == 200
    assert any(t["id"] == "cryovial_2ml_dm" for t in tpl_res.json()["data"])
    assert set(BUILTIN_TEMPLATES.keys()) <= {t["id"] for t in tpl_res.json()["data"]}

    preview_res = client.post(
        "/api/biobank/label-print/preview/render",
        json={
            "template_id": "cryovial_2ml_dm",
            "left_data": {"name": "溶藻弧菌", "vial_id": "HJBV0001", "location": "HJBV-AA-01"},
        },
    )
    assert preview_res.status_code == 200
    assert preview_res.json()["left_image"].startswith("data:image/png;base64,")

    from_batch = client.get(f"/api/biobank/label-print/from-preservation-batch/{batch_id}?expand_tubes=true")
    assert from_batch.status_code == 200
    records = from_batch.json()["records"]
    assert len(records) == 3

    from_strains = client.post(
        "/api/biobank/label-print/from-strains",
        json={"record_ids": [record_id], "expand_tubes": True},
    )
    assert from_strains.status_code == 200
    assert len(from_strains.json()["records"]) == 3

    print_res = client.post(
        "/api/biobank/label-print/print/batch-records",
        json={
            "printer_name": PrinterService.VIRTUAL_PRINTER_NAME,
            "template_id": "cryovial_2ml_dm",
            "records": records,
            "copies": 1,
            "repeat_mode": "item_first",
            "mode": "dual_sequential",
            "preservation_batch_id": batch_id,
        },
    )
    assert print_res.status_code == 200
    body = print_res.json()
    assert body["status"] == "success"
    assert body["total_labels"] == 3
    assert body["preservation_batch_marked"] is True

    updated_batch = pres_svc.get_batch(batch_id)
    assert updated_batch["batch"]["print_status"] == "printed"
    assert all(it["print_status"] == "printed" for it in updated_batch["items"])


def test_phage_label_print_template_adapter_and_placeholder_cleanup():
    """验证噬菌体专用模板、纯英文物种不重复、宿主/效价提取以及空占位符自动消隐。"""
    assert "phage_cryovial_2ml_dm" in BUILTIN_TEMPLATES

    # 1. 纯英文物种名不应重复返回 (raw, raw)
    cn_en, lat_en = split_species_cn_latin("Vibrio phage vB_VpaP_1")
    assert cn_en == "Vibrio phage vB_VpaP_1"
    assert lat_en == ""

    # 2. 保藏载荷映射应携带噬菌体宿主、效价、原编号与副标题
    payload = {
        "schema_version": "biobank.label_print.v1",
        "batch_id": "pres_phage_01",
        "source_module": "manual",
        "print_status": "pending",
        "jobs": [
            {
                "sample_code": "HJPV0001",
                "sample_type": "Phage",
                "source_flag": "-",
                "species_cn": "副溶血弧菌噬菌体",
                "species_latin": "",
                "box_id": "HJPV-AA",
                "position": "HJPV-AA-01~03",
                "tube_slots": ["01", "02", "03"],
                "tube_count": 3,
                "storage_date": "2026-12-02",
                "original_code": "HP-01",
                "phage_original_code": "HP-01",
                "host": "HJBV0008",
                "initial_host_code": "HJBV0001",
                "optimal_host_code": "HJBV0008",
                "max_titer": "2e10",
                "lifestyle": "烈性",
                "storage_medium": "SM缓冲液",
            }
        ],
    }
    expanded_payload = preservation_payload_to_label_records(payload, expand_tubes=True)
    assert len(expanded_payload) == 3
    assert expanded_payload[0]["sample_type"] == "Phage"
    assert expanded_payload[0]["host"] == "HJBV0008"
    assert expanded_payload[0]["titer"] == "2E+10"
    assert expanded_payload[0]["phage_original_code"] == "HP-01"
    assert "HJBV0008" in expanded_payload[0]["subtitle"]
    assert expanded_payload[0]["latin_name"] != ""

    # 3. 台账 records 行映射应兜底 phageOriginalCode 并读取 host/titer（科学计数法格式化）
    strain_rows = [
        {
            "id": "rec_phage_1",
            "sample_type": "Phage",
            "sample_code": "HJPV0002",
            "species": "Vibrio phage vB_VpaP_2",
            "strain": "",
            "host": "HJBV0005",
            "position": "HJPV-AA-04~06",
            "collection_date": "2026-12-02",
            "metadata": '{"phageOriginalCode":"HP-02","optimalHostCode":"HJBV0005","maxTiter":"1e9","storageMedium":"4℃ SM"}',
        },
        {
            "id": "rec_phage_2",
            "sample_type": "Phage",
            "sample_code": "HJPV0003",
            "species": "Vibrio phage vB_VpaP_3",
            "strain": "",
            "host": "HJBV0006",
            "position": "HJPV-AA-07~09",
            "collection_date": "2026-12-02",
            "metadata": '{"potency":"8800000000"}',
        },
    ]
    mapped_rows = strain_records_to_label_records(strain_rows, expand_tubes=True)
    assert len(mapped_rows) == 6
    assert mapped_rows[0]["name"] == "Vibrio phage vB_VpaP_2"
    assert mapped_rows[0]["original_code"] == "HP-02"
    assert mapped_rows[0]["host"] == "HJBV0005"
    assert mapped_rows[0]["titer"] == "1E+9"
    assert mapped_rows[0]["storage_medium"] == "4℃ SM"
    assert mapped_rows[3]["titer"] == "8.8E+9"

    from src.backend.services.biobank.label_print.biobank_adapter import format_titer_scientific

    assert format_titer_scientific("8.8x10^9") == "8.8E+9"
    assert format_titer_scientific("382000000000") == "3.82E+11"
    assert format_titer_scientific("5000") == "5000"

    # 4. 空值或缺失已知占位符不得保留字面量花括号
    assert interpolate_label_text("H:{host} T:{titer}", {"host": "", "titer": None}) == "H: T:"
    assert interpolate_label_text("H:{host} T:{titer}", {}) == "H: T:"

    # 5. 使用 phage_cryovial_2ml_dm 光栅化与 ZPL 编译成功
    rendered = render_template_elements("phage_cryovial_2ml_dm", mapped_rows[0])
    img = render_single_label_image(240, 120, rendered)
    assert img.size == (240, 120)
    zpl = ZplBuilder(LabelSpec()).build_dual_column_raster(rendered, rendered)
    assert zpl.count("^GFA,") == 2


def test_label_latin_name_enrichment_from_dictionary_and_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证标签打印通过词典库反向检索中文种名对应的拉丁学名，并支持批量路由接口与降级。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.backend.routes import biobank_label_print as lp_route
    from src.backend.services.biobank.label_print.biobank_adapter import (
        enrich_label_records_latin_names,
        resolve_species_latin_from_dictionary,
    )
    from src.backend.services.biobank.label_print.service import LabelPrintService

    sample_dict_hits = {
        "溶藻弧菌": [
            {"english": "Vibrio alginolyticus", "chinese": "溶藻弧菌", "match_type": "exact"},
            {"english": "Vibrio alginolyticus VEN phage", "chinese": "溶藻弧菌VEN噬菌体", "match_type": "prefix"},
        ],
        "沙门氏菌": [
            {"english": "Salmonella", "chinese": "沙门氏菌属", "match_type": "prefix"},
            {"english": "Salmonella phage", "chinese": "沙门氏菌噬菌体", "match_type": "prefix"},
        ],
        "模糊干扰菌": [
            {"english": "Noise Bacterium phage", "chinese": "某某模糊干扰菌群", "match_type": "contains"},
        ],
    }

    def fake_lookup(query: str) -> list[dict[str, str]]:
        return sample_dict_hits.get(query, [])

    assert resolve_species_latin_from_dictionary("溶藻弧菌", lookup_fn=fake_lookup) == "Vibrio alginolyticus"
    assert resolve_species_latin_from_dictionary("沙门氏菌", lookup_fn=fake_lookup) == "Salmonella"
    assert resolve_species_latin_from_dictionary("模糊干扰菌", lookup_fn=fake_lookup) == ""
    assert resolve_species_latin_from_dictionary("未知未收录菌", lookup_fn=fake_lookup) == ""
    assert resolve_species_latin_from_dictionary("溶藻弧菌", lookup_fn=lambda _q: (_ for _ in ()).throw(RuntimeError("db down"))) == ""

    raw_rows = [
        {"id": "1", "sample_code": "HJBV0052", "sample_type": "Bacteria", "species": "溶藻弧菌", "position": "HJBV-AB-55"},
        {"id": "2", "sample_code": "SMBS0001", "sample_type": "Bacteria", "species": "沙门氏菌", "position": "SMBS-AA-01"},
        {"id": "3", "sample_code": "HJBV0053", "sample_type": "Bacteria", "species": "副溶血弧菌 (Vibrio parahaemolyticus)", "position": "HJBV-AB-56"},
        {"id": "4", "sample_code": "HJPV0001", "sample_type": "Phage", "species": "溶藻弧菌噬菌体", "position": "HJPV-AA-01"},
    ]
    mapped = strain_records_to_label_records(raw_rows, expand_tubes=False, auto_resolve_latin=False)
    enriched = enrich_label_records_latin_names(mapped, lookup_fn=fake_lookup)
    assert enriched[0]["latin_name"] == "Vibrio alginolyticus"
    assert enriched[1]["latin_name"] == "Salmonella"
    assert enriched[2]["latin_name"] == "Vibrio parahaemolyticus"  # 已有学名不得覆盖
    assert enriched[3]["latin_name"] == ""  # 噬菌体不误套细菌词典

    svc = LabelPrintService(custom_templates_dir=tmp_path / "tpls")
    monkeypatch.setattr(lp_route, "_get_service", lambda: svc)
    monkeypatch.setattr(
        "src.backend.services.biobank.label_print.biobank_adapter._default_dictionary_reverse_lookup",
        fake_lookup,
    )

    app = FastAPI()
    app.include_router(lp_route.router)
    client = TestClient(app)

    resp = client.post(
        "/api/biobank/label-print/resolve-latin-names",
        json={"names": ["溶藻弧菌", "溶藻弧菌", "沙门氏菌", "模糊干扰菌", ""]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["mapping"] == {
        "溶藻弧菌": "Vibrio alginolyticus",
        "沙门氏菌": "Salmonella",
    }

