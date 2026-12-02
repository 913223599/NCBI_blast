# -*- coding: utf-8 -*-
"""
腾讯文档在线表格类数据库驱动与 XLSX 行号保真离线测试套件。
"""
from __future__ import annotations

import builtins
import io
import zipfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
from src.backend.services.biobank.connectors.tencent_docs_browser import (
    _parse_xlsx_bytes_xml_indexed,
    parse_xlsx_workbook_sheets,
    parse_xlsx_workbook_sheets_indexed,
)
from src.backend.services.biobank.strain_sheet_normalizer import (
    is_strain_inventory_sheet,
    merge_strain_workbook_sheets,
    normalize_strain_rows_detailed,
)
from src.backend.services.biobank.tencent_docs_sheet_db import (
    CellUpdate,
    TencentDocsSheetDBSession,
    _col_index_to_a1,
    _extract_cell_raw_and_formatted,
)

pytestmark = pytest.mark.offline


class _FakeSheetPage:
    """内存模拟腾讯文档 SpreadsheetApp 前端状态机，用于全离线 DB 契约验证。"""

    def __init__(self) -> None:
        self.sheets: Dict[str, Dict[str, Any]] = {
            "s_hjbv": {
                "sheet_id": "s_hjbv",
                "title": "HJBV",
                "index": 0,
                "row_count": 200,
                "col_count": 20,
                "cells": {(0, 0): "编号"},
            }
        }
        self.calls: List[str] = []

    def evaluate(self, js: str, arg: Any = None) -> Any:
        self.calls.append(js[:48].strip())
        arg = arg or {}
        if "getIsInitialized" in js:
            target = next((s for s in self.sheets.values() if s["title"] == arg.get("sheetName")), None)
            if target is None:
                return {"found": False}
            return {
                "found": True,
                "sheet_id": target["sheet_id"],
                "is_active": True,
                "initialized": True,
            }
        if "wm.getSheetList" in js:
            ordered = sorted(self.sheets.values(), key=lambda s: int(s["index"]))
            return [
                {
                    "sheet_id": s["sheet_id"],
                    "title": s["title"],
                    "index": s["index"],
                    "row_count": s["row_count"],
                    "col_count": s["col_count"],
                    "sheet_type": 1,
                    "hidden": False,
                }
                for s in ordered
            ]
        if "api.insertSheet" in js:
            sid = str(arg["sheetId"])
            self.sheets[sid] = {
                "sheet_id": sid,
                "title": str(arg["sheetName"]),
                "index": int(arg["sheetIndex"]),
                "row_count": int(arg["rowCount"]),
                "col_count": int(arg["colCount"]),
                "cells": {},
            }
            return {"ok": True, "sheet_id": sid, "index": int(arg["sheetIndex"])}
        if "api.renameSheet" in js:
            sid = str(arg["sheetId"])
            self.sheets[sid]["title"] = str(arg["newName"])
            return {"ok": True, "sheet_id": sid, "sheet_name": str(arg["newName"])}
        if "api.copySheet" in js:
            src = self.sheets[str(arg["sheetId"])]
            new_sid = str(arg["newSheetId"])
            self.sheets[new_sid] = {
                "sheet_id": new_sid,
                "title": str(arg["newSheetName"]),
                "index": len(self.sheets),
                "row_count": src["row_count"],
                "col_count": src["col_count"],
                "cells": dict(src["cells"]),
            }
            return {"ok": True, "new_sheet_id": new_sid}
        if "api.deleteSheet" in js:
            sid = str(arg["sheetId"])
            self.sheets.pop(sid, None)
            return {"ok": True, "deleted_sheet_id": sid}
        if "api.setRangeValue" in js and "rangeValues" in arg:
            sh = self.sheets[str(arg["sheetId"])]
            for item in arg["rangeValues"]:
                r, c, v = int(item["rowIndex"]), int(item["colIndex"]), item.get("userEnterValue")
                if v is None or v == "":
                    sh["cells"].pop((r, c), None)
                else:
                    sh["cells"][(r, c)] = v
            return {"ok": True, "updated_cells": len(arg["rangeValues"])}
        if "api.setSingleValue" in js:
            sh = self.sheets[str(arg["sheetId"])]
            sh["cells"][(int(arg["rowIndex"]), int(arg["colIndex"]))] = arg["userEnterValue"]
            return {"ok": True, "row": arg["rowIndex"], "col": arg["colIndex"]}
        if "api.clearContent" in js:
            sh = self.sheets[str(arg["sheetId"])]
            for r in range(int(arg["startRow"]), int(arg["endRow"]) + 1):
                for c in range(int(arg["startCol"]), int(arg["endCol"]) + 1):
                    sh["cells"].pop((r, c), None)
            return {"ok": True, "method": "clearContent"}
        if "api.insertCols" in js:
            sh = self.sheets[str(arg["sheetId"])]
            idx = int(arg["index"])
            cnt = int(arg["count"])
            shifted: Dict[tuple[int, int], Any] = {}
            for (r, c), v in sh["cells"].items():
                shifted[(r, c + cnt if c >= idx else c)] = v
            sh["cells"] = shifted
            sh["col_count"] += cnt
            return {"ok": True, "index": idx, "count": cnt}
        if "api.deleteCols" in js:
            sh = self.sheets[str(arg["sheetId"])]
            idx = int(arg["index"])
            cnt = int(arg["count"])
            shifted = {}
            for (r, c), v in sh["cells"].items():
                if idx <= c < idx + cnt:
                    continue
                shifted[(r, c - cnt if c >= idx + cnt else c)] = v
            sh["cells"] = shifted
            return {"ok": True, "index": idx, "count": cnt}
        if "api.insertRows" in js:
            sh = self.sheets[str(arg["sheetId"])]
            idx = int(arg["index"])
            cnt = int(arg["count"])
            shifted = {}
            for (r, c), v in sh["cells"].items():
                shifted[(r + cnt if r >= idx else r, c)] = v
            sh["cells"] = shifted
            return {"ok": True, "index": idx, "count": cnt}
        if "api.deleteRows" in js:
            sh = self.sheets[str(arg["sheetId"])]
            idx = int(arg["index"])
            cnt = int(arg["count"])
            shifted = {}
            for (r, c), v in sh["cells"].items():
                if idx <= r < idx + cnt:
                    continue
                shifted[(r - cnt if r >= idx + cnt else r, c)] = v
            sh["cells"] = shifted
            return {"ok": True, "index": idx, "count": cnt}
        if "maxNonEmptyRow" in js:
            target = next((s for s in self.sheets.values() if s["title"] == arg["sheetName"]), None)
            if target is None:
                return {"found": False}
            cells = target["cells"]
            if not cells:
                return {
                    "found": True,
                    "sheet_id": target["sheet_id"],
                    "row_count": target["row_count"],
                    "col_count": target["col_count"],
                    "raw_grid": [],
                    "formatted_grid": [],
                }
            max_r = max(r for r, _ in cells)
            max_c = max(c for _, c in cells)
            raw_grid = [
                [cells.get((r, c), "") for c in range(max_c + 1)]
                for r in range(max_r + 1)
            ]
            fmt_grid = [[str(v) if v != "" else "" for v in row] for row in raw_grid]
            return {
                "found": True,
                "sheet_id": target["sheet_id"],
                "row_count": target["row_count"],
                "col_count": target["col_count"],
                "raw_grid": raw_grid,
                "formatted_grid": fmt_grid,
            }
        raise AssertionError(f"未模拟的 JS 脚本: {js[:100]}")


def _build_synthetic_xlsx_bytes() -> bytes:
    """构建含空表、中间空行、`t="str"` 公式文本与前导零的轻量 OOXML 工作簿。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
                "</Types>"
            ),
        )
        zf.writestr(
            "_rels/.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                "</Relationships>"
            ),
        )
        zf.writestr(
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<sheets>"
                '<sheet name="BioStation_DB_Test" sheetId="1" r:id="rId1"/>'
                '<sheet name="EmptySheet" sheetId="2" r:id="rId2"/>'
                "</sheets>"
                "</workbook>"
            ),
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
                '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
                "</Relationships>"
            ),
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">'
                "<si><t>编号</t></si><si><t>物种</t></si><si><t>0001</t></si><si><t>副溶血弧菌</t></si>"
                "</sst>"
            ),
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                '<row r="4"><c r="A4" t="str"><v>CALC_OK</v></c><c r="B4"><v>42</v></c></row>'
                "</sheetData>"
                "</worksheet>"
            ),
        )
        zf.writestr(
            "xl/worksheets/sheet2.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData/>"
                "</worksheet>"
            ),
        )
    return buf.getvalue()


def test_whitelist_guard_blocks_non_test_sheets() -> None:
    fake_page = _FakeSheetPage()
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"BioStation_DB_Test"},
        page=fake_page,
    ) as db:
        sheets = db.list_sheets_live()
        assert len(sheets) == 1
        assert sheets[0]["title"] == "HJBV"

        calls_before = len(fake_page.calls)
        with pytest.raises(PermissionError):
            db.set_cell("HJBV", 0, 0, "forbidden")
        with pytest.raises(PermissionError):
            db.batch_set_cells("HJBV", [CellUpdate(row=0, col=0, value="forbidden")])
        with pytest.raises(PermissionError):
            db.insert_rows("HJBV", 1, 1)
        with pytest.raises(PermissionError):
            db.delete_rows("HJBV", 1, 1)
        with pytest.raises(PermissionError):
            db.insert_cols("HJBV", 1, 1)
        with pytest.raises(PermissionError):
            db.delete_cols("HJBV", 1, 1)
        with pytest.raises(PermissionError):
            db.clear_range("HJBV", 0, 1, 0, 1)
        with pytest.raises(PermissionError):
            db.rename_sheet("HJBV", "BioStation_DB_Test")
        with pytest.raises(PermissionError):
            db.delete_sheet("编码汇总")
        with pytest.raises(PermissionError):
            db.create_sheet("UnauthorizedSheet")

        # 确认拦截发生在进入浏览器执行之前（calls 零增长）
        assert len(fake_page.calls) == calls_before


def test_sheet_db_full_crud_and_ddl_workflow() -> None:
    fake_page = _FakeSheetPage()
    allowed = {"BioStation_DB_Test_Init", "BioStation_DB_Test", "BioStation_DB_Test_Copy"}
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names=allowed,
        page=fake_page,
    ) as db:
        res_create = db.create_sheet("BioStation_DB_Test_Init")
        assert res_create.ok is True
        assert db.read_sheet_live("BioStation_DB_Test_Init")["non_empty_rows"] == 0

        res_rename = db.rename_sheet("BioStation_DB_Test_Init", "BioStation_DB_Test")
        assert res_rename.ok is True

        db.batch_set_cells(
            "BioStation_DB_Test",
            [
                CellUpdate(row=0, col=0, value="id"),
                CellUpdate(row=0, col=1, value="species"),
                CellUpdate(row=0, col=2, value="count"),
            ],
        )
        res_append = db.append_rows(
            "BioStation_DB_Test",
            [
                ["0001", "Vibrio alginolyticus", "3"],
                ["0002", "Aeromonas hydrophila", "5"],
            ],
        )
        assert res_append.ok is True
        assert len(db.query_rows("BioStation_DB_Test")) == 2

        res_upd = db.update_row_by_key(
            "BioStation_DB_Test", "id", "0001", {"species": "Vibrio parahaemolyticus"}
        )
        assert res_upd.ok is True
        assert db.query_rows("BioStation_DB_Test", where={"id": "0001"})[0]["species"] == "Vibrio parahaemolyticus"

        # 插入列、验证右移后再删列复位
        assert db.insert_cols("BioStation_DB_Test", 1, 1).ok is True
        assert db.read_sheet_live("BioStation_DB_Test")["headers"][2] == "species"
        assert db.delete_cols("BioStation_DB_Test", 1, 1).ok is True
        assert db.read_sheet_live("BioStation_DB_Test")["headers"][1] == "species"

        # 插入行并按主键删行
        assert db.insert_rows("BioStation_DB_Test", 2, 1).ok is True
        db.batch_set_cells(
            "BioStation_DB_Test",
            [
                CellUpdate(row=2, col=0, value="0001B"),
                CellUpdate(row=2, col=1, value="Temp Strain"),
                CellUpdate(row=2, col=2, value="1"),
            ],
        )
        assert db.delete_row_by_key("BioStation_DB_Test", "id", "0001B").ok is True
        assert [r["id"] for r in db.query_rows("BioStation_DB_Test")] == ["0001", "0002"]

        # 复制并删除副本工作表
        assert db.copy_sheet("BioStation_DB_Test", "BioStation_DB_Test_Copy").ok is True
        assert any(s["title"] == "BioStation_DB_Test_Copy" for s in db.list_sheets_live())
        assert db.delete_sheet("BioStation_DB_Test_Copy").ok is True
        assert all(s["title"] != "BioStation_DB_Test_Copy" for s in db.list_sheets_live())


def test_parse_xlsx_empty_sheet_and_indexed_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    xlsx_bytes = _build_synthetic_xlsx_bytes()
    xlsx_path = tmp_path / "synthetic_db.xlsx"
    xlsx_path.write_bytes(xlsx_bytes)

    # 1) 纯 XML 路径校验真实行号与 t="str" 公式结果
    xml_indexed = _parse_xlsx_bytes_xml_indexed(xlsx_bytes, source_url="https://docs.qq.com/sheet/DExampleSheetId0001")
    assert len(xml_indexed) == 2
    meta1, ds1, row_nums1 = xml_indexed[0]
    assert meta1.title == "BioStation_DB_Test"
    assert ds1.headers == ["编号", "物种"]
    assert row_nums1 == [2, 4]
    assert ds1.rows == [["0001", "副溶血弧菌"], ["CALC_OK", "42"]]

    meta2, ds2, row_nums2 = xml_indexed[1]
    assert meta2.title == "EmptySheet"
    assert ds2.headers == []
    assert ds2.rows == []
    assert row_nums2 == []

    # 2) 验证 parse_xlsx_workbook_sheets_indexed 在无 openpyxl 时安全降级并保持行号准确
    real_import = builtins.__import__

    def _no_openpyxl(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "openpyxl":
            raise ImportError("simulated missing openpyxl")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_openpyxl)
    fallback_indexed = parse_xlsx_workbook_sheets_indexed(xlsx_path)
    assert fallback_indexed[0][2] == [2, 4]
    assert len(parse_xlsx_workbook_sheets(xlsx_path)) == 2


def test_formula_result_and_a1_coord_helpers() -> None:
    assert _col_index_to_a1(0) == "A"
    assert _col_index_to_a1(25) == "Z"
    assert _col_index_to_a1(26) == "AA"
    raw, fmt = _extract_cell_raw_and_formatted(
        {"value": {"formulaResult": {"value": 155}}, "formattedValue": None}
    )
    assert raw == 155
    assert fmt == "155"


def test_merge_strain_sheets_ignores_non_strain_and_test_tabs() -> None:
    summary_ds = TabularDataset(headers=["名称", "细菌"], rows=[["弧菌属", "HJBV"]], source_label="s")
    hjbv_ds = TabularDataset(
        headers=["编号", "标识", "种名", "保存位置", "入库时间"],
        rows=[["HJBV0001", "-", "溶藻弧菌", "HJBV-AA-01~03", "2026-01-01"]],
        source_label="h",
    )
    test_ds = TabularDataset(
        headers=["id", "code", "species", "count", "note"],
        rows=[["0001", "TEST0001", "测试物种", "10", "测试行"]],
        source_label="t",
    )
    other_ds = TabularDataset(headers=["日期", "备注"], rows=[["2026-12-01", "日志"]], source_label="o")

    sheets = [
        (SheetMeta(sheet_id="s1", title="编码汇总", row_count=1, col_count=2), summary_ds),
        (SheetMeta(sheet_id="h1", title="HJBV", row_count=1, col_count=5), hjbv_ds),
        (SheetMeta(sheet_id="t1", title="BioStation_DB_Test", row_count=1, col_count=5), test_ds),
        (SheetMeta(sheet_id="o1", title="实验备忘", row_count=1, col_count=2), other_ds),
    ]

    assert is_strain_inventory_sheet("HJBV", hjbv_ds.headers) is True
    assert is_strain_inventory_sheet("BioStation_DB_Test", test_ds.headers) is False
    assert is_strain_inventory_sheet("编码汇总", summary_ds.headers) is False
    assert is_strain_inventory_sheet("实验备忘", other_ds.headers) is False

    merged = merge_strain_workbook_sheets(sheets)
    assert "code" not in merged.headers
    assert len(merged.rows) == 1
    normalized, stats = normalize_strain_rows_detailed(merged)
    assert len(normalized) == 1
    assert normalized[0]["sample_code"] == "HJBV0001"
    assert stats["sheet_counts"] == {"HJBV": 1}


