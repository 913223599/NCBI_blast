# -*- coding: utf-8 -*-
"""
TiDB Cloud 单集群双库（biobank_bacterial / biobank_viral）纯 Python 逻辑备份归档与一致性巡检服务。

职责边界：
- 仅执行只读逻辑快照导出（不依赖外部 mysqldump）、SHA-256 校验、过期备份清理与同集群双库联合一致性巡检；
- 连接参数与密码统一通过 CloudDbConfigService 读取，严禁硬编码凭证或私密路径；
- 第三方驱动 PyMySQL / certifi 均在函数内延迟导入，缺驱动时优雅降级返回 driver_missing。
"""

from __future__ import annotations

import codecs
import datetime
import gzip
import hashlib
import importlib.util
import json
import logging
import math
import os
import re
import ssl
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union

from src.backend.services.cloud_db_config_service import (
    CloudDbConfigService,
    get_cloud_db_config_service,
)

logger = logging.getLogger(__name__)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_GEN_COL_LINE_RE = re.compile(
    r"^\s*`([A-Za-z0-9_]+)`\s+.*?\b(?:GENERATED\s+ALWAYS\s+AS|AS\s*\(.*\)\s*(?:VIRTUAL|STORED))\b",
    re.IGNORECASE,
)

_FETCH_CHUNK_SIZE = 500
_INSERT_BATCH_SIZE = 100
_HASH_CHUNK_SIZE = 65536
_AUDIT_SAMPLE_LIMIT = 20

_AUDIT_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("bacterial_duplicate_codes", "duplicate_codes", "细菌库有效样本编号重复检查"),
    ("viral_duplicate_codes", "duplicate_codes", "病毒库有效样本编号重复检查"),
    ("bacterial_duplicate_slots", "duplicate_slots", "细菌库有效冻存孔位重复检查"),
    ("viral_duplicate_slots", "duplicate_slots", "病毒库有效冻存孔位重复检查"),
    ("assay_orphan_hosts", "orphan_hosts", "配型明细非外部宿主菌孤儿引用检查"),
    ("viral_sample_orphan_hosts", "orphan_hosts", "噬菌体主表正式宿主菌孤儿引用检查"),
    ("bacterial_dangling_slots", "dangling_slots", "细菌库悬挂冻存孔位检查"),
    ("viral_dangling_slots", "dangling_slots", "病毒库悬挂冻存孔位检查"),
)

_AUDIT_REQUIRED_TABLES: Tuple[Tuple[str, str], ...] = (
    ("bacterial", "bacterial_samples"),
    ("bacterial", "sample_slot_occupancies"),
    ("viral", "viral_samples"),
    ("viral", "sample_slot_occupancies"),
    ("viral", "phage_host_assays"),
)


def _validate_identifier(name: str, kind: str = "数据库/表") -> str:
    cleaned = str(name or "").strip()
    if not _IDENTIFIER_RE.fullmatch(cleaned):
        raise ValueError(f"非法的{kind}标识符（仅允许字母、数字与下划线）: {name!r}")
    return cleaned


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _utc_iso(dt: Optional[datetime.datetime] = None) -> str:
    target = dt or _utc_now()
    return target.strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_pymysql_module() -> Optional[Any]:
    import sys

    if "pymysql" in sys.modules:
        return sys.modules["pymysql"]
    try:
        if importlib.util.find_spec("pymysql") is None:
            return None
    except (ImportError, ValueError, AttributeError) as exc:
        logger.debug("探测 PyMySQL 模块失败: %s", exc)
        return None
    import pymysql  # type: ignore[import-untyped]

    return pymysql


def _resolve_ca_file(custom_ca_path: str) -> Optional[str]:
    cleaned = str(custom_ca_path or "").strip()
    if cleaned:
        return cleaned
    try:
        import certifi

        return str(certifi.where())
    except Exception as exc:
        logger.debug("加载 certifi CA 证书路径失败，将回退系统默认证书: %s", exc)
        return None


def _build_ssl_context(ssl_mode: str, custom_ca_path: str) -> Optional[ssl.SSLContext]:
    if ssl_mode == "disabled":
        return None
    ca_file = _resolve_ca_file(custom_ca_path)
    ctx = ssl.create_default_context(cafile=ca_file)
    if ssl_mode == "verify_identity":
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx
    if ssl_mode == "verify_ca":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        return ctx
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _resolve_connection_setup(
    profile_id: str,
    config_service: Optional[CloudDbConfigService],
) -> Tuple[str, Dict[str, Any], str]:
    svc = config_service or get_cloud_db_config_service()
    pid = svc._validate_profile_id(profile_id)
    effective, password = svc._resolve_effective_probe_params(pid, None)
    return pid, effective, password


def _open_cluster_connection(
    pymysql_mod: Any,
    effective: Dict[str, Any],
    password: str,
) -> Any:
    connect_kwargs: Dict[str, Any] = {
        "host": effective["host"],
        "port": effective["port"],
        "user": effective["username"],
        "password": password,
        "connect_timeout": effective["connect_timeout_sec"],
        "read_timeout": effective["read_timeout_sec"],
        "write_timeout": effective["write_timeout_sec"],
        "charset": "utf8mb4",
        "autocommit": True,
        "init_command": "SET time_zone = '+00:00'",
    }
    ssl_ctx = _build_ssl_context(effective["ssl_mode"], effective["ssl_ca_path"])
    if ssl_ctx is not None:
        connect_kwargs["ssl"] = ssl_ctx
    return pymysql_mod.connect(**connect_kwargs)


def _check_connect_ready(
    profile_id: str,
    config_service: Optional[CloudDbConfigService],
) -> Tuple[Optional[str], Optional[Dict[str, Any]], Optional[str], Optional[Any], Optional[Dict[str, Any]]]:
    pid, effective, password = _resolve_connection_setup(profile_id, config_service)
    missing = [
        label
        for key, label in (("host", "主机地址"), ("username", "用户名"))
        if not effective.get(key)
    ]
    if not password:
        missing.append("密码")
    if missing:
        err = {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "error_code": "invalid_config",
            "error": f"云端数据库配置不完整，缺少: {', '.join(missing)}",
        }
        return None, None, None, None, err

    pymysql_mod = _load_pymysql_module()
    if pymysql_mod is None:
        err = {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "error_code": "driver_missing",
            "error": "缺少 PyMySQL 驱动，请安装 requirements.txt 中的 PyMySQL。",
        }
        return None, None, None, None, err

    return pid, effective, password, pymysql_mod, None


def _escape_sql_string(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\0", "\\0")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\x1a", "\\Z")
    )
    return f"'{escaped}'"


def _format_timedelta(td: datetime.timedelta) -> str:
    total_seconds = int(td.total_seconds())
    sign = "-" if total_seconds < 0 else ""
    total_seconds = abs(total_seconds)
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"'{sign}{hours:02d}:{minutes:02d}:{seconds:02d}'"


def _format_sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return "NULL" if (math.isnan(value) or math.isinf(value)) else repr(value)
    if isinstance(value, Decimal):
        return "NULL" if not value.is_finite() else str(value)
    if isinstance(value, datetime.datetime):
        fmt = "%Y-%m-%d %H:%M:%S.%f" if value.microsecond else "%Y-%m-%d %H:%M:%S"
        return f"'{value.strftime(fmt)}'"
    if isinstance(value, (datetime.date, datetime.time)):
        return f"'{value.isoformat()}'"
    if isinstance(value, datetime.timedelta):
        return _format_timedelta(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"X'{bytes(value).hex()}'"
    if isinstance(value, (dict, list)):
        return _escape_sql_string(json.dumps(value, ensure_ascii=False))
    return _escape_sql_string(str(value))


def _extract_generated_columns(create_ddl: str) -> Set[str]:
    generated: Set[str] = set()
    for line in create_ddl.splitlines():
        match = _GEN_COL_LINE_RE.match(line)
        if match:
            generated.add(match.group(1))
    return generated


def _compute_file_sha256(file_path: Path) -> str:
    digest = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_text(target_path: Path, content: str) -> None:
    tmp_path = target_path.with_name(f"{target_path.name}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError as exc:
                logger.debug("清理临时文件失败 (%s): %s", tmp_path, exc)
        raise


def _build_unique_archive_path(out_dir: Path, created_dt: datetime.datetime) -> Path:
    stamp = created_dt.strftime("%Y%m%dT%H%M%SZ")
    candidate = out_dir / f"biobank_snapshot_{stamp}.sql.gz"
    if not candidate.exists():
        return candidate
    micro_stamp = created_dt.strftime("%Y%m%dT%H%M%S_%fZ")
    candidate = out_dir / f"biobank_snapshot_{micro_stamp}.sql.gz"
    counter = 1
    while candidate.exists():
        candidate = out_dir / f"biobank_snapshot_{micro_stamp}_{counter}.sql.gz"
        counter += 1
    return candidate


def _export_single_table(
    cursor: Any,
    out_fh: Any,
    db_name: str,
    table_name: str,
) -> int:
    cursor.execute(f"SHOW CREATE TABLE `{db_name}`.`{table_name}`")
    ddl_row = cursor.fetchone()
    if not ddl_row or len(ddl_row) < 2:
        raise RuntimeError(f"SHOW CREATE TABLE 未返回有效建表语句: {db_name}.{table_name}")
    create_sql = str(ddl_row[1])
    generated_cols = _extract_generated_columns(create_sql)

    out_fh.write(f"\n-- Table structure for `{db_name}`.`{table_name}`\n")
    out_fh.write(f"DROP TABLE IF EXISTS `{table_name}`;\n")
    out_fh.write(f"{create_sql};\n")

    cursor.execute(f"SELECT * FROM `{db_name}`.`{table_name}`")
    desc = cursor.description or []
    all_cols = [_validate_identifier(str(col[0]), "列") for col in desc]
    export_indices = [idx for idx, col in enumerate(all_cols) if col not in generated_cols]
    export_cols = [all_cols[idx] for idx in export_indices]
    col_list_sql = ", ".join(f"`{col}`" for col in export_cols)

    total_rows = 0
    while True:
        chunk = cursor.fetchmany(_FETCH_CHUNK_SIZE)
        if not chunk:
            break
        total_rows += len(chunk)
        if not export_indices:
            continue
        for start in range(0, len(chunk), _INSERT_BATCH_SIZE):
            sub_rows = chunk[start : start + _INSERT_BATCH_SIZE]
            values_sql = ",\n  ".join(
                "(" + ", ".join(_format_sql_literal(row[idx]) for idx in export_indices) + ")"
                for row in sub_rows
            )
            out_fh.write(f"INSERT INTO `{table_name}` ({col_list_sql}) VALUES\n  {values_sql};\n")

    return total_rows


def _export_database_stream(
    cursor: Any,
    out_fh: Any,
    db_name: str,
) -> Dict[str, int]:
    out_fh.write(f"\n-- Database: `{db_name}`\n")
    out_fh.write(
        f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
    )
    out_fh.write(f"USE `{db_name}`;\n")

    cursor.execute(f"SHOW TABLES FROM `{db_name}`")
    table_rows = cursor.fetchall()
    table_names = [_validate_identifier(str(row[0]), "表") for row in table_rows if row and row[0]]

    counts: Dict[str, int] = {}
    for table_name in table_names:
        counts[table_name] = _export_single_table(cursor, out_fh, db_name, table_name)
    return counts


def export_databases_snapshot(
    profile_id: str,
    output_dir: Union[str, Path],
    databases: Sequence[str] = ("biobank_bacterial", "biobank_viral"),
    retention_days: int = 30,
    config_service: Optional[CloudDbConfigService] = None,
) -> Dict[str, Any]:
    """将同集群双库（结构 + 数据）纯 Python 导出为 .sql.gz 归档并生成 .sha256 与 manifest.json。"""
    if not databases:
        raise ValueError("databases 不能为空")
    validated_dbs = [_validate_identifier(db, "数据库") for db in databases]

    pid, effective, password, pymysql_mod, err_res = _check_connect_ready(profile_id, config_service)
    if err_res is not None or pid is None or effective is None or password is None or pymysql_mod is None:
        return err_res or {"success": False, "ok": False, "error_code": "invalid_config"}

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    created_dt = _utc_now()
    created_at = _utc_iso(created_dt)
    archive_path = _build_unique_archive_path(out_dir, created_dt)
    tmp_archive_path = archive_path.with_name(f"{archive_path.name}.tmp")

    table_row_counts: Dict[str, Dict[str, int]] = {}
    conn: Any = None
    try:
        conn = _open_cluster_connection(pymysql_mod, effective, password)
        with gzip.open(tmp_archive_path, "wt", encoding="utf-8", newline="\n") as out_fh:
            out_fh.write("-- NCBI Bio-Station Cloud DB Logical Snapshot\n")
            out_fh.write(f"-- Created At (UTC): {created_at}\n")
            out_fh.write(f"-- Profile: {pid}\n")
            out_fh.write(f"-- Databases: {', '.join(validated_dbs)}\n")
            out_fh.write("SET NAMES utf8mb4;\n")
            out_fh.write("SET time_zone = '+00:00';\n")
            out_fh.write("SET FOREIGN_KEY_CHECKS = 0;\n")

            with conn.cursor() as cursor:
                for db_name in validated_dbs:
                    table_row_counts[db_name] = _export_database_stream(cursor, out_fh, db_name)

            out_fh.write("\nSET FOREIGN_KEY_CHECKS = 1;\n")
        os.replace(tmp_archive_path, archive_path)
    except Exception as exc:
        logger.warning("云端数据库快照导出失败 (%s): %s", pid, exc)
        if tmp_archive_path.exists():
            try:
                tmp_archive_path.unlink()
            except OSError as cleanup_exc:
                logger.debug("清理失败快照临时文件异常 (%s): %s", tmp_archive_path, cleanup_exc)
        return {
            "success": False,
            "ok": False,
            "profile_id": pid,
            "error_code": "export_failed",
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception as close_exc:
                logger.debug("关闭数据库连接异常: %s", close_exc)

    archive_sha256 = _compute_file_sha256(archive_path)
    size_bytes = archive_path.stat().st_size
    sha256_path = Path(f"{archive_path}.sha256")
    _atomic_write_text(sha256_path, f"{archive_sha256}  {archive_path.name}\n")

    total_rows = sum(sum(tbl_map.values()) for tbl_map in table_row_counts.values())
    manifest_payload: Dict[str, Any] = {
        "schema_version": 1,
        "profile_id": pid,
        "archive_file": archive_path.name,
        "sha256_file": sha256_path.name,
        "databases": validated_dbs,
        "table_row_counts": table_row_counts,
        "total_rows": total_rows,
        "sha256": archive_sha256,
        "size_bytes": size_bytes,
        "created_at": created_at,
    }
    manifest_json = json.dumps(manifest_payload, ensure_ascii=False, indent=2)
    archive_stem = archive_path.name[:-7] if archive_path.name.endswith(".sql.gz") else archive_path.stem
    archive_manifest_path = out_dir / f"{archive_stem}.manifest.json"
    latest_manifest_path = out_dir / "manifest.json"
    _atomic_write_text(archive_manifest_path, manifest_json)
    _atomic_write_text(latest_manifest_path, manifest_json)

    prune_summary: Optional[Dict[str, Any]] = None
    if retention_days > 0:
        prune_summary = prune_expired_backups(out_dir, retention_days=retention_days)

    return {
        "success": True,
        "ok": True,
        "profile_id": pid,
        "archive_path": str(archive_path),
        "sha256_path": str(sha256_path),
        "manifest_path": str(latest_manifest_path),
        "archive_manifest_path": str(archive_manifest_path),
        "databases": validated_dbs,
        "table_row_counts": table_row_counts,
        "total_rows": total_rows,
        "sha256": archive_sha256,
        "size_bytes": size_bytes,
        "created_at": created_at,
        "pruned": prune_summary,
    }


def _stream_verify_gzip_utf8(archive_path: Path) -> Tuple[int, Optional[str]]:
    uncompressed_bytes = 0
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    try:
        with gzip.open(archive_path, "rb") as gz_fh:
            while True:
                chunk = gz_fh.read(_HASH_CHUNK_SIZE)
                if not chunk:
                    break
                decoder.decode(chunk, final=False)
                uncompressed_bytes += len(chunk)
        decoder.decode(b"", final=True)
    except (gzip.BadGzipFile, EOFError, OSError, UnicodeDecodeError) as exc:
        return 0, f"{type(exc).__name__}: {exc}"
    return uncompressed_bytes, None


def verify_backup_archive(archive_path: Union[str, Path]) -> Dict[str, Any]:
    """校验备份归档 .sql.gz 的 SHA-256 摘要与 Gzip/UTF-8 可读性。"""
    target = Path(archive_path)
    if not target.is_file():
        return {
            "success": False,
            "ok": False,
            "archive_path": str(target),
            "error_code": "archive_not_found",
            "error": f"备份归档不存在: {target}",
        }

    sha_path = Path(f"{target}.sha256")
    if not sha_path.is_file():
        return {
            "success": False,
            "ok": False,
            "archive_path": str(target),
            "sha256_path": str(sha_path),
            "error_code": "checksum_file_missing",
            "error": f"缺少校验文件: {sha_path}",
        }

    try:
        sha_raw = sha_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        return {
            "success": False,
            "ok": False,
            "archive_path": str(target),
            "sha256_path": str(sha_path),
            "error_code": "checksum_file_unreadable",
            "error": f"读取校验文件失败: {exc}",
        }

    expected_token = sha_raw.split()[0].lower() if sha_raw else ""
    actual_sha256 = _compute_file_sha256(target)
    if not _SHA256_HEX_RE.fullmatch(expected_token) or expected_token != actual_sha256:
        return {
            "success": False,
            "ok": False,
            "archive_path": str(target),
            "sha256_path": str(sha_path),
            "expected_sha256": expected_token,
            "actual_sha256": actual_sha256,
            "error_code": "checksum_mismatch",
            "error": "备份归档 SHA-256 校验不匹配",
        }

    uncompressed_bytes, gzip_err = _stream_verify_gzip_utf8(target)
    if gzip_err is not None:
        return {
            "success": False,
            "ok": False,
            "archive_path": str(target),
            "sha256_path": str(sha_path),
            "sha256": actual_sha256,
            "error_code": "corrupted_archive",
            "error": f"Gzip 归档解压或 UTF-8 解码失败: {gzip_err}",
        }

    return {
        "success": True,
        "ok": True,
        "archive_path": str(target),
        "sha256_path": str(sha_path),
        "sha256": actual_sha256,
        "size_bytes": target.stat().st_size,
        "uncompressed_bytes": uncompressed_bytes,
    }


def _collect_companion_files(archive_file: Path) -> List[Path]:
    companions = [
        Path(f"{archive_file}.sha256"),
        archive_file.with_name(f"{archive_file.name}.manifest.json"),
    ]
    if archive_file.name.endswith(".sql.gz"):
        stem = archive_file.name[:-7]
        companions.append(archive_file.with_name(f"{stem}.sha256"))
        companions.append(archive_file.with_name(f"{stem}.manifest.json"))
    return companions


def _maybe_prune_latest_manifest(out_dir: Path, deleted_archive_names: Set[str], cutoff_ts: float) -> Optional[str]:
    latest_manifest = out_dir / "manifest.json"
    if not latest_manifest.is_file():
        return None
    should_delete = False
    try:
        payload = json.loads(latest_manifest.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            ref_name = str(payload.get("archive_file") or "")
            if ref_name and ref_name in deleted_archive_names:
                should_delete = True
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("读取 manifest.json 失败 (%s): %s", latest_manifest, exc)
        if latest_manifest.stat().st_mtime < cutoff_ts:
            should_delete = True
    if not should_delete:
        return None
    latest_manifest.unlink()
    return str(latest_manifest)


def prune_expired_backups(
    output_dir: Union[str, Path],
    retention_days: int = 30,
) -> Dict[str, Any]:
    """清理超过 retention_days 保留期的旧归档及其配套 .sha256 / manifest 文件。"""
    if retention_days < 1:
        raise ValueError("retention_days 必须大于等于 1")

    out_dir = Path(output_dir)
    if not out_dir.is_dir():
        return {
            "success": True,
            "ok": True,
            "output_dir": str(out_dir),
            "retention_days": retention_days,
            "deleted_files": [],
            "kept_files": [],
            "deleted_count": 0,
            "kept_count": 0,
        }

    cutoff_ts = time.time() - (retention_days * 86400)
    deleted_files: List[str] = []
    deleted_archive_names: Set[str] = set()
    kept_files: List[str] = []

    for archive_file in sorted(out_dir.glob("*.sql.gz")):
        if not archive_file.is_file():
            continue
        if archive_file.stat().st_mtime >= cutoff_ts:
            kept_files.append(str(archive_file))
            continue

        deleted_archive_names.add(archive_file.name)
        archive_file.unlink()
        deleted_files.append(str(archive_file))
        for companion in _collect_companion_files(archive_file):
            if companion.is_file():
                companion.unlink()
                deleted_files.append(str(companion))

    deleted_latest = _maybe_prune_latest_manifest(out_dir, deleted_archive_names, cutoff_ts)
    if deleted_latest is not None:
        deleted_files.append(deleted_latest)

    return {
        "success": True,
        "ok": True,
        "output_dir": str(out_dir),
        "retention_days": retention_days,
        "deleted_files": deleted_files,
        "kept_files": kept_files,
        "deleted_count": len(deleted_files),
        "kept_count": len(kept_files),
    }


def _build_audit_queries(bacterial_db: str, viral_db: str) -> Dict[str, str]:
    return {
        "bacterial_duplicate_codes": (
            f"SELECT active_sample_code, COUNT(*) AS cnt "
            f"FROM `{bacterial_db}`.`bacterial_samples` "
            "WHERE active_sample_code IS NOT NULL "
            "GROUP BY active_sample_code HAVING cnt > 1"
        ),
        "viral_duplicate_codes": (
            f"SELECT active_sample_code, COUNT(*) AS cnt "
            f"FROM `{viral_db}`.`viral_samples` "
            "WHERE active_sample_code IS NOT NULL "
            "GROUP BY active_sample_code HAVING cnt > 1"
        ),
        "bacterial_duplicate_slots": (
            f"SELECT active_slot_key, COUNT(*) AS cnt "
            f"FROM `{bacterial_db}`.`sample_slot_occupancies` "
            "WHERE active_slot_key IS NOT NULL "
            "GROUP BY active_slot_key HAVING cnt > 1"
        ),
        "viral_duplicate_slots": (
            f"SELECT active_slot_key, COUNT(*) AS cnt "
            f"FROM `{viral_db}`.`sample_slot_occupancies` "
            "WHERE active_slot_key IS NOT NULL "
            "GROUP BY active_slot_key HAVING cnt > 1"
        ),
        "assay_orphan_hosts": (
            "SELECT a.id, a.phage_code, a.host_strain_code "
            f"FROM `{viral_db}`.`phage_host_assays` a "
            f"LEFT JOIN `{bacterial_db}`.`bacterial_samples` b "
            "ON b.active_sample_code = a.host_strain_code "
            "WHERE a.deleted_at IS NULL "
            "AND a.host_strain_code <> '' "
            "AND a.host_strain_code NOT LIKE 'ext:%' "
            "AND b.id IS NULL"
        ),
        "viral_sample_orphan_hosts": (
            "SELECT v.id, v.sample_code, v.host_strain_code "
            f"FROM `{viral_db}`.`viral_samples` v "
            f"LEFT JOIN `{bacterial_db}`.`bacterial_samples` b "
            "ON b.active_sample_code = v.host_strain_code "
            "WHERE v.deleted_at IS NULL "
            "AND v.host_strain_code <> '' "
            "AND b.id IS NULL"
        ),
        "bacterial_dangling_slots": (
            "SELECT o.id, o.sample_id, o.active_slot_key "
            f"FROM `{bacterial_db}`.`sample_slot_occupancies` o "
            f"LEFT JOIN `{bacterial_db}`.`bacterial_samples` s "
            "ON s.id = o.sample_id AND s.deleted_at IS NULL "
            "WHERE o.deleted_at IS NULL AND s.id IS NULL"
        ),
        "viral_dangling_slots": (
            "SELECT o.id, o.sample_id, o.active_slot_key "
            f"FROM `{viral_db}`.`sample_slot_occupancies` o "
            f"LEFT JOIN `{viral_db}`.`viral_samples` s "
            "ON s.id = o.sample_id AND s.deleted_at IS NULL "
            "WHERE o.deleted_at IS NULL AND s.id IS NULL"
        ),
    }


def _to_json_primitive(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value)


def _check_audit_required_tables(cursor: Any, bact_db: str, vir_db: str) -> List[str]:
    """在执行双库巡检前核查 5 张核心表是否均已在云端初始化。"""
    required_tables = tuple(
        (bact_db if scope == "bacterial" else vir_db, table_name)
        for scope, table_name in _AUDIT_REQUIRED_TABLES
    )
    table_names = tuple(dict.fromkeys(table_name for _, table_name in required_tables))
    placeholders = ", ".join(["%s"] * len(table_names))
    sql = (
        "SELECT TABLE_SCHEMA, TABLE_NAME "
        "FROM information_schema.TABLES "
        f"WHERE TABLE_SCHEMA IN (%s, %s) AND TABLE_NAME IN ({placeholders})"
    )
    cursor.execute(sql, (bact_db, vir_db, *table_names))
    rows = cursor.fetchall() or []
    existing: Set[Tuple[str, str]] = {
        (str(row[0]), str(row[1]))
        for row in rows
        if row and len(row) >= 2 and row[0] and row[1]
    }
    return [
        f"{schema}.{table}"
        for schema, table in required_tables
        if (schema, table) not in existing
    ]


def _run_single_audit_check(
    cursor: Any,
    name: str,
    category: str,
    description: str,
    sql: str,
) -> Dict[str, Any]:
    cursor.execute(sql)
    desc = cursor.description or []
    col_names = [str(col[0]) for col in desc]

    issue_count = 0
    sample_rows: List[Dict[str, Any]] = []
    while True:
        chunk = cursor.fetchmany(_FETCH_CHUNK_SIZE)
        if not chunk:
            break
        issue_count += len(chunk)
        for row in chunk:
            if len(sample_rows) >= _AUDIT_SAMPLE_LIMIT:
                break
            row_dict = {
                (col_names[idx] if idx < len(col_names) else f"col_{idx}"): _to_json_primitive(val)
                for idx, val in enumerate(row)
            }
            sample_rows.append(row_dict)

    return {
        "name": name,
        "category": category,
        "description": description,
        "issue_count": issue_count,
        "passed": issue_count == 0,
        "sample_rows": sample_rows,
    }


def run_consistency_audit(
    profile_id: str,
    bacterial_db: str = "biobank_bacterial",
    viral_db: str = "biobank_viral",
    config_service: Optional[CloudDbConfigService] = None,
) -> Dict[str, Any]:
    """执行 TiDB 同集群双库联合一致性巡检（覆盖 v2.1 第 6.2 节全部 5 类 8 项只读检查）。"""
    bact_db = _validate_identifier(bacterial_db, "细菌数据库")
    vir_db = _validate_identifier(viral_db, "病毒数据库")

    pid, effective, password, pymysql_mod, err_res = _check_connect_ready(profile_id, config_service)
    if err_res is not None or pid is None or effective is None or password is None or pymysql_mod is None:
        base_err = err_res or {"success": False, "ok": False, "error_code": "invalid_config"}
        return {**base_err, "passed": False, "total_issues": 0}

    queries = _build_audit_queries(bact_db, vir_db)
    checks: Dict[str, Dict[str, Any]] = {}
    conn: Any = None
    try:
        conn = _open_cluster_connection(pymysql_mod, effective, password)
        with conn.cursor() as cursor:
            missing_tables = _check_audit_required_tables(cursor, bact_db, vir_db)
            if missing_tables:
                return {
                    "success": False,
                    "ok": False,
                    "passed": False,
                    "total_issues": 0,
                    "profile_id": pid,
                    "bacterial_db": bact_db,
                    "viral_db": vir_db,
                    "error_code": "schema_not_initialized",
                    "missing_tables": missing_tables,
                    "error": (
                        f"云端数据库尚未完成表结构初始化，缺少以下核心表：{', '.join(missing_tables)}。"
                        "请先在细菌库和病毒库槽位点击「初始化表结构」后再执行双库一致性巡检。"
                    ),
                }
            for check_name, category, description in _AUDIT_SPECS:
                checks[check_name] = _run_single_audit_check(
                    cursor,
                    check_name,
                    category,
                    description,
                    queries[check_name],
                )
    except Exception as exc:
        logger.warning("云端双库一致性巡检失败 (%s): %s", pid, exc)
        return {
            "success": False,
            "ok": False,
            "passed": False,
            "total_issues": 0,
            "profile_id": pid,
            "bacterial_db": bact_db,
            "viral_db": vir_db,
            "error_code": "audit_failed",
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception as close_exc:
                logger.debug("关闭数据库连接异常: %s", close_exc)

    total_issues = sum(int(item["issue_count"]) for item in checks.values())
    return {
        "success": True,
        "ok": True,
        "passed": total_issues == 0,
        "total_issues": total_issues,
        "profile_id": pid,
        "bacterial_db": bact_db,
        "viral_db": vir_db,
        "checked_at": _utc_iso(),
        "checks": checks,
    }


__all__ = [
    "export_databases_snapshot",
    "prune_expired_backups",
    "run_consistency_audit",
    "verify_backup_archive",
]
