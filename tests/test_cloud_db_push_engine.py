# -*- coding: utf-8 -*-
"""Cloud DB Push Engine 离线单元测试（覆盖 T01/T02/T05/T06/T07/T10、开关/预演/重连/非 id 主键）。"""

from __future__ import annotations

import copy
import datetime
import json
import re
import sys
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import pytest

from src.backend.services.cloud_db.schema_registry import SYNC_TABLE_REGISTRY

pytestmark = pytest.mark.offline

_FOUR_MIB = 4 * 1024 * 1024
_TWO_MIB = 2 * 1024 * 1024


class _MockIntegrityError(Exception):
    """模拟 PyMySQL 1062 唯一键/主键重复异常。"""

    def __init__(self, msg: str) -> None:
        super().__init__(1062, msg)
        self.args = (1062, msg)


class _FakeOutboxStore:
    """实现与 Worker A outbox_store.py 精确对称的内存假模块。"""

    DEFAULT_STRAIN_DB_PATH = Path("mock_strain.db")
    DEFAULT_SEQUENCES_DB_PATH = Path("mock_sequences.db")

    def __init__(self, *, device_id: str = "dev-test-01", sync_enabled: bool = True) -> None:
        self.device_id = device_id
        self.sync_enabled = sync_enabled
        self.items_by_target: Dict[str, List[Dict[str, Any]]] = {"bacterial": [], "viral": []}
        self.marked_updates: List[Tuple[List[str], str, str, str]] = []
        self.conflicts: List[Dict[str, Any]] = []
        self.last_summaries: Dict[str, Dict[str, Any]] = {}
        self.snapshot_enqueued: List[str] = []
        self.requeue_calls: List[str] = []

    def requeue_failed_outbox(self, db_target: str, *, db_path: Any = None) -> int:
        self.requeue_calls.append(db_target)
        return 0

    def get_device_id(self, db_path: Any = None) -> str:
        return self.device_id

    def get_sync_enabled(self, db_path: Any = None) -> bool:
        return self.sync_enabled

    def fold_pending_outbox(
        self, db_target: str, *, limit: int = 1000, db_path: Any = None
    ) -> List[Dict[str, Any]]:
        rows = [copy.deepcopy(x) for x in self.items_by_target.get(db_target, [])]
        return rows[:limit]

    def mark_outbox_items(
        self,
        change_ids: List[str],
        status: str,
        *,
        error_code: str = "",
        error_message: str = "",
        db_path: Any = None,
    ) -> int:
        self.marked_updates.append((list(change_ids), status, error_code, error_message))
        return len(change_ids)

    def record_conflict(
        self,
        *,
        db_target: str,
        table_name: str,
        entity_id: str,
        conflict_type: str,
        message: str,
        local_sync_version: Optional[int] = None,
        remote_sync_version: Optional[int] = None,
        local_summary: Optional[Dict[str, Any]] = None,
        remote_summary: Optional[Dict[str, Any]] = None,
        db_path: Any = None,
    ) -> str:
        cid = f"conf-{len(self.conflicts) + 1}"
        self.conflicts.append(
            {
                "id": cid,
                "db_target": db_target,
                "table_name": table_name,
                "entity_id": entity_id,
                "conflict_type": conflict_type,
                "message": message,
                "local_sync_version": local_sync_version,
                "remote_sync_version": remote_sync_version,
                "local_summary": local_summary,
                "remote_summary": remote_summary,
            }
        )
        return cid

    def save_last_push_summary(
        self, db_target: str, summary: Dict[str, Any], *, db_path: Any = None
    ) -> None:
        self.last_summaries[db_target] = copy.deepcopy(summary)

    def enqueue_local_snapshot(
        self,
        db_target: str,
        *,
        strain_db_path: Any = None,
        sequences_db_path: Any = None,
        db_path: Any = None,
    ) -> Dict[str, Any]:
        self.snapshot_enqueued.append(db_target)
        return {"enqueued": len(self.items_by_target.get(db_target, []))}


class _FakeRowMapper:
    """实现与 Worker A row_mapper.py 精确对称的校验与降级规则。"""

    def __init__(self, local_rows_by_target: Optional[Dict[str, Dict[str, List[Dict[str, Any]]]]] = None) -> None:
        self.local_rows_by_target = local_rows_by_target or {}

    def validate_and_normalize_row(
        self, db_target: str, table_name: str, row: Dict[str, Any]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        data = copy.deepcopy(row)
        is_deleted = data.get("deleted_at") is not None and str(data.get("deleted_at")).strip() != ""
        if table_name in ("bacterial_samples", "viral_samples") and not is_deleted:
            sample_code = str(data.get("sample_code") or "").strip()
            if sample_code.startswith("TMP-"):
                return None, {
                    "error_code": "temp_sample_code_blocked",
                    "message": f"临时样本编号 {sample_code} 禁止同步至云端",
                }
        if table_name in ("bacterial_sequences", "viral_sequences"):
            seq_text = data.get("sequence_text")
            if isinstance(seq_text, str) and len(seq_text.encode("utf-8")) > _TWO_MIB:
                data["sequence_text"] = None
        payload_bytes = len(json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"))
        if payload_bytes >= _FOUR_MIB:
            return None, {
                "error_code": "row_payload_too_large",
                "message": f"单行 UTF-8 载荷 {payload_bytes} 字节超过 4 MiB 安全上限",
            }
        return data, None

    def is_sequence_degraded(self, raw_row: Dict[str, Any], normalized_row: Dict[str, Any]) -> bool:
        raw_seq = raw_row.get("sequence_text")
        norm_seq = normalized_row.get("sequence_text")
        return bool(isinstance(raw_seq, str) and raw_seq and norm_seq is None)

    def extract_local_rows_for_target(
        self, db_target: str, *, strain_db_path: Any, sequences_db_path: Any = None
    ) -> Dict[str, List[Dict[str, Any]]]:
        return copy.deepcopy(self.local_rows_by_target.get(db_target, {}))


def _compute_generated_fields(table_name: str, row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    is_active = out.get("deleted_at") is None
    if table_name in ("bacterial_samples", "viral_samples"):
        out["active_sample_code"] = out.get("sample_code") if is_active else None
    elif table_name == "sample_slot_occupancies":
        if is_active and out.get("box_id") and out.get("slot_number") is not None:
            out["active_slot_key"] = f"{out['box_id']}#{int(out['slot_number']):03d}"
        else:
            out["active_slot_key"] = None
    elif table_name == "phage_host_assays":
        ext_key = str(out.get("external_row_key") or "")
        out["active_external_row_key"] = ext_key if (is_active and ext_key) else None
    elif table_name == "sample_analysis_links":
        if is_active and out.get("sample_id") and out.get("module") and out.get("task_id"):
            out["active_link_key"] = f"{out['sample_id']}:{out['module']}:{out['task_id']}"
        else:
            out["active_link_key"] = None
    return out


class _InMemoryTiDB:
    """支持生成列唯一键、乐观锁 rowcount 与钩子注入的内存 TiDB 模拟后端。"""

    def __init__(self, profile_id: str = "bacterial") -> None:
        self.profile_id = profile_id
        self.tables: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self.savepoints: Dict[str, Dict[str, Dict[str, Dict[str, Any]]]] = {}
        self.missing_tables: Set[str] = set()
        self.sync_runs: List[Dict[str, Any]] = []
        self.executed_sqls: List[str] = []
        self.open_count = 0
        self.close_count = 0
        self.commit_count = 0
        self.rollback_count = 0
        self.before_execute_hook: Optional[Callable[[str, Tuple[Any, ...], "_InMemoryTiDB"], None]] = None

    def seed_row(self, table_name: str, row: Dict[str, Any]) -> None:
        pk_col = self._pk_col(table_name)
        stored = _compute_generated_fields(table_name, row)
        stored.setdefault("sync_version", 1)
        stored.setdefault("deleted_at", None)
        self.tables.setdefault(table_name, {})[str(stored[pk_col])] = stored

    def _pk_col(self, table_name: str) -> str:
        spec = SYNC_TABLE_REGISTRY.get((self.profile_id, table_name))
        if spec:
            return str(spec["pk_col"])
        return "id"

    def _sec_col(self, table_name: str) -> Optional[str]:
        return {
            "bacterial_samples": "active_sample_code",
            "viral_samples": "active_sample_code",
            "sample_slot_occupancies": "active_slot_key",
            "phage_host_assays": "active_external_row_key",
            "sample_analysis_links": "active_link_key",
        }.get(table_name)

    def connection_factory(self) -> "_MockConnection":
        self.open_count += 1
        return _MockConnection(self)


def _split_sql_value_tuples(values_body: str) -> List[str]:
    groups: List[str] = []
    depth = 0
    start = -1
    in_quote = False
    escape = False
    for idx, ch in enumerate(values_body):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_quote:
            escape = True
            continue
        if ch == "'":
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if ch == "(":
            if depth == 0:
                start = idx + 1
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and start >= 0:
                groups.append(values_body[start:idx])
                start = -1
    return groups


class _MockCursor:
    def __init__(self, db: _InMemoryTiDB, conn: Optional["_MockConnection"] = None) -> None:
        self._db = db
        self._conn = conn
        self._rows: List[Tuple[Any, ...]] = []
        self.description: Optional[List[Tuple[Any, ...]]] = None
        self.rowcount: int = 0

    def __enter__(self) -> "_MockCursor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        if self._conn is not None and self._conn.broken:
            raise _MockInterfaceError(0, "")
        args = tuple(params) if params is not None else ()
        self._db.executed_sqls.append(sql)
        if self._db.before_execute_hook is not None:
            self._db.before_execute_hook(sql, args, self._db)

        stripped = sql.strip()
        upper = stripped.upper()
        self.rowcount = 0
        self._rows = []
        self.description = None

        if upper.startswith("USE "):
            return
        if upper.startswith("SAVEPOINT "):
            sp_name = stripped.split(None, 1)[1].strip().strip("`")
            self._db.savepoints[sp_name] = copy.deepcopy(self._db.tables)
            return
        if upper.startswith("ROLLBACK TO SAVEPOINT "):
            sp_name = stripped.split(None, 3)[3].strip().strip("`")
            if sp_name in self._db.savepoints:
                self._db.tables = copy.deepcopy(self._db.savepoints[sp_name])
            return
        if upper.startswith("RELEASE SAVEPOINT "):
            sp_name = stripped.split(None, 2)[2].strip().strip("`")
            self._db.savepoints.pop(sp_name, None)
            return
        if upper.startswith("CREATE TABLE "):
            m_ct = re.search(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`([^`]+)`", stripped, re.IGNORECASE)
            if m_ct:
                tbl = m_ct.group(1)
                self._db.missing_tables.discard(tbl)
                self._db.tables.setdefault(tbl, {})
            return
        if upper.startswith("SELECT "):
            self._handle_select(stripped, args)
            return
        if upper.startswith("INSERT INTO "):
            self._handle_insert(stripped, args)
            return
        if upper.startswith("UPDATE "):
            self._handle_update(stripped, args)
            return

    def _check_table_exists(self, table_name: str) -> None:
        if table_name in self._db.missing_tables:
            exc = Exception(1146, f"Table '{self._db.profile_id}.{table_name}' doesn't exist")
            exc.args = (1146, f"Table '{self._db.profile_id}.{table_name}' doesn't exist")
            raise exc

    def _handle_select(self, sql: str, args: Tuple[Any, ...]) -> None:
        union_parts = re.split(r"\s+UNION(?:\s+ALL)?\s+", sql, flags=re.IGNORECASE)
        if len(union_parts) > 1:
            arg_idx = 0
            merged_rows: List[Tuple[Any, ...]] = []
            seen_tuples: Set[Tuple[Any, ...]] = set()
            final_desc: Optional[List[Tuple[Any, ...]]] = None
            for part in union_parts:
                ph_cnt = part.count("%s")
                sub_args = args[arg_idx : arg_idx + ph_cnt]
                arg_idx += ph_cnt
                self._handle_select(part.strip(), sub_args)
                final_desc = self.description
                for r in self._rows:
                    if r not in seen_tuples:
                        seen_tuples.add(r)
                        merged_rows.append(r)
            self.description = final_desc
            self._rows = merged_rows
            return

        m = re.search(r"SELECT\s+(.+?)\s+FROM\s+`([^`]+)`(?:\s+WHERE\s+(.+))?$", sql, re.IGNORECASE | re.DOTALL)
        assert m, f"Unsupported SELECT: {sql}"
        cols_raw, table_name, where_clause = m.group(1), m.group(2), m.group(3)
        self._check_table_exists(table_name)
        cols = [c.strip().strip("`") for c in cols_raw.split(",")]
        table_rows = list(self._db.tables.get(table_name, {}).values())

        matched: List[Dict[str, Any]] = []
        if not where_clause:
            matched = table_rows
        else:
            # 支持 `col1` IN (...) OR `col2` IN (...) 或 `col` = %s
            clauses = re.split(r"\s+OR\s+", where_clause, flags=re.IGNORECASE)
            arg_idx = 0
            predicates: List[Tuple[str, List[Any]]] = []
            for clause in clauses:
                in_m = re.search(r"`([^`]+)`\s+IN\s*\(([^)]+)\)", clause, re.IGNORECASE)
                if in_m:
                    col = in_m.group(1)
                    cnt = len(in_m.group(2).split(","))
                    vals = list(args[arg_idx : arg_idx + cnt])
                    arg_idx += cnt
                    predicates.append((col, vals))
                    continue
                eq_m = re.search(r"`([^`]+)`\s*=\s*%s", clause, re.IGNORECASE)
                if eq_m:
                    col = eq_m.group(1)
                    predicates.append((col, [args[arg_idx]]))
                    arg_idx += 1
            for row in table_rows:
                if any(row.get(col) is not None and row.get(col) in vals for col, vals in predicates):
                    matched.append(row)

        self.description = [(col,) for col in cols]
        self._rows = [tuple(row.get(col) for col in cols) for row in matched]

    def _handle_insert(self, sql: str, args: Tuple[Any, ...]) -> None:
        m = re.search(r"INSERT\s+INTO\s+`([^`]+)`\s*\(([^)]+)\)\s*VALUES\s*(.+)$", sql, re.IGNORECASE | re.DOTALL)
        assert m, f"Unsupported INSERT: {sql}"
        table_name = m.group(1)
        cols = [c.strip().strip("`") for c in m.group(2).split(",")]
        values_body = m.group(3).strip()
        tuple_matches = _split_sql_value_tuples(values_body)
        assert tuple_matches, f"Unsupported VALUES in INSERT: {sql}"

        now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        arg_idx = 0
        parsed_rows: List[Dict[str, Any]] = []
        for group_raw in tuple_matches:
            val_tokens = [v.strip() for v in group_raw.split(",")]
            row: Dict[str, Any] = {}
            for col, tok in zip(cols, val_tokens):
                if tok == "%s":
                    row[col] = args[arg_idx]
                    arg_idx += 1
                elif tok.upper().startswith("CURRENT_TIMESTAMP"):
                    row[col] = now_str
                elif tok.upper() == "NULL":
                    row[col] = None
                elif tok.startswith("'") and tok.endswith("'"):
                    row[col] = tok[1:-1]
                else:
                    row[col] = int(tok) if tok.isdigit() else tok
            parsed_rows.append(row)

        if table_name == "cloud_sync_runs":
            self._db.sync_runs.extend(parsed_rows)
            self.rowcount = len(parsed_rows)
            return

        pk_col = self._db._pk_col(table_name)
        table_map = self._db.tables.setdefault(table_name, {})
        sec_col = self._db._sec_col(table_name)

        staged: Dict[str, Dict[str, Any]] = {}
        staged_sec: Set[Any] = set()
        for row in parsed_rows:
            row.setdefault("sync_version", 1)
            row.setdefault("deleted_at", None)
            pk_val = str(row[pk_col])
            if pk_val in table_map or pk_val in staged:
                raise _MockIntegrityError(f"Duplicate entry '{pk_val}' for key 'PRIMARY'")
            stored = _compute_generated_fields(table_name, row)
            if sec_col and stored.get(sec_col) is not None:
                sec_val = stored[sec_col]
                if sec_val in staged_sec or any(existing.get(sec_col) == sec_val for existing in table_map.values()):
                    raise _MockIntegrityError(
                        f"Duplicate entry '{sec_val}' for key '{sec_col}'"
                    )
                staged_sec.add(sec_val)
            staged[pk_val] = stored

        table_map.update(staged)
        self.rowcount = len(staged)

    def _handle_update(self, sql: str, args: Tuple[Any, ...]) -> None:
        bulk_m = re.search(
            r"UPDATE\s+`([^`]+)`\s+SET\s+(.+?)\s+WHERE\s+(.+)$",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        if bulk_m and " OR " in bulk_m.group(3).upper():
            self._handle_bulk_update(bulk_m.group(1), bulk_m.group(2), bulk_m.group(3), args)
            return

        m = re.search(
            r"UPDATE\s+`([^`]+)`\s+SET\s+(.+?)\s+WHERE\s+`([^`]+)`\s*=\s*%s\s+AND\s+`sync_version`\s*=\s*%s",
            sql,
            re.IGNORECASE | re.DOTALL,
        )
        assert m, f"Unsupported UPDATE: {sql}"
        table_name, set_clause = m.group(1), m.group(2)
        self._check_table_exists(table_name)
        assignments = [a.strip() for a in re.split(r",\s*(?=`[^`]+`\s*=)", set_clause)]

        arg_idx = 0
        updates: Dict[str, Any] = {}
        now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        bump_version = False
        for assign in assignments:
            lhs, rhs = [x.strip() for x in assign.split("=", 1)]
            col = lhs.strip("`")
            rhs_upper = rhs.upper()
            if rhs == "%s":
                updates[col] = args[arg_idx]
                arg_idx += 1
            elif rhs_upper.startswith("COALESCE(%S"):
                val = args[arg_idx]
                arg_idx += 1
                updates[col] = val if val is not None else now_str
            elif rhs_upper == "NULL":
                updates[col] = None
            elif rhs_upper.startswith("CURRENT_TIMESTAMP"):
                updates[col] = now_str
            elif col == "sync_version" and "+ 1" in rhs_upper:
                bump_version = True

        pk_val = str(args[arg_idx])
        expected_ver = int(args[arg_idx + 1])

        table_map = self._db.tables.setdefault(table_name, {})
        target = table_map.get(pk_val)
        if target is None or int(target.get("sync_version", 1)) != expected_ver:
            self.rowcount = 0
            return

        candidate = dict(target)
        candidate.update(updates)
        if bump_version:
            candidate["sync_version"] = int(target.get("sync_version", 1)) + 1
        candidate = _compute_generated_fields(table_name, candidate)

        sec_col = self._db._sec_col(table_name)
        if sec_col and candidate.get(sec_col) is not None:
            for other_pk, other_row in table_map.items():
                if other_pk != pk_val and other_row.get(sec_col) == candidate[sec_col]:
                    raise _MockIntegrityError(
                        f"Duplicate entry '{candidate[sec_col]}' for key '{sec_col}'"
                    )

        table_map[pk_val] = candidate
        self.rowcount = 1

    def _handle_bulk_update(
        self,
        table_name: str,
        set_clause: str,
        where_clause: str,
        args: Tuple[Any, ...],
    ) -> None:
        self._check_table_exists(table_name)
        assignments = [a.strip() for a in re.split(r",\s*(?=`[^`]+`\s*=)", set_clause)]
        arg_idx = 0
        now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        per_pk_updates: Dict[str, Dict[str, Any]] = {}
        const_updates: Dict[str, Any] = {}
        bump_version = False

        for assign in assignments:
            lhs, rhs = [x.strip() for x in assign.split("=", 1)]
            col = lhs.strip("`")
            rhs_upper = rhs.upper()
            if rhs_upper.startswith("CASE "):
                when_clauses = re.findall(r"WHEN\s+%s\s+THEN\s+(COALESCE\(%s,\s*CURRENT_TIMESTAMP\(3\)\)|%s)", rhs, re.IGNORECASE)
                for then_expr in when_clauses:
                    pk_key = str(args[arg_idx])
                    val = args[arg_idx + 1]
                    arg_idx += 2
                    if then_expr.upper().startswith("COALESCE"):
                        val = val if val is not None else now_str
                    per_pk_updates.setdefault(pk_key, {})[col] = val
            elif rhs == "%s":
                const_updates[col] = args[arg_idx]
                arg_idx += 1
            elif rhs_upper.startswith("COALESCE(%S"):
                val = args[arg_idx]
                arg_idx += 1
                const_updates[col] = val if val is not None else now_str
            elif rhs_upper == "NULL":
                const_updates[col] = None
            elif rhs_upper.startswith("CURRENT_TIMESTAMP"):
                const_updates[col] = now_str
            elif col == "sync_version" and "+ 1" in rhs_upper:
                bump_version = True

        or_parts = re.split(r"\s+OR\s+", where_clause, flags=re.IGNORECASE)
        table_map = self._db.tables.setdefault(table_name, {})
        sec_col = self._db._sec_col(table_name)
        matched_count = 0
        staged: Dict[str, Dict[str, Any]] = {}

        for _ in or_parts:
            pk_val = str(args[arg_idx])
            expected_ver = int(args[arg_idx + 1])
            arg_idx += 2
            target = table_map.get(pk_val)
            if target is None or int(target.get("sync_version", 1)) != expected_ver:
                continue
            cand = dict(target)
            cand.update(const_updates)
            cand.update(per_pk_updates.get(pk_val, {}))
            if bump_version:
                cand["sync_version"] = int(target.get("sync_version", 1)) + 1
            cand = _compute_generated_fields(table_name, cand)
            staged[pk_val] = cand
            matched_count += 1

        if sec_col:
            merged_map = dict(table_map)
            merged_map.update(staged)
            seen_sec: Set[Any] = set()
            for r in merged_map.values():
                sv = r.get(sec_col)
                if sv is not None:
                    if sv in seen_sec:
                        raise _MockIntegrityError(f"Duplicate entry '{sv}' for key '{sec_col}'")
                    seen_sec.add(sv)

        table_map.update(staged)
        self.rowcount = matched_count

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return self._rows[0] if self._rows else None


class _MockInterfaceError(Exception):
    """模拟 PyMySQL 断连后复用僵尸连接抛出的 InterfaceError (0, '')。"""

    def __init__(self, code: int = 0, msg: str = "") -> None:
        super().__init__(code, msg)
        self.args = (code, msg)


class _MockOperationalError(Exception):
    """模拟 PyMySQL OperationalError 2006 Write Timeout。"""

    def __init__(self, code: int = 2006, msg: str = "MySQL server has gone away") -> None:
        super().__init__(code, msg)
        self.args = (code, msg)


class _MockConnection:
    def __init__(self, db: _InMemoryTiDB) -> None:
        self._db = db
        self.autocommit_mode = False
        self.broken = False

    def autocommit(self, value: bool) -> None:
        self.autocommit_mode = bool(value)

    def cursor(self) -> _MockCursor:
        return _MockCursor(self._db, self)

    def commit(self) -> None:
        if self.broken:
            raise _MockInterfaceError(0, "")
        self._db.commit_count += 1

    def rollback(self) -> None:
        self._db.rollback_count += 1

    def close(self) -> None:
        self._db.close_count += 1


def _install_mock_deps(
    monkeypatch: pytest.MonkeyPatch,
    outbox: _FakeOutboxStore,
    mapper: _FakeRowMapper,
) -> None:
    outbox_mod = types.ModuleType("src.backend.services.cloud_db.outbox_store")
    for attr in (
        "DEFAULT_STRAIN_DB_PATH",
        "DEFAULT_SEQUENCES_DB_PATH",
        "get_device_id",
        "get_sync_enabled",
        "fold_pending_outbox",
        "mark_outbox_items",
        "record_conflict",
        "save_last_push_summary",
        "enqueue_local_snapshot",
        "requeue_failed_outbox",
        "count_pending_outbox",
    ):
        if hasattr(outbox, attr):
            setattr(outbox_mod, attr, getattr(outbox, attr))

    mapper_mod = types.ModuleType("src.backend.services.cloud_db.row_mapper")
    for attr in (
        "validate_and_normalize_row",
        "is_sequence_degraded",
        "extract_local_rows_for_target",
    ):
        setattr(mapper_mod, attr, getattr(mapper, attr))

    monkeypatch.setitem(sys.modules, "src.backend.services.cloud_db.outbox_store", outbox_mod)
    monkeypatch.setitem(sys.modules, "src.backend.services.cloud_db.row_mapper", mapper_mod)


def _outbox_item(
    db_target: str,
    table_name: str,
    entity_id: str,
    payload: Dict[str, Any],
    *,
    operation: str = "upsert",
    base_sync_version: Optional[int] = None,
    change_id: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "db_target": db_target,
        "table_name": table_name,
        "entity_id": entity_id,
        "operation": operation,
        "base_sync_version": base_sync_version,
        "payload": payload,
        "payload_hash": f"hash-{entity_id}",
        "change_ids": [change_id or f"chg-{entity_id}"],
    }


def test_t01_dual_offline_same_sample_code_different_pk_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T01: 双端离线同编 QDBA0153 异主键推送触发 unique_key_conflict 拦截，绝不静默覆盖。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    db.seed_row(
        "bacterial_samples",
        {"id": "bact-remote-01", "sample_code": "QDBA0153", "species": "E. coli", "sync_version": 1},
    )

    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-local-99",
            {"id": "bact-local-99", "sample_code": "QDBA0153", "species": "Vibrio", "sync_version": 1},
        )
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)

    assert res["ok"] is True
    assert res["pushed_count"] == 0
    assert res["conflict_count"] == 1
    assert len(outbox.conflicts) == 1
    assert outbox.conflicts[0]["conflict_type"] == "unique_key_conflict"
    assert outbox.conflicts[0]["entity_id"] == "bact-local-99"
    assert outbox.marked_updates == [(["chg-bact-local-99"], "conflict", "unique_key_conflict", outbox.conflicts[0]["message"])]
    # 远端原记录不得被覆盖
    assert "bact-local-99" not in db.tables["bacterial_samples"]
    assert db.tables["bacterial_samples"]["bact-remote-01"]["species"] == "E. coli"


def test_t02_optimistic_lock_version_conflict_and_rowcount_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T02: 云端 sync_version 领先与并发 UPDATE rowcount=0 均触发 version_conflict。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    # 案例 A: 云端 sync_version=3 > 本地 base_sync_version=1
    db.seed_row(
        "bacterial_samples",
        {"id": "bact-1", "sample_code": "QDBA0001", "species": "RemoteNew", "sync_version": 3},
    )
    # 案例 B: 预检时版本一致(1==1)，执行 UPDATE 前被另一客户端抢先递增到 2 导致 rowcount=0
    db.seed_row(
        "bacterial_samples",
        {"id": "bact-2", "sample_code": "QDBA0002", "species": "Initial", "sync_version": 1},
    )

    def _race_update_hook(sql: str, args: Tuple[Any, ...], mem_db: _InMemoryTiDB) -> None:
        if sql.strip().upper().startswith("UPDATE `BACTERIAL_SAMPLES`") and "bact-2" in args:
            mem_db.tables["bacterial_samples"]["bact-2"]["sync_version"] = 2

    db.before_execute_hook = _race_update_hook

    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-1",
            {"id": "bact-1", "sample_code": "QDBA0001", "species": "LocalOld"},
            base_sync_version=1,
        ),
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-2",
            {"id": "bact-2", "sample_code": "QDBA0002", "species": "LocalRace"},
            base_sync_version=1,
        ),
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)

    assert res["pushed_count"] == 0
    assert res["conflict_count"] == 2
    assert [c["conflict_type"] for c in outbox.conflicts] == ["version_conflict", "version_conflict"]
    assert {c["entity_id"] for c in outbox.conflicts} == {"bact-1", "bact-2"}


def test_t05_1062_duplicate_same_fingerprint_idempotent_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T05: 并发/断网重推遇到 1062 冲突后回查同主键同业务指纹，判为幂等重试成功。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")

    def _concurrent_insert_hook(sql: str, args: Tuple[Any, ...], mem_db: _InMemoryTiDB) -> None:
        # 模拟在预检 SELECT 之后、正式 INSERT 之前，云端已被并发/上次断网请求成功写入同指纹数据
        if sql.strip().upper().startswith("INSERT INTO `BACTERIAL_SAMPLES`") and "bact-idem-1" not in mem_db.tables.get("bacterial_samples", {}):
            mem_db.seed_row(
                "bacterial_samples",
                {
                    "id": "bact-idem-1",
                    "sample_code": "QDBA0200",
                    "species": "Bacillus subtilis",
                    "notes": "same payload",
                    "sync_version": 1,
                },
            )

    db.before_execute_hook = _concurrent_insert_hook

    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-idem-1",
            {
                "id": "bact-idem-1",
                "sample_code": "QDBA0200",
                "species": "Bacillus subtilis",
                "notes": "same payload",
            },
        )
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)

    assert res["ok"] is True
    assert res["conflict_count"] == 0
    assert res["idempotent_count"] == 1
    assert res["pushed_count"] == 1
    assert outbox.conflicts == []
    assert any(status == "pushed" and ids == ["chg-bact-idem-1"] for ids, status, _, _ in outbox.marked_updates)


def test_t06_soft_delete_reuse_code_and_revive_derived_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T06: 软删菌株释放编号后同号新菌株成功入库；可复活派生表软删后原 id 复活更新。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    # 1. 细菌库：同号旧株与孔位软删 -> 新株与孔位复用 QDBA0153 与 QDBA-AE#001
    bact_db = _InMemoryTiDB("bacterial")
    bact_db.seed_row(
        "bacterial_samples",
        {"id": "bact-old", "sample_code": "QDBA0153", "species": "Old", "sync_version": 1},
    )
    bact_db.seed_row(
        "sample_slot_occupancies",
        {"id": "slot-old", "sample_id": "bact-old", "sample_code": "QDBA0153", "box_id": "QDBA-AE", "slot_number": 1, "sync_version": 1},
    )

    outbox = _FakeOutboxStore()
    # 故意把新增排在软删前面，验证引擎会自动先执行软删再新增
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-new",
            {"id": "bact-new", "sample_code": "QDBA0153", "species": "New"},
        ),
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-old",
            {"id": "bact-old", "sample_code": "QDBA0153", "deleted_at": "2026-12-07 12:00:00"},
            operation="delete",
            base_sync_version=1,
        ),
        _outbox_item(
            "bacterial",
            "sample_slot_occupancies",
            "slot-new",
            {"id": "slot-new", "sample_id": "bact-new", "sample_code": "QDBA0153", "box_id": "QDBA-AE", "slot_number": 1},
        ),
        _outbox_item(
            "bacterial",
            "sample_slot_occupancies",
            "slot-old",
            {"id": "slot-old", "sample_id": "bact-old", "sample_code": "QDBA0153", "box_id": "QDBA-AE", "slot_number": 1, "deleted_at": "2026-12-07 12:00:00"},
            operation="delete",
            base_sync_version=1,
        ),
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    bact_res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=bact_db.connection_factory)
    assert bact_res["ok"] is True
    assert bact_res["conflict_count"] == 0
    assert bact_res["pushed_count"] == 4
    assert bact_db.tables["bacterial_samples"]["bact-old"]["deleted_at"] is not None
    assert bact_db.tables["bacterial_samples"]["bact-new"]["active_sample_code"] == "QDBA0153"
    assert bact_db.tables["sample_slot_occupancies"]["slot-new"]["active_slot_key"] == "QDBA-AE#001"

    # 2. 病毒库：phage_host_assays 与 sample_analysis_links 软删后原 id 复活更新
    viral_db = _InMemoryTiDB("viral")
    viral_db.seed_row(
        "phage_host_assays",
        {
            "id": "assay-rev-1",
            "phage_sample_id": "v-1",
            "phage_code": "HJBVP0001",
            "host_strain_code": "QDBA0153",
            "lysis_score": 2,
            "external_row_key": "p1::HJBVP0001::QDBA0153",
            "sync_version": 2,
            "deleted_at": "2026-12-06 00:00:00",
        },
    )
    viral_db.seed_row(
        "sample_analysis_links",
        {
            "id": "link-rev-1",
            "sample_id": "v-1",
            "module": "annotation",
            "task_id": "task-7",
            "status": "done",
            "sync_version": 2,
            "deleted_at": "2026-12-06 00:00:00",
        },
    )
    outbox.items_by_target["viral"] = [
        _outbox_item(
            "viral",
            "phage_host_assays",
            "assay-rev-1",
            {
                "id": "assay-rev-1",
                "phage_sample_id": "v-1",
                "phage_code": "HJBVP0001",
                "host_strain_code": "QDBA0153",
                "lysis_score": 4,
                "external_row_key": "p1::HJBVP0001::QDBA0153",
            },
            base_sync_version=1,
        ),
        _outbox_item(
            "viral",
            "sample_analysis_links",
            "link-rev-1",
            {
                "id": "link-rev-1",
                "sample_id": "v-1",
                "module": "annotation",
                "task_id": "task-7",
                "status": "completed",
            },
            base_sync_version=1,
        ),
    ]
    viral_res = push_outbox_to_cloud("viral", dry_run=False, connection_factory=viral_db.connection_factory)
    assert viral_res["ok"] is True
    assert viral_res["conflict_count"] == 0
    assert viral_res["pushed_count"] == 2
    assert viral_db.tables["phage_host_assays"]["assay-rev-1"]["deleted_at"] is None
    assert viral_db.tables["phage_host_assays"]["assay-rev-1"]["lysis_score"] == 4
    assert viral_db.tables["phage_host_assays"]["assay-rev-1"]["sync_version"] == 3
    assert viral_db.tables["sample_analysis_links"]["link-rev-1"]["deleted_at"] is None
    assert viral_db.tables["sample_analysis_links"]["link-rev-1"]["status"] == "completed"


def test_t07_slot_collision_blocked_as_unique_key_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T07: 同盒同孔被另一菌株占用时拦截撞孔，绝不覆盖。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    db.seed_row(
        "sample_slot_occupancies",
        {
            "id": "slot-existing",
            "sample_id": "bact-1",
            "sample_code": "QDBA0001",
            "box_id": "QDBA-AA",
            "slot_number": 5,
            "sync_version": 1,
        },
    )

    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "sample_slot_occupancies",
            "slot-intruder",
            {
                "id": "slot-intruder",
                "sample_id": "bact-2",
                "sample_code": "QDBA0002",
                "box_id": "QDBA-AA",
                "slot_number": 5,
            },
        )
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)

    assert res["pushed_count"] == 0
    assert res["conflict_count"] == 1
    assert outbox.conflicts[0]["conflict_type"] == "unique_key_conflict"
    assert "slot-intruder" not in db.tables["sample_slot_occupancies"]


def test_t10_sequence_degrade_4mib_block_and_tmp_code_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T10: >2 MiB 序列降级、>=4 MiB 行拦截、TMP- 临时编号拦截。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore()
    big_seq = "A" * (_TWO_MIB + 1024)
    huge_notes = "X" * (_FOUR_MIB + 1024)
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-tmp",
            {"id": "bact-tmp", "sample_code": "TMP-20261207-001", "species": "Unknown"},
        ),
        _outbox_item(
            "bacterial",
            "bacterial_sequences",
            "seq-wgs",
            {
                "id": "seq-wgs",
                "sample_id": "bact-ok",
                "sample_code": "QDBA0100",
                "seq_type": "WGS",
                "sequence_text": big_seq,
                "seq_len": len(big_seq),
                "storage_uri": "r2://biobank/wgs/QDBA0100.fasta.gz",
            },
        ),
        _outbox_item(
            "bacterial",
            "preservation_batches",
            "batch-huge",
            {
                "id": "batch-huge",
                "device_id": "dev-1",
                "source_module": "manual",
                "status": "done",
                "tsv_by_sheet_json": huge_notes,
            },
        ),
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)

    assert res["ok"] is True
    assert res["degraded_sequences"] == 1
    assert res["pushed_count"] == 1
    assert res["conflict_count"] == 2
    assert db.tables["bacterial_sequences"]["seq-wgs"]["sequence_text"] is None
    conflict_types = {c["entity_id"]: c["conflict_type"] for c in outbox.conflicts}
    assert conflict_types == {
        "bact-tmp": "temp_sample_code_blocked",
        "batch-huge": "row_payload_too_large",
    }


def test_sync_disabled_blocks_formal_push_and_dry_run_is_readonly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """总开关关闭时 dry_run=False 拦截 sync_disabled；dry_run=True 绝对只读。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore(sync_enabled=False)
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-1",
            {"id": "bact-1", "sample_code": "QDBA0001", "species": "E. coli"},
        )
    ]
    mapper = _FakeRowMapper(
        local_rows_by_target={
            "bacterial": {
                "bacterial_samples": [
                    {"id": "bact-1", "sample_code": "QDBA0001", "species": "E. coli"},
                    {"id": "bact-2", "sample_code": "TMP-002", "species": "E. coli"},
                ]
            }
        }
    )
    _install_mock_deps(monkeypatch, outbox, mapper)

    # dry_run=False 被总开关拦截
    blocked = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)
    assert blocked["ok"] is False
    assert blocked["error_code"] == "sync_disabled"
    assert db.open_count == 0

    # dry_run=True 即使总开关关闭仍可执行只读预演，且不写入任何远端与本地状态
    preview = push_outbox_to_cloud(
        "bacterial",
        dry_run=True,
        bootstrap_snapshot=True,
        connection_factory=db.connection_factory,
    )
    assert preview["ok"] is True
    assert preview["dry_run"] is True
    assert preview["planned_count"] == 2
    assert preview["valid_count"] == 1
    assert preview["blocked_count"] == 1
    assert db.open_count == 0
    assert outbox.marked_updates == []
    assert outbox.conflicts == []
    assert outbox.last_summaries == {}


def test_segmented_reconnect_and_non_id_primary_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证分段连接重连 (max_batches_per_conn=2) 与 3 张非 id 主键表成功推送。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    # 1. 细菌库：5 条记录 + batch_size=1 + max_batches_per_conn=2 -> 5 批，触发 2 次重连
    bact_db = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_genus_rules",
            "QDBA",
            {
                "genus_code": "QDBA",
                "genus_cn": "副溶血弧菌",
                "genus_latin": "Vibrio parahaemolyticus",
                "sheet_name": "QDBA",
            },
        ),
        *[
            _outbox_item(
                "bacterial",
                "bacterial_samples",
                f"b-{i}",
                {"id": f"b-{i}", "sample_code": f"QDBA000{i}", "species": "Vibrio"},
            )
            for i in range(1, 5)
        ],
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    bact_res = push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        batch_size=1,
        max_batches_per_conn=2,
        connection_factory=bact_db.connection_factory,
    )
    assert bact_res["ok"] is True
    assert bact_res["pushed_count"] == 5
    assert bact_res["reconnect_count"] == 2
    assert bact_db.open_count == 3
    assert bact_db.close_count == 3
    assert "QDBA" in bact_db.tables["bacterial_genus_rules"]
    assert len(bact_db.sync_runs) == 1
    assert bact_db.sync_runs[0]["direction"] == "push"
    assert bact_db.sync_runs[0]["pushed_count"] == 5

    # 2. 病毒库：另外 2 张非 id 主键表 (viral_genus_rules.genus_code & phage_assay_curves.assay_id)
    viral_db = _InMemoryTiDB("viral")
    outbox.items_by_target["viral"] = [
        _outbox_item(
            "viral",
            "viral_genus_rules",
            "HJBVP",
            {"genus_code": "HJBVP", "genus_cn": "弧菌噬菌体", "sheet_name": "HJBVP"},
        ),
        _outbox_item(
            "viral",
            "phage_assay_curves",
            "assay-curve-77",
            {"assay_id": "assay-curve-77", "od_curve_json": "[0.1, 0.2, 0.15]"},
        ),
    ]
    viral_res = push_outbox_to_cloud(
        "viral",
        dry_run=False,
        connection_factory=viral_db.connection_factory,
    )
    assert viral_res["ok"] is True
    assert viral_res["pushed_count"] == 2
    assert "HJBVP" in viral_db.tables["viral_genus_rules"]
    assert "assay-curve-77" in viral_db.tables["phage_assay_curves"]


def test_real_pymysql_ssl_utc_connection_and_driver_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证真实连接配置路径（SSL/UTC/autocommit=False/USE db）及 driver_missing 优雅降级。"""
    import importlib.util
    import ssl
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud
    from src.backend.services.cloud_db_config_service import CloudDbConfigService

    svc = CloudDbConfigService(
        config_path=tmp_path / "config.json",
        secret_store_path=tmp_path / ".cloud_db_secrets.json",
    )
    svc.save_profile(
        "bacterial",
        {
            "enabled": True,
            "provider": "tidb_cloud",
            "host": "gateway.example.invalid",
            "port": 4000,
            "database": "biobank_bacterial",
            "username": "sync_writer",
            "password": "MockSecret#Password99",
            "ssl_mode": "verify_identity",
        },
    )

    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "b-ssl-1",
            {"id": "b-ssl-1", "sample_code": "QDBA0900", "species": "E. coli"},
        )
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    # 1. PyMySQL 连接验证 SSL/UTC/autocommit=False/USE
    db = _InMemoryTiDB("bacterial")
    captured_kwargs: Dict[str, Any] = {}

    def _fake_connect(**kwargs: Any) -> _MockConnection:
        captured_kwargs.update(kwargs)
        return db.connection_factory()

    monkeypatch.setitem(sys.modules, "pymysql", types.SimpleNamespace(connect=_fake_connect))
    res = push_outbox_to_cloud("bacterial", dry_run=False, config_service=svc)
    assert res["ok"] is True
    assert res["pushed_count"] == 1
    assert isinstance(captured_kwargs["ssl"], ssl.SSLContext)
    assert captured_kwargs["init_command"] == "SET time_zone = '+00:00'"
    assert captured_kwargs["autocommit"] is False
    assert captured_kwargs.get("database") == "biobank_bacterial" or any(
        sql.strip() == "USE `biobank_bacterial`" for sql in db.executed_sqls
    )
    from src.backend.services.cloud_db import conn_pool

    conn_pool.close_all_pooled_connections()

    # 2. 缺失 PyMySQL 驱动时返回 driver_missing
    monkeypatch.delitem(sys.modules, "pymysql", raising=False)
    orig_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *args, **kwargs: None if name == "pymysql" else orig_find_spec(name, *args, **kwargs),
    )
    drv_res = push_outbox_to_cloud("bacterial", dry_run=False, config_service=svc)
    assert drv_res["ok"] is False
    assert drv_res["error_code"] == "driver_missing"


def test_1062_mismatch_fingerprint_and_batch_rollback_on_db_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 1062 同主键异指纹判冲突，以及批内非 1062 异常触发回滚且不误标 pushed。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    # 1. 1062 同主键异指纹 -> version_conflict
    db_mismatch = _InMemoryTiDB("bacterial")

    def _mismatch_insert_hook(sql: str, args: Tuple[Any, ...], mem_db: _InMemoryTiDB) -> None:
        if sql.strip().upper().startswith("INSERT INTO `BACTERIAL_SAMPLES`") and "b-diff" not in mem_db.tables.get("bacterial_samples", {}):
            mem_db.seed_row(
                "bacterial_samples",
                {"id": "b-diff", "sample_code": "QDBA0333", "species": "OtherSpecies", "sync_version": 1},
            )

    db_mismatch.before_execute_hook = _mismatch_insert_hook
    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "b-diff",
            {"id": "b-diff", "sample_code": "QDBA0333", "species": "LocalSpecies"},
        )
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res_mismatch = push_outbox_to_cloud(
        "bacterial", dry_run=False, connection_factory=db_mismatch.connection_factory
    )
    assert res_mismatch["ok"] is True
    assert res_mismatch["pushed_count"] == 0
    assert res_mismatch["conflict_count"] == 1
    assert outbox.conflicts[0]["conflict_type"] == "version_conflict"

    # 2. 批内第 2 条抛非 1062 异常 -> 回滚整批，第 1 条绝不被标成 pushed
    db_err = _InMemoryTiDB("bacterial")

    def _abort_second_insert_hook(sql: str, args: Tuple[Any, ...], mem_db: _InMemoryTiDB) -> None:
        if sql.strip().upper().startswith("INSERT INTO `BACTERIAL_SAMPLES`") and "b-err-2" in args:
            raise RuntimeError("transient connection lost")

    db_err.before_execute_hook = _abort_second_insert_hook
    outbox2 = _FakeOutboxStore()
    outbox2.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "b-err-1",
            {"id": "b-err-1", "sample_code": "QDBA0401", "species": "Vibrio"},
        ),
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "b-err-2",
            {"id": "b-err-2", "sample_code": "QDBA0402", "species": "Vibrio"},
        ),
    ]
    _install_mock_deps(monkeypatch, outbox2, _FakeRowMapper())

    res_err = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db_err.connection_factory)
    assert res_err["ok"] is False
    assert res_err["status"] == "failed"
    assert res_err["failed_count"] == 2
    assert db_err.rollback_count == 1
    assert not any(status == "pushed" for _, status, _, _ in outbox2.marked_updates)
    assert any(status == "failed" for _, status, _, _ in outbox2.marked_updates)


def test_integration_with_real_outbox_store_and_row_mapper(tmp_path: Path) -> None:
    """与真实 outbox_store / row_mapper（基于临时 SQLite）联合验证 dry_run 与正式推送全链路。"""
    from src.backend.services.cloud_db import outbox_store
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db_file = tmp_path / "strain.db"
    outbox_store.ensure_outbox_schema(db_file)
    outbox_store.set_sync_enabled(True, db_path=db_file)
    outbox_store.enqueue_outbox_event(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="real-b-1",
        operation="upsert",
        payload={
            "id": "real-b-1",
            "sample_code": "QDBA0777",
            "species": "Vibrio alginolyticus",
            "box_id": "QDBA-AA",
            "slot_start": 1,
            "slot_end": 3,
        },
        db_path=db_file,
    )
    outbox_store.enqueue_outbox_event(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="real-b-tmp",
        operation="upsert",
        payload={
            "id": "real-b-tmp",
            "sample_code": "TMP-0001",
            "species": "Unknown",
        },
        db_path=db_file,
    )

    cloud_db = _InMemoryTiDB("bacterial")

    preview = push_outbox_to_cloud(
        "bacterial",
        dry_run=True,
        strain_db_path=db_file,
        connection_factory=cloud_db.connection_factory,
    )
    assert preview["ok"] is True
    assert preview["planned_count"] == 2
    assert preview["valid_count"] == 1
    assert preview["blocked_count"] == 1
    assert cloud_db.open_count == 0

    pushed = push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        strain_db_path=db_file,
        connection_factory=cloud_db.connection_factory,
    )
    assert pushed["ok"] is True
    assert pushed["pushed_count"] == 1
    assert pushed["conflict_count"] == 1
    assert "real-b-1" in cloud_db.tables["bacterial_samples"]
    assert "real-b-tmp" not in cloud_db.tables["bacterial_samples"]

    status = outbox_store.get_sync_status(db_path=db_file)
    assert status["by_target"]["bacterial"]["pushed"] == 1
    assert status["by_target"]["bacterial"]["conflict"] == 1
    assert status["open_conflict_count"] == 1
    assert status["last_push_summaries"]["bacterial"]["pushed_count"] == 1


def test_bulk_insert_reduces_roundtrips_and_falls_back_on_1062(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证纯新增多行合并单条 INSERT 减少 RTT，且遇 1062 自动回退逐行甄别幂等与冲突。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    # 1. 10 条纯新增仅触发 1 次 INSERT INTO `bacterial_samples`
    db_ok = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            f"blk-{idx}",
            {"id": f"blk-{idx}", "sample_code": f"QDBA{2000 + idx}", "species": "Aeromonas"},
        )
        for idx in range(10)
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db_ok.connection_factory)
    assert res["ok"] is True
    assert res["pushed_count"] == 10
    sample_inserts = [
        sql for sql in db_ok.executed_sqls if sql.strip().upper().startswith("INSERT INTO `BACTERIAL_SAMPLES`")
    ]
    assert len(sample_inserts) == 1

    # 2. 并发写触发整批 1062 -> 回退逐行：第 1 条同指纹判幂等，第 2 条撞号判 conflict，第 3 条正常插入
    db_race = _InMemoryTiDB("bacterial")
    race_injected = {"done": False}

    def _race_hook(sql: str, args: Tuple[Any, ...], mem_db: _InMemoryTiDB) -> None:
        if (
            sql.strip().upper().startswith("INSERT INTO `BACTERIAL_SAMPLES`")
            and not race_injected["done"]
        ):
            race_injected["done"] = True
            mem_db.seed_row(
                "bacterial_samples",
                {"id": "race-1", "sample_code": "QDBA3001", "species": "Vibrio", "sync_version": 1},
            )
            mem_db.seed_row(
                "bacterial_samples",
                {"id": "race-other", "sample_code": "QDBA3002", "species": "Vibrio", "sync_version": 1},
            )

    db_race.before_execute_hook = _race_hook
    outbox_race = _FakeOutboxStore()
    outbox_race.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "race-1",
            {"id": "race-1", "sample_code": "QDBA3001", "species": "Vibrio"},
        ),
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "race-2",
            {"id": "race-2", "sample_code": "QDBA3002", "species": "Vibrio"},
        ),
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "race-3",
            {"id": "race-3", "sample_code": "QDBA3003", "species": "Vibrio"},
        ),
    ]
    _install_mock_deps(monkeypatch, outbox_race, _FakeRowMapper())

    res_race = push_outbox_to_cloud(
        "bacterial", dry_run=False, connection_factory=db_race.connection_factory
    )
    assert res_race["ok"] is True
    assert res_race["pushed_count"] == 2
    assert res_race["idempotent_count"] == 1
    assert res_race["conflict_count"] == 1
    assert "race-3" in db_race.tables["bacterial_samples"]
    assert outbox_race.conflicts[0]["conflict_type"] == "unique_key_conflict"


def test_connection_timeout_resets_broken_conn_and_retries_without_cascading_zero_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模拟 freezers 首连超时 2006 后丢弃坏连接并重试成功，绝不连环报 InterfaceError (0, '')。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    created_conns: List[_MockConnection] = []
    injected_timeout = {"done": False}

    def _conn_factory() -> _MockConnection:
        db.open_count += 1
        conn = _MockConnection(db)
        created_conns.append(conn)
        return conn

    def _timeout_hook(sql: str, args: Tuple[Any, ...], mem_db: _InMemoryTiDB) -> None:
        if (
            sql.strip().upper().startswith("INSERT INTO `FREEZERS`")
            and not injected_timeout["done"]
        ):
            injected_timeout["done"] = True
            created_conns[-1].broken = True
            raise _MockOperationalError(
                2006, "MySQL server has gone away (TimeoutError('The write operation timed out'))"
            )

    db.before_execute_hook = _timeout_hook
    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "freezers",
            "frz-1",
            {"id": "frz-1", "name": "A1", "structure_json": json.dumps([{"id": "s1"}])},
        ),
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "smp-after-timeout",
            {"id": "smp-after-timeout", "sample_code": "QDBA4001", "species": "Vibrio"},
        ),
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=_conn_factory)
    assert res["ok"] is True
    assert res["failed_count"] == 0
    assert res["pushed_count"] == 2
    assert res["reconnect_count"] >= 1
    assert db.open_count >= 2
    assert "frz-1" in db.tables["freezers"]
    assert "smp-after-timeout" in db.tables["bacterial_samples"]


def test_freezers_and_large_rows_split_into_single_row_byte_bounded_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 3 台大型 freezers 自动按单行分批独立提交（3 次 commit）。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore()
    heavy_blob = json.dumps([{"k": "X" * 900_000}])
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "freezers",
            f"frz-{i}",
            {"id": f"frz-{i}", "name": f"A{i}", "structure_json": heavy_blob},
        )
        for i in range(1, 4)
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)
    assert res["ok"] is True
    assert res["pushed_count"] == 3
    # 3 台冰箱 3 个独立事务 + 1 次 cloud_sync_runs 审计写入
    assert db.commit_count == 4


def test_retry_failed_requeues_previous_failed_items_on_push(tmp_path: Path) -> None:
    """验证真实 outbox_store 下，上次标为 failed 的项在 retry_failed=True 时自动复队续传。"""
    from src.backend.services.cloud_db import outbox_store
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db_file = tmp_path / "retry_strain.db"
    outbox_store.ensure_outbox_schema(db_file)
    outbox_store.set_sync_enabled(True, db_path=db_file)
    cid = outbox_store.enqueue_outbox_event(
        db_target="bacterial",
        table_name="bacterial_samples",
        entity_id="fail-b-1",
        operation="upsert",
        payload={
            "id": "fail-b-1",
            "sample_code": "QDBA8888",
            "species": "Vibrio",
        },
        db_path=db_file,
    )
    outbox_store.mark_outbox_items(
        [cid], "failed", error_code="batch_push_failed", error_message="timeout", db_path=db_file
    )

    cloud_db = _InMemoryTiDB("bacterial")
    # 关闭 retry_failed 时不会复队
    res_skip = push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        retry_failed=False,
        strain_db_path=db_file,
        connection_factory=cloud_db.connection_factory,
    )
    assert res_skip["pushed_count"] == 0
    assert res_skip["requeued_failed_count"] == 0

    # 开启 retry_failed（默认 True）自动复队并推送成功
    res_ok = push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        strain_db_path=db_file,
        connection_factory=cloud_db.connection_factory,
    )
    assert res_ok["ok"] is True
    assert res_ok["requeued_failed_count"] == 1
    assert res_ok["pushed_count"] == 1
    assert "fail-b-1" in cloud_db.tables["bacterial_samples"]


def test_push_emits_progress_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证推送过程按阶段触发 progress_callback（scanning -> pushing -> done），且回调异常不影响推送。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            f"prog-{i}",
            {"id": f"prog-{i}", "sample_code": f"QDBA9{i:03d}", "species": "Vibrio"},
        )
        for i in range(5)
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    events: List[Dict[str, Any]] = []

    def _on_progress(payload: Dict[str, Any]) -> None:
        events.append(dict(payload))
        if len(events) == 2:
            raise RuntimeError("ui_socket_closed")

    res = push_outbox_to_cloud(
        "bacterial",
        dry_run=False,
        connection_factory=db.connection_factory,
        progress_callback=_on_progress,
    )
    assert res["ok"] is True
    assert res["pushed_count"] == 5

    stages = [e["stage"] for e in events]
    assert stages[0] == "scanning"
    assert "pushing" in stages
    assert stages[-1] == "done"
    assert events[-1]["percent"] == 100
    assert events[-1]["processed_rows"] == 5
    assert events[-1]["total_rows"] == 5
    assert events[-1]["pushed_count"] == 5


def test_prefetch_uses_lightweight_columns_without_large_blobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """批前预检 SELECT 仅投影主键、sync_version、deleted_at 与二级唯一键，禁止回拉大列。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    db.seed_row(
        "freezers",
        {
            "id": "frz-light-1",
            "name": "A1",
            "structure_json": json.dumps([{"k": "old_blob"}]),
            "notes": "old freezer",
            "sync_version": 1,
        },
    )
    db.seed_row(
        "bacterial_samples",
        {
            "id": "bact-light-1",
            "sample_code": "QDBA7777",
            "species": "E. coli",
            "metadata_json": json.dumps({"note": "old meta"}),
            "notes": "old sample",
            "sync_version": 1,
        },
    )

    outbox = _FakeOutboxStore()
    outbox.items_by_target["bacterial"] = [
        _outbox_item(
            "bacterial",
            "freezers",
            "frz-light-1",
            {
                "id": "frz-light-1",
                "name": "A1-new",
                "structure_json": json.dumps([{"k": "sparse_blob"}]),
                "notes": "new freezer",
            },
            base_sync_version=1,
        ),
        _outbox_item(
            "bacterial",
            "bacterial_samples",
            "bact-light-1",
            {
                "id": "bact-light-1",
                "sample_code": "QDBA7777",
                "species": "Vibrio",
                "metadata_json": json.dumps({"note": "new meta"}),
                "notes": "new sample",
            },
            base_sync_version=1,
        ),
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)
    assert res["ok"] is True
    assert res["pushed_count"] == 2
    assert db.tables["freezers"]["frz-light-1"]["sync_version"] == 2
    assert db.tables["bacterial_samples"]["bact-light-1"]["sync_version"] == 2

    freezer_selects = [s for s in db.executed_sqls if s.startswith("SELECT ") and "FROM `freezers`" in s]
    sample_selects = [
        s for s in db.executed_sqls if s.startswith("SELECT ") and "FROM `bacterial_samples`" in s
    ]
    assert freezer_selects
    assert sample_selects

    for sql in freezer_selects:
        select_head = sql.split(" FROM ", 1)[0]
        assert "`id`" in select_head
        assert "`sync_version`" in select_head
        assert "`deleted_at`" in select_head
        assert "structure_json" not in select_head
        assert "`name`" not in select_head
        assert "`notes`" not in select_head

    for sql in sample_selects:
        select_head = sql.split(" FROM ", 1)[0]
        assert "`id`" in select_head
        assert "`sync_version`" in select_head
        assert "`deleted_at`" in select_head
        assert "`active_sample_code`" in select_head
        assert "metadata_json" not in select_head
        assert "`species`" not in select_head
        assert "`notes`" not in select_head


def test_bulk_update_merges_multiple_existing_rows_into_single_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同批多条常规更新应合并为单条 CASE WHEN UPDATE，避免 N 次串行网络 RTT。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore()
    for i in range(1, 21):
        sid = f"b-upd-{i:03d}"
        code = f"QDBA{i:04d}"
        db.seed_row("bacterial_samples", {"id": sid, "sample_code": code, "species": "Old sp", "sync_version": 1})
        outbox.items_by_target["bacterial"].append(
            _outbox_item(
                "bacterial",
                "bacterial_samples",
                sid,
                {"id": sid, "sample_code": code, "species": f"New sp {i}"},
                base_sync_version=1,
            )
        )
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)
    assert res["ok"] is True
    assert res["pushed_count"] == 20
    assert "elapsed_sec" in res
    update_sqls = [s for s in db.executed_sqls if s.strip().upper().startswith("UPDATE `BACTERIAL_SAMPLES`")]
    assert len(update_sqls) == 1
    for i in range(1, 21):
        row = db.tables["bacterial_samples"][f"b-upd-{i:03d}"]
        assert row["species"] == f"New sp {i}"
        assert row["sync_version"] == 2


def test_bulk_update_falls_back_to_row_level_on_concurrent_version_mismatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """批量 UPDATE 遇并发修改导致 rowcount 不足时，须通过 SAVEPOINT 回滚并回退逐行精准甄别冲突。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("bacterial")
    outbox = _FakeOutboxStore()
    for i in range(1, 5):
        sid = f"b-race-{i}"
        code = f"QDBA90{i:02d}"
        db.seed_row("bacterial_samples", {"id": sid, "sample_code": code, "species": "Init", "sync_version": 1})
        outbox.items_by_target["bacterial"].append(
            _outbox_item(
                "bacterial",
                "bacterial_samples",
                sid,
                {"id": sid, "sample_code": code, "species": f"Updated-{i}"},
                base_sync_version=1,
            )
        )

    injected = False

    def _race_hook(sql: str, _args: Tuple[Any, ...], mem: _InMemoryTiDB) -> None:
        nonlocal injected
        if not injected and sql.strip().upper().startswith("UPDATE ") and "CASE " in sql.upper():
            injected = True
            # 模拟外部独立事务已提交 sync_version=2（不受当前事务 SAVEPOINT 回滚撤销）
            mem.tables["bacterial_samples"]["b-race-2"]["sync_version"] = 2
            for sp_snap in mem.savepoints.values():
                if "bacterial_samples" in sp_snap and "b-race-2" in sp_snap["bacterial_samples"]:
                    sp_snap["bacterial_samples"]["b-race-2"]["sync_version"] = 2

    db.before_execute_hook = _race_hook
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("bacterial", dry_run=False, connection_factory=db.connection_factory)
    assert res["pushed_count"] == 3
    assert res["conflict_count"] == 1
    assert db.tables["bacterial_samples"]["b-race-1"]["species"] == "Updated-1"
    assert db.tables["bacterial_samples"]["b-race-2"]["species"] == "Init"
    assert db.tables["bacterial_samples"]["b-race-3"]["species"] == "Updated-3"
    assert db.tables["bacterial_samples"]["b-race-4"]["species"] == "Updated-4"


def test_bulk_soft_delete_merges_multiple_deletes_into_single_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同批多条软删应合并为单条批量 UPDATE。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("viral")
    outbox = _FakeOutboxStore()
    for i in range(1, 11):
        wid = f"well-del-{i:03d}"
        db.seed_row("matching_plate_wells", {"id": wid, "plate_id": "pl-1", "well_label": f"A{i}", "sync_version": 1})
        outbox.items_by_target["viral"].append(
            _outbox_item(
                "viral",
                "matching_plate_wells",
                wid,
                {"id": wid, "deleted_at": "2026-12-14 08:00:00"},
                operation="delete",
                base_sync_version=1,
            )
        )
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("viral", dry_run=False, connection_factory=db.connection_factory)
    assert res["ok"] is True
    assert res["pushed_count"] == 10
    del_sqls = [s for s in db.executed_sqls if s.strip().upper().startswith("UPDATE `MATCHING_PLATE_WELLS`")]
    assert len(del_sqls) == 1
    for i in range(1, 11):
        assert db.tables["matching_plate_wells"][f"well-del-{i:03d}"]["deleted_at"] is not None


def test_push_auto_creates_missing_table_on_1146_and_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """云端缺少新增同步表（1146）时，推送引擎应自动执行幂等 CREATE TABLE IF NOT EXISTS 并重试成功。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("viral")
    db.missing_tables.add("matching_plates")
    outbox = _FakeOutboxStore()
    outbox.items_by_target["viral"] = [
        _outbox_item(
            "viral",
            "matching_plates",
            "plate-1",
            {"id": "plate-1", "panel_id": "pan-1", "plate_no": "P01", "host_name": "SMBS0001"},
        )
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud("viral", dry_run=False, connection_factory=db.connection_factory)
    assert res["ok"] is True
    assert res["pushed_count"] == 1
    assert "plate-1" in db.tables["matching_plates"]
    assert any("CREATE TABLE IF NOT EXISTS `matching_plates`" in s for s in db.executed_sqls)


def test_encode_wire_param_compresses_large_json_and_text() -> None:
    """大 JSON 与大文本载荷在允许压缩时自动转为 MySQL UNCOMPRESS 字节包，小字段保持原样。"""
    import struct
    import zlib
    from src.backend.services.cloud_db.push_engine import _encode_wire_param

    short_expr, short_val = _encode_wire_param("notes", "short", allow_compress=True)
    assert short_expr == "%s"
    assert short_val == "short"

    large_json = json.dumps({"slots": [{"slot": i, "code": "SMBS0001"} for i in range(120)]})
    expr_json, packed_json = _encode_wire_param("structure_json", large_json, allow_compress=True)
    assert "UNCOMPRESS(%s)" in expr_json and "AS JSON" in expr_json
    assert isinstance(packed_json, bytes)
    raw_len = struct.unpack("<I", packed_json[:4])[0]
    restored = zlib.decompress(packed_json[4:]).decode("utf-8")
    assert raw_len == len(large_json.encode("utf-8"))
    assert restored == large_json
    assert len(packed_json) < len(large_json.encode("utf-8")) * 0.3

    large_seq = "ATCG" * 1000
    expr_txt, packed_txt = _encode_wire_param("sequence_text", large_seq, allow_compress=True)
    assert "UNCOMPRESS(%s)" in expr_txt and "AS JSON" not in expr_txt
    assert zlib.decompress(packed_txt[4:]).decode("utf-8") == large_seq


class _DrainingFakeOutboxStore(_FakeOutboxStore):
    """在 mark_outbox_items 时同步剔除已处理条目，模拟真实 SQLite Outbox 状态迁移。"""

    def __init__(self) -> None:
        super().__init__()
        self._done_change_ids: set[str] = set()

    def fold_pending_outbox(
        self, db_target: str, *, limit: int = 1000, db_path: Any = None
    ) -> List[Dict[str, Any]]:
        rows = [
            copy.deepcopy(x)
            for x in self.items_by_target.get(db_target, [])
            if not set(x.get("change_ids", [])).issubset(self._done_change_ids)
        ]
        return rows[:limit]

    def mark_outbox_items(
        self,
        change_ids: List[str],
        status: str,
        *,
        error_code: str = "",
        error_message: str = "",
        db_path: Any = None,
    ) -> int:
        if status in ("pushed", "conflict", "failed"):
            self._done_change_ids.update(change_ids)
        return super().mark_outbox_items(
            change_ids, status, error_code=error_code, error_message=error_message, db_path=db_path
        )

    def count_pending_outbox(self, db_target: str, *, db_path: Any = None) -> int:
        return sum(
            1
            for x in self.items_by_target.get(db_target, [])
            if not set(x.get("change_ids", [])).issubset(self._done_change_ids)
        )


def test_push_engine_drains_multiple_rounds_beyond_round_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """超过单轮折叠上限时，push_outbox_to_cloud 应自动循环排空全部待推送队列。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("viral")
    outbox = _DrainingFakeOutboxStore()
    outbox.items_by_target["viral"] = [
        _outbox_item(
            "viral",
            "viral_samples",
            f"v-{i:03d}",
            {"id": f"v-{i:03d}", "sample_code": f"SMPS{i:04d}", "name": f"Phage-{i}"},
        )
        for i in range(1, 8)
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    progress_events: List[Dict[str, Any]] = []
    res = push_outbox_to_cloud(
        "viral",
        dry_run=False,
        round_limit=3,
        max_rounds=10,
        connection_factory=db.connection_factory,
        progress_callback=progress_events.append,
    )
    assert res["ok"] is True
    assert res["status"] == "success"
    assert res["pushed_count"] == 7
    assert res["remaining_pending_count"] == 0
    assert res["rounds_executed"] == 3
    assert len(db.tables["viral_samples"]) == 7
    assert progress_events[-1]["stage"] == "done"
    assert progress_events[-1]["pushed_count"] == 7


def test_push_engine_reports_partial_when_max_rounds_hit_with_remaining(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """达到最大轮次上限且仍有剩余 pending 时，应返回 partial 并暴露 remaining_pending_count。"""
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db = _InMemoryTiDB("viral")
    outbox = _DrainingFakeOutboxStore()
    outbox.items_by_target["viral"] = [
        _outbox_item(
            "viral",
            "viral_samples",
            f"v-{i:03d}",
            {"id": f"v-{i:03d}", "sample_code": f"SMPS{i:04d}", "name": f"Phage-{i}"},
        )
        for i in range(1, 8)
    ]
    _install_mock_deps(monkeypatch, outbox, _FakeRowMapper())

    res = push_outbox_to_cloud(
        "viral",
        dry_run=False,
        round_limit=2,
        max_rounds=2,
        connection_factory=db.connection_factory,
    )
    assert res["ok"] is True
    assert res["status"] == "partial"
    assert res["pushed_count"] == 4
    assert res["rounds_executed"] == 2
    assert res["remaining_pending_count"] == 3


def test_push_updates_entity_versions_preventing_self_version_conflict(tmp_path: Path) -> None:
    """单机连续三次修改并推送同一记录时，推送引擎必须回写 cloud_sync_entity_versions，避免第 3 次自撞 version_conflict。"""
    import sqlite3

    from src.backend.services.cloud_db import outbox_store, write_hooks
    from src.backend.services.cloud_db.push_engine import push_outbox_to_cloud

    db_path = tmp_path / "strain.db"
    seq_path = tmp_path / "sequences.db"
    outbox_store.ensure_outbox_schema(db_path)
    outbox_store.set_sync_enabled(True, db_path=db_path)

    cloud_db = _InMemoryTiDB("viral")
    assay_base = {
        "id": "assay_local_1",
        "phage_sample_id": "p1",
        "phage_name": "SMPS0001",
        "host_strain_id": "h1",
        "host_name": "SMBS0001",
        "host_species": "Vibrio",
        "assay_type": "spot",
        "lysis_score": 2,
        "spot_grade": "+",
        "external_row_key": "conn1::SMPS0001::SMBS0001",
        "assay_date": "2026-12-14",
    }

    for step, (score, grade) in enumerate([(2, "+"), (3, "++"), (4, "+++")], start=1):
        row = dict(assay_base, lysis_score=score, spot_grade=grade)
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            write_hooks.record_assay_upsert_in_tx(conn, row)
            conn.commit()

        res = push_outbox_to_cloud(
            "viral",
            dry_run=False,
            strain_db_path=db_path,
            sequences_db_path=seq_path,
            outbox_db_path=db_path,
            connection_factory=cloud_db.connection_factory,
        )
        assert res["ok"] is True, f"第 {step} 次推送失败: {res}"
        assert res["conflict_count"] == 0, f"第 {step} 次推送出现自冲突: {res}"
        assert res["pushed_count"] == 1

    # 验证云端与本地版本基线均同步推进至 3
    cloud_rows = list(cloud_db.tables["phage_host_assays"].values())
    assert len(cloud_rows) == 1
    assert cloud_rows[0]["sync_version"] == 3
    assert cloud_rows[0]["lysis_score"] == 4
    with sqlite3.connect(db_path) as conn:
        ver = outbox_store.get_entity_remote_version(
            conn, "viral", "phage_host_assays", str(cloud_rows[0]["id"])
        )
    assert ver == 3


def test_prune_pushed_outbox_keeps_recent_rows_bounded(tmp_path: Path) -> None:
    """prune_pushed_outbox 仅裁剪超额旧已推流水，绝不误删 pending/conflict/failed 记录。"""
    import sqlite3

    from src.backend.services.cloud_db import outbox_store

    db_path = tmp_path / "strain.db"
    outbox_store.ensure_outbox_schema(db_path)
    for i in range(10):
        cid = outbox_store.enqueue_outbox_event(
            "viral",
            "viral_samples",
            f"v-{i}",
            "upsert",
            payload={"id": f"v-{i}"},
            db_path=db_path,
        )
        if i < 8:
            outbox_store.mark_outbox_items([cid], "pushed", db_path=db_path)

    pruned = outbox_store.prune_pushed_outbox("viral", retain_days=365, max_keep=3, db_path=db_path)
    assert pruned == 5
    with sqlite3.connect(db_path) as conn:
        pushed_left = conn.execute(
            "SELECT COUNT(*) FROM sync_outbox WHERE db_target = 'viral' AND status = 'pushed'"
        ).fetchone()[0]
        pending_left = conn.execute(
            "SELECT COUNT(*) FROM sync_outbox WHERE db_target = 'viral' AND status = 'pending'"
        ).fetchone()[0]
    assert pushed_left == 3
    assert pending_left == 2


