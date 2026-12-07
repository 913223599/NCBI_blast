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

    db_path = tmp_path / "strain.db"
    panel_id = _seed_matching_db(db_path)

    tables = build_matching_export_tables(db_path, panel_id=panel_id, include_existing_data=True)
    assert tables["detail_headers"] == list(MATCHING_DETAIL_HEADERS)
    assert len(tables["detail_rows"]) == 2
    assert tables["matrix_headers"][0] == "噬菌体 \\ 宿主菌"
    assert len(tables["matrix_rows"]) == 2

    xlsx_bytes = build_matching_workbook_xlsx_bytes(db_path, panel_id=panel_id, include_existing_data=True)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=True)
    assert wb.sheetnames == [MATCHING_DETAIL_SHEET_NAME, MATCHING_MATRIX_SHEET_NAME]
    detail_ws = wb[MATCHING_DETAIL_SHEET_NAME]
    assert [cell.value for cell in detail_ws[1]] == list(MATCHING_DETAIL_HEADERS)
    assert detail_ws.cell(row=2, column=1).value == "SMPS0001"
    assert detail_ws.cell(row=2, column=7).value == "CL"

    empty_bytes = build_matching_workbook_xlsx_bytes(db_path, include_existing_data=False)
    wb_empty = openpyxl.load_workbook(io.BytesIO(empty_bytes), data_only=True)
    empty_ws = wb_empty[MATCHING_DETAIL_SHEET_NAME]
    assert str(empty_ws.cell(row=2, column=1).value).startswith("示例：")


def test_push_matching_to_remote_initializes_sheets_clears_tail_and_syncs_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_DETAIL_SHEET_NAME,
        MATCHING_MATRIX_SHEET_NAME,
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
        session_factory=fake_session_factory,
    )
    assert res["ok"] is True
    assert res["verified"] is True
    assert res["pushed_assay_count"] == 2
    assert res["detail_sheet_name"] == MATCHING_DETAIL_SHEET_NAME
    assert res["matrix_sheet_name"] == MATCHING_MATRIX_SHEET_NAME
    titles = [s["title"] for s in fake_db.list_sheets_live()]
    assert titles == [MATCHING_DETAIL_SHEET_NAME, MATCHING_MATRIX_SHEET_NAME]
    assert fake_db.wait_saved_calls == 1

    updated_conn = pipeline.get_connector(conn["id"])
    assert updated_conn["auto_sync_sheet_id"] == MATCHING_DETAIL_SHEET_NAME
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
    detail_sh = next(s for s in fake_db.sheets.values() if s["title"] == MATCHING_DETAIL_SHEET_NAME)
    detail_sh["cells"][(5, 0)] = "STALE_ROW"
    res2 = push_matching_to_remote(pipeline, conn["id"], session_factory=fake_session_factory)
    assert res2["ok"] is True
    assert any(c[0] == MATCHING_DETAIL_SHEET_NAME and c[1] == 3 and c[2] == 5 for c in fake_db.clear_calls)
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
        ["示例：SMPS0001", "示例噬菌体", "SMBS0001", "示例菌株", "沙门氏菌", "spot", "++", "3", "", "", "", "", "1", "", "", "", ""],
        ["SMPS0001", "Phage Alpha", "SMBS0001", "Vibrio A", "沙门氏菌", "spot", "+++", "", "0.9", "", "", "", "1", "2026-12-07", "Op", "更新评分", ""],
        ["SMPS0002", "Phage Beta", "SMBS0002", "Vibrio B", "副溶血弧菌", "spot", "-", "0", "", "", "", "", "1", "2026-12-07", "Op", "", ""],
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
        MATCHING_DETAIL_SHEET_NAME,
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

    # 4. 模拟同事直接改动远端在线表第 1 行点滴等级，且本地也改了一处 -> 必须触发冲突拦截
    detail_sh = next(s for s in fake_db.sheets.values() if s["title"] == MATCHING_DETAIL_SHEET_NAME)
    detail_sh["cells"][(1, 6)] = "++"
    detail_sh["cells"][(1, 7)] = "3"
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
    assert detail_sh["cells"][(1, 6)] == "++"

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
    assert detail_sh["cells"][(1, 6)] == "CL"

    # 6. 首次接入（last_fingerprint 为空）但远端已有与本地不同的数据时，同样保护拦截
    conn_new = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-已有表防误覆盖",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0002", "profile_name": "default"},
        }
    )
    detail_sh["cells"][(1, 6)] = "+"
    detail_sh["cells"][(1, 7)] = "2"
    guard_res = push_matching_to_remote(
        pipeline,
        conn_new["id"],
        panel_id=panel_id,
        session_factory=fake_session_factory,
    )
    assert guard_res["ok"] is False
    assert guard_res["conflict"] is True
    assert guard_res["error_code"] == "remote_conflict"
