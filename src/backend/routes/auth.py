# -*- coding: utf-8 -*-
"""
阶段 3：云端用户服务认证与账号管理薄路由。

职责边界：
- 仅做 Pydantic 参数解析与 `run_in_threadpool` 服务层转发，严禁导入 `src.backend.api_server`；
- 不挂载任何全局鉴权拦截中间件，保证 `auth_enabled=False` 时所有业务接口免登录畅通。
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Header, Query
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ...core.broadcaster import broadcaster
from ..services.cloud_db import auth_registration_service, auth_service

logger = logging.getLogger("api_server")
router = APIRouter(tags=["Auth"])


class AuthToggleRequest(BaseModel):
    enabled: bool


class BootstrapAdminRequest(BaseModel):
    username: str
    password: str
    display_name: str = "管理员"


class LoginRequest(BaseModel):
    username: str
    password: str
    device_id: str = ""
    remember_days: int = 7
    sync_operator: bool = True


class LogoutRequest(BaseModel):
    token: Optional[str] = None


class ChangePasswordRequest(BaseModel):
    username: str
    old_password: str
    new_password: str


class CreateUserRequest(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role: str = "member"


class SetUserActiveRequest(BaseModel):
    is_active: bool


class RegisterUserRequest(BaseModel):
    username: str
    password: str
    display_name: str = ""
    invite_code: str = ""
    device_id: str = ""
    remember_days: int = 7
    sync_operator: bool = True


class CreateInviteRequest(BaseModel):
    role: str = "member"
    max_uses: int = 1
    expires_days: int = 7
    note: str = ""
    created_by: str = "admin"


def _extract_token(authorization: Optional[str], fallback: Optional[str] = None) -> str:
    if authorization:
        parts = authorization.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
    return str(fallback or "").strip()


@router.get("/api/auth/status")
async def get_auth_status():
    """查询本地登录开关与远端用户服务库就绪状态。"""
    try:
        return await run_in_threadpool(auth_service.get_auth_status)
    except Exception as exc:
        logger.warning("获取用户认证状态失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/toggle")
async def toggle_auth_enabled(req: AuthToggleRequest):
    """切换本地账号登录门禁总开关。"""
    try:
        res = await run_in_threadpool(auth_service.set_auth_enabled, req.enabled)
        if isinstance(res, dict) and res.get("success"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("切换用户认证开关失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/bootstrap_admin")
async def bootstrap_admin(req: BootstrapAdminRequest):
    """初始化首任系统管理员账号。"""
    try:
        res = await run_in_threadpool(
            auth_service.bootstrap_admin,
            req.username,
            req.password,
            req.display_name,
        )
        if isinstance(res, dict) and res.get("success"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("初始化管理员失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/login")
async def login_account(req: LoginRequest):
    """账户密码登录，签发会话令牌并按需同步操作员姓名。"""
    try:
        res = await run_in_threadpool(
            auth_service.login,
            req.username,
            req.password,
            req.device_id,
            req.remember_days,
            req.sync_operator,
        )
        if isinstance(res, dict) and res.get("success") and res.get("operator_synced"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("登录失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/logout")
async def logout_account(
    req: Optional[LogoutRequest] = None,
    authorization: Optional[str] = Header(default=None),
):
    """吊销当前会话令牌。"""
    token = _extract_token(authorization, req.token if req is not None else None)
    try:
        return await run_in_threadpool(auth_service.logout, token)
    except Exception as exc:
        logger.warning("登出失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.get("/api/auth/me")
async def get_current_session(
    authorization: Optional[str] = Header(default=None),
    token: Optional[str] = Query(default=None),
):
    """校验当前会话并返回脱敏用户信息。"""
    resolved = _extract_token(authorization, token)
    try:
        return await run_in_threadpool(auth_service.verify_session, resolved)
    except Exception as exc:
        logger.warning("会话校验失败: %s", exc)
        return {"success": False, "ok": False, "authenticated": False, "error": str(exc)}


@router.post("/api/auth/change_password")
async def change_account_password(req: ChangePasswordRequest):
    """修改密码并吊销该账号全部已有会话。"""
    try:
        return await run_in_threadpool(
            auth_service.change_password,
            req.username,
            req.old_password,
            req.new_password,
        )
    except Exception as exc:
        logger.warning("修改密码失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.get("/api/auth/users")
async def list_auth_users():
    """查询脱敏后的全部用户列表。"""
    try:
        return await run_in_threadpool(auth_service.list_users)
    except Exception as exc:
        logger.warning("查询用户列表失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/users")
async def create_auth_user(req: CreateUserRequest):
    """创建新用户账号。"""
    try:
        res = await run_in_threadpool(
            auth_service.create_user,
            req.username,
            req.password,
            req.display_name,
            req.role,
        )
        if isinstance(res, dict) and res.get("success"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("创建用户失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/users/{user_id}/active")
async def update_user_active(user_id: str, req: SetUserActiveRequest):
    """启用或停用指定账号。"""
    try:
        res = await run_in_threadpool(auth_service.set_user_active, user_id, req.is_active)
        if isinstance(res, dict) and res.get("success"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("更新用户启用状态失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/register")
async def register_account(req: RegisterUserRequest):
    """用户自助注册（携带有效邀请码即时激活并登录，无邀请码进入管理员审批验证队列）。"""
    try:
        res = await run_in_threadpool(
            auth_registration_service.register_user,
            username=req.username,
            password=req.password,
            display_name=req.display_name,
            invite_code=req.invite_code,
            device_id=req.device_id,
            remember_days=req.remember_days,
            sync_operator=req.sync_operator,
        )
        if isinstance(res, dict) and res.get("success"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("用户自助注册失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.get("/api/auth/invites")
async def list_auth_invites():
    """查询脱敏邀请码台账。"""
    try:
        return await run_in_threadpool(auth_registration_service.list_invite_codes)
    except Exception as exc:
        logger.warning("查询邀请码列表失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/invites")
async def create_auth_invite(req: CreateInviteRequest):
    """签发新的注册验证邀请码（明文仅本次返回）。"""
    try:
        res = await run_in_threadpool(
            auth_registration_service.create_invite_code,
            role=req.role,
            max_uses=req.max_uses,
            expires_days=req.expires_days,
            note=req.note,
            created_by=req.created_by,
        )
        if isinstance(res, dict) and res.get("success"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("签发邀请码失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/auth/invites/{invite_id}/revoke")
async def revoke_auth_invite(invite_id: str):
    """立即吊销指定邀请码。"""
    try:
        res = await run_in_threadpool(auth_registration_service.revoke_invite_code, invite_id)
        if isinstance(res, dict) and res.get("success"):
            await broadcaster.broadcast("data_updated", {"module": "auth"})
        return res
    except Exception as exc:
        logger.warning("吊销邀请码失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.get("/api/auth/audit_logs")
async def list_auth_audit_logs(limit: int = Query(default=50, ge=1, le=200)):
    """查询最近的注册与使用验证审计日志。"""
    try:
        return await run_in_threadpool(auth_registration_service.list_audit_logs, limit)
    except Exception as exc:
        logger.warning("查询认证审计日志失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}
