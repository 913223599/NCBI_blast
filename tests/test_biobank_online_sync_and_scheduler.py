# -*- coding: utf-8 -*-
"""
Biobank 在线菌株入库表多表合并、实验室规范清洗、指纹变更检测与定期调度同步离线测试。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Tuple
from xml.sax.saxutils import escape

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline

_STANDARD_19_HEADERS: List[str] = [
    "编号",
    "标识",
    "种名",
    "保存位置",
    "入库时间",
    "菌株来源",
    "宿主样本",
    "毒力基因",
    "最适培养温度",
    "选择性平板1菌落特征",
    "选择性平板2菌落特征",
    "氧化酶实验",
    "触媒实验",
    "是否验证",
    "是否测序",
    "是否为扩增宿主",
    "原编号（其他来源需填）",
    "能否被裂解",
    "裂解phage编号",
]


def _col_letter(idx: int) -> str:
    res = ""
    num = idx + 1
    while num > 0:
        num, rem = divmod(num - 1, 26)
        res = chr(65 + rem) + res
    return res


def _build_minimal_xlsx(path: Path, sheets: List[Tuple[str, List[List[Any]]]]) -> Path:
    """使用纯标准库生成标准多工作表 .xlsx 文件（无 openpyxl 依赖，支持 CI 离线测试）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    content_types_overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ]
    workbook_sheets = []
    workbook_rels = []

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )

        for s_idx, (title, rows) in enumerate(sheets, start=1):
            content_types_overrides.append(
                f'<Override PartName="/xl/worksheets/sheet{s_idx}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            workbook_sheets.append(
                f'<sheet name="{escape(title)}" sheetId="{s_idx}" r:id="rId{s_idx}"/>'
            )
            workbook_rels.append(
                f'<Relationship Id="rId{s_idx}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{s_idx}.xml"/>'
            )

            row_xml_parts: List[str] = []
            for r_idx, row in enumerate(rows, start=1):
                cells_xml: List[str] = []
                for c_idx, val in enumerate(row):
                    if val is None or val == "":
                        continue
                    ref = f"{_col_letter(c_idx)}{r_idx}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        cells_xml.append(f'<c r="{ref}"><v>{val}</v></c>')
                    else:
                        cells_xml.append(
                            f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>'
                        )
                row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
                "</worksheet>"
            )
            zf.writestr(f"xl/worksheets/sheet{s_idx}.xml", sheet_xml)

        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'{"".join(content_types_overrides)}'
            "</Types>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{"".join(workbook_rels)}'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{"".join(workbook_sheets)}</sheets>'
            "</workbook>",
        )
    return path


def _sample_workbook_sheets(*, include_zj: bool = True, hjbv_temp: str = "28℃") -> List[Tuple[str, List[List[Any]]]]:
    headers_20 = _STANDARD_19_HEADERS + ["市面产品裂解测试（示范产品+可裂解/不裂解）"]
    summary_sheet = [
        ["属码", "中文属名", "备注"],
        ["HJBV", "弧菌属", "规则总表示例"],
    ]
    hjbv_sheet = [
        _STANDARD_19_HEADERS,
        ["示例：HJBV0000", "-", "Vibrio example", "HJBV-AA-00~00", "2026-01-01"],
        [
            "HJBV0001",
            "-",
            "Vibrio parahaemolyticus",
            "HJBV-AA-01~03",
            46269,  # Excel 序列号 -> 2026-09-04
            "水产养殖池分离",
            "对虾肝胰腺",
            "tdh+",
            hjbv_temp,
            "TCBS 绿色菌落",
            "BHI 乳白色",
            "阳性",
            "阳性",
            "是",
            "否",
            "是",
            "VP-ORIG-01",
            "是",
            "PHBV001",
        ],
        ["", "", "", "HJBV-AA-04~06", ""],  # 仅含保存位置的空白预留孔行，应跳过
    ]
    rqbl_sheet = [
        headers_20,
        ["示例：RQBL0000", "-", "Lactococcus example", "RQBL-AA-00~00"],
        [
            "RQBL0001",
            "B",
            "Lactococcus garvieae",
            "QDBA-AA-01~03",  # 与所在分表 RQBL 不一致，用于校验告警且保留原文
            "2026/9/5",
            "标准菌株",
            "鱼体组织",
            "-",
            "30℃",
            "血平板溶血",
            "-",
            "阴性",
            "阴性",
            "是",
            "是",
            "否",
            "ATCC 49156",
            "否",
            "-",
            "水产康+可裂解",
        ],
    ]
    sheets: List[Tuple[str, List[List[Any]]]] = [
        ("编码汇总", summary_sheet),
        ("HJBV", hjbv_sheet),
        ("RQBL", rqbl_sheet),
    ]
    if include_zj:
        sheets.append(
            (
                "杂菌",
                [
                    _STANDARD_19_HEADERS,
                    [
                        "ZJ0001",
                        "G",
                        "Pseudomonas sp.",
                        "ZJ-AA-01~03",
                        "2026.9.6",
                        "合作单位赠送",
                        "淡水样本",
                        "-",
                        "30℃",
                        "LB 淡黄色",
                        "-",
                        "阳性",
                        "阳性",
                        "是",
                        "否",
                        "否",
                        "GIFT-9",
                        "否",
                        "-",
                    ],
                ],
            )
        )
    return sheets


def test_strain_sheet_normalizer_cleaning_and_metadata(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.tencent_docs_browser import parse_xlsx_workbook_sheets
    from src.backend.services.biobank.strain_sheet_normalizer import (
        compute_normalized_fingerprint,
        merge_strain_workbook_sheets,
        normalize_strain_rows_detailed,
    )

    xlsx_path = _build_minimal_xlsx(tmp_path / "strains.xlsx", _sample_workbook_sheets())
    parsed_sheets = parse_xlsx_workbook_sheets(xlsx_path, source_url="https://docs.qq.com/sheet/DExampleSheetId0001")
    merged_dataset = merge_strain_workbook_sheets(parsed_sheets, source_url="https://docs.qq.com/sheet/DExampleSheetId0001")

    assert "市面产品裂解测试（示范产品+可裂解/不裂解）" in merged_dataset.headers
    assert "__source_sheet" in merged_dataset.headers

    normalized, stats = normalize_strain_rows_detailed(merged_dataset)
    assert len(normalized) == 3
    assert stats["skipped_example_rows"] == 2
    assert stats["skipped_placeholder_rows"] == 1
    assert len(stats["warnings"]) == 1
    assert "RQBL0001" in stats["warnings"][0]

    by_code = {item["sample_code"]: item for item in normalized}
    h1 = by_code["HJBV0001"]
    assert h1["species"] == "Vibrio parahaemolyticus"
    assert h1["sample_type"] == "Bacteria"
    assert h1["collection_date"] == "2026-09-04"
    assert h1["box_id"] == "HJBV-AA"
    assert h1["position"] == "HJBV-AA-01~03"
    assert h1["code_genus"] == "HJBV"
    assert h1["code_source"] == "-"
    assert h1["code_serial"] == 1
    assert h1["strain"] == "VP-ORIG-01"
    assert h1["metadata"]["virulenceGenes"] == "tdh+"
    assert h1["metadata"]["growthTemp"] == "28℃"
    assert h1["metadata"]["boxCode"] == "AA"
    assert h1["metadata"]["slotRange"] == "01~03"

    rq = by_code["RQBL0001"]
    assert rq["collection_date"] == "2026-09-05"
    assert rq["box_id"] == "QDBA-AA"
    assert rq["position"] == "QDBA-AA-01~03"
    assert rq["code_source"] == "B"
    assert rq["metadata"]["commercialProductLysisTest"] == "水产康+可裂解"

    zj = by_code["ZJ0001"]
    assert zj["code_genus"] == "ZJ"
    assert zj["collection_date"] == "2026-09-06"

    fp1 = compute_normalized_fingerprint(normalized)
    fp2 = compute_normalized_fingerprint(list(reversed(normalized)))
    assert fp1 == fp2 and len(fp1) == 64


def test_sync_pipeline_multi_sheet_preserves_local_assets_and_soft_marks_missing(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    xlsx_path = _build_minimal_xlsx(tmp_path / "workbook.xlsx", _sample_workbook_sheets(include_zj=True))
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )

    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "多表菌株入库表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )

    sheets = pipeline.list_connector_sheets(connector["id"])
    assert sheets[0]["sheet_id"] == ALL_STRAIN_SHEETS_ID

    prev = pipeline.preview_sync(connector["id"], sheet_id=ALL_STRAIN_SHEETS_ID)
    assert prev["total_rows"] == 3
    assert prev["counts"]["new"] == 3
    assert prev["cleaned_stats"]["skipped_example_rows"] == 2
    assert prev["cleaned_stats"]["skipped_placeholder_rows"] == 1

    run1 = pipeline.commit_sync(connector["id"], sheet_id=ALL_STRAIN_SHEETS_ID)
    assert run1["inserted_count"] == 3

    # 模拟本地已补充序列、人工冰箱摆放位置及自定义 metadata
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        UPDATE records
        SET sequence = 'ATCGATCG', freezer_id = 'manual_f1',
            metadata = json_set(metadata, '$.customLabNote', 'manual-keep')
        WHERE sample_code = 'HJBV0001'
        """
    )
    conn.commit()

    # 无手工调整的记录 freezer_id 必须保持 NULL（不自动规划物理位置）
    rq_row = conn.execute("SELECT freezer_id, box_id, position, metadata FROM records WHERE sample_code='RQBL0001'").fetchone()
    assert rq_row["freezer_id"] is None
    assert rq_row["box_id"] == "QDBA-AA"
    assert rq_row["position"] == "QDBA-AA-01~03"
    assert json.loads(rq_row["metadata"])["commercialProductLysisTest"] == "水产康+可裂解"
    conn.close()

    # 远端变更：修改 HJBV0001 温度并移除 ZJ0001
    _build_minimal_xlsx(tmp_path / "workbook.xlsx", _sample_workbook_sheets(include_zj=False, hjbv_temp="30℃"))
    run2 = pipeline.commit_sync(
        connector["id"],
        sheet_id=ALL_STRAIN_SHEETS_ID,
        skip_unchanged_rows=True,
    )
    assert run2["updated_count"] == 1
    assert run2["skipped_count"] == 1

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    h1_after = conn.execute("SELECT sequence, freezer_id, metadata FROM records WHERE sample_code='HJBV0001'").fetchone()
    assert h1_after["sequence"] == "ATCGATCG"
    assert h1_after["freezer_id"] == "manual_f1"
    h1_meta = json.loads(h1_after["metadata"])
    assert h1_meta["growthTemp"] == "30℃"
    assert h1_meta["customLabNote"] == "manual-keep"

    zj_after = conn.execute("SELECT metadata FROM records WHERE sample_code='ZJ0001'").fetchone()
    assert zj_after is None
    conn.close()

    # 显式使用 mark_only 模式时保留缺失记录并标记 missingFromRemote=True
    _build_minimal_xlsx(tmp_path / "workbook.xlsx", _sample_workbook_sheets(include_zj=True))
    pipeline.commit_sync(connector["id"], sheet_id=ALL_STRAIN_SHEETS_ID, skip_unchanged_rows=True)
    _build_minimal_xlsx(tmp_path / "workbook.xlsx", _sample_workbook_sheets(include_zj=False))
    pipeline.commit_sync(
        connector["id"],
        sheet_id=ALL_STRAIN_SHEETS_ID,
        skip_unchanged_rows=True,
        delete_missing_mode="mark_only",
    )
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    zj_marked = conn.execute("SELECT metadata FROM records WHERE sample_code='ZJ0001'").fetchone()
    assert zj_marked is not None
    assert json.loads(zj_marked["metadata"])["remoteSync"]["missingFromRemote"] is True
    conn.close()


def test_sync_scheduler_change_detection_recovery_and_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes import biobank_connectors as route_mod
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.biobank.sync_scheduler import BiobankSyncScheduler

    db_path = tmp_path / "strain.db"
    xlsx_path = _build_minimal_xlsx(tmp_path / "remote_like.xlsx", _sample_workbook_sheets())
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )

    sync_events: List[Dict[str, Any]] = []

    async def _fake_on_synced(payload: Dict[str, Any]) -> None:
        sync_events.append(payload)

    scheduler = BiobankSyncScheduler(pipeline=pipeline, tick_interval_sec=0.05, on_synced=_fake_on_synced)

    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "模拟远端在线表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    cid = connector["id"]

    # 制造遗留中断状态并验证启动自愈
    sql_conn = sqlite3.connect(db_path)
    sql_conn.execute(
        "UPDATE biobank_connectors SET last_change_status = 'checking' WHERE id = ?",
        (cid,),
    )
    sql_conn.execute(
        """
        INSERT INTO biobank_sync_runs (id, connector_id, target_type, status, started_at)
        VALUES ('run_zombie', ?, 'strain_records', 'running', '2026-12-01T00:00:00Z')
        """,
        (cid,),
    )
    sql_conn.commit()
    sql_conn.close()

    recovered = scheduler.recover_interrupted_state()
    assert recovered["connectors_reset"] == 1
    assert recovered["runs_reset"] == 1
    assert pipeline.get_connector(cid)["last_change_status"] == "error"

    # 1. 首次建库检查 -> synced
    res1 = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True))
    assert res1["changed"] is True
    assert res1["status"] == "synced"
    assert res1["run"]["inserted_count"] == 3
    assert len(sync_events) == 1

    # 2. 远端无变更再次检查 -> unchanged，不新增 sync_runs
    runs_before = len(pipeline.list_sync_runs(cid))
    res2 = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True))
    assert res2["changed"] is False
    assert res2["status"] == "unchanged"
    assert res2["run"] is None
    assert len(pipeline.list_sync_runs(cid)) == runs_before

    # 3. 远端修改一行再次检查 -> synced，且仅更新变化行
    _build_minimal_xlsx(tmp_path / "remote_like.xlsx", _sample_workbook_sheets(hjbv_temp="37℃"))
    res3 = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True))
    assert res3["changed"] is True
    assert res3["status"] == "synced"
    assert res3["run"]["updated_count"] == 1

    # 4. 路由测试：auto-sync 配置、scheduler/status、pause/resume、check-now
    monkeypatch.setattr(route_mod, "_plugin_manager_singleton", plugin_mgr)
    monkeypatch.setattr(route_mod, "_sync_pipeline_singleton", pipeline)
    monkeypatch.setattr(route_mod, "get_biobank_sync_scheduler", lambda: scheduler)

    app = FastAPI()
    app.include_router(route_mod.router)
    client = TestClient(app)

    r_cfg = client.post(
        f"/api/biobank/connectors/{cid}/auto-sync",
        json={
            "auto_sync_enabled": True,
            "sync_interval_minutes": 15,
            "auto_sync_sheet_id": ALL_STRAIN_SHEETS_ID,
        },
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["connector"]["auto_sync_enabled"] is True
    assert r_cfg.json()["connector"]["sync_interval_minutes"] == 15

    r_pause = client.post("/api/biobank/sync/scheduler/pause")
    assert r_pause.status_code == 200 and r_pause.json()["paused"] is True

    r_status = client.get("/api/biobank/sync/scheduler/status")
    assert r_status.status_code == 200 and r_status.json()["paused"] is True

    r_resume = client.post("/api/biobank/sync/scheduler/resume")
    assert r_resume.status_code == 200 and r_resume.json()["paused"] is False

    r_chk = client.post(f"/api/biobank/connectors/{cid}/check-now", json={"force_refresh": True})
    assert r_chk.status_code == 200
    assert r_chk.json()["status"] == "unchanged"
    time.sleep(0.01)


def test_sync_scheduler_background_loop_ticks_when_due(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.biobank.sync_scheduler import BiobankSyncScheduler

    db_path = tmp_path / "strain.db"
    xlsx_path = _build_minimal_xlsx(tmp_path / "loop.xlsx", _sample_workbook_sheets())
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
            "name": "定时自动建库连接器",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    pipeline.update_auto_sync_config(
        conn["id"],
        auto_sync_enabled=True,
        sync_interval_minutes=5,
        auto_sync_sheet_id=ALL_STRAIN_SHEETS_ID,
    )

    scheduler = BiobankSyncScheduler(pipeline=pipeline, tick_interval_sec=0.03)

    async def _run() -> None:
        scheduler.start()
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if pipeline.get_target_record_count("strain_records") == 3:
                    break
                await asyncio.sleep(0.03)
            assert pipeline.get_target_record_count("strain_records") == 3
            assert pipeline.get_connector(conn["id"])["last_change_status"] == "synced"
        finally:
            await scheduler.stop()

    asyncio.run(_run())


def test_normalizer_v2_semantics_blank_rows_genus_map_and_sequence_type(tmp_path: Path) -> None:
    from src.backend.services.biobank.connectors.base import TabularDataset
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.preservation_allocator import build_standard_row_values
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import (
        ALL_STRAIN_SHEETS_ID,
        NORMALIZER_SCHEMA_VERSION,
        normalize_strain_rows_detailed,
    )
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    assert NORMALIZER_SCHEMA_VERSION == "v3"

    ds = TabularDataset(
        headers=list(_STANDARD_19_HEADERS),
        rows=[
            ["示例：HJBV0000", "-", "Vibrio example", "HJBV-AA-00~00"],
            ["", "", "", "HJBV-AA-04~06"],
            ["HJBV0035", "-", "", "HJBV-AB-04~06", "", "", "", ""],
            ["HJBV0036", "", "", "HJBV-AB-07~09"],
            [
                "HJBV0001",
                "-",
                "Vibrio parahaemolyticus",
                "HJBV-AA-01~03",
                "2026-09-01",
                "福建省漳州市",
                "对虾",
                "",
                "",
                "",
                "",
                "",
                "",
                "是",
                "否",
                "是",
                "VP-01",
            ],
            [
                "HJBV0002",
                "-",
                "Vibrio alginolyticus",
                "HJBV-AA-04~06",
                "2026-09-02",
                "辽宁省东营市",
                "平板",
                "",
                "",
                "",
                "",
                "",
                "",
                "是",
                "否",
                "否",
                "VA-02",
            ],
            [
                "HJBV0003",
                "T",
                "Vibrio vulnificus",
                "HJBV-AA-07~09",
                "2026-09-03",
                "原始菌株",
                "保菌管",
                "",
                "",
                "",
                "",
                "",
                "",
                "是",
                "否",
                "否",
                "VV-03",
            ],
            [
                "MGBM0001",
                "G",
                "Morganella morganii",
                "MGBM-AA-01~03",
                "2026-09-04",
                "疾控分离",
                "人源",
                "",
                "",
                "",
                "",
                "",
                "",
                "是",
                "否",
                "否",
                "CDC-04",
            ],
            [
                "HJBV0004",
                "-",
                "Vibrio cholerae",
                "HJBV-AA-10~12",
                "2026-09-05",
                "安徽省淮南市安徽千帆农业",
                "水样",
            ],
        ],
    )

    normalized, stats = normalize_strain_rows_detailed(
        ds,
        genus_name_map={"MGBM": "摩根菌属"},
    )
    assert stats["skipped_example_rows"] == 1
    assert stats["skipped_placeholder_rows"] == 1
    assert stats["skipped_blank_rows"] == 2
    assert len(normalized) == 5

    by_code = {r["sample_code"]: r for r in normalized}

    r1 = by_code["HJBV0001"]
    assert r1["country"] == "福建省漳州市"
    assert r1["source"] == "对虾"
    assert r1["host"] == "对虾"
    assert r1["sequence_type"] is None
    assert r1["metadata"]["rawOrigin"] == "福建省漳州市"
    assert r1["metadata"]["hostSample"] == "对虾"
    vals1 = build_standard_row_values(r1)
    assert vals1[5] == "福建省漳州市"
    assert vals1[6] == "对虾"
    assert vals1[16] == "VP-01"

    r2 = by_code["HJBV0002"]
    assert r2["country"] == "辽宁省东营市"
    assert r2["source"] == "平板"
    assert r2["host"] is None
    vals2 = build_standard_row_values(r2)
    assert vals2[5] == "辽宁省东营市"
    assert vals2[6] == "平板"

    r3 = by_code["HJBV0003"]
    assert r3["country"] is None
    assert r3["source"] == "原始菌株 / 保菌管"
    assert r3["host"] is None
    vals3 = build_standard_row_values(r3)
    assert vals3[5] == "原始菌株"
    assert vals3[6] == "保菌管"

    rm = by_code["MGBM0001"]
    assert rm["country"] is None
    assert rm["source"] == "疾控分离"
    assert rm["host"] == "人源"
    assert rm["metadata"]["genusName"] == "摩根菌属"
    vals_m = build_standard_row_values(rm)
    assert vals_m[5] == "疾控分离"
    assert vals_m[6] == "人源"

    r4 = by_code["HJBV0004"]
    assert r4["country"] == "安徽省淮南市安徽千帆农业"
    assert r4["source"] == "水样"
    assert r4["host"] is None

    # 端到端 sync_pipeline 验证：自动注入 biobank_genus_rules、清理旧脏 country/DNA、保留有序列记录 DNA
    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    xlsx_path = _build_minimal_xlsx(
        tmp_path / "semantic_sync.xlsx",
        [
            ("编码汇总", [["中文属名", "属码"], ["摩根菌属", "MGBM"]]),
            (
                "HJBV",
                [
                    _STANDARD_19_HEADERS,
                    ["HJBV0035", "-", "", "HJBV-AB-04~06"],
                    [
                        "HJBV0001",
                        "-",
                        "Vibrio parahaemolyticus",
                        "HJBV-AA-01~03",
                        "2026-09-01",
                        "福建省漳州市",
                        "对虾",
                    ],
                    [
                        "HJBV0002",
                        "-",
                        "Vibrio alginolyticus",
                        "HJBV-AA-04~06",
                        "2026-09-02",
                        "辽宁省东营市",
                        "平板",
                    ],
                ],
            ),
            (
                "MGBM",
                [
                    _STANDARD_19_HEADERS,
                    [
                        "MGBM0001",
                        "G",
                        "Morganella morganii",
                        "MGBM-AA-01~03",
                        "2026-09-04",
                        "疾控分离",
                        "人源",
                    ],
                ],
            ),
        ],
    )
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    svc = PreservationService(db_path=db_path, pipeline=pipeline)
    svc.upsert_genus_rule({"genus_code": "MGBM", "genus_cn": "摩根菌属", "genus_latin": "Morganella"})

    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "语义清洗表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    run1 = pipeline.commit_sync(connector["id"], sheet_id=ALL_STRAIN_SHEETS_ID)
    assert run1["inserted_count"] == 3

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    assert sql.execute("SELECT COUNT(*) FROM records WHERE sample_code='HJBV0035'").fetchone()[0] == 0
    rec1 = sql.execute("SELECT * FROM records WHERE sample_code='HJBV0001'").fetchone()
    rec2 = sql.execute("SELECT * FROM records WHERE sample_code='HJBV0002'").fetchone()
    recm = sql.execute("SELECT * FROM records WHERE sample_code='MGBM0001'").fetchone()
    assert rec1["country"] == "福建省漳州市"
    assert rec1["source"] == "对虾"
    assert rec1["host"] == "对虾"
    assert rec1["sequence_type"] is None
    assert rec2["country"] == "辽宁省东营市"
    assert rec2["source"] == "平板"
    assert rec2["host"] is None
    assert rec2["sequence_type"] is None
    assert json.loads(recm["metadata"])["genusName"] == "摩根菌属"

    # 模拟旧版脏数据：无序列却被写成 DNA、country 错误；有序列记录保持 DNA
    sql.execute(
        "UPDATE records SET country='旧错误地区', sequence_type='DNA' WHERE sample_code='MGBM0001'"
    )
    sql.execute(
        "UPDATE records SET sequence='ATCGATCG', sequence_type='DNA' WHERE sample_code='HJBV0001'"
    )
    sql.commit()
    sql.close()

    run2 = pipeline.commit_sync(connector["id"], sheet_id=ALL_STRAIN_SHEETS_ID, skip_unchanged_rows=True)
    assert run2["updated_count"] == 1
    assert run2["skipped_count"] == 2

    sql = sqlite3.connect(db_path)
    sql.row_factory = sqlite3.Row
    recm_after = sql.execute("SELECT country, sequence_type FROM records WHERE sample_code='MGBM0001'").fetchone()
    rec1_after = sql.execute("SELECT sequence, sequence_type FROM records WHERE sample_code='HJBV0001'").fetchone()
    assert recm_after["country"] is None
    assert recm_after["sequence_type"] is None
    assert rec1_after["sequence"] == "ATCGATCG"
    assert rec1_after["sequence_type"] == "DNA"
    sql.close()


def test_empty_shell_placeholder_guard_and_safe_prune_with_scheduler(tmp_path: Path) -> None:
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.base import TabularDataset
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import (
        ALL_STRAIN_SHEETS_ID,
        NORMALIZER_SCHEMA_VERSION,
        is_empty_shell_strain_record,
        normalize_strain_rows_detailed,
    )
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.biobank.sync_scheduler import BiobankSyncScheduler
    from src.backend.strain_db import StrainDBManager

    assert NORMALIZER_SCHEMA_VERSION == "v3"

    # 1. 带占位符(-/无/N/A)与 name==sample_code 的预留空行应在清洗期被直接拦截
    ds = TabularDataset(
        headers=["编号", "名称", "标识", "种名", "保存位置", "最适培养温度"],
        rows=[
            ["QDBA0153", "QDBA0153", "-", "-", "QDBA-AE-61~63", "-"],
            ["QDBA0154", "无", "-", "N/A", "QDBA-AE-64~66", "无"],
            ["QDBA0001", "QDBA0001", "-", "Aeromonas hydrophila", "QDBA-AA-01~03", "28℃"],
        ],
    )
    normalized, clean_stats = normalize_strain_rows_detailed(ds)
    assert len(normalized) == 1
    assert normalized[0]["sample_code"] == "QDBA0001"
    assert clean_stats["skipped_blank_rows"] == 2

    # 2. 纯函数 is_empty_shell_strain_record 边界校验
    shell_base = {
        "name": "QDBA0153",
        "sample_code": "QDBA0153",
        "species": None,
        "sequence_type": "DNA",
        "code_source": "-",
        "metadata": json.dumps(
            {
                "genusCode": "QDBA",
                "genusName": "气单胞菌属",
                "sourceSheet": "QDBA",
                "rawLocation": "QDBA-AE-61~63",
                "boxCode": "AE",
                "slotRange": "61~63",
                "sourceFlag": "-",
                "sourceFlagLabel": "自采常规来源",
                "remoteSync": {
                    "connectorId": "conn_test",
                    "missingFromRemote": True,
                },
            },
            ensure_ascii=False,
        ),
    }
    assert is_empty_shell_strain_record(shell_base) is True
    assert is_empty_shell_strain_record({**shell_base, "species": "Vibrio sp."}) is False
    assert is_empty_shell_strain_record({**shell_base, "name": "CustomName"}) is False
    assert is_empty_shell_strain_record({**shell_base, "code_source": "B"}) is False
    assert is_empty_shell_strain_record({**shell_base, "freezer_id": "f1"}) is False
    assert is_empty_shell_strain_record(
        {**shell_base, "metadata": {"genusCode": "QDBA", "customNote": "keep"}}
    ) is False

    # 3. 存量空壳自动清理 + 外键/跨库序列/自定义键保护 + 真实失联软标记保留
    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path).cleanup()
    seq_db = SequenceDBManager(tmp_path / "sequences.db")

    xlsx_path = _build_minimal_xlsx(tmp_path / "workbook.xlsx", _sample_workbook_sheets(include_zj=True))
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "空壳清理测试连接器",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    cid = connector["id"]
    pipeline.commit_sync(cid, sheet_id=ALL_STRAIN_SHEETS_ID)

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    shell_meta_missing = json.dumps(
        {
            "genusCode": "QDBA",
            "genusName": "气单胞菌属",
            "sourceSheet": "QDBA",
            "rawLocation": "QDBA-AE-61~63",
            "boxCode": "AE",
            "slotRange": "61~63",
            "remoteSync": {"connectorId": cid, "missingFromRemote": True},
        },
        ensure_ascii=False,
    )
    shell_meta_other = json.dumps(
        {
            "genusCode": "QDBA",
            "remoteSync": {"connectorId": "other_conn", "missingFromRemote": False},
        },
        ensure_ascii=False,
    )
    shell_meta_custom = json.dumps(
        {
            "genusCode": "QDBA",
            "customLabNote": "manual-keep",
            "remoteSync": {"connectorId": cid, "missingFromRemote": True},
        },
        ensure_ascii=False,
    )

    insert_rows = [
        ("rec_shell_del_1", "QDBA0153", "QDBA0153", "DNA", shell_meta_missing),
        ("rec_shell_del_2", "QDBA0154", "QDBA0154", "DNA", shell_meta_missing),
        ("rec_shell_seq_prot", "QDBA0155", "QDBA0155", "DNA", shell_meta_missing),
        ("rec_shell_assay_prot", "QDBA0156", "QDBA0156", "DNA", shell_meta_missing),
        ("rec_shell_batch_prot", "QDBA0157", "QDBA0157", "DNA", shell_meta_missing),
        ("rec_shell_custom_prot", "QDBA0158", "QDBA0158", "DNA", shell_meta_custom),
        ("rec_shell_other_conn", "QDBA0159", "QDBA0159", "DNA", shell_meta_other),
    ]
    conn.executemany(
        """
        INSERT INTO records (id, name, sample_code, sample_type, sequence_type, metadata, added_at)
        VALUES (?, ?, ?, 'Bacteria', ?, ?, '2026-12-01T00:00:00Z')
        """,
        insert_rows,
    )
    conn.execute(
        """
        INSERT INTO phage_host_assays (id, phage_sample_id, host_strain_id, host_name)
        VALUES ('assay_prot_1', 'rec_phage', 'rec_shell_assay_prot', 'QDBA0156')
        """
    )
    conn.execute(
        """
        INSERT INTO sample_batches (id, sample_id, batch_code)
        VALUES ('batch_prot_1', 'rec_shell_batch_prot', 'B01')
        """
    )
    conn.commit()
    conn.close()

    assert seq_db.save_sequence(
        {
            "id": "seq_prot_1",
            "sampleId": "rec_shell_seq_prot",
            "sampleCode": "QDBA0155",
            "seqType": "16S",
            "title": "QDBA0155",
            "sequence": "ATCGATCG",
        }
    )

    # 3a. 指纹不变的调度轮询应触发空壳清理并发送通知事件
    sync_events: List[Dict[str, Any]] = []

    async def _on_synced(payload: Dict[str, Any]) -> None:
        sync_events.append(payload)

    scheduler = BiobankSyncScheduler(pipeline=pipeline, on_synced=_on_synced)
    chk_res = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True))
    assert chk_res["status"] == "unchanged"
    assert chk_res["pruned_empty_count"] == 2
    assert len(sync_events) == 1
    assert sync_events[0]["pruned_empty_count"] == 2

    conn = sqlite3.connect(db_path)
    remaining_ids = {r[0] for r in conn.execute("SELECT id FROM records").fetchall()}
    assert "rec_shell_del_1" not in remaining_ids
    assert "rec_shell_del_2" not in remaining_ids
    assert {"rec_shell_seq_prot", "rec_shell_assay_prot", "rec_shell_batch_prot", "rec_shell_custom_prot", "rec_shell_other_conn"} <= remaining_ids

    # 3b. 再次插入新空壳、有序列关联业务行（受保护）及移除无外链 ZJ0001：空壳与无外链删除，有外链打标保留
    prot_meta = json.dumps(
        {
            "remoteSync": {
                "connectorId": cid,
                "sheetId": "__all_strain_sheets__",
                "missingFromRemote": False,
            }
        },
        ensure_ascii=False,
    )
    conn.execute(
        """
        INSERT INTO records (id, name, sample_code, species, strain, sample_type, sequence_type, sequence, metadata, added_at)
        VALUES ('rec_prot_with_seq', 'QDBA0161', 'QDBA0161', 'Aeromonas', 'QDBA0161', 'Bacteria', '16S', 'ATGGCTAGCT', ?, '2026-12-01T00:00:00Z')
        """,
        (prot_meta,),
    )
    conn.execute(
        """
        INSERT INTO records (id, name, sample_code, sample_type, sequence_type, metadata, added_at)
        VALUES ('rec_shell_del_3', 'QDBA0160', 'QDBA0160', 'Bacteria', 'DNA', ?, '2026-12-01T00:00:00Z')
        """,
        (shell_meta_missing,),
    )
    conn.commit()
    conn.close()

    _build_minimal_xlsx(tmp_path / "workbook.xlsx", _sample_workbook_sheets(include_zj=False))
    run_full = pipeline.commit_sync(cid, sheet_id=ALL_STRAIN_SHEETS_ID)
    assert run_full["diff_summary"]["pruned_empty_count"] == 1
    assert run_full["deleted_count"] == 2
    assert run_full["missing_marked_count"] == 1

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT 1 FROM records WHERE id='rec_shell_del_3'").fetchone() is None
    assert conn.execute("SELECT 1 FROM records WHERE sample_code='ZJ0001'").fetchone() is None
    assert conn.execute("SELECT 1 FROM records WHERE id='rec_shell_seq_prot'").fetchone() is not None
    assert conn.execute("SELECT 1 FROM records WHERE id='rec_shell_assay_prot'").fetchone() is not None
    prot_row = conn.execute("SELECT metadata FROM records WHERE id='rec_prot_with_seq'").fetchone()
    assert prot_row is not None
    assert json.loads(prot_row["metadata"])["remoteSync"]["missingFromRemote"] is True
    conn.close()


def test_remote_field_clear_notes_single_sheet_delete_guard_and_cache_invalidate(
    tmp_path: Path,
) -> None:
    """回归覆盖：远端清空字段与备注变更落库、单表删隔离、0行防误删熔断、keep_local指纹保护、load防节流穿透。"""
    import json
    import sqlite3

    from fastapi.testclient import TestClient

    from src.backend import api_server
    from src.backend.routes import strains as strains_route
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    xlsx_path = _build_minimal_xlsx(
        tmp_path / "workbook.xlsx",
        [
            (
                "HJBV",
                [
                    ["编号", "标识", "种名", "保存位置", "入库时间", "备注"],
                    ["HJBV0001", "-", "溶藻弧菌", "HJBV-AA-01~03", "2026-12-01", "初筛菌株"],
                    ["HJBV0002", "B", "副溶血弧菌", "HJBV-AA-04~06", "2026-12-01", "备份"],
                ],
            ),
            (
                "杂菌",
                [
                    ["编号", "标识", "种名", "保存位置", "入库时间", "备注"],
                    ["ZJ0001", "-", "未知杂菌", "ZJ-AA-01~03", "2026-12-01", "待鉴"],
                ],
            ),
        ],
    )
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn_cfg = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "回归全功能表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx_path)},
        }
    )
    cid = conn_cfg["id"]
    pipeline.commit_sync(cid, sheet_id=ALL_STRAIN_SHEETS_ID, target_type="strain_records")
    fp_before = pipeline.get_connector(cid)["last_fingerprint"]

    # 1. 远端清空 HJBV0001 保存位置与标识，并修改备注列；同分表删 HJBV0002；单表同步 HJBV 不得误删 杂菌 ZJ0001
    _build_minimal_xlsx(
        tmp_path / "workbook.xlsx",
        [
            (
                "HJBV",
                [
                    ["编号", "标识", "种名", "保存位置", "入库时间", "备注"],
                    ["HJBV0001", "", "溶藻弧菌", "", "2026-12-01", "已复核改备注"],
                ],
            ),
            (
                "杂菌",
                [
                    ["编号", "标识", "种名", "保存位置", "入库时间", "备注"],
                    ["ZJ0001", "-", "未知杂菌", "ZJ-AA-01~03", "2026-12-01", "待鉴"],
                ],
            ),
        ],
    )
    run_hjbv = pipeline.commit_sync(cid, sheet_id="HJBV", target_type="strain_records", skip_unchanged_rows=True)
    assert run_hjbv["updated_count"] == 1
    assert run_hjbv["deleted_count"] == 1

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    h1 = conn.execute("SELECT position, box_id, code_source, metadata FROM records WHERE sample_code='HJBV0001'").fetchone()
    assert h1["position"] in (None, "")
    assert h1["box_id"] in (None, "")
    assert h1["code_source"] in (None, "")
    assert json.loads(h1["metadata"])["notes"] == "已复核改备注"
    assert conn.execute("SELECT 1 FROM records WHERE sample_code='HJBV0002'").fetchone() is None
    assert conn.execute("SELECT 1 FROM records WHERE sample_code='ZJ0001'").fetchone() is not None

    # 2. keep_local 在存在冲突时不覆盖 last_fingerprint
    _build_minimal_xlsx(
        tmp_path / "workbook.xlsx",
        [
            (
                "HJBV",
                [
                    ["编号", "标识", "种名", "保存位置", "入库时间", "备注"],
                    ["HJBV0001", "-", "更改物种冲突", "HJBV-AA-01~03", "2026-12-01", "冲突"],
                ],
            ),
            (
                "杂菌",
                [
                    ["编号", "标识", "种名", "保存位置", "入库时间", "备注"],
                    ["ZJ0001", "-", "未知杂菌", "ZJ-AA-01~03", "2026-12-01", "待鉴"],
                ],
            ),
        ],
    )
    fp_prev = pipeline.get_connector(cid)["last_fingerprint"]
    run_keep = pipeline.commit_sync(
        cid,
        sheet_id=ALL_STRAIN_SHEETS_ID,
        target_type="strain_records",
        conflict_strategy="keep_local",
    )
    assert run_keep["conflict_count"] == 2
    assert pipeline.get_connector(cid)["last_fingerprint"] == fp_prev
    assert fp_before != fp_prev

    # 3. 远端 0 行时触发防误清空熔断，本地记录全部保留
    _build_minimal_xlsx(
        tmp_path / "workbook.xlsx",
        [("编码汇总", [["名称", "属码"], ["编码规则", "说明"]])],
    )
    run_guard = pipeline.commit_sync(cid, sheet_id=ALL_STRAIN_SHEETS_ID, target_type="strain_records")
    assert run_guard["deletion_guard_triggered"] is True
    assert run_guard["deleted_count"] == 0
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 2
    conn.close()

    # 4. invalidate_cache() 清空 _last_load_time 后紧接着 /api/strain/load 绝不返回 throttled
    mgr = StrainDBManager(db_path=str(db_path))
    monkeypatch_ctx = pytest.MonkeyPatch()
    monkeypatch_ctx.setattr("src.backend.strain_db.get_strain_db_manager", lambda: mgr)
    try:
        strains_route.invalidate_cache()
        client = TestClient(api_server.app)
        r1 = client.get("/api/strain/load")
        assert r1.status_code == 200
        assert r1.json().get("status") != "throttled"
        strains_route.invalidate_cache()
        r2 = client.get("/api/strain/load")
        assert r2.status_code == 200
        assert r2.json().get("status") != "throttled"
        assert len(r2.json()["records"]) == 2
    finally:
        monkeypatch_ctx.undo()
        strains_route.invalidate_cache()


def test_strain_sync_skips_unchanged_rows_with_physical_freezer_box_id(tmp_path: Path) -> None:
    """已入物理冰箱的菌株本地保留物理 box_id，二次在线同步时不得反复误判为变更并重复生成 Outbox。"""
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path)

    csv_path = tmp_path / "strain_freezer.csv"
    csv_path.write_text(
        "\n".join(
            [
                "编号,种名,菌株来源,保存位置,入库时间",
                "HJBV0001,Vibrio parahaemolyticus,海水,HJBV-AA-01~03,2026-12-09",
            ]
        ),
        encoding="utf-8",
    )

    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins"),
        snapshots_dir=tmp_path / "snapshots",
    )
    connector = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "物理冰箱菌株同步测试",
            "target_type": "strain_records",
            "config": {"path": str(csv_path)},
        }
    )

    run1 = pipeline.commit_sync(connector["id"], conflict_strategy="overwrite_remote")
    assert run1["inserted_count"] == 1

    # 模拟该菌株已分配进物理冰箱，box_id 为物理盒 ID
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE records SET freezer_id = 'freezer_1', box_id = 'box_2_1_1_1' WHERE sample_code = 'HJBV0001'"
        )
        conn.execute("DELETE FROM sync_outbox")
        conn.commit()

    # 表格数据未变，再次同步应 0 更新、全部跳过，且不产生无意义的 bacterial Outbox
    run2 = pipeline.commit_sync(
        connector["id"],
        conflict_strategy="overwrite_remote",
        skip_unchanged_rows=True,
    )
    assert run2["inserted_count"] == 0
    assert run2["updated_count"] == 0
    assert run2["skipped_count"] == 1

    with sqlite3.connect(db_path) as conn:
        box_after = conn.execute("SELECT box_id FROM records WHERE sample_code = 'HJBV0001'").fetchone()[0]
        pending_cnt = conn.execute("SELECT COUNT(*) FROM sync_outbox WHERE status = 'pending'").fetchone()[0]
    assert box_after == "box_2_1_1_1"
    assert pending_cnt == 0



