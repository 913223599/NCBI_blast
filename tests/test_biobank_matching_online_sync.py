# -*- coding: utf-8 -*-
"""配型谱在线表格模板生成、双工作表推送与双向拉取闭环离线测试。"""
from __future__ import annotations

import io
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _seed_matching_db(db_path: Path) -> str:
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.strain_db import StrainDBManager

    mgr = StrainDBManager(db_path=db_path)
    mgr.save_records_batch(
        [
            {
                "id": "rec_phage_1",
                "name": "Phage Alpha",
                "strain": "HP001",
                "sampleCode": "SMPS0001",
                "sampleType": "Phage",
                "species": "Vibrio phage",
            },
            {
                "id": "rec_phage_2",
                "name": "Phage Beta",
                "sampleCode": "SMPS0002",
                "sampleType": "Phage",
                "species": "Vibrio phage",
            },
            {
                "id": "rec_host_1",
                "name": "Vibrio A",
                "strain": "ORIG-A",
                "sampleCode": "SMBS0001",
                "sampleType": "Bacteria",
                "species": "沙门氏菌",
            },
            {
                "id": "rec_host_2",
                "name": "Vibrio B",
                "sampleCode": "SMBS0002",
                "sampleType": "Bacteria",
                "species": "副溶血弧菌",
            },
        ]
    )
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "默认配型面板", "assay_method": "spot"})
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "rec_phage_1",
                "phage_name": "Phage Alpha",
                "host_strain_id": "rec_host_1",
                "host_name": "Vibrio A",
                "host_species": "沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
                "eop": 1.0,
                "assay_date": "2026-12-06",
                "operator": "LabUser",
                "notes": "全裂解",
            },
            {
                "phage_sample_id": "rec_phage_2",
                "phage_name": "Phage Beta",
                "host_strain_id": "rec_host_2",
                "host_name": "Vibrio B",
                "host_species": "副溶血弧菌",
                "spot_grade": "-",
                "lysis_score": 0,
                "notes": "无裂解",
            },
        ],
        default_panel_id=panel["id"],
    )
    return str(panel["id"])


class _FakeMatchingSheetDB:
    """内存模拟 TencentDocsSheetDBSession，记录推送与清理调用。"""

    def __init__(self, initial_sheets: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self.sheets: Dict[str, Dict[str, Any]] = initial_sheets or {
            "Sheet1": {"sheet_id": "s1", "title": "Sheet1", "index": 0, "row_count": 100, "col_count": 20, "cells": {}}
        }
        self.clear_calls: List[Tuple[str, int, int, int, int]] = []
        self.freeze_calls: List[Tuple[str, int, int]] = []
        self.batch_write_calls: List[Tuple[str, int]] = []
        self.deleted_sheets: List[str] = []
        self.wait_saved_calls = 0

    def list_sheets_live(self) -> List[Dict[str, Any]]:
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

    def read_sheet_live(self, sheet_name: str, *, max_rows: Optional[int] = None, max_cols: int = 80) -> Dict[str, Any]:
        del max_rows, max_cols
        target = next((s for s in self.sheets.values() if s["title"] == sheet_name), None)
        if target is None:
            raise KeyError(sheet_name)
        cells = target["cells"]
        if not cells:
            return {
                "sheet_id": target["sheet_id"],
                "sheet_name": sheet_name,
                "non_empty_rows": 0,
                "non_empty_cols": 0,
                "headers": [],
                "formatted_grid": [],
                "raw_grid": [],
                "truncated": False,
            }
        max_r = max(r for r, _ in cells)
        max_c = max(c for _, c in cells)
        fmt_grid = [[str(cells.get((r, c), "")) for c in range(max_c + 1)] for r in range(max_r + 1)]
        return {
            "sheet_id": target["sheet_id"],
            "sheet_name": sheet_name,
            "non_empty_rows": len(fmt_grid),
            "non_empty_cols": max_c + 1,
            "headers": fmt_grid[0],
            "formatted_grid": fmt_grid,
            "raw_grid": fmt_grid,
            "truncated": False,
        }

    def rename_sheet(self, old_name: str, new_name: str) -> Any:
        from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

        target = next(s for s in self.sheets.values() if s["title"] == old_name)
        target["title"] = new_name
        return SheetMutationResult(ok=True, operation="rename_sheet", sheet_name=new_name, verified=True)

    def create_sheet(self, sheet_name: str, *, row_count: int = 100, col_count: int = 26) -> Any:
        from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

        sid = f"s_{len(self.sheets) + 1}"
        self.sheets[sid] = {
            "sheet_id": sid,
            "title": sheet_name,
            "index": len(self.sheets),
            "row_count": row_count,
            "col_count": col_count,
            "cells": {},
        }
        return SheetMutationResult(ok=True, operation="create_sheet", sheet_name=sheet_name, verified=True)

    def insert_cols(self, sheet_name: str, col_index: int, count: int = 1, *, position: str = "before") -> Any:
        from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

        del col_index, position
        target = next(s for s in self.sheets.values() if s["title"] == sheet_name)
        target["col_count"] += count
        return SheetMutationResult(ok=True, operation="insert_cols", sheet_name=sheet_name, verified=True)

    def delete_sheet(self, sheet_name: str) -> Any:
        from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

        key = next((k for k, s in self.sheets.items() if s["title"] == sheet_name), None)
        if key is None:
            raise KeyError(sheet_name)
        del self.sheets[key]
        self.deleted_sheets.append(sheet_name)
        return SheetMutationResult(ok=True, operation="delete_sheet", sheet_name=sheet_name, verified=True)

    def clear_range(self, sheet_name: str, start_row: int, end_row: int, start_col: int, end_col: int) -> Any:
        from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

        target = next(s for s in self.sheets.values() if s["title"] == sheet_name)
        self.clear_calls.append((sheet_name, start_row, end_row, start_col, end_col))
        for r in range(start_row, end_row + 1):
            for c in range(start_col, end_col + 1):
                target["cells"].pop((r, c), None)
        return SheetMutationResult(ok=True, operation="clear_range", sheet_name=sheet_name, verified=True)

    def batch_set_cells(self, sheet_name: str, updates: List[Any]) -> Any:
        from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

        target = next(s for s in self.sheets.values() if s["title"] == sheet_name)
        self.batch_write_calls.append((sheet_name, len(updates)))
        for u in updates:
            if u.value is None or u.value == "":
                target["cells"].pop((int(u.row), int(u.col)), None)
            else:
                target["cells"][(int(u.row), int(u.col))] = u.value
        return SheetMutationResult(ok=True, operation="batch_set_cells", sheet_name=sheet_name, verified=True)

    def set_freeze(self, sheet_name: str, row_count: int = 1, col_count: int = 0) -> Any:
        from src.backend.services.biobank.tencent_docs_sheet_db import SheetMutationResult

        self.freeze_calls.append((sheet_name, row_count, col_count))
        return SheetMutationResult(ok=True, operation="set_freeze", sheet_name=sheet_name, verified=True)

    def wait_until_saved(self, timeout_sec: float = 15.0) -> Dict[str, Any]:
        del timeout_sec
        self.wait_saved_calls += 1
        return {"ok": True, "state": "saved"}

    def to_exported_sheets(self) -> List[Tuple[Any, Any]]:
        from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset

        ordered = sorted(self.sheets.values(), key=lambda s: int(s["index"]))
        out: List[Tuple[Any, Any]] = []
        for s in ordered:
            live = self.read_sheet_live(s["title"])
            grid = live["formatted_grid"]
            headers = [str(c) for c in grid[0]] if grid else []
            rows = [list(r) for r in grid[1:]] if len(grid) > 1 else []
            out.append(
                (
                    SheetMeta(sheet_id=s["title"], title=s["title"], row_count=len(rows), col_count=len(headers)),
                    TabularDataset(headers=headers, rows=rows, source_label=s["title"]),
                )
            )
        return out


def test_matching_template_xlsx_generation_with_data_and_empty_mode(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_DETAIL_HEADERS,
        MATCHING_DETAIL_SHEET_NAME,
        MATCHING_MATRIX_SHEET_NAME,
        build_matching_export_tables,
        build_matching_workbook_xlsx_bytes,
    )

    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    panel_id = _seed_matching_db(db_path)

    tables = build_matching_export_tables(db_path, panel_id=panel_id, include_existing_data=True)
    assert MATCHING_DETAIL_HEADERS[:4] == ("噬菌体编号", "噬菌体原编号", "宿主菌编号", "宿主菌原编号")
    assert tables["detail_headers"] == list(MATCHING_DETAIL_HEADERS)
    assert len(tables["detail_rows"]) == 2
    assert tables["detail_rows"][0][:4] == ["SMPS0001", "HP001", "SMBS0001", "ORIG-A"]
    assert tables["detail_rows"][1][:4] == ["SMPS0002", "", "SMBS0002", ""]
    assert tables["matrix_headers"][0] == "噬菌体 \\ 宿主菌"
    assert len(tables["matrix_rows"]) == 2

    xlsx_bytes = build_matching_workbook_xlsx_bytes(db_path, panel_id=panel_id, include_existing_data=True)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    assert wb.sheetnames == ["SMBS-矩阵", "SMBS-汇总"]
    summary_ws = wb["SMBS-汇总"]
    assert summary_ws.max_row == 3  # 1 表头 + 2 条阳性记录

    # 完整归档模式（archive_full）仍保留 19 列全量历史明细表
    archive_bytes = build_matching_workbook_xlsx_bytes(
        db_path, panel_id=panel_id, include_existing_data=True, export_mode="archive_full"
    )
    wb_archive = openpyxl.load_workbook(io.BytesIO(archive_bytes), data_only=True)
    assert wb_archive.sheetnames == ["SMBS-明细", "SMBS-矩阵"]
    detail_ws = wb_archive["SMBS-明细"]
    assert [cell.value for cell in detail_ws[1]] == list(MATCHING_DETAIL_HEADERS)
    assert detail_ws.cell(row=2, column=1).value == "SMPS0001"
    assert detail_ws.cell(row=2, column=2).value == "HP001"
    assert detail_ws.cell(row=2, column=7).value == "CL"

    # 向后兼容 split_by_species=False 单工作表导出模式
    legacy_compact_bytes = build_matching_workbook_xlsx_bytes(
        db_path, panel_id=panel_id, include_existing_data=True, split_by_species=False
    )
    wb_legacy_compact = openpyxl.load_workbook(io.BytesIO(legacy_compact_bytes), data_only=True)
    assert wb_legacy_compact.sheetnames == ["配型矩阵", "配型汇总"]

    legacy_bytes = build_matching_workbook_xlsx_bytes(
        db_path,
        panel_id=panel_id,
        include_existing_data=True,
        split_by_species=False,
        export_mode="archive_full",
    )
    wb_legacy = openpyxl.load_workbook(io.BytesIO(legacy_bytes), data_only=True)
    assert wb_legacy.sheetnames == [MATCHING_DETAIL_SHEET_NAME, MATCHING_MATRIX_SHEET_NAME]

    # 验证未绑定实体 ID 的旧测定仍能按名称/编号反查台账兜底补全编号与原编号
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [{"phage_name": "SMPS0001", "host_name": "SMBS0002", "spot_grade": "++", "lysis_score": 3}],
        default_panel_id=panel_id,
    )
    fallback_tables = build_matching_export_tables(db_path, panel_id=panel_id, include_existing_data=True)
    unlinked_row = next(r for r in fallback_tables["detail_rows"] if r[0] == "SMPS0001" and r[2] == "SMBS0002")
    assert unlinked_row[:4] == ["SMPS0001", "HP001", "SMBS0002", ""]

    empty_bytes = build_matching_workbook_xlsx_bytes(db_path, include_existing_data=False)
    wb_empty = openpyxl.load_workbook(io.BytesIO(empty_bytes), data_only=True)
    assert wb_empty.sheetnames == ["SMBS-矩阵", "SMBS-汇总"]
    empty_ws = wb_empty["SMBS-汇总"]
    assert str(empty_ws.cell(row=2, column=1).value).startswith("示例：")


def test_push_matching_to_remote_initializes_sheets_clears_tail_and_syncs_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.matching_sheet_sync import (
        ALL_MATCHING_SHEETS_ID,
        push_matching_to_remote,
    )
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.biobank.sync_scheduler import BiobankSyncScheduler

    db_path = tmp_path / "strain.db"
    _seed_matching_db(db_path)

    secret_store = BiobankSecretStore(tmp_path / ".secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-配型谱",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001", "profile_name": "default"},
        }
    )

    fake_db = _FakeMatchingSheetDB()

    @contextmanager
    def fake_session_factory(*args: Any, **kwargs: Any):
        del args, kwargs
        yield fake_db

    res = push_matching_to_remote(
        pipeline,
        conn["id"],
        export_mode="archive_full",
        session_factory=fake_session_factory,
    )
    assert res["ok"] is True
    assert res["verified"] is True
    assert res["pushed_assay_count"] == 2
    assert res["split_by_species"] is True
    assert res["detail_sheet_name"] == ALL_MATCHING_SHEETS_ID
    assert res["detail_sheet_names"] == ["SMBS-明细"]
    assert res["matrix_sheet_names"] == ["SMBS-矩阵"]
    titles = [s["title"] for s in fake_db.list_sheets_live()]
    assert titles == ["SMBS-明细", "SMBS-矩阵"]
    assert fake_db.wait_saved_calls == 1

    updated_conn = pipeline.get_connector(conn["id"])
    assert updated_conn["auto_sync_sheet_id"] == ALL_MATCHING_SHEETS_ID
    assert updated_conn["last_fingerprint"] == res["fingerprint"]

    # 写后立即触发 scheduler.check_connector_now，导出与推送指纹完全一致，应零重复写入
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: fake_db.to_exported_sheets(),
    )
    scheduler = BiobankSyncScheduler(pipeline=pipeline)
    import asyncio

    check_res = asyncio.run(scheduler.check_connector_now(conn["id"], force_refresh=True))
    assert check_res["status"] == "unchanged"
    assert check_res["changed"] is False

    # 模拟旧表存在多余尾行：向第 5 行写入垃圾数据，重新推送 2 行数据应触发 clear_range 清尾
    detail_sh = next(s for s in fake_db.sheets.values() if s["title"] == "SMBS-明细")
    detail_sh["cells"][(5, 0)] = "STALE_ROW"
    res2 = push_matching_to_remote(
        pipeline, conn["id"], export_mode="archive_full", session_factory=fake_session_factory
    )
    assert res2["ok"] is True
    assert any(c[0] == "SMBS-明细" and c[1] == 3 and c[2] == 5 for c in fake_db.clear_calls)
    assert (5, 0) not in detail_sh["cells"]


def test_matching_pull_sync_spot_grade_alignment_and_remote_delete_pruning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.matching_sheet_sync import MATCHING_DETAIL_HEADERS
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline, _SPOT_GRADE_SCORES, _parse_assay_cell

    assert _SPOT_GRADE_SCORES["CL"] == 5
    assert _SPOT_GRADE_SCORES["+++"] == 4
    assert _SPOT_GRADE_SCORES["++"] == 3
    assert _SPOT_GRADE_SCORES["+"] == 2
    assert _SPOT_GRADE_SCORES["±"] == 1
    assert _SPOT_GRADE_SCORES["-"] == 0
    assert _parse_assay_cell("5") == {"spot_grade": None, "lysis_score": 5, "eop": None}

    db_path = tmp_path / "strain.db"
    _seed_matching_db(db_path)

    secret_store = BiobankSecretStore(tmp_path / ".secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-配型拉取",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        }
    )

    remote_rows_v1 = [
        ["示例：SMPS0001", "HP001", "SMBS0001", "ORIG-001", "沙门氏菌", "spot", "++", "3", "", "", "", "", "1", "", "", "", ""],
        ["SMPS0001", "HP001", "SMBS0001", "ORIG-A", "沙门氏菌", "spot", "+++", "", "0.9", "", "", "", "1", "2026-12-07", "Op", "更新评分", ""],
        ["SMPS0002", "", "SMBS0002", "", "副溶血弧菌", "spot", "-", "0", "", "", "", "", "1", "2026-12-07", "Op", "", ""],
    ]
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: [
            (
                SheetMeta(sheet_id="配型明细", title="配型明细", row_count=3, col_count=len(MATCHING_DETAIL_HEADERS)),
                TabularDataset(headers=list(MATCHING_DETAIL_HEADERS), rows=remote_rows_v1, source_label="配型明细"),
            )
        ],
    )

    run1 = pipeline.commit_sync(conn["id"], sheet_id="配型明细", target_type="matching_assays")
    assert run1["updated_count"] == 2  # 与既有两条按 phage+host 对接管更新，不重复插入
    store = MatchingStore(db_path=db_path)
    assays1 = store.list_assays()
    assert len(assays1) == 2
    alpha = next(a for a in assays1 if a["phage_sample_id"] == "rec_phage_1")
    assert alpha["spot_grade"] == "+++"
    assert alpha["lysis_score"] == 4
    assert alpha["host_strain_id"] == "rec_host_1"

    # 远端删除 Phage Beta 这一行后再次拉取，应精准清理本地缺失的连接器归属配型行
    remote_rows_v2 = [remote_rows_v1[1]]
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: [
            (
                SheetMeta(sheet_id="配型明细", title="配型明细", row_count=1, col_count=len(MATCHING_DETAIL_HEADERS)),
                TabularDataset(headers=list(MATCHING_DETAIL_HEADERS), rows=remote_rows_v2, source_label="配型明细"),
            )
        ],
    )
    run2 = pipeline.commit_sync(
        conn["id"],
        sheet_id="配型明细",
        target_type="matching_assays",
        delete_missing_mode="prune_unreferenced",
    )
    assert run2["deleted_count"] == 1
    assert len(store.list_assays()) == 1


def test_matching_online_routes_download_and_push(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("openpyxl")
    from src.backend import strain_db
    from src.backend.routes import biobank_connectors as bc_route
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    _seed_matching_db(db_path)
    mgr = strain_db.StrainDBManager(db_path=db_path)
    monkeypatch.setattr(strain_db, "get_strain_db_manager", lambda: mgr)

    secret_store = BiobankSecretStore(tmp_path / ".secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "本地配型表",
            "target_type": "matching_assays",
            "config": {"path": str(tmp_path / "matching_sync.xlsx")},
        }
    )

    monkeypatch.setattr(bc_route, "_get_plugin_manager", lambda: plugin_mgr)
    monkeypatch.setattr(bc_route, "_get_sync_pipeline", lambda: pipeline)

    app = FastAPI()
    app.include_router(bc_route.router)
    client = TestClient(app)

    dl_resp = client.get("/api/biobank/matching/online-template/download?include_data=true")
    assert dl_resp.status_code == 200
    assert "spreadsheetml" in dl_resp.headers["content-type"]
    assert dl_resp.content[:2] == b"PK"

    push_resp = client.post(f"/api/biobank/connectors/{conn['id']}/push-matching", json={})
    assert push_resp.status_code == 200
    body = push_resp.json()
    assert body["ok"] is True
    assert (tmp_path / "matching_sync.xlsx").is_file()


def test_push_matching_diff_cell_writes_and_remote_conflict_guard(tmp_path: Path) -> None:
    """推送前校验远端指纹防止多人覆盖，且仅写差异单元格并跳过未变更矩阵与表。"""
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.matching_sheet_sync import (
        push_matching_to_remote,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    panel_id = _seed_matching_db(db_path)

    secret_store = BiobankSecretStore(tmp_path / ".secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-协同测试",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001", "profile_name": "default"},
        }
    )

    fake_db = _FakeMatchingSheetDB()

    @contextmanager
    def fake_session_factory(*args: Any, **kwargs: Any):
        del args, kwargs
        yield fake_db

    # 1. 首次推送全量建表
    res1 = push_matching_to_remote(pipeline, conn["id"], panel_id=panel_id, session_factory=fake_session_factory)
    assert res1["ok"] is True
    assert res1["updated_cells"] > 0

    # 2. 无变更再次推送：应 0 单元格写入且跳过 batch_set_cells
    writes_before_noop = len(fake_db.batch_write_calls)
    res2 = push_matching_to_remote(pipeline, conn["id"], panel_id=panel_id, session_factory=fake_session_factory)
    assert res2["ok"] is True
    assert res2["updated_cells"] == 0
    assert res2["skipped_unchanged_cells"] > 0
    assert len(fake_db.batch_write_calls) == writes_before_noop

    # 3. 本地仅修改 1 条备注（矩阵不变化）：远端未被他人改过，应仅写 1 个差异单元格且跳过矩阵表
    store = MatchingStore(db_path=db_path)
    assays = store.list_assays(panel_id=panel_id)
    beta = next(a for a in assays if a["phage_sample_id"] == "rec_phage_2")
    store.upsert_assays_batch(
        [
            {
                "id": beta["id"],
                "phage_sample_id": beta["phage_sample_id"],
                "host_strain_id": beta["host_strain_id"],
                "host_name": beta["host_name"],
                "spot_grade": beta["spot_grade"],
                "lysis_score": beta["lysis_score"],
                "notes": "本地新增备注",
            }
        ],
        default_panel_id=panel_id,
    )
    res3 = push_matching_to_remote(pipeline, conn["id"], panel_id=panel_id, session_factory=fake_session_factory)
    assert res3["ok"] is True
    assert res3["detail_updated_cells"] == 1
    assert res3["matrix_updated_cells"] == 0
    assert res3["updated_cells"] == 1

    # 4. 模拟同事直接改动远端在线矩阵表单元格，且本地也改了一处 -> 必须触发冲突拦截
    matrix_sh = next(s for s in fake_db.sheets.values() if s["title"] == "SMBS-矩阵")
    orig_matrix_val = matrix_sh["cells"][(1, 1)]
    matrix_sh["cells"][(1, 1)] = "+"
    store.upsert_assays_batch(
        [
            {
                "id": beta["id"],
                "phage_sample_id": beta["phage_sample_id"],
                "host_strain_id": beta["host_strain_id"],
                "host_name": beta["host_name"],
                "spot_grade": beta["spot_grade"],
                "lysis_score": beta["lysis_score"],
                "notes": "冲突前本地修改",
            }
        ],
        default_panel_id=panel_id,
    )
    writes_before_conflict = len(fake_db.batch_write_calls)
    conflict_res = push_matching_to_remote(
        pipeline,
        conn["id"],
        panel_id=panel_id,
        session_factory=fake_session_factory,
    )
    assert conflict_res["ok"] is False
    assert conflict_res["conflict"] is True
    assert conflict_res["error_code"] == "remote_conflict"
    assert len(fake_db.batch_write_calls) == writes_before_conflict
    assert matrix_sh["cells"][(1, 1)] == "+"

    # 5. 用户确认强制覆盖后，携带 force_overwrite=True 成功写入
    forced_res = push_matching_to_remote(
        pipeline,
        conn["id"],
        panel_id=panel_id,
        force_overwrite=True,
        session_factory=fake_session_factory,
    )
    assert forced_res["ok"] is True
    assert forced_res["verified"] is True
    assert forced_res["force_overwritten"] is True
    assert matrix_sh["cells"][(1, 1)] == orig_matrix_val

    # 6. 首次接入（last_fingerprint 为空）但远端已有与本地不同的数据时，同样保护拦截
    conn_new = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-已有表防误覆盖",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0002", "profile_name": "default"},
        }
    )
    matrix_sh["cells"][(1, 1)] = "+"
    guard_res = push_matching_to_remote(
        pipeline,
        conn_new["id"],
        panel_id=panel_id,
        session_factory=fake_session_factory,
    )
    assert guard_res["ok"] is False
    assert guard_res["conflict"] is True
    assert guard_res["error_code"] == "remote_conflict"


def _seed_multi_genus_matching_db(db_path: Path) -> str:
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.strain_db import StrainDBManager

    mgr = StrainDBManager(db_path=db_path)
    mgr.save_records_batch(
        [
            {"id": "p_sm_1", "name": "SMPS0001", "strain": "SP-1", "sampleCode": "SMPS0001", "sampleType": "Phage"},
            {"id": "p_hj_1", "name": "HJPV0001", "strain": "HP-1", "sampleCode": "HJPV0001", "sampleType": "Phage"},
            {"id": "p_qd_1", "name": "QDPA0001", "strain": "QP-1", "sampleCode": "QDPA0001", "sampleType": "Phage"},
            {"id": "h_sm_1", "name": "SMBS0001", "strain": "ORIG-SM1", "sampleCode": "SMBS0001", "sampleType": "Bacteria", "species": "沙门氏菌"},
            {"id": "h_hj_1", "name": "HJBV0001", "strain": "ORIG-HJ1", "sampleCode": "HJBV0001", "sampleType": "Bacteria", "species": "副溶血弧菌"},
            {"id": "h_qd_1", "name": "QDBA0001", "strain": "ORIG-QD1", "sampleCode": "QDBA0001", "sampleType": "Bacteria", "species": "嗜水气单胞菌"},
            {"id": "h_zj_1", "name": "ZJ0001", "sampleCode": "ZJ0001", "sampleType": "Bacteria", "species": "杂菌"},
        ]
    )
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "多属默认面板", "assay_method": "spot"})
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p_sm_1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h_sm_1",
                "host_name": "SMBS0001",
                "host_species": "沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
            },
            {
                "phage_sample_id": "p_hj_1",
                "phage_name": "HJPV0001",
                "host_strain_id": "h_hj_1",
                "host_name": "HJBV0001",
                "host_species": "副溶血弧菌",
                "spot_grade": "+++",
                "lysis_score": 4,
            },
            {
                "phage_sample_id": "p_qd_1",
                "phage_name": "QDPA0001",
                "host_strain_id": "h_qd_1",
                "host_name": "QDBA0001",
                "host_species": "嗜水气单胞菌",
                "spot_grade": "++",
                "lysis_score": 3,
            },
            {
                "phage_name": "EC_PHAGE_1",
                "host_name": "EC_HOST_1",
                "host_species": "大肠杆菌",
                "spot_grade": "+",
                "lysis_score": 2,
            },
            {
                "phage_sample_id": "p_sm_1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h_zj_1",
                "host_name": "ZJ0001",
                "host_species": "杂菌",
                "spot_grade": "±",
                "lysis_score": 1,
            },
            {
                "phage_name": "ISO_PHAGE",
                "host_name": "ISO_HOST",
                "host_species": "未知新菌*",
                "spot_grade": "-",
                "lysis_score": 0,
            },
        ],
        default_panel_id=panel["id"],
    )
    return str(panel["id"])


def test_matching_multi_species_split_xlsx_and_isolated_matrices(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from src.backend.services.biobank.matching_sheet_sync import (
        build_matching_export_tables,
        build_matching_workbook_xlsx_bytes,
    )

    db_path = tmp_path / "strain.db"
    panel_id = _seed_multi_genus_matching_db(db_path)

    tables = build_matching_export_tables(db_path, panel_id=panel_id, include_existing_data=True, split_by_species=True)
    assert tables["split_by_species"] is True
    assert tables["assay_count"] == 6
    group_codes = [g["group_code"] for g in tables["groups"]]
    assert set(group_codes) == {"DCBE", "HJBV", "QDBA", "SMBS", "SP::未知新菌", "ZJ"}
    assert "UNCLASSIFIED" not in group_codes  # 有物种名时按清理后的自定义物种命名组

    sm_group = next(g for g in tables["groups"] if g["group_code"] == "SMBS")
    assert sm_group["detail_sheet_name"] == "SMBS-明细"
    assert sm_group["matrix_sheet_name"] == "SMBS-矩阵"
    assert sm_group["matrix_headers"] == ["噬菌体 \\ 宿主菌", "SMBS0001"]
    assert [row[0] for row in sm_group["matrix_rows"]] == ["SMPS0001"]

    hj_group = next(g for g in tables["groups"] if g["group_code"] == "HJBV")
    assert hj_group["matrix_headers"] == ["噬菌体 \\ 宿主菌", "HJBV0001"]
    assert [row[0] for row in hj_group["matrix_rows"]] == ["HJPV0001"]

    dc_group = next(g for g in tables["groups"] if g["group_code"] == "DCBE")
    assert dc_group["detail_sheet_name"] == "DCBE-明细"

    zj_group = next(g for g in tables["groups"] if g["group_code"] == "ZJ")
    assert zj_group["detail_sheet_name"] == "杂菌-明细"
    assert zj_group["matrix_sheet_name"] == "杂菌-矩阵"

    custom_group = next(g for g in tables["groups"] if g["detail_sheet_name"] == "未知新菌-明细")
    assert custom_group["matrix_sheet_name"] == "未知新菌-矩阵"

    xlsx_bytes = build_matching_workbook_xlsx_bytes(db_path, panel_id=panel_id, include_existing_data=True)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    for g in tables["groups"]:
        assert g["matrix_sheet_name"] in wb.sheetnames
        assert g["summary_sheet_name"] in wb.sheetnames
        m_idx = wb.sheetnames.index(g["matrix_sheet_name"])
        s_idx = wb.sheetnames.index(g["summary_sheet_name"])
        assert s_idx == m_idx + 1


def test_push_matching_multi_species_migrates_legacy_sheets_and_roundtrips_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.matching_sheet_sync import (
        ALL_MATCHING_SHEETS_ID,
        MATCHING_DETAIL_HEADERS,
        MATCHING_DETAIL_SHEET_NAME,
        MATCHING_MATRIX_SHEET_NAME,
        build_matching_export_tables,
        push_matching_to_remote,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import compute_normalized_fingerprint
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.biobank.sync_scheduler import BiobankSyncScheduler

    db_path = tmp_path / "strain.db"
    from src.backend.strain_db import StrainDBManager

    mgr = StrainDBManager(db_path=db_path)
    mgr.save_records_batch(
        [
            {"id": "p_sm", "name": "SMPS0001", "sampleCode": "SMPS0001", "sampleType": "Phage"},
            {"id": "p_hj", "name": "HJPV0001", "sampleCode": "HJPV0001", "sampleType": "Phage"},
            {"id": "h_sm", "name": "SMBS0001", "sampleCode": "SMBS0001", "sampleType": "Bacteria", "species": "沙门氏菌"},
            {"id": "h_hj", "name": "HJBV0001", "sampleCode": "HJBV0001", "sampleType": "Bacteria", "species": "副溶血弧菌"},
        ]
    )
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "默认面板", "assay_method": "spot"})
    panel_id = str(panel["id"])
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p_sm", "phage_name": "SMPS0001", "host_strain_id": "h_sm", "host_name": "SMBS0001", "host_species": "沙门氏菌", "spot_grade": "CL", "lysis_score": 5},
            {"phage_sample_id": "p_hj", "phage_name": "HJPV0001", "host_strain_id": "h_hj", "host_name": "HJBV0001", "host_species": "副溶血弧菌", "spot_grade": "+++", "lysis_score": 4},
        ],
        default_panel_id=panel_id,
    )

    secret_store = BiobankSecretStore(tmp_path / ".secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-配型旧表升级",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleLegacy01", "profile_name": "default"},
        }
    )

    # 预先在远端放入与本地一致的旧单表（配型明细 + 配型矩阵），并记录基线指纹
    legacy_tables = build_matching_export_tables(
        db_path, panel_id=panel_id, include_existing_data=True, scope=panel_id, split_by_species=False
    )
    legacy_fp = compute_normalized_fingerprint(legacy_tables["normalized_rows"], target_type="matching_assays")
    pipeline.update_connector_check_state(conn["id"], last_change_status="synced", last_fingerprint=legacy_fp)

    legacy_detail_cells: Dict[Tuple[int, int], Any] = {
        (0, c_idx): h for c_idx, h in enumerate(MATCHING_DETAIL_HEADERS)
    }
    for r_idx, row in enumerate(legacy_tables["detail_rows"], start=1):
        for c_idx, val in enumerate(row):
            if val != "":
                legacy_detail_cells[(r_idx, c_idx)] = val

    fake_db = _FakeMatchingSheetDB(
        initial_sheets={
            "s_legacy_d": {"sheet_id": "s_legacy_d", "title": MATCHING_DETAIL_SHEET_NAME, "index": 0, "row_count": 100, "col_count": 20, "cells": legacy_detail_cells},
            "s_legacy_m": {"sheet_id": "s_legacy_m", "title": MATCHING_MATRIX_SHEET_NAME, "index": 1, "row_count": 100, "col_count": 20, "cells": {(0, 0): "噬菌体 \\ 宿主菌"}},
        }
    )

    @contextmanager
    def fake_session_factory(*args: Any, **kwargs: Any):
        del args, kwargs
        yield fake_db

    res = push_matching_to_remote(pipeline, conn["id"], panel_id=panel_id, session_factory=fake_session_factory)
    assert res["ok"] is True
    assert res["verified"] is True
    assert set(res["summary_sheet_names"]) == {"HJBV-汇总", "SMBS-汇总"}
    assert set(res["matrix_sheet_names"]) == {"HJBV-矩阵", "SMBS-矩阵"}
    assert set(res["removed_legacy_sheets"]) == {MATCHING_DETAIL_SHEET_NAME, MATCHING_MATRIX_SHEET_NAME}
    titles = [s["title"] for s in fake_db.list_sheets_live()]
    assert MATCHING_DETAIL_SHEET_NAME not in titles
    assert MATCHING_MATRIX_SHEET_NAME not in titles
    assert titles == ["HJBV-矩阵", "HJBV-汇总", "SMBS-矩阵", "SMBS-汇总"]

    updated_conn = pipeline.get_connector(conn["id"])
    assert updated_conn["auto_sync_sheet_id"] == ALL_MATCHING_SHEETS_ID

    # 调度器全量矩阵拉取（自动跳过 *-汇总）：指纹应 100% 匹配并报告 unchanged
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: fake_db.to_exported_sheets(),
    )
    scheduler = BiobankSyncScheduler(pipeline=pipeline)
    check_res = asyncio.run(scheduler.check_connector_now(conn["id"], force_refresh=True))
    assert check_res["status"] == "unchanged"
    assert check_res["changed"] is False

    # 远端修改 HJBV-矩阵 后再推送 -> 必须触发跨分表 remote_conflict 拦截；确认强制覆盖后仅增量修复该格
    hjbv_sh = next(s for s in fake_db.sheets.values() if s["title"] == "HJBV-矩阵")
    hjbv_sh["cells"][(1, 1)] = "+"
    blocked = push_matching_to_remote(pipeline, conn["id"], panel_id=panel_id, session_factory=fake_session_factory)
    assert blocked["ok"] is False
    assert blocked["conflict"] is True
    assert blocked["error_code"] == "remote_conflict"
    assert "HJBV-矩阵" in str(blocked["message"])

    forced = push_matching_to_remote(
        pipeline, conn["id"], panel_id=panel_id, force_overwrite=True, session_factory=fake_session_factory
    )
    assert forced["ok"] is True
    assert hjbv_sh["cells"][(1, 1)] == "+++"


def test_matching_single_species_pull_prunes_only_target_group_and_empty_group_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("openpyxl")
    from src.backend.services.biobank.connectors.local_file_sync import LocalFileSyncConnector
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.matching_sheet_sync import (
        ALL_MATCHING_SHEETS_ID,
        build_matching_workbook_xlsx_bytes,
        push_matching_to_remote,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    mgr = StrainDBManager(db_path=db_path)
    mgr.save_records_batch(
        [
            {"id": "p_sm", "name": "SMPS0001", "sampleCode": "SMPS0001", "sampleType": "Phage"},
            {"id": "p_hj", "name": "HJPV0001", "sampleCode": "HJPV0001", "sampleType": "Phage"},
            {"id": "h_sm_1", "name": "SMBS0001", "sampleCode": "SMBS0001", "sampleType": "Bacteria", "species": "沙门氏菌"},
            {"id": "h_sm_2", "name": "SMBS0002", "sampleCode": "SMBS0002", "sampleType": "Bacteria", "species": "沙门氏菌"},
            {"id": "h_hj_1", "name": "HJBV0001", "sampleCode": "HJBV0001", "sampleType": "Bacteria", "species": "副溶血弧菌"},
        ]
    )
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "默认面板", "assay_method": "spot"})
    panel_id = str(panel["id"])
    store.upsert_assays_batch(
        [
            {"phage_sample_id": "p_sm", "phage_name": "SMPS0001", "host_strain_id": "h_sm_1", "host_name": "SMBS0001", "host_species": "沙门氏菌", "spot_grade": "CL", "lysis_score": 5},
            {"phage_sample_id": "p_sm", "phage_name": "SMPS0001", "host_strain_id": "h_sm_2", "host_name": "SMBS0002", "host_species": "沙门氏菌", "spot_grade": "++", "lysis_score": 3},
            {"phage_sample_id": "p_hj", "phage_name": "HJPV0001", "host_strain_id": "h_hj_1", "host_name": "HJBV0001", "host_species": "副溶血弧菌", "spot_grade": "+++", "lysis_score": 4},
        ],
        default_panel_id=panel_id,
    )

    # 1. local_file_sync 识别归档模式分属配型 .xlsx 为 __all_matching_sheets__ 而非 __all_strain_sheets__
    xlsx_path = tmp_path / "split_matching.xlsx"
    xlsx_path.write_bytes(
        build_matching_workbook_xlsx_bytes(
            db_path, panel_id=panel_id, include_existing_data=True, export_mode="archive_full"
        )
    )
    local_conn = LocalFileSyncConnector()
    local_sheets = local_conn.list_sheets({"path": str(xlsx_path)}, {})
    assert local_sheets[0].sheet_id == ALL_MATCHING_SHEETS_ID
    assert all(m.sheet_id != ALL_STRAIN_SHEETS_ID for m in local_sheets)
    merged_local = local_conn.fetch_sheet({"path": str(xlsx_path)}, {}, sheet_id=ALL_MATCHING_SHEETS_ID)
    assert len(merged_local.rows) == 3

    # 2. 全部分属拉取接管后，单独选择 SMBS-明细 删除 1 条，绝不能误删 HJBV 的记录
    secret_store = BiobankSecretStore(tmp_path / ".secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-单属防误删",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSingle01", "profile_name": "default"},
        }
    )
    fake_db = _FakeMatchingSheetDB()

    @contextmanager
    def fake_session_factory(*args: Any, **kwargs: Any):
        del args, kwargs
        yield fake_db

    push_matching_to_remote(
        pipeline,
        conn["id"],
        panel_id=panel_id,
        export_mode="archive_full",
        session_factory=fake_session_factory,
    )
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: fake_db.to_exported_sheets(),
    )

    sheets_meta = pipeline.list_connector_sheets(conn["id"])
    assert sheets_meta[0]["sheet_id"] == ALL_MATCHING_SHEETS_ID

    full_run = pipeline.commit_sync(conn["id"], sheet_id=ALL_MATCHING_SHEETS_ID, target_type="matching_assays", panel_id=panel_id)
    assert full_run["diff_summary"]["cleaned_stats"]["sheet_counts"] == {"HJBV-明细": 1, "SMBS-明细": 2}

    # 删除远端 SMBS-明细 的第 2 行，仅对 SMBS-明细 提交同步
    sm_sh = next(s for s in fake_db.sheets.values() if s["title"] == "SMBS-明细")
    for col in range(17):
        sm_sh["cells"].pop((2, col), None)
    single_run = pipeline.commit_sync(
        conn["id"],
        sheet_id="SMBS-明细",
        target_type="matching_assays",
        panel_id=panel_id,
        delete_missing_mode="prune_unreferenced",
    )
    assert single_run["deleted_count"] == 1
    remaining = store.list_assays(panel_id=panel_id)
    assert len(remaining) == 2
    assert any(a["host_name"] == "HJBV0001" for a in remaining)

    # 3. 本地移除全部 HJBV 配型后再次推送，远端废弃 HJBV 分表应自动清理
    hjbv_assay = next(a for a in remaining if a["host_name"] == "HJBV0001")
    with pipeline._connect() as raw_conn:
        raw_conn.execute("DELETE FROM phage_host_assays WHERE id = ?", (hjbv_assay["id"],))
        raw_conn.commit()
    res_clean = push_matching_to_remote(
        pipeline,
        conn["id"],
        panel_id=panel_id,
        export_mode="archive_full",
        force_overwrite=True,
        session_factory=fake_session_factory,
    )
    assert res_clean["ok"] is True
    assert set(res_clean["removed_legacy_sheets"]) >= {"HJBV-明细", "HJBV-矩阵"}
    assert [s["title"] for s in fake_db.list_sheets_live()] == ["SMBS-明细", "SMBS-矩阵"]

def test_push_blocks_when_remote_contains_other_experiment_rows(tmp_path: Path) -> None:
    """远端表里混有其它实验的数据时，推送前必须提示将覆盖其它实验，确认后才整表重写。"""
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.matching_sheet_sync import push_matching_to_remote
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    panel_a = _seed_matching_db(db_path)

    secret_store = BiobankSecretStore(tmp_path / ".secrets.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=secret_store,
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-跨实验冲突",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001", "profile_name": "default"},
        }
    )
    fake_db = _FakeMatchingSheetDB()

    @contextmanager
    def fake_session_factory(*args: Any, **kwargs: Any):
        del args, kwargs
        yield fake_db

    first = push_matching_to_remote(pipeline, conn["id"], panel_id=panel_a, session_factory=fake_session_factory)
    assert first["ok"] is True

    # 次日另一个人新建实验，只录自己的重叠组合
    store = MatchingStore(db_path=db_path)
    panel_b = store.upsert_panel({"name": "次日重复实验"})
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "rec_phage_1",
                "phage_name": "Phage Alpha",
                "host_strain_id": "rec_host_1",
                "host_name": "Vibrio A",
                "spot_grade": "+",
                "lysis_score": 2,
            }
        ],
        default_panel_id=panel_b["id"],
    )

    blocked = push_matching_to_remote(
        pipeline, conn["id"], panel_id=panel_b["id"], session_factory=fake_session_factory
    )
    assert blocked["ok"] is False
    assert blocked["error_code"] == "remote_conflict"
    assert blocked.get("conflict_scope") == "other_panel"
    assert "默认配型面板" in blocked["message"]

    forced = push_matching_to_remote(
        pipeline,
        conn["id"],
        panel_id=panel_b["id"],
        force_overwrite=True,
        session_factory=fake_session_factory,
    )
    assert forced["ok"] is True


def test_matching_detail_sheet_and_cloud_sync_preserve_phenotype_flags_without_touching_notes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """表型标记(H/T)与读板时点使用独立列双向同步腾讯文档（不污染备注列），并完整映射至云库 condition_json。"""
    import json

    from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        TencentDocsBrowserConnector,
    )
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_DETAIL_HEADERS,
        build_matching_export_tables,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.cloud_db import row_mapper

    db_path = tmp_path / "ht_sync.db"
    panel_id = _seed_matching_db(db_path)
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "rec_phage_1",
                "phage_name": "SMPS0001",
                "host_strain_id": "rec_host_1",
                "host_name": "SMBS0001",
                "host_species": "沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
                "notes": "纯人工备注勿动",
                "condition": {"has_halo": True, "is_turbid": True, "read_timepoint": "48h"},
            }
        ],
        default_panel_id=panel_id,
    )

    # 1. 腾讯文档明细导出：独立第 18/19 列展示 H,T 与 48h，备注列完全纯净
    assert MATCHING_DETAIL_HEADERS[-2:] == ("表型标记", "读板时点")
    tables = build_matching_export_tables(db_path, panel_id=panel_id, include_existing_data=True)
    target_row = next(r for r in tables["detail_rows"] if r[0] == "SMPS0001" and r[15] == "纯人工备注勿动")
    assert target_row[15] == "纯人工备注勿动"
    assert target_row[17] == "H,T"
    assert target_row[18] == "48h"

    # 2. TiDB 云同步 row_mapper 完整包含 condition_json
    mapped = row_mapper.extract_local_rows_for_target("viral", strain_db_path=db_path)["phage_host_assays"]
    cloud_row = next(r for r in mapped if r.get("notes") == "纯人工备注勿动")
    cond_obj = json.loads(cloud_row["condition_json"])
    assert cond_obj["has_halo"] is True
    assert cond_obj["is_turbid"] is True
    assert cond_obj["read_timepoint"] == "48h"

    # 3. 腾讯文档拉取：独立列完整还原到新库 condition_json，且旧版 17 列表不抹空已有 condition_json
    db_pull = tmp_path / "ht_pull.db"
    MatchingStore(db_path=db_pull)
    secret_store = BiobankSecretStore(tmp_path / ".secrets_pull.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_pull, plugins_dir=tmp_path / "plugins_pull")
    pipeline = BiobankSyncPipeline(
        db_path=db_pull,
        plugin_manager=plugin_mgr,
        secret_store=secret_store,
        snapshots_dir=tmp_path / "snaps_pull",
    )
    conn = pipeline.create_connector(
        {
            "name": "配型连接器",
            "plugin_id": "tencent_docs_browser",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/demo"},
        }
    )
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: [
            (
                SheetMeta(sheet_id="配型明细", title="配型明细", row_count=1, col_count=len(MATCHING_DETAIL_HEADERS)),
                TabularDataset(headers=list(MATCHING_DETAIL_HEADERS), rows=[target_row], source_label="配型明细"),
            )
        ],
    )
    pipeline.commit_sync(conn["id"], sheet_id="配型明细", target_type="matching_assays")
    pulled = MatchingStore(db_path=db_pull).list_assays()
    assert len(pulled) == 1
    assert pulled[0]["notes"] == "纯人工备注勿动"
    assert pulled[0]["condition"]["has_halo"] is True
    assert pulled[0]["condition"]["is_turbid"] is True
    assert pulled[0]["condition"]["read_timepoint"] == "48h"

    # 用旧版 17 列表再次拉取覆盖，不应抹掉本地已有的 condition_json
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: [
            (
                SheetMeta(sheet_id="配型明细", title="配型明细", row_count=1, col_count=17),
                TabularDataset(
                    headers=list(MATCHING_DETAIL_HEADERS[:17]),
                    rows=[target_row[:17]],
                    source_label="配型明细",
                ),
            )
        ],
    )
    pipeline.commit_sync(conn["id"], sheet_id="配型明细", target_type="matching_assays")
    pulled_after_17 = MatchingStore(db_path=db_pull).list_assays()
    assert pulled_after_17[0]["condition"]["has_halo"] is True
    assert pulled_after_17[0]["condition"]["read_timepoint"] == "48h"


def test_matching_pull_sync_skips_unchanged_rows_and_17_vs_19_col_fingerprint_stable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配型谱拉取启用 skip_unchanged_rows 时只更新真正变化的行、不重复写库与 Outbox；17/19 列空标记指纹一致。"""
    import sqlite3

    from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import (
        TencentDocsBrowserConnector,
    )
    from src.backend.services.biobank.matching_sheet_sync import MATCHING_DETAIL_HEADERS
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.strain_sheet_normalizer import compute_normalized_fingerprint
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline, _normalize_assay_long_rows

    # 1. 17 列旧表与 19 列（空表型标记与空读板时点）指纹必须完全等价
    row_17 = ["SMPS0001", "HP001", "SMBS0001", "ORIG-1", "沙门氏菌", "spot", "++", "3", "", "", "", "", "1", "2026-12-14", "Op", "备注A", ""]
    row_19 = [*row_17, "", ""]
    norm_17 = _normalize_assay_long_rows(
        TabularDataset(headers=list(MATCHING_DETAIL_HEADERS[:17]), rows=[row_17], source_label="配型明细"),
        None,
        "conn_fp",
        None,
    )
    norm_19 = _normalize_assay_long_rows(
        TabularDataset(headers=list(MATCHING_DETAIL_HEADERS), rows=[row_19], source_label="配型明细"),
        None,
        "conn_fp",
        None,
    )
    assert compute_normalized_fingerprint(norm_17, target_type="matching_assays") == compute_normalized_fingerprint(
        norm_19, target_type="matching_assays"
    )

    # 2. 拉取 3 条记录后，再次拉取（仅 1 条改评分，2 条无变更），应仅更新 1 条、跳过 2 条
    db_path = tmp_path / "inc_pull.db"
    MatchingStore(db_path=db_path)
    secret_store = BiobankSecretStore(tmp_path / ".secrets_inc.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins_inc")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        plugin_manager=plugin_mgr,
        secret_store=secret_store,
        snapshots_dir=tmp_path / "snaps_inc",
    )
    conn = pipeline.create_connector(
        {
            "name": "配型增量测试",
            "plugin_id": "tencent_docs_browser",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/inc_demo"},
        }
    )

    rows_v1 = [
        ["SMPS0001", "", "SMBS0001", "", "沙门氏菌", "spot", "++", "3", "", "", "", "", "1", "2026-12-14", "Op", "", "", "", ""],
        ["SMPS0001", "", "SMBS0002", "", "沙门氏菌", "spot", "-", "0", "", "", "", "", "1", "2026-12-14", "Op", "", "", "", ""],
        ["SMPS0002", "", "SMBS0001", "", "沙门氏菌", "spot", "+++", "4", "", "", "", "", "1", "2026-12-14", "Op", "", "", "H", "24h"],
    ]
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: [
            (
                SheetMeta(sheet_id="配型明细", title="配型明细", row_count=3, col_count=len(MATCHING_DETAIL_HEADERS)),
                TabularDataset(headers=list(MATCHING_DETAIL_HEADERS), rows=rows_v1, source_label="配型明细"),
            )
        ],
    )
    run1 = pipeline.commit_sync(conn["id"], sheet_id="配型明细", target_type="matching_assays", skip_unchanged_rows=True)
    assert run1["inserted_count"] == 3
    assert run1["updated_count"] == 0

    # 清空 outbox 记录用于核验后续增量不会把未改行重新灌入云同步队列
    with sqlite3.connect(str(db_path)) as raw_conn:
        if raw_conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_sync_outbox'"
        ).fetchone():
            raw_conn.execute("DELETE FROM cloud_sync_outbox")
            raw_conn.commit()

    # 无任何变化再拉一次 -> 0 更新、3 跳过
    run2 = pipeline.commit_sync(conn["id"], sheet_id="配型明细", target_type="matching_assays", skip_unchanged_rows=True)
    assert run2["inserted_count"] == 0
    assert run2["updated_count"] == 0
    assert run2["skipped_count"] == 3

    # 仅修改第 2 行（SMPS0001 x SMBS0002 改为 CL/5 并加 T） -> 1 更新、2 跳过
    rows_v2 = [
        rows_v1[0],
        ["SMPS0001", "", "SMBS0002", "", "沙门氏菌", "spot", "CL", "5", "", "", "", "", "1", "2026-12-14", "Op", "", "", "T", "48h"],
        rows_v1[2],
    ]
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: [
            (
                SheetMeta(sheet_id="配型明细", title="配型明细", row_count=3, col_count=len(MATCHING_DETAIL_HEADERS)),
                TabularDataset(headers=list(MATCHING_DETAIL_HEADERS), rows=rows_v2, source_label="配型明细"),
            )
        ],
    )
    run3 = pipeline.commit_sync(conn["id"], sheet_id="配型明细", target_type="matching_assays", skip_unchanged_rows=True)
    assert run3["inserted_count"] == 0
    assert run3["updated_count"] == 1
    assert run3["skipped_count"] == 2


def test_ensure_remote_matching_columns_adds_missing_headers_without_touching_data_rows(
    tmp_path: Path,
) -> None:
    """为远端旧版 17 列配型明细表预先构造「表型标记」「读板时点」表头列，不改业务数据行且幂等。"""
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_DETAIL_HEADERS,
        ensure_remote_matching_columns,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "ensure_cols.db"
    MatchingStore(db_path=db_path)
    secret_store = BiobankSecretStore(tmp_path / ".secrets_cols.json")
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins_cols")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        plugin_manager=plugin_mgr,
        secret_store=secret_store,
        snapshots_dir=tmp_path / "snaps_cols",
    )
    conn = pipeline.create_connector(
        {
            "name": "腾讯文档-补列测试",
            "plugin_id": "tencent_docs_browser",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/cols_demo"},
        }
    )

    def _grid_to_cells(grid: List[List[str]]) -> Dict[Tuple[int, int], Any]:
        cells: Dict[Tuple[int, int], Any] = {}
        for r_idx, row in enumerate(grid):
            for c_idx, val in enumerate(row):
                if val != "":
                    cells[(r_idx, c_idx)] = val
        return cells

    fake_db = _FakeMatchingSheetDB(
        initial_sheets={
            "s1": {
                "sheet_id": "s1",
                "title": "HJBV-明细",
                "index": 0,
                "row_count": 100,
                "col_count": 17,
                "cells": _grid_to_cells(
                    [
                        list(MATCHING_DETAIL_HEADERS[:17]),
                        ["HJPV0001", "", "HJBV0001", "", "溶藻弧菌", "spot", "+++", "4", "", "", "", "", "1", "2026-12-14", "Op", "既有备注勿动", ""],
                    ]
                ),
            },
            "s2": {
                "sheet_id": "s2",
                "title": "SMBS-明细",
                "index": 1,
                "row_count": 100,
                "col_count": 20,
                "cells": _grid_to_cells(
                    [
                        list(MATCHING_DETAIL_HEADERS),
                        ["SMPS0001", "", "SMBS0001", "", "沙门氏菌", "spot", "++", "3", "", "", "", "", "1", "2026-12-14", "Op", "已有19列", "", "H", "24h"],
                    ]
                ),
            },
            "s3": {
                "sheet_id": "s3",
                "title": "HJBV-矩阵",
                "index": 2,
                "row_count": 100,
                "col_count": 10,
                "cells": _grid_to_cells(
                    [
                        ["噬菌体 \\ 宿主菌", "HJBV0001"],
                        ["HJPV0001", "4"],
                    ]
                ),
            },
        }
    )
    hjbv_sheet = fake_db.sheets["s1"]

    res1 = ensure_remote_matching_columns(
        pipeline,
        conn["id"],
        session_factory=lambda cfg, **kwargs: fake_db,
    )
    assert res1["ok"] is True
    assert res1["checked_sheets"] == 2
    assert len(res1["updated_sheets"]) == 1
    assert res1["updated_sheets"][0]["sheet_name"] == "HJBV-明细"
    assert res1["updated_sheets"][0]["added_columns"] == ["表型标记", "读板时点"]
    assert res1["skipped_sheets"] == ["SMBS-明细"]
    assert res1["added_cells"] == 2
    # 验证只写入了 2 个表头单元格，未改动第 2 行原有数据与备注，且矩阵表未受影响
    assert hjbv_sheet["cells"][(0, 17)] == "表型标记"
    assert hjbv_sheet["cells"][(0, 18)] == "读板时点"
    assert hjbv_sheet["cells"][(1, 15)] == "既有备注勿动"
    assert hjbv_sheet["col_count"] >= 19
    assert fake_db.batch_write_calls == [("HJBV-明细", 2)]

    # 再次执行幂等：不再写入任何单元格
    res2 = ensure_remote_matching_columns(
        pipeline,
        conn["id"],
        session_factory=lambda cfg, **kwargs: fake_db,
    )
    assert res2["ok"] is True
    assert res2["updated_sheets"] == []
    assert res2["added_cells"] == 0
    assert set(res2["skipped_sheets"]) == {"HJBV-明细", "SMBS-明细"}


def test_online_matching_sync_keeps_distinct_dates_as_separate_assays_and_is_idempotent(
    tmp_path: Path,
) -> None:
    """同一对(噬菌体, 宿主菌)不同测定日期与同日复测均分开存为独立测定记录，二次同步严格零更新。"""
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    db_mgr = StrainDBManager(db_path)
    db_mgr.save_records_batch(
        [
            {"id": "rec_p4", "name": "Phage 4", "sampleCode": "SMPS0004", "sampleType": "Phage"},
            {"id": "rec_p2", "name": "Phage 2", "sampleCode": "SMPS0002", "sampleType": "Phage"},
            {
                "id": "rec_h8",
                "name": "Host 8",
                "sampleCode": "SMBS0008",
                "sampleType": "Bacteria",
                "species": "Vibrio",
            },
            {
                "id": "rec_h9",
                "name": "Host 9",
                "sampleCode": "SMBS0009",
                "sampleType": "Bacteria",
                "species": "Vibrio",
            },
        ]
    )

    csv_path = tmp_path / "matching_multi_date.csv"
    csv_path.write_text(
        "\n".join(
            [
                "噬菌体编号,宿主菌编号,宿主物种,点斑分级,裂解评分,复孔序,测定日期,备注",
                "SMPS0004,SMBS0008,Vibrio,++,3,1,2026-12-07,首轮测定",
                "SMPS0004,SMBS0008,Vibrio,-,0,1,2026-12-10,次轮复测阴性",
                "SMPS0004,SMBS0008,Vibrio,+,1,1,2026-12-10,次轮同日二次复测",
                "SMPS0002,SMBS0009,Vibrio,+++,4,1,2026-12-07,单日对照",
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
    conn_cfg = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "多日期配型表",
            "target_type": "matching_assays",
            "config": {"path": str(csv_path)},
        }
    )

    # 1. 首次同步：4 行全部独立建档，互不覆盖
    run1 = pipeline.commit_sync(conn_cfg["id"], conflict_strategy="overwrite_remote")
    assert run1["inserted_count"] == 4
    assert run1["updated_count"] == 0

    store = MatchingStore(db_path=db_path)
    assays1 = store.list_assays()
    assert len(assays1) == 4
    pair4_8 = [a for a in assays1 if a["phage_sample_id"] == "rec_p4" and a["host_strain_id"] == "rec_h8"]
    assert len(pair4_8) == 3
    assert sorted((a["assay_date"], a["lysis_score"], a["notes"]) for a in pair4_8) == [
        ("2026-12-07", 3, "首轮测定"),
        ("2026-12-10", 0, "次轮复测阴性"),
        ("2026-12-10", 1, "次轮同日二次复测"),
    ]
    single_row = [a for a in assays1 if a["phage_sample_id"] == "rec_p2"][0]
    # 单日期记录保持原有兼容键，不触发老数据迁移
    assert single_row["external_row_key"] == f"{conn_cfg['id']}::SMPS0002::SMBS0009"

    # 2. 二次同步：严格幂等，0 新增 0 更新 4 跳过
    run2 = pipeline.commit_sync(
        conn_cfg["id"],
        conflict_strategy="overwrite_remote",
        skip_unchanged_rows=True,
    )
    assert run2["inserted_count"] == 0
    assert run2["updated_count"] == 0
    assert run2["skipped_count"] == 4

    # 3. 为单日期对照追加新日期记录：旧记录 0 更新，新日期独立新增 1 条
    csv_path.write_text(
        "\n".join(
            [
                "噬菌体编号,宿主菌编号,宿主物种,点斑分级,裂解评分,复孔序,测定日期,备注",
                "SMPS0004,SMBS0008,Vibrio,++,3,1,2026-12-07,首轮测定",
                "SMPS0004,SMBS0008,Vibrio,-,0,1,2026-12-10,次轮复测阴性",
                "SMPS0004,SMBS0008,Vibrio,+,1,1,2026-12-10,次轮同日二次复测",
                "SMPS0002,SMBS0009,Vibrio,+++,4,1,2026-12-07,单日对照",
                "SMPS0002,SMBS0009,Vibrio,++,3,1,2026-12-12,二次复测",
            ]
        ),
        encoding="utf-8",
    )
    run3 = pipeline.commit_sync(
        conn_cfg["id"],
        conflict_strategy="overwrite_remote",
        skip_unchanged_rows=True,
    )
    assert run3["inserted_count"] == 1
    assert run3["updated_count"] == 0
    assert run3["skipped_count"] == 4
    assert len(store.list_assays()) == 5

    # 4. 第四次同步：5 条全部跳过
    run4 = pipeline.commit_sync(
        conn_cfg["id"],
        conflict_strategy="overwrite_remote",
        skip_unchanged_rows=True,
    )
    assert run4["inserted_count"] == 0
    assert run4["updated_count"] == 0
    assert run4["skipped_count"] == 5

    # 5. 若历史库中某条第二日期记录曾遗留旧无日期键，再同步时应自动将 external_row_key 升级为 ::date=
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE phage_host_assays SET external_row_key = ? WHERE phage_sample_id = 'rec_p2' AND assay_date = '2026-12-12'",
            (f"{conn_cfg['id']}::SMPS0002::SMBS0009",),
        )
        conn.commit()
    run5 = pipeline.commit_sync(
        conn_cfg["id"],
        conflict_strategy="overwrite_remote",
        skip_unchanged_rows=True,
    )
    assert run5["inserted_count"] == 0
    assert run5["updated_count"] == 1
    assert run5["skipped_count"] == 4
    upgraded = [a for a in store.list_assays() if a["phage_sample_id"] == "rec_p2" and a["assay_date"] == "2026-12-12"][0]
    assert upgraded["external_row_key"] == f"{conn_cfg['id']}::SMPS0002::SMBS0009::date=2026-12-12"


def test_sync_sheet_grid_diff_raises_remote_write_error_mapped_to_http_502() -> None:
    """远端工作表批量写入彻底失败时须抛出带工作表上下文的 RemoteSheetWriteError，并在路由层映射为 HTTP 502。"""
    from fastapi import HTTPException
    from src.backend.routes.biobank_connectors import _raise_mapped_http
    from src.backend.services.biobank.matching_sheet_sync import _sync_sheet_grid_diff
    from src.backend.services.biobank.tencent_docs_sheet_db import (
        RemoteSheetWriteError,
        SheetMutationResult,
    )

    class _FailingWriteDB(_FakeMatchingSheetDB):
        def batch_set_cells(self, sheet_name: str, updates: List[Any]) -> Any:
            del updates
            return SheetMutationResult(
                ok=False,
                operation="batch_set_cells",
                sheet_name=sheet_name,
                error="Page.evaluate: 4571026763",
            )

    fake_db = _FailingWriteDB(
        {
            "s1": {
                "sheet_id": "s1",
                "title": "SMBS-矩阵",
                "index": 0,
                "row_count": 50,
                "col_count": 20,
                "cells": {},
            }
        }
    )
    with pytest.raises(RemoteSheetWriteError) as exc_info:
        _sync_sheet_grid_diff(
            fake_db,
            "SMBS-矩阵",
            ["噬菌体 \\ 宿主菌", "SMBS0001"],
            [["SMPS0001", "CL"]],
            freeze_rows=1,
            freeze_cols=1,
        )
    assert "SMBS-矩阵" in str(exc_info.value)
    assert "4571026763" in str(exc_info.value)

    with pytest.raises(HTTPException) as http_exc:
        _raise_mapped_http(exc_info.value)
    assert http_exc.value.status_code == 502
    assert "SMBS-矩阵" in str(http_exc.value.detail)





