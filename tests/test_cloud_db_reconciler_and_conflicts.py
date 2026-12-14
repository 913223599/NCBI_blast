# -*- coding: utf-8 -*-
"""Cloud DB Phase 2C 对账自愈（T03）、冲突人工处置与合库碰撞预检离线单元测试。"""

from __future__ import annotations

import json
import re
import sqlite3
import zlib
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from src.backend.services.cloud_db import local_applier, outbox_store, push_engine
from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY

pytestmark = pytest.mark.offline


class _InMemoryCloudTiDB:
    """支持 Phase 2C 扫描、定点 IN 补拉、单行只读查询与可选推送写入的云库模拟器。"""

    def __init__(
        self,
        profile_id: str = "bacterial",
        *,
        server_now: str = "2026-12-08 02:00:00.000",
        allow_writes: bool = False,
    ) -> None:
        self.profile_id = profile_id
        self.server_now = server_now
        self.allow_writes = allow_writes
        self.tables: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.executed_sqls: List[str] = []
        self.executed_queries: List[Tuple[str, Tuple[Any, ...]]] = []
        self.open_count = 0
        self.close_count = 0

    def seed_row(self, table_name: str, row: Dict[str, Any]) -> None:
        spec = SYNC_TABLE_REGISTRY[(self.profile_id, table_name)]
        pk_col = str(spec["pk_col"])
        stored = dict(row)
        stored.setdefault("sync_version", 1)
        stored.setdefault("created_at", stored.get("updated_at") or "2026-12-08 00:00:00.000")
        stored.setdefault("updated_at", "2026-12-08 00:00:00.000")
        stored.setdefault("deleted_at", None)
        if table_name in ("bacterial_samples", "viral_samples"):
            if stored.get("deleted_at") is None:
                stored["active_sample_code"] = stored.get("sample_code")
            else:
                stored["active_sample_code"] = None
        self.tables.setdefault(table_name, {})[str(stored[pk_col])] = stored

    def connection_factory(self) -> "_MockCloudConnection":
        self.open_count += 1
        return _MockCloudConnection(self)


class _MockCloudCursor:
    def __init__(self, db: _InMemoryCloudTiDB) -> None:
        self._db = db
        self._rows: List[Tuple[Any, ...]] = []
        self.description: Optional[List[Tuple[Any, ...]]] = None
        self.rowcount: int = 0

    def __enter__(self) -> "_MockCloudCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        args: Tuple[Any, ...] = tuple(params) if params is not None else ()
        stripped = sql.strip()
        self._db.executed_sqls.append(stripped)
        self._db.executed_queries.append((stripped, args))
        upper = stripped.upper()
        self.rowcount = 0

        if upper.startswith("USE "):
            self._rows = []
            self.description = None
            return

        if upper.startswith("UPDATE "):
            assert self._db.allow_writes, f"只读测试禁止 UPDATE 语句: {stripped}"
            self._handle_update(stripped, args)
            return

        if upper.startswith("INSERT "):
            assert self._db.allow_writes, f"只读测试禁止 INSERT 语句: {stripped}"
            self.rowcount = 1
            return

        if upper.startswith("SHOW TABLES"):
            tbls = sorted(tbl for (prof, tbl) in SYNC_TABLE_REGISTRY if prof == self._db.profile_id)
            self._rows = [(t,) for t in tbls]
            self.description = [("Tables_in_db",)]
            return

        assert upper.startswith("SELECT "), f"只读云库仅允许 SELECT 语句: {stripped}"

        if "CURRENT_TIMESTAMP(3)" in upper:
            self._rows = [(self._db.server_now,)]
            self.description = [("server_now",)]
            return

        if "FROM INFORMATION_SCHEMA.COLUMNS" in upper:
            allowed = {str(a) for a in args} if args else None
            out_cols: List[Tuple[Any, ...]] = []
            for prof, tbl in sorted(SYNC_TABLE_REGISTRY):
                if prof != self._db.profile_id:
                    continue
                if allowed is not None and tbl not in allowed:
                    continue
                for col in push_engine._build_select_columns(prof, tbl):
                    out_cols.append((tbl, col))
            self._rows = out_cols
            self.description = [("TABLE_NAME",), ("COLUMN_NAME",)]
            return

        if "AS MAX_UPDATED_AT" in upper and "AS TOTAL_CNT" in upper and "BIT_XOR(" not in upper:
            parts = re.split(r"\bUNION ALL\b", stripped, flags=re.IGNORECASE)
            out_wm: List[Tuple[Any, ...]] = []
            for part in parts:
                m_tbl = re.search(r"SELECT\s+'([^']+)'\s+AS\s+table_name", part, flags=re.IGNORECASE)
                assert m_tbl
                tname = m_tbl.group(1)
                t_rows = list(self._db.tables.get(tname, {}).values())
                max_ts = max((str(r.get("updated_at") or "") for r in t_rows), default=None)
                out_wm.append((tname, max_ts, len(t_rows), self._db.server_now))
            self._rows = out_wm
            self.description = [("table_name",), ("max_updated_at",), ("total_cnt",), ("server_now",)]
            return

        if "BIT_XOR(" in upper and "GROUP BY" not in upper:
            parts = re.split(r"\bUNION ALL\b", stripped, flags=re.IGNORECASE)
            out_fp: List[Tuple[Any, ...]] = []
            for part in parts:
                m_tbl = re.search(r"FROM\s+`([^`]+)`", part, flags=re.IGNORECASE)
                m_pk = re.search(r"CONCAT\(`([^`]+)`", part, flags=re.IGNORECASE)
                assert m_tbl and m_pk
                tname = m_tbl.group(1)
                pk_col = m_pk.group(1)
                t_rows = list(self._db.tables.get(tname, {}).values())
                act_cnt = del_cnt = ver_sum = act_xor = del_xor = 0
                for row in t_rows:
                    ver = max(1, int(row.get("sync_version") or 1))
                    crc = zlib.crc32(f"{row[pk_col]}|{ver}".encode("utf-8")) & 0xFFFFFFFF
                    if row.get("deleted_at") is not None:
                        del_cnt += 1
                        del_xor ^= crc
                    else:
                        act_cnt += 1
                        ver_sum += ver
                        act_xor ^= crc
                out_fp.append((tname, act_cnt, del_cnt, ver_sum, act_xor, del_xor))
            self._rows = out_fp
            self.description = [
                ("table_name",),
                ("active_cnt",),
                ("deleted_cnt",),
                ("active_ver_sum",),
                ("active_xor_crc",),
                ("deleted_xor_crc",),
            ]
            return

        if "WHERE `UPDATED_AT` >=" in upper and "ORDER BY `UPDATED_AT` ASC LIMIT" in upper:
            m_inc = re.search(r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`", stripped, re.IGNORECASE | re.DOTALL)
            assert m_inc
            cols = [c.strip().strip("`") for c in m_inc.group(1).split(",")]
            tname = m_inc.group(2)
            since = str(args[0])
            limit = int(args[1])
            matched = [
                r for r in self._db.tables.get(tname, {}).values()
                if str(r.get("updated_at") or "") >= since
            ]
            matched.sort(key=lambda r: (str(r.get("updated_at") or ""), str(r.get(cols[0]) or "")))
            self._rows = [tuple(r.get(c) for c in cols) for r in matched[:limit]]
            self.description = [(c,) for c in cols]
            return

        self._handle_select(stripped, args)

    def _handle_select(self, sql: str, args: Tuple[Any, ...]) -> None:
        # 1. 批前预检 WHERE `pk` IN (...) OR `sec` IN (...)
        m_prefetch = re.search(
            r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`\s+WHERE\s+(.+)$",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        if m_prefetch and " IN (" in m_prefetch.group(3).upper() and " OR " in m_prefetch.group(3).upper():
            cols = [c.strip().strip("`") for c in m_prefetch.group(1).split(",")]
            table_name = m_prefetch.group(2)
            rows = list(self._db.tables.get(table_name, {}).values())
            arg_set = {str(a) for a in args}
            matched = [
                r for r in rows if any(str(r.get(c) or "") in arg_set for c in cols)
            ]
            self.description = [(c,) for c in cols]
            self._rows = [tuple(r.get(c) for c in cols) for r in matched]
            return

        # 2. WHERE `<pk>` IN (...)
        m_in = re.search(
            r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`\s+WHERE\s+`([^`]+)`\s+IN\s*\(([^)]+)\)\s*$",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        if m_in:
            cols = [c.strip().strip("`") for c in m_in.group(1).split(",")]
            table_name = m_in.group(2)
            pk_col = m_in.group(3)
            target_pks = {str(a) for a in args}
            rows = [
                r
                for r in self._db.tables.get(table_name, {}).values()
                if str(r.get(pk_col) or "") in target_pks
            ]
            rows.sort(key=lambda r: str(r.get(pk_col) or ""))
            self.description = [(c,) for c in cols]
            self._rows = [tuple(r.get(c) for c in cols) for r in rows]
            return

        # 3. 单行等值查询 WHERE `<col>` = %s
        m_eq = re.search(
            r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`\s+WHERE\s+`([^`]+)`\s*=\s*%s",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        if m_eq:
            cols = [c.strip().strip("`") for c in m_eq.group(1).split(",")]
            table_name = m_eq.group(2)
            filter_col = m_eq.group(3)
            target_val = str(args[0]) if args else ""
            matched = [
                r
                for r in self._db.tables.get(table_name, {}).values()
                if str(r.get(filter_col) or "") == target_val
            ]
            self.description = [(c,) for c in cols]
            self._rows = [tuple(r.get(c) for c in cols) for r in matched]
            return

        # 4. 分段轻量全表扫描 ORDER BY `<pk>` ASC LIMIT %s
        m_scan = re.search(
            r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`(?:\s+WHERE\s+`([^`]+)`\s*>\s*%s)?\s+ORDER\s+BY\s+`([^`]+)`\s+ASC\s+LIMIT\s+%s",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        if m_scan:
            cols = [c.strip().strip("`") for c in m_scan.group(1).split(",")]
            table_name = m_scan.group(2)
            where_pk = m_scan.group(3)
            order_pk = m_scan.group(4)
            rows = list(self._db.tables.get(table_name, {}).values())
            if where_pk:
                last_pk = str(args[0])
                limit = int(args[1])
                filtered = [r for r in rows if str(r.get(where_pk) or "") > last_pk]
            else:
                limit = int(args[0])
                filtered = rows
            filtered.sort(key=lambda r: str(r.get(order_pk) or ""))
            page_rows = filtered[:limit]
            self.description = [(c,) for c in cols]
            self._rows = [tuple(r.get(c) for c in cols) for r in page_rows]
            return

        # 4b. L3-a 主键范围扫描 WHERE `<pk>` >= %s / `<pk>` < %s
        m_range = re.search(
            r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`\s+WHERE\s+(.+)$",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        if m_range and (">=" in m_range.group(3) or "< %s" in m_range.group(3)):
            cols = [c.strip().strip("`") for c in m_range.group(1).split(",")]
            table_name = m_range.group(2)
            where_part = m_range.group(3)
            m_col = re.search(r"`([^`]+)`", where_part)
            assert m_col
            pk_col = m_col.group(1)
            idx_a = 0
            low_pk: Optional[str] = None
            high_pk: Optional[str] = None
            if ">=" in where_part:
                low_pk = str(args[idx_a])
                idx_a += 1
            if "< %s" in where_part:
                high_pk = str(args[idx_a])
            matched = []
            for r in self._db.tables.get(table_name, {}).values():
                v = str(r.get(pk_col) or "")
                if low_pk is not None and v < low_pk:
                    continue
                if high_pk is not None and v >= high_pk:
                    continue
                matched.append(r)
            self.description = [(c,) for c in cols]
            self._rows = [tuple(r.get(c) for c in cols) for r in matched]
            return

        # 5. 无 WHERE 全表只读 SELECT
        m_all = re.search(
            r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`\s*$",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        assert m_all, f"测试模拟器不支持的 SELECT SQL: {sql}"
        cols = [c.strip().strip("`") for c in m_all.group(1).split(",")]
        table_name = m_all.group(2)
        rows = list(self._db.tables.get(table_name, {}).values())
        self.description = [(c,) for c in cols]
        self._rows = [tuple(r.get(c) for c in cols) for r in rows]

    def _handle_update(self, sql: str, args: Tuple[Any, ...]) -> None:
        m = re.search(
            r"UPDATE\s+`([^`]+)`\s+SET\s+(.+?)\s+WHERE\s+`([^`]+)`\s*=\s*%s\s+AND\s+`sync_version`\s*=\s*%s",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        assert m, f"不支持的 UPDATE SQL: {sql}"
        table_name = m.group(1)
        set_part = m.group(2)
        _pk_col = m.group(3)
        pk_val = str(args[-2])
        expected_ver = int(args[-1])
        row = self._db.tables.get(table_name, {}).get(pk_val)
        if row is None or int(row.get("sync_version") or 1) != expected_ver:
            self.rowcount = 0
            return
        set_cols: List[str] = []
        for seg in set_part.split(","):
            if "=%s" in seg.replace(" ", ""):
                col_match = re.search(r"`([^`]+)`", seg)
                if col_match:
                    set_cols.append(col_match.group(1))
        for idx, col_name in enumerate(set_cols):
            row[col_name] = args[idx]
        row["sync_version"] = expected_ver + 1
        row["updated_at"] = self._db.server_now
        self.rowcount = 1

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return self._rows[0] if self._rows else None


class _MockCloudConnection:
    def __init__(self, db: _InMemoryCloudTiDB) -> None:
        self._db = db

    def cursor(self) -> _MockCloudCursor:
        return _MockCloudCursor(self._db)

    def autocommit(self, _flag: bool) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        self._db.close_count += 1


def _sample_row_payload(
    *,
    sample_id: str,
    sample_code: str,
    name: str = "大肠杆菌测试株",
    updated_at: str = "2026-12-08 01:00:00.000",
    sync_version: int = 1,
    deleted_at: Optional[str] = None,
) -> Dict[str, Any]:
    meta = {
        "originalCode": f"ORIG-{sample_code}",
        "storageDate": "2026-12-01",
        "sourceChannel": "lab_isolate",
        "tubeSlots": ["1"],
        "remoteRecordId": f"rec_{sample_code}",
        "sourceSheet": "QDBA",
        "remoteSheet": "QDBA",
        "remoteRow": 5,
    }
    return {
        "id": sample_id,
        "sample_code": sample_code,
        "code_source": "-",
        "code_category": "B",
        "code_genus": "ES",
        "code_species": "CO",
        "code_passage": None,
        "code_serial": int(sample_code[-4:]) if sample_code[-4:].isdigit() else 1,
        "name": name,
        "accession": "ACC001",
        "species": "Escherichia coli",
        "original_code": f"ORIG-{sample_code}",
        "sample_type": "Bacteria",
        "sequence_type": "16S",
        "source": "Soil",
        "host": "",
        "country": "China",
        "collection_date": "2026-12-01",
        "freezer_id": None,
        "shelf_id": None,
        "cabinet_id": None,
        "drawer_id": None,
        "box_id": "",
        "position": "",
        "slot_start": None,
        "slot_end": None,
        "slot_count": 0,
        "remote_record_id": f"rec_{sample_code}",
        "source_sheet": "QDBA",
        "remote_sheet": "QDBA",
        "remote_excel_row": 5,
        "storage_date": "2026-12-01",
        "source_channel": "lab_isolate",
        "extra_meta_json": json.dumps(meta, ensure_ascii=False),
        "added_at": "2026-12-08 00:00:00.000",
        "sync_version": sync_version,
        "created_at": "2026-12-08 00:00:00.000",
        "updated_at": updated_at,
        "deleted_at": deleted_at,
    }


def _seed_local_sample_and_baseline(
    strain_db: Path,
    seq_db: Path,
    *,
    profile_id: str,
    table_name: str,
    cloud_row: Dict[str, Any],
) -> None:
    local_applier.ensure_local_biobank_schema(strain_db, seq_db)
    with closing(sqlite3.connect(strain_db)) as s_conn, closing(sqlite3.connect(seq_db)) as q_conn:
        local_applier.apply_pulled_page_in_tx(
            s_conn,
            q_conn,
            db_target=profile_id,
            table_name=table_name,
            rows=[cloud_row],
        )
        q_conn.commit()
        s_conn.commit()
    local_applier.refresh_pulled_entity_hashes(
        profile_id,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        outbox_db_path=strain_db,
    )


def test_reconciler_t03_delayed_commit_heals_with_zero_pingpong(tmp_path: Path) -> None:
    """T03：验证全量轻量扫描识别 3 类偏差、分批定点补拉自愈、持久化摘要与 0 乒乓。"""
    from src.backend.services.cloud_db.reconciler import run_hash_reconciliation

    strain_db = tmp_path / "shadow_strain.db"
    seq_db = tmp_path / "shadow_sequences.db"

    # 本地已有基线：s_same（完全一致）、s_stale（本地 version=1）、s_del（本地未删）
    row_same = _sample_row_payload(
        sample_id="b_same",
        sample_code="QDBA0001",
        updated_at="2026-12-08 00:10:00.000",
        sync_version=1,
    )
    row_stale_local = _sample_row_payload(
        sample_id="b_stale",
        sample_code="QDBA0002",
        name="旧名称",
        updated_at="2026-12-08 00:10:00.000",
        sync_version=1,
    )
    row_del_local = _sample_row_payload(
        sample_id="b_del",
        sample_code="QDBA0003",
        updated_at="2026-12-08 00:10:00.000",
        sync_version=1,
    )

    for r in (row_same, row_stale_local, row_del_local):
        _seed_local_sample_and_baseline(
            strain_db,
            seq_db,
            profile_id="bacterial",
            table_name="bacterial_samples",
            cloud_row=r,
        )

    # 云端模拟：
    # 1. b_same 一致；
    # 2. b_stale 升级到 sync_version=3（滞后更新）；
    # 3. b_del 已软删；
    # 4. b_missing 为延迟提交（updated_at 早于常规增量窗口但本地没有）。
    cloud_db = _InMemoryCloudTiDB("bacterial", allow_writes=False)
    cloud_db.seed_row("bacterial_samples", row_same)
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(
            sample_id="b_stale",
            sample_code="QDBA0002",
            name="云端最新名称",
            updated_at="2026-12-08 01:30:00.000",
            sync_version=3,
        ),
    )
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(
            sample_id="b_del",
            sample_code="QDBA0003",
            updated_at="2026-12-08 01:40:00.000",
            sync_version=2,
            deleted_at="2026-12-08 01:40:00.000",
        ),
    )
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(
            sample_id="b_missing",
            sample_code="QDBA0004",
            name="延迟提交漏拉样本",
            updated_at="2026-12-08 00:01:00.000",
            sync_version=1,
        ),
    )

    # 先执行 auto_heal=False，验证只扫描不修改本地表、不触发 IN 补拉
    dry_res = run_hash_reconciliation(
        "bacterial",
        target_mode="shadow",
        auto_heal=False,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert dry_res["success"] is True
    assert dry_res["drift_count"] == 3
    assert dry_res["healed_count"] == 0
    assert not any(" IN (" in sql.upper() for sql in cloud_db.executed_sqls)
    # 扫描 SQL 绝不能拉取大字段 extra_meta_json / structure_json / sequence_text
    for sql in cloud_db.executed_sqls:
        assert "extra_meta_json" not in sql
        assert "structure_json" not in sql
        assert "sequence_text" not in sql

    cloud_db.executed_sqls.clear()

    # 执行 auto_heal=True 定点补拉自愈
    heal_res = run_hash_reconciliation(
        "bacterial",
        target_mode="shadow",
        auto_heal=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert heal_res["success"] is True
    assert heal_res["profile_id"] == "bacterial"
    assert heal_res["target_mode"] == "shadow"
    assert heal_res["total_cloud_rows"] == 3
    assert heal_res["drift_count"] == 3
    assert heal_res["healed_count"] == 3
    assert heal_res["checked_at"]

    digest_info = heal_res["table_digests"]["bacterial_samples"]
    assert digest_info["missing_local_ids"] == ["b_missing"]
    assert digest_info["stale_version_ids"] == ["b_stale"]
    assert digest_info["unpropagated_delete_ids"] == ["b_del"]

    # 验证本地 records 已修复
    with closing(sqlite3.connect(strain_db)) as conn:
        conn.row_factory = sqlite3.Row
        rows = {
            r["id"]: dict(r)
            for r in conn.execute("SELECT id, name, sample_code FROM records").fetchall()
        }
        assert set(rows.keys()) == {"b_same", "b_stale", "b_missing"}
        assert rows["b_stale"]["name"] == "云端最新名称"
        assert rows["b_missing"]["sample_code"] == "QDBA0004"

        # 0 乒乓检查：sync_outbox 必须为 0
        outbox_cnt = conn.execute("SELECT COUNT(*) FROM sync_outbox").fetchone()[0]
        assert outbox_cnt == 0

    # 对本地再做一次快照入队也必须 0 新增（payload_hash 已刷新）
    snap_res = outbox_store.enqueue_local_snapshot(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        db_path=strain_db,
    )
    assert snap_res["enqueued_count"] == 0

    # 验证摘要已持久化
    rec_status = outbox_store.get_reconcile_status(db_path=strain_db)
    assert rec_status["last_reconcile_summaries"]["bacterial"]["healed_count"] == 3

    # 二次对账应完全收敛（0 偏差）
    second_res = run_hash_reconciliation(
        "bacterial",
        target_mode="shadow",
        auto_heal=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert second_res["drift_count"] == 0
    assert second_res["healed_count"] == 0


def test_reconciler_chunked_in_query_over_100_rows(tmp_path: Path) -> None:
    """验证缺失主键超过 100 条时按 chunk_size=100 分片定点补拉。"""
    from src.backend.services.cloud_db.reconciler import run_hash_reconciliation

    strain_db = tmp_path / "shadow_strain.db"
    seq_db = tmp_path / "shadow_sequences.db"
    local_applier.ensure_local_biobank_schema(strain_db, seq_db)

    cloud_db = _InMemoryCloudTiDB("bacterial", allow_writes=False)
    for idx in range(105):
        cloud_db.seed_row(
            "bacterial_samples",
            _sample_row_payload(
                sample_id=f"b_{idx:03d}",
                sample_code=f"QDBA{idx + 1:04d}",
                updated_at="2026-12-08 01:00:00.000",
                sync_version=1,
            ),
        )

    res = run_hash_reconciliation(
        "bacterial",
        target_mode="shadow",
        auto_heal=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res["success"] is True
    assert res["drift_count"] == 105
    assert res["healed_count"] == 105

    in_queries = [
        args
        for sql, args in cloud_db.executed_queries
        if " IN (" in sql.upper() and "INFORMATION_SCHEMA" not in sql.upper()
    ]
    assert len(in_queries) == 2
    assert len(in_queries[0]) == 100
    assert len(in_queries[1]) == 5


def test_resolve_conflict_adopt_cloud_version_conflict(tmp_path: Path) -> None:
    """人工处置：保留云端版本（version_conflict）覆盖本地、清理 outbox 并标记 resolved。"""
    from src.backend.services.cloud_db.conflict_resolver import resolve_conflict

    strain_db = tmp_path / "prod_strain.db"
    seq_db = tmp_path / "prod_sequences.db"

    local_row = _sample_row_payload(
        sample_id="s_vc_1",
        sample_code="QDBA0101",
        name="本地冲突修改",
        sync_version=1,
    )
    _seed_local_sample_and_baseline(
        strain_db,
        seq_db,
        profile_id="bacterial",
        table_name="bacterial_samples",
        cloud_row=local_row,
    )

    change_id = outbox_store.enqueue_outbox_event(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="s_vc_1",
        operation="upsert",
        payload=local_row,
        base_sync_version=1,
        db_path=strain_db,
    )
    conflict_id = outbox_store.record_conflict(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="s_vc_1",
        conflict_type="version_conflict",
        message="版本冲突",
        local_sync_version=1,
        remote_sync_version=4,
        db_path=strain_db,
    )
    outbox_store.mark_outbox_items([change_id], "conflict", error_code="version_conflict", db_path=strain_db)

    cloud_db = _InMemoryCloudTiDB("bacterial", allow_writes=False)
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(
            sample_id="s_vc_1",
            sample_code="QDBA0101",
            name="云端权威版本",
            updated_at="2026-12-08 01:55:00.000",
            sync_version=4,
        ),
    )

    res = resolve_conflict(
        conflict_id,
        resolution="adopt_cloud",
        resolution_note="采用云端最新名称",
        target_mode="production",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res["success"] is True
    assert res["status"] == "resolved"

    with closing(sqlite3.connect(strain_db)) as conn:
        conn.row_factory = sqlite3.Row
        name = conn.execute("SELECT name FROM records WHERE id = 's_vc_1'").fetchone()[0]
        assert name == "云端权威版本"
        ob_status = conn.execute(
            "SELECT status FROM sync_outbox WHERE change_id = ?", (change_id,)
        ).fetchone()[0]
        assert ob_status == "pushed"
        ver = outbox_store.get_entity_remote_version(conn, "bacterial", "bacterial_samples", "s_vc_1")
        assert ver == 4

    c_after = outbox_store.get_conflict_by_id(conflict_id, db_path=strain_db)
    assert c_after is not None
    assert c_after["status"] == "resolved"
    assert "采用云端最新名称" in c_after["message"]


def test_resolve_conflict_adopt_cloud_unique_key_cleans_local_draft(tmp_path: Path) -> None:
    """人工处置：unique_key_conflict 保留云端时清理本地撞号草稿并同步云端正版。"""
    from src.backend.services.cloud_db.conflict_resolver import resolve_conflict

    strain_db = tmp_path / "prod_strain.db"
    seq_db = tmp_path / "prod_sequences.db"

    local_draft = _sample_row_payload(
        sample_id="local_draft_uuid",
        sample_code="QDBA0202",
        name="本地撞号草稿",
    )
    _seed_local_sample_and_baseline(
        strain_db,
        seq_db,
        profile_id="bacterial",
        table_name="bacterial_samples",
        cloud_row=local_draft,
    )
    change_id = outbox_store.enqueue_outbox_event(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="local_draft_uuid",
        operation="upsert",
        payload=local_draft,
        base_sync_version=1,
        db_path=strain_db,
    )
    conflict_id = outbox_store.record_conflict(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="local_draft_uuid",
        conflict_type="unique_key_conflict",
        message="样本编号 QDBA0202 撞号",
        local_sync_version=1,
        remote_sync_version=2,
        local_summary={"id": "local_draft_uuid", "sec_key": "QDBA0202"},
        remote_summary={"id": "cloud_real_uuid", "sec_key": "QDBA0202"},
        db_path=strain_db,
    )
    outbox_store.mark_outbox_items(
        [change_id], "conflict", error_code="unique_key_conflict", db_path=strain_db
    )

    cloud_db = _InMemoryCloudTiDB("bacterial", allow_writes=False)
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(
            sample_id="cloud_real_uuid",
            sample_code="QDBA0202",
            name="云端正版菌株",
            sync_version=2,
        ),
    )

    res = resolve_conflict(
        conflict_id,
        resolution="adopt_cloud",
        target_mode="production",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res["success"] is True
    assert res["status"] == "resolved"

    with closing(sqlite3.connect(strain_db)) as conn:
        ids = {
            r[0]
            for r in conn.execute("SELECT id FROM records").fetchall()
        }
        assert "local_draft_uuid" not in ids
        assert "cloud_real_uuid" in ids
        ob_status = conn.execute(
            "SELECT status FROM sync_outbox WHERE change_id = ?", (change_id,)
        ).fetchone()[0]
        assert ob_status == "pushed"


def test_resolve_conflict_force_local_and_security_blocks(tmp_path: Path) -> None:
    """人工处置：version_conflict 允许 force_local 重排并推送成功；高危冲突严禁强覆。"""
    from src.backend.services.cloud_db.conflict_resolver import resolve_conflict

    strain_db = tmp_path / "prod_strain.db"
    seq_db = tmp_path / "prod_sequences.db"

    local_row = _sample_row_payload(
        sample_id="s_fl_1",
        sample_code="QDBA0303",
        name="本地强覆新名称",
        sync_version=1,
    )
    _seed_local_sample_and_baseline(
        strain_db,
        seq_db,
        profile_id="bacterial",
        table_name="bacterial_samples",
        cloud_row=local_row,
    )

    # 1. 高危冲突禁止 force_local
    for blocked_type in ("unique_key_conflict", "temp_sample_code_blocked", "row_payload_too_large"):
        blocked_cid = outbox_store.record_conflict(
            db_target="bacterial",
            table_name="bacterial_samples",
            entity_id=f"blocked_{blocked_type}",
            conflict_type=blocked_type,
            message="禁止强覆测试",
            db_path=strain_db,
        )
        blocked_res = resolve_conflict(
            blocked_cid,
            resolution="force_local",
            target_mode="production",
            strain_db_path=strain_db,
            sequences_db_path=seq_db,
        )
        assert blocked_res["success"] is False
        assert blocked_res["error_code"] == "force_local_not_allowed"
        conflict_row = outbox_store.get_conflict_by_id(blocked_cid, db_path=strain_db)
        assert conflict_row is not None
        assert conflict_row["status"] == "open"

    # 2. version_conflict 允许 force_local
    change_id = outbox_store.enqueue_outbox_event(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="s_fl_1",
        operation="upsert",
        payload=local_row,
        base_sync_version=1,
        db_path=strain_db,
    )
    outbox_store.mark_outbox_items([change_id], "conflict", error_code="version_conflict", db_path=strain_db)
    vc_cid = outbox_store.record_conflict(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="s_fl_1",
        conflict_type="version_conflict",
        message="并发更新冲突",
        local_sync_version=1,
        remote_sync_version=4,
        db_path=strain_db,
    )

    cloud_db = _InMemoryCloudTiDB("bacterial", allow_writes=True)
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(
            sample_id="s_fl_1",
            sample_code="QDBA0303",
            name="云端旧版本",
            sync_version=4,
        ),
    )

    fl_res = resolve_conflict(
        vc_cid,
        resolution="force_local",
        resolution_note="人工核验后强覆云端",
        target_mode="production",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert fl_res["success"] is True
    assert fl_res["status"] == "resolved"
    assert fl_res["remote_sync_version"] == 4
    assert fl_res["requeued_outbox_count"] == 1

    with closing(sqlite3.connect(strain_db)) as conn:
        conn.row_factory = sqlite3.Row
        ob_row = conn.execute(
            "SELECT status, base_sync_version FROM sync_outbox WHERE change_id = ?",
            (change_id,),
        ).fetchone()
        assert ob_row["status"] == "pending"
        assert ob_row["base_sync_version"] == 4
        assert outbox_store.get_entity_remote_version(conn, "bacterial", "bacterial_samples", "s_fl_1") == 4

    # 3. 验证后续推送凭新 base_sync_version=4 成功通过乐观锁
    outbox_store.set_sync_enabled(True, db_path=strain_db)
    push_res = push_engine.push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        outbox_db_path=strain_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert push_res["success"] is True, f"push_res={push_res}"
    assert push_res["pushed_count"] == 1
    assert cloud_db.tables["bacterial_samples"]["s_fl_1"]["sync_version"] == 5
    assert cloud_db.tables["bacterial_samples"]["s_fl_1"]["name"] == "本地强覆新名称"


def test_resolve_conflict_dismiss_and_validation(tmp_path: Path) -> None:
    """人工处置：dismiss 离线归档与非法参数校验。"""
    from src.backend.services.cloud_db.conflict_resolver import resolve_conflict

    strain_db = tmp_path / "prod_strain.db"
    seq_db = tmp_path / "prod_sequences.db"
    local_applier.ensure_local_biobank_schema(strain_db, seq_db)

    cid = outbox_store.record_conflict(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="s_dis_1",
        conflict_type="version_conflict",
        message="待忽略冲突",
        db_path=strain_db,
    )

    bad_res = resolve_conflict(
        cid,
        resolution="unknown_action",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
    )
    assert bad_res["success"] is False
    assert bad_res["error_code"] == "invalid_resolution"

    missing_res = resolve_conflict(
        "cnf_not_exists",
        resolution="dismiss",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
    )
    assert missing_res["success"] is False
    assert missing_res["error_code"] == "conflict_not_found"

    dis_res = resolve_conflict(
        cid,
        resolution="dismiss",
        resolution_note="暂不处理",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
    )
    assert dis_res["success"] is True
    assert dis_res["status"] == "dismissed"

    again_res = resolve_conflict(
        cid,
        resolution="dismiss",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
    )
    assert again_res["success"] is False
    assert again_res["error_code"] == "conflict_already_handled"


def test_preflight_production_merge_variants(tmp_path: Path) -> None:
    """多主机首次切生产库预检：撞号拦截、双向合库、仅拉取与完全一致场景。"""
    from src.backend.services.cloud_db.conflict_resolver import preflight_production_merge

    strain_db = tmp_path / "prod_strain.db"
    seq_db = tmp_path / "prod_sequences.db"

    both_row = _sample_row_payload(sample_id="id_both", sample_code="QDBA0001")
    only_local_row = _sample_row_payload(sample_id="id_local", sample_code="QDBA0002")
    collide_local_row = _sample_row_payload(sample_id="id_local_clash", sample_code="QDBA0003")

    for r in (both_row, only_local_row, collide_local_row):
        _seed_local_sample_and_baseline(
            strain_db,
            seq_db,
            profile_id="bacterial",
            table_name="bacterial_samples",
            cloud_row=r,
        )

    cloud_db = _InMemoryCloudTiDB("bacterial", allow_writes=False)
    cloud_db.seed_row("bacterial_samples", both_row)
    cloud_db.seed_row("bacterial_samples", _sample_row_payload(sample_id="id_cloud", sample_code="QDBA0004"))
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(sample_id="id_cloud_clash", sample_code="QDBA0003", sync_version=2),
    )
    # 云端已软删但相同编号的墓碑行不应计入唯一键撞号
    cloud_db.seed_row(
        "bacterial_samples",
        _sample_row_payload(
            sample_id="id_deleted_same_code",
            sample_code="QDBA0002",
            deleted_at="2026-12-08 00:30:00.000",
        ),
    )

    clash_res = preflight_production_merge(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert clash_res["success"] is True
    assert clash_res["both_count"] == 1
    assert clash_res["only_local_count"] == 2
    assert clash_res["only_cloud_count"] == 2
    assert len(clash_res["same_code_diff_id_conflicts"]) == 1
    assert clash_res["same_code_diff_id_conflicts"][0]["sample_code"] == "QDBA0003"
    assert clash_res["recommended_action"] == "resolve_duplicate_codes_before_sync"

    # 去除撞号后，既有仅本地又有仅云端 -> push_first_then_pull
    cloud_db.tables["bacterial_samples"].pop("id_cloud_clash")
    merge_res = preflight_production_merge(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert merge_res["same_code_diff_id_conflicts"] == []
    assert merge_res["recommended_action"] == "push_first_then_pull"

    # 仅云端有新增 -> pull_only
    with closing(sqlite3.connect(strain_db)) as conn:
        conn.execute("DELETE FROM records WHERE id IN ('id_local', 'id_local_clash')")
        conn.commit()
    pull_res = preflight_production_merge(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert pull_res["only_local_count"] == 0
    assert pull_res["only_cloud_count"] == 1
    assert pull_res["recommended_action"] == "pull_only"

    # 完全一致 -> clean_match
    cloud_db.tables["bacterial_samples"].pop("id_cloud")
    clean_res = preflight_production_merge(
        "bacterial",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert clean_res["only_local_count"] == 0
    assert clean_res["only_cloud_count"] == 0
    assert clean_res["both_count"] == 1
    assert clean_res["recommended_action"] == "clean_match"


def test_reconciler_connection_retry_and_missing_local_db_preflight(tmp_path: Path) -> None:
    """验证对账断线自动重连一次成功、以及空本地库首次 preflight 返回 pull_only。"""
    from src.backend.services.cloud_db.conflict_resolver import preflight_production_merge
    from src.backend.services.cloud_db.reconciler import run_hash_reconciliation

    class _MockInterfaceError(Exception):
        def __init__(self) -> None:
            super().__init__(2006, "MySQL server has gone away")
            self.args = (2006, "MySQL server has gone away")

    strain_db = tmp_path / "viral_shadow_strain.db"
    seq_db = tmp_path / "viral_shadow_sequences.db"
    local_applier.ensure_local_biobank_schema(strain_db, seq_db)

    cloud_db = _InMemoryCloudTiDB("viral", allow_writes=False)
    v_row = _sample_row_payload(
        sample_id="v_001",
        sample_code="HJBVP0001",
        name="大肠杆菌噬菌体T4",
    )
    v_row["code_category"] = "P"
    v_row["sample_type"] = "Phage"
    cloud_db.seed_row("viral_samples", v_row)

    attempts = {"count": 0}
    orig_factory = cloud_db.connection_factory

    class _FlakyCursor(_MockCloudCursor):
        def execute(self, sql: str, params: Any = None) -> None:
            if "viral_samples" in sql and attempts["count"] == 0:
                attempts["count"] += 1
                raise _MockInterfaceError()
            super().execute(sql, params)

    class _FlakyConn(_MockCloudConnection):
        def cursor(self) -> _MockCloudCursor:
            return _FlakyCursor(self._db)

    def flaky_factory() -> _FlakyConn:
        orig_factory()
        return _FlakyConn(cloud_db)

    res = run_hash_reconciliation(
        "viral",
        target_mode="shadow",
        auto_heal=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=flaky_factory,
    )
    assert res["success"] is True
    assert res["reconnect_count"] == 1
    assert res["healed_count"] == 1

    # 本地库文件不存在时的 preflight 应正常扫描云端并给出 pull_only
    nonexistent_strain = tmp_path / "not_created_yet.db"
    nonexistent_seq = tmp_path / "not_created_seq.db"
    pre_res = preflight_production_merge(
        "viral",
        strain_db_path=nonexistent_strain,
        sequences_db_path=nonexistent_seq,
        connection_factory=cloud_db.connection_factory,
    )
    assert pre_res["success"] is True
    assert pre_res["local_sample_count"] == 0
    assert pre_res["cloud_active_sample_count"] == 1
    assert pre_res["only_cloud_count"] == 1
    assert pre_res["recommended_action"] == "pull_only"
