# -*- coding: utf-8 -*-
"""云端双库纯 Python 逻辑备份归档与一致性巡检单元测试。"""

from __future__ import annotations

import datetime
import gzip
import hashlib
import importlib.util
import json
import os
import ssl
import subprocess
import sys
import time
import types
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from src.backend.services.cloud_db.backup_and_audit import (
    export_databases_snapshot,
    prune_expired_backups,
    run_consistency_audit,
    verify_backup_archive,
)
from src.backend.services.cloud_db_config_service import CloudDbConfigService

pytestmark = pytest.mark.offline

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_CLI_SCRIPT = _PROJECT_ROOT / "scripts" / "cloud_db_backup_and_audit.py"


def _make_config_service(tmp_path: Path, profile_id: str = "bacterial") -> CloudDbConfigService:
    svc = CloudDbConfigService(
        config_path=tmp_path / "config.json",
        secret_store_path=tmp_path / ".cloud_db_secrets.json",
    )
    svc.save_profile(
        profile_id,
        {
            "enabled": True,
            "provider": "tidb_cloud",
            "host": "gateway.example.invalid",
            "port": 4000,
            "database": f"biobank_{profile_id}",
            "username": "backup_reader",
            "password": "MockSecret#Password99",
            "ssl_mode": "verify_identity",
        },
    )
    return svc


class _FakeSnapshotCursor:
    def __init__(
        self,
        tables_by_db: Dict[str, List[str]],
        ddl_by_table: Dict[Tuple[str, str], str],
        rows_by_table: Dict[Tuple[str, str], Tuple[List[str], List[Tuple[Any, ...]]]],
        executed_sqls: List[str],
    ) -> None:
        self._tables_by_db = tables_by_db
        self._ddl_by_table = ddl_by_table
        self._rows_by_table = rows_by_table
        self._executed_sqls = executed_sqls
        self._results: List[Tuple[Any, ...]] = []
        self._offset = 0
        self.description: Optional[List[Tuple[Any, ...]]] = None

    def __enter__(self) -> "_FakeSnapshotCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, sql: str, args: Any = None) -> None:
        self._executed_sqls.append(sql)
        self._offset = 0
        self.description = None
        stripped = sql.strip()
        upper = stripped.upper()

        if upper.startswith("SHOW TABLES FROM"):
            db_name = stripped.split("`")[1]
            self._results = [(tbl,) for tbl in self._tables_by_db.get(db_name, [])]
            self.description = [("Tables_in_" + db_name,)]
            return

        if upper.startswith("SHOW CREATE TABLE"):
            parts = stripped.split("`")
            db_name, tbl_name = parts[1], parts[3]
            ddl = self._ddl_by_table[(db_name, tbl_name)]
            self._results = [(tbl_name, ddl)]
            self.description = [("Table",), ("Create Table",)]
            return

        if upper.startswith("SELECT * FROM"):
            parts = stripped.split("`")
            db_name, tbl_name = parts[1], parts[3]
            cols, rows = self._rows_by_table[(db_name, tbl_name)]
            self._results = list(rows)
            self.description = [(col,) for col in cols]
            return

        self._results = []

    def fetchall(self) -> List[Tuple[Any, ...]]:
        remaining = self._results[self._offset :]
        self._offset = len(self._results)
        return remaining

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        if self._offset >= len(self._results):
            return None
        row = self._results[self._offset]
        self._offset += 1
        return row

    def fetchmany(self, size: int = 500) -> List[Tuple[Any, ...]]:
        if self._offset >= len(self._results):
            return []
        chunk = self._results[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk


def test_export_databases_snapshot_creates_archive_sha256_and_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_config_service(tmp_path, "bacterial")
    backup_dir = tmp_path / "backups"

    tables_by_db = {
        "biobank_bacterial": ["bacterial_samples", "sample_slot_occupancies"],
        "biobank_viral": ["viral_samples"],
    }
    ddl_by_table = {
        ("biobank_bacterial", "bacterial_samples"): (
            "CREATE TABLE `bacterial_samples` (\n"
            "  `id` varchar(64) NOT NULL,\n"
            "  `sample_code` varchar(64) NOT NULL,\n"
            "  `active_sample_code` varchar(64) GENERATED ALWAYS AS "
            "(IF(`deleted_at` IS NULL, `sample_code`, NULL)) VIRTUAL,\n"
            "  `species_cn` varchar(128) NOT NULL,\n"
            "  `notes` text,\n"
            "  `extra_meta_json` json DEFAULT NULL,\n"
            "  `raw_blob` varbinary(64) DEFAULT NULL,\n"
            "  `code_serial` int NOT NULL,\n"
            "  `gc_ratio` decimal(6,3) DEFAULT NULL,\n"
            "  `is_active` tinyint(1) NOT NULL,\n"
            "  `created_at` datetime(3) NOT NULL,\n"
            "  PRIMARY KEY (`id`)\n"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        ),
        ("biobank_bacterial", "sample_slot_occupancies"): (
            "CREATE TABLE `sample_slot_occupancies` (\n"
            "  `id` varchar(64) NOT NULL,\n"
            "  `slot_number` smallint NOT NULL,\n"
            "  PRIMARY KEY (`id`)\n"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        ),
        ("biobank_viral", "viral_samples"): (
            "CREATE TABLE `viral_samples` (\n"
            "  `id` varchar(64) NOT NULL,\n"
            "  `sample_code` varchar(64) NOT NULL,\n"
            "  `host_strain_code` varchar(64) NOT NULL,\n"
            "  PRIMARY KEY (`id`)\n"
            ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
        ),
    }
    # 构造 520 行样本以验证 fetchmany(500) 分片读取不会遗漏数据
    many_slot_rows = [(f"slot-{i}", (i % 100) + 1) for i in range(520)]
    rows_by_table: Dict[Tuple[str, str], Tuple[List[str], List[Tuple[Any, ...]]]] = {
        ("biobank_bacterial", "bacterial_samples"): (
            [
                "id",
                "sample_code",
                "active_sample_code",
                "species_cn",
                "notes",
                "extra_meta_json",
                "raw_blob",
                "code_serial",
                "gc_ratio",
                "is_active",
                "created_at",
            ],
            [
                (
                    "bact-1",
                    "QDBA0001",
                    "QDBA0001",
                    "副溶血弧菌",
                    "line1\nline2\\O'Brien",
                    {"source": "海产", "verified": True},
                    b"\x00\xab\xcd",
                    1,
                    Decimal("45.125"),
                    True,
                    datetime.datetime(2026, 12, 7, 10, 20, 30, 123000),
                ),
                (
                    "bact-2",
                    "QDBA0002",
                    None,
                    "大肠杆菌",
                    None,
                    None,
                    None,
                    2,
                    None,
                    False,
                    datetime.datetime(2026, 12, 7, 11, 0, 0),
                ),
            ],
        ),
        ("biobank_bacterial", "sample_slot_occupancies"): (
            ["id", "slot_number"],
            many_slot_rows,
        ),
        ("biobank_viral", "viral_samples"): (
            ["id", "sample_code", "host_strain_code"],
            [("viral-1", "HJBVP0001", "QDBA0001")],
        ),
    }

    captured_connect_kwargs: Dict[str, Any] = {}
    executed_sqls: List[str] = []

    class _FakeConn:
        def cursor(self) -> _FakeSnapshotCursor:
            return _FakeSnapshotCursor(tables_by_db, ddl_by_table, rows_by_table, executed_sqls)

        def close(self) -> None:
            return None

    fake_pymysql = types.SimpleNamespace(
        connect=lambda **kwargs: (captured_connect_kwargs.update(kwargs), _FakeConn())[1]
    )
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    res = export_databases_snapshot(
        profile_id="bacterial",
        output_dir=backup_dir,
        databases=("biobank_bacterial", "biobank_viral"),
        retention_days=30,
        config_service=svc,
    )

    assert res["ok"] is True
    assert res["success"] is True
    assert captured_connect_kwargs["init_command"] == "SET time_zone = '+00:00'"
    assert isinstance(captured_connect_kwargs["ssl"], ssl.SSLContext)
    assert captured_connect_kwargs["charset"] == "utf8mb4"

    archive_path = Path(res["archive_path"])
    sha_path = Path(res["sha256_path"])
    manifest_path = Path(res["manifest_path"])

    assert archive_path.is_file()
    assert archive_path.name.endswith(".sql.gz")
    assert sha_path.is_file()
    assert sha_path.name == f"{archive_path.name}.sha256"
    assert manifest_path.is_file()
    assert manifest_path.name == "manifest.json"

    actual_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    sha_text = sha_path.read_text(encoding="utf-8").strip()
    assert sha_text.startswith(actual_sha)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["databases"] == ["biobank_bacterial", "biobank_viral"]
    assert manifest["table_row_counts"] == {
        "biobank_bacterial": {
            "bacterial_samples": 2,
            "sample_slot_occupancies": 520,
        },
        "biobank_viral": {
            "viral_samples": 1,
        },
    }
    assert manifest["sha256"] == actual_sha
    assert manifest["size_bytes"] == archive_path.stat().st_size
    assert isinstance(manifest["created_at"], str) and manifest["created_at"]

    with gzip.open(archive_path, "rt", encoding="utf-8") as fh:
        sql_dump = fh.read()

    assert "CREATE DATABASE IF NOT EXISTS `biobank_bacterial`" in sql_dump
    assert "CREATE DATABASE IF NOT EXISTS `biobank_viral`" in sql_dump
    assert "CREATE TABLE `bacterial_samples`" in sql_dump
    assert "CREATE TABLE `viral_samples`" in sql_dump
    # 生成列不得出现在 INSERT 列清单中
    assert "`active_sample_code`" in sql_dump.split("INSERT INTO `bacterial_samples`")[0]
    insert_header = sql_dump.split("INSERT INTO `bacterial_samples` ")[1].split(" VALUES")[0]
    assert "active_sample_code" not in insert_header
    # 验证字符转义与类型序列化
    assert "'副溶血弧菌'" in sql_dump
    assert "'line1\\nline2\\\\O\\'Brien'" in sql_dump
    assert "X'00abcd'" in sql_dump
    assert "NULL" in sql_dump
    assert "slot-519" in sql_dump


def test_verify_backup_archive_valid_and_tampered(tmp_path: Path) -> None:
    archive_path = tmp_path / "biobank_test.sql.gz"
    sql_bytes = b"-- header\nCREATE TABLE `t1` (`id` INT PRIMARY KEY);\n"
    with gzip.open(archive_path, "wb") as fh:
        fh.write(sql_bytes)

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    sha_path = tmp_path / "biobank_test.sql.gz.sha256"
    sha_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")

    ok_res = verify_backup_archive(archive_path)
    assert ok_res["ok"] is True
    assert ok_res["success"] is True
    assert ok_res["sha256"] == digest

    # 篡改 .sha256 文件后校验应失败
    sha_path.write_text(f"{'0' * 64}  {archive_path.name}\n", encoding="utf-8")
    tampered_sha_res = verify_backup_archive(archive_path)
    assert tampered_sha_res["ok"] is False
    assert tampered_sha_res["error_code"] == "checksum_mismatch"

    # 恢复 .sha256 并篡改 .sql.gz 字节后校验应失败
    sha_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")
    raw = bytearray(archive_path.read_bytes())
    raw[-1] ^= 0xFF
    archive_path.write_bytes(bytes(raw))
    tampered_gz_res = verify_backup_archive(archive_path)
    assert tampered_gz_res["ok"] is False
    assert tampered_gz_res["error_code"] == "checksum_mismatch"

    missing_res = verify_backup_archive(tmp_path / "missing.sql.gz")
    assert missing_res["ok"] is False
    assert missing_res["error_code"] == "archive_not_found"


def test_prune_expired_backups_respects_retention_days(tmp_path: Path) -> None:
    old_archive = tmp_path / "biobank_20261101T000000Z.sql.gz"
    old_sha = tmp_path / "biobank_20261101T000000Z.sql.gz.sha256"
    old_manifest = tmp_path / "biobank_20261101T000000Z.manifest.json"
    for fp in (old_archive, old_sha, old_manifest):
        fp.write_text("old", encoding="utf-8")
    old_ts = time.time() - (35 * 86400)
    for fp in (old_archive, old_sha, old_manifest):
        os.utime(fp, (old_ts, old_ts))

    new_archive = tmp_path / "biobank_20261207T000000Z.sql.gz"
    new_sha = tmp_path / "biobank_20261207T000000Z.sql.gz.sha256"
    new_manifest = tmp_path / "biobank_20261207T000000Z.manifest.json"
    latest_manifest = tmp_path / "manifest.json"
    for fp in (new_archive, new_sha, new_manifest):
        fp.write_text("new", encoding="utf-8")
    latest_manifest.write_text(
        json.dumps({"archive_file": new_archive.name}),
        encoding="utf-8",
    )

    prune_res = prune_expired_backups(tmp_path, retention_days=30)
    assert prune_res["ok"] is True
    assert prune_res["deleted_count"] == 3
    assert not old_archive.exists()
    assert not old_sha.exists()
    assert not old_manifest.exists()
    assert new_archive.exists()
    assert new_sha.exists()
    assert new_manifest.exists()
    assert latest_manifest.exists()


_DEFAULT_AUDIT_TABLES: List[Tuple[str, str]] = [
    ("biobank_bacterial", "bacterial_samples"),
    ("biobank_bacterial", "sample_slot_occupancies"),
    ("biobank_viral", "viral_samples"),
    ("biobank_viral", "sample_slot_occupancies"),
    ("biobank_viral", "phage_host_assays"),
]


class _FakeAuditCursor:
    def __init__(
        self,
        responses: Dict[str, Tuple[List[str], List[Tuple[Any, ...]]]],
        executed_sqls: List[str],
        existing_tables: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        self._responses = responses
        self._executed_sqls = executed_sqls
        self._existing_tables = (
            list(existing_tables) if existing_tables is not None else list(_DEFAULT_AUDIT_TABLES)
        )
        self._rows: List[Tuple[Any, ...]] = []
        self._offset = 0
        self.description: Optional[List[Tuple[Any, ...]]] = None

    def __enter__(self) -> "_FakeAuditCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, sql: str, args: Any = None) -> None:
        self._executed_sqls.append(sql)
        self._offset = 0
        if "information_schema.TABLES" in sql and "information_schema.TABLES" not in self._responses:
            self._rows = list(self._existing_tables)
            self.description = [("TABLE_SCHEMA",), ("TABLE_NAME",)]
            return
        matched_key = None
        for key in self._responses:
            if key in sql:
                matched_key = key
                break
        if matched_key is None:
            self._rows = []
            self.description = []
            return
        cols, rows = self._responses[matched_key]
        self._rows = list(rows)
        self.description = [(col,) for col in cols]

    def fetchall(self) -> List[Tuple[Any, ...]]:
        remaining = self._rows[self._offset :]
        self._offset = len(self._rows)
        return remaining

    def fetchmany(self, size: int = 500) -> List[Tuple[Any, ...]]:
        if self._offset >= len(self._rows):
            return []
        chunk = self._rows[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk


def test_run_consistency_audit_all_zero_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_config_service(tmp_path, "bacterial")
    executed_sqls: List[str] = []
    responses: Dict[str, Tuple[List[str], List[Tuple[Any, ...]]]] = {}

    class _FakeConn:
        def cursor(self) -> _FakeAuditCursor:
            return _FakeAuditCursor(responses, executed_sqls)

        def close(self) -> None:
            return None

    monkeypatch.setitem(
        sys.modules,
        "pymysql",
        types.SimpleNamespace(connect=lambda **kwargs: _FakeConn()),
    )

    res = run_consistency_audit(
        profile_id="bacterial",
        bacterial_db="biobank_bacterial",
        viral_db="biobank_viral",
        config_service=svc,
    )

    assert res["ok"] is True
    assert res["passed"] is True
    assert res["total_issues"] == 0
    expected_checks = {
        "bacterial_duplicate_codes",
        "viral_duplicate_codes",
        "bacterial_duplicate_slots",
        "viral_duplicate_slots",
        "assay_orphan_hosts",
        "viral_sample_orphan_hosts",
        "bacterial_dangling_slots",
        "viral_dangling_slots",
    }
    assert set(res["checks"].keys()) == expected_checks
    for check in res["checks"].values():
        assert check["issue_count"] == 0
        assert check["passed"] is True
        assert check["sample_rows"] == []
    assert len(executed_sqls) == 9
    assert "information_schema.TABLES" in executed_sqls[0]
    joined_sql = "\n".join(executed_sqls)
    assert "NOT LIKE 'ext:%'" in joined_sql
    assert "`biobank_bacterial`.`bacterial_samples`" in joined_sql
    assert "`biobank_viral`.`viral_samples`" in joined_sql


def test_run_consistency_audit_detects_orphan_hosts_and_dangling_slots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_config_service(tmp_path, "bacterial")
    executed_sqls: List[str] = []
    responses: Dict[str, Tuple[List[str], List[Tuple[Any, ...]]]] = {
        "phage_host_assays": (
            ["id", "phage_code", "host_strain_code"],
            [("assay-99", "HJBVP0009", "QDBA9999")],
        ),
        "`biobank_bacterial`.`sample_slot_occupancies` o": (
            ["id", "sample_id", "active_slot_key"],
            [("occ-42", "bact-deleted", "QDBA-AA#001")],
        ),
    }

    class _FakeConn:
        def cursor(self) -> _FakeAuditCursor:
            return _FakeAuditCursor(responses, executed_sqls)

        def close(self) -> None:
            return None

    monkeypatch.setitem(
        sys.modules,
        "pymysql",
        types.SimpleNamespace(connect=lambda **kwargs: _FakeConn()),
    )

    res = run_consistency_audit(
        profile_id="bacterial",
        bacterial_db="biobank_bacterial",
        viral_db="biobank_viral",
        config_service=svc,
    )

    assert res["ok"] is True
    assert res["passed"] is False
    assert res["total_issues"] == 2
    assert res["checks"]["assay_orphan_hosts"]["issue_count"] == 1
    assert res["checks"]["assay_orphan_hosts"]["sample_rows"] == [
        {"id": "assay-99", "phage_code": "HJBVP0009", "host_strain_code": "QDBA9999"}
    ]
    assert res["checks"]["bacterial_dangling_slots"]["issue_count"] == 1
    assert res["checks"]["bacterial_dangling_slots"]["sample_rows"] == [
        {"id": "occ-42", "sample_id": "bact-deleted", "active_slot_key": "QDBA-AA#001"}
    ]


@pytest.mark.parametrize(
    ("existing_tables", "expected_missing"),
    [
        (
            [
                ("biobank_bacterial", "bacterial_samples"),
                ("biobank_viral", "viral_samples"),
            ],
            [
                "biobank_bacterial.sample_slot_occupancies",
                "biobank_viral.sample_slot_occupancies",
                "biobank_viral.phage_host_assays",
            ],
        ),
        (
            [],
            [
                "biobank_bacterial.bacterial_samples",
                "biobank_bacterial.sample_slot_occupancies",
                "biobank_viral.viral_samples",
                "biobank_viral.sample_slot_occupancies",
                "biobank_viral.phage_host_assays",
            ],
        ),
    ],
)
def test_run_consistency_audit_missing_tables_returns_friendly_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing_tables: List[Tuple[str, str]],
    expected_missing: List[str],
) -> None:
    svc = _make_config_service(tmp_path, "bacterial")
    executed_sqls: List[str] = []

    class _FakeConn:
        def cursor(self) -> _FakeAuditCursor:
            return _FakeAuditCursor({}, executed_sqls, existing_tables=existing_tables)

        def close(self) -> None:
            return None

    monkeypatch.setitem(
        sys.modules,
        "pymysql",
        types.SimpleNamespace(connect=lambda **kwargs: _FakeConn()),
    )

    res = run_consistency_audit(
        profile_id="bacterial",
        bacterial_db="biobank_bacterial",
        viral_db="biobank_viral",
        config_service=svc,
    )

    assert res["success"] is False
    assert res["ok"] is False
    assert res["passed"] is False
    assert res["total_issues"] == 0
    assert res["profile_id"] == "bacterial"
    assert res["bacterial_db"] == "biobank_bacterial"
    assert res["viral_db"] == "biobank_viral"
    assert res["error_code"] == "schema_not_initialized"
    assert res["missing_tables"] == expected_missing
    for tbl in expected_missing:
        assert tbl in res["error"]
    assert "初始化表结构" in res["error"]
    assert len(executed_sqls) == 1
    assert "information_schema.TABLES" in executed_sqls[0]


def test_identifier_validation_and_driver_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _make_config_service(tmp_path, "bacterial")

    with pytest.raises(ValueError, match="标识符"):
        export_databases_snapshot(
            profile_id="bacterial",
            output_dir=tmp_path,
            databases=("biobank_bacterial; DROP TABLE x",),
            config_service=svc,
        )

    with pytest.raises(ValueError, match="标识符"):
        run_consistency_audit(
            profile_id="bacterial",
            bacterial_db="bad-db-name",
            viral_db="biobank_viral",
            config_service=svc,
        )

    monkeypatch.delitem(sys.modules, "pymysql", raising=False)
    orig_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *args, **kwargs: None if name == "pymysql" else orig_find_spec(name, *args, **kwargs),
    )

    backup_res = export_databases_snapshot(
        profile_id="bacterial",
        output_dir=tmp_path / "missing_drv",
        config_service=svc,
    )
    assert backup_res["ok"] is False
    assert backup_res["error_code"] == "driver_missing"

    audit_res = run_consistency_audit(profile_id="bacterial", config_service=svc)
    assert audit_res["ok"] is False
    assert audit_res["error_code"] == "driver_missing"


def test_cli_help_and_verify_mode(tmp_path: Path) -> None:
    help_proc = subprocess.run(
        [sys.executable, str(_CLI_SCRIPT), "--help"],
        cwd=str(_PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert help_proc.returncode == 0
    assert "--mode" in help_proc.stdout
    assert "--retention-days" in help_proc.stdout

    archive_path = tmp_path / "cli_test.sql.gz"
    with gzip.open(archive_path, "wb") as fh:
        fh.write(b"SELECT 1;\n")
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    sha_path = tmp_path / "cli_test.sql.gz.sha256"
    sha_path.write_text(f"{digest}  {archive_path.name}\n", encoding="utf-8")

    ok_proc = subprocess.run(
        [
            sys.executable,
            str(_CLI_SCRIPT),
            "--mode",
            "verify",
            "--archive",
            str(archive_path),
            "--json",
        ],
        cwd=str(_PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert ok_proc.returncode == 0
    ok_payload = json.loads(ok_proc.stdout)
    assert ok_payload["ok"] is True

    sha_path.write_text(f"{'f' * 64}  {archive_path.name}\n", encoding="utf-8")
    bad_proc = subprocess.run(
        [
            sys.executable,
            str(_CLI_SCRIPT),
            "--mode",
            "verify",
            "--archive",
            str(archive_path),
            "--json",
        ],
        cwd=str(_PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert bad_proc.returncode == 1
    bad_payload = json.loads(bad_proc.stdout)
    assert bad_payload["ok"] is False
    assert bad_payload["error_code"] == "checksum_mismatch"


def test_verify_backup_archive_handles_split_utf8_across_chunk_boundary(tmp_path: Path) -> None:
    import gzip
    import hashlib
    from src.backend.services.cloud_db import backup_and_audit

    # 在 65536 字节块边界（65534 字节处）放置 3 字节汉字，制造跨块 UTF-8 拆分场景
    payload_bytes = (b"a" * 65534) + "菌".encode("utf-8") + (b"b" * 100)
    archive_path = tmp_path / "split_utf8.sql.gz"
    with gzip.open(archive_path, "wb") as gz_fh:
        gz_fh.write(payload_bytes)
    sha_hex = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    (tmp_path / f"{archive_path.name}.sha256").write_text(
        f"{sha_hex}  {archive_path.name}\n", encoding="utf-8"
    )

    res = backup_and_audit.verify_backup_archive(archive_path)
    assert res["ok"] is True, res
    assert res["uncompressed_bytes"] == len(payload_bytes)
