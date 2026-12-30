# -*- coding: utf-8 -*-
"""腾讯文档在线表格双向防覆盖（三方基线比对、冲突拦截与拉取保护）回归测试。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pytest

project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

pytestmark = pytest.mark.offline


def _build_xlsx(path: Path, sheets: Sequence[Tuple[str, Sequence[Sequence[Any]]]]) -> Path:
    import openpyxl

    wb = openpyxl.Workbook()
    first = True
    for title, rows in sheets:
        ws = wb.active if first else wb.create_sheet(title=title)
        ws.title = title
        first = False
        for row in rows:
            ws.append(list(row))
    wb.save(path)
    return path


def _bacteria_headers() -> List[str]:
    from src.backend.services.biobank.preservation_allocator import STANDARD_PRESERVATION_HEADERS

    return list(STANDARD_PRESERVATION_HEADERS)


def _sample_bacteria_sheet(
    *,
    species: str = "副溶血弧菌",
    temp: str = "28℃",
    virulence: str = "",
    verified: str = "",
    include_second: bool = True,
) -> List[Tuple[str, List[List[Any]]]]:
    headers = _bacteria_headers()
    row1 = [""] * len(headers)
    row1[0] = "HJBV0001"
    row1[1] = "-"
    row1[2] = species
    row1[3] = "HJBV-AA-01~03"
    row1[4] = "2026-12-01"
    row1[5] = "青岛近海"
    row1[6] = "南美白对虾"
    row1[7] = virulence
    row1[8] = temp
    row1[13] = verified

    rows: List[List[Any]] = [
        headers,
        ["示例：HJBV0000", "-", "示例物种", "HJBV-AA-00~00", "2026-01-01"],
        row1,
    ]
    if include_second:
        row2 = [""] * len(headers)
        row2[0] = "HJBV0002"
        row2[1] = "-"
        row2[2] = "溶藻弧菌"
        row2[3] = "HJBV-AA-04~06"
        row2[4] = "2026-12-02"
        row2[5] = "烟台海水"
        row2[8] = "28℃"
        rows.append(row2)
    return [("HJBV", rows)]


class _FakeSheetDB:
    """内存模拟腾讯文档实时网格会话，用于验证三方冲突检测、零写入拦截与写后回读。"""

    def __init__(self, sheets: Dict[str, List[List[str]]]) -> None:
        self.sheets: Dict[str, List[List[str]]] = {
            name: [list(r) for r in grid] for name, grid in sheets.items()
        }
        self.batch_calls: List[Tuple[str, List[Any]]] = []

    def __enter__(self) -> "_FakeSheetDB":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False

    def list_sheets_live(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for idx, (title, grid) in enumerate(self.sheets.items()):
            cols = max((len(r) for r in grid), default=0)
            out.append({"index": idx, "title": title, "row_count": len(grid), "col_count": cols})
        return out

    def read_sheet_live(
        self,
        sheet_name: str,
        *,
        max_rows: int = 2000,
        max_cols: int = 40,
        wait_stable: bool = False,
    ) -> Dict[str, Any]:
        del max_rows, max_cols, wait_stable
        grid = [list(r) for r in self.sheets[sheet_name]]
        headers = list(grid[0]) if grid else []
        non_empty_rows = sum(1 for r in grid if any(str(c).strip() for c in r))
        non_empty_cols = max((len(r) for r in grid), default=0)
        return {
            "sheet_name": sheet_name,
            "headers": headers,
            "formatted_grid": grid,
            "raw_grid": grid,
            "non_empty_rows": non_empty_rows,
            "non_empty_cols": non_empty_cols,
            "used_cols": non_empty_cols,
            "truncated": False,
        }

    def mark_pre_mutation_state(self) -> None:
        return None

    def batch_set_cells(self, sheet_name: str, updates: List[Any]) -> Any:
        from types import SimpleNamespace

        self.batch_calls.append((sheet_name, list(updates)))
        grid = self.sheets[sheet_name]
        for upd in updates:
            while len(grid) <= upd.row:
                grid.append([])
            row = grid[upd.row]
            while len(row) <= upd.col:
                row.append("")
            row[upd.col] = str(upd.value)
        return SimpleNamespace(ok=True, error=None)

    def wait_until_saved(self, timeout_sec: float = 12.0) -> Dict[str, Any]:
        del timeout_sec
        return {"saved": True, "network_error": False, "status_text": "已保存"}

    def reload_for_server_verification(self) -> bool:
        return True


def _setup_biobank_env(tmp_path: Path):
    from src.backend.sequence_db import SequenceDBManager
    from src.backend.services.biobank.connectors.plugin_manager import ConnectorPluginManager
    from src.backend.services.biobank.secret_store import BiobankSecretStore
    from src.backend.services.biobank.sync_pipeline import BiobankSyncPipeline
    from src.backend.services.biobank.sync_scheduler import BiobankSyncScheduler
    from src.backend.strain_db import StrainDBManager

    db_path = tmp_path / "strain.db"
    strain_db = StrainDBManager(db_path)
    strain_db.cleanup()
    plugin_mgr = ConnectorPluginManager(db_path=db_path, plugins_dir=tmp_path / "plugins")
    pipeline = BiobankSyncPipeline(
        db_path=db_path,
        secret_store=BiobankSecretStore(store_path=tmp_path / "secrets.json"),
        plugin_manager=plugin_mgr,
        snapshots_dir=tmp_path / "snapshots",
    )
    scheduler = BiobankSyncScheduler(pipeline=pipeline, tick_interval_sec=0.05)
    seq_db = SequenceDBManager(tmp_path / "sequences.db")
    return db_path, strain_db, pipeline, scheduler, seq_db


def test_strain_save_record_preserves_remote_sync_baseline_metadata(tmp_path: Path) -> None:
    """前端常规编辑台账调用 save_record 时，不应把 metadata.remoteSync 与基线快照抹掉。"""
    db_path, strain_db, pipeline, _scheduler, _seq_db = _setup_biobank_env(tmp_path)
    xlsx = _build_xlsx(tmp_path / "strains.xlsx", _sample_bacteria_sheet())
    conn_rec = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "细菌入库表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx)},
        }
    )
    pipeline.commit_sync(conn_rec["id"], conflict_strategy="safe_merge")

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM records WHERE sample_code = 'HJBV0001'").fetchone()
        assert row is not None
        meta_before = json.loads(row["metadata"])
        assert meta_before["remoteSync"]["connectorId"] == conn_rec["id"]
        assert meta_before["remoteSync"]["baselineFields"]["种名"] == "副溶血弧菌"
        assert meta_before["remoteSync"]["baselineFields"]["最适培养温度"] == "28℃"

    # 模拟前端表单保存时未携带 remoteSync 字段
    assert strain_db.save_record(
        {
            "id": row["id"],
            "name": row["name"],
            "sampleCode": "HJBV0001",
            "species": "副溶血弧菌",
            "sampleType": "Bacteria",
            "position": "HJBV-AA-01~03",
            "metadata": {"virulenceGenes": "tdh+", "growthTemp": "28℃"},
        }
    )

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        after = conn.execute("SELECT metadata FROM records WHERE id = ?", (row["id"],)).fetchone()
        meta_after = json.loads(after["metadata"])
        assert meta_after["virulenceGenes"] == "tdh+"
        assert meta_after["remoteSync"]["connectorId"] == conn_rec["id"]
        assert meta_after["remoteSync"]["baselineFields"]["种名"] == "副溶血弧菌"


def test_strain_push_three_way_merges_disjoint_fields_and_blocks_same_field_conflict(
    tmp_path: Path,
) -> None:
    """台账推送三方校验：不同列自动合并且保护远端新值；同列双向改写时零写入拦截，支持 skip_conflicts 与 force_overwrite。"""
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    db_path, _strain_db, pipeline, _scheduler, seq_db = _setup_biobank_env(tmp_path)
    xlsx = _build_xlsx(tmp_path / "strains.xlsx", _sample_bacteria_sheet())
    conn_rec = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "腾讯文档-细菌入库表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx)},
        }
    )
    pipeline.commit_sync(conn_rec["id"], conflict_strategy="safe_merge")

    # 1) 本地 A 仅修改 毒力基因="tdh+"（种名仍为基线 "副溶血弧菌"）
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT id, metadata FROM records WHERE sample_code = 'HJBV0001'").fetchone()
        meta = json.loads(row[1])
        meta["virulenceGenes"] = "tdh+"
        conn.execute("UPDATE records SET metadata = ? WHERE id = ?", (json.dumps(meta, ensure_ascii=False), row[0]))
        conn.commit()

    # 远端同事 B 修改了 种名="溶藻弧菌"（毒力基因仍为空）
    remote_sheets = dict(_sample_bacteria_sheet(species="溶藻弧菌", temp="28℃", virulence=""))
    fake_db = _FakeSheetDB({k: [[str(c) for c in r] for r in v] for k, v in remote_sheets.items()})
    writer = TencentDocsBrowserWriter(session_factory=lambda cfg, **kw: fake_db)
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=seq_db, remote_writer=writer)

    res_merge = svc.push_strain_records_to_remote(
        {"connector_id": conn_rec["id"], "sample_codes": ["HJBV0001"]}
    )
    assert res_merge["ok"] is True
    assert res_merge["verified"] is True
    assert res_merge["conflict"] is False
    # 远端种名保留同事 B 的「溶藻弧菌」，毒力基因写入本地的「tdh+」
    assert fake_db.sheets["HJBV"][2][2] == "溶藻弧菌"
    assert fake_db.sheets["HJBV"][2][7] == "tdh+"
    assert res_merge["remote_newer_skipped_count"] >= 1

    # 2) 双向冲突场景：本地改 最适培养温度="30℃" 且 远端同事改 最适培养温度="37℃"
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT id, metadata FROM records WHERE sample_code = 'HJBV0001'").fetchone()
        meta = json.loads(row[1])
        meta["growthTemp"] = "30℃"
        meta["isVerified"] = "是"
        conn.execute("UPDATE records SET metadata = ? WHERE id = ?", (json.dumps(meta, ensure_ascii=False), row[0]))
        conn.commit()

    fake_db.sheets["HJBV"][2][8] = "37℃"
    calls_before = len(fake_db.batch_calls)
    res_conflict = svc.push_strain_records_to_remote(
        {"connector_id": conn_rec["id"], "sample_codes": ["HJBV0001"]}
    )
    assert res_conflict["ok"] is False
    assert res_conflict["conflict"] is True
    assert res_conflict["error_code"] == "remote_conflict"
    assert len(fake_db.batch_calls) == calls_before  # 冲突时零写入
    assert fake_db.sheets["HJBV"][2][8] == "37℃"
    assert fake_db.sheets["HJBV"][2][13] == ""
    assert any(
        c["sample_code"] == "HJBV0001" and c["field"] == "最适培养温度" and c["local"] == "30℃" and c["remote"] == "37℃"
        for c in res_conflict["conflicts"]
    )
    assert res_conflict["safe_push_count"] >= 1

    # 3) 选择 skip_conflicts=True：只写无冲突的 是否验证="是"，不覆盖冲突的 最适培养温度="37℃"
    res_skip = svc.push_strain_records_to_remote(
        {"connector_id": conn_rec["id"], "sample_codes": ["HJBV0001"], "skip_conflicts": True}
    )
    assert res_skip["ok"] is True
    assert res_skip["verified"] is True
    assert fake_db.sheets["HJBV"][2][13] == "是"
    assert fake_db.sheets["HJBV"][2][8] == "37℃"

    # 4) 选择 force_overwrite=True：覆盖冲突字段 最适培养温度 为 "30℃"，但仍不把远端新种名「溶藻弧菌」回滚为旧值
    res_force = svc.push_strain_records_to_remote(
        {"connector_id": conn_rec["id"], "sample_codes": ["HJBV0001"], "force_overwrite": True}
    )
    assert res_force["ok"] is True
    assert res_force["verified"] is True
    assert fake_db.sheets["HJBV"][2][8] == "30℃"
    assert fake_db.sheets["HJBV"][2][2] == "溶藻弧菌"


def test_strain_push_blocks_no_baseline_when_remote_cell_nonempty_and_different(tmp_path: Path) -> None:
    """历史无基线记录首次推送时，远端单元格非空且不同必须拦截防覆盖；远端为空则允许安全补填。"""
    from src.backend.services.biobank.preservation_service import PreservationService
    from src.backend.services.biobank.remote_sheet_writer import TencentDocsBrowserWriter

    db_path, strain_db, pipeline, _scheduler, seq_db = _setup_biobank_env(tmp_path)
    xlsx = _build_xlsx(tmp_path / "strains.xlsx", _sample_bacteria_sheet())
    conn_rec = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "腾讯文档-细菌入库表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx)},
        }
    )
    strain_db.save_record(
        {
            "id": "rec_legacy_1",
            "name": "HJBV0001",
            "sampleCode": "HJBV0001",
            "species": "不同种名",
            "sampleType": "Bacteria",
            "codeGenus": "HJBV",
            "position": "HJBV-AA-01~03",
            "metadata": {"speciesCn": "不同种名", "virulenceGenes": "tdh+"},
        }
    )
    remote_sheets = dict(_sample_bacteria_sheet(species="副溶血弧菌", virulence=""))
    fake_db = _FakeSheetDB({k: [[str(c) for c in r] for r in v] for k, v in remote_sheets.items()})
    writer = TencentDocsBrowserWriter(session_factory=lambda cfg, **kw: fake_db)
    svc = PreservationService(db_path=db_path, pipeline=pipeline, sequence_db=seq_db, remote_writer=writer)

    res = svc.push_strain_records_to_remote(
        {"connector_id": conn_rec["id"], "sample_codes": ["HJBV0001"]}
    )
    assert res["ok"] is False
    assert res["conflict"] is True
    assert any(c["field"] == "种名" and c["reason"] == "no_baseline_remote_nonempty" for c in res["conflicts"])
    assert len(fake_db.batch_calls) == 0


def test_pull_safe_merge_protects_unsynced_local_strain_changes_and_deletion(tmp_path: Path) -> None:
    """拉取同步（含立即检查并同步）采用 safe_merge：吸收远端新改、保留本地未推修改、拦截同列冲突并保护远端删除。"""
    db_path, _strain_db, pipeline, scheduler, _seq_db = _setup_biobank_env(tmp_path)
    xlsx = _build_xlsx(tmp_path / "strains.xlsx", _sample_bacteria_sheet())
    conn_rec = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "远端细菌表",
            "target_type": "strain_records",
            "config": {"path": str(xlsx)},
        }
    )
    cid = conn_rec["id"]
    first = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True))
    assert first["status"] == "synced"

    # 本地修改 HJBV0001 的 是否验证="是"（远端未改此列），以及 HJBV0002 的 最适培养温度="30℃"
    with sqlite3.connect(db_path) as conn:
        for code, patch in (("HJBV0001", {"isVerified": "是"}), ("HJBV0002", {"growthTemp": "30℃"})):
            row = conn.execute("SELECT id, metadata FROM records WHERE sample_code = ?", (code,)).fetchone()
            meta = json.loads(row[1])
            meta.update(patch)
            conn.execute("UPDATE records SET metadata = ? WHERE id = ?", (json.dumps(meta, ensure_ascii=False), row[0]))
        conn.commit()

    # 远端更新 HJBV0001 的 最适培养温度="37℃"，同时删除了 HJBV0002（本地对 HJBV0002 有未推修改！）
    _build_xlsx(
        tmp_path / "strains.xlsx",
        _sample_bacteria_sheet(species="副溶血弧菌", temp="37℃", verified="", include_second=False),
    )

    res_pull = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True, force_sync=True))
    assert res_pull["ok"] is True
    assert res_pull["preserved_local_count"] >= 1

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        r1 = conn.execute("SELECT metadata FROM records WHERE sample_code = 'HJBV0001'").fetchone()
        m1 = json.loads(r1["metadata"])
        # 吸收了远端温度 37℃，同时保留本地未推送的 是否验证="是"
        assert m1["growthTemp"] == "37℃"
        assert m1["isVerified"] == "是"
        # HJBV0002 因为本地有未推送修改，未被静默删除，改为受保护并标记 missingFromRemote
        r2 = conn.execute("SELECT metadata FROM records WHERE sample_code = 'HJBV0002'").fetchone()
        assert r2 is not None
        m2 = json.loads(r2["metadata"])
        assert m2["growthTemp"] == "30℃"
        assert m2["remoteSync"]["missingFromRemote"] is True

    # 制造双向同字段冲突：本地把 HJBV0001 温度改成 "32℃"，远端改成 "40℃"
    with sqlite3.connect(db_path) as conn:
        r1 = conn.execute("SELECT id, metadata FROM records WHERE sample_code = 'HJBV0001'").fetchone()
        m1 = json.loads(r1[1])
        m1["growthTemp"] = "32℃"
        conn.execute("UPDATE records SET metadata = ? WHERE id = ?", (json.dumps(m1, ensure_ascii=False), r1[0]))
        conn.commit()
    _build_xlsx(
        tmp_path / "strains.xlsx",
        _sample_bacteria_sheet(species="副溶血弧菌", temp="40℃", verified="", include_second=False),
    )

    fp_before = pipeline.get_connector(cid)["last_fingerprint"]
    res_conf = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True, force_sync=True))
    assert res_conf["status"] == "conflict"
    assert res_conf["conflict_count"] == 1
    assert any(
        c["sample_code"] == "HJBV0001" and c["field"] == "最适培养温度" and c["local"] == "32℃" and c["remote"] == "40℃"
        for c in res_conf["conflict_details"]
    )
    # 冲突不覆盖本地值，也不推进连接器指纹
    assert pipeline.get_connector(cid)["last_fingerprint"] == fp_before
    with sqlite3.connect(db_path) as conn:
        m1_after = json.loads(conn.execute("SELECT metadata FROM records WHERE sample_code = 'HJBV0001'").fetchone()[0])
        assert m1_after["growthTemp"] == "32℃"


def test_matching_pull_safe_merge_protects_local_dirty_assays_and_push_reports_samples(
    tmp_path: Path,
) -> None:
    """配型谱拉取 safe_merge 保护本地未推送新读数；推送遇远端冲突时返回逐条配对差异样本。"""
    from src.backend.services.biobank.matching_sheet_sync import push_matching_to_remote
    from src.backend.services.biobank.matching_store import MatchingStore

    db_path, _strain_db, pipeline, scheduler, _seq_db = _setup_biobank_env(tmp_path)
    matrix_xlsx = _build_xlsx(
        tmp_path / "matching.xlsx",
        [
            (
                "HJBV-矩阵",
                [
                    ["噬菌体 \\ 宿主菌", "HJBV0001", "HJBV0002"],
                    ["HJPV0001", "++", "-"],
                ],
            )
        ],
    )
    conn_rec = pipeline.create_connector(
        {
            "plugin_id": "local_file_sync",
            "name": "配型矩阵表",
            "target_type": "matching_assays",
            "config": {"path": str(matrix_xlsx)},
        }
    )
    cid = conn_rec["id"]

    # 1) 首次拉取对齐
    r1 = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True))
    assert r1["status"] == "synced"
    store = MatchingStore(db_path=db_path)
    assays = store.list_assays()
    target = next(a for a in assays if a["host_name"] == "HJBV0001")
    assert target["spot_grade"] == "++"

    # 2) 本地手工更新 HJPV0001 x HJBV0001 -> CL（未推送到远端）
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE phage_host_assays SET spot_grade = 'CL', lysis_score = 5, updated_at = '2099-01-01T00:00:00' WHERE id = ?",
            (target["id"],),
        )
        conn.commit()

    # 远端同事修改了 HJBV0001 为 +++，并改 HJBV0002 为 +
    _build_xlsx(
        tmp_path / "matching.xlsx",
        [
            (
                "HJBV-矩阵",
                [
                    ["噬菌体 \\ 宿主菌", "HJBV0001", "HJBV0002"],
                    ["HJPV0001", "+++", "+"],
                ],
            )
        ],
    )

    r_pull = asyncio.run(scheduler.check_connector_now(cid, force_refresh=True, force_sync=True))
    assert r_pull["status"] == "conflict"
    assert r_pull["conflict_count"] == 1
    assert any(
        c["phage_name"] == "HJPV0001" and c["host_name"] == "HJBV0001"
        for c in r_pull["conflict_details"]
    )
    after_map = {a["host_name"]: a for a in store.list_assays()}
    # HJBV0001 保留本地未推读数 CL；HJBV0002 本地未改，安全同步为远端 +
    assert after_map["HJBV0001"]["spot_grade"] == "CL"
    assert after_map["HJBV0002"]["spot_grade"] == "+"

    # 3) 模拟腾讯文档远端配型推送遇远端冲突时，返回具体差异样本明细
    remote_grid = [
        ["噬菌体 \\ 宿主菌", "HJBV0001", "HJBV0002"],
        ["HJPV0001", "+++", "+"],
    ]
    fake_db = _FakeSheetDB({"HJBV-矩阵": remote_grid})
    qq_conn = pipeline.create_connector(
        {
            "plugin_id": "tencent_docs_browser",
            "name": "腾讯文档-配型谱",
            "target_type": "matching_assays",
            "config": {"doc_url": "https://docs.qq.com/sheet/DExampleSheetId0001"},
        }
    )
    push_res = push_matching_to_remote(
        pipeline,
        qq_conn["id"],
        session_factory=lambda cfg, **kw: fake_db,
    )
    assert push_res["ok"] is False
    assert push_res["conflict"] is True
    assert push_res["value_diff_count"] >= 1
    assert any(
        s["phage_name"] == "HJPV0001" and s["host_name"] == "HJBV0001" and s["remote_grade"] == "+++" and s["local_grade"] == "CL"
        for s in push_res["conflict_samples"]
    )
