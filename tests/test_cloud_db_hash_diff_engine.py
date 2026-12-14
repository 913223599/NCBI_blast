# -*- coding: utf-8 -*-
"""
TiDB 分层哈希对比与分块按需拉取引擎 (hash_diff_engine) 离线单测。

覆盖：
1. L1 表级聚合哈希一致时 0 分块查询、0 行拉取直接判定通过；
2. 600 行大表仅 1 行版本漂移/缺失时，L2 仅命中 1 个差异桶、L3 仅拉取 1 条差异完整行；
3. 本地生产库存在未入账多余记录时，不被 L1 误判跳过，准确检出 local_only_ids；
4. reconciler 接入 L1/L2 分层哈希剪枝与定点自愈闭环。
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


class _HashCapableFakeCursor:
    """支持 information_schema、L1 UNION ALL 聚合、L2 GROUP BY 分桶、L3 分桶元数据与主键 IN 拉取的内存游标。"""

    def __init__(self, db: "_HashCapableFakeTiDB") -> None:
        self.db = db
        self._rows: List[Tuple[Any, ...]] = []
        self.description: List[Tuple[str, ...]] = []

    def __enter__(self) -> "_HashCapableFakeCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def _agg_rows(self, rows: Sequence[Dict[str, Any]], pk_col: str) -> Tuple[int, int, int, int, int]:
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

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> None:
        self.db.executed_sqls.append(sql)
        low = " ".join(sql.strip().split()).lower()

        if "from information_schema.columns" in low:
            res: List[Tuple[Any, ...]] = []
            for tbl, cols in self.db.table_columns.items():
                for col in cols:
                    res.append((tbl, col))
            self._rows = res
            self.description = [("TABLE_NAME",), ("COLUMN_NAME",)]
            return

        if "select current_timestamp" in low:
            self._rows = [("2026-12-14 09:30:00.000",)]
            self.description = [("ts",)]
            return

        # L1 表级聚合 UNION ALL
        if "bit_xor(" in low and "group by" not in low:
            self.db.l1_queries += 1
            parts = re.split(r"\bUNION ALL\b", sql, flags=re.IGNORECASE)
            out: List[Tuple[Any, ...]] = []
            for part in parts:
                m_tbl = re.search(r"FROM\s+`([^`]+)`", part, flags=re.IGNORECASE)
                m_pk = re.search(r"CONCAT\(`([^`]+)`", part, flags=re.IGNORECASE)
                assert m_tbl and m_pk
                tbl = m_tbl.group(1)
                pk_col = m_pk.group(1)
                a_cnt, d_cnt, v_sum, a_xor, d_xor = self._agg_rows(
                    list(self.db.tables.get(tbl, {}).values()), pk_col
                )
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

        # L2 分桶聚合 GROUP BY
        if "bit_xor(" in low and "group by" in low:
            self.db.l2_queries += 1
            m_tbl = re.search(r"FROM\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            m_pk = re.search(r"MOD\(CRC32\(`([^`]+)`\),\s*(\d+)\)", sql, flags=re.IGNORECASE)
            assert m_tbl and m_pk
            tbl = m_tbl.group(1)
            pk_col = m_pk.group(1)
            buckets = int(m_pk.group(2))
            grouped: Dict[int, List[Dict[str, Any]]] = {}
            for row in self.db.tables.get(tbl, {}).values():
                bid = _crc32(str(row[pk_col])) % buckets
                grouped.setdefault(bid, []).append(row)
            out = []
            for bid, grp in sorted(grouped.items()):
                a_cnt, d_cnt, v_sum, a_xor, d_xor = self._agg_rows(grp, pk_col)
                out.append((bid, a_cnt, d_cnt, v_sum, a_xor, d_xor))
            self._rows = out
            self.description = [
                ("bucket_id",),
                ("active_cnt",),
                ("deleted_cnt",),
                ("active_ver_sum",),
                ("active_xor_crc",),
                ("deleted_xor_crc",),
            ]
            return

        # L3 分桶元数据拉取 WHERE MOD(CRC32(pk), %s) IN (...)
        if "where mod(crc32(" in low:
            self.db.l3_meta_queries += 1
            m_tbl = re.search(r"FROM\s+`([^`]+)`", sql, flags=re.IGNORECASE)
            m_pk = re.search(r"MOD\(CRC32\(`([^`]+)`\)", sql, flags=re.IGNORECASE)
            assert m_tbl and m_pk
            tbl = m_tbl.group(1)
            pk_col = m_pk.group(1)
            buckets = int(params[0])
            target_bids = {int(x) for x in params[1:]}
            out = []
            for row in self.db.tables.get(tbl, {}).values():
                if (_crc32(str(row[pk_col])) % buckets) in target_bids:
                    out.append((row[pk_col], row.get("sync_version", 1), row.get("updated_at"), row.get("deleted_at")))
            self._rows = out
            self.description = [(pk_col,), ("sync_version",), ("updated_at",), ("deleted_at",)]
            return

        # L3 按主键 IN 拉取完整差异行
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


class _HashCapableFakeConn:
    def __init__(self, db: "_HashCapableFakeTiDB") -> None:
        self.db = db

    def cursor(self) -> _HashCapableFakeCursor:
        return _HashCapableFakeCursor(self.db)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


class _HashCapableFakeTiDB:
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
        self.l1_queries = 0
        self.l2_queries = 0
        self.l3_meta_queries = 0
        self.l3_row_queries = 0
        self.full_rows_fetched = 0

    def seed(self, table_name: str, row: Dict[str, Any], pk_col: str = "id") -> None:
        self.tables[table_name][str(row[pk_col])] = dict(row)

    def connection_factory(self) -> _HashCapableFakeConn:
        return _HashCapableFakeConn(self)


def _seed_local_and_cloud_viral_assays(
    tmp_path: Path,
    count: int,
) -> Tuple[Path, Path, _HashCapableFakeTiDB]:
    from src.backend.services.cloud_db import local_applier, outbox_store, row_mapper

    strain_db = tmp_path / "strain.db"
    seq_db = tmp_path / "sequences.db"
    local_applier.ensure_local_biobank_schema(strain_db, seq_db)
    outbox_store.ensure_outbox_schema(strain_db)

    cloud_db = _HashCapableFakeTiDB("viral")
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
                    "created_at": "2026-12-14 09:00:00.000",
                    "updated_at": "2026-12-14 09:00:00.000",
                    "deleted_at": None,
                },
            )
            ver_entries.append({"entity_id": cloud_id, "remote_sync_version": 1, "is_deleted": False})
        conn.commit()
    outbox_store.upsert_entity_versions_batch("viral", "phage_host_assays", ver_entries, db_path=strain_db)
    return strain_db, seq_db, cloud_db


def test_l1_table_hash_exact_match_fetches_zero_rows(tmp_path: Path) -> None:
    """全库表级哈希一致时，分层哈希对比仅发 1 次 L1 聚合查询，0 次 L2 分桶查询，0 行数据拉取。"""
    from src.backend.services.cloud_db.hash_diff_engine import compare_cloud_with_local_by_hash

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(tmp_path, 450)
    res = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )

    assert res["ok"] is True
    assert res["compare_mode"] == "hash_chunked"
    assert res["pulled_count"] == 0
    assert res["shadow_comparison"]["matched"] is True
    assert res["shadow_comparison"]["tables"]["phage_host_assays"]["shadow_count"] == 450
    assert res["shadow_comparison"]["tables"]["phage_host_assays"]["prod_count"] == 450
    assert res["shadow_comparison"]["tables"]["phage_host_assays"]["matched"] is True
    assert res["hash_stats"]["diff_tables"] == []
    assert res["hash_stats"]["fetched_rows"] == 0
    assert res["hash_stats"]["skipped_rows"] == 450
    assert cloud_db.l1_queries == 1
    assert cloud_db.l2_queries == 0
    assert cloud_db.l3_meta_queries == 0
    assert cloud_db.full_rows_fetched == 0


def test_l2_bucket_and_l3_chunked_fetch_pulls_only_diff_rows_in_large_table(tmp_path: Path) -> None:
    """600 行大表仅 1 行版本更新 + 1 行云端新增时，L2 精准定位差异分块，L3 仅拉取 2 行完整数据。"""
    from src.backend.services.cloud_db import row_mapper
    from src.backend.services.cloud_db.hash_diff_engine import compare_cloud_with_local_by_hash

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(tmp_path, 600)

    # 仅改云端第 17 行的版本号，并在云端额外新增 1 条第 999 号记录
    target_id = row_mapper.make_assay_id("conn1::SMPS0001::SMBS0017")
    cloud_db.tables["phage_host_assays"][target_id]["sync_version"] = 2
    cloud_db.tables["phage_host_assays"][target_id]["lysis_score"] = 5

    extra_id = row_mapper.make_assay_id("conn1::SMPS0001::SMBS0999")
    cloud_db.seed(
        "phage_host_assays",
        {
            "id": extra_id,
            "phage_sample_id": "p1",
            "phage_code": "SMPS0001",
            "phage_name": "SMPS0001",
            "host_strain_id": "h_999",
            "host_strain_code": "SMBS0999",
            "host_name": "SMBS0999",
            "host_species": "Vibrio",
            "assay_type": "spot",
            "lysis_score": 4,
            "spot_grade": "+++",
            "replicate_index": 1,
            "assay_date": "2026-12-14",
            "external_row_key": "conn1::SMPS0001::SMBS0999",
            "is_verified": 1,
            "sync_version": 1,
            "created_at": "2026-12-14 09:10:00.000",
            "updated_at": "2026-12-14 09:10:00.000",
            "deleted_at": None,
        },
    )

    res = compare_cloud_with_local_by_hash(
        "viral",
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )

    assert res["ok"] is True
    assert res["shadow_comparison"]["matched"] is False
    tbl_diff = res["shadow_comparison"]["tables"]["phage_host_assays"]
    assert tbl_diff["matched"] is False
    assert tbl_diff["shadow_count"] == 601
    assert tbl_diff["prod_count"] == 600
    assert extra_id in tbl_diff["cloud_only_ids"]
    assert target_id in tbl_diff["version_drift_ids"]
    # 601 行中仅拉回真正有差异的 2 条完整行！
    assert cloud_db.l1_queries == 1
    assert cloud_db.l2_queries == 1
    assert cloud_db.l3_meta_queries == 1
    assert cloud_db.full_rows_fetched == 2
    assert res["pulled_count"] == 2
    assert res["hash_stats"]["fetched_rows"] == 2
    assert res["hash_stats"]["diff_buckets"] <= 2


def test_reconciler_uses_l1_l2_hash_pruning_and_heals_only_diff_ids(tmp_path: Path) -> None:
    """run_hash_reconciliation 使用 L1/L2 分层哈希剪枝，仅对差异分块拉取元数据并定点补拉自愈。"""
    from src.backend.services.cloud_db import reconciler, row_mapper

    strain_db, seq_db, cloud_db = _seed_local_and_cloud_viral_assays(tmp_path, 450)
    target_id = row_mapper.make_assay_id("conn1::SMPS0001::SMBS0042")
    cloud_db.tables["phage_host_assays"][target_id]["sync_version"] = 2
    cloud_db.tables["phage_host_assays"][target_id]["lysis_score"] = 5

    res = reconciler.run_hash_reconciliation(
        "viral",
        target_mode="production",
        auto_heal=True,
        strain_db_path=strain_db,
        sequences_db_path=seq_db,
        connection_factory=cloud_db.connection_factory,
    )
    assert res["ok"] is True
    assert res["drift_count"] == 1
    assert res["healed_count"] == 1
    assert cloud_db.l1_queries == 1
    assert cloud_db.l2_queries == 1
    assert cloud_db.l3_meta_queries == 1
    assert cloud_db.full_rows_fetched == 1

    # 二次对账：所有表 L1 哈希直接通过，0 次分桶、0 次行拉取！
    cloud_db.l1_queries = cloud_db.l2_queries = cloud_db.l3_meta_queries = cloud_db.full_rows_fetched = 0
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
    assert cloud_db.l1_queries == 1
    assert cloud_db.l2_queries == 0
    assert cloud_db.l3_meta_queries == 0
    assert cloud_db.full_rows_fetched == 0
