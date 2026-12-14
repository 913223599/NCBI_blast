# -*- coding: utf-8 -*-
"""
TiDB 三级索引驱动对比引擎 (hash_diff_engine) 离线单测：
- L0 索引水位快筛：MAX(updated_at) + COUNT 未变时 0 行全表哈希扫描直接跳过；
- L1 时间索引增量窗口：水位推进时直接 WHERE updated_at >= last_ts 只扫变动行；
- L2/L3 主键有序区间 Range Scan：兜底全量对账按有序主键分位递归切分，L3 纯主键范围扫描只扫差异区间。
"""

from __future__ import annotations

import re
import sqlite3
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

pytestmark = pytest.mark.offline


def _crc32(text: str) -> int:
    return zlib.crc32(text.encode("utf-8")) & 0xFFFFFFFF


class _IndexAwareFakeCursor:
    """精确模拟 TiDB 的 L0 水位、L1 增量窗口、全表指纹、L2 有序区间聚合与 L3 主键 Range Scan。"""

    def __init__(self, db: "_IndexAwareFakeTiDB") -> None:
        self.db = db
        self._rows: List[Tuple[Any, ...]] = []
        self.description: List[Tuple[str, ...]] = []

    def __enter__(self) -> "_IndexAwareFakeCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    @staticmethod
    def _agg_rows(rows: Sequence[Dict[str, Any]], pk_col: str) -> Tuple[int, int, int, int, int]:
        act_cnt = del_cnt = act_ver_sum = act_xor = del_xor = 0
        for row in rows:
            eid = str(row[pk_col])
            ver = int(row.get("sync_version") or 1)
            crc = _crc32(f"{eid}|{ver}")
            if row.get("deleted_at") is not None:
                del_cnt += 1
                del_xor ^= crc
            else:
                act_cnt += 1
                act_ver_sum += ver
                act_xor ^= crc
        return act_cnt, del_cnt, act_ver_sum, act_xor, del_xor

    @staticmethod
    def _filter_pk_range(
        rows: Sequence[Dict[str, Any]],
        pk_col: str,
        low_pk: Optional[str],
        high_pk: Optional[str],
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for row in rows:
            val = str(row[pk_col])
            if low_pk is not None and val < low_pk:
                continue
            if high_pk is not None and val >= high_pk:
                continue
            out.append(row)
        return out

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> None:
        self.db.executed_sqls.append(sql)
        low = " ".join(sql.strip().split()).lower()

        if low == "show tables":
            self._rows = [(tbl,) for tbl in sorted(self.db.table_columns.keys())]
            self.description = [("Tables_in_db",)]
            return

        if "from information_schema.columns" in low:
            res: List[Tuple[Any, ...]] = []
            allowed = set(str(p) for p in params) if params else None
            for tbl, cols in self.db.table_columns.items():
                if allowed is not None and tbl not in allowed:
                    continue
                for col in cols:
                    res.append((tbl, col))
            self._rows = res
            self.description = [("TABLE_NAME",), ("COLUMN_NAME",)]
            return

        if "select current_timestamp" in low:
            self._rows = [("2026-12-14 09:30:00.000",)]
            self.description = [("ts",)]
            return

        # L0 水位快筛：SELECT 'tbl' AS table_name, (SELECT `updated_at` ... LIMIT 1), (SELECT COUNT(*) ...), UTC_TIMESTAMP(6)
        if "as max_updated_at" in low and "as total_cnt" in low and "bit_xor(" not in low:
            self.db.l0_queries += 1
            parts = re.split(r"\bUNION ALL\b", sql, flags=re.IGNORECASE)
            out: List[Tuple[Any, ...]] = []
            for part in parts:
                m_tbl = re.search(r"SELECT\s+'([^']+)'\s+AS\s+table_name", part, flags=re.IGNORECASE)
                assert m_tbl
                tbl = m_tbl.group(1)
                if tbl not in self.db.table_columns:
                    raise RuntimeError(f"1146: Table '{tbl}' doesn't exist")
                t_rows = list(self.db.tables.get(tbl, {}).values())
                max_ts = max((str(r.get("updated_at") or "") for r in t_rows), default=None)
                out.append((tbl, max_ts, len(t_rows), "2026-12-14 09:30:00.000"))
            self._rows = out
            self.description = [("table_name",), ("max_updated_at",), ("total_cnt",), ("server_now",)]
            return

        # 全表五元组聚合 UNION ALL（不含 GROUP BY）
        if "bit_xor(" in low and "group by" not in low:
            self.db.full_fp_queries += 1
            parts = re.split(r"\bUNION ALL\b", sql, flags=re.IGNORECASE)
            out = []
            for part in parts:
                m_tbl = re.search(r"FROM\s+`([^`]+)`", part, flags=re.IGNORECASE)
                m_pk = re.search(r"CONCAT\(`([^`]+)`", part, flags=re.IGNORECASE)
                assert m_tbl and m_pk
                tbl = m_tbl.group(1)
                pk_col = m_pk.group(1)
                t_rows = list(self.db.tables.get(tbl, {}).values())
                self.db.rows_scanned += len(t_rows)
                a_cnt, d_cnt, v_sum, a_xor, d_xor = self._agg_rows(t_rows, pk_col)
                out.append((tbl, a_cnt, d_cnt, v_sum, a_xor, d_xor))
            self._rows = out
            self.description = [
                ("table_name",),
                ("active_cnt",),
                ("deleted_cnt",),
                ("active_ver_sum",),
                ("active_xor_crc",),
                ("deleted_xor_crc",),
            ]
            return

        # L2 主键有序区间聚合：SELECT CASE WHEN `pk` < %s THEN 0 ... END AS range_id ... GROUP BY range_id
        if "bit_xor(" in low and "as range_id" in low and "group by" in low:
            self.db.l2_range_queries += 1
            m_tbl = re.search(r"FROM\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            m_pk = re.search(r"CONCAT\(`([^`]+)`", sql, flags=re.IGNORECASE)
            assert m_tbl and m_pk
            tbl = m_tbl.group(1)
            pk_col = m_pk.group(1)
            when_cnt = len(re.findall(r"WHEN\s+`[^`]+`\s*<\s*%s", sql, flags=re.IGNORECASE))
            splits = [str(x) for x in params[:when_cnt]]
            rem_params = list(params[when_cnt:])
            low_pk: Optional[str] = None
            high_pk: Optional[str] = None
            if f"`{pk_col}` >= %s".lower() in low and f"`{pk_col}` < %s".lower() in low.split("where", 1)[-1]:
                low_pk = str(rem_params[0])
                high_pk = str(rem_params[1])
            elif "where" in low and f"`{pk_col}` >= %s".lower() in low.split("where", 1)[-1]:
                low_pk = str(rem_params[0])
            elif "where" in low and f"`{pk_col}` < %s".lower() in low.split("where", 1)[-1]:
                high_pk = str(rem_params[0])

            scoped = self._filter_pk_range(list(self.db.tables.get(tbl, {}).values()), pk_col, low_pk, high_pk)
            self.db.rows_scanned += len(scoped)
            grouped: Dict[int, List[Dict[str, Any]]] = {}
            for row in scoped:
                val = str(row[pk_col])
                rid = when_cnt
                for idx, sp in enumerate(splits):
                    if val < sp:
                        rid = idx
                        break
                grouped.setdefault(rid, []).append(row)
            out = []
            for rid, grp in sorted(grouped.items()):
                a_cnt, d_cnt, v_sum, a_xor, d_xor = self._agg_rows(grp, pk_col)
                out.append((rid, a_cnt, d_cnt, v_sum, a_xor, d_xor))
            self._rows = out
            self.description = [
                ("range_id",),
                ("active_cnt",),
                ("deleted_cnt",),
                ("active_ver_sum",),
                ("active_xor_crc",),
                ("deleted_xor_crc",),
            ]
            return

        # L1 时间索引增量窗口：WHERE `updated_at` >= %s
        if "where `updated_at` >= %s" in low:
            self.db.l1_inc_queries += 1
            m_tbl = re.search(r"FROM\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            m_pk = re.search(r"SELECT\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            assert m_tbl and m_pk
            tbl = m_tbl.group(1)
            pk_col = m_pk.group(1)
            since_ts = str(params[0])
            limit_val = int(params[1]) if len(params) > 1 else 10000
            matched = [
                r for r in self.db.tables.get(tbl, {}).values() if str(r.get("updated_at") or "") >= since_ts
            ]
            matched.sort(key=lambda r: (str(r.get("updated_at") or ""), str(r[pk_col])))
            matched = matched[:limit_val]
            self.db.rows_scanned += len(matched)
            self._rows = [
                (r[pk_col], r.get("sync_version", 1), r.get("updated_at"), r.get("deleted_at"))
                for r in matched
            ]
            self.description = [(pk_col,), ("sync_version",), ("updated_at",), ("deleted_at",)]
            return

        # L3-a 主键范围元数据拉取（无 IN，纯主键 >= / < 范围或全表小表）
        if "sync_version" in low and "deleted_at" in low and " in (" not in low:
            self.db.l3_meta_queries += 1
            m_tbl = re.search(r"FROM\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            m_pk = re.search(r"SELECT\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            assert m_tbl and m_pk
            tbl = m_tbl.group(1)
            pk_col = m_pk.group(1)
            low_pk = high_pk = None
            if "where" in low:
                w_part = low.split("where", 1)[1]
                if f"`{pk_col}` >= %s" in w_part and f"`{pk_col}` < %s" in w_part:
                    low_pk, high_pk = str(params[0]), str(params[1])
                elif f"`{pk_col}` >= %s" in w_part:
                    low_pk = str(params[0])
                elif f"`{pk_col}` < %s" in w_part:
                    high_pk = str(params[0])
            scoped = self._filter_pk_range(list(self.db.tables.get(tbl, {}).values()), pk_col, low_pk, high_pk)
            self.db.rows_scanned += len(scoped)
            self.db.l3_meta_rows_scanned += len(scoped)
            self._rows = [
                (r[pk_col], r.get("sync_version", 1), r.get("updated_at"), r.get("deleted_at"))
                for r in scoped
            ]
            self.description = [(pk_col,), ("sync_version",), ("updated_at",), ("deleted_at",)]
            return

        # L3-b 按精确差异主键 IN (...) 拉取完整行
        if " where `" in low and " in (" in low:
            self.db.l3_row_queries += 1
            m_tbl = re.search(r"FROM\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            m_cols = re.search(r"SELECT\s+(.+?)\s+FROM\s+`", sql, flags=re.IGNORECASE)
            m_pk = re.search(r"WHERE\s+`([^`]+)`\s+IN\s*\(", sql, flags=re.IGNORECASE)
            assert m_tbl and m_cols and m_pk
            tbl = m_tbl.group(1)
            pk_col = m_pk.group(1)
            cols = [c.strip().strip("`") for c in m_cols.group(1).split(",")]
            wanted = {str(p) for p in params}
            out = []
            for row in self.db.tables.get(tbl, {}).values():
                if str(row[pk_col]) in wanted:
                    out.append(tuple(row.get(c) for c in cols))
            self.db.full_rows_fetched += len(out)
            self._rows = out
            self.description = [(c,) for c in cols]
            return

        raise AssertionError(f"Unexpected SQL in fake TiDB: {sql}")

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return self._rows[0] if self._rows else None


class _IndexAwareFakeConn:
    def __init__(self, db: "_IndexAwareFakeTiDB") -> None:
        self.db = db

    def cursor(self) -> _IndexAwareFakeCursor:
        return _IndexAwareFakeCursor(self.db)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


class _IndexAwareFakeTiDB:
    def __init__(self, profile_id: str) -> None:
        from src.backend.services.cloud_db import push_engine
        from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY, get_tables_for_profile

        self.profile_id = profile_id
        self.tables: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.table_columns: Dict[str, List[str]] = {}
        for spec in get_tables_for_profile(profile_id):
            if (profile_id, spec.name) not in SYNC_TABLE_REGISTRY:
                continue
            self.tables[spec.name] = {}
            self.table_columns[spec.name] = list(push_engine._build_select_columns(profile_id, spec.name))
        self.executed_sqls: List[str] = []
        self.l0_queries = 0
        self.l1_inc_queries = 0
        self.full_fp_queries = 0
        self.l2_range_queries = 0
        self.l3_meta_queries = 0
        self.l3_meta_rows_scanned = 0
        self.l3_row_queries = 0
        self.rows_scanned = 0
        self.full_rows_fetched = 0

    def reset_counters(self) -> None:
        self.executed_sqls.clear()
        self.l0_queries = 0
        self.l1_inc_queries = 0
        self.full_fp_queries = 0
        self.l2_range_queries = 0
        self.l3_meta_queries = 0
        self.l3_meta_rows_scanned = 0
        self.l3_row_queries = 0
        self.rows_scanned = 0
        self.full_rows_fetched = 0

    def seed(self, table_name: str, row: Dict[str, Any], pk_col: str = "id") -> None:
        self.tables[table_name][str(row[pk_col])] = dict(row)

    def connection_factory(self) -> _IndexAwareFakeConn:
        return _IndexAwareFakeConn(self)


def _seed_local_and_cloud_viral_assays(
    tmp_path: Path,
    count: int,
    *,
    base_ts: str = "2026-12-14 09:00:00.000",
) -> Tuple[Path, Path, _IndexAwareFakeTiDB]:
    from src.backend.services.cloud_db import local_applier, outbox_store, row_mapper

    strain_db = tmp_path / "strain.db"
    seq_db = tmp_path / "sequences.db"
    local_applier.ensure_local_biobank_schema(strain_db, seq_db)
    outbox_store.ensure_outbox_schema(strain_db)

    cloud_db = _IndexAwareFakeTiDB("viral")
    ver_entries: List[Dict[str, Any]] = []
    with sqlite3.connect(strain_db) as conn:
        for i in range(1, count + 1):
            ext_key = f"conn1::SMPS0001::SMBS{i:04d}"
            cloud_id = row_mapper.make_assay_id(ext_key)
            conn.execute(
                """
                INSERT INTO phage_host_assays (
                    id, phage_sample_id, phage_name, host_strain_id, host_name, host_species,
                    assay_type, lysis_score, spot_grade, replicate_index, assay_date,
                    external_row_key, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'spot', 3, '++', 1, '2026-12-14', ?, '2026-12-14', '2026-12-14')
                """,
                (f"local_a_{i}", "p1", "SMPS0001", f"h_{i}", f"SMBS{i:04d}", "Vibrio", ext_key),
            )
            cloud_db.seed(
                "phage_host_assays",
                {
                    "id": cloud_id,
                    "phage_sample_id": "p1",
                    "phage_code": "SMPS0001",
                    "phage_name": "SMPS0001",
                    "host_strain_id": f"h_{i}",
                    "host_strain_code": f"SMBS{i:04d}",
                    "host_name": f"SMBS{i:04d}",
                    "host_species": "Vibrio",
                    "assay_type": "spot",
                    "lysis_score": 3,
                    "spot_grade": "++",
                    "replicate_index": 1,
                    "assay_date": "2026-12-14",
                    "external_row_key": ext_key,
                    "is_verified": 1,
                    "sync_version": 1,
                    "created_at": base_ts,
                    "updated_at": base_ts,
                    "deleted_at": None,
                },
            )
            ver_entries.append(
                {
                    "entity_id": cloud_id,
                    "remote_sync_version": 1,
                    "remote_updated_at": base_ts,
                    "is_deleted": False,
                }
            )
        conn.commit()
    outbox_store.upsert_entity_versions_batch("viral", "phage_host_assays", ver_entries, db_path=strain_db)
    return strain_db, seq_db, cloud_db


def test_l0_watermark_fast_path_skips_all_table_scans_on_repeat(tmp_path: Path) -> None:
    """首次校验通过并落盘水位后，二次比对直接走 L0 索引水位快筛：0 行全表哈希扫描、0 行拉取。"""
    from src.backend.services.cloud_db.hash_diff_engine import compare_cloud_with_local_by_hash

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(tmp_path, 500)

    # 首次无水位：通过表级哈希核验一致并持久化水位
    res1 = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res1["ok"] is True
    assert res1["shadow_comparison"]["matched"] is True
    assert res1["pulled_count"] == 0
    assert cloud_db.l0_queries == 1
    assert cloud_db.full_fp_queries == 1
    assert cloud_db.full_rows_fetched == 0

    # 二次比对：水位未变，L0 直接跳过，0 全表哈希、0 分区、0 行扫描
    cloud_db.reset_counters()
    res2 = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res2["ok"] is True
    assert res2["shadow_comparison"]["matched"] is True
    assert res2["shadow_comparison"]["tables"]["phage_host_assays"]["compare_method"] == "watermark_fast_path"
    assert cloud_db.l0_queries == 1
    assert len(cloud_db.executed_sqls) == 1
    assert cloud_db.full_fp_queries == 0
    assert cloud_db.l1_inc_queries == 0
    assert cloud_db.l2_range_queries == 0
    assert cloud_db.rows_scanned == 0
    assert cloud_db.full_rows_fetched == 0


def test_l1_incremental_window_fetches_only_recent_changes_without_full_scan(tmp_path: Path) -> None:
    """已有核验水位时，云端仅新增 1 行 + 更新 1 行，应走 L1 时间索引增量窗口，只扫 2 行、不触发全表 L2 扫描。"""
    from src.backend.services.cloud_db import row_mapper
    from src.backend.services.cloud_db.hash_diff_engine import compare_cloud_with_local_by_hash

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(
        tmp_path, 800, base_ts="2026-12-14 09:00:00.000"
    )
    # 首次建立核验水位
    res1 = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res1["shadow_comparison"]["matched"] is True

    # 云端在 09:15:00 更新 1 行并新增 1 行
    target_id = row_mapper.make_assay_id("conn1::SMPS0001::SMBS0017")
    cloud_db.tables["phage_host_assays"][target_id]["sync_version"] = 2
    cloud_db.tables["phage_host_assays"][target_id]["lysis_score"] = 5
    cloud_db.tables["phage_host_assays"][target_id]["updated_at"] = "2026-12-14 09:15:00.000"

    extra_id = row_mapper.make_assay_id("conn1::SMPS0001::SMBS9999")
    cloud_db.seed(
        "phage_host_assays",
        {
            "id": extra_id,
            "phage_sample_id": "p1",
            "phage_code": "SMPS0001",
            "phage_name": "SMPS0001",
            "host_strain_id": "h_9999",
            "host_strain_code": "SMBS9999",
            "host_name": "SMBS9999",
            "host_species": "Vibrio",
            "assay_type": "spot",
            "lysis_score": 4,
            "spot_grade": "+++",
            "replicate_index": 1,
            "assay_date": "2026-12-14",
            "external_row_key": "conn1::SMPS0001::SMBS9999",
            "is_verified": 1,
            "sync_version": 1,
            "created_at": "2026-12-14 09:15:05.000",
            "updated_at": "2026-12-14 09:15:05.000",
            "deleted_at": None,
        },
    )

    cloud_db.reset_counters()
    res2 = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res2["ok"] is True
    assert res2["shadow_comparison"]["matched"] is False
    tbl = res2["shadow_comparison"]["tables"]["phage_host_assays"]
    assert tbl["compare_method"] == "incremental_window"
    assert tbl["shadow_count"] == 801
    assert tbl["prod_count"] == 800
    assert extra_id in tbl["cloud_only_ids"]
    assert target_id in tbl["version_drift_ids"]
    # 全程走索引增量：0 次全表哈希、0 次 L2 分区、扫描行数仅为 2 行（绝非 800 行）！
    assert cloud_db.l0_queries == 1
    assert cloud_db.l1_inc_queries == 1
    assert cloud_db.full_fp_queries == 0
    assert cloud_db.l2_range_queries == 0
    assert cloud_db.rows_scanned <= 2
    assert cloud_db.full_rows_fetched == 2


def test_l2_l3_ordered_pk_range_scan_limits_meta_scan_to_diff_range(tmp_path: Path) -> None:
    """无水位大表（1000 行）存在 1 行版本漂移时，L2 按有序主键切分定位差异区间，L3 纯主键范围扫描仅扫局部区间。"""
    from src.backend.services.cloud_db import row_mapper
    from src.backend.services.cloud_db.hash_diff_engine import compare_cloud_with_local_by_hash

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(tmp_path, 1000)
    target_id = row_mapper.make_assay_id("conn1::SMPS0001::SMBS0042")
    cloud_db.tables["phage_host_assays"][target_id]["sync_version"] = 2
    cloud_db.tables["phage_host_assays"][target_id]["lysis_score"] = 5

    res = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res["ok"] is True
    assert res["shadow_comparison"]["matched"] is False
    tbl = res["shadow_comparison"]["tables"]["phage_host_assays"]
    assert tbl["compare_method"] == "pk_range_hash"
    assert tbl["version_drift_ids"] == [target_id]
    assert cloud_db.l2_range_queries >= 1
    assert cloud_db.l3_meta_queries == 1
    # 1000 行表中 L3 主键 Range Scan 仅扫描单个有序区间（<= 400 行，而非全表 1000 行）
    assert 0 < cloud_db.l3_meta_rows_scanned <= 400
    assert cloud_db.full_rows_fetched == 1


def test_local_unpushed_row_breaks_l0_and_reports_local_only_id(tmp_path: Path) -> None:
    """本地新增未入账记录时，L0 水位不得误跳过，准确检出 local_only_ids。"""
    from src.backend.services.cloud_db import row_mapper
    from src.backend.services.cloud_db.hash_diff_engine import compare_cloud_with_local_by_hash

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(tmp_path, 300)
    res1 = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res1["shadow_comparison"]["matched"] is True

    # 本地直接插入一条尚未推送的测定记录
    local_extra_key = "conn1::SMPS0001::SMBS_LOCAL_ONLY"
    local_extra_cid = row_mapper.make_assay_id(local_extra_key)
    with sqlite3.connect(strain_db) as conn:
        conn.execute(
            """
            INSERT INTO phage_host_assays (
                id, phage_sample_id, phage_name, host_strain_id, host_name, host_species,
                assay_type, lysis_score, spot_grade, replicate_index, assay_date,
                external_row_key, created_at, updated_at
            )
            VALUES ('local_extra_1', 'p1', 'SMPS0001', 'h_x', 'SMBS_LOCAL_ONLY', 'Vibrio',
                    'spot', 2, '+', 1, '2026-12-14', ?, '2026-12-14', '2026-12-14')
            """,
            (local_extra_key,),
        )
        conn.commit()

    res2 = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res2["shadow_comparison"]["matched"] is False
    tbl = res2["shadow_comparison"]["tables"]["phage_host_assays"]
    assert local_extra_cid in tbl["local_only_ids"]
    assert tbl["prod_count"] == 301
    assert tbl["shadow_count"] == 300


def test_reconciler_uses_range_hash_and_watermark_fast_path(tmp_path: Path) -> None:
    """reconciler 首次走有序主键 Range Scan 精准自愈 1 条，二次直接 L0 水位 0 扫描通过。"""
    from src.backend.services.cloud_db import reconciler, row_mapper

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(tmp_path, 600)
    target_id = row_mapper.make_assay_id("conn1::SMPS0001::SMBS0042")
    cloud_db.tables["phage_host_assays"][target_id]["sync_version"] = 2
    cloud_db.tables["phage_host_assays"][target_id]["lysis_score"] = 5
    cloud_db.tables["phage_host_assays"][target_id]["updated_at"] = "2026-12-14 09:20:00.000"

    res1 = reconciler.run_hash_reconciliation(
        "viral",
        target_mode="production",
        auto_heal=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res1["ok"] is True
    assert res1["drift_count"] == 1
    assert res1["healed_count"] == 1
    assert cloud_db.full_rows_fetched == 1
    assert cloud_db.l3_meta_rows_scanned <= 400

    # 二次对账：水位已刷新，L0 直接 0 扫描通过
    cloud_db.reset_counters()
    res2 = reconciler.run_hash_reconciliation(
        "viral",
        target_mode="production",
        auto_heal=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res2["ok"] is True
    assert res2["drift_count"] == 0
    assert res2["healed_count"] == 0
    assert cloud_db.l0_queries == 1
    assert len(cloud_db.executed_sqls) == 1
    assert cloud_db.full_fp_queries == 0
    assert cloud_db.l2_range_queries == 0
    assert cloud_db.rows_scanned == 0
