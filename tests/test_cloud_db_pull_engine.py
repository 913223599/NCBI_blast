# -*- coding: utf-8 -*-
"""Cloud DB Pull Engine Phase 2B 离线单元测试（全量/增量分页、T04 断点续传、软删墓碑与 0 乒乓）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY

pytestmark = pytest.mark.offline


class _MockInterfaceError(Exception):
    def __init__(self, code: int = 2006, msg: str = "MySQL server has gone away") -> None:
        super().__init__(code, msg)
        self.args = (code, msg)


def _norm_ts(val: Any) -> str:
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S.%f")[:23]
    text = str(val or "").strip().replace("T", " ").rstrip("Z")
    if len(text) == 19:
        return f"{text}.000"
    return text[:23]


def _minus_60s(ts_str: str) -> str:
    norm = _norm_ts(ts_str)
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(norm, fmt) - timedelta(seconds=60)
            return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:23]
        except ValueError:
            continue
    raise ValueError(f"无法解析时间戳: {ts_str}")


class _InMemoryPullTiDB:
    """支持 CURRENT_TIMESTAMP(3)、DATE_SUB(60s) 与复合键游标分页的只读云库模拟器。"""

    def __init__(self, profile_id: str = "bacterial", *, server_now: str = "2026-12-08 01:00:00.000") -> None:
        self.profile_id = profile_id
        self.server_now = server_now
        self.tables: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.missing_tables: set[str] = set()
        self.missing_columns: Dict[str, set[str]] = {}
        self.executed_sqls: List[str] = []
        self.executed_queries: List[Tuple[str, Tuple[Any, ...]]] = []
        self.open_count = 0
        self.close_count = 0
        self.before_execute_hook: Optional[Callable[[str, Tuple[Any, ...], "_InMemoryPullTiDB"], None]] = None

    def seed_row(self, table_name: str, row: Dict[str, Any]) -> None:
        spec = SYNC_TABLE_REGISTRY[(self.profile_id, table_name)]
        pk_col = str(spec["pk_col"])
        stored = dict(row)
        stored.setdefault("sync_version", 1)
        stored.setdefault("created_at", stored.get("updated_at") or "2026-12-08 00:00:00.000")
        stored.setdefault("updated_at", "2026-12-08 00:00:00.000")
        stored.setdefault("deleted_at", None)
        self.tables.setdefault(table_name, {})[str(stored[pk_col])] = stored

    def connection_factory(self) -> "_MockReadConnection":
        self.open_count += 1
        return _MockReadConnection(self)


class _MockReadCursor:
    def __init__(self, db: _InMemoryPullTiDB) -> None:
        self._db = db
        self._rows: List[Tuple[Any, ...]] = []
        self.description: Optional[List[Tuple[Any, ...]]] = None

    def __enter__(self) -> "_MockReadCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        args = tuple(params) if params is not None else ()
        stripped = sql.strip()
        self._db.executed_sqls.append(stripped)
        self._db.executed_queries.append((stripped, args))
        if self._db.before_execute_hook is not None:
            self._db.before_execute_hook(stripped, args, self._db)

        upper = stripped.upper()
        if upper.startswith("USE "):
            self._rows = []
            self.description = None
            return

        # 强保护：Phase 2B 只读拉取严禁对云端执行任何写入 SQL
        assert upper.startswith("SELECT "), f"Phase 2B 禁止非 SELECT 语句: {stripped}"

        if "CURRENT_TIMESTAMP(3)" in upper:
            self._rows = [(self._db.server_now,)]
            self.description = [("server_now",)]
            return

        if "INFORMATION_SCHEMA.COLUMNS" in upper or "INFORMATION_SCHEMA.TABLES" in upper:
            from src.backend.services.cloud_db import push_engine

            col_rows: List[Tuple[Any, ...]] = []
            for tbl in push_engine._PUSH_ORDER_BY_PROFILE[self._db.profile_id]:
                if tbl in self._db.missing_tables:
                    continue
                cols = push_engine._build_select_columns(self._db.profile_id, tbl)
                omitted = self._db.missing_columns.get(tbl, set())
                for c in cols:
                    if c not in omitted:
                        col_rows.append((tbl, c))
            self._rows = col_rows
            self.description = [("TABLE_NAME",), ("COLUMN_NAME",)]
            return

        if "COUNT(*)" in upper and "MAX(`UPDATED_AT`)" in upper:
            import re

            summary_rows: List[Tuple[Any, ...]] = []
            for part in re.split(r"\s+UNION\s+ALL\s+", stripped, flags=re.IGNORECASE):
                m_sum = re.search(r"FROM\s+`([^`]+)`", part, re.IGNORECASE)
                if not m_sum:
                    continue
                tname = m_sum.group(1)
                trows = list(self._db.tables.get(tname, {}).values())
                cnt = len(trows)
                max_ts = max((_norm_ts(r.get("updated_at")) for r in trows), default=None) if cnt else None
                summary_rows.append((tname, cnt, max_ts))
            self._rows = summary_rows
            self.description = [("table_name",), ("row_count",), ("max_updated_at",)]
            return

        self._handle_table_select(stripped, args)

    def _handle_table_select(self, sql: str, args: Tuple[Any, ...]) -> None:
        import re

        m = re.search(
            r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`\s+WHERE\s+(.+?)\s+ORDER\s+BY\s+`updated_at`\s+ASC,\s*`([^`]+)`\s+ASC\s+LIMIT\s+%s",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        assert m, f"不支持的分页 SELECT 语法: {sql}"
        cols = [c.strip().strip("`") for c in m.group(1).split(",")]
        table_name = m.group(2)
        where_clause = m.group(3)
        pk_col = m.group(4)

        rows = list(self._db.tables.get(table_name, {}).values())
        filtered: List[Dict[str, Any]] = []

        if "DATE_SUB(" in where_clause.upper():
            assert len(args) == 3, f"增量第 1 页参数数量不符: {args}"
            base_ts = _norm_ts(args[0])
            lower_ts = _minus_60s(base_ts)
            upper_ts = _norm_ts(args[1])
            limit = int(args[2])
            for row in rows:
                rts = _norm_ts(row.get("updated_at"))
                if lower_ts <= rts <= upper_ts:
                    filtered.append(row)
        elif "( `updated_at`, `" in where_clause.replace("(`", "( `"):
            assert len(args) == 4, f"复合键翻页参数数量不符: {args}"
            last_ts = _norm_ts(args[0])
            last_pk = str(args[1])
            upper_ts = _norm_ts(args[2])
            limit = int(args[3])
            for row in rows:
                rts = _norm_ts(row.get("updated_at"))
                rpk = str(row.get(pk_col) or "")
                if rts <= upper_ts and (rts, rpk) > (last_ts, last_pk):
                    filtered.append(row)
        else:
            assert len(args) == 2, f"全量第 1 页参数数量不符: {args}"
            upper_ts = _norm_ts(args[0])
            limit = int(args[1])
            for row in rows:
                rts = _norm_ts(row.get("updated_at"))
                if rts <= upper_ts:
                    filtered.append(row)

        filtered.sort(key=lambda r: (_norm_ts(r.get("updated_at")), str(r.get(pk_col) or "")))
        page_rows = filtered[:limit]
        self.description = [(c,) for c in cols]
        self._rows = [tuple(row.get(c) for c in cols) for row in page_rows]

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return self._rows[0] if self._rows else None


class _MockReadConnection:
    def __init__(self, db: _InMemoryPullTiDB) -> None:
        self._db = db

    def cursor(self) -> _MockReadCursor:
        return _MockReadCursor(self._db)

    def autocommit(self, _flag: bool) -> None:
        return None

    def close(self) -> None:
        self._db.close_count += 1


def _seed_sample_row(
    db: _InMemoryPullTiDB,
    *,
    target: str,
    sample_id: str,
    sample_code: str,
    updated_at: str,
    sync_version: int = 1,
    deleted_at: Optional[str] = None,
) -> None:
    table_name = "bacterial_samples" if target == "bacterial" else "viral_samples"
    meta = {
        "originalCode": f"ORIG-{sample_code}",
        "storageDate": "2026-12-01",
        "sourceChannel": "lab_isolate",
        "tubeSlots": ["1", "2", "3"],
        "remoteRecordId": f"rec_{sample_code}",
        "sourceSheet": "QDBA",
        "remoteSheet": "QDBA",
        "remoteRow": 5,
    }
    row: Dict[str, Any] = {
        "id": sample_id,
        "sample_code": sample_code,
        "code_source": "-",
        "code_category": "B" if target == "bacterial" else "P",
        "code_genus": "QDBA" if target == "bacterial" else "QDPA",
        "code_species": "",
        "code_serial": 1,
        "code_passage": 1,
        "passage_label": "P1",
        "name": sample_code,
        "original_code": f"ORIG-{sample_code}",
        "accession": "",
        "species": "Vibrio cholerae" if target == "bacterial" else "Vibrio phage",
        "species_cn": "",
        "species_latin": "",
        "sample_type": "Bacteria" if target == "bacterial" else "Phage",
        "sequence_type": "",
        "country": "China",
        "source": "seawater",
        "host": "Vibrio",
        "raw_origin": "",
        "source_channel": "lab_isolate",
        "collection_date": "2026-12-01",
        "storage_date": "2026-12-01",
        "box_id": "QDBA-AA" if target == "bacterial" else "QDPA-AA",
        "position": "QDBA-AA-01~03" if target == "bacterial" else "QDPA-AA-01~03",
        "slot_start": 1,
        "slot_end": 3,
        "tube_count": 3,
        "tube_slots_json": json.dumps(["1", "2", "3"]),
        "freezer_id": "frz-1",
        "shelf_id": "s1",
        "cabinet_id": "c1",
        "drawer_id": "d1",
        "physical_box_id": "pb1",
        "growth_temp": "37",
        "is_verified_flag": "1",
        "is_sequenced_flag": "",
        "notes": "",
        "remote_record_id": f"rec_{sample_code}",
        "source_sheet": "QDBA",
        "remote_sheet": "QDBA",
        "remote_excel_row": 5,
        "remote_sync_json": None,
        "extra_meta_json": json.dumps(meta, ensure_ascii=False, separators=(",", ":")),
        "added_at": "2026-12-01T10:00:00",
        "updated_by": "",
        "sync_version": sync_version,
        "created_at": "2026-12-01T10:00:00",
        "updated_at": updated_at,
        "deleted_at": deleted_at,
    }
    if target == "bacterial":
        row.update(
            {
                "host_sample": "",
                "virulence_genes": "",
                "selective_plate_1": "",
                "selective_plate_2": "",
                "oxidase_test": "",
                "catalase_test": "",
                "is_amplification_host": "",
                "can_be_lysed": "",
                "lytic_phage_ids": "",
                "commercial_product_lysis_test": "",
            }
        )
    else:
        row.update(
            {
                "phage_original_code": f"P-{sample_code}",
                "initial_host_code": "QDBA0001",
                "optimal_host_code": "QDBA0001",
                "host_strain_code": "QDBA0001",
                "host_strain_id": "bact-01",
                "max_titer": "",
                "optimal_medium": "",
                "lifestyle": "",
                "has_depolymerase_halo": "",
                "is_base_formula": "",
            }
        )
    db.seed_row(table_name, row)


def test_initial_full_pull_pagination_and_non_id_pks(tmp_path: Path) -> None:
    """首次全量拉取使用 <= upper_bound_ts、复合键第 2 页翻页并支持 3 张非 id 主键表。"""
    import sqlite3

    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    bact_db = _InMemoryPullTiDB("bacterial", server_now="2026-12-08 01:00:00.000")
    for idx in range(5):
        bact_db.seed_row(
            "bacterial_genus_rules",
            {
                "genus_code": f"BG0{idx}",
                "genus_cn": f"细菌属{idx}",
                "genus_latin": f"Bacillus{idx}",
                "sheet_name": f"BG0{idx}",
                "is_builtin": 1,
                "notes": "",
                "updated_at": f"2026-12-07 10:00:0{idx}.000",
            },
        )
    for idx in range(3):
        _seed_sample_row(
            bact_db,
            target="bacterial",
            sample_id=f"b-smp-{idx}",
            sample_code=f"QDBA000{idx + 1}",
            updated_at=f"2026-12-07 10:01:0{idx}.000",
        )

    strain_file = tmp_path / "bact_strain.db"
    seq_file = tmp_path / "bact_seq.db"
    res_bact = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        page_size=2,
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=bact_db.connection_factory,
    )
    assert res_bact["ok"] is True
    assert res_bact["pulled_count"] == 8

    composite_sqls = [
        s for s in bact_db.executed_sqls if "(`updated_at`, `genus_code`) >" in s or "(`updated_at`, `id`) >" in s
    ]
    assert len(composite_sqls) >= 2

    conn = sqlite3.connect(strain_file)
    assert conn.execute("SELECT COUNT(*) FROM biobank_genus_rules").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 3
    conn.close()

    # 病毒库含 viral_genus_rules.genus_code 与 phage_assay_curves.assay_id 两个非 id 主键表
    viral_db = _InMemoryPullTiDB("viral", server_now="2026-12-08 01:00:00.000")
    viral_db.seed_row(
        "viral_genus_rules",
        {
            "genus_code": "QDPA",
            "genus_cn": "噬菌体属",
            "genus_latin": "Phage",
            "sheet_name": "QDPA",
            "is_builtin": 1,
            "notes": "",
            "updated_at": "2026-12-07 11:00:00.000",
        },
    )
    viral_db.seed_row(
        "phage_host_assays",
        {
            "id": "asy-1",
            "panel_id": None,
            "phage_sample_id": "v-1",
            "phage_code": "QDPA0001",
            "phage_name": "P1",
            "host_strain_id": "b-smp-0",
            "host_strain_code": "QDBA0001",
            "host_name": "QDBA0001",
            "host_species": "Vibrio",
            "assay_type": "liquid_od",
            "lysis_score": 4,
            "spot_grade": "+++",
            "eop": None,
            "plaque_diameter_mm": None,
            "halo_diameter_mm": None,
            "moi": 0.1,
            "replicate_index": 1,
            "growth_inhibition_pct": 85.0,
            "auc_ratio": 0.25,
            "condition_json": None,
            "assay_date": "2026-12-07",
            "assay_date_parsed": "2026-12-07",
            "operator": "tester",
            "notes": "",
            "source_type": "manual",
            "source_connector_id": None,
            "external_row_key": "manual::asy-1",
            "is_verified": 1,
            "synced_at": None,
            "updated_at": "2026-12-07 11:00:01.000",
        },
    )
    viral_db.seed_row(
        "phage_assay_curves",
        {
            "assay_id": "asy-1",
            "od_curve_json": json.dumps({"t": [0, 1], "od": [0.1, 0.5]}),
            "updated_at": "2026-12-07 11:00:02.000",
        },
    )

    v_strain = tmp_path / "viral_strain.db"
    v_seq = tmp_path / "viral_seq.db"
    res_viral = pull_cloud_to_local(
        "viral",
        target_mode="shadow",
        page_size=2,
        strain_db_path=v_strain,
        sequences_db_path=v_seq,
        connection_factory=viral_db.connection_factory,
    )
    assert res_viral["ok"] is True
    assert res_viral["pulled_count"] == 3
    vconn = sqlite3.connect(v_strain)
    curve_row = vconn.execute("SELECT od_curve_json FROM phage_host_assays WHERE id='asy-1'").fetchone()
    assert curve_row is not None and json.loads(curve_row[0]) == {"t": [0, 1], "od": [0.1, 0.5]}
    vconn.close()


def test_incremental_pull_60s_lookback_and_upper_bound_prevents_page_drift(tmp_path: Path) -> None:
    """增量第 1 页带 DATE_SUB 60s 回溯与 upper_bound_ts 上界，屏蔽翻页期间新写入防漂移。"""
    import sqlite3

    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    db = _InMemoryPullTiDB("bacterial", server_now="2026-12-08 01:00:00.000")
    db.seed_row(
        "bacterial_genus_rules",
        {
            "genus_code": "R01",
            "genus_cn": "属1",
            "genus_latin": "",
            "sheet_name": "R01",
            "is_builtin": 1,
            "notes": "",
            "updated_at": "2026-12-08 00:50:00.000",
        },
    )

    strain_file = tmp_path / "inc_strain.db"
    seq_file = tmp_path / "inc_seq.db"
    res1 = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )
    assert res1["pulled_count"] == 1

    # 增量轮次：第 1 条在 60s 回溯内、第 2 条在上界内、第 3 条超过 upper_bound_ts（模拟翻页并发写入）
    db.server_now = "2026-12-08 02:00:00.000"
    db.seed_row(
        "bacterial_genus_rules",
        {
            "genus_code": "R02",
            "genus_cn": "延迟提交",
            "genus_latin": "",
            "sheet_name": "R02",
            "is_builtin": 1,
            "notes": "",
            "updated_at": "2026-12-08 00:59:30.000",
        },
    )
    db.seed_row(
        "bacterial_genus_rules",
        {
            "genus_code": "R03",
            "genus_cn": "正常增量",
            "genus_latin": "",
            "sheet_name": "R03",
            "is_builtin": 1,
            "notes": "",
            "updated_at": "2026-12-08 01:30:00.000",
        },
    )
    db.seed_row(
        "bacterial_genus_rules",
        {
            "genus_code": "R04",
            "genus_cn": "翻页并发晚于上界",
            "genus_latin": "",
            "sheet_name": "R04",
            "is_builtin": 1,
            "notes": "",
            "updated_at": "2026-12-08 02:00:05.000",
        },
    )

    db.executed_sqls.clear()
    res2 = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        page_size=2,
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )
    assert res2["ok"] is True
    assert any("DATE_SUB(" in s and "`updated_at` <= %s" in s for s in db.executed_sqls)

    conn = sqlite3.connect(strain_file)
    codes = {r[0] for r in conn.execute("SELECT genus_code FROM biobank_genus_rules").fetchall()}
    assert codes == {"R01", "R02", "R03"}
    conn.close()

    # 空增量轮次推进游标，同时 R04 在上界后被拉入
    db.server_now = "2026-12-08 02:10:00.000"
    res3 = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )
    assert res3["ok"] is True

    conn = sqlite3.connect(strain_file)
    codes_after = {r[0] for r in conn.execute("SELECT genus_code FROM biobank_genus_rules").fetchall()}
    assert codes_after == {"R01", "R02", "R03", "R04"}
    cur_row = conn.execute(
        "SELECT last_cursor_ts, in_flight_upper_bound_ts FROM cloud_sync_cursors WHERE db_target='bacterial' AND table_name='bacterial_genus_rules'"
    ).fetchone()
    assert cur_row[0] == "2026-12-08 02:10:00.000" or cur_row[0] == "2026-12-08 02:00:05.000"
    assert cur_row[1] == ""
    conn.close()


def test_t04_disconnect_and_kill_resume_from_checkpoint(tmp_path: Path) -> None:
    """T04: 第 1 页落盘后第 2 页断连抛异常，重启调用后从断点精确续传且无漏数或重复。"""
    import sqlite3

    from src.backend.services.cloud_db import outbox_store
    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    db = _InMemoryPullTiDB("bacterial", server_now="2026-12-08 01:00:00.000")
    for idx in range(5):
        _seed_sample_row(
            db,
            target="bacterial",
            sample_id=f"t04-{idx}",
            sample_code=f"QDBA10{idx:02d}",
            updated_at=f"2026-12-07 12:00:0{idx}.000",
        )

    state = {"inject": True}

    def _fail_on_second_page(sql: str, _args: Tuple[Any, ...], _db: _InMemoryPullTiDB) -> None:
        if state["inject"] and "(`updated_at`, `id`) >" in sql:
            raise _MockInterfaceError(2006, "injected_disconnect_on_page_2")

    db.before_execute_hook = _fail_on_second_page

    strain_file = tmp_path / "t04_strain.db"
    seq_file = tmp_path / "t04_seq.db"
    res_fail = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        page_size=2,
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )
    assert res_fail["ok"] is False

    # 第 1 页（2 条）已提交落盘，且游标保留了 in_flight 断点而未推进 last_cursor_ts
    conn = sqlite3.connect(strain_file)
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 2
    cursor_info = outbox_store.get_table_cursor("bacterial", "bacterial_samples", db_path=strain_file)
    assert cursor_info is not None
    assert cursor_info["last_cursor_ts"] == ""
    assert cursor_info["in_flight_upper_bound_ts"] == "2026-12-08 01:00:00.000"
    assert cursor_info["in_flight_page_pk"] == "t04-1"
    conn.close()

    # 恢复网络后从断点续传（第 2 页起只拉剩余 3 条，且 server_now 推进也不丢 in_flight）
    state["inject"] = False
    db.server_now = "2026-12-08 01:05:00.000"
    res_resume = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        page_size=2,
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )
    assert res_resume["ok"] is True
    assert res_resume["pulled_count"] == 3

    conn = sqlite3.connect(strain_file)
    assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 5
    cursor_after = outbox_store.get_table_cursor("bacterial", "bacterial_samples", db_path=strain_file)
    assert cursor_after is not None
    assert cursor_after["in_flight_upper_bound_ts"] == ""
    assert cursor_after["last_cursor_ts"] != ""
    conn.close()


def test_soft_delete_tombstone_propagation(tmp_path: Path) -> None:
    """云端记录软删除后增量拉取正确从本地删除业务行，并同步清理 od_curve_json。"""
    import sqlite3

    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    db = _InMemoryPullTiDB("viral", server_now="2026-12-08 01:00:00.000")
    _seed_sample_row(
        db,
        target="viral",
        sample_id="v-del-1",
        sample_code="QDPA0001",
        updated_at="2026-12-07 10:00:00.000",
    )
    db.seed_row(
        "phage_host_assays",
        {
            "id": "asy-del-1",
            "panel_id": None,
            "phage_sample_id": "v-del-1",
            "phage_code": "QDPA0001",
            "phage_name": "P1",
            "host_strain_id": None,
            "host_strain_code": "",
            "host_name": "H1",
            "host_species": "Vibrio",
            "assay_type": "liquid_od",
            "lysis_score": 3,
            "spot_grade": "++",
            "eop": None,
            "plaque_diameter_mm": None,
            "halo_diameter_mm": None,
            "moi": None,
            "replicate_index": 1,
            "growth_inhibition_pct": None,
            "auc_ratio": None,
            "condition_json": None,
            "assay_date": "",
            "assay_date_parsed": None,
            "operator": "",
            "notes": "",
            "source_type": "manual",
            "source_connector_id": None,
            "external_row_key": "ext-1",
            "is_verified": 1,
            "synced_at": None,
            "updated_at": "2026-12-07 10:00:01.000",
        },
    )
    db.seed_row(
        "phage_assay_curves",
        {
            "assay_id": "asy-del-1",
            "od_curve_json": json.dumps({"t": [0, 1], "od": [0.1, 0.2]}),
            "updated_at": "2026-12-07 10:00:02.000",
        },
    )

    strain_file = tmp_path / "tomb_strain.db"
    seq_file = tmp_path / "tomb_seq.db"
    assert pull_cloud_to_local(
        "viral",
        target_mode="shadow",
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )["ok"] is True

    # 云端软删样本与曲线
    db.server_now = "2026-12-08 02:00:00.000"
    db.tables["viral_samples"]["v-del-1"]["deleted_at"] = "2026-12-08 01:30:00.000"
    db.tables["viral_samples"]["v-del-1"]["updated_at"] = "2026-12-08 01:30:00.000"
    db.tables["viral_samples"]["v-del-1"]["sync_version"] = 2
    db.tables["phage_assay_curves"]["asy-del-1"]["deleted_at"] = "2026-12-08 01:31:00.000"
    db.tables["phage_assay_curves"]["asy-del-1"]["updated_at"] = "2026-12-08 01:31:00.000"
    db.tables["phage_assay_curves"]["asy-del-1"]["sync_version"] = 2

    res2 = pull_cloud_to_local(
        "viral",
        target_mode="shadow",
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )
    assert res2["ok"] is True

    conn = sqlite3.connect(strain_file)
    assert conn.execute("SELECT COUNT(*) FROM records WHERE id='v-del-1'").fetchone()[0] == 0
    curve = conn.execute("SELECT od_curve_json FROM phage_host_assays WHERE id='asy-del-1'").fetchone()
    assert curve is not None and curve[0] is None
    ver_row = conn.execute(
        "SELECT is_deleted, remote_sync_version FROM cloud_sync_entity_versions WHERE db_target='viral' AND table_name='viral_samples' AND entity_id='v-del-1'"
    ).fetchone()
    assert ver_row == (1, 2)
    conn.close()


def test_zero_pingpong_echo_and_freezer_expand_and_base_version_tracking(tmp_path: Path) -> None:
    """0 乒乓铁律：拉回含稀疏冰箱与超长WGS元数据后 sync_outbox 为 0，随后修改本地能携正确 base_sync_version 入队。"""
    import sqlite3

    from src.backend.services.cloud_db import outbox_store
    from src.backend.services.cloud_db.local_applier import ensure_local_biobank_schema
    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local
    from src.backend.services.cloud_db.row_mapper import (
        compact_freezer_structure_json,
        make_slot_occupancy_id,
    )

    strain_file = tmp_path / "zp_strain.db"
    seq_file = tmp_path / "zp_seq.db"
    ensure_local_biobank_schema(strain_file, seq_file)

    # 本地预先保存有超过 2 MiB 的 WGS 序列正文（模拟本地已有的大模型/全基因组正文）
    sconn = sqlite3.connect(seq_file)
    local_wgs = "ACGT" * 200
    sconn.execute(
        "INSERT INTO sequences (id, sample_id, sample_code, seq_type, title, sequence, seq_len, gc_content, metadata, added_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("seq-wgs-1", "b-zp-1", "QDBA0001", "WGS", "wgs", local_wgs, len(local_wgs), 50.0, "{}", "2026-12-01", "2026-12-01"),
    )
    sconn.commit()
    sconn.close()

    raw_freezer_struct = json.dumps(
        [
            {
                "id": "sh-1",
                "cabinets": [
                    {
                        "id": "cb-1",
                        "drawers": [
                            {
                                "id": "dr-1",
                                "boxes": [
                                    {
                                        "id": "bx-1",
                                        "rows": 2,
                                        "cols": 2,
                                        "positions": [
                                            {"row": 0, "col": 1, "label": "01", "occupied": True, "sampleId": "b-zp-1"},
                                            {"row": 0, "col": 2, "label": "02", "occupied": False},
                                            {"row": 1, "col": 1, "label": "03", "occupied": False},
                                            {"row": 1, "col": 2, "label": "04", "occupied": False},
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
        ensure_ascii=False,
    )

    db = _InMemoryPullTiDB("bacterial", server_now="2026-12-08 01:00:00.000")
    db.seed_row(
        "freezers",
        {
            "id": "frz-1",
            "name": "A1",
            "model": "MDF",
            "location": "Lab1",
            "structure_json": compact_freezer_structure_json(raw_freezer_struct),
            "sync_version": 3,
            "updated_at": "2026-12-07 10:00:00.000",
        },
    )
    _seed_sample_row(
        db,
        target="bacterial",
        sample_id="b-zp-1",
        sample_code="QDBA0001",
        updated_at="2026-12-07 10:00:01.000",
        sync_version=4,
    )
    for slot_num in (1, 2, 3):
        db.seed_row(
            "sample_slot_occupancies",
            {
                "id": make_slot_occupancy_id("b-zp-1", "QDBA-AA", slot_num),
                "sample_id": "b-zp-1",
                "sample_code": "QDBA0001",
                "box_id": "QDBA-AA",
                "slot_number": slot_num,
                "sync_version": 4,
                "updated_at": "2026-12-07 10:00:01.000",
            },
        )
    db.seed_row(
        "bacterial_sequences",
        {
            "id": "seq-wgs-1",
            "sample_id": "b-zp-1",
            "sample_code": "QDBA0001",
            "seq_type": "WGS",
            "title": "wgs",
            "sequence_text": None,
            "seq_len": len(local_wgs),
            "gc_content": 50.0,
            "seq_sha256": "abc123",
            "storage_uri": "r2://biobank/wgs/QDBA0001.fna",
            "metadata_json": None,
            "sync_version": 2,
            "added_at": "2026-12-01",
            "updated_at": "2026-12-07 10:00:02.000",
        },
    )

    res = pull_cloud_to_local(
        "bacterial",
        target_mode="production",
        strain_db_path=strain_file,
        sequences_db_path=seq_file,
        connection_factory=db.connection_factory,
    )
    assert res["ok"] is True

    # 1) freezers 无损还原完整 4 孔，且保留本地 WGS 正文
    bconn = sqlite3.connect(strain_file)
    assert bconn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0] == 0
    frz_struct = json.loads(bconn.execute("SELECT structure FROM freezers WHERE id='frz-1'").fetchone()[0])
    assert frz_struct == json.loads(raw_freezer_struct)
    bconn.close()

    sconn = sqlite3.connect(seq_file)
    assert sconn.execute("SELECT sequence FROM sequences WHERE id='seq-wgs-1'").fetchone()[0] == local_wgs
    sconn.close()

    # 2) 0 乒乓：立即扫描本地存量，应入队 0 条
    snap_zero = outbox_store.enqueue_local_snapshot(
        "bacterial", strain_db_path=strain_file, sequences_db_path=seq_file
    )
    assert snap_zero["enqueued_count"] == 0

    # 3) 人为修改已拉回样本后再次扫描，仅入队 1 条且 base_sync_version == 4
    bconn = sqlite3.connect(strain_file)
    bconn.execute("UPDATE records SET species = 'Vibrio parahaemolyticus' WHERE id = 'b-zp-1'")
    bconn.commit()
    bconn.close()

    snap_one = outbox_store.enqueue_local_snapshot(
        "bacterial", strain_db_path=strain_file, sequences_db_path=seq_file
    )
    assert snap_one["enqueued_count"] == 1
    folded = outbox_store.fold_pending_outbox("bacterial", db_path=strain_file)
    assert len(folded) == 1
    assert folded[0]["entity_id"] == "b-zp-1"
    assert folded[0]["base_sync_version"] == 4


def test_shadow_mode_isolation_and_compare_shadow_with_local(tmp_path: Path) -> None:
    """shadow 模式绝不触碰生产库，且 compare_shadow_with_local 能精确核对差异。"""
    import sqlite3

    from src.backend.services.cloud_db.local_applier import (
        compare_shadow_with_local,
        ensure_local_biobank_schema,
    )
    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    prod_strain = tmp_path / "prod_strain.db"
    prod_seq = tmp_path / "prod_seq.db"
    ensure_local_biobank_schema(prod_strain, prod_seq)

    shadow_strain = tmp_path / "shadow_strain.db"
    shadow_seq = tmp_path / "shadow_seq.db"

    db = _InMemoryPullTiDB("bacterial", server_now="2026-12-08 01:00:00.000")
    _seed_sample_row(
        db,
        target="bacterial",
        sample_id="b-sh-1",
        sample_code="QDBA0001",
        updated_at="2026-12-07 10:00:00.000",
    )

    res = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        strain_db_path=shadow_strain,
        sequences_db_path=shadow_seq,
        connection_factory=db.connection_factory,
    )
    assert res["ok"] is True
    assert res["target_mode"] == "shadow"

    # 生产库保持空，未受 shadow 拉取污染
    pconn = sqlite3.connect(prod_strain)
    assert pconn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    pconn.close()

    diff_cmp = compare_shadow_with_local(
        "bacterial",
        shadow_strain_db=shadow_strain,
        shadow_sequences_db=shadow_seq,
        prod_strain_db=prod_strain,
        prod_sequences_db=prod_seq,
    )
    assert diff_cmp["matched"] is False
    assert diff_cmp["tables"]["bacterial_samples"]["shadow_count"] == 1
    assert diff_cmp["tables"]["bacterial_samples"]["prod_count"] == 0

    # 将相同数据写入生产库后应匹配一致
    assert pull_cloud_to_local(
        "bacterial",
        target_mode="production",
        strain_db_path=prod_strain,
        sequences_db_path=prod_seq,
        connection_factory=db.connection_factory,
    )["ok"] is True

    same_cmp = compare_shadow_with_local(
        "bacterial",
        shadow_strain_db=shadow_strain,
        shadow_sequences_db=shadow_seq,
        prod_strain_db=prod_strain,
        prod_sequences_db=prod_seq,
    )
    assert same_cmp["matched"] is True


def test_pull_emits_progress_callbacks_and_segmented_reconnect(tmp_path: Path) -> None:
    """校验 progress_callback 按阶段触发（含异常隔离）与分段重连统计。"""
    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    db = _InMemoryPullTiDB("bacterial", server_now="2026-12-08 01:00:00.000")
    for idx in range(5):
        _seed_sample_row(
            db,
            target="bacterial",
            sample_id=f"seg-{idx}",
            sample_code=f"QDBA20{idx:02d}",
            updated_at=f"2026-12-07 10:00:0{idx}.000",
        )

    events: List[Dict[str, Any]] = []

    def _on_progress(payload: Dict[str, Any]) -> None:
        events.append(dict(payload))
        if len(events) == 2:
            raise RuntimeError("ws_closed")

    res = pull_cloud_to_local(
        "bacterial",
        target_mode="shadow",
        page_size=2,
        max_batches_per_conn=2,
        strain_db_path=tmp_path / "seg_strain.db",
        sequences_db_path=tmp_path / "seg_seq.db",
        connection_factory=db.connection_factory,
        progress_callback=_on_progress,
    )
    assert res["ok"] is True
    assert res["pulled_count"] == 5
    assert res["reconnect_count"] >= 1

    stages = [e["stage"] for e in events]
    assert stages[0] == "scanning"
    assert "pulling" in stages
    assert stages[-1] == "done"
    assert events[-1]["percent"] == 100
    assert events[-1]["pulled_count"] == 5


def test_pull_summary_probe_skips_empty_unchanged_and_missing_tables(tmp_path: Path) -> None:
    """启用表级聚合摘要预探时：缺失表安全跳过不报错、空表/未变动表 0 次分页 SELECT、且增量 0 拉取跳过哈希重算。"""
    from unittest.mock import patch
    from src.backend.services.cloud_db import local_applier
    from src.backend.services.cloud_db.pull_engine import pull_cloud_to_local

    db = _InMemoryPullTiDB("viral", server_now="2026-12-08 02:00:00.000")
    db.missing_tables.update({"matching_plates", "matching_plate_wells"})
    _seed_sample_row(
        db,
        target="viral",
        sample_id="v-fast-1",
        sample_code="HJPV0001",
        updated_at="2026-12-08 01:00:00.000",
    )

    strain_db = tmp_path / "fast_strain.db"
    seq_db = tmp_path / "fast_seq.db"

    res1 = pull_cloud_to_local(
        "viral",
        target_mode="shadow",
        use_table_summary_probe=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=db.connection_factory,
    )
    assert res1["ok"] is True
    assert res1["pulled_count"] == 1
    assert set(res1["missing_tables"]) == {"matching_plates", "matching_plate_wells"}
    assert "viral_samples" not in res1["skipped_tables"]
    assert "phage_host_assays" in res1["skipped_tables"]
    assert "elapsed_sec" in res1
    # 空表不应发出任何分页 SELECT
    page_selects = [s for s in db.executed_sqls if "ORDER BY `updated_at`" in s]
    assert len(page_selects) == 1
    assert "FROM `viral_samples`" in page_selects[0]

    # 第二次增量拉取（云端无任何更新，server_now 前进 10 分钟）：所有表均跳过，0 次分页查询且不触发本地全库哈希重算
    db.server_now = "2026-12-08 02:10:00.000"
    db.executed_sqls.clear()
    with patch.object(local_applier, "refresh_pulled_entity_hashes", wraps=local_applier.refresh_pulled_entity_hashes) as spy_hash:
        res2 = pull_cloud_to_local(
            "viral",
            target_mode="shadow",
            use_table_summary_probe=True,
            strain_db_path=strain_db,
            sequences_db_path=seq_db,
            connection_factory=db.connection_factory,
        )
    assert res2["ok"] is True
    assert res2["pulled_count"] == 0
    assert [s for s in db.executed_sqls if "ORDER BY `updated_at`" in s] == []
    assert spy_hash.call_count == 0


def test_pull_handles_missing_columns_and_decodes_compressed_page_in_order(tmp_path: Path) -> None:
    """云端旧表缺少新增列时自动过滤投影不报 1054，且整页压缩 BLOB 解压后严格按 (updated_at, pk) 排序。"""
    import struct
    import zlib
    from src.backend.services.cloud_db.pull_engine import (
        _decode_compressed_page_blob,
        pull_cloud_to_local,
    )

    db = _InMemoryPullTiDB("viral", server_now="2026-12-08 03:00:00.000")
    db.missing_columns["matching_panels"] = {"experiment_code", "dish_shape"}
    db.seed_row(
        "matching_panels",
        {
            "id": "pan-old-1",
            "name": "旧版配型面板",
            "assay_method": "spot",
            "default_metric": "lysis_score",
            "updated_at": "2026-12-08 02:30:00.000",
        },
    )

    res = pull_cloud_to_local(
        "viral",
        target_mode="shadow",
        use_table_summary_probe=True,
        strain_db_path=tmp_path / "col_strain.db",
        sequences_db_path=tmp_path / "col_seq.db",
        connection_factory=db.connection_factory,
    )
    assert res["ok"] is True
    assert res["pulled_count"] == 1
    assert "experiment_code" in res["missing_columns"].get("matching_panels", [])
    panel_sqls = [s for s in db.executed_sqls if "FROM `matching_panels`" in s and "ORDER BY" in s]
    assert panel_sqls and "`experiment_code`" not in panel_sqls[0]

    # 验证整页压缩解码与乱序行严格排序
    unsorted_rows = [
        {"id": "b", "updated_at": "2026-12-08 02:00:00.000"},
        {"id": "a", "updated_at": "2026-12-08 02:00:00.000"},
        {"id": "c", "updated_at": "2026-12-08 01:00:00.000"},
    ]
    raw_json = json.dumps(unsorted_rows).encode("utf-8")
    blob = struct.pack("<I", len(raw_json)) + zlib.compress(raw_json)
    decoded = _decode_compressed_page_blob(blob, "id")
    assert [r["id"] for r in decoded] == ["c", "a", "b"]
