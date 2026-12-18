# -*- coding: utf-8 -*-
"""Phase 1 云端 TiDB Schema 注册表与幂等迁移器单元测试。"""

from __future__ import annotations

import importlib.util
import re
import ssl
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest

from src.backend.services.cloud_db import (
    BACTERIAL_TABLES,
    SCHEMA_CHECKSUM,
    SCHEMA_VERSION,
    SYNC_TABLE_REGISTRY,
    VIRAL_TABLES,
    TableSpec,
    apply_migrations,
    get_tables_for_profile,
    inspect_schema,
)
from src.backend.services.cloud_db_config_service import CloudDbConfigService

pytestmark = pytest.mark.offline


class _InMemoryTiDBState:
    """模拟 TiDB Cloud 单集群双库内存状态机，用于验证幂等迁移与 Diff。"""

    def __init__(self, version: str = "8.0.11-TiDB-v8.5.3-serverless") -> None:
        self.version = version
        self.databases: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.migrations: Dict[str, List[Dict[str, str]]] = {}
        self.executed_sql: List[str] = []
        self.write_sql: List[str] = []
        self.connect_calls: List[Dict[str, Any]] = []


def _parse_columns_and_indexes_from_ddl(ddl: str) -> Tuple[Set[str], Set[str]]:
    cols: Set[str] = set()
    indexes: Set[str] = set()
    for raw_line in ddl.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("--") or line.startswith("CREATE ") or line.startswith(")"):
            continue
        if line.startswith("PRIMARY KEY"):
            indexes.add("PRIMARY")
            continue
        idx_match = re.match(r"^(?:UNIQUE\s+)?KEY\s+`([^`]+)`", line, re.IGNORECASE)
        if idx_match:
            indexes.add(idx_match.group(1))
            continue
        col_match = re.match(r"^`([^`]+)`\s+", line)
        if col_match:
            cols.add(col_match.group(1))
    return cols, indexes


class _MockCursor:
    def __init__(self, state: _InMemoryTiDBState, conn: "_MockConn") -> None:
        self._state = state
        self._conn = conn
        self._rows: List[Tuple[Any, ...]] = []
        self._pos = 0

    def __enter__(self) -> "_MockCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, sql: str, args: Any = None) -> None:
        sql_str = str(sql).strip()
        upper = sql_str.upper()
        self._state.executed_sql.append(sql_str)
        assert "DROP TABLE" not in upper, f"严禁执行 DROP TABLE: {sql_str}"
        assert "DROP DATABASE" not in upper, f"严禁执行 DROP DATABASE: {sql_str}"

        if upper.startswith("SELECT VERSION()"):
            self._rows = [(self._state.version,)]
        elif upper.startswith("SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA"):
            db_name = str(args[0]) if args else ""
            self._rows = [(db_name,)] if db_name in self._state.databases else []
        elif upper.startswith("CREATE DATABASE IF NOT EXISTS"):
            self._state.write_sql.append(sql_str)
            m = re.search(r"CREATE DATABASE IF NOT EXISTS\s+`([^`]+)`", sql_str, re.IGNORECASE)
            assert m is not None
            db_name = m.group(1)
            self._state.databases.setdefault(db_name, {})
            self._state.migrations.setdefault(db_name, [])
            self._rows = []
        elif upper.startswith("CREATE TABLE IF NOT EXISTS"):
            self._state.write_sql.append(sql_str)
            db_name = self._conn.current_db
            assert db_name and db_name in self._state.databases
            m = re.search(r"CREATE TABLE IF NOT EXISTS\s+`([^`]+)`", sql_str, re.IGNORECASE)
            assert m is not None
            table_name = m.group(1)
            if table_name not in self._state.databases[db_name]:
                cols, indexes = _parse_columns_and_indexes_from_ddl(sql_str)
                self._state.databases[db_name][table_name] = {
                    "columns": cols,
                    "indexes": indexes,
                }
            self._rows = []
        elif upper.startswith("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES"):
            db_name = str(args[0]) if args else ""
            tables = self._state.databases.get(db_name, {})
            self._rows = [(tbl,) for tbl in tables]
        elif upper.startswith("SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS"):
            db_name = str(args[0]) if args else ""
            tables = self._state.databases.get(db_name, {})
            self._rows = [
                (tbl, col)
                for tbl, meta in tables.items()
                for col in sorted(meta["columns"])
            ]
        elif upper.startswith("SELECT TABLE_NAME, INDEX_NAME FROM INFORMATION_SCHEMA.STATISTICS"):
            db_name = str(args[0]) if args else ""
            tables = self._state.databases.get(db_name, {})
            self._rows = [
                (tbl, idx)
                for tbl, meta in tables.items()
                for idx in sorted(meta["indexes"])
            ]
        elif upper.replace("`", "").startswith(
            "SELECT VERSION, DESCRIPTION, CHECKSUM, APPLIED_BY, APPLIED_AT FROM SCHEMA_MIGRATIONS"
        ):
            db_name = self._conn.current_db or ""
            rows = self._state.migrations.get(db_name, [])
            self._rows = [
                (r["version"], r["description"], r["checksum"], r["applied_by"], r["applied_at"])
                for r in rows
            ]
        elif upper.replace("`", "").startswith("SELECT VERSION, CHECKSUM FROM SCHEMA_MIGRATIONS"):
            db_name = self._conn.current_db or ""
            target_ver = str(args[0]) if args else ""
            rows = self._state.migrations.get(db_name, [])
            self._rows = [
                (r["version"], r["checksum"])
                for r in rows
                if r["version"] == target_ver
            ]
        elif upper.replace("`", "").startswith("INSERT INTO SCHEMA_MIGRATIONS"):
            self._state.write_sql.append(sql_str)
            db_name = self._conn.current_db or ""
            ver, desc, checksum, applied_by = args
            existing = self._state.migrations.setdefault(db_name, [])
            assert not any(item["version"] == ver for item in existing), "schema_migrations 禁止重复写入"
            existing.append(
                {
                    "version": str(ver),
                    "description": str(desc),
                    "checksum": str(checksum),
                    "applied_by": str(applied_by),
                    "applied_at": "2026-12-07 14:45:00.000",
                }
            )
            self._rows = []
        elif upper.startswith("EXPLAIN "):
            self._handle_explain(sql_str)
        else:
            raise AssertionError(f"未预期 SQL 语句: {sql_str}")
        self._pos = 0

    def _handle_explain(self, sql_str: str) -> None:
        db_name = self._conn.current_db or ""
        tables = self._state.databases.get(db_name, {})
        if "active_sample_code" in sql_str:
            tbl = "bacterial_samples" if "bacterial_samples" in tables else "viral_samples"
            idx = "uk_bs_active_sample_code" if tbl == "bacterial_samples" else "uk_vs_active_sample_code"
            assert idx in tables[tbl]["indexes"]
            self._rows = [
                ("Point_Get_1", "1.00", "root", f"table:{tbl}, index:{idx}(active_sample_code)", "handle:1"),
            ]
        elif "active_slot_key" in sql_str:
            idx = (
                "uk_bsso_active_slot"
                if "uk_bsso_active_slot" in tables["sample_slot_occupancies"]["indexes"]
                else "uk_vsso_active_slot"
            )
            self._rows = [
                (
                    "Point_Get_1",
                    "1.00",
                    "root",
                    f"table:sample_slot_occupancies, index:{idx}(active_slot_key)",
                    "handle:1",
                ),
            ]
        else:
            self._rows = [("TableFullScan_1", "100.00", "root", "table:unknown", "")]

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        if self._pos >= len(self._rows):
            return None
        row = self._rows[self._pos]
        self._pos += 1
        return row

    def fetchall(self) -> List[Tuple[Any, ...]]:
        rest = self._rows[self._pos :]
        self._pos = len(self._rows)
        return list(rest)


class _MockConn:
    def __init__(self, state: _InMemoryTiDBState) -> None:
        self._state = state
        self.current_db: Optional[str] = None

    def select_db(self, db_name: str) -> None:
        assert db_name in self._state.databases, f"数据库未创建即 select_db: {db_name}"
        self.current_db = db_name

    def cursor(self) -> _MockCursor:
        return _MockCursor(self._state, self)

    def close(self) -> None:
        return None


def _install_mock_pymysql(monkeypatch: pytest.MonkeyPatch, state: _InMemoryTiDBState) -> None:
    def _connect(**kwargs: Any) -> _MockConn:
        state.connect_calls.append(kwargs)
        return _MockConn(state)

    fake_mod = types.SimpleNamespace(connect=_connect)
    monkeypatch.setitem(sys.modules, "pymysql", fake_mod)


def _make_configured_service(
    tmp_path: Path,
    *,
    profile_id: str = "bacterial",
    database: Optional[str] = None,
    ssl_mode: str = "verify_identity",
) -> CloudDbConfigService:
    svc = CloudDbConfigService(
        config_path=tmp_path / "config.json",
        secret_store_path=tmp_path / ".cloud_db_secrets.json",
    )
    target_db = database or ("biobank_bacterial" if profile_id == "bacterial" else "biobank_viral")
    svc.save_profile(
        profile_id,
        {
            "enabled": True,
            "provider": "tidb_cloud",
            "host": "gateway.tidb.example.invalid",
            "port": 4000,
            "database": target_db,
            "username": f"{profile_id}_migrator",
            "password": "MockSecretPassword#2026",
            "ssl_mode": ssl_mode,
        },
    )
    return svc


def test_schema_registry_contracts_and_metadata():
    assert SCHEMA_VERSION == "20261207_v2_1"
    assert len(SCHEMA_CHECKSUM) == 64
    assert re.fullmatch(r"[0-9a-f]{64}", SCHEMA_CHECKSUM) is not None

    assert len(BACTERIAL_TABLES) == 12
    assert len(VIRAL_TABLES) == 17
    assert get_tables_for_profile("bacterial") == BACTERIAL_TABLES
    assert get_tables_for_profile("VIRAL") == VIRAL_TABLES

    with pytest.raises(ValueError, match="profile_id"):
        get_tables_for_profile("unknown")

    bact_map: Dict[str, TableSpec] = {t.name: t for t in BACTERIAL_TABLES}
    viral_map: Dict[str, TableSpec] = {t.name: t for t in VIRAL_TABLES}

    # 检查无 CREATE DATABASE / USE / DROP TABLE
    for spec in (*BACTERIAL_TABLES, *VIRAL_TABLES):
        upper_ddl = spec.ddl.upper()
        assert "CREATE DATABASE" not in upper_ddl
        assert "\nUSE " not in upper_ddl and not upper_ddl.lstrip().startswith("USE ")
        assert "DROP TABLE" not in upper_ddl
        assert spec.allow_drop is False
        parsed_cols, parsed_idx = _parse_columns_and_indexes_from_ddl(spec.ddl)
        for col in spec.required_columns:
            assert col in parsed_cols, f"{spec.name} 缺少定义列 {col}"
        for idx in spec.required_indexes:
            assert idx in parsed_idx, f"{spec.name} 缺少定义索引 {idx}"

    # viral_samples 含 host_strain_code、storage_titer 与 idx_vs_host_code
    vs_ddl = viral_map["viral_samples"].ddl
    assert "`host_strain_code`" in vs_ddl
    assert "`storage_titer`" in vs_ddl
    assert any(col == "storage_titer" for col, _ in viral_map["viral_samples"].column_migrations)
    assert "idx_vs_host_code" in vs_ddl

    # 双主表含 remote_record_id 与 idx_*_remote_rec
    assert "`remote_record_id`" in bact_map["bacterial_samples"].ddl
    assert "idx_bs_remote_rec" in bact_map["bacterial_samples"].ddl
    assert "`remote_record_id`" in viral_map["viral_samples"].ddl
    assert "idx_vs_remote_rec" in viral_map["viral_samples"].ddl

    # 双库 sample_slot_occupancies 含 LPAD VIRTUAL active_slot_key
    for tbl_map in (bact_map, viral_map):
        slot_ddl = tbl_map["sample_slot_occupancies"].ddl
        assert "`active_slot_key`" in slot_ddl
        assert "LPAD(" in slot_ddl
        assert "VIRTUAL" in slot_ddl

    # 双库 sample_analysis_links 含 active_link_key VIRTUAL 唯一键
    for tbl_map, uk_name in ((bact_map, "uk_bsal_active_link"), (viral_map, "uk_vsal_active_link")):
        link_ddl = tbl_map["sample_analysis_links"].ddl
        assert "`active_link_key`" in link_ddl
        assert "VIRTUAL" in link_ddl
        assert f"UNIQUE KEY `{uk_name}` (`active_link_key`)" in link_ddl

    # 双库 cloud_sync_runs 含 cursor_before / cursor_after VARCHAR(128) 与 AUTO_RANDOM
    for tbl_map in (bact_map, viral_map):
        csr_ddl = tbl_map["cloud_sync_runs"].ddl
        assert "AUTO_RANDOM" in csr_ddl
        assert "`cursor_before` VARCHAR(128)" in csr_ddl
        assert "`cursor_after` VARCHAR(128)" in csr_ddl

    # 双库序列表 sequence_text 可 NULL 且含 storage_uri
    for seq_spec in (bact_map["bacterial_sequences"], viral_map["viral_sequences"]):
        assert "`sequence_text` LONGTEXT NULL DEFAULT NULL" in seq_spec.ddl
        assert "`storage_uri`" in seq_spec.ddl

    # SYNC_TABLE_REGISTRY 显式登记 3 张非 id 主键表
    non_id_pks = {
        key: meta["pk_col"]
        for key, meta in SYNC_TABLE_REGISTRY.items()
        if meta["pk_col"] != "id"
    }
    assert non_id_pks == {
        ("bacterial", "bacterial_genus_rules"): "genus_code",
        ("viral", "viral_genus_rules"): "genus_code",
        ("viral", "phage_assay_curves"): "assay_id",
    }
    assert ("bacterial", "schema_migrations") not in SYNC_TABLE_REGISTRY
    assert ("bacterial", "cloud_sync_runs") not in SYNC_TABLE_REGISTRY
    assert ("viral", "schema_migrations") not in SYNC_TABLE_REGISTRY
    assert ("viral", "cloud_sync_runs") not in SYNC_TABLE_REGISTRY


def test_apply_migrations_dry_run_is_readonly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc = _make_configured_service(tmp_path, profile_id="bacterial")
    state = _InMemoryTiDBState()
    _install_mock_pymysql(monkeypatch, state)

    res = apply_migrations("bacterial", dry_run=True, config_service=svc)

    assert res["ok"] is True
    assert res["success"] is True
    assert res["dry_run"] is True
    assert res["profile_id"] == "bacterial"
    assert res["database"] == "biobank_bacterial"
    assert len(res["planned_tables"]) == 12
    assert len(res["planned_statements"]) == 12
    assert res["applied_tables"] == []
    assert state.write_sql == []
    assert state.databases == {}

    # 校验连接参数：SSLContext 与 UTC init_command，且未在 connect() 阶段绑定不存在的 database
    assert len(state.connect_calls) == 1
    conn_kwargs = state.connect_calls[0]
    assert conn_kwargs["init_command"] == "SET time_zone = '+00:00'"
    assert isinstance(conn_kwargs["ssl"], ssl.SSLContext)
    assert conn_kwargs["ssl"].verify_mode == ssl.CERT_REQUIRED
    assert conn_kwargs["ssl"].check_hostname is True
    assert "database" not in conn_kwargs


@pytest.mark.parametrize(
    ("profile_id", "expected_count", "expected_sample_uk", "expected_slot_uk"),
    [
        ("bacterial", 12, "uk_bs_active_sample_code", "uk_bsso_active_slot"),
        ("viral", 17, "uk_vs_active_sample_code", "uk_vsso_active_slot"),
    ],
)
def test_apply_migrations_t12_idempotent_and_explain_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile_id: str,
    expected_count: int,
    expected_sample_uk: str,
    expected_slot_uk: str,
):
    svc = _make_configured_service(tmp_path, profile_id=profile_id)
    state = _InMemoryTiDBState()
    _install_mock_pymysql(monkeypatch, state)

    first = apply_migrations(profile_id, config_service=svc)
    assert first["ok"] is True
    assert first["success"] is True
    assert first["dry_run"] is False
    assert len(first["applied_tables"]) == expected_count
    assert first["migration_recorded"] is True
    assert first["schema_ready"] is True
    assert first["missing_tables"] == []
    assert first["missing_columns"] == {}
    assert first["missing_indexes"] == {}

    # 校验 EXPLAIN 检查命中生成列唯一索引
    explain_checks = first["explain_checks"]
    assert len(explain_checks) == 2
    assert explain_checks[0]["column"] == "active_sample_code"
    assert explain_checks[0]["expected_index"] == expected_sample_uk
    assert explain_checks[0]["index_hit"] is True
    assert explain_checks[1]["column"] == "active_slot_key"
    assert explain_checks[1]["expected_index"] == expected_slot_uk
    assert explain_checks[1]["index_hit"] is True

    db_name = f"biobank_{profile_id}"
    assert len(state.migrations[db_name]) == 1
    assert state.migrations[db_name][0]["version"] == SCHEMA_VERSION
    assert state.migrations[db_name][0]["checksum"] == SCHEMA_CHECKSUM

    # 第二次重复执行：幂等无破坏、不重复建表、不重复插 schema_migrations
    write_count_before = len(state.write_sql)
    second = apply_migrations(profile_id, config_service=svc)
    assert second["ok"] is True
    assert second["success"] is True
    assert second["applied_tables"] == []
    assert second["planned_tables"] == []
    assert second["migration_recorded"] is False
    assert second["schema_ready"] is True
    assert len(state.migrations[db_name]) == 1
    assert len(state.write_sql) == write_count_before
    assert not any("DROP TABLE" in s.upper() for s in state.executed_sql)


def test_engine_gate_rejects_non_tidb_unless_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc = _make_configured_service(tmp_path, profile_id="viral", ssl_mode="disabled")
    state = _InMemoryTiDBState(version="8.0.36-MySQL")
    _install_mock_pymysql(monkeypatch, state)

    blocked = apply_migrations("viral", config_service=svc)
    assert blocked["ok"] is False
    assert blocked["success"] is False
    assert blocked["error_code"] == "unsupported_engine"
    assert state.write_sql == []
    # disabled 模式不应传 ssl 参数
    assert "ssl" not in state.connect_calls[0]

    allowed = apply_migrations("viral", allow_non_tidb=True, config_service=svc)
    assert allowed["ok"] is True
    assert len(allowed["applied_tables"]) == 17


def test_driver_missing_graceful_degradation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc = _make_configured_service(tmp_path, profile_id="bacterial")

    orig_find_spec = importlib.util.find_spec

    def _fake_find_spec(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "pymysql":
            return None
        return orig_find_spec(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "pymysql", raising=False)
    monkeypatch.setattr(importlib.util, "find_spec", _fake_find_spec)

    res_inspect = inspect_schema("bacterial", config_service=svc)
    assert res_inspect["ok"] is False
    assert res_inspect["success"] is False
    assert res_inspect["error_code"] == "driver_missing"

    res_apply = apply_migrations("bacterial", config_service=svc)
    assert res_apply["ok"] is False
    assert res_apply["success"] is False
    assert res_apply["error_code"] == "driver_missing"


def test_inspect_schema_detects_missing_tables_columns_and_indexes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    svc = _make_configured_service(tmp_path, profile_id="viral")
    state = _InMemoryTiDBState()
    _install_mock_pymysql(monkeypatch, state)

    # 先完整迁移建库建表
    applied = apply_migrations("viral", config_service=svc)
    assert applied["ok"] is True

    # 模拟漂移：删除 1 张表、删掉 viral_samples 的 host_strain_code 列、删掉 idx_vs_host_code 索引
    viral_tables = state.databases["biobank_viral"]
    viral_tables.pop("phage_assay_curves")
    viral_tables["viral_samples"]["columns"].discard("host_strain_code")
    viral_tables["viral_samples"]["indexes"].discard("idx_vs_host_code")

    diff = inspect_schema("viral", config_service=svc)
    assert diff["ok"] is True
    assert diff["success"] is True
    assert diff["schema_ready"] is False
    assert diff["missing_tables"] == ["phage_assay_curves"]
    assert "host_strain_code" in diff["missing_columns"]["viral_samples"]
    assert "idx_vs_host_code" in diff["missing_indexes"]["viral_samples"]


def test_invalid_database_name_rejected_before_sql(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc = _make_configured_service(
        tmp_path,
        profile_id="bacterial",
        database="biobank_bacterial; DROP TABLE users",
    )
    state = _InMemoryTiDBState()
    _install_mock_pymysql(monkeypatch, state)

    res = apply_migrations("bacterial", config_service=svc)
    assert res["ok"] is False
    assert res["error_code"] == "invalid_config"
    assert state.connect_calls == []
