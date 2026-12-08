# -*- coding: utf-8 -*-
"""
阶段 3：云端用户服务数据库（`auth` 槽位）账户密码认证与会话管理服务。

职责边界：
- 仅面向 `auth` 云库槽位提供账号初始化、用户管理、登录锁定、SHA-256 会话校验与审计日志；
- 密码仅采用 `hashlib.scrypt` + 16 字节随机盐 + `hmac.compare_digest` 恒定时间比对；
- 会话表仅存令牌的 SHA-256 十六进制摘要，绝不落库明文会话令牌；
- 当本地 `auth_enabled` 关闭或未配置 `auth` 云库槽位时保持待机，不阻塞任何现有本地/同步业务。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, Union

from src.backend.services.cloud_db import outbox_store
from src.backend.services.cloud_db.migrator import (
    _load_pymysql_module,
    _open_connection,
    _validate_database_name,
)
from src.backend.services.cloud_db.schema_registry import AUTH_TABLES
from src.backend.services.cloud_db_config_service import (
    CloudDbConfigService,
    get_cloud_db_config_service,
    is_driver_available,
)

logger = logging.getLogger(__name__)

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")
_ALLOWED_ROLES: Tuple[str, ...] = ("admin", "member", "viewer")
_MIN_PASSWORD_LEN = 8
_MAX_PASSWORD_LEN = 128
_MAX_FAILED_ATTEMPTS = 5
_LOCK_MINUTES = 15


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _format_utc_dt(dt: datetime) -> str:
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _parse_utc_dt(raw: Any) -> Optional[datetime]:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw.astimezone(timezone.utc)
    text = str(raw).strip()
    if not text:
        return None
    normalized = text.replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(normalized, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_password(password: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    """使用 scrypt 算法对密码加盐派生哈希，返回 (hash_hex, salt_hex)。"""
    salt = salt_hex if salt_hex is not None else secrets.token_hex(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt.encode("utf-8"),
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return derived.hex(), salt


def verify_password(password: str, stored_hash: str, salt_hex: str) -> bool:
    """使用恒定时间比对校验明文密码与存储哈希。"""
    if not password or not stored_hash or not salt_hex:
        return False
    try:
        candidate_hash, _ = hash_password(password, salt_hex)
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(candidate_hash, stored_hash)


def _err(error_code: str, message: str, **extra: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "success": False,
        "ok": False,
        "error_code": error_code,
        "error": message,
    }
    payload.update(extra)
    return payload


def _validate_username(username: str) -> Optional[str]:
    cleaned = str(username or "").strip()
    if not _USERNAME_RE.fullmatch(cleaned):
        return None
    return cleaned


def _validate_password(password: str) -> Optional[str]:
    if not isinstance(password, str) or not password:
        return None
    if len(password) < _MIN_PASSWORD_LEN or len(password) > _MAX_PASSWORD_LEN:
        return None
    return password


def _validate_role(role: str) -> Optional[str]:
    cleaned = str(role or "").strip().lower()
    return cleaned if cleaned in _ALLOWED_ROLES else None


def _sanitize_public_row(row: Tuple[Any, ...]) -> Dict[str, Any]:
    (
        uid,
        username,
        display_name,
        role,
        is_active,
        failed_attempts,
        locked_until,
        last_login_at,
        created_at,
        updated_at,
    ) = row
    return {
        "id": str(uid),
        "username": str(username),
        "display_name": str(display_name or ""),
        "role": str(role or "member"),
        "is_active": bool(int(is_active or 0)),
        "failed_attempts": int(failed_attempts or 0),
        "locked_until": str(locked_until) if locked_until is not None else None,
        "last_login_at": str(last_login_at) if last_login_at is not None else None,
        "created_at": str(created_at or ""),
        "updated_at": str(updated_at or ""),
    }


def _resolve_auth_profile(
    config_service: Optional[CloudDbConfigService],
) -> Tuple[Dict[str, Any], str, bool]:
    svc = config_service or get_cloud_db_config_service()
    effective, password = svc._resolve_effective_probe_params("auth", None)
    configured = bool(
        effective.get("host")
        and effective.get("database")
        and effective.get("username")
        and password
    )
    return effective, password, configured


def _open_auth_connection(
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Tuple[Optional[Any], str, Optional[Dict[str, Any]]]:
    effective, password, configured = _resolve_auth_profile(config_service)
    database = str(effective.get("database") or "").strip()

    if connection_factory is not None:
        target_db = database or "biobank_auth"
        try:
            conn = connection_factory()
            if hasattr(conn, "select_db") and target_db:
                conn.select_db(target_db)
            return conn, target_db, None
        except Exception as exc:
            logger.warning("用户服务自定义连接打开失败: %s", exc)
            return None, target_db, _err("connect_failed", f"{type(exc).__name__}: {exc}")

    if not configured:
        return None, database, _err("invalid_config", "请先完整配置用户服务云数据库 (auth) 槽位")

    try:
        safe_db = _validate_database_name(database)
    except ValueError as exc:
        return None, database, _err("invalid_config", str(exc))

    pymysql_mod = _load_pymysql_module()
    if pymysql_mod is None:
        return None, safe_db, _err("driver_missing", "缺少 PyMySQL 驱动，无法连接用户服务云库")

    try:
        conn = _open_connection(pymysql_mod, effective, password)
        conn.select_db(safe_db)
        return conn, safe_db, None
    except Exception as exc:
        logger.warning("用户服务云库连接失败: %s", exc)
        return None, safe_db, _err("connect_failed", f"{type(exc).__name__}: {exc}")


def _write_audit_log(
    cursor: Any,
    *,
    username: str,
    user_id: str,
    action: str,
    device_id: str,
    detail: str,
) -> None:
    cursor.execute(
        "INSERT INTO `auth_audit_logs` (`username`, `user_id`, `action`, `device_id`, `detail`) "
        "VALUES (%s, %s, %s, %s, %s)",
        (username[:64], user_id[:64], action[:32], device_id[:64], detail[:512]),
    )


def _commit_if_supported(conn: Any) -> None:
    if hasattr(conn, "commit"):
        try:
            conn.commit()
        except Exception as exc:
            logger.debug("用户服务连接提交忽略异常: %s", exc)


def _fetch_public_user_by_id(cursor: Any, user_id: str) -> Optional[Dict[str, Any]]:
    cursor.execute(
        "SELECT id, username, display_name, role, is_active, failed_attempts, "
        "locked_until, last_login_at, created_at, updated_at "
        "FROM `auth_users` WHERE id = %s",
        (user_id,),
    )
    row = cursor.fetchone()
    return _sanitize_public_row(row) if row is not None else None


def _probe_remote_auth_schema(
    conn: Any,
    database: str,
) -> Tuple[bool, int, bool, str]:
    required_tables = {spec.name for spec in AUTH_TABLES}
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s",
                (database,),
            )
            existing = {str(r[0]) for r in cur.fetchall() if r and r[0]}
            if not required_tables.issubset(existing):
                missing = sorted(required_tables - existing)
                return False, 0, False, f"用户服务表结构尚未就绪，缺少表: {', '.join(missing)}"

            cur.execute("SELECT COUNT(*) FROM `auth_users`")
            total_row = cur.fetchone()
            user_count = int(total_row[0] or 0) if total_row else 0

            cur.execute("SELECT COUNT(*) FROM `auth_users` WHERE role = 'admin' AND is_active = 1")
            admin_row = cur.fetchone()
            admin_initialized = bool(int(admin_row[0] or 0)) if admin_row else False
            return True, user_count, admin_initialized, ""
    except Exception as exc:
        return False, 0, False, f"{type(exc).__name__}: {exc}"


def _collect_auth_status(
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    effective, _, profile_configured = _resolve_auth_profile(config_service)
    auth_enabled = outbox_store.get_auth_enabled(db_path=db_path)
    operator_name = outbox_store.get_operator_name(db_path=db_path)
    device_id = outbox_store.get_device_id(db_path=db_path)
    driver_ok = is_driver_available()

    result: Dict[str, Any] = {
        "success": True,
        "ok": True,
        "auth_enabled": auth_enabled,
        "profile_configured": profile_configured,
        "profile_enabled": bool(effective.get("enabled", False)),
        "database": str(effective.get("database") or ""),
        "schema_ready": False,
        "user_count": 0,
        "admin_initialized": False,
        "driver_available": driver_ok,
        "operator_name": operator_name,
        "device_id": device_id,
        "probe_error": "",
    }

    if connection_factory is None and not profile_configured:
        result["probe_error"] = "尚未配置用户服务云数据库 (auth) 槽位"
        return result
    if connection_factory is None and not driver_ok:
        result["probe_error"] = "缺少 PyMySQL 驱动"
        return result

    conn, target_db, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        result["probe_error"] = str((open_err or {}).get("error") or "连接失败")
        return result

    if not result["database"]:
        result["database"] = target_db

    with closing(conn):
        ready, user_count, admin_init, probe_err = _probe_remote_auth_schema(conn, target_db)
    result["schema_ready"] = ready
    result["user_count"] = user_count
    result["admin_initialized"] = admin_init
    result["probe_error"] = probe_err
    return result


def get_auth_status(
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """探测本地登录门禁开关与远端 `auth` 云库就绪状态，断网或未配置时优雅返回。"""
    return _collect_auth_status(
        config_service=config_service,
        db_path=db_path,
        connection_factory=connection_factory,
    )


def set_auth_enabled(
    enabled: bool,
    db_path: Optional[Union[str, Path]] = None,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """切换本地登录门禁总开关并返回最新状态。"""
    outbox_store.set_auth_enabled(enabled, db_path=db_path)
    return _collect_auth_status(
        config_service=config_service,
        db_path=db_path,
        connection_factory=connection_factory,
    )


def _create_user_record(
    *,
    username: str,
    password: str,
    display_name: str,
    role: str,
    audit_action: str,
    require_no_active_admin: bool,
    config_service: Optional[CloudDbConfigService],
    db_path: Optional[Union[str, Path]],
    connection_factory: Optional[Callable[[], Any]],
) -> Dict[str, Any]:
    clean_user = _validate_username(username)
    if clean_user is None:
        return _err("invalid_input", "用户名须为 3~64 位字母、数字或 _ . -")
    clean_pwd = _validate_password(password)
    if clean_pwd is None:
        return _err("invalid_input", "密码长度须为 8~128 位")
    clean_role = _validate_role(role)
    if clean_role is None:
        return _err("invalid_input", f"不支持的角色类型: {role}")

    conn, _, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or _err("connect_failed", "连接用户服务云库失败")

    dev_id = outbox_store.get_device_id(db_path=db_path)
    clean_display = str(display_name or "").strip()[:128]
    try:
        with closing(conn), conn.cursor() as cur:
            if require_no_active_admin:
                cur.execute("SELECT COUNT(*) FROM `auth_users` WHERE role = 'admin' AND is_active = 1")
                admin_row = cur.fetchone()
                if admin_row and int(admin_row[0] or 0) > 0:
                    return _err("admin_already_exists", "已存在活跃管理员账号，禁止重复初始化")

            cur.execute("SELECT id FROM `auth_users` WHERE username = %s", (clean_user,))
            if cur.fetchone() is not None:
                return _err("username_exists", f"用户名 '{clean_user}' 已存在")

            user_id = f"usr_{uuid.uuid4().hex}"
            pwd_hash, pwd_salt = hash_password(clean_pwd)
            cur.execute(
                "INSERT INTO `auth_users` "
                "(`id`, `username`, `display_name`, `role`, `password_hash`, `password_salt`, `is_active`) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (user_id, clean_user, clean_display, clean_role, pwd_hash, pwd_salt, 1),
            )
            _write_audit_log(
                cur,
                username=clean_user,
                user_id=user_id,
                action=audit_action,
                device_id=dev_id,
                detail=f"role={clean_role}",
            )
            _commit_if_supported(conn)
            user_obj = _fetch_public_user_by_id(cur, user_id)
    except Exception as exc:
        logger.warning("用户服务创建账号失败 (%s): %s", clean_user, exc)
        return _err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {"success": True, "ok": True, "user": user_obj}


def bootstrap_admin(
    username: str,
    password: str,
    display_name: str = "管理员",
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """在尚未存在活跃管理员时初始化首任管理员账号。"""
    return _create_user_record(
        username=username,
        password=password,
        display_name=display_name,
        role="admin",
        audit_action="bootstrap_admin",
        require_no_active_admin=True,
        config_service=config_service,
        db_path=db_path,
        connection_factory=connection_factory,
    )


def create_user(
    username: str,
    password: str,
    display_name: str = "",
    role: str = "member",
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """创建新用户账号并写入审计日志。"""
    return _create_user_record(
        username=username,
        password=password,
        display_name=display_name,
        role=role,
        audit_action="create_user",
        require_no_active_admin=False,
        config_service=config_service,
        db_path=db_path,
        connection_factory=connection_factory,
    )


def list_users(
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """列出全部用户脱敏信息，绝不返回密码哈希或盐值。"""
    conn, _, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or _err("connect_failed", "连接用户服务云库失败")

    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, display_name, role, is_active, failed_attempts, "
                "locked_until, last_login_at, created_at, updated_at "
                "FROM `auth_users` ORDER BY created_at ASC"
            )
            users = [_sanitize_public_row(row) for row in cur.fetchall()]
    except Exception as exc:
        logger.warning("查询用户列表失败: %s", exc)
        return _err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {"success": True, "ok": True, "users": users}


def set_user_active(
    user_id: str,
    is_active: bool,
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """启用或停用指定用户；禁止停用最后一个活跃管理员，停用时吊销其所有未过期会话。"""
    uid = str(user_id or "").strip()
    if not uid:
        return _err("invalid_input", "user_id 不能为空")
    target_flag = 1 if bool(is_active) else 0

    conn, _, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or _err("connect_failed", "连接用户服务云库失败")

    dev_id = outbox_store.get_device_id(db_path=db_path)
    now_str = _format_utc_dt(_utc_now())
    try:
        with closing(conn), conn.cursor() as cur:
            user_obj = _fetch_public_user_by_id(cur, uid)
            if user_obj is None:
                return _err("user_not_found", f"未找到用户: {uid}")

            if target_flag == 0 and user_obj["role"] == "admin" and user_obj["is_active"]:
                cur.execute("SELECT COUNT(*) FROM `auth_users` WHERE role = 'admin' AND is_active = 1")
                admin_row = cur.fetchone()
                if admin_row and int(admin_row[0] or 0) <= 1:
                    return _err("last_admin_protected", "禁止停用最后一个活跃管理员账号")

            cur.execute(
                "UPDATE `auth_users` SET is_active = %s WHERE id = %s",
                (target_flag, uid),
            )
            if target_flag == 0:
                cur.execute(
                    "UPDATE `auth_sessions` SET revoked_at = %s WHERE user_id = %s AND revoked_at IS NULL",
                    (now_str, uid),
                )
            _write_audit_log(
                cur,
                username=user_obj["username"],
                user_id=uid,
                action="enable_user" if target_flag == 1 else "disable_user",
                device_id=dev_id,
                detail=f"is_active={target_flag}",
            )
            _commit_if_supported(conn)
            updated = _fetch_public_user_by_id(cur, uid)
    except Exception as exc:
        logger.warning("更新用户启用状态失败 (%s): %s", uid, exc)
        return _err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {"success": True, "ok": True, "user": updated}


def _handle_failed_login(
    cur: Any,
    conn: Any,
    user_id: str,
    username: str,
    prev_attempts: int,
    dev_id: str,
    now_utc: datetime,
) -> Dict[str, Any]:
    new_attempts = prev_attempts + 1
    if new_attempts >= _MAX_FAILED_ATTEMPTS:
        locked_str = _format_utc_dt(now_utc + timedelta(minutes=_LOCK_MINUTES))
        cur.execute(
            "UPDATE `auth_users` SET failed_attempts = %s, locked_until = %s WHERE id = %s",
            (new_attempts, locked_str, user_id),
        )
        _write_audit_log(
            cur,
            username=username,
            user_id=user_id,
            action="login_locked",
            device_id=dev_id,
            detail=f"failed_attempts={new_attempts}",
        )
        _commit_if_supported(conn)
        return _err(
            "account_locked",
            f"连续登录失败 {_MAX_FAILED_ATTEMPTS} 次，账号已锁定 {_LOCK_MINUTES} 分钟",
            failed_attempts=new_attempts,
            locked_until=locked_str,
        )

    cur.execute(
        "UPDATE `auth_users` SET failed_attempts = %s WHERE id = %s",
        (new_attempts, user_id),
    )
    _write_audit_log(
        cur,
        username=username,
        user_id=user_id,
        action="login_failed",
        device_id=dev_id,
        detail=f"failed_attempts={new_attempts}",
    )
    _commit_if_supported(conn)
    return _err(
        "invalid_credentials",
        "用户名或密码错误",
        failed_attempts=new_attempts,
    )


def login(
    username: str,
    password: str,
    device_id: str = "",
    remember_days: int = 7,
    sync_operator: bool = True,
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """校验账号密码、处理失败锁定、签发 SHA-256 会话并按需同步本地操作员姓名。"""
    clean_user = str(username or "").strip()
    if not clean_user or not password:
        return _err("invalid_credentials", "用户名和密码不能为空")

    days_clamped = max(1, min(90, int(remember_days or 7)))
    conn, _, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or _err("connect_failed", "连接用户服务云库失败")

    dev_id = str(device_id or "").strip() or outbox_store.get_device_id(db_path=db_path)
    now_utc = _utc_now()
    now_str = _format_utc_dt(now_utc)

    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, display_name, role, password_hash, password_salt, "
                "is_active, failed_attempts, locked_until, last_login_at, created_at, updated_at "
                "FROM `auth_users` WHERE username = %s",
                (clean_user,),
            )
            row = cur.fetchone()
            if row is None:
                _write_audit_log(
                    cur,
                    username=clean_user,
                    user_id="",
                    action="login_failed",
                    device_id=dev_id,
                    detail="user_not_found",
                )
                _commit_if_supported(conn)
                return _err("invalid_credentials", "用户名或密码错误")

            (
                uid,
                uname,
                display_name,
                role,
                pwd_hash,
                pwd_salt,
                is_active,
                failed_attempts,
                locked_until,
                _last_login_at,
                created_at,
                updated_at,
            ) = row
            uid_s = str(uid)
            uname_s = str(uname)

            if not bool(int(is_active or 0)):
                _write_audit_log(
                    cur,
                    username=uname_s,
                    user_id=uid_s,
                    action="login_failed",
                    device_id=dev_id,
                    detail="account_disabled",
                )
                _commit_if_supported(conn)
                return _err("account_disabled", "账号已被停用，请联系管理员")

            locked_dt = _parse_utc_dt(locked_until)
            if locked_dt is not None and locked_dt > now_utc:
                _write_audit_log(
                    cur,
                    username=uname_s,
                    user_id=uid_s,
                    action="login_locked",
                    device_id=dev_id,
                    detail=f"locked_until={locked_until}",
                )
                _commit_if_supported(conn)
                return _err(
                    "account_locked",
                    "账号处于临时锁定状态，请稍后再试",
                    locked_until=str(locked_until),
                )

            if not verify_password(password, str(pwd_hash or ""), str(pwd_salt or "")):
                return _handle_failed_login(
                    cur,
                    conn,
                    uid_s,
                    uname_s,
                    int(failed_attempts or 0),
                    dev_id,
                    now_utc,
                )

            cur.execute(
                "UPDATE `auth_users` SET failed_attempts = 0, locked_until = NULL, last_login_at = %s "
                "WHERE id = %s",
                (now_str, uid_s),
            )
            token = secrets.token_urlsafe(32)
            token_sha = _hash_token(token)
            session_id = f"ses_{uuid.uuid4().hex}"
            expires_str = _format_utc_dt(now_utc + timedelta(days=days_clamped))
            cur.execute(
                "INSERT INTO `auth_sessions` (`id`, `user_id`, `token_sha256`, `device_id`, `expires_at`) "
                "VALUES (%s, %s, %s, %s, %s)",
                (session_id, uid_s, token_sha, dev_id, expires_str),
            )
            _write_audit_log(
                cur,
                username=uname_s,
                user_id=uid_s,
                action="login_ok",
                device_id=dev_id,
                detail=f"session_id={session_id}",
            )
            _commit_if_supported(conn)

            user_obj = _sanitize_public_row(
                (
                    uid_s,
                    uname_s,
                    display_name,
                    role,
                    is_active,
                    0,
                    None,
                    now_str,
                    created_at,
                    updated_at,
                )
            )
    except Exception as exc:
        logger.warning("用户登录处理失败 (%s): %s", clean_user, exc)
        return _err("auth_db_error", f"{type(exc).__name__}: {exc}")

    operator_synced = False
    if sync_operator:
        op_label = str(user_obj["display_name"] or user_obj["username"]).strip()
        outbox_store.set_operator_name(op_label, db_path=db_path)
        operator_synced = True

    return {
        "success": True,
        "ok": True,
        "token": token,
        "expires_at": expires_str,
        "user": user_obj,
        "operator_synced": operator_synced,
    }


def verify_session(
    token: str,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """校验会话令牌有效性与对应账号启用状态，返回认证结果。"""
    cleaned = str(token or "").strip()
    if not cleaned:
        return _err("invalid_session", "会话令牌为空", authenticated=False)

    conn, _, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return _err(
            str((open_err or {}).get("error_code") or "connect_failed"),
            str((open_err or {}).get("error") or "连接用户服务云库失败"),
            authenticated=False,
        )

    token_sha = _hash_token(cleaned)
    now_utc = _utc_now()
    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT s.id, s.user_id, s.device_id, s.expires_at, s.revoked_at, "
                "u.username, u.display_name, u.role, u.is_active, u.last_login_at, u.created_at, u.updated_at "
                "FROM `auth_sessions` s JOIN `auth_users` u ON s.user_id = u.id "
                "WHERE s.token_sha256 = %s",
                (token_sha,),
            )
            row = cur.fetchone()
    except Exception as exc:
        logger.warning("校验会话失败: %s", exc)
        return _err("auth_db_error", f"{type(exc).__name__}: {exc}", authenticated=False)

    if row is None:
        return _err("invalid_session", "会话不存在或已失效", authenticated=False)

    (
        sid,
        uid,
        dev_id,
        expires_at,
        revoked_at,
        uname,
        display_name,
        role,
        is_active,
        last_login_at,
        created_at,
        updated_at,
    ) = row

    if revoked_at is not None:
        return _err("invalid_session", "会话已吊销", authenticated=False)
    exp_dt = _parse_utc_dt(expires_at)
    if exp_dt is None or exp_dt <= now_utc:
        return _err("invalid_session", "会话已过期", authenticated=False)
    if not bool(int(is_active or 0)):
        return _err("invalid_session", "对应账号已停用", authenticated=False)

    return {
        "success": True,
        "ok": True,
        "authenticated": True,
        "user": _sanitize_public_row(
            (uid, uname, display_name, role, is_active, 0, None, last_login_at, created_at, updated_at)
        ),
        "session": {
            "id": str(sid),
            "device_id": str(dev_id or ""),
            "expires_at": str(expires_at),
        },
    }


def logout(
    token: str,
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """吊销当前会话令牌并写入登出审计日志。"""
    cleaned = str(token or "").strip()
    if not cleaned:
        return {"success": True, "ok": True, "revoked": False}

    conn, _, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or _err("connect_failed", "连接用户服务云库失败")

    token_sha = _hash_token(cleaned)
    now_str = _format_utc_dt(_utc_now())
    dev_id = outbox_store.get_device_id(db_path=db_path)
    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT s.user_id, u.username FROM `auth_sessions` s "
                "LEFT JOIN `auth_users` u ON s.user_id = u.id WHERE s.token_sha256 = %s",
                (token_sha,),
            )
            info = cur.fetchone()
            cur.execute(
                "UPDATE `auth_sessions` SET revoked_at = %s "
                "WHERE token_sha256 = %s AND revoked_at IS NULL",
                (now_str, token_sha),
            )
            revoked = int(getattr(cur, "rowcount", 0) or 0) > 0
            if info is not None:
                _write_audit_log(
                    cur,
                    username=str(info[1] or ""),
                    user_id=str(info[0] or ""),
                    action="logout",
                    device_id=dev_id,
                    detail=f"revoked={revoked}",
                )
            _commit_if_supported(conn)
    except Exception as exc:
        logger.warning("登出吊销会话失败: %s", exc)
        return _err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {"success": True, "ok": True, "revoked": revoked}


def change_password(
    username: str,
    old_password: str,
    new_password: str,
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """校验旧密码后更新密码哈希，并吊销该用户全部未过期会话。"""
    clean_user = str(username or "").strip()
    if not clean_user or not old_password:
        return _err("invalid_input", "用户名与旧密码不能为空")
    clean_new = _validate_password(new_password)
    if clean_new is None:
        return _err("invalid_input", "新密码长度须为 8~128 位")

    conn, _, open_err = _open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or _err("connect_failed", "连接用户服务云库失败")

    dev_id = outbox_store.get_device_id(db_path=db_path)
    now_str = _format_utc_dt(_utc_now())
    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, display_name, role, password_hash, password_salt, "
                "is_active, failed_attempts, locked_until, last_login_at, created_at, updated_at "
                "FROM `auth_users` WHERE username = %s",
                (clean_user,),
            )
            row = cur.fetchone()
            if row is None:
                return _err("user_not_found", f"未找到用户: {clean_user}")

            uid_s = str(row[0])
            uname_s = str(row[1])
            if not bool(int(row[6] or 0)):
                return _err("account_disabled", "账号已被停用，禁止修改密码")
            if not verify_password(old_password, str(row[4] or ""), str(row[5] or "")):
                return _err("invalid_credentials", "旧密码校验失败")

            new_hash, new_salt = hash_password(clean_new)
            cur.execute(
                "UPDATE `auth_users` SET password_hash = %s, password_salt = %s WHERE id = %s",
                (new_hash, new_salt, uid_s),
            )
            cur.execute(
                "UPDATE `auth_sessions` SET revoked_at = %s WHERE user_id = %s AND revoked_at IS NULL",
                (now_str, uid_s),
            )
            _write_audit_log(
                cur,
                username=uname_s,
                user_id=uid_s,
                action="change_password",
                device_id=dev_id,
                detail="all_active_sessions_revoked",
            )
            _commit_if_supported(conn)
    except Exception as exc:
        logger.warning("修改密码失败 (%s): %s", clean_user, exc)
        return _err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {"success": True, "ok": True}
