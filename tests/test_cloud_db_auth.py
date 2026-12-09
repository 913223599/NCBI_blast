# -*- coding: utf-8 -*-
"""阶段 3：云端用户服务数据库槽位、Schema 迁移、认证服务与薄路由离线单元测试。"""

from __future__ import annotations

import ast
import hashlib
import re
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

pytestmark = pytest.mark.offline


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


class _FakeAuthTiDBState:
    """内存模拟 TiDB `biobank_auth` 状态机，支持建库建表与账号/会话/审计 CRUD。"""

    def __init__(self, version: str = "8.0.11-TiDB-v8.5.3-serverless") -> None:
        self.version = version
        self.databases: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.migrations: Dict[str, List[Dict[str, str]]] = {}
        self.users: Dict[str, Dict[str, Any]] = {}
        self.sessions: Dict[str, Dict[str, Any]] = {}
        self.invites: Dict[str, Dict[str, Any]] = {}
        self.audit_logs: List[Dict[str, Any]] = []
        self._audit_seq = 1

    def bootstrap_auth_tables(self, database: str = "biobank_auth") -> None:
        from src.backend.services.cloud_db.schema_registry import AUTH_TABLES

        db_tables = self.databases.setdefault(database, {})
        self.migrations.setdefault(database, [])
        for spec in AUTH_TABLES:
            cols, idx = _parse_columns_and_indexes_from_ddl(spec.ddl)
            db_tables[spec.name] = {"columns": cols, "indexes": idx}


class _FakeAuthCursor:
    def __init__(self, state: _FakeAuthTiDBState, conn: "_FakeAuthConn") -> None:
        self._state = state
        self._conn = conn
        self._rows: List[Tuple[Any, ...]] = []
        self._pos = 0
        self.rowcount = 0

    def __enter__(self) -> "_FakeAuthCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    @staticmethod
    def _now_str() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

    def execute(self, sql: str, args: Any = None) -> None:
        sql_str = " ".join(str(sql).split())
        norm = sql_str.replace("`", "")
        upper = norm.upper()
        self._rows = []
        self._pos = 0
        self.rowcount = 0

        if upper.startswith("SELECT VERSION()"):
            self._rows = [(self._state.version,)]
        elif upper.startswith("SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA"):
            db_name = str(args[0]) if args else ""
            self._rows = [(db_name,)] if db_name in self._state.databases else []
        elif upper.startswith("CREATE DATABASE IF NOT EXISTS"):
            m = re.search(r"CREATE DATABASE IF NOT EXISTS\s+([A-Za-z0-9_]+)", norm, re.IGNORECASE)
            assert m is not None
            db_name = m.group(1)
            self._state.databases.setdefault(db_name, {})
            self._state.migrations.setdefault(db_name, [])
        elif upper.startswith("CREATE TABLE IF NOT EXISTS"):
            db_name = self._conn.current_db or ""
            assert db_name in self._state.databases
            m = re.search(r"CREATE TABLE IF NOT EXISTS\s+([A-Za-z0-9_]+)", norm, re.IGNORECASE)
            assert m is not None
            table_name = m.group(1)
            if table_name not in self._state.databases[db_name]:
                cols, idx = _parse_columns_and_indexes_from_ddl(sql)
                self._state.databases[db_name][table_name] = {"columns": cols, "indexes": idx}
        elif upper.startswith("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES"):
            db_name = str(args[0]) if args else ""
            self._rows = [(t,) for t in self._state.databases.get(db_name, {})]
        elif upper.startswith("SELECT TABLE_NAME, COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS"):
            db_name = str(args[0]) if args else ""
            tables = self._state.databases.get(db_name, {})
            self._rows = [(t, c) for t, meta in tables.items() for c in sorted(meta["columns"])]
        elif upper.startswith("SELECT TABLE_NAME, INDEX_NAME FROM INFORMATION_SCHEMA.STATISTICS"):
            db_name = str(args[0]) if args else ""
            tables = self._state.databases.get(db_name, {})
            self._rows = [(t, i) for t, meta in tables.items() for i in sorted(meta["indexes"])]
        elif upper.startswith("SELECT VERSION, DESCRIPTION, CHECKSUM, APPLIED_BY, APPLIED_AT FROM SCHEMA_MIGRATIONS"):
            db_name = self._conn.current_db or ""
            self._rows = [
                (r["version"], r["description"], r["checksum"], r["applied_by"], r["applied_at"])
                for r in self._state.migrations.get(db_name, [])
            ]
        elif upper.startswith("SELECT VERSION, CHECKSUM FROM SCHEMA_MIGRATIONS"):
            db_name = self._conn.current_db or ""
            ver = str(args[0]) if args else ""
            self._rows = [
                (r["version"], r["checksum"])
                for r in self._state.migrations.get(db_name, [])
                if r["version"] == ver
            ]
        elif upper.startswith("INSERT INTO SCHEMA_MIGRATIONS"):
            db_name = self._conn.current_db or ""
            ver, desc, checksum, applied_by = args
            self._state.migrations.setdefault(db_name, []).append(
                {
                    "version": str(ver),
                    "description": str(desc),
                    "checksum": str(checksum),
                    "applied_by": str(applied_by),
                    "applied_at": self._now_str(),
                }
            )
            self.rowcount = 1
        elif upper.startswith("EXPLAIN "):
            self._handle_explain(norm)
        elif upper == "SELECT COUNT(*) FROM AUTH_USERS":
            self._ensure_table("auth_users")
            self._rows = [(len(self._state.users),)]
        elif upper == "SELECT COUNT(*) FROM AUTH_USERS WHERE ROLE = 'ADMIN' AND IS_ACTIVE = 1":
            self._ensure_table("auth_users")
            cnt = sum(
                1 for u in self._state.users.values() if u["role"] == "admin" and int(u["is_active"]) == 1
            )
            self._rows = [(cnt,)]
        elif upper == "SELECT ID FROM AUTH_USERS WHERE USERNAME = %S":
            self._ensure_table("auth_users")
            uname = str(args[0])
            self._rows = [
                (u["id"],) for u in self._state.users.values() if u["username"] == uname
            ]
        elif upper.startswith("INSERT INTO AUTH_USERS "):
            self._ensure_table("auth_users")
            uid, uname, display_name, role, pwd_hash, pwd_salt, is_active = args
            now_s = self._now_str()
            self._state.users[str(uid)] = {
                "id": str(uid),
                "username": str(uname),
                "display_name": str(display_name),
                "role": str(role),
                "password_hash": str(pwd_hash),
                "password_salt": str(pwd_salt),
                "is_active": int(is_active),
                "failed_attempts": 0,
                "locked_until": None,
                "last_login_at": None,
                "created_at": now_s,
                "updated_at": now_s,
            }
            self.rowcount = 1
        elif upper.startswith("SELECT ID, USERNAME, DISPLAY_NAME, ROLE, IS_ACTIVE, FAILED_ATTEMPTS, LOCKED_UNTIL, LAST_LOGIN_AT, CREATED_AT, UPDATED_AT FROM AUTH_USERS"):
            self._ensure_table("auth_users")
            if "WHERE ID = %S" in upper:
                uid = str(args[0])
                u = self._state.users.get(uid)
                if u is not None:
                    self._rows = [self._public_user_tuple(u)]
            else:
                ordered = sorted(self._state.users.values(), key=lambda x: x["created_at"])
                self._rows = [self._public_user_tuple(u) for u in ordered]
        elif upper.startswith("SELECT ID, USERNAME, DISPLAY_NAME, ROLE, PASSWORD_HASH, PASSWORD_SALT, IS_ACTIVE, FAILED_ATTEMPTS, LOCKED_UNTIL, LAST_LOGIN_AT, CREATED_AT, UPDATED_AT FROM AUTH_USERS WHERE USERNAME = %S"):
            self._ensure_table("auth_users")
            uname = str(args[0])
            for u in self._state.users.values():
                if u["username"] == uname:
                    self._rows = [
                        (
                            u["id"],
                            u["username"],
                            u["display_name"],
                            u["role"],
                            u["password_hash"],
                            u["password_salt"],
                            u["is_active"],
                            u["failed_attempts"],
                            u["locked_until"],
                            u["last_login_at"],
                            u["created_at"],
                            u["updated_at"],
                        )
                    ]
                    break
        elif upper == "UPDATE AUTH_USERS SET FAILED_ATTEMPTS = %S WHERE ID = %S":
            attempts, uid = args
            if str(uid) in self._state.users:
                self._state.users[str(uid)]["failed_attempts"] = int(attempts)
                self._state.users[str(uid)]["updated_at"] = self._now_str()
                self.rowcount = 1
        elif upper == "UPDATE AUTH_USERS SET FAILED_ATTEMPTS = %S, LOCKED_UNTIL = %S WHERE ID = %S":
            attempts, locked_until, uid = args
            if str(uid) in self._state.users:
                u = self._state.users[str(uid)]
                u["failed_attempts"] = int(attempts)
                u["locked_until"] = str(locked_until)
                u["updated_at"] = self._now_str()
                self.rowcount = 1
        elif upper == "UPDATE AUTH_USERS SET FAILED_ATTEMPTS = 0, LOCKED_UNTIL = NULL, LAST_LOGIN_AT = %S WHERE ID = %S":
            last_login_at, uid = args
            if str(uid) in self._state.users:
                u = self._state.users[str(uid)]
                u["failed_attempts"] = 0
                u["locked_until"] = None
                u["last_login_at"] = str(last_login_at)
                u["updated_at"] = self._now_str()
                self.rowcount = 1
        elif upper == "UPDATE AUTH_USERS SET IS_ACTIVE = %S WHERE ID = %S":
            is_active, uid = args
            if str(uid) in self._state.users:
                self._state.users[str(uid)]["is_active"] = int(is_active)
                self._state.users[str(uid)]["updated_at"] = self._now_str()
                self.rowcount = 1
        elif upper == "UPDATE AUTH_USERS SET PASSWORD_HASH = %S, PASSWORD_SALT = %S WHERE ID = %S":
            pwd_hash, pwd_salt, uid = args
            if str(uid) in self._state.users:
                u = self._state.users[str(uid)]
                u["password_hash"] = str(pwd_hash)
                u["password_salt"] = str(pwd_salt)
                u["updated_at"] = self._now_str()
                self.rowcount = 1
        elif upper.startswith("INSERT INTO AUTH_SESSIONS "):
            self._ensure_table("auth_sessions")
            sid, uid, token_sha256, dev_id, expires_at = args
            self._state.sessions[str(sid)] = {
                "id": str(sid),
                "user_id": str(uid),
                "token_sha256": str(token_sha256),
                "device_id": str(dev_id),
                "expires_at": str(expires_at),
                "revoked_at": None,
                "created_at": self._now_str(),
            }
            self.rowcount = 1
        elif upper.startswith("SELECT S.ID, S.USER_ID, S.DEVICE_ID, S.EXPIRES_AT, S.REVOKED_AT, U.USERNAME, U.DISPLAY_NAME, U.ROLE, U.IS_ACTIVE, U.LAST_LOGIN_AT, U.CREATED_AT, U.UPDATED_AT FROM AUTH_SESSIONS S JOIN AUTH_USERS U ON S.USER_ID = U.ID WHERE S.TOKEN_SHA256 = %S"):
            self._ensure_table("auth_sessions")
            token_sha = str(args[0])
            for s in self._state.sessions.values():
                if s["token_sha256"] == token_sha:
                    u = self._state.users.get(s["user_id"])
                    if u is not None:
                        self._rows = [
                            (
                                s["id"],
                                s["user_id"],
                                s["device_id"],
                                s["expires_at"],
                                s["revoked_at"],
                                u["username"],
                                u["display_name"],
                                u["role"],
                                u["is_active"],
                                u["last_login_at"],
                                u["created_at"],
                                u["updated_at"],
                            )
                        ]
                    break
        elif upper.startswith("SELECT S.USER_ID, U.USERNAME FROM AUTH_SESSIONS S LEFT JOIN AUTH_USERS U ON S.USER_ID = U.ID WHERE S.TOKEN_SHA256 = %S"):
            self._ensure_table("auth_sessions")
            token_sha = str(args[0])
            for s in self._state.sessions.values():
                if s["token_sha256"] == token_sha:
                    u = self._state.users.get(s["user_id"])
                    self._rows = [(s["user_id"], u["username"] if u else "")]
                    break
        elif upper == "UPDATE AUTH_SESSIONS SET REVOKED_AT = %S WHERE TOKEN_SHA256 = %S AND REVOKED_AT IS NULL":
            revoked_at, token_sha = args
            for s in self._state.sessions.values():
                if s["token_sha256"] == str(token_sha) and s["revoked_at"] is None:
                    s["revoked_at"] = str(revoked_at)
                    self.rowcount += 1
        elif upper == "UPDATE AUTH_SESSIONS SET REVOKED_AT = %S WHERE USER_ID = %S AND REVOKED_AT IS NULL":
            revoked_at, uid = args
            for s in self._state.sessions.values():
                if s["user_id"] == str(uid) and s["revoked_at"] is None:
                    s["revoked_at"] = str(revoked_at)
                    self.rowcount += 1
        elif upper.startswith("INSERT INTO AUTH_AUDIT_LOGS "):
            self._ensure_table("auth_audit_logs")
            uname, uid, action, dev_id, detail = args
            self._state.audit_logs.append(
                {
                    "id": self._state._audit_seq,
                    "username": str(uname),
                    "user_id": str(uid),
                    "action": str(action),
                    "device_id": str(dev_id),
                    "detail": str(detail),
                    "created_at": self._now_str(),
                }
            )
            self._state._audit_seq += 1
            self.rowcount = 1
        elif upper.startswith("SELECT ID, USERNAME, USER_ID, ACTION, DEVICE_ID, DETAIL, CREATED_AT FROM AUTH_AUDIT_LOGS ORDER BY CREATED_AT DESC LIMIT %S"):
            self._ensure_table("auth_audit_logs")
            limit = int(args[0])
            logs_desc = sorted(
                self._state.audit_logs,
                key=lambda item: (item["created_at"], item["id"]),
                reverse=True,
            )[:limit]
            self._rows = [
                (
                    item["id"],
                    item["username"],
                    item["user_id"],
                    item["action"],
                    item["device_id"],
                    item["detail"],
                    item["created_at"],
                )
                for item in logs_desc
            ]
        elif upper.startswith("INSERT INTO AUTH_INVITE_CODES "):
            self._ensure_table("auth_invite_codes")
            inv_id, code_sha, code_prefix, role, max_uses, note, created_by, expires_at = args
            if any(v["code_sha256"] == str(code_sha) for v in self._state.invites.values()):
                raise RuntimeError("Duplicate entry for key 'uk_aic_code_sha256'")
            self._state.invites[str(inv_id)] = {
                "id": str(inv_id),
                "code_sha256": str(code_sha),
                "code_prefix": str(code_prefix),
                "role": str(role),
                "max_uses": int(max_uses),
                "used_count": 0,
                "note": str(note),
                "created_by": str(created_by),
                "expires_at": str(expires_at) if expires_at is not None else None,
                "revoked_at": None,
                "created_at": self._now_str(),
            }
            self.rowcount = 1
        elif upper.startswith("SELECT ID, CODE_PREFIX, ROLE, MAX_USES, USED_COUNT, NOTE, CREATED_BY, EXPIRES_AT, REVOKED_AT, CREATED_AT FROM AUTH_INVITE_CODES ORDER BY CREATED_AT DESC"):
            self._ensure_table("auth_invite_codes")
            ordered = sorted(self._state.invites.values(), key=lambda x: x["created_at"], reverse=True)
            self._rows = [
                (
                    v["id"],
                    v["code_prefix"],
                    v["role"],
                    v["max_uses"],
                    v["used_count"],
                    v["note"],
                    v["created_by"],
                    v["expires_at"],
                    v["revoked_at"],
                    v["created_at"],
                )
                for v in ordered
            ]
        elif upper.startswith("SELECT ID, CODE_PREFIX, ROLE, MAX_USES, USED_COUNT, NOTE, CREATED_BY, EXPIRES_AT, REVOKED_AT, CREATED_AT FROM AUTH_INVITE_CODES WHERE CODE_SHA256 = %S"):
            self._ensure_table("auth_invite_codes")
            code_sha = str(args[0])
            for v in self._state.invites.values():
                if v["code_sha256"] == code_sha:
                    self._rows = [
                        (
                            v["id"],
                            v["code_prefix"],
                            v["role"],
                            v["max_uses"],
                            v["used_count"],
                            v["note"],
                            v["created_by"],
                            v["expires_at"],
                            v["revoked_at"],
                            v["created_at"],
                        )
                    ]
                    break
        elif upper == "UPDATE AUTH_INVITE_CODES SET USED_COUNT = USED_COUNT + 1 WHERE ID = %S AND REVOKED_AT IS NULL AND USED_COUNT < MAX_USES":
            inv_id = str(args[0])
            v = self._state.invites.get(inv_id)
            if v and v["revoked_at"] is None and int(v["used_count"]) < int(v["max_uses"]):
                v["used_count"] = int(v["used_count"]) + 1
                self.rowcount = 1
        elif upper == "UPDATE AUTH_INVITE_CODES SET REVOKED_AT = %S WHERE ID = %S AND REVOKED_AT IS NULL":
            revoked_at, inv_id = args
            v = self._state.invites.get(str(inv_id))
            if v and v["revoked_at"] is None:
                v["revoked_at"] = str(revoked_at)
                self.rowcount = 1
        else:
            raise AssertionError(f"未预期 SQL 语句: {sql_str}")

    def _ensure_table(self, table_name: str) -> None:
        db_name = self._conn.current_db or "biobank_auth"
        if table_name not in self._state.databases.get(db_name, {}):
            raise RuntimeError(f"Table '{db_name}.{table_name}' doesn't exist")

    @staticmethod
    def _public_user_tuple(u: Dict[str, Any]) -> Tuple[Any, ...]:
        return (
            u["id"],
            u["username"],
            u["display_name"],
            u["role"],
            u["is_active"],
            u["failed_attempts"],
            u["locked_until"],
            u["last_login_at"],
            u["created_at"],
            u["updated_at"],
        )

    def _handle_explain(self, norm_sql: str) -> None:
        if "auth_users" in norm_sql and "username" in norm_sql:
            self._rows = [("Point_Get_1", "1.00", "root", "table:auth_users, index:uk_au_username(username)", "handle:1")]
        elif "auth_sessions" in norm_sql and "token_sha256" in norm_sql:
            self._rows = [("Point_Get_1", "1.00", "root", "table:auth_sessions, index:uk_as_token_sha256(token_sha256)", "handle:1")]
        elif "auth_invite_codes" in norm_sql and "code_sha256" in norm_sql:
            self._rows = [("Point_Get_1", "1.00", "root", "table:auth_invite_codes, index:uk_aic_code_sha256(code_sha256)", "handle:1")]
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


class _FakeAuthConn:
    def __init__(self, state: _FakeAuthTiDBState, default_db: Optional[str] = None) -> None:
        self._state = state
        self.current_db: Optional[str] = default_db
        self._autocommit = True

    def select_db(self, db_name: str) -> None:
        if db_name not in self._state.databases:
            raise RuntimeError(f"Unknown database '{db_name}'")
        self.current_db = db_name

    def autocommit(self, flag: bool) -> None:
        self._autocommit = bool(flag)

    def cursor(self) -> _FakeAuthCursor:
        return _FakeAuthCursor(self._state, self)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _make_auth_config_service(tmp_path: Path, *, configure_auth: bool = True) -> Any:
    from src.backend.services.cloud_db_config_service import CloudDbConfigService

    svc = CloudDbConfigService(
        config_path=tmp_path / "config.json",
        secret_store_path=tmp_path / ".cloud_db_secrets.json",
    )
    if configure_auth:
        svc.save_profile(
            "auth",
            {
                "enabled": True,
                "provider": "tidb_cloud",
                "host": "auth-tidb.example.invalid",
                "port": 4000,
                "database": "biobank_auth",
                "username": "auth_service_user",
                "password": "MockAuthDbSecret#2026",
                "ssl_mode": "verify_identity",
            },
        )
    return svc


def test_auth_schema_registry_and_migrator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.services.cloud_db import (
        AUTH_SCHEMA_CHECKSUM,
        AUTH_SCHEMA_VERSION,
        AUTH_TABLES,
        SCHEMA_CHECKSUM,
        SCHEMA_VERSION,
        SYNC_TABLE_REGISTRY,
        apply_migrations,
        get_schema_meta,
        get_tables_for_profile,
        inspect_schema,
    )

    assert AUTH_SCHEMA_VERSION == "20261209_auth_v2"
    assert len(AUTH_SCHEMA_CHECKSUM) == 64
    assert len(AUTH_TABLES) == 5
    assert [t.name for t in AUTH_TABLES] == [
        "schema_migrations",
        "auth_users",
        "auth_sessions",
        "auth_invite_codes",
        "auth_audit_logs",
    ]
    assert all(not t.sync_enabled for t in AUTH_TABLES)
    for tbl in AUTH_TABLES:
        assert ("auth", tbl.name) not in SYNC_TABLE_REGISTRY

    # 确保现有双库 checksum 与版本零变动
    assert SCHEMA_VERSION == "20261207_v2_1"
    assert get_schema_meta("bacterial") == (SCHEMA_VERSION, SCHEMA_CHECKSUM)
    assert get_schema_meta("viral") == (SCHEMA_VERSION, SCHEMA_CHECKSUM)
    assert get_schema_meta("auth") == (AUTH_SCHEMA_VERSION, AUTH_SCHEMA_CHECKSUM)
    assert get_tables_for_profile("auth") == AUTH_TABLES

    state = _FakeAuthTiDBState()
    fake_pymysql = types.SimpleNamespace(connect=lambda **kwargs: _FakeAuthConn(state))
    monkeypatch.setitem(sys.modules, "pymysql", fake_pymysql)

    svc = _make_auth_config_service(tmp_path)
    res_apply = apply_migrations("auth", config_service=svc)
    assert res_apply["success"] is True
    assert res_apply["ok"] is True
    assert res_apply["schema_version"] == AUTH_SCHEMA_VERSION
    assert res_apply["schema_checksum"] == AUTH_SCHEMA_CHECKSUM
    assert len(res_apply["applied_tables"]) == 5
    assert res_apply["migration_recorded"] is True
    assert res_apply["schema_ready"] is True
    assert len(res_apply["explain_checks"]) == 3
    assert res_apply["explain_checks"][0]["expected_index"] == "uk_au_username"
    assert res_apply["explain_checks"][0]["index_hit"] is True
    assert res_apply["explain_checks"][1]["expected_index"] == "uk_as_token_sha256"
    assert res_apply["explain_checks"][1]["index_hit"] is True
    assert res_apply["explain_checks"][2]["expected_index"] == "uk_aic_code_sha256"
    assert res_apply["explain_checks"][2]["index_hit"] is True

    res_inspect = inspect_schema("auth", config_service=svc)
    assert res_inspect["success"] is True
    assert res_inspect["schema_version"] == AUTH_SCHEMA_VERSION
    assert res_inspect["schema_checksum"] == AUTH_SCHEMA_CHECKSUM
    assert res_inspect["schema_ready"] is True
    assert res_inspect["current_migration_applied"] is True


def test_outbox_auth_enabled_default_false_and_toggle(tmp_path: Path) -> None:
    from src.backend.services.cloud_db import outbox_store

    db_file = tmp_path / "strain.db"
    assert outbox_store.get_auth_enabled(db_path=db_file) is False

    res_on = outbox_store.set_auth_enabled(True, db_path=db_file)
    assert res_on["success"] is True
    assert res_on["ok"] is True
    assert res_on["auth_enabled"] is True
    assert outbox_store.get_auth_enabled(db_path=db_file) is True

    res_off = outbox_store.set_auth_enabled(False, db_path=db_file)
    assert res_off["auth_enabled"] is False
    assert outbox_store.get_auth_enabled(db_path=db_file) is False


def test_password_scrypt_hashing_and_constant_time_verify() -> None:
    from src.backend.services.cloud_db.auth_service import hash_password, verify_password

    pw = "LabStrongPass!2026"
    h1, s1 = hash_password(pw)
    h2, s2 = hash_password(pw)
    assert s1 != s2
    assert h1 != h2
    assert h1 != pw
    assert verify_password(pw, h1, s1) is True
    assert verify_password("WrongPass!2026", h1, s1) is False
    assert verify_password("", h1, s1) is False


def test_auth_status_unconfigured_unmigrated_and_ready(tmp_path: Path) -> None:
    from src.backend.services.cloud_db import auth_service

    db_file = tmp_path / "strain.db"
    unconf_svc = _make_auth_config_service(tmp_path, configure_auth=False)
    st_unconf = auth_service.get_auth_status(config_service=unconf_svc, db_path=db_file)
    assert st_unconf["success"] is True
    assert st_unconf["ok"] is True
    assert st_unconf["auth_enabled"] is False
    assert st_unconf["profile_configured"] is False
    assert st_unconf["profile_enabled"] is False
    assert st_unconf["schema_ready"] is False
    assert st_unconf["user_count"] == 0
    assert st_unconf["admin_initialized"] is False
    assert st_unconf["probe_error"] != ""

    # 远端建库但未建表
    state = _FakeAuthTiDBState()
    state.databases["biobank_auth"] = {}
    conf_svc = _make_auth_config_service(tmp_path, configure_auth=True)
    st_nomig = auth_service.get_auth_status(
        config_service=conf_svc,
        db_path=db_file,
        connection_factory=lambda: _FakeAuthConn(state, "biobank_auth"),
    )
    assert st_nomig["success"] is True
    assert st_nomig["profile_configured"] is True
    assert st_nomig["profile_enabled"] is True
    assert st_nomig["schema_ready"] is False
    assert st_nomig["user_count"] == 0

    # 建表后探测就绪
    state.bootstrap_auth_tables("biobank_auth")
    st_ready = auth_service.get_auth_status(
        config_service=conf_svc,
        db_path=db_file,
        connection_factory=lambda: _FakeAuthConn(state, "biobank_auth"),
    )
    assert st_ready["success"] is True
    assert st_ready["schema_ready"] is True
    assert st_ready["user_count"] == 0
    assert st_ready["admin_initialized"] is False


def test_bootstrap_create_list_login_lockout_session_and_last_admin_protection(
    tmp_path: Path,
) -> None:
    from src.backend.services.cloud_db import auth_service, outbox_store

    db_file = tmp_path / "strain.db"
    svc = _make_auth_config_service(tmp_path)
    state = _FakeAuthTiDBState()
    state.bootstrap_auth_tables("biobank_auth")

    def _conn_factory() -> _FakeAuthConn:
        return _FakeAuthConn(state, "biobank_auth")

    # 1. 首次初始化管理员
    boot = auth_service.bootstrap_admin(
        "lab_admin",
        "AdminPass#2026",
        display_name="实验室管理员",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert boot["success"] is True
    assert boot["ok"] is True
    assert boot["user"]["username"] == "lab_admin"
    assert boot["user"]["role"] == "admin"
    assert "password_hash" not in boot["user"]
    assert "password_salt" not in boot["user"]
    admin_id = boot["user"]["id"]

    # 重复初始化应拒绝
    boot_dup = auth_service.bootstrap_admin(
        "lab_admin_2",
        "AdminPass#2026",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert boot_dup["success"] is False
    assert boot_dup["error_code"] == "admin_already_exists"

    # 2. 创建普通成员 & 校验输入 & 重名拦截
    bad_user = auth_service.create_user(
        "x",
        "12345678",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert bad_user["success"] is False

    bad_role = auth_service.create_user(
        "researcher_1",
        "MemberPass#2026",
        role="superuser",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert bad_role["success"] is False

    created = auth_service.create_user(
        "researcher_1",
        "MemberPass#2026",
        display_name="张研究员",
        role="member",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert created["success"] is True
    member_id = created["user"]["id"]

    dup_user = auth_service.create_user(
        "researcher_1",
        "MemberPass#2026",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert dup_user["success"] is False
    assert dup_user["error_code"] == "username_exists"

    # 3. 列表脱敏校验
    listed = auth_service.list_users(config_service=svc, connection_factory=_conn_factory)
    assert listed["success"] is True
    assert len(listed["users"]) == 2
    for u in listed["users"]:
        assert "password_hash" not in u
        assert "password_salt" not in u

    # 4. 登录成功、SHA-256 会话落库、操作员同步
    login_ok = auth_service.login(
        "researcher_1",
        "MemberPass#2026",
        sync_operator=True,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert login_ok["success"] is True
    assert login_ok["ok"] is True
    token = login_ok["token"]
    assert len(token) >= 20
    assert login_ok["operator_synced"] is True
    assert outbox_store.get_operator_name(db_path=db_file) == "张研究员"

    token_sha = hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert any(s["token_sha256"] == token_sha for s in state.sessions.values())
    # 绝不存明文 token
    assert all(s["token_sha256"] != token for s in state.sessions.values())

    # 5. 验证会话
    verified = auth_service.verify_session(
        token, config_service=svc, connection_factory=_conn_factory
    )
    assert verified["success"] is True
    assert verified["authenticated"] is True
    assert verified["user"]["username"] == "researcher_1"

    # 6. 5 次密码错误锁定 15 分钟
    for attempt in range(1, 5):
        bad_login = auth_service.login(
            "researcher_1",
            "WrongSecret#999",
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        )
        assert bad_login["success"] is False
        assert bad_login["error_code"] == "invalid_credentials"
        assert bad_login["failed_attempts"] == attempt

    fifth = auth_service.login(
        "researcher_1",
        "WrongSecret#999",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert fifth["success"] is False
    assert fifth["error_code"] == "account_locked"

    # 锁定期间即使密码正确也拒绝登录
    during_lock = auth_service.login(
        "researcher_1",
        "MemberPass#2026",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert during_lock["success"] is False
    assert during_lock["error_code"] == "account_locked"

    # 模拟锁定过期后登录成功，清零 failed_attempts
    state.users[member_id]["locked_until"] = (
        datetime.now(timezone.utc) - timedelta(minutes=1)
    ).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    relogin = auth_service.login(
        "researcher_1",
        "MemberPass#2026",
        sync_operator=False,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert relogin["success"] is True
    assert state.users[member_id]["failed_attempts"] == 0
    assert state.users[member_id]["locked_until"] is None
    token2 = relogin["token"]

    # 7. 修改密码吊销全部旧会话
    chg = auth_service.change_password(
        "researcher_1",
        "MemberPass#2026",
        "NewMemberPass#2027",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert chg["success"] is True
    assert (
        auth_service.verify_session(
            token2, config_service=svc, connection_factory=_conn_factory
        )["authenticated"]
        is False
    )

    # 8. 新密码登录并登出
    relogin2 = auth_service.login(
        "researcher_1",
        "NewMemberPass#2027",
        sync_operator=False,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert relogin2["success"] is True
    token3 = relogin2["token"]
    logged_out = auth_service.logout(
        token3, config_service=svc, db_path=db_file, connection_factory=_conn_factory
    )
    assert logged_out["success"] is True
    assert (
        auth_service.verify_session(
            token3, config_service=svc, connection_factory=_conn_factory
        )["authenticated"]
        is False
    )

    # 9. 最后一个活跃管理员保护
    last_admin_deny = auth_service.set_user_active(
        admin_id,
        False,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert last_admin_deny["success"] is False
    assert last_admin_deny["error_code"] == "last_admin_protected"

    # 10. 停用普通用户自动吊销其会话并拒绝登录
    relogin3 = auth_service.login(
        "researcher_1",
        "NewMemberPass#2027",
        sync_operator=False,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    token4 = relogin3["token"]
    disabled = auth_service.set_user_active(
        member_id,
        False,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert disabled["success"] is True
    assert disabled["user"]["is_active"] is False
    assert (
        auth_service.verify_session(
            token4, config_service=svc, connection_factory=_conn_factory
        )["authenticated"]
        is False
    )
    deny_disabled = auth_service.login(
        "researcher_1",
        "NewMemberPass#2027",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert deny_disabled["success"] is False
    assert deny_disabled["error_code"] == "account_disabled"


def test_auth_routes_thin_layer_and_no_api_server_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 分层校验：src/backend/routes/auth.py 禁止导入 src.backend.api_server
    route_file = Path("src/backend/routes/auth.py")
    tree = ast.parse(route_file.read_text(encoding="utf-8"), filename=str(route_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "api_server" not in alias.name
        elif isinstance(node, ast.ImportFrom):
            assert "api_server" not in (node.module or "")

    from src.backend.routes.auth import router as auth_router
    from src.backend.services.cloud_db import auth_service

    state = _FakeAuthTiDBState()
    state.bootstrap_auth_tables("biobank_auth")
    db_file = tmp_path / "strain.db"
    svc = _make_auth_config_service(tmp_path)

    def _conn_factory() -> _FakeAuthConn:
        return _FakeAuthConn(state, "biobank_auth")

    orig_get_status = auth_service.get_auth_status

    orig_set_enabled = auth_service.set_auth_enabled
    orig_boot = auth_service.bootstrap_admin
    orig_login = auth_service.login
    orig_verify = auth_service.verify_session
    orig_logout = auth_service.logout
    orig_chg = auth_service.change_password
    orig_list = auth_service.list_users
    orig_create = auth_service.create_user
    orig_active = auth_service.set_user_active

    monkeypatch.setattr(
        auth_service,
        "get_auth_status",
        lambda: orig_get_status(
            config_service=svc, db_path=db_file, connection_factory=_conn_factory
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "set_auth_enabled",
        lambda enabled: orig_set_enabled(
            enabled, db_path=db_file, config_service=svc, connection_factory=_conn_factory
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "bootstrap_admin",
        lambda username, password, display_name="管理员": orig_boot(
            username,
            password,
            display_name=display_name,
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "login",
        lambda username, password, device_id="", remember_days=7, sync_operator=True: orig_login(
            username,
            password,
            device_id=device_id,
            remember_days=remember_days,
            sync_operator=sync_operator,
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "verify_session",
        lambda token: orig_verify(
            token, config_service=svc, connection_factory=_conn_factory
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "logout",
        lambda token: orig_logout(
            token, config_service=svc, db_path=db_file, connection_factory=_conn_factory
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "change_password",
        lambda username, old_password, new_password: orig_chg(
            username,
            old_password,
            new_password,
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "list_users",
        lambda: orig_list(config_service=svc, connection_factory=_conn_factory),
    )
    monkeypatch.setattr(
        auth_service,
        "create_user",
        lambda username, password, display_name="", role="member": orig_create(
            username,
            password,
            display_name=display_name,
            role=role,
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        ),
    )
    monkeypatch.setattr(
        auth_service,
        "set_user_active",
        lambda user_id, is_active: orig_active(
            user_id,
            is_active,
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        ),
    )

    app = FastAPI()
    app.include_router(auth_router)
    client = TestClient(app)

    r_status = client.get("/api/auth/status")
    assert r_status.status_code == 200
    assert r_status.json()["auth_enabled"] is False

    r_toggle = client.post("/api/auth/toggle", json={"enabled": True})
    assert r_toggle.status_code == 200
    assert r_toggle.json()["auth_enabled"] is True

    r_boot = client.post(
        "/api/auth/bootstrap_admin",
        json={"username": "route_admin", "password": "RouteAdmin#2026", "display_name": "超管"},
    )
    assert r_boot.status_code == 200
    assert r_boot.json()["success"] is True

    r_create = client.post(
        "/api/auth/users",
        json={
            "username": "route_member",
            "password": "RouteMember#2026",
            "display_name": "测试员",
            "role": "member",
        },
    )
    assert r_create.status_code == 200
    member_id = r_create.json()["user"]["id"]

    r_users = client.get("/api/auth/users")
    assert r_users.status_code == 200
    assert len(r_users.json()["users"]) == 2

    r_login = client.post(
        "/api/auth/login",
        json={"username": "route_member", "password": "RouteMember#2026"},
    )
    assert r_login.status_code == 200
    token = r_login.json()["token"]

    r_me_hdr = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r_me_hdr.status_code == 200
    assert r_me_hdr.json()["authenticated"] is True

    r_me_qry = client.get(f"/api/auth/me?token={token}")
    assert r_me_qry.status_code == 200
    assert r_me_qry.json()["authenticated"] is True

    r_chg = client.post(
        "/api/auth/change_password",
        json={
            "username": "route_member",
            "old_password": "RouteMember#2026",
            "new_password": "RouteMember#2027",
        },
    )
    assert r_chg.status_code == 200
    assert r_chg.json()["success"] is True

    r_login2 = client.post(
        "/api/auth/login",
        json={"username": "route_member", "password": "RouteMember#2027"},
    )
    token2 = r_login2.json()["token"]

    r_logout = client.post(
        "/api/auth/logout",
        headers={"Authorization": f"Bearer {token2}"},
    )
    assert r_logout.status_code == 200
    assert r_logout.json()["success"] is True

    r_active = client.post(
        f"/api/auth/users/{member_id}/active",
        json={"is_active": False},
    )
    assert r_active.status_code == 200
    assert r_active.json()["user"]["is_active"] is False


def test_auth_invite_registration_pending_approval_and_audit_logs(tmp_path: Path) -> None:
    from src.backend.services.cloud_db import auth_registration_service, auth_service

    state = _FakeAuthTiDBState()
    state.bootstrap_auth_tables()
    svc = _make_auth_config_service(tmp_path)
    db_file = tmp_path / "strain.db"

    def _conn_factory() -> _FakeAuthConn:
        return _FakeAuthConn(state, default_db="biobank_auth")

    # 1. 先初始化管理员
    boot = auth_service.bootstrap_admin(
        "lab_admin",
        "LabAdmin#2026",
        display_name="实验室管理员",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert boot["success"] is True

    # 2. 签发一次性邀请码（仅返回一次明文，数据库只存 SHA-256）
    inv_res = auth_registration_service.create_invite_code(
        role="member",
        max_uses=1,
        expires_days=7,
        note="2026级新成员",
        created_by="lab_admin",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert inv_res["success"] is True
    raw_code = inv_res["invite_code"]
    assert raw_code.startswith("BIO-")
    invite_id = inv_res["invite"]["id"]
    stored = state.invites[invite_id]
    assert stored["code_sha256"] == hashlib.sha256(raw_code.encode("utf-8")).hexdigest()
    assert raw_code not in str(stored)

    # 3. 持邀请码注册 -> 立即激活并签发会话令牌（免等待审批）
    reg_ok = auth_registration_service.register_user(
        username="alice_bio",
        password="AliceUser#2026",
        display_name="爱丽丝",
        invite_code=raw_code,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert reg_ok["success"] is True
    assert reg_ok["verified"] is True
    assert reg_ok["pending_approval"] is False
    assert reg_ok["user"]["role"] == "member"
    assert reg_ok["user"]["is_active"] is True
    assert reg_ok.get("token")

    me_ok = auth_service.verify_session(
        reg_ok["token"],
        config_service=svc,
        connection_factory=_conn_factory,
    )
    assert me_ok["authenticated"] is True
    assert me_ok["user"]["username"] == "alice_bio"

    # 4. 一次性邀请码再次使用应被拒绝
    reg_exhausted = auth_registration_service.register_user(
        username="bob_bio",
        password="BobUser#2026",
        display_name="鲍勃",
        invite_code=raw_code,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert reg_exhausted["success"] is False
    assert reg_exhausted["error_code"] == "invite_exhausted"

    # 5. 签发第二个邀请码后立即吊销，吊销后不可用于注册
    inv2 = auth_registration_service.create_invite_code(
        role="viewer",
        max_uses=5,
        expires_days=3,
        note="临时访客",
        created_by="lab_admin",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    rev_res = auth_registration_service.revoke_invite_code(
        inv2["invite"]["id"],
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert rev_res["success"] is True
    assert rev_res["revoked"] is True

    reg_revoked = auth_registration_service.register_user(
        username="charlie_bio",
        password="Charlie#2026",
        display_name="查理",
        invite_code=inv2["invite_code"],
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert reg_revoked["success"] is False
    assert reg_revoked["error_code"] == "invite_revoked"

    # 6. 无邀请码提交自助注册申请 -> 创建 is_active=0 待审核账号，未批准前禁止登录
    reg_pending = auth_registration_service.register_user(
        username="david_bio",
        password="DavidUser#2026",
        display_name="大卫",
        invite_code="",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert reg_pending["success"] is True
    assert reg_pending["verified"] is False
    assert reg_pending["pending_approval"] is True
    assert reg_pending["user"]["is_active"] is False
    assert not reg_pending.get("token")

    login_blocked = auth_service.login(
        "david_bio",
        "DavidUser#2026",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert login_blocked["success"] is False
    assert login_blocked["error_code"] == "account_disabled"

    # 7. 管理员审批激活后即可正常登录验证
    approve_res = auth_service.set_user_active(
        reg_pending["user"]["id"],
        True,
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert approve_res["success"] is True
    login_ok = auth_service.login(
        "david_bio",
        "DavidUser#2026",
        config_service=svc,
        db_path=db_file,
        connection_factory=_conn_factory,
    )
    assert login_ok["success"] is True
    assert login_ok["token"]

    # 8. 邀请码列表脱敏 & 审计日志完整留痕
    inv_list = auth_registration_service.list_invite_codes(
        config_service=svc,
        connection_factory=_conn_factory,
    )
    assert inv_list["success"] is True
    assert len(inv_list["invites"]) == 2
    assert all("code_sha256" not in item for item in inv_list["invites"])

    logs_res = auth_registration_service.list_audit_logs(
        limit=20,
        config_service=svc,
        connection_factory=_conn_factory,
    )
    assert logs_res["success"] is True
    actions = {item["action"] for item in logs_res["logs"]}
    assert {"invite_create", "register_invite", "invite_revoke", "register_pending", "login_ok"} <= actions


def test_auth_registration_and_invite_fastapi_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.routes.auth import router as auth_router
    from src.backend.services.cloud_db import auth_registration_service, auth_service

    state = _FakeAuthTiDBState()
    state.bootstrap_auth_tables()
    svc = _make_auth_config_service(tmp_path)
    db_file = tmp_path / "strain.db"

    def _conn_factory() -> _FakeAuthConn:
        return _FakeAuthConn(state, default_db="biobank_auth")

    orig_boot = auth_service.bootstrap_admin
    orig_reg = auth_registration_service.register_user
    orig_create_inv = auth_registration_service.create_invite_code
    orig_list_inv = auth_registration_service.list_invite_codes
    orig_revoke_inv = auth_registration_service.revoke_invite_code
    orig_logs = auth_registration_service.list_audit_logs

    monkeypatch.setattr(
        auth_service,
        "bootstrap_admin",
        lambda u, p, d="管理员": orig_boot(u, p, display_name=d, config_service=svc, db_path=db_file, connection_factory=_conn_factory),
    )
    monkeypatch.setattr(
        auth_registration_service,
        "register_user",
        lambda username, password, display_name="", invite_code="", device_id="", remember_days=7, sync_operator=True: orig_reg(
            username=username,
            password=password,
            display_name=display_name,
            invite_code=invite_code,
            device_id=device_id,
            remember_days=remember_days,
            sync_operator=sync_operator,
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        ),
    )
    monkeypatch.setattr(
        auth_registration_service,
        "create_invite_code",
        lambda role="member", max_uses=1, expires_days=7, note="", created_by="admin": orig_create_inv(
            role=role,
            max_uses=max_uses,
            expires_days=expires_days,
            note=note,
            created_by=created_by,
            config_service=svc,
            db_path=db_file,
            connection_factory=_conn_factory,
        ),
    )
    monkeypatch.setattr(
        auth_registration_service,
        "list_invite_codes",
        lambda: orig_list_inv(config_service=svc, connection_factory=_conn_factory),
    )
    monkeypatch.setattr(
        auth_registration_service,
        "revoke_invite_code",
        lambda invite_id: orig_revoke_inv(invite_id, config_service=svc, db_path=db_file, connection_factory=_conn_factory),
    )
    monkeypatch.setattr(
        auth_registration_service,
        "list_audit_logs",
        lambda limit=50: orig_logs(limit=limit, config_service=svc, connection_factory=_conn_factory),
    )

    app = FastAPI()
    app.include_router(auth_router)
    client = TestClient(app)

    assert client.post(
        "/api/auth/bootstrap_admin",
        json={"username": "admin_r", "password": "AdminRoute#2026", "display_name": "超管"},
    ).json()["success"] is True

    r_inv = client.post(
        "/api/auth/invites",
        json={"role": "member", "max_uses": 2, "expires_days": 7, "note": "路由测试"},
    )
    assert r_inv.status_code == 200
    inv_data = r_inv.json()
    assert inv_data["success"] is True
    code = inv_data["invite_code"]
    inv_id = inv_data["invite"]["id"]

    r_reg = client.post(
        "/api/auth/register",
        json={"username": "new_user_r", "password": "NewUser#2026", "display_name": "新成员", "invite_code": code},
    )
    assert r_reg.status_code == 200
    assert r_reg.json()["verified"] is True
    assert r_reg.json()["token"]

    r_list = client.get("/api/auth/invites")
    assert r_list.status_code == 200
    assert len(r_list.json()["invites"]) == 1

    r_rev = client.post(f"/api/auth/invites/{inv_id}/revoke")
    assert r_rev.status_code == 200
    assert r_rev.json()["revoked"] is True

    r_logs = client.get("/api/auth/audit_logs?limit=10")
    assert r_logs.status_code == 200
    assert r_logs.json()["success"] is True
    assert len(r_logs.json()["logs"]) >= 3
