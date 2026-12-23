# -*- coding: utf-8 -*-
"""
腾讯文档在线表格类数据库驱动与 XLSX 行号保真离线测试套件。
"""
from __future__ import annotations

import builtins
import io
import json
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


def test_preservation_row_format_validator_and_metadata_fallback() -> None:
    from src.backend.services.biobank.preservation_allocator import (
        STANDARD_PRESERVATION_HEADERS,
        build_standard_row_values,
        validate_preservation_items_format,
        validate_preservation_row_format,
    )

    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    assert is_strain_inventory_sheet("BioStation_HJBV_Sandbox", headers_20) is False

    valid_item = {
        "sample_code": "HJBV0127",
        "genus_code": "HJBV",
        "source_flag": "B",
        "species_cn": "副溶血弧菌",
        "position": "HJBV-AD-82~84",
        "storage_date": "2026-12-02",
        "country": "中国",
        "host": "南美白对虾",
        "original_code": "SAN-16S-127",
        "sequence": "ATCGATCGATCG",
        "metadata": {
            "sourceChannel": "广东养殖塘",
            "virulenceGenes": "tdh-",
            "growthTemp": "28℃",
            "selectivePlate1": "TCBS绿色菌落",
            "selectivePlate2": "科玛嘉弧菌紫红菌落",
            "oxidaseTest": "+",
            "catalaseTest": "+",
            "isVerified": "是",
            "isSequenced": "是",
            "isAmplificationHost": "否",
            "canBeLysed": "是",
            "lyticPhageIds": "VpaP-01",
            "commercialProductLysisTest": "市面产品A+可裂解",
        },
    }
    res = validate_preservation_row_format(valid_item, headers=headers_20)
    assert res["ok"] is True
    assert res["errors"] == []
    row_vals = build_standard_row_values(valid_item, headers=headers_20)
    assert len(row_vals) == 20
    assert row_vals[0] == "HJBV0127"
    assert row_vals[1] == "B"
    assert row_vals[5] == "中国 / 广东养殖塘"
    assert row_vals[7] == "tdh-"
    assert row_vals[8] == "28℃"
    assert row_vals[14] == "是"
    assert row_vals[16] == "SAN-16S-127"
    assert row_vals[18] == "VpaP-01"
    assert row_vals[19] == "市面产品A+可裂解"

    batch_res = validate_preservation_items_format([valid_item], headers=headers_20)
    assert batch_res["ok"] is True

    bad_item = {
        "sample_code": "BADCODE",
        "genus_code": "HJBV",
        "source_flag": "X",
        "species_cn": "示例：测试菌",
        "position": "HJBV-AD-83~85",
        "storage_date": "2026/12/02",
        "metadata": {"isVerified": "未知"},
    }
    bad_res = validate_preservation_row_format(bad_item, headers=headers_20)
    assert bad_res["ok"] is False
    assert len(bad_res["errors"]) >= 5


def test_remote_first_commit_aborts_local_on_remote_failure_and_commits_on_success(
    tmp_path: Path,
) -> None:
    import json
    import sqlite3

    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    class _StubRemoteFirstWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.fail_remote = True
            self.calls = 0

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            items: List[Dict[str, Any]],
            *,
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, verify_after_write
            self.calls += 1
            codes = [str(it["sample_code"]).upper() for it in items]
            if self.fail_remote:
                return RemoteWriteResult(
                    ok=False,
                    verified=False,
                    synced_codes=[],
                    failed_codes=codes,
                    message="远端工作表撞号：已安全中止",
                )
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=codes,
                failed_codes=[],
                message="远端写入并逐列回读确认",
                details={
                    "written_rows": [
                        {
                            "sheet_name": "BioStation_HJBV_Sandbox",
                            "excel_row": 129,
                            "sample_code": codes[0],
                            "source_flag": "-",
                            "species": str(items[0].get("species_cn") or ""),
                            "position": str(items[0].get("position") or ""),
                        }
                    ]
                },
            )

    db_path = tmp_path / "strain.db"
    strain_mgr = StrainDBManager(db_path)
    strain_mgr._init_db()
    strain_mgr.cleanup()
    seq_mgr = SequenceDBManager(tmp_path / "sequences.db")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "测试连接器",
            "target_type": "strain_records",
            "config": {"path": str(tmp_path / "missing.xlsx")},
        }
    )

    stub_writer = _StubRemoteFirstWriter()
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=seq_mgr,
        remote_writer=stub_writer,
        default_write_mode="remote_first",
    )

    commit_items = [
        {
            "source_module": "blast",
            "sample_code": "HJBV0001",
            "genus_code": "HJBV",
            "serial_number": 1,
            "sheet_name": "HJBV",
            "source_flag": "-",
            "original_code": "ORIG-HJBV-1",
            "species_cn": "副溶血弧菌",
            "species_latin": "Vibrio parahaemolyticus",
            "country": "福建省漳州市",
            "source": "养殖海水",
            "host": "对虾",
            "passage": "P1",
            "box_id": "HJBV-AA",
            "position": "HJBV-AA-01~03",
            "tube_slots": ["01", "02", "03"],
            "storage_date": "2026-12-02",
            "sequence": "ATCGATCGATCGATCG",
            "metadata": {"isVerified": "是", "isSequenced": "是", "isAmplificationHost": "否"},
        }
    ]

    # 1. 远端失败时本地零写入、不建批次、不写序列
    aborted = svc.commit_preservation(
        {
            "connector_id": conn["id"],
            "source_module": "blast",
            "write_mode": "remote_first",
            "sync_to_remote": True,
            "items": commit_items,
        }
    )
    assert aborted["ok"] is False
    assert aborted["write_mode"] == "remote_first"
    assert aborted["batch"] is None
    assert aborted["items"] == []
    with sqlite3.connect(str(db_path)) as sql_conn:
        assert sql_conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
        assert sql_conn.execute("SELECT COUNT(*) FROM preservation_batches").fetchone()[0] == 0
    assert seq_mgr.load_sequences_by_sample("HJBV0001") == []

    # 2. 远端成功后本地同步落盘并回填 remoteExcelRow 与 16S 序列
    stub_writer.fail_remote = False
    succeeded = svc.commit_preservation(
        {
            "connector_id": conn["id"],
            "source_module": "blast",
            "write_mode": "remote_first",
            "sync_to_remote": True,
            "items": commit_items,
        }
    )
    assert succeeded["ok"] is True
    assert succeeded["batch"]["status"] == "remote_synced"
    with sqlite3.connect(str(db_path)) as sql_conn:
        row = sql_conn.execute(
            "SELECT id, sample_code, metadata FROM records WHERE sample_code = 'HJBV0001'"
        ).fetchone()
        assert row is not None
        rec_id, rec_code, meta_json = row
        assert rec_code == "HJBV0001"
        meta_obj = json.loads(meta_json)
        assert meta_obj["remoteExcelRow"] == 129
        assert sql_conn.execute("SELECT COUNT(*) FROM preservation_batches").fetchone()[0] == 1
    linked = seq_mgr.load_sequences_by_sample(rec_id)
    assert len(linked) == 1
    assert linked[0]["sequence"] == "ATCGATCGATCGATCG"


def test_structured_writer_targets_placeholder_row_and_prevents_overwrite(tmp_path: Path) -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    class _StatusLocator:
        @property
        def first(self) -> "_StatusLocator":
            return self

        def count(self) -> int:
            return 1

        def inner_text(self) -> str:
            return "已保存"

    class _FakeSandboxWriterPage(_FakeSheetPage):
        def __init__(self, headers: List[str]) -> None:
            super().__init__()
            cells: Dict[tuple[int, int], Any] = {
                (0, col_i): h for col_i, h in enumerate(headers)
            }
            cells.update(
                {
                    (1, 0): "示例：HJBV0000",
                    (1, 1): "-",
                    (1, 2): "Vibrio example",
                    (1, 3): "HJBV-AA-00~00",
                    (2, 0): "HJBV0001",
                    (2, 1): "-",
                    (2, 2): "溶藻弧菌",
                    (2, 3): "HJBV-AA-01~03",
                    # 预铺空行（Excel 第 4 行，0-based row 3）
                    (3, 3): "HJBV-AA-04~06",
                }
            )
            self.sheets = {
                "s_sandbox": {
                    "sheet_id": "s_sandbox",
                    "title": "BioStation_HJBV_Sandbox",
                    "index": 0,
                    "row_count": 200,
                    "col_count": len(headers),
                    "cells": cells,
                }
            }

        def locator(self, selector: str) -> _StatusLocator:
            del selector
            return _StatusLocator()

        def evaluate(self, js: str, arg: Any = None) -> Any:
            arg = arg or {}
            if "getCellDataAtPosition" in js and "maxNonEmptyRow" not in js:
                target = next(
                    (s for s in self.sheets.values() if s["title"] == arg.get("sheetName")),
                    None,
                )
                if target is None:
                    return {"found": False}
                val = target["cells"].get((int(arg["row"]), int(arg["col"])))
                if val is None or val == "":
                    return {"found": True, "data": None}
                return {"found": True, "data": {"value": val, "formattedValue": str(val)}}
            return super().evaluate(js, arg)

    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    fake_page = _FakeSandboxWriterPage(headers_20)

    class _FakeBrowserConnector:
        def _export_sheets_with_browser(
            self,
            config: Dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> List[tuple[SheetMeta, TabularDataset]]:
            del config, force_refresh
            sh = fake_page.sheets["s_sandbox"]
            cells = sh["cells"]
            max_r = max(r for r, _ in cells)
            rows = [
                [str(cells.get((r, c), "")) for c in range(len(headers_20))]
                for r in range(1, max_r + 1)
            ]
            return [
                (
                    SheetMeta(
                        sheet_id="s_sandbox",
                        title="BioStation_HJBV_Sandbox",
                        row_count=max_r + 1,
                        col_count=len(headers_20),
                    ),
                    TabularDataset(headers=headers_20, rows=rows, source_label="sandbox_export"),
                )
            ]

    writer = TencentDocsBrowserWriter(
        browser_connector=_FakeBrowserConnector(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_HJBV_Sandbox"},
        sheet_name_overrides={"HJBV": "BioStation_HJBV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )

    item_ok = {
        "sample_code": "HJBV0002",
        "genus_code": "HJBV",
        "sheet_name": "HJBV",
        "source_flag": "-",
        "species_cn": "副溶血弧菌",
        "position": "HJBV-AA-04~06",
        "storage_date": "2026-12-02",
        "country": "中国",
        "host": "海水",
        "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
    }
    res_ok = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [item_ok],
        verify_after_write=True,
    )
    assert res_ok.ok is True
    assert res_ok.verified is True
    assert res_ok.synced_codes == ["HJBV0002"]
    written_meta = res_ok.details["written_rows"][0]
    assert written_meta["sheet_name"] == "BioStation_HJBV_Sandbox"
    assert written_meta["excel_row"] == 4  # 命中预铺空行（0-based row 3 -> Excel Row 4）
    assert fake_page.sheets["s_sandbox"]["cells"][(1, 0)] == "示例：HJBV0000"
    assert fake_page.sheets["s_sandbox"]["cells"][(3, 0)] == "HJBV0002"
    assert fake_page.sheets["s_sandbox"]["cells"][(3, 2)] == "副溶血弧菌"

    # 再次尝试写同一编号，必须被查新防覆写拦截
    res_dup = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [item_ok],
        verify_after_write=False,
    )
    assert res_dup.ok is False
    assert "已存在编号 HJBV0002" in res_dup.message
    del tmp_path


class _TestStatusLocator:
    @property
    def first(self) -> "_TestStatusLocator":
        return self

    def count(self) -> int:
        return 1

    def inner_text(self) -> str:
        return "已保存"


class _FakeExtendedWriterPage(_FakeSheetPage):
    """支持 getCellDataAtPosition 与 setFreeze 的扩展内存工作簿页面桩。"""

    def __init__(self, initial_sheets: Dict[str, Dict[str, Any]]) -> None:
        super().__init__()
        self.sheets = initial_sheets

    def locator(self, selector: str) -> _TestStatusLocator:
        del selector
        return _TestStatusLocator()

    def evaluate(self, js: str, arg: Any = None) -> Any:
        arg = arg or {}
        if "getCellDataAtPosition" in js and "maxNonEmptyRow" not in js:
            target = next(
                (s for s in self.sheets.values() if s["title"] == arg.get("sheetName")),
                None,
            )
            if target is None:
                return {"found": False}
            val = target["cells"].get((int(arg["row"]), int(arg["col"])))
            if val is None or val == "":
                return {"found": True, "data": None}
            return {"found": True, "data": {"value": val, "formattedValue": str(val)}}
        if "setFreeze" in js:
            return {"ok": True, "frozen_rows": int(arg.get("rowCount") or 0)}
        return super().evaluate(js, arg)


def test_profile_lock_serializes_concurrent_access_and_scheduler_skips_when_busy(
    tmp_path: Path,
) -> None:
    import asyncio
    import threading

    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        TencentDocsBrowserConnector,
        is_tencent_docs_profile_busy,
        tencent_docs_profile_lock,
    )
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.biobank.sync_scheduler import BiobankSyncScheduler

    profile_dir = tmp_path / "profiles" / "default"
    profile_dir.mkdir(parents=True, exist_ok=True)
    assert is_tencent_docs_profile_busy(profile_dir) is False

    # 同线程 RLock 支持重入（写入后直接跨会话回读）
    with tencent_docs_profile_lock(profile_dir):
        with tencent_docs_profile_lock(profile_dir):
            assert is_tencent_docs_profile_busy(profile_dir) is False

    # 跨线程持有锁时，调度器遇锁让路跳过
    entered = threading.Event()
    release = threading.Event()

    def _hold_profile() -> None:
        with tencent_docs_profile_lock(profile_dir):
            entered.set()
            release.wait(timeout=5.0)

    db_path = tmp_path / "strain.db"
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "锁测试连接器",
            "target_type": "strain_records",
            "config": {
                "doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001",
                "profile_name": "default",
            },
        }
    )
    worker = threading.Thread(target=_hold_profile, daemon=True)
    worker.start()
    assert entered.wait(timeout=3.0)
    try:
        # 让调度器使用同路径下 profile_dir 校验 busy 状态
        orig_get_profile = TencentDocsBrowserConnector.get_profile_dir
        TencentDocsBrowserConnector.get_profile_dir = lambda self, profile_name="default": profile_dir  # type: ignore[method-assign]
        try:
            assert is_tencent_docs_profile_busy(profile_dir) is True
            scheduler = BiobankSyncScheduler(pipeline=pipeline)
            res = asyncio.run(scheduler.check_connector_now(conn["id"], skip_if_busy=True))
            assert res["status"] == "skipped_busy"
            assert res["synced"] is False
        finally:
            TencentDocsBrowserConnector.get_profile_dir = orig_get_profile  # type: ignore[method-assign]
    finally:
        release.set()
        worker.join(timeout=3.0)


def test_structured_writer_idempotent_verify_on_save_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_20)}
    cells.update(
        {
            (1, 0): "示例：HJBV0000",
            (1, 1): "-",
            (1, 2): "Vibrio example",
            (1, 3): "HJBV-AA-00~00",
        }
    )
    fake_page = _FakeExtendedWriterPage(
        {
            "s_sbx": {
                "sheet_id": "s_sbx",
                "title": "BioStation_HJBV_Sandbox",
                "index": 0,
                "row_count": 100,
                "col_count": len(headers_20),
                "cells": cells,
            }
        }
    )
    monkeypatch.setattr(
        TencentDocsSheetDBSession,
        "wait_until_saved",
        lambda self, timeout_sec=12.0: {"saved": False, "status_text": "saving"},
    )

    class _ExportConn:
        def _export_sheets_with_browser(
            self,
            config: Dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> List[tuple[SheetMeta, TabularDataset]]:
            del config, force_refresh
            sh_cells = fake_page.sheets["s_sbx"]["cells"]
            max_r = max(r for r, _ in sh_cells)
            rows = [
                [str(sh_cells.get((r, c), "")) for c in range(len(headers_20))]
                for r in range(1, max_r + 1)
            ]
            return [
                (
                    SheetMeta(sheet_id="s_sbx", title="BioStation_HJBV_Sandbox", row_count=max_r + 1, col_count=20),
                    TabularDataset(headers=headers_20, rows=rows, source_label="sbx"),
                )
            ]

    writer = TencentDocsBrowserWriter(
        browser_connector=_ExportConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_HJBV_Sandbox"},
        sheet_name_overrides={"HJBV": "BioStation_HJBV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )
    res = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [
            {
                "sample_code": "HJBV0001",
                "genus_code": "HJBV",
                "sheet_name": "HJBV",
                "source_flag": "-",
                "species_cn": "溶藻弧菌",
                "position": "HJBV-AA-01~03",
                "storage_date": "2026-12-02",
                "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
            }
        ],
        verify_after_write=True,
    )
    assert res.ok is True
    assert res.verified is True
    assert res.details["idempotent_recovered"] is True
    assert res.synced_codes == ["HJBV0001"]


def test_ensure_genus_sheet_creates_standard_20_col_template_and_is_idempotent() -> None:
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    fake_page = _FakeExtendedWriterPage(
        {
            "s_sum": {
                "sheet_id": "s_sum",
                "title": "编码汇总",
                "index": 0,
                "row_count": 50,
                "col_count": 12,
                "cells": {(0, 0): "名称", (0, 1): "细菌"},
            }
        }
    )
    writer = TencentDocsBrowserWriter(
        allowed_sheet_names={"BioStation_NEWG_Sandbox"},
        sheet_name_overrides={"NEWG": "BioStation_NEWG_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )
    res1 = writer.ensure_genus_sheet(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        genus_code="NEWG",
        genus_cn="新属测试菌",
        genus_latin="Newgenus",
    )
    assert res1["ok"] is True
    assert res1["created"] is True
    assert res1["header_count"] == 20
    created_sh = next(s for s in fake_page.sheets.values() if s["title"] == "BioStation_NEWG_Sandbox")
    assert created_sh["cells"][(0, 0)] == "编号"
    assert created_sh["cells"][(0, 19)] == "市面产品裂解测试（XXX产品+可裂解/不裂解）"
    assert created_sh["cells"][(1, 0)] == "示例：NEWG0000"
    assert created_sh["cells"][(1, 3)] == "NEWG-AA-00~00"

    res2 = writer.ensure_genus_sheet(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        genus_code="NEWG",
        genus_cn="新属测试菌",
    )
    assert res2["ok"] is True
    assert res2["already_exists"] is True
    assert res2["created"] is False


def test_update_strain_fields_remote_rechecks_row_by_key_and_updates_delta_only() -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_20)}
    cells.update(
        {
            (1, 0): "示例：HJBV0000",
            (2, 0): "HJBV0001",
            (2, 2): "溶藻弧菌",
            (2, 7): "old1",
            (3, 0): "HJBV0002",
            (3, 2): "副溶血弧菌",
            (3, 7): "tdh-",
            (3, 8): "28℃",
        }
    )
    fake_page = _FakeExtendedWriterPage(
        {
            "s_sbx": {
                "sheet_id": "s_sbx",
                "title": "BioStation_HJBV_Sandbox",
                "index": 0,
                "row_count": 100,
                "col_count": 20,
                "cells": cells,
            }
        }
    )

    class _ExportConn:
        def _export_sheets_with_browser(
            self,
            config: Dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> List[tuple[SheetMeta, TabularDataset]]:
            del config, force_refresh
            sh_cells = fake_page.sheets["s_sbx"]["cells"]
            max_r = max(r for r, _ in sh_cells)
            rows = [
                [str(sh_cells.get((r, c), "")) for c in range(20)]
                for r in range(1, max_r + 1)
            ]
            return [
                (
                    SheetMeta(sheet_id="s_sbx", title="BioStation_HJBV_Sandbox", row_count=max_r + 1, col_count=20),
                    TabularDataset(headers=headers_20, rows=rows, source_label="sbx"),
                )
            ]

    writer = TencentDocsBrowserWriter(
        browser_connector=_ExportConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_HJBV_Sandbox"},
        sheet_name_overrides={"HJBV": "BioStation_HJBV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )

    # 故意传入漂移错误的行号 3，验证按主键 HJBV0002 定位到 Excel 第 4 行，且忽略篡改编号列的请求
    upd_res = writer.update_strain_fields_remote(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        sheet_name="HJBV",
        sample_code="HJBV0002",
        expected_excel_row=3,
        updates={
            "编号": "FORBIDDEN_RENAME",
            "virulenceGenes": "tdh+, trh-",
            "最适培养温度": "28℃",
        },
    )
    assert upd_res.ok is True
    assert upd_res.verified is True
    assert upd_res.details["excel_row"] == 4
    assert upd_res.details["updated_fields"] == {"毒力基因": "tdh+, trh-"}
    assert fake_page.sheets["s_sbx"]["cells"][(3, 0)] == "HJBV0002"
    assert fake_page.sheets["s_sbx"]["cells"][(3, 7)] == "tdh+, trh-"


def test_update_strain_fields_batch_remote_writes_deltas_and_verifies_live() -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_20)}
    cells.update(
        {
            (2, 0): "HJBV0001",
            (2, 2): "溶藻弧菌",
            (2, 7): "old1",
            (3, 0): "HJBV0002",
            (3, 2): "副溶血弧菌",
            (3, 7): "tdh-",
        }
    )
    fake_page = _FakeExtendedWriterPage(
        {
            "s_sbx": {
                "sheet_id": "s_sbx",
                "title": "BioStation_HJBV_Sandbox",
                "index": 0,
                "row_count": 100,
                "col_count": 20,
                "cells": cells,
            }
        }
    )

    class _NoExportConn:
        def _export_sheets_with_browser(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("同会话回读已通过时不应触发跨会话导出")

    writer = TencentDocsBrowserWriter(
        browser_connector=_NoExportConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_HJBV_Sandbox"},
        sheet_name_overrides={"HJBV": "BioStation_HJBV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )
    res = writer.update_strain_fields_batch_remote(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        records=[
            {
                "sample_code": "HJBV0001",
                "sheet_name": "HJBV",
                "updates": {"virulenceGenes": "aerA", "growthTemp": "28℃"},
            },
            {
                "sample_code": "HJBV0002",
                "sheet_name": "HJBV",
                "expected_excel_row": 99,
                "updates": {"编号": "FORBIDDEN_RENAME", "virulenceGenes": "tdh+, trh-"},
            },
        ],
    )
    assert res.ok is True
    assert res.verified is True
    assert res.details["verify_channel"] == "live_session"
    assert res.details["records"]["HJBV0002"]["updated_fields"] == {"毒力基因": "tdh+, trh-"}
    assert fake_page.sheets["s_sbx"]["cells"][(3, 7)] == "tdh+, trh-"
    assert fake_page.sheets["s_sbx"]["cells"][(2, 7)] == "aerA"

    res_noop = writer.update_strain_fields_batch_remote(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        records=[
            {
                "sample_code": "HJBV0001",
                "sheet_name": "HJBV",
                "updates": {"virulenceGenes": "aerA", "growthTemp": "28℃"},
            },
            {
                "sample_code": "HJBV0002",
                "sheet_name": "HJBV",
                "updates": {"virulenceGenes": "tdh+, trh-"},
            },
        ],
    )
    assert res_noop.ok is True
    assert res_noop.verified is True
    assert res_noop.details["changed_count"] == 0
    assert "未发现需要回写的字段变更" in res_noop.message


def test_roundtrip_verification_accepts_equivalent_numeric_and_date_formats() -> None:
    from datetime import datetime

    from src.backend.services.biobank.remote_sheet_writer import _values_match_after_roundtrip

    excel_serial = (datetime(2026, 9, 15) - datetime(1899, 12, 30)).days
    assert _values_match_after_roundtrip("入库时间", "2026-09-15", "2026/9/15")
    assert _values_match_after_roundtrip("入库时间", "2026-09-15", str(excel_serial))
    assert _values_match_after_roundtrip("入库效价", "240000000000", "2.4E+11")
    assert _values_match_after_roundtrip("最适培养温度", "37", "37℃")
    assert _values_match_after_roundtrip("保存位置", "HJBV-AA-01~03", "hjbv-aa-01~03")
    assert _values_match_after_roundtrip("是否验证", "是", "是")
    assert not _values_match_after_roundtrip("种名", "弧菌", "副溶血弧菌")


def test_plan_detects_missing_remote_sheets_and_format_errors_and_creates_remote_sheet(
    tmp_path: Path,
) -> None:
    openpyxl = pytest.importorskip("openpyxl")

    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    class _CreateSheetSpyWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.created_calls: List[Dict[str, Any]] = []

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            items: List[Dict[str, Any]],
            *,
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, items, verify_after_write
            return RemoteWriteResult(ok=True, verified=True)

        def ensure_genus_sheet(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            *,
            genus_code: str,
            genus_cn: str,
            genus_latin: str = "",
            sheet_name: str | None = None,
            include_20th_col: bool = True,
            register_in_summary: bool = True,
        ) -> Dict[str, Any]:
            del config, secrets, include_20th_col, register_in_summary
            self.created_calls.append(
                {
                    "genus_code": genus_code,
                    "genus_cn": genus_cn,
                    "genus_latin": genus_latin,
                    "sheet_name": sheet_name,
                }
            )
            return {
                "ok": True,
                "created": True,
                "sheet_name": sheet_name or genus_code,
                "genus_code": genus_code,
                "message": "已建表",
            }

    xlsx_path = tmp_path / "remote.xlsx"
    wb = openpyxl.Workbook()
    ws_sum = wb.active
    assert ws_sum is not None
    ws_sum.title = "编码汇总"
    ws_sum.append(["属码", "中文属名"])
    ws_sum.append(["HJBV", "弧菌属"])
    ws_hjbv = wb.create_sheet(title="HJBV")
    ws_hjbv.append(list(STANDARD_PRESERVATION_HEADERS))
    ws_hjbv.append(["HJBV0001", "-", "溶藻弧菌", "HJBV-AA-01~03"])
    wb.save(xlsx_path)

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path)._init_db()
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "本地模拟远端",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    spy_writer = _CreateSheetSpyWriter()
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=SequenceDBManager(tmp_path / "sequences.db"),
        remote_writer=spy_writer,
    )
    rule_out = svc.upsert_genus_rule(
        {
            "genus_code": "MGBM",
            "genus_cn": "摩根菌属",
            "genus_latin": "Morganella",
            "sheet_name": "MGBM",
            "create_remote_sheet": True,
            "connector_id": conn["id"],
        }
    )
    assert rule_out["remote_sheet_result"]["ok"] is True
    assert len(spy_writer.created_calls) == 1
    assert spy_writer.created_calls[0]["sheet_name"] == "MGBM"

    # 本地 remote.xlsx 中尚未包含 MGBM 页签 -> plan 必须标出 missing_remote_sheets 并检出非法日期格式错误
    plan = svc.plan_preservation(
        [{"species_cn": "摩根菌", "species_latin": "Morganella morganii", "storage_date": "bad-date"}],
        connector_id=conn["id"],
        refresh_remote=False,
    )
    assert len(plan["missing_remote_sheets"]) == 1
    assert plan["missing_remote_sheets"][0]["sheet_name"] == "MGBM"
    assert plan["items"][0]["missing_remote_sheet"] is True
    assert plan["format_validation"]["ok"] is False
    assert len(plan["format_validation"]["errors"]) >= 1


def test_placeholder_hit_does_not_skip_tail_duplicate_code_check() -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import plan_live_sheet_write_targets

    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    grid: List[List[Any]] = [
        headers_20,
        ["示例：HJBV0000", "-", "Vibrio example", "HJBV-AA-00~00"],
        ["HJBV0001", "-", "溶藻弧菌", "HJBV-AA-01~03"],
        # 第 3 行为预铺空行（匹配目标孔位），不应触发提前 break
        ["", "", "", "HJBV-AA-04~06"],
        ["", "", "", "HJBV-AA-07~09"],
        # 表尾部手工误填了同一个编号 HJBV0002
        ["HJBV0002", "-", "副溶血弧菌", "HJBV-AB-01~03"],
    ]
    _plan, errors = plan_live_sheet_write_targets(
        {"BioStation_HJBV_Sandbox": {"headers": headers_20, "formatted_grid": grid}},
        [
            {
                "sample_code": "HJBV0002",
                "genus_code": "HJBV",
                "sheet_name": "HJBV",
                "source_flag": "-",
                "species_cn": "副溶血弧菌",
                "position": "HJBV-AA-04~06",
                "storage_date": "2026-12-02",
            }
        ],
        sheet_name_overrides={"HJBV": "BioStation_HJBV_Sandbox"},
    )
    assert any("已存在编号 HJBV0002" in e for e in errors)


def test_read_sheet_live_aborts_on_unloaded_sheet_and_batch_set_cells_auto_expands_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_page = _FakeExtendedWriterPage(
        {
            "s_small": {
                "sheet_id": "s_small",
                "title": "BioStation_HJBV_Sandbox",
                "index": 0,
                "row_count": 5,
                "col_count": 20,
                "cells": {(0, 0): "编号"},
            }
        }
    )
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"BioStation_HJBV_Sandbox"},
        page=fake_page,
    ) as db:
        # 写入超过当前 row_count=5 的第 8 行，必须自动触发 insert_rows 扩行后写入成功
        orig_insert_rows = db.insert_rows
        insert_calls: List[tuple[Any, ...]] = []

        def _spy_insert(sheet_name: str, row_index: int, count: int = 1, **kwargs: Any) -> Any:
            insert_calls.append((sheet_name, row_index, count, kwargs.get("direction")))
            return orig_insert_rows(sheet_name, row_index, count, **kwargs)

        monkeypatch.setattr(db, "insert_rows", _spy_insert)
        res = db.batch_set_cells(
            "BioStation_HJBV_Sandbox",
            [CellUpdate(row=8, col=0, value="HJBV0009")],
        )
        assert res.ok is True
        assert fake_page.sheets["s_small"]["cells"][(8, 0)] == "HJBV0009"
        assert len(insert_calls) == 1
        assert insert_calls[0] == ("BioStation_HJBV_Sandbox", 4, 53, "after")

        # 当 ensure_sheet_loaded 返回 False 时，read_sheet_live 必须抛出 RuntimeError 严防误判空表
        monkeypatch.setattr(db, "ensure_sheet_loaded", lambda *args, **kwargs: False)
        with pytest.raises(RuntimeError, match="未能完成前端懒加载初始化"):
            db.read_sheet_live("BioStation_HJBV_Sandbox")


def test_ensure_genus_sheet_summary_registration_and_whitelist_skip() -> None:
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    def _build_page() -> _FakeExtendedWriterPage:
        return _FakeExtendedWriterPage(
            {
                "s_sum": {
                    "sheet_id": "s_sum",
                    "title": "编码汇总",
                    "index": 0,
                    "row_count": 50,
                    "col_count": 12,
                    "cells": {
                        (0, 0): "名称",
                        (0, 1): "细菌",
                        (0, 8): "A",
                        (1, 0): "弧菌属",
                        (1, 1): "HJBV",
                        (1, 8): "弧菌HJBV-AA",  # 右侧冰箱草图绝对不能被破坏
                    },
                }
            }
        )

    # 1. 允许写入编码汇总（默认全开放） -> 精准登记第 0/1 列末行下一行
    page1 = _build_page()
    writer_full = TencentDocsBrowserWriter(
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=page1,
        ),
    )
    res_full = writer_full.ensure_genus_sheet(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        genus_code="NEWG",
        genus_cn="新属测试菌",
        genus_latin="Newgenus",
    )
    assert res_full["ok"] is True
    assert res_full["summary_registered"] == "inserted"
    sum_cells = page1.sheets["s_sum"]["cells"]
    assert sum_cells[(2, 0)] == "新属测试菌"
    assert sum_cells[(2, 1)] == "NEWG"
    assert sum_cells[(1, 8)] == "弧菌HJBV-AA"

    # 2. 白名单未包含 编码汇总 -> 安全跳过并标注 skipped_by_whitelist
    page2 = _build_page()
    writer_scoped = TencentDocsBrowserWriter(
        allowed_sheet_names={"BioStation_NEWG_Sandbox"},
        sheet_name_overrides={"NEWG": "BioStation_NEWG_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=page2,
        ),
    )
    res_scoped = writer_scoped.ensure_genus_sheet(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        genus_code="NEWG",
        genus_cn="新属测试菌",
    )
    assert res_scoped["ok"] is True
    assert res_scoped["summary_registered"] == "skipped_by_whitelist"
    assert (2, 0) not in page2.sheets["s_sum"]["cells"]


def test_update_strain_fields_remote_rejects_invalid_field_format() -> None:
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    writer = TencentDocsBrowserWriter(allowed_sheet_names={"BioStation_HJBV_Sandbox"})
    res_bad = writer.update_strain_fields_remote(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        sheet_name="HJBV",
        sample_code="HJBV0002",
        updates={
            "position": "HJBV-AA-02~04",
            "storage_date": "not-a-date",
            "isVerified": "无效枚举",
        },
    )
    assert res_bad.ok is False
    assert res_bad.details.get("error_code") == "format_invalid"
    assert len(res_bad.details.get("format_errors") or []) >= 3


def test_remote_first_partial_sync_persists_subset_and_retry_backfills_excel_row(
    tmp_path: Path,
) -> None:
    import json
    import sqlite3

    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    class _PartialThenFullWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.mode = "partial"

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, str],
            items: List[Dict[str, Any]],
            *,
            verify_after_write: bool = True,
        ) -> RemoteWriteResult:
            del config, secrets, verify_after_write
            if self.mode == "partial":
                return RemoteWriteResult(
                    ok=False,
                    verified=False,
                    synced_codes=["HJBV0001"],
                    failed_codes=["QDBA0001"],
                    message="QDBA 分表写入超时，HJBV0001 已核验落地",
                    details={
                        "error_code": "partial_verify_failed",
                        "partial_synced": True,
                        "written_rows": [
                            {"sheet_name": "HJBV", "excel_row": 88, "sample_code": "HJBV0001"}
                        ],
                    },
                )
            return RemoteWriteResult(
                ok=True,
                verified=True,
                synced_codes=[str(it["sample_code"]).upper() for it in items],
                message="重试写回成功",
                details={
                    "written_rows": [
                        {
                            "sheet_name": str(it.get("sheet_name") or ""),
                            "excel_row": 99,
                            "sample_code": str(it["sample_code"]).upper(),
                        }
                        for it in items
                    ]
                },
            )

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path)._init_db()
    seq_mgr = SequenceDBManager(tmp_path / "sequences.db")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "局部落盘连接器",
            "target_type": "strain_records",
            "config": {"path": str(tmp_path / "missing.xlsx")},
        }
    )
    writer = _PartialThenFullWriter()
    svc = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=seq_mgr,
        remote_writer=writer,
    )

    # 1. remote_first 部分成功：只将 HJBV0001 落盘，QDBA0001 不落盘
    partial_res = svc.commit_preservation(
        {
            "connector_id": conn["id"],
            "source_module": "blast",
            "write_mode": "remote_first",
            "sync_to_remote": True,
            "items": [
                {
                    "sample_code": "HJBV0001",
                    "genus_code": "HJBV",
                    "serial_number": 1,
                    "sheet_name": "HJBV",
                    "source_flag": "-",
                    "original_code": "ORIG-P1",
                    "species_cn": "溶藻弧菌",
                    "country": "山东省青岛市",
                    "source": "对虾肝胰腺",
                    "host": "对虾",
                    "passage": "P1",
                    "box_id": "HJBV-AA",
                    "position": "HJBV-AA-01~03",
                    "tube_slots": ["01", "02", "03"],
                    "storage_date": "2026-12-02",
                    "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
                },
                {
                    "sample_code": "QDBA0001",
                    "genus_code": "QDBA",
                    "serial_number": 1,
                    "sheet_name": "QDBA",
                    "source_flag": "-",
                    "original_code": "ORIG-P2",
                    "species_cn": "维氏气单胞菌",
                    "country": "浙江省舟山市",
                    "source": "水样",
                    "host": "养殖池水",
                    "passage": "P1",
                    "box_id": "QDBA-AA",
                    "position": "QDBA-AA-01~03",
                    "tube_slots": ["01", "02", "03"],
                    "storage_date": "2026-12-02",
                    "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
                },
            ],
        }
    )
    assert partial_res["ok"] is False
    assert partial_res["partial_committed"] is True
    assert partial_res["committed_codes"] == ["HJBV0001"]
    assert partial_res["failed_codes"] == ["QDBA0001"]
    assert partial_res["batch"]["status"] == "partial_synced"
    with sqlite3.connect(str(db_path)) as sqlc:
        assert sqlc.execute("SELECT COUNT(*) FROM records WHERE sample_code = 'HJBV0001'").fetchone()[0] == 1
        assert sqlc.execute("SELECT COUNT(*) FROM records WHERE sample_code = 'QDBA0001'").fetchone()[0] == 0

    # 2. local_fallback 失败后 retry_remote_sync 回填 remoteExcelRow
    writer.mode = "retry_ok"
    # 先构造一条待重试批次
    fail_writer = RemoteSheetWriter
    del fail_writer
    fb_res = svc.commit_preservation(
        {
            "connector_id": conn["id"],
            "source_module": "manual",
            "write_mode": "local_fallback",
            "sync_to_remote": False,
            "items": [
                {
                    "sample_code": "QDBA0002",
                    "genus_code": "QDBA",
                    "serial_number": 2,
                    "sheet_name": "QDBA",
                    "source_flag": "-",
                    "original_code": "ORIG-Q2",
                    "species_cn": "嗜水气单胞菌",
                    "country": "广东省湛江市",
                    "source": "鳃组织",
                    "host": "罗非鱼",
                    "passage": "P1",
                    "box_id": "QDBA-AA",
                    "position": "QDBA-AA-04~06",
                    "tube_slots": ["04", "05", "06"],
                    "storage_date": "2026-12-02",
                    "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
                }
            ],
        }
    )
    batch_id = fb_res["batch"]["id"]
    retry_res = svc.retry_remote_sync(batch_id)
    assert retry_res["batch"]["status"] == "remote_synced"
    with sqlite3.connect(str(db_path)) as sqlc:
        row_q2 = sqlc.execute("SELECT metadata FROM records WHERE sample_code = 'QDBA0002'").fetchone()
        assert row_q2 is not None
        assert json.loads(row_q2[0])["remoteExcelRow"] == 99


def test_prefilled_code_placeholder_row_is_filled_instead_of_conflict() -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers_19 = list(STANDARD_PRESERVATION_HEADERS)
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_19)}
    cells.update(
        {
            (1, 0): "示例：YBBB0000",
            (1, 1): "-",
            (1, 2): "枯草芽孢杆菌",
            (1, 3): "YBBB-AA-01~03",
            (1, 4): "2026年8月14日",
        }
    )
    # 模拟真实 YBBB0001..YBBB0012 已入库实菌行（0-based row 2..13 -> Excel Row 3..14）
    for i in range(1, 13):
        r = i + 1
        start_s = (i - 1) * 3 + 1
        cells[(r, 0)] = f"YBBB{i:04d}"
        cells[(r, 1)] = "-"
        cells[(r, 2)] = "蜡样芽孢杆菌"
        cells[(r, 3)] = f"YBBB-AA-{start_s:02d}~{start_s + 2:02d}"
        cells[(r, 4)] = "2026-11-10"
    # Excel 第 15 行（0-based row 14）与第 16 行（0-based row 15）：预铺了编号+保存位置，但无种名及后续业务数据
    cells[(14, 0)] = "YBBB0013"
    cells[(14, 3)] = "YBBB-AA-37~39"
    cells[(15, 0)] = "YBBB0014"
    cells[(15, 3)] = "YBBB-AA-40~42"

    fake_page = _FakeExtendedWriterPage(
        {
            "s_ybbb": {
                "sheet_id": "s_ybbb",
                "title": "BioStation_YBBB_Sandbox",
                "index": 0,
                "row_count": 100,
                "col_count": len(headers_19),
                "cells": cells,
            }
        }
    )

    class _YbbbExportConn:
        def _export_sheets_with_browser(
            self,
            config: Dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> List[tuple[SheetMeta, TabularDataset]]:
            del config, force_refresh
            sh_cells = fake_page.sheets["s_ybbb"]["cells"]
            max_r = max(r for r, _ in sh_cells)
            rows = [
                [str(sh_cells.get((r, c), "")) for c in range(len(headers_19))]
                for r in range(1, max_r + 1)
            ]
            return [
                (
                    SheetMeta(sheet_id="s_ybbb", title="BioStation_YBBB_Sandbox", row_count=max_r + 1, col_count=19),
                    TabularDataset(headers=headers_19, rows=rows, source_label="ybbb_sbx"),
                )
            ]

    writer = TencentDocsBrowserWriter(
        browser_connector=_YbbbExportConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_YBBB_Sandbox"},
        sheet_name_overrides={"YBBB": "BioStation_YBBB_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )

    item_13 = {
        "sample_code": "YBBB0013",
        "genus_code": "YBBB",
        "sheet_name": "YBBB",
        "source_flag": "-",
        "species_cn": "蜡样芽孢杆菌",
        "position": "YBBB-AA-37~39",
        "storage_date": "2026-12-02",
        "original_code": "-7",
        "metadata": {"isVerified": "是", "isSequenced": "是", "isAmplificationHost": "否"},
    }
    res = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [item_13],
        verify_after_write=True,
    )
    assert res.ok is True
    assert res.verified is True
    assert res.synced_codes == ["YBBB0013"]
    assert res.details["written_rows"][0]["excel_row"] == 15
    assert fake_page.sheets["s_ybbb"]["cells"][(14, 2)] == "蜡样芽孢杆菌"
    assert fake_page.sheets["s_ybbb"]["cells"][(14, 4)] == "2026-12-02"
    assert fake_page.sheets["s_ybbb"]["cells"][(15, 0)] == "YBBB0014"
    assert (15, 2) not in fake_page.sheets["s_ybbb"]["cells"]

    # 已写入种名与日期的 YBBB0013 再次尝试写入必须被真实撞号拦截
    res_dup = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [item_13],
        verify_after_write=False,
    )
    assert res_dup.ok is False
    assert "已存在编号 YBBB0013" in res_dup.message

    # 将非 YBBB0014 编号写入已预铺 YBBB0014 的行，必须被防错位拦截
    res_mismatch = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [
            {
                **item_13,
                "sample_code": "YBBB0099",
                "position": "YBBB-AA-40~42",
            }
        ],
        verify_after_write=False,
    )
    assert res_mismatch.ok is False
    assert "已预铺其他编号 YBBB0014" in res_mismatch.message


def test_sync_run_snapshot_delete_prune_and_path_traversal_guard(tmp_path: Path) -> None:
    """验证同步快照单条清理、保留最近 N 条清理及快照目录路径穿越拦截。"""
    import json

    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    snapshots_dir = tmp_path / "snapshots"
    snapshots_dir.mkdir(parents=True, exist_ok=True)
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path),
        snapshots_dir=snapshots_dir,
    )

    conn = pipeline._connect()
    try:
        conn.execute(
            """
            INSERT INTO biobank_connectors (
                id, plugin_id, name, enabled, config_json, target_type
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("conn_test", "tencent_docs_browser", "测试连接器", 1, "{}", "strain_records"),
        )
        run_files: List[Path] = []
        for idx in range(1, 5):
            run_id = f"run_00{idx}"
            rel_file = Path("conn_test") / f"{run_id}.json"
            abs_file = snapshots_dir / rel_file
            abs_file.parent.mkdir(parents=True, exist_ok=True)
            abs_file.write_text(json.dumps({"run": run_id}), encoding="utf-8")
            run_files.append(abs_file)
            conn.execute(
                """
                INSERT INTO biobank_sync_runs (
                    id, connector_id, target_type, status, started_at, snapshot_rel_path
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, "conn_test", "strain_records", "success", f"2026-12-0{idx}T08:00:00Z", str(rel_file)),
            )

        outside_file = tmp_path / "outside_secret.txt"
        outside_file.write_text("do_not_touch", encoding="utf-8")
        conn.execute(
            """
            INSERT INTO biobank_sync_runs (
                id, connector_id, target_type, status, started_at, snapshot_rel_path
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("run_evil", "conn_test", "strain_records", "success", "2026-11-30T08:00:00Z", "../outside_secret.txt"),
        )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(ValueError, match="非法快照路径"):
        pipeline.delete_sync_run("run_evil")
    assert outside_file.exists() is True

    # 移除恶意路径测试行后测试单条删除与 keep_latest 保留清理
    conn = pipeline._connect()
    try:
        conn.execute("DELETE FROM biobank_sync_runs WHERE id = ?", ("run_evil",))
        conn.commit()
    finally:
        conn.close()

    res_single = pipeline.delete_sync_run("run_001")
    assert res_single["deleted_runs"] == 1
    assert res_single["deleted_files"] == 1
    assert run_files[0].exists() is False

    res_prune = pipeline.prune_sync_runs(keep_latest=2, connector_id="conn_test")
    assert res_prune["kept_runs"] == 2
    assert res_prune["deleted_runs"] == 1
    assert res_prune["deleted_files"] == 1
    assert run_files[1].exists() is False
    assert run_files[2].exists() is True
    assert run_files[3].exists() is True


def test_clear_strain_rows_remote_preserves_location_and_skips_example_row() -> None:
    """验证远端清理严禁删行、保留保存位置列、跳过表头与示例行并完成跨会话回读核验。"""
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers = [
        "编号",
        "标识",
        "种名",
        "保存位置",
        "入库时间",
        "菌株来源",
        "宿主样本",
    ]
    cells: Dict[tuple[int, int], Any] = {(0, c_idx): h for c_idx, h in enumerate(headers)}
    cells[(1, 0)] = "示例: HJBV0000"
    cells[(1, 2)] = "示例弧菌"
    cells[(1, 3)] = "HJBV-AA-01~03"
    # 实菌行（Excel 第 3 行 -> 0-based row 2）
    cells[(2, 0)] = "HJBV0127"
    cells[(2, 1)] = "-"
    cells[(2, 2)] = "哈维氏弧菌"
    cells[(2, 3)] = "HJBV-AD-82~84"
    cells[(2, 4)] = "2026-12-01"
    cells[(2, 5)] = "福建"
    cells[(2, 6)] = "海参"
    # 待清理行（Excel 第 4 行 -> 0-based row 3）
    cells[(3, 0)] = "HJBV0128"
    cells[(3, 1)] = "-"
    cells[(3, 2)] = "哈维氏弧菌"
    cells[(3, 3)] = "HJBV-AD-85~87"
    cells[(3, 4)] = "2026-12-02"
    cells[(3, 5)] = "青岛"
    cells[(3, 6)] = "海水"

    fake_page = _FakeExtendedWriterPage(
        {
            "s_sbx": {
                "sheet_id": "s_sbx",
                "title": "BioStation_HJBV_Sandbox",
                "index": 0,
                "row_count": 50,
                "col_count": len(headers),
                "cells": cells,
            }
        }
    )

    class _ClearVerifyConn:
        def _export_sheets_with_browser(
            self,
            config: Dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> List[tuple[SheetMeta, TabularDataset]]:
            del config, force_refresh
            sh_cells = fake_page.sheets["s_sbx"]["cells"]
            max_r = max(r for r, _ in sh_cells)
            rows = [
                [str(sh_cells.get((r, c), "")) for c in range(len(headers))]
                for r in range(1, max_r + 1)
            ]
            return [
                (
                    SheetMeta(sheet_id="s_sbx", title="BioStation_HJBV_Sandbox", row_count=max_r + 1, col_count=len(headers)),
                    TabularDataset(headers=headers, rows=rows, source_label="sbx"),
                )
            ]

    writer = TencentDocsBrowserWriter(
        browser_connector=_ClearVerifyConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_HJBV_Sandbox"},
        sheet_name_overrides={"HJBV": "BioStation_HJBV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )

    res = writer.clear_strain_rows_remote(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        [
            {"sample_code": "HJBV0128", "sheet_name": "HJBV", "remote_row_index": 4},
            {"sample_code": "HJBV0000", "sheet_name": "HJBV"},  # 示例行严禁清理
            {"sample_code": "HJBV9999", "sheet_name": "HJBV"},  # 远端不存在
        ],
    )
    assert res["verified"] is True
    assert res["cleared_codes"] == ["HJBV0128"]
    assert "HJBV0000" in res["skipped_not_found"]
    assert "HJBV9999" in res["skipped_not_found"]
    assert res["failed"] == []
    # 第 3 行业务列已清空，但第 3 行保存位置孔位保留，第 2 行与示例行完好无损
    assert (3, 0) not in cells
    assert (3, 2) not in cells
    assert (3, 4) not in cells
    assert cells[(3, 3)] == "HJBV-AD-85~87"
    assert cells[(2, 0)] == "HJBV0127"
    assert cells[(1, 0)] == "示例: HJBV0000"


def test_delete_strain_records_with_remote_aborts_local_on_failure_and_deletes_on_success(
    tmp_path: Path,
) -> None:
    """验证远端清理失败时本地记录及 16S 序列零删除防同步复活；远端成功后级联删除并清理序列。"""
    import json

    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import RemoteSheetWriter
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    seq_path = tmp_path / "sequences.db"
    snapshots_dir = tmp_path / "snapshots"
    snapshots_dir.mkdir(parents=True, exist_ok=True)

    strain_mgr = StrainDBManager(db_path)
    seq_mgr = SequenceDBManager(seq_path)
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path),
        snapshots_dir=snapshots_dir,
    )
    conn = pipeline._connect()
    try:
        conn.execute(
            """
            INSERT INTO biobank_connectors (
                id, plugin_id, name, enabled, config_json, target_type
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("conn_td", "tencent_docs_browser", "腾讯文档连接器", 1, "{}", "strain_records"),
        )
        conn.execute(
            """
            INSERT INTO records (
                id, name, sample_type, sample_code, code_genus, species, strain, source, added_at, metadata
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "rec_hjbv_128",
                "HJBV0128",
                "细菌",
                "HJBV0128",
                "HJBV",
                "哈维氏弧菌",
                "HJBV0128",
                "青岛",
                "2026-12-02",
                json.dumps({"remoteSync": {"connectorId": "conn_td", "sheetName": "HJBV"}, "remoteExcelRow": 130}),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    seq_mgr.save_sequence(
        {
            "id": "seq_hjbv_128",
            "sample_id": "rec_hjbv_128",
            "sample_code": "HJBV0128",
            "seq_type": "16S",
            "title": "HJBV0128_16S",
            "sequence": "ATCGATCGATCG",
        }
    )

    class _ToggleWriter(RemoteSheetWriter):
        def __init__(self) -> None:
            self.should_fail = True

        def write_strain_items(
            self,
            config: Dict[str, Any],
            secrets: Dict[str, Any],
            items: Any,
            *,
            verify_after_write: bool = True,
            scoped_sheets: Any = None,
        ) -> Any:
            del config, secrets, items, verify_after_write, scoped_sheets
            raise NotImplementedError

        def clear_strain_rows_remote(
            self,
            config: Dict[str, Any],
            items: Any,
            *,
            scoped_sheets: Any = None,
        ) -> Dict[str, Any]:
            del config, scoped_sheets
            if self.should_fail:
                return {
                    "cleared_codes": [],
                    "skipped_not_found": [],
                    "failed": [{"sample_code": "HJBV0128", "sheet_name": "HJBV", "reason": "远端网络断开"}],
                    "verified": False,
                }
            return {
                "cleared_codes": [str(it["sample_code"]) for it in items],
                "skipped_not_found": [],
                "failed": [],
                "verified": True,
            }

    fake_writer = _ToggleWriter()
    service = PreservationService(
        db_path=db_path,
        pipeline=pipeline,
        sequence_db=seq_mgr,
        remote_writer=fake_writer,
    )

    # 1. 远端清理失败：本地记录与 16S 序列必须原封保留
    res_fail = service.delete_strain_records_with_remote(["rec_hjbv_128"], sync_remote=True)
    assert res_fail["success"] is False
    assert res_fail["deleted_count"] == 0
    assert strain_mgr.get_record_by_id("rec_hjbv_128") is not None
    assert len(seq_mgr.load_sequences_by_sample("rec_hjbv_128")) == 1

    # 2. 远端清理成功：本地台账与关联 16S 序列应级联清理完毕
    fake_writer.should_fail = False
    res_ok = service.delete_strain_records_with_remote(["rec_hjbv_128"], sync_remote=True)
    assert res_ok["success"] is True
    assert res_ok["deleted_count"] == 1
    assert res_ok["remote_cleared_codes"] == ["HJBV0128"]
    assert strain_mgr.get_record_by_id("rec_hjbv_128") is None
    assert seq_mgr.load_sequences_by_sample("rec_hjbv_128") == []


def test_browser_login_session_expires_after_8_hours_and_clears_auth_state(tmp_path: Path) -> None:
    """验证腾讯文档直连账号登录态默认 8 小时有效，超时自动失效、清理认证缓存并拦截导出请求。"""
    import json
    import time

    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        DEFAULT_LOGIN_SESSION_TTL_SEC,
        TencentDocsBrowserConnector,
    )

    assert DEFAULT_LOGIN_SESSION_TTL_SEC == 8 * 3600
    connector = TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    cfg = {
        "doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001",
        "profile_name": "ttl_case",
    }
    profile_dir = connector.get_profile_dir("ttl_case")
    cookie_file = profile_dir / "Default" / "Network" / "Cookies"
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    cookie_file.write_text("mock_cookie_data", encoding="utf-8")
    local_storage_dir = profile_dir / "Default" / "Local Storage"
    local_storage_dir.mkdir(parents=True, exist_ok=True)
    (local_storage_dir / "0001.ldb").write_text("mock_ls", encoding="utf-8")
    export_cache = profile_dir / "export_cache.xlsx"
    export_cache.write_bytes(b"mock_xlsx")

    # 1. 已登录 7 小时 59 分钟（< 28800 秒）应仍有效并返回剩余秒数
    now = time.time()
    connector._save_login_status(
        "ttl_case",
        {
            "logged_in": True,
            "profile_name": "ttl_case",
            "profile_dir": str(profile_dir),
            "login_ts": now - (8 * 3600 - 60),
            "last_url": "https://docs.qq.com/sheet/DExampleSheetId0001",
            "message": "ok",
        },
    )
    active_status = connector.get_login_status(cfg)
    assert active_status["logged_in"] is True
    assert active_status["expired"] is False
    assert 50 <= int(active_status["remaining_sec"]) <= 65
    assert cookie_file.is_file() is True

    # 2. 超过 8 小时（28805 秒前登录）应立即判定失效并清理 Cookies/Local Storage/导出缓存
    connector._save_login_status(
        "ttl_case",
        {
            "logged_in": True,
            "profile_name": "ttl_case",
            "profile_dir": str(profile_dir),
            "login_ts": now - (8 * 3600 + 5),
            "last_url": "https://docs.qq.com/sheet/DExampleSheetId0001",
            "message": "ok",
        },
    )
    expired_status = connector.get_login_status(cfg)
    assert expired_status["logged_in"] is False
    assert expired_status["expired"] is True
    assert expired_status["remaining_sec"] == 0
    assert "8 小时" in expired_status["message"]
    assert cookie_file.exists() is False
    assert local_storage_dir.exists() is False
    assert export_cache.exists() is False

    persisted = json.loads((profile_dir / "session_state.json").read_text(encoding="utf-8"))
    assert persisted["logged_in"] is False
    assert persisted["expired"] is True

    with pytest.raises(PermissionError, match="8 小时"):
        connector._export_sheets_with_browser(cfg)


def test_lifecycle_cleanup_clears_all_tencent_docs_browser_sessions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证软件启动与关闭时统一清理所有腾讯文档直连登录记录与认证缓存。"""
    import json
    import time

    from src.backend import api_server
    from src.backend.services.biobank.connectors import tencent_docs_browser as td_mod
    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        TencentDocsBrowserConnector,
        clear_all_tencent_docs_browser_sessions,
    )

    profiles_root = tmp_path / "profiles"
    connector = TencentDocsBrowserConnector(profiles_root=profiles_root)
    now = time.time()

    for prof in ("default", "phage_sheet"):
        pdir = connector.get_profile_dir(prof)
        cfile = pdir / "Default" / "Network" / "Cookies"
        cfile.parent.mkdir(parents=True, exist_ok=True)
        cfile.write_text("secret_cookie", encoding="utf-8")
        ls_dir = pdir / "Default" / "Local Storage"
        ls_dir.mkdir(parents=True, exist_ok=True)
        (ls_dir / "token.ldb").write_text("secret_ls", encoding="utf-8")
        (pdir / "export_cache.xlsx").write_bytes(b"cached_xlsx")
        connector._save_login_status(
            prof,
            {
                "logged_in": True,
                "profile_name": prof,
                "profile_dir": str(pdir),
                "login_ts": now,
                "last_url": "https://docs.qq.com/sheet/DExampleSheetId0001",
                "message": "ok",
            },
        )

    cleaned = clear_all_tencent_docs_browser_sessions(profiles_root, reason="shutdown")
    assert cleaned == 2

    for prof in ("default", "phage_sheet"):
        pdir = connector.get_profile_dir(prof)
        assert (pdir / "Default" / "Network" / "Cookies").exists() is False
        assert (pdir / "Default" / "Local Storage").exists() is False
        assert (pdir / "export_cache.xlsx").exists() is False
        state = json.loads((pdir / "session_state.json").read_text(encoding="utf-8"))
        assert state["logged_in"] is False
        assert state["expired"] is False
        assert state["cleared_reason"] == "shutdown"

    # 校验 api_server 启动/退出钩子能够安全调用清理函数且不抛出异常
    monkeypatch.setattr(td_mod, "DEFAULT_PROFILES_ROOT", profiles_root)
    connector._save_login_status("default", {"logged_in": True, "login_ts": now})
    api_server._clear_biobank_browser_sessions_safely("startup")
    reloaded = json.loads((connector.get_profile_dir("default") / "session_state.json").read_text(encoding="utf-8"))
    assert reloaded["logged_in"] is False
    assert reloaded["cleared_reason"] == "startup"


def test_ensure_genus_sheet_creates_phage_18_col_template() -> None:
    """校验为噬菌体属码新建远端分表时采用 19 列标准噬菌体表头（含入库效价）且示例行位置在第 3 列。"""
    from src.backend.services.biobank.preservation_allocator import STANDARD_PHAGE_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    fake_page = _FakeExtendedWriterPage(
        {
            "s_sum": {
                "sheet_id": "s_sum",
                "title": "编码汇总",
                "index": 0,
                "row_count": 50,
                "col_count": 6,
                "cells": {(0, 0): "名称", (0, 1): "噬菌体"},
            }
        }
    )
    writer = TencentDocsBrowserWriter(
        allowed_sheet_names={"BioStation_XSPN_Sandbox"},
        sheet_name_overrides={"XSPN": "BioStation_XSPN_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )
    res = writer.ensure_genus_sheet(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        genus_code="XSPN",
        genus_cn="新属噬菌体",
        genus_latin="Newgenus",
    )
    assert res["ok"] is True
    assert res["created"] is True
    assert res["header_count"] == len(STANDARD_PHAGE_PRESERVATION_HEADERS) == 19
    assert STANDARD_PHAGE_PRESERVATION_HEADERS[10] == "最高扩增效价"
    assert STANDARD_PHAGE_PRESERVATION_HEADERS[11] == "入库效价"
    created_sh = next(s for s in fake_page.sheets.values() if s["title"] == "BioStation_XSPN_Sandbox")
    for c_idx, expected_hdr in enumerate(STANDARD_PHAGE_PRESERVATION_HEADERS):
        assert created_sh["cells"][(0, c_idx)] == expected_hdr
    assert created_sh["cells"][(1, 0)] == "示例：XSPN0000"
    assert created_sh["cells"][(1, 2)] == "XSPN-AA-00~00"


def test_update_strain_fields_remote_supports_phage_sheet_columns() -> None:
    """校验单字段更新支持噬菌体 18 列专属列名及 alias 映射。"""
    from src.backend.services.biobank.preservation_allocator import STANDARD_PHAGE_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers_18 = list(STANDARD_PHAGE_PRESERVATION_HEADERS)
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_18)}
    cells.update(
        {
            (1, 0): "示例：HJPV0000",
            (2, 0): "HJPV0001",
            (2, 2): "HJPV-AA-01~03",
            (2, 3): "2026-10-23",
            (2, 4): "副溶血弧菌噬菌体",
            (2, 6): "HP001",
        }
    )
    fake_page = _FakeExtendedWriterPage(
        {
            "s_sbx": {
                "sheet_id": "s_sbx",
                "title": "BioStation_HJPV_Sandbox",
                "index": 0,
                "row_count": 50,
                "col_count": len(headers_18),
                "cells": cells,
            }
        }
    )

    class _ExportConn:
        def _export_sheets_with_browser(
            self,
            config: Dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> List[tuple[SheetMeta, TabularDataset]]:
            del config, force_refresh
            sh_cells = fake_page.sheets["s_sbx"]["cells"]
            max_r = max(r for r, _ in sh_cells)
            col_cnt = len(headers_18)
            rows = [[str(sh_cells.get((r, c), "")) for c in range(col_cnt)] for r in range(1, max_r + 1)]
            return [
                (
                    SheetMeta(sheet_id="s_sbx", title="BioStation_HJPV_Sandbox", row_count=max_r + 1, col_count=col_cnt),
                    TabularDataset(headers=headers_18, rows=rows, source_label="sbx"),
                )
            ]

    writer = TencentDocsBrowserWriter(
        browser_connector=_ExportConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_HJPV_Sandbox"},
        sheet_name_overrides={"HJPV": "BioStation_HJPV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )
    res = writer.update_strain_fields_remote(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        sheet_name="HJPV",
        sample_code="HJPV0001",
        updates={
            "source": "湖北省武汉市",
            "growthTemp": "37",
            "maxTiter": "2.0e11",
            "storageTiter": "1.5e11",
            "hasDepolymeraseHalo": "是",
            "isBaseFormula": "否",
        },
        expected_excel_row=3,
    )
    assert res.ok is True
    assert res.verified is True
    assert fake_page.sheets["s_sbx"]["cells"][(2, 5)] == "湖北省武汉市"
    assert fake_page.sheets["s_sbx"]["cells"][(2, 9)] == "37"
    assert fake_page.sheets["s_sbx"]["cells"][(2, 10)] == "2.0e11"
    assert fake_page.sheets["s_sbx"]["cells"][(2, 11)] == "1.5e11"
    assert fake_page.sheets["s_sbx"]["cells"][(2, 16)] == "是"
    assert fake_page.sheets["s_sbx"]["cells"][(2, 17)] == "否"


def test_insert_phage_storage_titer_column_migrates_and_is_idempotent() -> None:
    """校验在既有 18 列噬菌体分表最高扩增效价右侧插入入库效价列并复制原值，且重跑幂等。"""
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    old_headers_18 = [
        "编号",
        "标识",
        "保存位置",
        "入库时间",
        "种名",
        "毒株来源",
        "噬菌体原始编号",
        "初始宿主菌编号",
        "最适宿主菌编号",
        "最适扩增温度",
        "最高扩增效价",
        "最适培养基条件",
        "生活习性",
        "是否验证",
        "是否测序",
        "是否有解聚环",
        "是否为基础方",
        "原编号（其他来源需填）",
    ]
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(old_headers_18)}
    cells.update(
        {
            (1, 0): "示例：QDPA0000",
            (1, 10): "8.5E+11",
            (1, 11): "2XLBS+0.1mol CaCl",
            (2, 0): "QDPA0001",
            (2, 6): "QP04",
            (2, 7): "QB27",
            (2, 10): "3.40E+11",
            (2, 11): "TSB",
            (3, 0): "QDPA0007",
            (3, 6): "QP59-1",
            (3, 7): "QB183",
            (3, 10): "",
        }
    )
    fake_page = _FakeExtendedWriterPage(
        {
            "s_sum": {
                "sheet_id": "s_sum",
                "title": "编码汇总",
                "index": 0,
                "row_count": 20,
                "col_count": 4,
                "cells": {(0, 0): "名称", (0, 1): "噬菌体"},
            },
            "s_qdpa": {
                "sheet_id": "s_qdpa",
                "title": "QDPA",
                "index": 1,
                "row_count": 50,
                "col_count": 18,
                "cells": cells,
            },
        }
    )
    writer = TencentDocsBrowserWriter(
        allowed_sheet_names={"QDPA"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )
    res1 = writer.insert_phage_storage_titer_column(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        target_sheets=["QDPA"],
        copy_from_max_titer=True,
    )
    assert res1["ok"] is True
    assert res1["migrated_sheets"] == ["QDPA"]
    sh_cells = fake_page.sheets["s_qdpa"]["cells"]
    assert sh_cells[(0, 10)] == "最高扩增效价"
    assert sh_cells[(0, 11)] == "入库效价"
    assert sh_cells[(0, 12)] == "最适培养基条件"
    assert sh_cells[(1, 10)] == "8.5E+11"
    assert sh_cells[(1, 11)] == "8.5E+11"
    assert sh_cells[(1, 12)] == "2XLBS+0.1mol CaCl"
    assert sh_cells[(2, 10)] == "3.40E+11"
    assert sh_cells[(2, 11)] == "3.40E+11"
    assert sh_cells[(2, 12)] == "TSB"
    assert sh_cells.get((3, 11), "") == ""

    # 幂等重跑：已存在入库效价列，不得再次插列
    res2 = writer.insert_phage_storage_titer_column(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        target_sheets=["QDPA"],
        copy_from_max_titer=True,
    )
    assert res2["ok"] is True
    assert res2["migrated_sheets"] == []
    assert res2["skipped_sheets"] == ["QDPA"]
    assert fake_page.sheets["s_qdpa"]["cells"][(0, 11)] == "入库效价"
    assert fake_page.sheets["s_qdpa"]["cells"][(0, 12)] == "最适培养基条件"


def test_clear_strain_rows_remote_preserves_location_col_on_phage_18_cols() -> None:
    """校验噬菌体 18 列表清理业务列时跳过第 3 列保存位置并完整清零两侧业务列。"""
    from src.backend.services.biobank.preservation_allocator import STANDARD_PHAGE_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers_18 = list(STANDARD_PHAGE_PRESERVATION_HEADERS)
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_18)}
    cells.update(
        {
            (1, 0): "示例：HJPV0000",
            (1, 2): "HJPV-AA-00~00",
            (2, 0): "HJPV0001",
            (2, 1): "-",
            (2, 2): "HJPV-AA-01~03",
            (2, 3): "2026-10-23",
            (2, 4): "副溶血弧菌噬菌体",
            (2, 6): "HP001",
            (2, 10): "20000000000",
            (2, 15): "是",
        }
    )
    fake_page = _FakeExtendedWriterPage(
        {
            "s_sbx": {
                "sheet_id": "s_sbx",
                "title": "BioStation_HJPV_Sandbox",
                "index": 0,
                "row_count": 50,
                "col_count": len(headers_18),
                "cells": cells,
            }
        }
    )

    class _ExportConn:
        def _export_sheets_with_browser(
            self,
            config: Dict[str, Any],
            *,
            force_refresh: bool = False,
        ) -> List[tuple[SheetMeta, TabularDataset]]:
            del config, force_refresh
            sh_cells = fake_page.sheets["s_sbx"]["cells"]
            max_r = max(r for r, _ in sh_cells)
            col_cnt = len(headers_18)
            rows = [[str(sh_cells.get((r, c), "")) for c in range(col_cnt)] for r in range(1, max_r + 1)]
            return [
                (
                    SheetMeta(sheet_id="s_sbx", title="BioStation_HJPV_Sandbox", row_count=max_r + 1, col_count=col_cnt),
                    TabularDataset(headers=headers_18, rows=rows, source_label="sbx"),
                )
            ]

    writer = TencentDocsBrowserWriter(
        browser_connector=_ExportConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"BioStation_HJPV_Sandbox"},
        sheet_name_overrides={"HJPV": "BioStation_HJPV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg,
            allowed_sheet_names=kw.get("allowed_sheet_names"),
            page=fake_page,
        ),
    )
    res = writer.clear_strain_rows_remote(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        [{"sample_code": "HJPV0001", "sheet_name": "HJPV", "remote_row_index": 3}],
    )
    assert res["verified"] is True
    assert res["cleared_codes"] == ["HJPV0001"]
    row2 = fake_page.sheets["s_sbx"]["cells"]
    assert row2.get((2, 2)) == "HJPV-AA-01~03"
    assert row2.get((2, 0), "") == ""
    assert row2.get((2, 6), "") == ""
    assert row2.get((2, 10), "") == ""
    assert row2.get((2, 15), "") == ""


def test_wait_until_saved_state_machine_live_verify_fast_path_and_url_cache_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验 wait_until_saved 状态机、同会话校验免二次导出及按 doc_url 隔离导出缓存。"""
    import time as time_mod
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter
    from src.backend.services.biobank.tencent_docs_sheet_db import TencentDocsSheetDBSession

    # 1. 真实页面模式（_injected_page=None）wait_until_saved 状态机：遇到保存失败立即中止，看到 saving->saved 立即确认
    class _SeqTipPage:
        def __init__(self, tips: List[str]) -> None:
            self._tips = list(tips)
            self._idx = 0

        def evaluate(self, js: str, arg: Any = None) -> Any:
            del js, arg
            val = self._tips[min(self._idx, len(self._tips) - 1)]
            self._idx += 1
            return val

    monkeypatch.setattr(time_mod, "sleep", lambda _s: None)
    sess = TencentDocsSheetDBSession({"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"})
    sess._page = _SeqTipPage(["正在保存...", "保存失败，网络断开"])
    res_err = sess.wait_until_saved(timeout_sec=5.0)
    assert res_err["saved"] is False
    assert res_err["network_error"] is True

    sess._page = _SeqTipPage(["已保存"])
    sess.mark_pre_mutation_state()
    sess._page = _SeqTipPage(["正在保存...", "已保存 刚刚"])
    res_ok = sess.wait_until_saved(timeout_sec=5.0)
    assert res_ok["saved"] is True
    assert res_ok["transitioned"] is True

    # 2. 写后 wait_until_saved 返回 saved=True 时走同会话实时校验，不冷启动二次 _export_sheets_with_browser
    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_20)}
    cells.update({(1, 0): "示例：HJBV0000", (1, 1): "-", (1, 2): "Vibrio example", (1, 3): "HJBV-AA-00~00"})
    fake_page = _FakeExtendedWriterPage(
        {"s_sbx": {"sheet_id": "s_sbx", "title": "BioStation_HJBV_Sandbox", "index": 0, "row_count": 6000, "col_count": 20, "cells": cells}}
    )
    export_called = 0

    class _CountingConn(TencentDocsBrowserConnector):
        def _export_sheets_with_browser(self, config: Dict[str, Any], *, force_refresh: bool = False):
            nonlocal export_called
            export_called += 1
            return []

    conn_inst = _CountingConn(profiles_root=tmp_path / "profiles")
    writer = TencentDocsBrowserWriter(
        browser_connector=conn_inst,
        allowed_sheet_names={"BioStation_HJBV_Sandbox"},
        sheet_name_overrides={"HJBV": "BioStation_HJBV_Sandbox"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg, allowed_sheet_names=kw.get("allowed_sheet_names"), page=fake_page
        ),
    )

    # 5000+ 空行网格不再误报 truncated=True
    with writer._open_session({"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"}) as db:
        live = db.read_sheet_live("BioStation_HJBV_Sandbox")
        assert live["truncated"] is False

    item_ok = {
        "sample_code": "HJBV0001",
        "genus_code": "HJBV",
        "sheet_name": "HJBV",
        "source_flag": "-",
        "species_cn": "溶藻弧菌",
        "position": "HJBV-AA-01~03",
        "storage_date": "2026-12-02",
        "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
    }
    res_fast = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"}, {}, [item_ok], verify_after_write=True
    )
    assert res_fast.ok is True
    assert res_fast.verified is True
    assert res_fast.details.get("verify_channel") == "live_session"
    assert export_called == 0

    # 3. 按 doc_url 哈希隔离导出缓存 + invalidate_cached_export 精确失效
    xlsx_bytes = _build_synthetic_xlsx_bytes()
    p1 = tmp_path / "doc1.xlsx"
    p2 = tmp_path / "doc2.xlsx"
    p1.write_bytes(xlsx_bytes)
    p2.write_bytes(xlsx_bytes)
    pdir = conn_inst.get_profile_dir("default")
    url1 = "https://docs.qq.com/sheet/DExampleSheetId0001"
    url2 = "https://docs.qq.com/sheet/DExampleSheetId0002"
    conn_inst._write_cached_export(pdir, url1, p1)
    conn_inst._write_cached_export(pdir, url2, p2)
    assert len(conn_inst.read_cached_export_indexed({"doc_url": url1})) >= 1
    assert len(conn_inst.read_cached_export_indexed({"doc_url": url2})) >= 1
    conn_inst.invalidate_cached_export({"doc_url": url1})
    assert conn_inst.read_cached_export_indexed({"doc_url": url1}) == []
    assert len(conn_inst.read_cached_export_indexed({"doc_url": url2})) >= 1


def test_cross_sheet_rollback_idempotent_retry_clear_guard_and_empty_sheet_repair() -> None:
    """回归：跨表写入中断自动回滚、重试幂等跳过、整表清零与残余校验拦截、半建表销毁及空壳自愈、ds=None校验报错。"""
    from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter
    from src.backend.services.biobank.tencent_docs_sheet_db import TencentDocsSheetDBSession

    headers_20 = list(STANDARD_PRESERVATION_HEADERS) + ["市面产品裂解测试（XXX产品+可裂解/不裂解）"]
    hjbv_cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_20)}
    hjbv_cells.update({(1, 0): "示例：HJBV0000", (1, 1): "-", (1, 2): "Vibrio example", (1, 3): "HJBV-AA-00~00"})
    qdba_cells: Dict[tuple[int, int], Any] = {(0, idx): h for idx, h in enumerate(headers_20)}
    qdba_cells.update({(1, 0): "示例：QDBA0000", (1, 1): "-", (1, 2): "Aeromonas example", (1, 3): "QDBA-AA-00~00"})

    class _FailOnQdbaWritePage(_FakeExtendedWriterPage):
        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "api.setRangeValue" in js and (arg or {}).get("sheetId") == "s_qdba":
                return {"ok": False, "error": "模拟第 2 张表网络断连"}
            return super().evaluate(js, arg)

    fake_page = _FailOnQdbaWritePage(
        {
            "s_hjbv": {"sheet_id": "s_hjbv", "title": "HJBV", "index": 0, "row_count": 50, "col_count": 20, "cells": dict(hjbv_cells)},
            "s_qdba": {"sheet_id": "s_qdba", "title": "QDBA", "index": 1, "row_count": 50, "col_count": 20, "cells": dict(qdba_cells)},
            "s_empty_shell": {"sheet_id": "s_empty_shell", "title": "YBBB", "index": 2, "row_count": 50, "col_count": 20, "cells": {}},
        }
    )

    class _DummyConn:
        def _export_sheets_with_browser(self, config: Dict[str, Any], *, force_refresh: bool = False):
            del config, force_refresh
            return [(SheetMeta(sheet_id="other", title="Other", row_count=1, col_count=1), TabularDataset(headers=["编号"], rows=[], source_label="x"))]

    writer = TencentDocsBrowserWriter(
        browser_connector=_DummyConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"HJBV", "QDBA", "YBBB", "LDPP"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg, allowed_sheet_names=kw.get("allowed_sheet_names"), page=fake_page
        ),
    )

    # 1. 跨表写回第 2 表断网，自动回滚第 1 表 HJBV 写入，不留半写
    item_h = {
        "sample_code": "HJBV0001", "genus_code": "HJBV", "sheet_name": "HJBV",
        "source_flag": "-", "species_cn": "溶藻弧菌", "position": "HJBV-AA-01~03", "storage_date": "2026-12-02",
        "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
    }
    item_q = {
        "sample_code": "QDBA0001", "genus_code": "QDBA", "sheet_name": "QDBA",
        "source_flag": "-", "species_cn": "嗜水气单胞菌", "position": "QDBA-AA-01~03", "storage_date": "2026-12-02",
        "metadata": {"isVerified": "是", "isSequenced": "否", "isAmplificationHost": "否"},
    }
    res_rb = writer.write_strain_items({"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"}, {}, [item_h, item_q])
    assert res_rb.ok is False
    assert res_rb.details.get("error_code") == "write_rolled_back"
    assert res_rb.details.get("rolled_back") is True
    assert (2, 0) not in fake_page.sheets["s_hjbv"]["cells"]

    # 2. allow_idempotent_existing=True 对已落盘记录幂等跳过并续写余下条目
    res_first = writer.write_strain_items({"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"}, {}, [item_h])
    assert res_first.ok is True
    item_h2 = {**item_h, "sample_code": "HJBV0002", "position": "HJBV-AA-04~06"}
    res_retry = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [item_h, item_h2],
        allow_idempotent_existing=True,
    )
    assert res_retry.ok is True
    assert set(res_retry.synced_codes) == {"HJBV0001", "HJBV0002"}
    assert res_retry.details.get("idempotent_skipped_codes") == ["HJBV0001"]

    # 3. update_strain_fields_remote 在保存不确定且导出缺表(ds is None)时严禁误判成功
    orig_wait = TencentDocsSheetDBSession.wait_until_saved
    TencentDocsSheetDBSession.wait_until_saved = lambda self, timeout_sec=12.0: {"saved": False, "status_text": "saving"}  # type: ignore[method-assign]
    try:
        res_upd_miss = writer.update_strain_fields_remote(
            {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
            {},
            sheet_name="HJBV",
            sample_code="HJBV0001",
            updates={"source": "青岛"},
        )
        assert res_upd_miss.ok is False
        assert res_upd_miss.details.get("error_code") == "verify_failed"
    finally:
        TencentDocsSheetDBSession.wait_until_saved = orig_wait  # type: ignore[method-assign]

    # 4. 空壳坏表 YBBB 自动补全修复；新建表 LDPP 写表头失败自动 delete_sheet 回滚
    res_rep = writer.ensure_genus_sheet(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        genus_code="YBBB",
        genus_cn="芽孢杆菌属",
        register_in_summary=False,
    )
    assert res_rep["ok"] is True
    assert res_rep.get("repaired") is True
    assert fake_page.sheets["s_empty_shell"]["cells"][(0, 0)] == "编号"

    class _FailHeaderAfterCreatePage(_FakeExtendedWriterPage):
        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "api.setRangeValue" in js:
                target_sid = str((arg or {}).get("sheetId") or "")
                sh_obj = self.sheets.get(target_sid)
                if sh_obj and sh_obj.get("title") == "LDPP":
                    return {"ok": False, "error": "模拟写表头失败"}
            return super().evaluate(js, arg)

    fail_create_page = _FailHeaderAfterCreatePage(dict(fake_page.sheets))
    writer_fail_create = TencentDocsBrowserWriter(
        browser_connector=_DummyConn(),  # type: ignore[arg-type]
        allowed_sheet_names={"LDPP"},
        session_factory=lambda cfg, **kw: TencentDocsSheetDBSession(
            cfg, allowed_sheet_names=kw.get("allowed_sheet_names"), page=fail_create_page
        ),
    )
    res_fail_sheet = writer_fail_create.ensure_genus_sheet(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        genus_code="LDPP",
        genus_cn="邻单胞菌属",
        register_in_summary=False,
    )
    assert res_fail_sheet["ok"] is False
    assert res_fail_sheet.get("rolled_back") is True
    assert all(s["title"] != "LDPP" for s in fail_create_page.sheets.values())

    # 5. _is_cleared_grid_row_clean 拦截第2段业务列残留
    class _DirtySecondHalfConn:
        def _export_sheets_with_browser(self, config: Dict[str, Any], *, force_refresh: bool = False):
            del config, force_refresh
            dirty_row = ["" for _ in range(len(headers_20))]
            dirty_row[3] = "HJBV-AA-01~03"
            dirty_row[6] = "残留来源未清空"
            return [
                (
                    SheetMeta(sheet_id="s_hjbv", title="HJBV", row_count=3, col_count=20),
                    TabularDataset(headers=headers_20, rows=[dirty_row], source_label="x"),
                )
            ]

    writer_verify = TencentDocsBrowserWriter(browser_connector=_DirtySecondHalfConn())  # type: ignore[arg-type]
    cleared_c, failed_c = writer_verify._verify_cleared_rows_export(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        [{"sample_code": "HJBV0001", "sheet_name": "HJBV", "row_idx": 2, "loc_val": "HJBV-AA-01~03"}],
    )
    assert cleared_c == []
    assert len(failed_c) == 1


def test_export_submenu_delayed_render_and_spreadsheet_app_wait_graceful_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验导出子菜单延迟渲染不误点关闭、_wait_spreadsheet_app_ready 正常就绪与 Smartsheet 超时降级兼容。"""
    import sys
    import time as time_mod
    from contextlib import contextmanager
    from src.backend.services.biobank.connectors import tencent_docs_browser as td_mod
    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        TencentDocsBrowserConnector,
        _wait_spreadsheet_app_ready,
    )

    monkeypatch.setattr(time_mod, "sleep", lambda _s: None)
    conn = TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")

    # 1. 点击文件菜单后，导出子菜单在第 2 次轮询才渲染可见；且第 2 轮进入时若已可见不得重复点击文件菜单误关闭
    class _DelayedLocator:
        def __init__(self, selector: str, state: Dict[str, Any]) -> None:
            self.selector = selector
            self.state = state

        @property
        def first(self) -> "_DelayedLocator":
            return self

        def count(self) -> int:
            return 1

        def is_visible(self) -> bool:
            if self.selector == ".menu-button-file":
                return True
            if self.selector == ".mainmenu-submenu-exportAs":
                self.state["sub_checks"] += 1
                return self.state["menu_open"] and self.state["sub_checks"] >= 2
            if self.selector == ".mainmenu-item-export-local":
                return bool(self.state["local_open"])
            return False

        def click(self, timeout: int = 3000) -> None:
            del timeout
            if self.selector == ".menu-button-file":
                # 模拟切换菜单开关：再次点击会关闭！
                self.state["menu_open"] = not self.state["menu_open"]
                self.state["file_clicks"] += 1
            elif self.selector == ".mainmenu-item-export-local":
                self.state["local_clicked"] += 1

        def hover(self, timeout: int = 3000) -> None:
            del timeout
            if self.selector == ".mainmenu-submenu-exportAs":
                self.state["local_open"] = True

    class _DummyDownload:
        suggested_filename = "strain_export.xlsx"

        def save_as(self, path: str) -> None:
            Path(path).write_bytes(_build_synthetic_xlsx_bytes())

    class _DelayedExportPage:
        def __init__(self) -> None:
            self.url = "https://docs.qq.com/sheet/DExampleSheetId0001"
            self.state: Dict[str, Any] = {
                "menu_open": False,
                "sub_checks": 0,
                "local_open": False,
                "file_clicks": 0,
                "local_clicked": 0,
            }
            self.wait_fn_called = 0

        def locator(self, selector: str) -> _DelayedLocator:
            return _DelayedLocator(selector, self.state)

        def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 45000) -> None:
            del url, wait_until, timeout

        def wait_for_selector(self, selector: str, timeout: int = 15000) -> None:
            del selector, timeout

        def wait_for_function(self, js: str, timeout: int = 20000) -> None:
            del js, timeout
            self.wait_fn_called += 1

        @contextmanager
        def expect_download(self, timeout: int = 45000):
            del timeout

            class _DLInfo:
                value = _DummyDownload()

            yield _DLInfo()

    page = _DelayedExportPage()
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir(parents=True, exist_ok=True)
    out_path = conn._try_trigger_xlsx_export(page, dl_dir, 45)
    assert out_path is not None and out_path.is_file()
    assert page.state["file_clicks"] == 1
    assert page.state["local_clicked"] == 1

    # 2. _wait_spreadsheet_app_ready 在 wait_for_function 超时时平滑降级不抛异常（兼容 Smartsheet）
    class _SmartsheetLikePage:
        def wait_for_function(self, js: str, timeout: int = 20000) -> None:
            del js, timeout
            raise RuntimeError("Timeout 20000ms exceeded while waiting for SpreadsheetApp")

    _wait_spreadsheet_app_ready(_SmartsheetLikePage())

    # 3. 验证 _export_sheets_with_browser 全流程会先等待 SpreadsheetApp 再触发导出
    monkeypatch.setattr(td_mod, "get_launch_options", lambda headless_override=True: {"headless": headless_override})
    monkeypatch.setattr(conn, "_ensure_browser_ready", lambda: {"chromium_complete": True})
    monkeypatch.setattr(conn, "get_login_status", lambda cfg: {"logged_in": True})

    class _FakeCtx:
        def __init__(self, pg: Any) -> None:
            self.pages = [pg]

        def close(self) -> None:
            pass

    class _FakePW:
        def __enter__(self) -> "_FakePW":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    from types import SimpleNamespace
    page2 = _DelayedExportPage()
    monkeypatch.setattr(td_mod, "_open_persistent_context", lambda *a, **kw: _FakeCtx(page2))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=lambda: _FakePW()))
    exported = conn._export_sheets_with_browser(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        force_refresh=True,
    )
    assert page2.wait_fn_called == 1
    assert len(exported) >= 1


def test_export_menu_selectors_avoid_loose_download_substring() -> None:
    """宽松触发器不得再用裸 text=下载（子串匹配会误命中只读提示/客户端下载入口）。"""
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector

    assert TencentDocsBrowserConnector._EXPORT_TRIGGER_STRICT == (".mainmenu-submenu-exportAs",)
    assert all(item != "text=下载" for item in TencentDocsBrowserConnector._EXPORT_TRIGGER_LOOSE)
    assert all(item != "text=下载" for item in TencentDocsBrowserConnector._LOCAL_XLSX_SELECTORS)
    assert any("本地" in item for item in TencentDocsBrowserConnector._LOCAL_XLSX_SELECTORS)


def test_export_failure_diagnostics_snapshot_written_and_pruned(tmp_path: Path) -> None:
    """失败诊断需落盘 JSON + 截图，并且只保留最近 5 份。"""
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector

    class _ShotPage:
        url = "https://docs.qq.com/sheet/DExampleSheetId0001"

        def evaluate(self, script: str) -> List[str]:
            del script
            return ["导出为", "本地Excel表格", "下载客户端"]

        def screenshot(self, path: str, full_page: bool = False) -> None:
            del full_page
            Path(path).write_bytes(b"png-bytes")

    profile_dir = tmp_path / "profiles" / "default"
    debug_root = profile_dir / "export_debug"
    for idx in range(6):
        (debug_root / f"fail_2020010{idx}_000000").mkdir(parents=True)
    conn = TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    conn._last_export_stage = "local_xlsx_not_found"
    conn._last_export_error = None
    conn._last_export_diag = {"menu_texts": ["导出为"]}

    out = conn._capture_export_diagnostics(
        _ShotPage(),
        profile_dir,
        "https://docs.qq.com/sheet/DExampleSheetId0001",
        "https://docs.qq.com/sheet/DExampleSheetId0001",
    )

    assert out is not None
    payload = json.loads((out / "diagnostics.json").read_text(encoding="utf-8"))
    assert payload["stage"] == "local_xlsx_not_found"
    assert payload["diagnostics"]["menu_texts"] == ["导出为"]
    assert (out / "page.png").read_bytes() == b"png-bytes"
    remaining = sorted(item.name for item in debug_root.iterdir() if item.is_dir())
    assert len(remaining) == 5
    assert out.name in remaining


def test_export_refreshes_page_once_when_menu_initially_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首轮找不到文件菜单时应刷新页面重试一次，而不是直接报 500。"""
    import time as time_mod
    from contextlib import contextmanager
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector

    monkeypatch.setattr(time_mod, "sleep", lambda _s: None)

    class _RetryDownload:
        suggested_filename = "retry_export.xlsx"

        def save_as(self, path: str) -> None:
            Path(path).write_bytes(_build_synthetic_xlsx_bytes())

    class _RetryLocator:
        def __init__(self, selector: str, page: "_RetryPage") -> None:
            self.selector = selector
            self.page = page

        @property
        def first(self) -> "_RetryLocator":
            return self

        def count(self) -> int:
            return 1

        def is_visible(self) -> bool:
            if not self.page.menu_ready:
                return False
            return self.selector in (
                ".menu-button-file",
                ".mainmenu-submenu-exportAs",
                ".mainmenu-item-export-local",
            )

        def click(self, timeout: int = 3000) -> None:
            del timeout

        def hover(self, timeout: int = 3000) -> None:
            del timeout

    class _RetryPage:
        url = "https://docs.qq.com/sheet/DExampleSheetId0001"

        def __init__(self) -> None:
            self.menu_ready = False
            self.reloads = 0

        def locator(self, selector: str) -> _RetryLocator:
            return _RetryLocator(selector, self)

        def reload(self, wait_until: str = "domcontentloaded", timeout: int = 45000) -> None:
            del wait_until, timeout
            self.reloads += 1
            self.menu_ready = True

        def wait_for_function(self, js: str, timeout: int = 20000) -> None:
            del js, timeout

        @contextmanager
        def expect_download(self, timeout: int = 45000):
            del timeout

            class _Info:
                value = _RetryDownload()

            yield _Info()

    conn = TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    page = _RetryPage()
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir(parents=True, exist_ok=True)

    out_path = conn._try_trigger_xlsx_export(page, dl_dir, 45)

    assert page.reloads == 1
    assert out_path is not None and out_path.is_file()


def test_export_reports_menu_not_found_without_reload_support(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """页面不支持 reload 时只记录 menu_not_found，不得抛异常或误报导出成功。"""
    from src.backend.services.biobank.connectors import tencent_docs_browser as td_mod
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector

    monkeypatch.setattr(td_mod, "_wait_first_visible_locator", lambda *args, **kwargs: None)

    class _NoMenuPage:
        url = "https://docs.qq.com/sheet/DExampleSheetId0001"

    conn = TencentDocsBrowserConnector(profiles_root=tmp_path / "profiles")
    out_path = conn._try_trigger_xlsx_export(_NoMenuPage(), tmp_path, 45)

    assert out_path is None
    assert conn._last_export_stage == "menu_not_found"
    assert conn._last_export_error is None


def test_write_strain_items_recovers_from_lazy_hydration_stale_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers = list(STANDARD_PRESERVATION_HEADERS)
    cold_grid = [
        headers,
        ["示例菌株", "-", "大肠杆菌", "Escherichia coli", "E.coli", "2026-01-01", "示例", "示例", "示例", "37", "", "", "", "HJBV-AA-01~03"],
    ]
    hydrated_grid = [
        *cold_grid,
        ["NMBC0001", "-", "弗氏柠檬酸杆菌", "Citrobacter freundii", "OLD-1", "2026-10-01", "青岛", "海水", "鱼", "37", "", "", "", "NMBC-AA-01~03"],
    ]

    class _LazyHydrationDb:
        def __init__(self) -> None:
            self.grid = [list(r) for r in cold_grid]
            self.read_calls: List[bool] = []
            self.batch_writes: List[tuple[str, List[CellUpdate]]] = []

        def __enter__(self) -> "_LazyHydrationDb":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def list_sheets_live(self) -> List[Dict[str, Any]]:
            return [{"sheet_id": "s_nmbc", "title": "NMBC", "index": 0}]

        def read_sheet_live(self, sheet_name: str, *, wait_stable: bool = False) -> Dict[str, Any]:
            assert sheet_name == "NMBC"
            self.read_calls.append(wait_stable)
            return {
                "sheet_name": "NMBC",
                "headers": headers,
                "raw_grid": [list(r) for r in self.grid],
                "formatted_grid": [list(r) for r in self.grid],
                "truncated": False,
            }

        def read_cells_batch_live(
            self,
            sheet_name: str,
            coords: List[tuple[int, int]],
        ) -> Dict[tuple[int, int], Dict[str, Any]]:
            assert sheet_name == "NMBC"
            # 模拟首次切页后刚过几百毫秒前端把第 3 行水合完整
            if len(self.grid) < len(hydrated_grid):
                self.grid = [list(r) for r in hydrated_grid]
            out: Dict[tuple[int, int], Dict[str, Any]] = {}
            for r, c in coords:
                val = self.grid[r][c] if r < len(self.grid) and c < len(self.grid[r]) else ""
                out[(r, c)] = {"display": val}
            return out

        def batch_set_cells(self, sheet_name: str, updates: List[CellUpdate]) -> Any:
            self.batch_writes.append((sheet_name, list(updates)))
            for u in updates:
                while len(self.grid) <= u.row:
                    self.grid.append([""] * len(headers))
                while len(self.grid[u.row]) <= u.col:
                    self.grid[u.row].append("")
                self.grid[u.row][u.col] = "" if u.value is None else str(u.value)
            from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

            return SheetMutationResult(ok=True, operation="batch_set_cells", sheet_name=sheet_name, verified=True)

        def wait_until_saved(self, timeout_sec: float = 12.0) -> Dict[str, Any]:
            del timeout_sec
            return {"saved": True}

    fake_db = _LazyHydrationDb()
    writer = TencentDocsBrowserWriter(session_factory=lambda *a, **kw: fake_db)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    item = {
        "sample_code": "NMBC0002",
        "genus_code": "NMBC",
        "sheet_name": "NMBC",
        "source_flag": "-",
        "species_cn": "弗氏柠檬酸杆菌",
        "species_latin": "Citrobacter freundii",
        "original_code": "2707-4",
        "storage_date": "2026-12-07",
        "country": "青岛",
        "source": "海水",
        "host": "鱼",
        "growth_temp": "37",
        "position": "NMBC-AA-04~06",
    }
    res = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [item],
        verify_after_write=True,
    )
    assert res.ok is True
    assert res.synced_codes == ["NMBC0002"]
    assert fake_db.read_calls == [False, True, True] or fake_db.read_calls[:2] == [False, True]
    assert len(fake_db.batch_writes) == 1
    assert all(u.row == 3 for u in fake_db.batch_writes[0][1])
    assert fake_db.grid[2][0] == "NMBC0001"
    assert fake_db.grid[3][0] == "NMBC0002"


def test_write_strain_items_still_aborts_on_persistent_occupancy_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    headers = list(STANDARD_PRESERVATION_HEADERS)

    class _AlwaysRacedDb:
        def __init__(self) -> None:
            self.batch_calls = 0

        def __enter__(self) -> "_AlwaysRacedDb":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def list_sheets_live(self) -> List[Dict[str, Any]]:
            return [{"sheet_id": "s_qdba", "title": "QDBA", "index": 0}]

        def read_sheet_live(self, sheet_name: str, *, wait_stable: bool = False) -> Dict[str, Any]:
            del sheet_name, wait_stable
            return {
                "sheet_name": "QDBA",
                "headers": headers,
                "raw_grid": [headers],
                "formatted_grid": [headers],
                "truncated": False,
            }

        def read_cells_batch_live(
            self,
            sheet_name: str,
            coords: List[tuple[int, int]],
        ) -> Dict[tuple[int, int], Dict[str, Any]]:
            del sheet_name
            return {(r, c): {"display": "OTHER9999"} for r, c in coords}

        def batch_set_cells(self, sheet_name: str, updates: List[CellUpdate]) -> Any:
            del sheet_name, updates
            self.batch_calls += 1
            raise AssertionError("发现持续并发占用时绝对不能调用 batch_set_cells")

    fake_db = _AlwaysRacedDb()
    writer = TencentDocsBrowserWriter(session_factory=lambda *a, **kw: fake_db)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    item = {
        "sample_code": "QDBA0163",
        "genus_code": "QDBA",
        "sheet_name": "QDBA",
        "source_flag": "-",
        "species_cn": "维氏气单胞菌",
        "species_latin": "Aeromonas veronii",
        "original_code": "2707-2",
        "storage_date": "2026-12-07",
        "country": "青岛",
        "source": "海水",
        "host": "鱼",
        "growth_temp": "37",
        "position": "QDBA-AA-01~03",
    }
    res = writer.write_strain_items(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        {},
        [item],
        verify_after_write=False,
    )
    assert res.ok is False
    assert fake_db.batch_calls == 0
    assert "并发占用" in res.message


def test_wait_sheet_data_stable_waits_for_growing_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshots = [
        (2, 1, 14),
        (28, 27, 14),
        (28, 27, 14),
    ]
    probe_idx = {"i": 0}

    class _HydrationPage(_FakeExtendedWriterPage):
        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "__probeSignature" in js:
                idx = min(probe_idx["i"], len(snapshots) - 1)
                probe_idx["i"] += 1
                non_empty, last_row, h_cols = snapshots[idx]
                return {"found": True, "non_empty_rows": non_empty, "last_row": last_row, "header_cols": h_cols}
            return super().evaluate(js, arg)

    page = _HydrationPage(
        {
            "s_qdba": {
                "sheet_id": "s_qdba",
                "title": "QDBA",
                "index": 0,
                "row_count": 100,
                "col_count": 20,
                "cells": {(0, 0): "编号", (2, 0): "QDBA0001"},
            }
        }
    )
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"QDBA"},
        page=page,
    ) as db:
        monkeypatch.setattr("time.sleep", lambda _s: None)
        db._wait_sheet_data_stable(page, "QDBA", timeout_sec=3.0)
        assert probe_idx["i"] == 3
        live = db.read_sheet_live("QDBA", wait_stable=True)
        assert live["sheet_name"] == "QDBA"


def test_session_enter_does_not_require_menu_button_file_and_uses_extended_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from types import SimpleNamespace
    from src.backend.services.biobank.connectors import tencent_docs_browser as td_mod
    from src.backend.services.biobank import tencent_docs_sheet_db as db_mod

    class _NoMenuButtonPage:
        def __init__(self) -> None:
            self.url = "https://docs.qq.com/sheet/DExampleSheetId0001"
            self.wait_fn_timeouts: List[int] = []
            self.wait_selector_calls: List[str] = []

        def set_default_timeout(self, ms: int) -> None:
            del ms

        def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 45000) -> None:
            del url, wait_until, timeout

        def wait_for_selector(self, selector: str, timeout: int = 15000) -> None:
            self.wait_selector_calls.append(selector)
            raise RuntimeError(f"Timeout {timeout}ms exceeded while waiting for {selector}")

        def wait_for_function(self, js: str, timeout: int = 20000) -> None:
            del js
            self.wait_fn_timeouts.append(timeout)

    fake_page = _NoMenuButtonPage()

    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = [fake_page]

        def close(self) -> None:
            pass

    class _FakePW:
        def __enter__(self) -> "_FakePW":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    class _FakeLock:
        def acquire(self, blocking: bool = True, timeout: float = 120.0) -> bool:
            del blocking, timeout
            return True

        def release(self) -> None:
            pass

    conn = td_mod.TencentDocsBrowserConnector()
    monkeypatch.setattr(conn, "get_login_status", lambda cfg: {"logged_in": True})
    monkeypatch.setattr(conn, "get_profile_dir", lambda name="default": tmp_path)
    monkeypatch.setattr(conn, "_ensure_browser_ready", lambda: {"chromium_complete": True})
    monkeypatch.setattr(db_mod, "get_tencent_docs_profile_lock", lambda _dir: _FakeLock())
    monkeypatch.setattr(td_mod, "_open_persistent_context", lambda *a, **kw: _FakeCtx())
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=lambda: _FakePW()))
    monkeypatch.setattr("time.sleep", lambda _s: None)

    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        browser_connector=conn,
        timeout_sec=45,
    ) as db:
        assert db._page is fake_page
    assert fake_page.wait_selector_calls == []
    assert fake_page.wait_fn_timeouts and max(fake_page.wait_fn_timeouts) >= 35000


def test_session_enter_recovers_from_navigation_context_destroyed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    from types import SimpleNamespace
    from src.backend.services.biobank.connectors import tencent_docs_browser as td_mod
    from src.backend.services.biobank import tencent_docs_sheet_db as db_mod

    class _RedirectingPage:
        def __init__(self) -> None:
            self.url = "https://docs.qq.com/sheet/DExampleSheetId0001"
            self.wait_fn_calls = 0
            self.load_state_calls = 0

        def set_default_timeout(self, ms: int) -> None:
            del ms

        def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 45000) -> None:
            del url, wait_until, timeout

        def wait_for_load_state(self, state: str = "domcontentloaded", timeout: int = 10000) -> None:
            del state, timeout
            self.load_state_calls += 1

        def wait_for_function(self, js: str, timeout: int = 20000) -> None:
            del timeout
            self.wait_fn_calls += 1
            # 确认不再因 URL 含 'auth' 误早退
            assert "includes('auth')" not in js
            if self.wait_fn_calls == 1:
                raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation")

    fake_page = _RedirectingPage()

    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = [fake_page]

        def close(self) -> None:
            pass

    class _FakePW:
        def __enter__(self) -> "_FakePW":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    class _FakeLock:
        def acquire(self, blocking: bool = True, timeout: float = 120.0) -> bool:
            del blocking, timeout
            return True

        def release(self) -> None:
            pass

    conn = td_mod.TencentDocsBrowserConnector()
    monkeypatch.setattr(conn, "get_login_status", lambda cfg: {"logged_in": True})
    monkeypatch.setattr(conn, "get_profile_dir", lambda name="default": tmp_path)
    monkeypatch.setattr(conn, "_ensure_browser_ready", lambda: {"chromium_complete": True})
    monkeypatch.setattr(db_mod, "get_tencent_docs_profile_lock", lambda _dir: _FakeLock())
    monkeypatch.setattr(td_mod, "_open_persistent_context", lambda *a, **kw: _FakeCtx())
    monkeypatch.setitem(sys.modules, "playwright.sync_api", SimpleNamespace(sync_playwright=lambda: _FakePW()))
    monkeypatch.setattr("time.sleep", lambda _s: None)

    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        browser_connector=conn,
        timeout_sec=45,
    ) as db:
        assert db._page is fake_page
    assert fake_page.wait_fn_calls == 2
    assert fake_page.load_state_calls >= 1


def test_readonly_evaluate_retries_on_navigation_context_destroyed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _TransientNavPage(_FakeExtendedWriterPage):
        def __init__(self) -> None:
            super().__init__(
                {
                    "s_qdba": {
                        "sheet_id": "s_qdba",
                        "title": "QDBA",
                        "index": 0,
                        "row_count": 50,
                        "col_count": 10,
                        "cells": {(0, 0): "编号"},
                    }
                }
            )
            self.fail_once = {"list": True, "read": True}

        def wait_for_load_state(self, state: str = "domcontentloaded", timeout: int = 10000) -> None:
            del state, timeout

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "wm.getSheetList" in js and self.fail_once["list"]:
                self.fail_once["list"] = False
                raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation")
            if "maxNonEmptyRow" in js and self.fail_once["read"]:
                self.fail_once["read"] = False
                raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation")
            return super().evaluate(js, arg)

    page = _TransientNavPage()
    monkeypatch.setattr("time.sleep", lambda _s: None)
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"QDBA"},
        page=page,
    ) as db:
        sheets = db.list_sheets_live()
        assert len(sheets) == 1 and sheets[0]["title"] == "QDBA"
        live = db.read_sheet_live("QDBA")
        assert live["headers"] == ["编号"]


def test_ensure_behavior_api_ready_waits_for_delayed_cell_api_and_survives_nav(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    class _DelayedBehaviorPage(_FakeExtendedWriterPage):
        def __init__(self) -> None:
            super().__init__(
                {
                    "s_qdba": {
                        "sheet_id": "s_qdba",
                        "title": "QDBA",
                        "index": 0,
                        "row_count": 20,
                        "col_count": 10,
                        "cells": {(0, 0): "编号"},
                    }
                }
            )
            self.url = "https://docs.qq.com/sheet/DExampleSheetId0001"

        def wait_for_load_state(self, state: str = "domcontentloaded", timeout: int = 10000) -> None:
            del state, timeout

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "__probeBehaviorApi" in js:
                calls["n"] += 1
                if calls["n"] == 1:
                    return {
                        "ready": False,
                        "has_app": True,
                        "has_workbook": True,
                        "has_behavior_api": True,
                        "behavior_keys": ["sheetApi"],
                        "url": self.url,
                    }
                if calls["n"] == 2:
                    raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation")
                return {
                    "ready": True,
                    "has_app": True,
                    "has_workbook": True,
                    "has_behavior_api": True,
                    "behavior_keys": ["sheetApi", "cellApi"],
                    "url": self.url,
                }
            return super().evaluate(js, arg)

    page = _DelayedBehaviorPage()
    monkeypatch.setattr("time.sleep", lambda _s: None)
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"QDBA"},
        page=page,
    ) as db:
        db._ensure_behavior_api_ready(page, "cellApi", timeout_sec=2.0)
    assert calls["n"] == 3


def test_ensure_behavior_api_ready_raises_clear_permission_error_when_readonly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ReadonlyBehaviorPage(_FakeExtendedWriterPage):
        def __init__(self) -> None:
            super().__init__(
                {
                    "s_qdba": {
                        "sheet_id": "s_qdba",
                        "title": "QDBA",
                        "index": 0,
                        "row_count": 20,
                        "col_count": 10,
                        "cells": {(0, 0): "编号"},
                    }
                }
            )
            self.url = "https://docs.qq.com/sheet/DExampleSheetId0001"

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "__probeBehaviorApi" in js:
                return {
                    "ready": False,
                    "has_app": True,
                    "has_workbook": True,
                    "has_behavior_api": False,
                    "behavior_keys": [],
                    "readonly_hint": True,
                    "url": self.url,
                }
            return super().evaluate(js, arg)

    page = _ReadonlyBehaviorPage()
    monkeypatch.setattr("time.sleep", lambda _s: None)
    # 使用可控递增时间保证及时超时
    t = {"v": 0.0}

    def _fake_monotonic() -> float:
        t["v"] += 0.35
        return t["v"]

    monkeypatch.setattr("time.monotonic", _fake_monotonic)
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"QDBA"},
        page=page,
    ) as db:
        with pytest.raises(PermissionError, match="只读|编辑权限"):
            db._ensure_behavior_api_ready(page, "cellApi", timeout_sec=1.0)


def test_batch_set_cells_auto_expands_cols_when_target_exceeds_col_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """矩阵等宽表写入超过当前 col_count 时，batch_set_cells 须自动触发 insert_cols 扩列后写入成功。"""
    fake_page = _FakeExtendedWriterPage(
        {
            "s_mat": {
                "sheet_id": "s_mat",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 50,
                "col_count": 20,
                "cells": {(0, 0): "噬菌体 \\ 宿主菌"},
            }
        }
    )
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"SMBS-矩阵"},
        page=fake_page,
    ) as db:
        orig_insert_cols = db.insert_cols
        col_calls: List[tuple[Any, ...]] = []

        def _spy_insert_cols(sheet_name: str, col_index: int, count: int = 1, *, position: str = "before") -> Any:
            col_calls.append((sheet_name, col_index, count, position))
            return orig_insert_cols(sheet_name, col_index, count, position=position)

        monkeypatch.setattr(db, "insert_cols", _spy_insert_cols)
        res = db.batch_set_cells("SMBS-矩阵", [CellUpdate(row=1, col=28, value="CL")])
        assert res.ok is True
        assert fake_page.sheets["s_mat"]["col_count"] > 28
        assert fake_page.sheets["s_mat"]["cells"][(1, 28)] == "CL"
        assert len(col_calls) == 1
        assert col_calls[0][0] == "SMBS-矩阵"
        assert col_calls[0][1] == 19
        assert col_calls[0][3] == "after"


def test_batch_set_cells_recovers_from_numeric_engine_error_by_chunk_split() -> None:
    """当远端引擎对单批过大写入抛出数字码（如 Page.evaluate: 4571026763）时，自动拆批降级并全量落盘。"""

    class _ChunkLimitedPage(_FakeExtendedWriterPage):
        def __init__(self, sheets: Dict[str, Dict[str, Any]], max_batch: int = 40) -> None:
            super().__init__(sheets)
            self.max_batch = max_batch
            self.rejected_sizes: List[int] = []

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "api.setRangeValue" in js and isinstance(arg, dict) and "rangeValues" in arg:
                n = len(arg["rangeValues"])
                if n > self.max_batch:
                    self.rejected_sizes.append(n)
                    raise RuntimeError("Page.evaluate: 4571026763")
            return super().evaluate(js, arg)

    fake_page = _ChunkLimitedPage(
        {
            "s_mat": {
                "sheet_id": "s_mat",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 200,
                "col_count": 40,
                "cells": {},
            }
        },
        max_batch=40,
    )
    updates = [CellUpdate(row=i // 10, col=i % 10, value=f"V{i}") for i in range(120)]
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"SMBS-矩阵"},
        page=fake_page,
    ) as db:
        res = db.batch_set_cells("SMBS-矩阵", updates)
        assert res.ok is True
        assert fake_page.rejected_sizes  # 确实触发过 4571026763 拒绝并自动拆批自愈
        assert len(fake_page.sheets["s_mat"]["cells"]) == 120
        assert fake_page.sheets["s_mat"]["cells"][(11, 9)] == "V119"


def test_batch_set_cells_bisects_and_reports_exact_cell_on_persistent_rejection() -> None:
    """当特定单元格永久被远端拒绝（4571026763）时，须二分定位并输出含表名、A1 坐标与错误码的诊断信息。"""

    class _PoisonCellPage(_FakeExtendedWriterPage):
        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "api.setRangeValue" in js and isinstance(arg, dict) and "rangeValues" in arg:
                for item in arg["rangeValues"]:
                    if int(item["rowIndex"]) == 2 and int(item["colIndex"]) == 3:
                        raise RuntimeError("Page.evaluate: 4571026763")
            if "api.setSingleValue" in js and isinstance(arg, dict):
                if int(arg["rowIndex"]) == 2 and int(arg["colIndex"]) == 3:
                    raise RuntimeError("Page.evaluate: 4571026763")
            return super().evaluate(js, arg)

    fake_page = _PoisonCellPage(
        {
            "s_mat": {
                "sheet_id": "s_mat",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 50,
                "col_count": 20,
                "cells": {},
            }
        }
    )
    updates = [
        CellUpdate(row=1, col=1, value="CL"),
        CellUpdate(row=2, col=2, value="SCL"),
        CellUpdate(row=2, col=3, value="+++"),
        CellUpdate(row=2, col=4, value="NL"),
    ]
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"SMBS-矩阵"},
        page=fake_page,
    ) as db:
        res = db.batch_set_cells("SMBS-矩阵", updates)
        assert res.ok is False
        err = str(res.error or "")
        assert "SMBS-矩阵" in err
        assert "D3" in err
        assert "4571026763" in err


def test_batch_set_cells_normalizes_empty_string_to_null_and_retries_nav_context() -> None:
    """空串清空值须转为 None (JS null)，且遇页面导航上下文销毁须自动重试恢复。"""

    class _FlakyNavPage(_FakeExtendedWriterPage):
        def __init__(self, sheets: Dict[str, Dict[str, Any]]) -> None:
            super().__init__(sheets)
            self.nav_failed_once = False
            self.seen_range_values: List[Any] = []

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "api.setRangeValue" in js and isinstance(arg, dict) and "rangeValues" in arg:
                if not self.nav_failed_once:
                    self.nav_failed_once = True
                    raise RuntimeError(
                        "Page.evaluate: Execution context was destroyed, most likely because of a navigation"
                    )
                self.seen_range_values.extend(arg["rangeValues"])
            return super().evaluate(js, arg)

    fake_page = _FlakyNavPage(
        {
            "s_mat": {
                "sheet_id": "s_mat",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 50,
                "col_count": 20,
                "cells": {(1, 1): "OLD"},
            }
        }
    )
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"SMBS-矩阵"},
        page=fake_page,
    ) as db:
        res = db.batch_set_cells(
            "SMBS-矩阵",
            [CellUpdate(row=1, col=1, value=""), CellUpdate(row=1, col=2, value="CL")],
        )
        assert res.ok is True
        assert fake_page.nav_failed_once is True
        by_coord = {(it["rowIndex"], it["colIndex"]): it["userEnterValue"] for it in fake_page.seen_range_values}
        assert by_coord[(1, 1)] is None
        assert by_coord[(1, 2)] == "CL"
        assert (1, 1) not in fake_page.sheets["s_mat"]["cells"]
        assert fake_page.sheets["s_mat"]["cells"][(1, 2)] == "CL"


def test_batch_set_cells_quotes_formula_like_grade_text_on_engine_rejection() -> None:
    """当 +/-/= 开头文本（如旧点滴等级 +++ 或 -）被远端公式引擎拒绝（4571026763）时，自动加前导单引号纯文本回退成功。"""

    class _FormulaRejectingPage(_FakeExtendedWriterPage):
        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "api.setRangeValue" in js and isinstance(arg, dict) and "rangeValues" in arg:
                for item in arg["rangeValues"]:
                    val = item.get("userEnterValue")
                    if isinstance(val, str) and val and val[0] in ("+", "-", "="):
                        raise RuntimeError("Page.evaluate: 4571026763")
            if "api.setSingleValue" in js and isinstance(arg, dict):
                val = arg.get("userEnterValue")
                if isinstance(val, str) and val and val[0] in ("+", "-", "="):
                    raise RuntimeError("Page.evaluate: 4571026763")
            return super().evaluate(js, arg)

    fake_page = _FormulaRejectingPage(
        {
            "s_mat": {
                "sheet_id": "s_mat",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 50,
                "col_count": 20,
                "cells": {},
            }
        }
    )
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"SMBS-矩阵"},
        page=fake_page,
    ) as db:
        res = db.batch_set_cells(
            "SMBS-矩阵",
            [
                CellUpdate(row=1, col=1, value="CL"),
                CellUpdate(row=1, col=2, value="+++"),
                CellUpdate(row=1, col=3, value="-"),
            ],
        )
        assert res.ok is True
        assert fake_page.sheets["s_mat"]["cells"][(1, 1)] == "CL"
        assert fake_page.sheets["s_mat"]["cells"][(1, 2)] == "'+++"
        assert fake_page.sheets["s_mat"]["cells"][(1, 3)] == "'-"


def test_batch_set_cells_quotes_formula_chunk_without_bisect_avalanche() -> None:
    """整批含 + / - 配型符号遭远端公式引擎拒绝时，须直接批级加单引号重试，严禁递归二分至逐格单点写入。"""

    class _CountingFormulaPage(_FakeExtendedWriterPage):
        def __init__(self, sheets: Dict[str, Dict[str, Any]]) -> None:
            super().__init__(sheets)
            self.range_rpc_calls = 0
            self.single_rpc_calls = 0

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "api.setRangeValue" in js and isinstance(arg, dict) and "rangeValues" in arg:
                self.range_rpc_calls += 1
                for item in arg["rangeValues"]:
                    val = item.get("userEnterValue")
                    if isinstance(val, str) and val and val[0] in ("+", "-", "="):
                        raise RuntimeError("Page.evaluate: 4571026763")
            if "api.setSingleValue" in js and isinstance(arg, dict):
                self.single_rpc_calls += 1
                val = arg.get("userEnterValue")
                if isinstance(val, str) and val and val[0] in ("+", "-", "="):
                    raise RuntimeError("Page.evaluate: 4571026763")
            return super().evaluate(js, arg)

    fake_page = _CountingFormulaPage(
        {
            "s_mat": {
                "sheet_id": "s_mat",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 300,
                "col_count": 40,
                "cells": {},
            }
        }
    )
    grades = ["+", "++", "+++", "-", "CL", "+++(H)"]
    updates = [
        CellUpdate(row=1 + idx // 20, col=1 + idx % 20, value=grades[idx % len(grades)])
        for idx in range(200)
    ]
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"SMBS-矩阵"},
        page=fake_page,
    ) as db:
        res = db.batch_set_cells("SMBS-矩阵", updates)
        assert res.ok is True
        assert fake_page.single_rpc_calls == 0
        # 200 格批：首次拒绝 + 批级加单引号一次重试即成功（<= 2 次 RPC），绝不二分爆炸
        assert fake_page.range_rpc_calls <= 2
        assert fake_page.sheets["s_mat"]["cells"][(1, 1)] == "'+"
        assert fake_page.sheets["s_mat"]["cells"][(1, 4)] == "'-"


def test_read_sheet_live_strips_quote_prefix_and_resilient_tall_wide_lazy_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """read_sheet_live 须与 read_cell_live 统一剥离公式转义前缀单引号；长表中间空分片不可阻断后续分片懒加载。"""
    import time as time_mod

    monkeypatch.setattr(time_mod, "sleep", lambda _s: None)
    fake_page = _FakeExtendedWriterPage(
        {
            "s_mat": {
                "sheet_id": "s_mat",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 50,
                "col_count": 20,
                "cells": {
                    (0, 0): "噬菌体 \\ 宿主菌",
                    (0, 1): "SMBS0001",
                    (1, 0): "SMPS0001",
                    (1, 1): "'+++",
                    (1, 2): "'-",
                },
            }
        }
    )
    with TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        allowed_sheet_names={"SMBS-矩阵"},
        page=fake_page,
    ) as db:
        live = db.read_sheet_live("SMBS-矩阵")
        assert live["formatted_grid"][1][1] == "+++"
        assert live["formatted_grid"][1][2] == "-"
        assert live["raw_grid"][1][1] == "'+++"

    class _GapTallLocator:
        def __init__(self, page: Any) -> None:
            self._page = page
            self.first = self

        def click(self, timeout: int = 3000) -> None:
            del timeout

        def fill(self, ref: str) -> None:
            self._page.jumps.append(ref)
            if ref.startswith("A") and ref[1:].isdigit():
                row_num = int(ref[1:])
                # 第 256 分片（A257~）故意全空，但第 512 分片（A513~）跳入后唤醒
                if row_num >= 512:
                    self._page.loaded_blocks.add(512)

        def press(self, key: str) -> None:
            del key

    class _GapTallPage:
        def __init__(self) -> None:
            self.jumps: List[str] = []
            self.loaded_blocks: set[int] = set()

        def locator(self, selector: str) -> _GapTallLocator:
            assert selector == "input.bar-label"
            return _GapTallLocator(self)

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "__probeBehaviorApi" in js:
                return {"ready": True, "has_app": True, "has_workbook": True, "has_behavior_api": True}
            if ".tab-bar-item-title" in js:
                return False
            if "needs_tall_load" in js or "probeRows" in js:
                rows = list((arg or {}).get("probeRows") or [])
                return [r for r in rows if r not in self.loaded_blocks]
            return {"found": True, "sheet_id": "s_tall", "is_active": True, "initialized": True}

    gap_page = _GapTallPage()
    sess = object.__new__(TencentDocsSheetDBSession)
    sess._injected_page = None
    sess._page = gap_page
    sess._ensure_tall_rows_loaded(gap_page, "HJBV-汇总", actual_rows=900, max_rows=900)
    assert 512 in gap_page.loaded_blocks


def test_wait_until_saved_waits_for_ws_quiet_and_beforeunload_on_silent_ui(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """现代企业版状态栏无可见保存文字时，若仍有 WebSocket OT 帧活跃或 beforeunload 脏标记，wait_until_saved 绝不可 1.2s 提前返回 saved=True。"""
    import time as time_mod

    clock = [100.0]
    monkeypatch.setattr(time_mod, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time_mod, "sleep", lambda s: clock.__setitem__(0, clock[0] + float(s)))

    class _FakeWS:
        def __init__(self) -> None:
            self.handlers: Dict[str, List[Any]] = {}

        def on(self, event: str, fn: Any) -> None:
            self.handlers.setdefault(event, []).append(fn)

        def emit_sent(self) -> None:
            for fn in self.handlers.get("framesent", []):
                fn(b'{"op":"set"}')

    class _SilentEnterprisePage:
        def __init__(self) -> None:
            self.handlers: Dict[str, List[Any]] = {}
            self.ws = _FakeWS()
            self.poll_count = 0
            self.networkidle_calls = 0

        def on(self, event: str, fn: Any) -> None:
            self.handlers.setdefault(event, []).append(fn)

        def emit_ws(self) -> None:
            for fn in self.handlers.get("websocket", []):
                fn(self.ws)

        def evaluate(self, js: str, arg: Any = None) -> Any:
            del arg
            if "onbeforeunload" in js or "__probeDirtyBeforeUnload" in js:
                # 前 5 轮仍有未保存变更提示，第 6 轮起清空
                return "存在未保存的更改" if self.poll_count < 5 else None
            # 模拟页面无可见 #status-tips-content 文案
            return ""

        def wait_for_load_state(self, state: str, timeout: int = 5000) -> None:
            del state, timeout
            self.networkidle_calls += 1

    fake_page = _SilentEnterprisePage()
    sess = TencentDocsSheetDBSession({"doc_url": "https://docs.qq.com/sheet/DExampleSilent01"})
    sess._page = fake_page
    sess._attach_network_monitors(fake_page)
    fake_page.emit_ws()

    # 假设写入结束时间在 100.0，但在 102.0s 之前仍有 WebSocket OT 发送帧，且前 5 次轮询 beforeunload 返回脏提示
    sess._mutation_dispatched_at = 100.0
    clock[0] = 102.0  # 已经超过旧逻辑 1.2s 的 settle_min_at

    orig_read_tip = sess._read_status_tip_fast

    def _stepped_read_tip(page: Any) -> str:
        fake_page.poll_count += 1
        if fake_page.poll_count <= 3:
            fake_page.ws.emit_sent()
        return orig_read_tip(page)

    monkeypatch.setattr(sess, "_read_status_tip_fast", _stepped_read_tip)

    res = sess.wait_until_saved(timeout_sec=15.0)
    assert res["saved"] is True
    assert fake_page.poll_count >= 5
    # 自最后一次 WS 发包之后必须再静默等待至少 1.8s 以上才可确认
    assert clock[0] >= 104.0


def test_wait_until_saved_accepts_explicit_saved_status_despite_background_ws(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """状态条明确显示已保存时，持续协作风暴不得让保存确认永远超时。"""
    import time as time_mod

    clock = [100.0]
    monkeypatch.setattr(time_mod, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time_mod, "sleep", lambda s: clock.__setitem__(0, clock[0] + float(s)))

    class _FakeWS:
        def __init__(self) -> None:
            self.handlers: Dict[str, List[Any]] = {}

        def on(self, event: str, fn: Any) -> None:
            self.handlers.setdefault(event, []).append(fn)

        def emit_sent(self) -> None:
            for fn in self.handlers.get("framesent", []):
                fn(b'{"op":"set"}')

    class _BusyCollaborationPage:
        def __init__(self) -> None:
            self.handlers: Dict[str, List[Any]] = {}
            self.ws = _FakeWS()

        def on(self, event: str, fn: Any) -> None:
            self.handlers.setdefault(event, []).append(fn)

        def emit_ws(self) -> None:
            for fn in self.handlers.get("websocket", []):
                fn(self.ws)

        def evaluate(self, js: str, arg: Any = None) -> Any:
            del arg
            if "onbeforeunload" in js or "__probeDirtyBeforeUnload" in js:
                return False
            # 持续上报协作者光标/心跳帧，模拟企业版后台 WebSocket 永不静默
            self.ws.emit_sent()
            return "Recently saved 13:01"

    fake_page = _BusyCollaborationPage()
    sess = TencentDocsSheetDBSession({"doc_url": "https://docs.qq.com/sheet/DExampleBusy01"})
    sess._page = fake_page
    sess._attach_network_monitors(fake_page)
    fake_page.emit_ws()
    sess._pre_mutation_tip = "Recently saved 13:00"
    sess._mutation_dispatched_at = 100.0
    clock[0] = 102.0

    res = sess.wait_until_saved(timeout_sec=15.0)
    assert res["saved"] is True
    assert res.get("status_authoritative") is True
    assert clock[0] >= 106.5


def test_lazy_load_fallback_to_js_scroll_and_batch_set_activates_target_sheet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当名称框 input.bar-label 失效时须降级至 JS 选区/滚动接口继续加载宽/长分片；写操作前在真实页签须切为激活状态。"""
    import time as time_mod

    monkeypatch.setattr(time_mod, "sleep", lambda _s: None)

    class _NoBarLabelPage(_FakeExtendedWriterPage):
        def __init__(self, sheets: Dict[str, Dict[str, Any]]) -> None:
            super().__init__(sheets)
            self.active_sheet_id = "s_1"
            self.activated_ids: List[str] = []
            self.js_scrolled_to: list[tuple[int, int]] = []
            self.tall_loaded = False

        def locator(self, selector: str) -> Any:
            del selector

            class _FailingLoc:
                first = None

                def __init__(self) -> None:
                    self.first = self

                def click(self, timeout: int = 3000) -> None:
                    del timeout
                    raise TimeoutError("input.bar-label not found")

            return _FailingLoc()

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "__probeBehaviorApi" in js:
                return {"ready": True, "has_app": True, "has_workbook": True, "has_behavior_api": True}
            if ".tab-bar-item-title" in js:
                return False
            if "needs_tall_load" in js or "probeRows" in js:
                rows = list((arg or {}).get("probeRows") or [])
                return [] if self.tall_loaded else [r for r in rows if r >= 256]
            if "__scrollToLazyCell" in js and isinstance(arg, dict):
                self.js_scrolled_to.append((int(arg.get("row", 0)), int(arg.get("col", 0))))
                if int(arg.get("row", 0)) >= 256:
                    self.tall_loaded = True
                return True
            if "getIsInitialized" in js and isinstance(arg, dict):
                target = next((s for s in self.sheets.values() if s["title"] == arg.get("sheetName")), None)
                if not target:
                    return {"found": False}
                return {
                    "found": True,
                    "sheet_id": target["sheet_id"],
                    "is_active": self.active_sheet_id == target["sheet_id"],
                    "initialized": True,
                }
            if "setActiveSheet" in js and isinstance(arg, dict) and arg.get("sheetId"):
                self.active_sheet_id = str(arg["sheetId"])
                self.activated_ids.append(self.active_sheet_id)
                return True
            return super().evaluate(js, arg)

    fake_page = _NoBarLabelPage(
        {
            "s_1": {"sheet_id": "s_1", "title": "HJBV-矩阵", "index": 0, "row_count": 100, "col_count": 40, "cells": {}},
            "s_2": {"sheet_id": "s_2", "title": "HJBV-汇总", "index": 1, "row_count": 600, "col_count": 15, "cells": {}},
        }
    )
    sess = TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleFallback01"},
        allowed_sheet_names={"HJBV-矩阵", "HJBV-汇总"},
    )
    sess._injected_page = None
    sess._page = fake_page

    # 1. 名称框不存在时仍能通过 JS 滚动降级加载 >256 行分片
    sess._ensure_tall_rows_loaded(fake_page, "HJBV-汇总", actual_rows=600, max_rows=600)
    assert fake_page.tall_loaded is True
    assert fake_page.js_scrolled_to

    # 2. 对非当前激活页签 HJBV-汇总 执行 batch_set_cells 时，必须先将该页签激活为当前工作表
    fake_page.active_sheet_id = "s_1"
    res = sess.batch_set_cells("HJBV-汇总", [CellUpdate(row=1, col=0, value="SMPS0001")])
    assert res.ok is True
    assert fake_page.active_sheet_id == "s_2"
    assert "s_2" in fake_page.activated_ids


def test_clear_range_large_fallback_chunks_by_200_and_incomplete_lazy_load_marks_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无 GridRangeCtor 时大范围 clear_range 须分批清零而不一次打爆 setRangeValue；懒加载跳转完全失效须标记 truncated=True。"""
    import time as time_mod

    monkeypatch.setattr(time_mod, "sleep", lambda _s: None)

    class _ClearFallbackPage(_FakeExtendedWriterPage):
        def __init__(self, sheets: Dict[str, Dict[str, Any]]) -> None:
            super().__init__(sheets)
            self.range_batch_sizes: list[int] = []

        def locator(self, selector: str) -> Any:
            del selector

            class _DeadLoc:
                first = None

                def __init__(self) -> None:
                    self.first = self

                def click(self, timeout: int = 3000) -> None:
                    del timeout
                    raise TimeoutError("no bar")

            return _DeadLoc()

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "__probeBehaviorApi" in js:
                return {"ready": True, "has_app": True, "has_workbook": True, "has_behavior_api": True}
            if ".tab-bar-item-title" in js:
                return False
            if "getIsInitialized" in js and isinstance(arg, dict):
                target = next((s for s in self.sheets.values() if s["title"] == arg.get("sheetName")), None)
                return {"found": True, "sheet_id": target["sheet_id"], "is_active": True, "initialized": True} if target else {"found": False}
            if "largeFallbackChunk" in js:
                return {"ok": True, "needs_chunked_clear": True}
            if "api.setRangeValue" in js and isinstance(arg, dict) and "rangeValues" in arg:
                self.range_batch_sizes.append(len(arg["rangeValues"]))
            if "needs_tall_load" in js:
                return [256]
            if "__scrollToLazyCell" in js:
                return False
            return super().evaluate(js, arg)

    fake_page = _ClearFallbackPage(
        {
            "s_big": {
                "sheet_id": "s_big",
                "title": "HJBV-汇总",
                "index": 0,
                "row_count": 800,
                "col_count": 20,
                "cells": {(r, c): f"V{r}_{c}" for r in range(30) for c in range(10)},
            }
        }
    )
    sess = TencentDocsSheetDBSession(
        {"doc_url": "https://docs.qq.com/sheet/DExampleClearChunk01"},
        allowed_sheet_names={"HJBV-汇总"},
    )
    sess._injected_page = None
    sess._page = fake_page

    # 1. 清除 30*10=300 格，无 GridRangeCtor 时必须切分成 <= 200 格分批执行
    clr_res = sess.clear_range("HJBV-汇总", 0, 29, 0, 9)
    assert clr_res.ok is True
    assert clr_res.details.get("method") == "chunked_batch_null"
    assert len(fake_page.range_batch_sizes) == 2
    assert max(fake_page.range_batch_sizes) <= 200
    assert len(fake_page.sheets["s_big"]["cells"]) == 0

    # 2. 懒加载跳转彻底失败时 read_sheet_live 绝不可返回 truncated=False
    fake_page.sheets["s_big"]["cells"] = {(0, 0): "H1", (1, 0): "V1"}
    live = sess.read_sheet_live("HJBV-汇总", max_rows=800, max_cols=20)
    assert live["truncated"] is True
















