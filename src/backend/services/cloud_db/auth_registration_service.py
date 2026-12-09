# -*- coding: utf-8 -*-
"""
阶段 3B：云端用户服务自助注册、邀请码验证与认证审计查询服务。

职责边界：
- 独立承载邀请码签发/列表/吊销、自助注册（邀请码即时激活与无码待审双路径）及审计日志查询；
- 邀请码明文仅在签发响应中返回一次，数据库仅持久化标准化后的 SHA-256 摘要与脱敏前缀；
- 复用 auth_service 的密码派生、连接打开与审计记录工具，避免单文件膨胀。
"""

from __future__ import annotations

import logging
import secrets
import uuid
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from src.backend.services.cloud_db import auth_service, outbox_store
from src.backend.services.cloud_db_config_service import CloudDbConfigService

logger = logging.getLogger(__name__)

_INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _normalize_invite_code(raw_code: str) -> str:
    return "".join(str(raw_code or "").strip().upper().split())


def _generate_invite_code() -> Tuple[str, str, str]:
    """生成高熵邀请码，返回 (plain_code, code_sha256, masked_prefix)。"""
    seg1 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    seg2 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    seg3 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    plain = f"BIO-{seg1}-{seg2}-{seg3}"
    normalized = _normalize_invite_code(plain)
    return plain, auth_service._hash_token(normalized), f"BIO-{seg1}***"


def _sanitize_invite_row(row: Tuple[Any, ...]) -> Dict[str, Any]:
    (
        inv_id,
        code_prefix,
        role,
        max_uses,
        used_count,
        note,
        created_by,
        expires_at,
        revoked_at,
        created_at,
    ) = row
    now_utc = auth_service._utc_now()
    exp_dt = auth_service._parse_utc_dt(expires_at)
    is_revoked = revoked_at is not None
    is_expired = exp_dt is not None and exp_dt <= now_utc
    max_u = int(max_uses or 0)
    used_u = int(used_count or 0)
    is_exhausted = max_u > 0 and used_u >= max_u
    if is_revoked:
        status = "revoked"
    elif is_expired:
        status = "expired"
    elif is_exhausted:
        status = "exhausted"
    else:
        status = "active"
    return {
        "id": str(inv_id),
        "code_prefix": str(code_prefix or ""),
        "role": str(role or "member"),
        "max_uses": max_u,
        "used_count": used_u,
        "note": str(note or ""),
        "created_by": str(created_by or ""),
        "expires_at": str(expires_at) if expires_at is not None else None,
        "revoked_at": str(revoked_at) if revoked_at is not None else None,
        "created_at": str(created_at or ""),
        "status": status,
    }


def create_invite_code(
    *,
    role: str = "member",
    max_uses: int = 1,
    expires_days: int = 7,
    note: str = "",
    created_by: str = "admin",
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """签发新的注册验证邀请码，数据库仅保存 SHA-256 摘要，明文仅返回一次。"""
    clean_role = auth_service._validate_role(role)
    if clean_role is None:
        return auth_service._err("invalid_input", "角色仅允许 admin / member / viewer")

    uses_clamped = max(1, min(500, int(max_uses or 1)))
    days_clamped = max(0, min(365, int(expires_days if expires_days is not None else 7)))
    clean_note = str(note or "").strip()[:250]
    clean_creator = str(created_by or "admin").strip()[:64] or "admin"

    conn, _, open_err = auth_service._open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or auth_service._err("connect_failed", "连接用户服务云库失败")

    plain_code, code_sha, code_prefix = _generate_invite_code()
    inv_id = f"inv_{uuid.uuid4().hex}"
    now_utc = auth_service._utc_now()
    expires_str = (
        auth_service._format_utc_dt(now_utc + timedelta(days=days_clamped))
        if days_clamped > 0
        else None
    )
    dev_id = outbox_store.get_device_id(db_path=db_path)

    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "INSERT INTO `auth_invite_codes` "
                "(`id`, `code_sha256`, `code_prefix`, `role`, `max_uses`, `note`, `created_by`, `expires_at`) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (inv_id, code_sha, code_prefix, clean_role, uses_clamped, clean_note, clean_creator, expires_str),
            )
            auth_service._write_audit_log(
                cur,
                username=clean_creator,
                user_id="",
                action="invite_create",
                device_id=dev_id,
                detail=f"prefix={code_prefix}, role={clean_role}, max_uses={uses_clamped}",
            )
            auth_service._commit_if_supported(conn)
    except Exception as exc:
        logger.warning("签发邀请码失败: %s", exc)
        return auth_service._err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {
        "success": True,
        "ok": True,
        "invite_code": plain_code,
        "invite": _sanitize_invite_row(
            (
                inv_id,
                code_prefix,
                clean_role,
                uses_clamped,
                0,
                clean_note,
                clean_creator,
                expires_str,
                None,
                auth_service._format_utc_dt(now_utc),
            )
        ),
    }


def list_invite_codes(
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """查询全部脱敏邀请码台账。"""
    conn, _, open_err = auth_service._open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or auth_service._err("connect_failed", "连接用户服务云库失败")

    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT id, code_prefix, role, max_uses, used_count, note, created_by, "
                "expires_at, revoked_at, created_at FROM `auth_invite_codes` ORDER BY created_at DESC"
            )
            rows = cur.fetchall()
    except Exception as exc:
        logger.warning("查询邀请码列表失败: %s", exc)
        return auth_service._err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {
        "success": True,
        "ok": True,
        "invites": [_sanitize_invite_row(r) for r in rows],
    }


def revoke_invite_code(
    invite_id: str,
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """立即吊销指定邀请码。"""
    clean_id = str(invite_id or "").strip()
    if not clean_id:
        return auth_service._err("invalid_input", "邀请码 ID 不能为空")

    conn, _, open_err = auth_service._open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or auth_service._err("connect_failed", "连接用户服务云库失败")

    now_str = auth_service._format_utc_dt(auth_service._utc_now())
    dev_id = outbox_store.get_device_id(db_path=db_path)
    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "UPDATE `auth_invite_codes` SET revoked_at = %s WHERE id = %s AND revoked_at IS NULL",
                (now_str, clean_id),
            )
            revoked = int(getattr(cur, "rowcount", 0) or 0) > 0
            auth_service._write_audit_log(
                cur,
                username="admin",
                user_id="",
                action="invite_revoke",
                device_id=dev_id,
                detail=f"invite_id={clean_id}, revoked={revoked}",
            )
            auth_service._commit_if_supported(conn)
    except Exception as exc:
        logger.warning("吊销邀请码失败 (%s): %s", clean_id, exc)
        return auth_service._err("auth_db_error", f"{type(exc).__name__}: {exc}")

    return {"success": True, "ok": True, "invite_id": clean_id, "revoked": revoked}


def _validate_invite_row(
    cur: Any,
    invite_code: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    normalized = _normalize_invite_code(invite_code)
    code_sha = auth_service._hash_token(normalized)
    cur.execute(
        "SELECT id, code_prefix, role, max_uses, used_count, note, created_by, "
        "expires_at, revoked_at, created_at FROM `auth_invite_codes` WHERE code_sha256 = %s",
        (code_sha,),
    )
    row = cur.fetchone()
    if row is None:
        return None, auth_service._err("invalid_invite", "邀请码无效，请核对后重试")

    inv = _sanitize_invite_row(row)
    if inv["status"] == "revoked":
        return None, auth_service._err("invite_revoked", "该邀请码已被管理员吊销")
    if inv["status"] == "expired":
        return None, auth_service._err("invite_expired", "该邀请码已过期")
    if inv["status"] == "exhausted":
        return None, auth_service._err("invite_exhausted", "该邀请码使用次数已用尽")
    return inv, None


def _issue_session_after_register(
    cur: Any,
    user_id: str,
    device_id: str,
    remember_days: int,
) -> Tuple[str, str]:
    days_clamped = max(1, min(30, int(remember_days or 7)))
    token = secrets.token_urlsafe(32)
    token_sha = auth_service._hash_token(token)
    session_id = f"ses_{uuid.uuid4().hex}"
    expires_str = auth_service._format_utc_dt(auth_service._utc_now() + timedelta(days=days_clamped))
    cur.execute(
        "INSERT INTO `auth_sessions` (`id`, `user_id`, `token_sha256`, `device_id`, `expires_at`) "
        "VALUES (%s, %s, %s, %s, %s)",
        (session_id, user_id, token_sha, device_id, expires_str),
    )
    return token, expires_str


def register_user(
    *,
    username: str,
    password: str,
    display_name: str = "",
    invite_code: str = "",
    device_id: str = "",
    remember_days: int = 7,
    sync_operator: bool = True,
    config_service: Optional[CloudDbConfigService] = None,
    db_path: Optional[Union[str, Path]] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """
    用户自助注册与使用验证入口：
    - 携带有效邀请码：原子扣减额度、即时激活账号并签发登录会话令牌（verified=True）；
    - 未携带邀请码：创建待审批账号（is_active=0, pending_approval=True），待管理员在设置页启用验证后可登录。
    """
    clean_user = auth_service._validate_username(username)
    if clean_user is None:
        return auth_service._err("invalid_input", "用户名仅允许 3~64 位字母、数字、点、下划线或短横线")
    clean_pwd = auth_service._validate_password(password)
    if clean_pwd is None:
        return auth_service._err("invalid_input", "密码长度须为 8~128 位")
    clean_display = str(display_name or "").strip()[:120] or clean_user
    clean_invite = str(invite_code or "").strip()

    conn, _, open_err = auth_service._open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or auth_service._err("connect_failed", "连接用户服务云库失败")

    dev_id = str(device_id or "").strip()[:64] or outbox_store.get_device_id(db_path=db_path)
    pwd_hash, pwd_salt = auth_service.hash_password(clean_pwd)
    uid = f"usr_{uuid.uuid4().hex}"
    token = ""
    expires_str = ""
    verified = False
    assigned_role = "member"

    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute("SELECT id FROM `auth_users` WHERE username = %s", (clean_user,))
            if cur.fetchone() is not None:
                return auth_service._err("username_exists", f"用户名 '{clean_user}' 已存在")

            invite_prefix = ""
            if clean_invite:
                inv_info, inv_err = _validate_invite_row(cur, clean_invite)
                if inv_err is not None or inv_info is None:
                    return inv_err or auth_service._err("invalid_invite", "邀请码校验失败")
                cur.execute(
                    "UPDATE `auth_invite_codes` SET used_count = used_count + 1 "
                    "WHERE id = %s AND revoked_at IS NULL AND used_count < max_uses",
                    (inv_info["id"],),
                )
                if int(getattr(cur, "rowcount", 0) or 0) <= 0:
                    return auth_service._err("invite_exhausted", "该邀请码使用次数已用尽")
                verified = True
                assigned_role = str(inv_info["role"] or "member")
                invite_prefix = str(inv_info["code_prefix"] or "")

            is_active_int = 1 if verified else 0
            cur.execute(
                "INSERT INTO `auth_users` "
                "(`id`, `username`, `display_name`, `role`, `password_hash`, `password_salt`, `is_active`) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uid, clean_user, clean_display, assigned_role, pwd_hash, pwd_salt, is_active_int),
            )

            if verified:
                token, expires_str = _issue_session_after_register(cur, uid, dev_id, remember_days)
                auth_service._write_audit_log(
                    cur,
                    username=clean_user,
                    user_id=uid,
                    action="register_invite",
                    device_id=dev_id,
                    detail=f"role={assigned_role}, invite={invite_prefix}",
                )
            else:
                auth_service._write_audit_log(
                    cur,
                    username=clean_user,
                    user_id=uid,
                    action="register_pending",
                    device_id=dev_id,
                    detail="awaiting_admin_approval",
                )

            auth_service._commit_if_supported(conn)
            user_obj = auth_service._fetch_public_user_by_id(cur, uid)
    except Exception as exc:
        logger.warning("用户注册失败 (%s): %s", clean_user, exc)
        return auth_service._err("auth_db_error", f"{type(exc).__name__}: {exc}")

    operator_synced = False
    if verified and sync_operator and user_obj is not None:
        op_label = str(user_obj.get("display_name") or user_obj.get("username") or "").strip()
        if op_label:
            outbox_store.set_operator_name(op_label, db_path=db_path)
            operator_synced = True

    resp: Dict[str, Any] = {
        "success": True,
        "ok": True,
        "verified": verified,
        "pending_approval": not verified,
        "user": user_obj,
        "operator_synced": operator_synced,
    }
    if verified:
        resp["token"] = token
        resp["expires_at"] = expires_str
    else:
        resp["message"] = "注册申请已提交，请联系管理员在「云端数据库 -> 用户服务」中启用该账号完成使用验证。"
    return resp


def list_audit_logs(
    limit: int = 50,
    config_service: Optional[CloudDbConfigService] = None,
    connection_factory: Optional[Callable[[], Any]] = None,
) -> Dict[str, Any]:
    """查询最近的用户注册、登录验证与管理审计日志。"""
    lim = max(1, min(200, int(limit or 50)))
    conn, _, open_err = auth_service._open_auth_connection(config_service, connection_factory)
    if open_err is not None or conn is None:
        return open_err or auth_service._err("connect_failed", "连接用户服务云库失败")

    try:
        with closing(conn), conn.cursor() as cur:
            cur.execute(
                "SELECT id, username, user_id, action, device_id, detail, created_at "
                "FROM `auth_audit_logs` ORDER BY created_at DESC LIMIT %s",
                (lim,),
            )
            rows = cur.fetchall()
    except Exception as exc:
        logger.warning("查询认证审计日志失败: %s", exc)
        return auth_service._err("auth_db_error", f"{type(exc).__name__}: {exc}")

    logs: List[Dict[str, Any]] = [
        {
            "id": str(r[0]),
            "username": str(r[1] or ""),
            "user_id": str(r[2] or ""),
            "action": str(r[3] or ""),
            "device_id": str(r[4] or ""),
            "detail": str(r[5] or ""),
            "created_at": str(r[6] or ""),
        }
        for r in rows
    ]
    return {"success": True, "ok": True, "logs": logs}
