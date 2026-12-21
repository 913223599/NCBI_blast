from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

pytestmark = pytest.mark.offline

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class _FakeRemoteMatrixSession:
    """模拟可追踪读取次数、写格次数与删表的远端表格会话。"""

    def __init__(self, initial_sheets: Optional[List[Dict[str, Any]]] = None) -> None:
        self.sheets: Dict[str, Dict[str, Any]] = {}
        self.read_calls: List[str] = []
        self.write_calls: List[Tuple[str, int]] = []
        self.clear_calls: List[Tuple[str, int, int, int, int]] = []
        self.deleted_titles: List[str] = []
        self.pre_mutation_marked: bool = False
        self.ghost_deleted_titles: set[str] = set()
        for idx, sh in enumerate(initial_sheets or []):
            title = str(sh["title"])
            grid = [list(r) for r in (sh.get("grid") or [])]
            self.sheets[title] = {
                "sheet_id": f"s_{idx + 1}",
                "title": title,
                "row_count": max(100, len(grid) + 20),
                "col_count": max(30, max((len(r) for r in grid), default=0) + 5),
                "grid": grid,
            }
        if not self.sheets:
            self.sheets["Sheet1"] = {
                "sheet_id": "s_default",
                "title": "Sheet1",
                "row_count": 100,
                "col_count": 30,
                "grid": [],
            }

    def list_sheets_live(self) -> List[Dict[str, Any]]:
        return [
            {
                "sheet_id": sh["sheet_id"],
                "title": sh["title"],
                "row_count": sh["row_count"],
                "col_count": sh["col_count"],
            }
            for sh in self.sheets.values()
        ]

    def read_sheet_live(
        self,
        sheet_name: str,
        max_rows: Any = 200,
        max_cols: int = 30,
        wait_stable: bool = False,
    ) -> Dict[str, Any]:
        del max_rows, max_cols, wait_stable
        self.read_calls.append(sheet_name)
        sh = self.sheets[sheet_name]
        grid = sh["grid"]
        non_empty_rows = sum(1 for r in grid if any(str(c or "").strip() != "" for c in r))
        non_empty_cols = 0
        for r in grid:
            for idx, val in enumerate(r):
                if str(val or "").strip() != "" and (idx + 1) > non_empty_cols:
                    non_empty_cols = idx + 1
        trimmed_grid = [
            list(r[:non_empty_cols]) + [""] * max(0, non_empty_cols - len(r))
            for r in grid
        ] if non_empty_rows > 0 else []
        headers = [str(c or "") for c in trimmed_grid[0]] if trimmed_grid else []
        return {
            "sheet_id": sh["sheet_id"],
            "title": sheet_name,
            "headers": headers,
            "non_empty_rows": non_empty_rows,
            "non_empty_cols": non_empty_cols,
            "formatted_grid": [list(r) for r in trimmed_grid],
            "raw_grid": [list(r) for r in trimmed_grid],
        }

    def rename_sheet(self, old_name: str, new_name: str) -> Any:
        sh = self.sheets.pop(old_name)
        sh["title"] = new_name
        self.sheets[new_name] = sh
        return type("Res", (), {"ok": True, "error": None})()

    def create_sheet(self, sheet_name: str, row_count: int = 100, col_count: int = 20) -> Any:
        self.sheets[sheet_name] = {
            "sheet_id": f"s_{len(self.sheets) + 1}",
            "title": sheet_name,
            "row_count": row_count,
            "col_count": col_count,
            "grid": [],
        }
        return type("Res", (), {"ok": True, "error": None})()

    def delete_sheet(self, sheet_name: str) -> Any:
        if sheet_name not in self.ghost_deleted_titles:
            self.sheets.pop(sheet_name, None)
        self.deleted_titles.append(sheet_name)
        return type("Res", (), {"ok": True, "error": None})()

    def clear_range(self, sheet_name: str, r1: int, r2: int, c1: int, c2: int) -> Any:
        self.clear_calls.append((sheet_name, r1, r2, c1, c2))
        grid = self.sheets[sheet_name]["grid"]
        for r in range(r1, min(r2 + 1, len(grid))):
            for c in range(c1, min(c2 + 1, len(grid[r]))):
                grid[r][c] = ""
        return type("Res", (), {"ok": True, "error": None})()

    def mark_pre_mutation_state(self) -> None:
        self.pre_mutation_marked = True

    def batch_set_cells(self, sheet_name: str, updates: List[Any], allow_overwrite: bool = True) -> Any:
        del allow_overwrite
        self.write_calls.append((sheet_name, len(updates)))
        grid = self.sheets[sheet_name]["grid"]
        for u in updates:
            while len(grid) <= u.row:
                grid.append([])
            while len(grid[u.row]) <= u.col:
                grid[u.row].append("")
            grid[u.row][u.col] = u.value
        return type("Res", (), {"ok": True, "error": None})()

    def wait_until_saved(self, timeout_sec: float = 15.0) -> Dict[str, Any]:
        del timeout_sec
        return {"saved": True}


def test_option1_compact_matrix_primary_and_summary_filters_plain_negatives(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_DETAIL_HEADERS,
        MATCHING_SUMMARY_HEADERS,
        build_matching_export_tables,
        build_matching_workbook_xlsx_bytes,
    )
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path = tmp_path / "strain.db"
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [
            # 纯阴性且无任何扩展指标/备注 -> 默认从汇总表过滤，但保留在矩阵 "-" 与完整归档中
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
                "assay_date": "2026-10-10",
            },
            # 带 EOP 或备注的阴性 -> 必须在汇总表中保留，确保科研指标不丢失
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h2",
                "host_name": "SMBS0002",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
                "eop": 0.0,
                "notes": "高MOI仍不裂解，留存对照",
                "assay_date": "2026-10-10",
            },
            # 阳性且带晕环与浑浊
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h3",
                "host_name": "SMBS0003",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "++",
                "lysis_score": 3,
                "halo_diameter_mm": 4.2,
                "condition_json": json.dumps({"has_halo": True, "is_turbid": True}),
                "assay_date": "2026-10-10",
            },
            # 历史先阳后阴存在冲突 -> 共识为 "-"，但因 has_conflict=True 应在汇总表可见提示
            {
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "+++",
                "lysis_score": 4,
                "assay_date": "2026-10-01",
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "-",
                "lysis_score": 0,
                "assay_date": "2026-10-12",
            },
        ]
    )

    compact_tables = build_matching_export_tables(db_path, export_mode="compact_matrix")
    assert compact_tables["export_mode"] == "compact_matrix"
    assert compact_tables["summary_headers"] == list(MATCHING_SUMMARY_HEADERS)
    assert len(MATCHING_SUMMARY_HEADERS) == 10
    assert "噬菌体原编号" not in MATCHING_SUMMARY_HEADERS
    assert "宿主菌原编号" not in MATCHING_SUMMARY_HEADERS
    assert "宿主物种" not in MATCHING_SUMMARY_HEADERS

    grp = compact_tables["groups"][0]
    assert grp["matrix_sheet_name"] == "SMBS-矩阵"
    assert grp["summary_sheet_name"] == "SMBS-汇总"
    # SMPS0001-SMBS0001 纯阴性无指标不进汇总；保留 SMBS0002(有指标备注)、SMBS0003(阳性)、SMPS0002-SMBS0001(复测冲突)
    assert len(grp["summary_rows"]) == 3
    pairs_in_summary = {(r[0], r[1]) for r in grp["summary_rows"]}
    assert ("SMPS0001", "SMBS0001") not in pairs_in_summary
    assert ("SMPS0001", "SMBS0002") in pairs_in_summary
    assert ("SMPS0001", "SMBS0003") in pairs_in_summary
    assert ("SMPS0002", "SMBS0001") in pairs_in_summary

    # 验证 xlsx 默认（compact_matrix）工作表顺序：矩阵在首位，汇总在次位
    try:
        import openpyxl  # type: ignore[import-untyped]
    except ImportError:
        return
    xlsx_compact = build_matching_workbook_xlsx_bytes(db_path)
    wb_compact = openpyxl.load_workbook(io.BytesIO(xlsx_compact))
    assert wb_compact.sheetnames == ["SMBS-矩阵", "SMBS-汇总"]

    # 验证 archive_full 完整历史归档模式：保留 19 列全量历史 5 行
    xlsx_archive = build_matching_workbook_xlsx_bytes(db_path, export_mode="archive_full")
    wb_archive = openpyxl.load_workbook(io.BytesIO(xlsx_archive))
    assert wb_archive.sheetnames == ["SMBS-明细", "SMBS-矩阵"]
    detail_ws = wb_archive["SMBS-明细"]
    assert [c.value for c in detail_ws[1]] == list(MATCHING_DETAIL_HEADERS)
    assert detail_ws.max_row == 6  # 1 表头 + 5 全量明细行


def test_option1_matrix_first_remote_push_cache_and_panel_scope_isolation(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_sheet_sync import push_matching_to_remote
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_MATCHING_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    store = MatchingStore(db_path=db_path)
    pnl_sm = store.upsert_panel({"id": "pnl_sm", "name": "沙门测试面板"})
    store.upsert_assays_batch(
        [
            {
                "panel_id": pnl_sm["id"],
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
                "assay_date": "2026-10-15",
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "HJPV0001",
                "host_strain_id": "h2",
                "host_name": "HJBV0001",
                "host_species": "溶藻弧菌",
                "spot_grade": "+++",
                "lysis_score": 4,
                "assay_date": "2026-10-15",
            },
        ]
    )

    conn_rec = pipeline.create_connector(
        {
            "id": "conn_opt1",
            "plugin_id": "tencent_docs_browser",
            "name": "配型表",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DEMOOPT1"},
        }
    )

    # 场景 1：全库首次推送 -> 先建 HJBV-矩阵、HJBV-汇总、SMBS-矩阵、SMBS-汇总，第一张表占 Sheet1
    fake_db = _FakeRemoteMatrixSession(
        initial_sheets=[
            {"title": "Sheet1", "grid": []},
            {"title": "HJBV-明细", "grid": [["噬菌体编号", "宿主菌编号"], ["HJPV0001", "HJBV0001"]]},
        ]
    )
    res_full = push_matching_to_remote(
        pipeline,
        conn_rec["id"],
        force_overwrite=True,
        session_factory=lambda *a, **kw: fake_db,
    )
    assert res_full["ok"] is True
    assert res_full["export_mode"] == "compact_matrix"
    assert list(fake_db.sheets.keys())[0].endswith("-矩阵")
    assert "HJBV-明细" in res_full["removed_legacy_sheets"]
    assert "HJBV-明细" not in fake_db.sheets
    assert set(fake_db.sheets.keys()) == {"HJBV-矩阵", "HJBV-汇总", "SMBS-矩阵", "SMBS-汇总"}

    # 验证连接器已记录全库基线指纹与自动同步配置
    after_full = pipeline.get_connector(conn_rec["id"])
    full_fp = after_full["last_fingerprint"]
    assert after_full["auto_sync_sheet_id"] == ALL_MATCHING_SHEETS_ID
    assert full_fp

    # 验证再次推送（无变更）对矩阵表直接复用 prefetched，不再对同一矩阵表额外调用 read_sheet_live
    fake_db.read_calls.clear()
    res_second = push_matching_to_remote(
        pipeline,
        conn_rec["id"],
        force_overwrite=False,
        session_factory=lambda *a, **kw: fake_db,
    )
    assert res_second["ok"] is True
    assert fake_db.read_calls.count("SMBS-矩阵") <= 1
    assert fake_db.read_calls.count("HJBV-矩阵") <= 1

    # 场景 2：仅按 panel_id=pnl_sm 推送沙门面板时：
    # 1) 不删除 HJBV-矩阵 / HJBV-汇总；2) 不覆写连接器全局 last_fingerprint 与 auto_sync_sheet_id
    fake_db.deleted_titles.clear()
    res_scoped = push_matching_to_remote(
        pipeline,
        conn_rec["id"],
        panel_id=pnl_sm["id"],
        force_overwrite=True,
        session_factory=lambda *a, **kw: fake_db,
    )
    assert res_scoped["ok"] is True
    assert "HJBV-矩阵" in fake_db.sheets
    assert "HJBV-汇总" in fake_db.sheets
    assert fake_db.deleted_titles == []
    after_scoped = pipeline.get_connector(conn_rec["id"])
    assert after_scoped["last_fingerprint"] == full_fp
    assert after_scoped["auto_sync_sheet_id"] == ALL_MATCHING_SHEETS_ID


def test_option1_bidirectional_matrix_pull_updates_plate_preserving_provenance(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from src.backend.services.biobank.matching_plates import generate_plates, submit_readings
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.strain_sheet_normalizer import ALL_MATCHING_SHEETS_ID
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    strain_mgr = StrainDBManager(db_path=db_path)
    strain_mgr.save_records_batch(
        [
            {"id": "p_sm1", "name": "PhageS1", "sample_code": "SMPS0001", "sample_type": "Phage"},
            {"id": "h_sm1", "name": "HostS1", "sample_code": "SMBS0001", "sample_type": "Bacteria", "species": "肠道沙门氏菌"},
            {"id": "h_sm2", "name": "HostS2", "sample_code": "SMBS0002", "sample_type": "Bacteria", "species": "肠道沙门氏菌"},
        ]
    )
    store = MatchingStore(db_path=db_path)
    panel = store.upsert_panel({"name": "沙门实验板"})
    gen = generate_plates(
        store,
        panel["id"],
        {
            "hosts": [{"id": "h_sm1", "name": "SMBS0001", "species": "肠道沙门氏菌"}],
            "phages": [{"id": "p_sm1", "name": "SMPS0001"}],
            "layout": {
                "shape": "square",
                "points": [{"label": "A1", "index": 0, "row": 0, "col": 0, "x": 0.5, "y": 0.5}],
            },
        },
    )
    plate_id = gen["plates"][0]["id"]
    submit_readings(
        store,
        plate_id,
        [{"well_label": "A1", "spot_grade": "++", "notes": "实验板原始注释"}],
    )

    # 构造一个符合方案 1 的本地 xlsx 工作簿：含 SMBS-矩阵 与 SMBS-汇总
    # 远端矩阵把 SMPS0001 x SMBS0001 从 "++" 改为 "+++(H,T)"，新增 SMBS0002 = "CL"，SMBS0003 空白（应跳过）
    xlsx_path = tmp_path / "matrix_sync.xlsx"
    wb = openpyxl.Workbook()
    ws_m = wb.active
    assert ws_m is not None
    ws_m.title = "SMBS-矩阵"
    ws_m.append(["噬菌体 \\ 宿主菌", "SMBS0001", "SMBS0002", "SMBS0003"])
    ws_m.append(["SMPS0001", "+++(H,T)", "CL", ""])
    ws_s = wb.create_sheet(title="SMBS-汇总")
    ws_s.append(["噬菌体编号", "宿主菌编号", "点滴等级"])
    ws_s.append(["SMPS0001", "SMBS0001", "+++"])
    wb.save(xlsx_path)

    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    conn_rec = pipeline.create_connector(
        {
            "id": "conn_local_matrix",
            "plugin_id": "local_file_sync",
            "name": "本地配型工作簿",
            "target_type": "matching_assays",
            "config": {"path": str(xlsx_path)},
        }
    )

    # list_connector_sheets 能将仅有矩阵+汇总的工作簿识别为配型工作簿并提供合并入口
    metas = pipeline.list_connector_sheets(conn_rec["id"])
    assert any(m["sheet_id"] == ALL_MATCHING_SHEETS_ID for m in metas)

    # 预览 + 提交双向拉取
    preview = pipeline.preview_sync(conn_rec["id"], sheet_id=ALL_MATCHING_SHEETS_ID)
    assert preview["counts"]["new"] == 1  # SMBS0002
    assert preview["counts"]["field_changed"] == 1  # SMBS0001 变更

    commit1 = pipeline.commit_sync(
        conn_rec["id"],
        sheet_id=ALL_MATCHING_SHEETS_ID,
        skip_unchanged_rows=True,
    )
    assert commit1["inserted_count"] == 1
    assert commit1["updated_count"] == 1

    assays = store.list_assays()
    assert len(assays) == 2  # SMBS0003 空白跳过，未生成空记录
    by_host = {a["host_name"]: a for a in assays}
    assert by_host["SMBS0001"]["plate_id"] == plate_id
    assert by_host["SMBS0001"]["well_label"] == "A1"
    assert by_host["SMBS0001"]["spot_grade"] == "+++"
    assert by_host["SMBS0001"]["lysis_score"] == 4
    assert by_host["SMBS0001"]["notes"] == "实验板原始注释"
    assert by_host["SMBS0001"]["condition"]["has_halo"] is True
    assert by_host["SMBS0001"]["condition"]["is_turbid"] is True
    assert by_host["SMBS0002"]["spot_grade"] == "CL"
    assert by_host["SMBS0002"]["lysis_score"] == 5

    # 幂等复拉：无任何本地变动且未再次产生更新或重复行
    commit2 = pipeline.commit_sync(
        conn_rec["id"],
        sheet_id=ALL_MATCHING_SHEETS_ID,
        skip_unchanged_rows=True,
    )
    assert commit2["inserted_count"] == 0
    assert commit2["updated_count"] == 0
    assert len(store.list_assays()) == 2


def test_local_file_columns_upgrade_reads_path_key_and_list_assays_no_truncation(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_DETAIL_HEADERS,
        ensure_remote_matching_columns,
    )
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    xlsx_path = tmp_path / "legacy_detail.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "SMBS-明细"
    ws.append(list(MATCHING_DETAIL_HEADERS[:17]))
    ws.append(["SMPS0001", "", "SMBS0001", "", "沙门氏菌", "spot", "++", "3"])
    wb.save(xlsx_path)

    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    pipeline.create_connector(
        {
            "id": "conn_local_cols",
            "plugin_id": "local_file_sync",
            "name": "本地旧表",
            "target_type": "matching_assays",
            "config": {"path": str(xlsx_path)},
        }
    )

    res = ensure_remote_matching_columns(pipeline, "conn_local_cols")
    assert res["ok"] is True
    assert res["total_added_columns"] == 2
    reloaded = openpyxl.load_workbook(xlsx_path)
    assert [c.value for c in reloaded["SMBS-明细"][1]][-2:] == ["表型标记", "读板时点"]


def test_list_assays_no_5000_row_truncation(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_store import MatchingStore

    # 验证 list_assays() 默认不再静默截断 > 5000 条（测试插入 5005 条不同组合）
    store = MatchingStore(db_path=tmp_path / "strain.db")
    batch = [
        {
            "phage_sample_id": "p_bulk",
            "phage_name": "SMPS9001",
            "host_name": f"SMBS{idx:04d}",
            "spot_grade": "-",
            "lysis_score": 0,
        }
        for idx in range(5005)
    ]
    store.upsert_assays_batch(batch)
    all_rows = store.list_assays()
    assert len(all_rows) == 5005


def test_option1_wide_matrix_tail_cleanup_date_equivalence_and_save_verification(tmp_path: Path) -> None:
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_SUMMARY_HEADERS,
        push_matching_to_remote,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
                "assay_date": "2026-10-15",
            }
        ]
    )
    conn = pipeline.create_connector(
        {
            "id": "conn_verify_remote",
            "plugin_id": "tencent_docs_browser",
            "name": "验证远端宽表与保存态",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/test_verify"},
        }
    )

    # 场景 1：远端矩阵右侧带僵尸残余尾列，且汇总日期被腾讯文档渲染为 2026/10/15；要求清理尾列、不重复重写日期、标记 pre_mutation
    fake_db = _FakeRemoteMatrixSession(
        [
            {
                "title": "SMBS-矩阵",
                "grid": [
                    ["噬菌体 \\ 宿主菌", "SMBS0001", "SMBS0098", "SMBS0099"],
                    ["SMPS0001", "CL", "++", "+"],
                ],
            },
            {
                "title": "SMBS-汇总",
                "grid": [
                    list(MATCHING_SUMMARY_HEADERS),
                    ["SMPS0001", "SMBS0001", "spot", "CL", "5", "", "1", "", "2026/10/15", ""],
                ],
            },
        ]
    )
    res1 = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: fake_db,
    )
    assert res1["ok"] is True
    assert res1["verified"] is True
    assert fake_db.pre_mutation_marked is True
    # SMBS-汇总 日期 '2026/10/15' 与 '2026-10-15' 等价，不应触发任何写入
    summary_writes = [cnt for name, cnt in fake_db.write_calls if name == "SMBS-汇总"]
    assert sum(summary_writes) == 0
    # SMBS-矩阵 右侧两列僵尸列必须被 clear_range 清空
    assert any(c[0] == "SMBS-矩阵" and c[3] == 2 and c[4] == 3 for c in fake_db.clear_calls)

    # 场景 2：模拟删除旧明细页签虽口头返回 ok，但服务端未实际落盘仍残留 -> verified 必须为 False 不可假阳
    fake_db_ghost = _FakeRemoteMatrixSession(
        [
            {"title": "SMBS-明细", "grid": [["噬菌体编号", "宿主菌编号"], ["SMPS0001", "SMBS0001"]]},
            {"title": "SMBS-矩阵", "grid": [["噬菌体 \\ 宿主菌", "SMBS0001"], ["SMPS0001", "CL"]]},
        ]
    )
    fake_db_ghost.ghost_deleted_titles.add("SMBS-明细")
    res2 = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: fake_db_ghost,
    )
    assert res2["verified"] is False


def test_tencent_sheet_db_wide_columns_lazy_load_trigger() -> None:
    from src.backend.services.biobank.tencent_docs_sheet_db import TencentDocsSheetDBSession

    class _FakeLocator:
        def __init__(self, page: Any) -> None:
            self._page = page
            self.first = self

        def click(self, timeout: int = 3000) -> None:
            del timeout

        def fill(self, ref: str) -> None:
            self._page.jumps.append(ref)
            if ref.endswith("1"):
                self._page.wide_loaded = True

        def press(self, key: str) -> None:
            del key

    class _FakeWidePage:
        def __init__(self) -> None:
            self.jumps: List[str] = []
            self.wide_loaded = False

        def locator(self, selector: str) -> _FakeLocator:
            assert selector == "input.bar-label"
            return _FakeLocator(self)

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "needs_wide_load" in js or "probeCols" in js:
                cols = list((arg or {}).get("probeCols") or [32])
                return [] if self.wide_loaded else [c for c in cols if c >= 32]
            return {"found": True, "sheet_id": "s1", "is_active": True, "initialized": True}

    session = object.__new__(TencentDocsSheetDBSession)
    session._injected_page = None
    fake_page = _FakeWidePage()
    session._page = fake_page
    session._ensure_wide_columns_loaded(fake_page, "HJBV-矩阵", actual_cols=127, max_cols=134)
    assert len(fake_page.jumps) >= 1
    assert fake_page.wide_loaded is True


def test_tencent_sheet_db_tall_rows_lazy_load_trigger() -> None:
    from src.backend.services.biobank.tencent_docs_sheet_db import TencentDocsSheetDBSession

    class _FakeTallLocator:
        def __init__(self, page: Any) -> None:
            self._page = page
            self.first = self

        def click(self, timeout: int = 3000) -> None:
            del timeout

        def fill(self, ref: str) -> None:
            self._page.jumps.append(ref)
            if ref.startswith("A") and ref[1:].isdigit() and int(ref[1:]) > 256:
                self._page.tall_loaded = True

        def press(self, key: str) -> None:
            del key

    class _FakeTallPage:
        def __init__(self) -> None:
            self.jumps: List[str] = []
            self.tall_loaded = False

        def locator(self, selector: str) -> _FakeTallLocator:
            assert selector == "input.bar-label"
            return _FakeTallLocator(self)

        def evaluate(self, js: str, arg: Any = None) -> Any:
            if "needs_tall_load" in js or "probeRows" in js:
                rows = list((arg or {}).get("probeRows") or [256])
                return [] if self.tall_loaded else [r for r in rows if r >= 256]
            return {"found": True, "sheet_id": "s2", "is_active": True, "initialized": True}

    sess = object.__new__(TencentDocsSheetDBSession)
    sess._injected_page = None
    fake_page = _FakeTallPage()
    session_page = fake_page
    sess._page = session_page
    sess._ensure_tall_rows_loaded(session_page, "HJBV-汇总", actual_rows=469, max_rows=500)
    assert len(fake_page.jumps) >= 1
    assert fake_page.tall_loaded is True


def test_push_matching_rejects_unverified_or_unsaved_write_and_clears_panel_id(
    tmp_path: Path,
) -> None:
    """保存失败或回读格内容校验不通过时，禁止返回 ok=True 或写入指纹，并在全局推送后清除旧 panel_id。"""
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_SUMMARY_HEADERS,
        push_matching_to_remote,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
                "assay_date": "2026-10-15",
            }
        ]
    )
    conn = pipeline.create_connector(
        {
            "id": "conn_fail_guard",
            "plugin_id": "tencent_docs_browser",
            "name": "验证未落盘拦截",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleFail01"},
            "mapping_profile": {"panel_id": "legacy_panel_x", "scope_mode": "panel"},
        }
    )

    # 1. 内容静默写入损坏：表格行数与表头一致，但目标格实质变成了错误值/空值 -> _verify_pushed_groups 须逐格检出
    class _SilentDropMatrixDB(_FakeRemoteMatrixSession):
        def batch_set_cells(self, sheet_name: str, updates: List[Any], allow_overwrite: bool = True) -> Any:
            res = super().batch_set_cells(sheet_name, updates, allow_overwrite=allow_overwrite)
            if sheet_name == "SMBS-矩阵":
                grid = self.sheets[sheet_name]["grid"]
                if len(grid) > 1 and len(grid[1]) > 1:
                    # 表行数、列数、表头均保持一致，但真实配型格掉成了 "-"
                    grid[1][1] = "-"
            return res

    bad_content_db = _SilentDropMatrixDB(
        [
            {
                "title": "SMBS-矩阵",
                "grid": [["噬菌体 \\ 宿主菌", "SMBS0001"], ["SMPS0001", "+"]],
            },
            {
                "title": "SMBS-汇总",
                "grid": [
                    list(MATCHING_SUMMARY_HEADERS),
                    ["SMPS0001", "SMBS0001", "spot", "CL", "5", "", "1", "", "2026-10-15", ""],
                ],
            },
        ]
    )
    res_bad_cell = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: bad_content_db,
    )
    assert res_bad_cell["ok"] is False
    assert res_bad_cell["verified"] is False
    assert pipeline.get_connector(conn["id"]).get("last_fingerprint") is None

    # 2. wait_until_saved 明确报断网失败 -> 绝不能返回成功或更新指纹
    class _SaveFailedDB(_FakeRemoteMatrixSession):
        def wait_until_saved(self, timeout_sec: float = 15.0) -> Dict[str, Any]:
            del timeout_sec
            return {"saved": False, "network_error": True, "status_text": "保存失败，网络断开"}

    save_fail_db = _SaveFailedDB(
        [
            {"title": "SMBS-矩阵", "grid": [["噬菌体 \\ 宿主菌", "SMBS0001"], ["SMPS0001", "+"]]},
            {"title": "SMBS-汇总", "grid": [list(MATCHING_SUMMARY_HEADERS)]},
        ]
    )
    res_save_fail = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: save_fail_db,
    )
    assert res_save_fail["ok"] is False
    assert res_save_fail["verified"] is False
    assert pipeline.get_connector(conn["id"]).get("last_fingerprint") is None

    # 3. 修复完成后执行全库推送 -> verified=True 且必须清掉残留 mapping_profile["panel_id"]
    healthy_db = _FakeRemoteMatrixSession([])
    res_ok = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: healthy_db,
    )
    assert res_ok["ok"] is True
    assert res_ok["verified"] is True
    after_conn = pipeline.get_connector(conn["id"])
    assert "panel_id" not in (after_conn.get("mapping_profile") or {})


def test_push_matching_reads_and_clears_stale_tail_cols_beyond_40(tmp_path: Path) -> None:
    """远端矩阵若存在超过 40 列的旧宿主尾列，读取与清理上限须对齐远端 col_count 而不被默认 40 列截断。"""
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_SUMMARY_HEADERS,
        push_matching_to_remote,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "+++",
                "lysis_score": 4,
                "assay_date": "2026-10-15",
            }
        ]
    )
    conn = pipeline.create_connector(
        {
            "id": "conn_wide_tail",
            "plugin_id": "tencent_docs_browser",
            "name": "宽尾列清理",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleWideTail01"},
        }
    )

    class _BoundedReadMatrixDB(_FakeRemoteMatrixSession):
        def read_sheet_live(
            self,
            sheet_name: str,
            max_rows: Any = None,
            max_cols: int = 40,
            wait_stable: bool = False,
        ) -> Dict[str, Any]:
            del wait_stable
            res = super().read_sheet_live(
                sheet_name, max_rows=max_rows, max_cols=max_cols
            )
            # 模拟真实 read_sheet_live 按 max_cols 截断输出
            cap = int(max_cols)
            res["headers"] = list(res["headers"])[:cap]
            res["formatted_grid"] = [list(r)[:cap] for r in res["formatted_grid"]]
            res["raw_grid"] = [list(r)[:cap] for r in res["raw_grid"]]
            res["non_empty_cols"] = min(int(res["non_empty_cols"]), cap)
            res["used_cols"] = res["non_empty_cols"]
            return res

    # 远端矩阵第 45 列（索引 44）还有旧宿主尾列 SMBS0045
    wide_headers = ["噬菌体 \\ 宿主菌", "SMBS0001"] + [f"SMBS9{i:03d}" for i in range(43)]
    wide_row = ["SMPS0001", "'+++"] + ["+"] * 43
    fake_db = _BoundedReadMatrixDB(
        [
            {"title": "SMBS-矩阵", "grid": [wide_headers, wide_row]},
            {
                "title": "SMBS-汇总",
                "grid": [
                    list(MATCHING_SUMMARY_HEADERS),
                    ["SMPS0001", "SMBS0001", "spot", "+++", "4", "", "1", "", "2026-10-15", ""],
                ],
            },
        ]
    )
    fake_db.sheets["SMBS-矩阵"]["col_count"] = 60

    res = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: fake_db,
    )
    assert res["ok"] is True
    assert res["verified"] is True
    # 必须清掉了第 44 列以前的 43 个僵尸尾列，而未被 40 列上限漏掉
    assert any(c[0] == "SMBS-矩阵" and c[3] == 2 and c[4] >= 44 for c in fake_db.clear_calls)
    # 远端 `'+++` 等价于本地 `+++`，不能重复覆盖写格
    matrix_writes = [cnt for name, cnt in fake_db.write_calls if name == "SMBS-矩阵"]
    assert sum(matrix_writes) == 0


def test_matrix_pull_ignores_col_placeholder_parses_fullwidth_grades_and_merges_unlinked_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """矩阵拉取须跳过 Col_xx 空白合成列、兼容全角加减号，并在本地存在未关联宿主行时合并全部共识候选。"""
    from src.backend.services.biobank.connectors.base import SheetMeta, TabularDataset
    from src.backend.services.biobank.connectors.tencent_docs_browser import TencentDocsBrowserConnector
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    StrainDBManager(db_path=db_path).save_records_batch(
        [
            {"id": "rec_p1", "sampleCode": "SMPS0001", "sampleType": "Phage", "name": "SMPS0001"},
            {"id": "rec_h1", "sampleCode": "SMBS0001", "sampleType": "Bacteria", "name": "SMBS0001"},
            {"id": "rec_h2", "sampleCode": "SMBS0002", "sampleType": "Bacteria", "name": "SMBS0002"},
        ]
    )

    store = MatchingStore(db_path=db_path)
    # 先写入一条已绑定 host_strain_id 的旧记录，及一条同配对但缺失 host_strain_id 的较新共识记录
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "rec_p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "rec_h1",
                "host_name": "SMBS0001",
                "spot_grade": "+",
                "lysis_score": 2,
                "assay_date": "2026-10-01",
            },
            {
                "phage_sample_id": "rec_p1",
                "phage_name": "SMPS0001",
                "host_strain_id": None,
                "host_name": "SMBS0001",
                "spot_grade": "++",
                "lysis_score": 3,
                "assay_date": "2026-10-10",
            },
        ]
    )

    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "矩阵容错拉取",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleMatrixPull01"},
        }
    )

    # 矩阵含全角符号 ＋＋ / －，且右侧第 4 列为无表头空列产生的 Col_4 杂值
    headers = ["噬菌体 \\ 宿主菌", "SMBS0001", "SMBS0002", "Col_4"]
    rows = [["SMPS0001", "＋＋", "－", "+"]]
    monkeypatch.setattr(
        TencentDocsBrowserConnector,
        "_export_sheets_with_browser",
        lambda self, cfg, force_refresh=False: [
            (
                SheetMeta(sheet_id="SMBS-矩阵", title="SMBS-矩阵", row_count=2, col_count=4),
                TabularDataset(headers=headers, rows=rows, source_label="SMBS-矩阵"),
            )
        ],
    )

    commit_res = pipeline.commit_sync(conn["id"], sheet_id="__all_matching_sheets__", skip_unchanged_rows=True)
    # SMBS0001 已是 ++ (最新日期 2026-10-10 合并后共识匹配，不应因缺 host_strain_id 误判成旧 + 或重复插入)
    # Col_4 绝不可当成宿主菌入库！仅新增 SMBS0002（全角 － -> "-"）
    assays = store.list_assays()
    hosts = {a["host_name"] for a in assays}
    assert "Col_4" not in hosts
    assert hosts == {"SMBS0001", "SMBS0002"}
    h2_row = next(a for a in assays if a["host_name"] == "SMBS0002")
    assert h2_row["spot_grade"] == "-"
    assert h2_row["lysis_score"] == 0
    assert commit_res["inserted_count"] == 1


def test_push_matching_catches_in_memory_only_drop_after_reload_verification(tmp_path: Path) -> None:
    """即使同一页面内假装写完且内存回读匹配，但服务端刷新重载后发现实存缺失，必须拦截并报 verified=False 且不写指纹。"""
    from src.backend.services.biobank.matching_sheet_sync import (
        MATCHING_SUMMARY_HEADERS,
        push_matching_to_remote,
    )
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    store = MatchingStore(db_path=db_path)
    store.upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
                "assay_date": "2026-10-15",
            },
            {
                "phage_sample_id": "p2",
                "phage_name": "SMPS0002",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "+++",
                "lysis_score": 4,
                "assay_date": "2026-10-16",
            },
        ]
    )
    conn = pipeline.create_connector(
        {
            "id": "conn_reload_catch",
            "plugin_id": "tencent_docs_browser",
            "name": "模拟服务端OT丢包捕获",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleReloadCatch01"},
        }
    )

    class _ServerDroppingSession(_FakeRemoteMatrixSession):
        def __init__(self, initial_sheets: List[Dict[str, Any]]) -> None:
            super().__init__(initial_sheets)
            self.reloaded = False

        def reload_for_server_verification(self) -> bool:
            self.reloaded = True
            # 模拟页面本地内存明明写上了 2 行汇总，但刷新重载服务端后发现第 2 行汇总没落盘（被早关砍掉）
            summary_grid = self.sheets["SMBS-汇总"]["grid"]
            if len(summary_grid) > 2:
                self.sheets["SMBS-汇总"]["grid"] = summary_grid[:2]
            return True

    fake_db = _ServerDroppingSession(
        [
            {"title": "SMBS-矩阵", "grid": [["噬菌体 \\ 宿主菌", "SMBS0001"], ["SMPS0001", "CL"]]},
            {"title": "SMBS-汇总", "grid": [list(MATCHING_SUMMARY_HEADERS)]},
        ]
    )
    res = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: fake_db,
    )
    assert fake_db.reloaded is True
    assert res["ok"] is False
    assert res["verified"] is False
    assert res["error_code"] == "verify_failed"
    assert pipeline.get_connector(conn["id"]).get("last_fingerprint") is None


def test_push_matching_aborts_if_reload_for_verification_detects_unsaved_guard(tmp_path: Path) -> None:
    """重载检测触发未保存守卫（reload_for_server_verification 返回 False）时，绝不覆盖指纹。"""
    from src.backend.services.biobank.matching_sheet_sync import push_matching_to_remote
    from src.backend.services.biobank.matching_store import MatchingStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline

    db_path = tmp_path / "strain.db"
    pipeline = BiobankSyncPipeline(db_path=db_path, snapshots_dir=tmp_path / "snaps")
    MatchingStore(db_path=db_path).upsert_assays_batch(
        [
            {
                "phage_sample_id": "p1",
                "phage_name": "SMPS0001",
                "host_strain_id": "h1",
                "host_name": "SMBS0001",
                "host_species": "肠道沙门氏菌",
                "spot_grade": "CL",
                "lysis_score": 5,
                "assay_date": "2026-10-15",
            }
        ]
    )
    conn = pipeline.create_connector(
        {
            "id": "conn_unsaved_guard",
            "plugin_id": "tencent_docs_browser",
            "name": "模拟离开提示未保存",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleUnsavedGuard01"},
        }
    )

    class _UnsavedReloadSession(_FakeRemoteMatrixSession):
        def reload_for_server_verification(self) -> bool:
            return False

    fake_db = _UnsavedReloadSession([])
    res = push_matching_to_remote(
        pipeline,
        conn["id"],
        force_overwrite=True,
        session_factory=lambda *a, **k: fake_db,
    )
    assert res["ok"] is False
    assert res["verified"] is False
    assert res["error_code"] == "save_not_confirmed"
    assert pipeline.get_connector(conn["id"]).get("last_fingerprint") is None


